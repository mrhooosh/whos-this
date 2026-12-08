"""FastAPI application: local web UI + JSON API."""
from __future__ import annotations

import base64
import io
import logging
import os
import re
import shutil
import threading
import time
import uuid
import zipfile
from pathlib import Path

import numpy as np
from fastapi import Body, FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import (FileResponse, HTMLResponse, JSONResponse, Response,
                               StreamingResponse)
from fastapi.staticfiles import StaticFiles

from . import config, search as search_mod
from .engine import (FaceEngine, crop_face, crop_face_with_points, encode_jpeg,
                     load_image_from_bytes, mesh_edges)
from .indexer import FolderWatcher, Indexer
from .store import Store, photo_key

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("facefinder.server")

WEB_DIR = Path(__file__).parent / "web"

app = FastAPI(title="FaceFinder", docs_url="/api/docs")

store = Store()
_engine: FaceEngine | None = None
_engine_err: str | None = None
_indexer: Indexer | None = None
_watcher: FolderWatcher | None = None
_engine_lock = threading.Lock()

# Uploaded query embeddings, kept so thresholds can be tuned without re-upload.
_queries: dict[str, dict] = {}
QUERY_TTL = 3600


def get_engine() -> FaceEngine:
    global _engine, _engine_err, _indexer
    with _engine_lock:
        if _engine is None:
            if _engine_err:
                raise HTTPException(503, f"model unavailable: {_engine_err}")
            t = time.time()
            log.info("loading models ...")
            _engine = FaceEngine()
            _indexer = Indexer(store, _engine)
            log.info("models ready in %.1fs on %s", time.time() - t, _engine.provider_name)
        return _engine


def get_indexer() -> Indexer:
    get_engine()
    assert _indexer is not None
    return _indexer


def _warm() -> None:
    global _engine_err, _watcher
    try:
        get_engine()
        store.load_matrix(force=True)
        _watcher = FolderWatcher(get_indexer(), store)
        _watcher.start()
    except Exception as e:  # pragma: no cover
        _engine_err = str(e)
        log.exception("model load failed")


@app.on_event("startup")
def _startup() -> None:
    config.ensure_dirs()
    threading.Thread(target=_warm, daemon=True).start()


def _prune_queries() -> None:
    now = time.time()
    for k in [k for k, v in _queries.items() if now - v["ts"] > QUERY_TTL]:
        _queries.pop(k, None)


# --------------------------------------------------------------------- pages
_ASSET_REF = re.compile(r'(/static/[\w.\-]+\.(?:js|css|svg))')


@app.get("/", response_class=HTMLResponse)
def index_page() -> HTMLResponse:
    """Serve the page with cache-busted asset links.

    Browsers hold on to /static/app.js and friends aggressively, which means an
    updated app can keep running the previous version until someone thinks to
    hard-reload. Stamping each link with the newest asset mtime makes updates
    take effect on an ordinary refresh.
    """
    html = (WEB_DIR / "index.html").read_text(encoding="utf-8")
    try:
        v = int(max(p.stat().st_mtime for p in WEB_DIR.iterdir() if p.is_file()))
    except ValueError:
        v = 0
    html = _ASSET_REF.sub(rf"\1?v={v}", html)
    return HTMLResponse(html, headers={"Cache-Control": "no-store"})


if WEB_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(WEB_DIR)), name="static")


# --------------------------------------------------------------------- state
@app.get("/api/stats")
def api_stats() -> dict:
    s = store.stats()
    s["model_ready"] = _engine is not None
    s["model_error"] = _engine_err
    s["provider"] = _engine.provider_name if _engine else None
    s["gpu_fallback"] = getattr(_engine, "fallback_reason", None) if _engine else None
    s["indexing"] = _indexer.running if _indexer else False
    s["watch"] = _watcher.status() if _watcher else {"enabled": store.get_meta("watch", "0") == "1"}
    s["defaults"] = {
        "threshold": config.SIM_DEFAULT,
        "strong": config.SIM_STRONG,
        "loose": config.SIM_LOOSE,
    }
    try:
        from . import picker
        s["native_picker"] = picker.available()
    except Exception:
        s["native_picker"] = False
    return s


# ------------------------------------------------------------------ indexing
@app.post("/api/index/start")
def api_index_start(payload: dict = Body(...)) -> dict:
    roots = payload.get("roots") or []
    if isinstance(roots, str):
        roots = [roots]
    roots = [r.strip() for r in roots if r and r.strip()]
    if not roots:
        raise HTTPException(400, "provide at least one folder")
    for r in roots:
        if not Path(r).expanduser().is_dir():
            raise HTTPException(400, f"not a folder: {r}")
    ix = get_indexer()
    if not ix.start_async(roots, rescan=bool(payload.get("rescan"))):
        raise HTTPException(409, "indexing already running")
    return {"started": True, "roots": roots}


@app.get("/api/index/progress")
def api_index_progress() -> dict:
    if _indexer is None:
        return {"state": "idle" if _engine_err is None else "error",
                "message": _engine_err or "loading model", "total": 0, "done": 0,
                "skipped": 0, "failed": 0, "faces": 0}
    return _indexer.progress.snapshot()


@app.post("/api/index/cancel")
def api_index_cancel() -> dict:
    if _indexer:
        _indexer.cancel()
    return {"cancelled": True}


@app.get("/api/doctor")
def api_doctor() -> dict:
    """System check: Python, packages, GPU in use, models, disk."""
    from . import doctor
    checks = doctor.run_checks(_engine)
    return {"checks": checks, "report": doctor.report(checks)}


# ------------------------------------------------------------- watch folders
@app.post("/api/watch")
def api_watch(payload: dict = Body(...)) -> dict:
    """Turn automatic indexing of new photos on or off."""
    on = bool(payload.get("enabled"))
    if _watcher is None:
        store.set_meta("watch", "1" if on else "0")
        return {"enabled": on}
    _watcher.set_enabled(on)
    if on:
        threading.Thread(target=_watcher.check_once, daemon=True).start()
    return _watcher.status()


# ------------------------------------------------------------ contact sheets
_sheet: dict = {"state": "idle", "done": 0, "total": 0, "message": "", "files": []}
_sheet_lock = threading.Lock()


def _run_sheet(source, opts, recursive: bool, out: Path) -> None:
    from .contact import build_sheets
    try:
        def prog(done, total):
            _sheet["done"], _sheet["total"] = done, total

        _sheet.update(state="running", done=0, total=0, message="reading photos…", files=[])
        res = build_sheets(source, out, opts, recursive=recursive, progress=prog)
        pages = res["pages"]
        _sheet.update(state="done", files=res["files"], result=res,
                      message=f"{res['photos']} photos on {pages} "
                              f"page{'' if pages == 1 else 's'}")
    except Exception as e:
        log.exception("contact sheet failed")
        _sheet.update(state="error", message=str(e))


@app.post("/api/sheet/start")
def api_sheet_start(payload: dict = Body(...)) -> dict:
    """Build watermarked contact sheets.

    Source is either a folder, or a list of photo ids -- which is how a set of
    search results ("every photo of this person") becomes a sheet to send.
    """
    from .contact import SheetOptions, list_photos

    with _sheet_lock:
        if _sheet.get("state") == "running":
            raise HTTPException(409, "a contact sheet is already being built")

    recursive = bool(payload.get("recursive", True))
    ids = payload.get("photo_ids") or []
    folder = (payload.get("folder") or "").strip()

    if ids:
        rows = store.photos_by_ids([int(i) for i in ids])
        # Keep the caller's order: search results arrive best-match first.
        source: object = [rows[i]["path"] for i in ids
                          if i in rows and Path(rows[i]["path"]).exists()]
        if not source:
            raise HTTPException(404, "none of those photos are on disk")
        n = len(source)
        label = (payload.get("name") or "selection").strip() or "selection"
    else:
        if not folder or not Path(folder).expanduser().is_dir():
            raise HTTPException(400, f"not a folder: {folder or '(empty)'}")
        source = folder
        n = len(list_photos(folder, recursive=recursive))
        if not n:
            raise HTTPException(400, "no images found in that folder")
        label = Path(folder).expanduser().resolve().name or "contact"

    opts = SheetOptions(
        cols=int(payload.get("cols", 4)),
        rows=int(payload.get("rows", 5)),
        dpi=int(payload.get("dpi", 400)),
        page=str(payload.get("page", "a4")),
        watermark=str(payload.get("watermark", "TEST")),
        wm_opacity=int(payload.get("wm_opacity", 70)),
        captions=bool(payload.get("captions", True)),
        title=(payload.get("title") or None),
        split=int(payload.get("split", 0)),
    )

    # JPG pages by default -- one image per page, as most clients expect.
    fmt = str(payload.get("format", "jpg")).lower()
    ext = ".pdf" if fmt == "pdf" else ".jpg"

    sheets_dir = config.DATA_DIR / "sheets"
    sheets_dir.mkdir(parents=True, exist_ok=True)
    safe = re.sub(r"[^A-Za-z0-9._-]+", "-", label).strip("-") or "contact"
    out = sheets_dir / f"{safe}-contact{ext}"
    for old in sheets_dir.glob(f"{safe}-contact*"):
        old.unlink(missing_ok=True)

    _sheet.update(state="running", done=0, total=n, message="starting…", files=[])
    threading.Thread(target=_run_sheet, args=(source, opts, recursive, out), daemon=True).start()
    return {"started": True, "photos": n}


@app.get("/api/sheet/progress")
def api_sheet_progress() -> dict:
    d = dict(_sheet)
    d["files"] = [{"name": Path(f).name, "size_mb": round(Path(f).stat().st_size / 1e6, 1)}
                  for f in d.get("files", []) if Path(f).exists()]
    return d


_SHEET_TYPES = {".pdf": "application/pdf", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
                ".png": "image/png"}


def _sheet_path(name: str) -> Path:
    """Resolve a sheet filename, refusing anything outside data/sheets."""
    safe = Path(name).name                      # strip any path components
    root = (config.DATA_DIR / "sheets").resolve()
    p = (root / safe).resolve()
    if p.parent != root or p.suffix.lower() not in _SHEET_TYPES or not p.exists():
        raise HTTPException(404, "no such sheet")
    return p


@app.get("/api/sheet/file/{name}")
def api_sheet_file(name: str, download: bool = True):
    p = _sheet_path(name)
    headers = {"Content-Disposition": f'attachment; filename="{p.name}"'} if download else {}
    return FileResponse(p, media_type=_SHEET_TYPES[p.suffix.lower()], headers=headers)


@app.get("/api/sheet/zip")
def api_sheet_zip():
    """All pages of the current sheet in one download."""
    files = [Path(f) for f in _sheet.get("files", []) if Path(f).exists()]
    if not files:
        raise HTTPException(404, "nothing to download yet")
    stem = files[0].stem.rsplit("-page", 1)[0] or "contact-sheet"
    return StreamingResponse(
        _zip_stream(files), media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{stem}.zip"'})


@app.get("/api/library/map")
def api_library_map() -> dict:
    """Shape of the indexed library -- drives the neural field's layout."""
    folders = store.folder_map()
    return {
        "folders": folders,
        "photos": sum(f["photos"] for f in folders),
        "faces": sum(f["faces"] for f in folders),
    }


def _roots() -> list[dict]:
    """Top-level places worth jumping to: drives, home, and mounted volumes."""
    out: list[dict] = []
    home = Path.home()
    if os.name == "nt":
        import string
        for letter in string.ascii_uppercase:
            d = Path(f"{letter}:\\")
            if d.exists():
                out.append({"name": f"{letter}:\\", "path": str(d)})
    else:
        # macOS mounts external drives under /Volumes; Linux uses /media,/mnt.
        for base in (Path("/Volumes"), Path("/media"), Path("/mnt")):
            if not base.is_dir():
                continue
            try:
                for d in sorted(base.iterdir()):
                    if d.is_dir() and not d.name.startswith("."):
                        out.append({"name": d.name, "path": str(d)})
            except PermissionError:
                continue
    for name, d in (("Home", home), ("Desktop", home / "Desktop"),
                    ("Pictures", home / "Pictures"), ("Downloads", home / "Downloads")):
        if d.is_dir():
            out.append({"name": name, "path": str(d)})
    return out


@app.post("/api/index/forget")
def api_index_forget(payload: dict = Body(...)) -> dict:
    """Remove a folder from the index. The photo files are left alone."""
    folder = (payload.get("folder") or "").strip()
    if not folder:
        raise HTTPException(400, "which folder?")
    if _indexer and _indexer.running:
        raise HTTPException(409, "indexing is running — stop it first")

    res = store.forget_folder(folder)
    store.load_matrix(force=True)
    return res


@app.post("/api/index/count")
def api_index_count(payload: dict = Body(...)) -> dict:
    """How many images a folder holds, counting every subfolder.

    Lets the UI show what a folder is actually worth before committing to an
    index run — "Desktop" can mean six photos or sixty thousand.
    """
    from .indexer import scan_folder

    raw = (payload.get("folder") or "").strip()
    if not raw:
        raise HTTPException(400, "which folder?")
    p = Path(raw).expanduser()

    if not p.is_dir():
        # Not an error worth shouting about: an external drive gets unplugged,
        # a folder gets moved. Report it as unavailable, with whatever is
        # already indexed from it, so the UI can offer to remove or reconnect
        # instead of throwing up a failure the moment the app opens.
        indexed = 0
        try:
            root = str(p.resolve())
            rows = store.conn.execute(
                "SELECT COUNT(*) FROM photos WHERE path = ? OR path LIKE ?",
                (root, root + os.sep + "%")).fetchone()
            indexed = rows[0] if rows else 0
        except Exception:
            pass
        return {"path": str(p), "images": 0, "folders": 0,
                "missing": True, "indexed": indexed}

    files = scan_folder(p)
    subs = len({str(Path(f).parent) for f in files})
    return {"path": str(p.resolve()), "images": len(files), "folders": subs,
            "missing": False}


@app.post("/api/index/locate")
def api_index_locate(payload: dict = Body(...)) -> dict:
    """Resolve a folder dragged into the page to its real path.

    Browsers only hand a page the folder's name and contents, so the page
    sends the name plus a few sample files and we find the folder that holds
    them. Purely local — see locate.py.
    """
    from .locate import default_roots, locate_folder

    name = (payload.get("name") or "").strip()
    if not name:
        raise HTTPException(400, "which folder?")
    extra = [Path(r["path"]) for r in _roots()
             if r["name"] not in ("Home", "Desktop", "Pictures", "Downloads")]
    found = locate_folder(name, payload.get("samples") or [],
                          roots=default_roots(extra))
    return {"name": name, **found}


@app.post("/api/pick-folder")
def api_pick_folder(payload: dict = Body(default={})) -> dict:
    """Open the system's own folder chooser and return what was picked.

    Runs in FastAPI's worker thread, so the blocking dialog doesn't stall the
    rest of the app while it's open.
    """
    from . import picker

    try:
        chosen = picker.choose_folder(
            prompt=(payload.get("prompt") or "Choose your photo folder"),
            start=(payload.get("start") or None),
        )
    except picker.PickerUnavailable as e:
        raise HTTPException(501, str(e))
    except Exception as e:
        log.warning("folder picker failed: %s", e)
        raise HTTPException(500, "could not open the folder chooser")

    if not chosen:
        return {"cancelled": True}

    n = 0
    try:
        n = sum(1 for f in Path(chosen).iterdir()
                if f.is_file() and f.suffix.lower() in config.IMAGE_EXTS)
    except OSError:
        pass
    return {"path": chosen, "images_here": n, "cancelled": False}


@app.post("/api/index/browse")
def api_browse(payload: dict = Body(...)) -> dict:
    """Minimal folder browser so the UI can pick a directory."""
    raw = (payload.get("path") or "~").strip() or "~"
    p = Path(raw).expanduser()
    if not p.is_dir():
        p = p.parent if p.parent.is_dir() else Path.home()
    try:
        entries = sorted(
            [d for d in p.iterdir() if d.is_dir() and not d.name.startswith(".")],
            key=lambda d: d.name.lower())[:400]
    except PermissionError:
        raise HTTPException(403, f"permission denied: {p}")
    try:
        n_images = sum(1 for f in p.iterdir()
                       if f.is_file() and f.suffix.lower() in config.IMAGE_EXTS)
    except PermissionError:
        n_images = 0
    return {
        "path": str(p),
        # p.parent == p at a filesystem root ("/" or "C:\\"), so this ends the
        # chain rather than looping; the shortcuts below take over from there.
        "parent": str(p.parent) if p.parent != p else None,
        "dirs": [{"name": d.name, "path": str(d)} for d in entries],
        "images_here": n_images,
        "roots": _roots(),
    }


# -------------------------------------------------------------------- search
def _faces_payload(faces, img, file_no: int, start: int, engine=None) -> list[dict]:
    """Preview crops for each detected face.

    The first face of each file also carries its real 106-point landmark mesh,
    which the UI traces over the photo during the scan. Only the face actually
    being searched gets the extra landmark pass, so this stays cheap.
    """
    out = []
    for i, f in enumerate(faces):
        crop = encode_jpeg(crop_face(img, f.bbox, 160), 85)
        item = {
            "index": start + i,
            "file_no": file_no,
            "det_score": round(f.det_score, 3),
            "width_px": round(f.width, 1),
            "thumb": "data:image/jpeg;base64," + base64.b64encode(crop).decode(),
        }
        if i == 0 and engine is not None:
            pts = engine.landmarks(img, f)
            if pts is not None and len(pts):
                big, norm = crop_face_with_points(img, f.bbox, pts, size=320)
                item["scan"] = {
                    "image": "data:image/jpeg;base64,"
                             + base64.b64encode(encode_jpeg(big, 88)).decode(),
                    "points": norm,
                    "edges": mesh_edges(np.asarray(norm, dtype=np.float32)),
                }
        out.append(item)
    return out


@app.post("/api/search")
async def api_search(
    files: list[UploadFile] = File(...),
    threshold: float = Form(config.SIM_DEFAULT),
    min_face_px: float = Form(0.0),
    limit: int = Form(config.MAX_RESULTS),
) -> JSONResponse:
    """Upload one or more photos of a person and find every photo they're in."""
    engine = get_engine()
    _prune_queries()

    all_faces, previews = [], []
    for file_no, uf in enumerate(files):
        data = await uf.read()
        img = load_image_from_bytes(data)
        if img is None:
            continue
        faces = engine.analyse(img)
        if not faces:
            continue
        previews.extend(_faces_payload(faces, img, file_no, len(all_faces), engine))
        all_faces.extend(faces)

    if not all_faces:
        return JSONResponse({
            "error": "no_face",
            "message": "No face found in the uploaded photo. Use a clear, "
                       "front-facing shot where the face is reasonably large.",
            "results": [], "query_faces": [],
        }, status_code=200)

    # Default to the biggest face in each uploaded file (analyse() returns them
    # largest-first). One photo of a couple therefore starts with just the main
    # subject selected, while three reference shots of the same person start
    # with all three feeding the search.
    seen_files: set[int] = set()
    selected = []
    for p in previews:
        if p["file_no"] not in seen_files:
            seen_files.add(p["file_no"])
            selected.append(p["index"])
    selected = selected or [0]
    qid = uuid.uuid4().hex
    _queries[qid] = {
        "ts": time.time(),
        "embeddings": np.stack([f.embedding for f in all_faces]),
        "faces": previews,
    }

    embs = _queries[qid]["embeddings"][selected]
    res = search_mod.search(store, embs, threshold=threshold,
                            min_face_px=min_face_px, limit=limit)
    res.update({
        "query_id": qid,
        "query_faces": previews,
        "selected": selected,
        "histogram": search_mod.score_histogram(store, embs),
    })
    return JSONResponse(res)


@app.post("/api/requery")
def api_requery(payload: dict = Body(...)) -> dict:
    """Re-run an existing query with new settings -- no re-upload."""
    qid = payload.get("query_id")
    q = _queries.get(qid or "")
    if not q:
        raise HTTPException(404, "query expired; please upload the photo again")
    q["ts"] = time.time()

    sel = payload.get("selected") or [0]
    sel = [i for i in sel if 0 <= i < len(q["embeddings"])] or [0]
    embs = q["embeddings"][sel]

    res = search_mod.search(
        store, embs,
        threshold=float(payload.get("threshold", config.SIM_DEFAULT)),
        min_face_px=float(payload.get("min_face_px", 0.0)),
        limit=int(payload.get("limit", config.MAX_RESULTS)),
        mode=str(payload.get("mode", "any")),
    )
    res.update({"query_id": qid, "query_faces": q["faces"], "selected": sel,
                "histogram": search_mod.score_histogram(store, embs)})
    return res


# --------------------------------------------------------------------- media
@app.get("/api/thumb/{photo_id}")
def api_thumb(photo_id: int):
    row = store.photo(photo_id)
    if not row:
        raise HTTPException(404, "unknown photo")
    data = store.get_media(f"t:{photo_key(row['path'])}")
    if data:
        return Response(data, media_type="image/jpeg",
                        headers={"Cache-Control": "max-age=86400"})
    p = config.THUMB_DIR / f"{photo_key(row['path'])}.jpg"   # indexes made before v1.1
    if p.exists():
        return FileResponse(p, media_type="image/jpeg",
                            headers={"Cache-Control": "max-age=86400"})
    if Path(row["path"]).exists():   # thumbnail missing -> fall back to original
        return FileResponse(row["path"])
    raise HTTPException(404, "file missing")


@app.get("/api/face/{face_id}")
def api_face(face_id: int):
    data = store.get_media(f"f:{face_id}")
    if data:
        return Response(data, media_type="image/jpeg",
                        headers={"Cache-Control": "max-age=86400"})
    p = config.FACE_DIR / f"{face_id}.jpg"                      # indexes made before v1.1
    if not p.exists():
        raise HTTPException(404, "no crop")
    return FileResponse(p, media_type="image/jpeg",
                        headers={"Cache-Control": "max-age=86400"})


@app.get("/api/photo/{photo_id}")
def api_photo(photo_id: int, download: bool = False):
    """Serve the original file. Only paths present in the index are reachable."""
    row = store.photo(photo_id)
    if not row:
        raise HTTPException(404, "unknown photo")
    path = Path(row["path"])
    if not path.exists():
        raise HTTPException(404, "file missing from disk")
    headers = {"Content-Disposition": f'attachment; filename="{path.name}"'} if download else {}
    return FileResponse(path, headers=headers)


@app.get("/api/photo/{photo_id}/faces")
def api_photo_faces(photo_id: int) -> dict:
    row = store.photo(photo_id)
    if not row:
        raise HTTPException(404, "unknown photo")
    faces = []
    for fid in store.face_ids_for_photo(photo_id):
        f = store.face(fid)
        faces.append({"face_id": fid, "bbox": [f["x1"], f["y1"], f["x2"], f["y2"]],
                      "det_score": f["det_score"], "person_id": f["person_id"]})
    return {"photo_id": photo_id, "filename": row["filename"],
            "work_w": row["work_w"], "work_h": row["work_h"], "faces": faces}


# --------------------------------------------------------------------- export
def _zip_stream(paths: list[Path], chunk: int = 1 << 20):
    """Stream a ZIP without staging it on disk. JPEGs are stored, not deflated."""
    class Sink(io.RawIOBase):
        def __init__(self) -> None:
            self.buf = bytearray()

        def write(self, b) -> int:
            self.buf += b
            return len(b)

    sink = Sink()
    zf = zipfile.ZipFile(sink, "w", zipfile.ZIP_STORED, allowZip64=True)
    seen: dict[str, int] = {}
    for p in paths:
        name = p.name
        if name in seen:                       # same filename from two folders
            seen[name] += 1
            name = f"{p.stem}_{seen[name]}{p.suffix}"
        else:
            seen[name] = 0
        try:
            with zf.open(name, "w") as dst, open(p, "rb") as src:
                while True:
                    block = src.read(chunk)
                    if not block:
                        break
                    dst.write(block)
                    if len(sink.buf) >= chunk:
                        yield bytes(sink.buf)
                        sink.buf.clear()
        except (OSError, ValueError) as e:
            log.warning("skipped %s in export: %s", p, e)
    zf.close()
    if sink.buf:
        yield bytes(sink.buf)


@app.post("/api/export/zip")
def api_export_zip(payload: dict = Body(...)):
    ids = payload.get("photo_ids") or []
    if not ids:
        raise HTTPException(400, "no photos selected")
    rows = store.photos_by_ids([int(i) for i in ids])
    paths = [Path(rows[i]["path"]) for i in ids if i in rows and Path(rows[i]["path"]).exists()]
    if not paths:
        raise HTTPException(404, "none of those files are on disk")
    name = (payload.get("name") or "photos").replace('"', "")
    return StreamingResponse(
        _zip_stream(paths), media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{name}.zip"'})


@app.post("/api/export/folder")
def api_export_folder(payload: dict = Body(...)) -> dict:
    """Copy the originals into a folder on this machine -- faster than a ZIP
    download when everything is local anyway."""
    ids = payload.get("photo_ids") or []
    dest_raw = (payload.get("dest") or "").strip()
    if not ids:
        raise HTTPException(400, "no photos selected")
    if not dest_raw:
        raise HTTPException(400, "no destination folder")

    dest = Path(dest_raw).expanduser()
    dest.mkdir(parents=True, exist_ok=True)
    rows = store.photos_by_ids([int(i) for i in ids])

    copied, missing = 0, 0
    for i in ids:
        r = rows.get(i)
        if not r:
            continue
        src = Path(r["path"])
        if not src.exists():
            missing += 1
            continue
        target = dest / src.name
        n = 1
        while target.exists() and target.stat().st_size != src.stat().st_size:
            target = dest / f"{src.stem}_{n}{src.suffix}"
            n += 1
        if not target.exists():
            shutil.copy2(src, target)
        copied += 1
    return {"copied": copied, "missing": missing, "dest": str(dest)}


# --------------------------------------------------------------------- people
@app.post("/api/people/cluster")
def api_cluster(payload: dict = Body(default={})) -> dict:
    if _indexer and _indexer.running:
        raise HTTPException(409, "indexing in progress")
    return search_mod.cluster_people(
        store,
        threshold=float(payload.get("threshold", 0.55)),
        min_face_px=float(payload.get("min_face_px", 40.0)),
    )


# --------------------------------------------------- export everyone at once
_export: dict = {"state": "idle", "done": 0, "total": 0, "message": "", "dest": ""}
_export_lock = threading.Lock()


def _place(src: Path, target: Path, mode: str) -> str:
    """Put one photo in a person's folder. Returns how it was placed.

    Real copies are the obvious approach and the wrong default: someone in a
    group shot pulls that whole frame into their folder, so a 208-photo event
    with 654 faces writes ~654 full-resolution files. That tripled a 3.7 GB
    shoot into 6 GB and filled the disk in testing.

    A hard link is the same bytes on disk appearing in two places -- Finder,
    Preview, zipping and AirDrop all treat it as an ordinary file, and it
    costs nothing. It only works within one volume, so fall back to a symlink
    when the photos live on another drive, and to a real copy if asked.
    """
    if mode == "copy":
        shutil.copy2(src, target)
        return "copy"
    try:
        os.link(src, target)                       # same volume: free
        return "link"
    except OSError:
        try:
            target.symlink_to(src)                 # other volume: pointer
            return "symlink"
        except OSError:
            shutil.copy2(src, target)
            return "copy"


def _run_people_export(dest: Path, mode: str) -> None:
    """One folder per person, each holding their full-resolution photos."""
    try:
        people = store.people(limit=10000)
        _export.update(state="running", done=0, total=len(people),
                       message="preparing…", dest=str(dest), folders=[])
        made, how = [], set()
        for n, p in enumerate(people, start=1):
            label = (p["name"] or "").strip()
            safe = re.sub(r"[^A-Za-z0-9._ -]+", "", label).strip()
            folder = dest / (safe or f"Person-{p['id'] + 1:02d}")
            folder.mkdir(parents=True, exist_ok=True)

            ids = store.person_photos(p["id"])
            rows = store.photos_by_ids(ids)
            placed = 0
            for pid in ids:
                r = rows.get(pid)
                if not r:
                    continue
                src = Path(r["path"])
                if not src.exists():
                    continue
                target = folder / src.name
                if target.exists() or target.is_symlink():
                    continue
                try:
                    how.add(_place(src, target, mode))
                    placed += 1
                except OSError as e:
                    log.warning("could not place %s: %s", src, e)
                    _export.update(state="error",
                                   message=f"{e.strerror or e} — stopped at {folder.name}")
                    return

            made.append({"folder": folder.name, "photos": placed})
            _export.update(done=n, message=f"{folder.name} — {placed} photos",
                           folders=made)

        total = sum(m["photos"] for m in made)
        kind = ("hard links" if how == {"link"} else
                "shortcuts" if how == {"symlink"} else
                "copies" if how == {"copy"} else "links and copies")
        _export.update(state="done", folders=made,
                       message=f"{len(made)} people · {total} photos as {kind} → {dest}")
    except Exception as e:
        log.exception("people export failed")
        _export.update(state="error", message=str(e))


@app.post("/api/people/export")
def api_people_export(payload: dict = Body(default={})) -> dict:
    with _export_lock:
        if _export.get("state") == "running":
            raise HTTPException(409, "an export is already running")
    if not store.people(limit=1):
        raise HTTPException(400, "no people yet — press “Group faces into people” first")

    dest = Path(payload.get("dest") or config.PERSONS_DIR).expanduser()
    dest.mkdir(parents=True, exist_ok=True)
    mode = "copy" if payload.get("copy") else "auto"

    if mode == "copy":
        # Real copies duplicate every group shot once per person in it, so
        # check the total actually fits before writing a single file.
        need = 0
        for p in store.people(limit=10000):
            ids = store.person_photos(p["id"])
            for r in store.photos_by_ids(ids).values():
                need += r["size"] or 0
        free = shutil.disk_usage(dest).free
        if need > free * 0.95:
            raise HTTPException(
                400,
                f"copying would need {need/1e9:.1f} GB but only {free/1e9:.1f} GB is free. "
                f"Use the default (links, no extra space) or free up room first.")

    _export.update(state="running", done=0, total=0, message="starting…",
                   dest=str(dest), folders=[])
    threading.Thread(target=_run_people_export, args=(dest, mode), daemon=True).start()
    return {"started": True, "dest": str(dest), "mode": mode}


@app.get("/api/people/export/progress")
def api_people_export_progress() -> dict:
    return dict(_export)


@app.get("/api/people")
def api_people(limit: int = 500) -> dict:
    return {"people": [
        {"id": r["id"], "name": r["name"], "cover": r["cover"],
         "n_faces": r["n_faces"], "n_photos": r["n_photos"]}
        for r in store.people(limit)]}


@app.get("/api/people/{person_id}/photos")
def api_person_photos(person_id: int) -> dict:
    pairs = store.person_faces(person_id)
    rows = store.photos_by_ids([p for p, _ in pairs])
    faces = store.faces_by_ids([f for _, f in pairs])
    out = []
    for pid, fid in pairs:
        r, f = rows.get(pid), faces.get(fid)
        if not r:
            continue
        fx = fy = 0.5
        if f and r["work_w"] and r["work_h"]:
            fx = min(1.0, max(0.0, ((f["x1"] + f["x2"]) / 2) / r["work_w"]))
            fy = min(1.0, max(0.0, ((f["y1"] + f["y2"]) / 2) / r["work_h"]))
        out.append({"photo_id": pid, "face_id": fid, "filename": r["filename"],
                    "folder": r["folder"], "path": r["path"], "score": 1.0,
                    "confidence": "high", "focus_x": round(fx, 4), "focus_y": round(fy, 4),
                    **search_mod.quality_fields(r, f["sharp"] if f and f["sharp"] is not None
                                                else -1.0)})
    return {"person_id": person_id, "results": out}


@app.post("/api/people/merge")
def api_people_merge(payload: dict = Body(...)) -> dict:
    """Same person split into several groups: fold them into one."""
    try:
        into = store.merge_people([int(i) for i in payload.get("ids") or []])
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"ok": True, "person_id": into}


@app.post("/api/people/remove-face")
def api_people_remove_face(payload: dict = Body(...)) -> dict:
    """'Not this person' -- take one wrong face out of a group."""
    fid = payload.get("face_id")
    if not fid:
        raise HTTPException(400, "which face?")
    store.remove_face_from_person(int(fid))
    return {"ok": True}


def _named_photos() -> tuple[dict[int, str], dict[int, list[str]]]:
    names = store.named_people_by_photo()
    if not names:
        raise HTTPException(400, "name at least one person first — click a name on "
                                 "the People page to edit it")
    rows = store.photos_by_ids(list(names))
    return {i: r["path"] for i, r in rows.items()}, names


@app.get("/api/people/keywords.csv")
def api_people_csv():
    """Every photo with the named people in it, as a spreadsheet."""
    from .keywords import write_csv
    photos, names = _named_photos()
    out = config.DATA_DIR / "people.csv"
    write_csv(out, photos, names)
    return FileResponse(out, media_type="text/csv",
                        headers={"Content-Disposition": 'attachment; filename="people.csv"'})


@app.post("/api/people/xmp")
def api_people_xmp() -> dict:
    """Write people's names as keywords into XMP sidecars next to the photos.

    Sidecars written by other software (Lightroom keeps edits in them) are
    skipped, never overwritten. The photos themselves are not touched.
    """
    from .keywords import write_sidecars
    photos, names = _named_photos()
    return write_sidecars(photos, names)


@app.post("/api/people/{person_id}/name")
def api_name_person(person_id: int, payload: dict = Body(...)) -> dict:
    store.rename_person(person_id, (payload.get("name") or "").strip() or None)
    return {"ok": True}


def main() -> None:
    import uvicorn
    uvicorn.run(app, host=config.HOST, port=config.PORT, log_level="info")


if __name__ == "__main__":
    main()
