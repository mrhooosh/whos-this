"""Folder scanning and index building.

Decoding a 15 MB JPEG costs about as much as running the models on it, so
decoding happens on a small thread pool that runs ahead of inference. The
model itself is driven from one thread, which keeps CoreML happy and avoids
loading a second 280 MB copy of the weights per process.
"""
from __future__ import annotations

import logging
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

import cv2

from . import config
from .engine import (FaceEngine, crop_face, encode_jpeg, exif_taken, load_image_ex,
                     make_thumb)
from .store import Store, photo_key

log = logging.getLogger("facefinder.indexer")


@dataclass
class Progress:
    state: str = "idle"          # idle | scanning | running | grouping | done | error | cancelled
    total: int = 0
    done: int = 0
    skipped: int = 0
    failed: int = 0
    faces: int = 0
    current: str = ""
    started: float = 0.0
    finished: float = 0.0
    message: str = ""
    roots: list[str] = field(default_factory=list)
    # Seconds spent per stage, summed over photos. Decoding runs on several
    # threads at once, so its total can exceed the wall-clock time; what
    # matters is which stage dominates.
    t_read: float = 0.0
    t_faces: float = 0.0
    t_save: float = 0.0
    watch: bool = False          # started by the folder watcher, not a person
    people: int | None = None    # people found by the grouping that ends a run

    def snapshot(self) -> dict:
        elapsed = (self.finished or time.time()) - self.started if self.started else 0.0
        rate = self.done / elapsed if elapsed > 0 and self.done else 0.0
        remaining = max(0, self.total - self.done - self.skipped)
        return {
            "state": self.state,
            "total": self.total,
            "done": self.done,
            "skipped": self.skipped,
            "failed": self.failed,
            "faces": self.faces,
            "current": self.current,
            "elapsed": round(elapsed, 1),
            "rate": round(rate, 2),
            "eta": round(remaining / rate, 0) if rate > 0 else None,
            "message": self.message,
            "roots": self.roots,
            "timing": self.timing(),
            "watch": self.watch,
            "finished": self.finished,
            "people": self.people,
        }

    def timing(self) -> dict:
        """Average milliseconds per photo for each stage, and the slowest one.

        Reading runs on LOADER_THREADS threads alongside the model, so it only
        slows indexing down when its per-thread cost exceeds the model's.
        """
        n = max(self.done, 1)
        read = self.t_read / n * 1000 / max(config.LOADER_THREADS, 1)
        faces = self.t_faces / n * 1000
        save = self.t_save / n * 1000
        stages = {"reading photos": read, "finding faces": faces, "saving": save}
        slowest = max(stages, key=stages.get) if self.done else None
        return {"read_ms": round(read, 1), "faces_ms": round(faces, 1),
                "save_ms": round(save, 1), "slowest": slowest}


# Folders that are never worth walking into. The Windows/NAS entries show up
# on exFAT drives shared with a PC; the rest are OS or tooling clutter.
SKIP_DIRS = {
    "@eaDir", ".git", "__pycache__", "node_modules", ".venv",
    "$RECYCLE.BIN", "System Volume Information", "RECYCLER",
    "Library", "Applications", ".Trash", ".Trashes", ".Spotlight-V100",
    ".fseventsd", ".DocumentRevisions-V100", ".TemporaryItems",
}


def _norm(p: str | Path) -> str:
    return os.path.normcase(os.path.abspath(str(p)))


def _own_output_dirs() -> set[str]:
    """This app's own folders, resolved.

    Point the indexer at a Desktop that contains this app and it would happily
    index its own thumbnails, face crops, contact sheets -- and every hard link
    under persons/, which would enter each photo again once per person in it.
    """
    out = set()
    for d in (config.DATA_DIR, config.PERSONS_DIR,
              config.THUMB_DIR, config.FACE_DIR, config.DATA_DIR / "sheets"):
        try:
            p = Path(d).expanduser()
            out.add(_norm(p))
            out.add(_norm(p.resolve()))
        except OSError:
            continue
    return out


def scan_folder_stats(root: str | Path,
                      follow_symlinks: bool = False) -> dict[str, tuple[float, int]]:
    """Recursively collect image files with their (mtime, size).

    Walks every subfolder, so pointing this at one messy top-level folder
    picks up everything beneath it, skipping junk and hidden dirs.

    Built on ``os.scandir``: on Windows the directory listing already carries
    each file's size and modification time, so this needs no extra system
    call per photo. The previous version resolved every subfolder and then
    stat()ed every file twice -- slow on USB drives and network shares.

    Always returns absolute paths -- the index outlives the shell it was built
    from, and the server may well be started from somewhere else.
    """
    root = Path(root).expanduser().resolve()
    mine = _own_output_dirs()
    out: dict[str, tuple[float, int]] = {}
    stack = [str(root)]
    while stack:
        here = stack.pop()
        try:
            it = os.scandir(here)
        except OSError:
            continue
        with it:
            for e in it:
                name = e.name
                if name.startswith("."):
                    continue
                try:
                    if e.is_dir(follow_symlinks=follow_symlinks):
                        if name in SKIP_DIRS or _norm(e.path) in mine:
                            continue
                        stack.append(e.path)
                    elif os.path.splitext(name)[1].lower() in config.IMAGE_EXTS:
                        st = e.stat()
                        out[e.path] = (st.st_mtime, st.st_size)
                except OSError:
                    continue
    return out


def scan_folder(root: str | Path, follow_symlinks: bool = False) -> list[str]:
    """Sorted image paths under ``root`` (see scan_folder_stats)."""
    return sorted(scan_folder_stats(root, follow_symlinks))


class Indexer:
    """Builds the index. One instance per process; only one run at a time."""

    def __init__(self, store: Store, engine: FaceEngine) -> None:
        self.store = store
        self.engine = engine
        self.progress = Progress()
        self._cancel = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()

    # ------------------------------------------------------------ control
    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def cancel(self) -> None:
        self._cancel.set()

    def start_async(self, roots: list[str], rescan: bool = False, watch: bool = False) -> bool:
        with self._lock:
            if self.running:
                return False
            self._cancel.clear()
            self._thread = threading.Thread(
                target=self._run_safe, args=(roots, rescan, watch), daemon=True)
            self._thread.start()
            return True

    def _run_safe(self, roots: list[str], rescan: bool, watch: bool = False) -> None:
        try:
            self.run(roots, rescan=rescan, watch=watch)
        except Exception as e:  # pragma: no cover
            log.exception("indexing failed")
            self.progress.state = "error"
            self.progress.message = str(e)
            self.progress.finished = time.time()

    # ------------------------------------------------------------ the work
    def run(self, roots: list[str], rescan: bool = False, verbose: bool = False,
            watch: bool = False) -> Progress:
        p = self.progress
        p.__init__()  # reset counters
        p.watch = watch
        p.state = "scanning"
        p.started = time.time()
        p.roots = [str(Path(r).expanduser().resolve()) for r in roots]

        found: dict[str, tuple[float, int]] = {}
        for r in p.roots:
            if not Path(r).exists():
                p.state = "error"
                p.message = f"folder not found: {r}"
                p.finished = time.time()
                return p
            found.update(scan_folder_stats(r))
        files = sorted(found)

        todo, p.skipped = self._changed(found, rescan)

        p.total = len(files)
        p.state = "running"
        p.message = f"{len(todo)} to process, {p.skipped} already indexed"
        log.info("scan: %d images, %d new/changed, %d unchanged",
                 len(files), len(todo), p.skipped)

        if todo:
            self._process(todo, verbose=verbose)

        # Forget photos that vanished from disk -- but only within the folders
        # this run actually scanned, so other events stay indexed.
        removed = self.store.remove_missing(set(files), roots=p.roots)
        if removed:
            p.message += f", {removed} removed"

        # Remember every folder indexed so far, not just this run's.
        prev = [r for r in (self.store.get_meta("roots", "") or "").splitlines() if r.strip()]
        merged: list[str] = []
        for r in prev + p.roots:
            # Drop a folder already covered by another entry.
            if r in merged or any(r.startswith(m + os.sep) for m in merged):
                continue
            merged = [m for m in merged if not m.startswith(r + os.sep)]
            merged.append(r)
        self.store.set_meta("roots", "\n".join(merged))
        self.store.set_meta("last_index", str(time.time()))
        self.store.load_matrix(force=True)

        # People follow the photos: whenever the set of faces changed (or
        # faces exist but were never grouped), regroup as the last step, so
        # the People tab is ready without anyone pressing a button.
        # Names typed earlier are carried over to the new groups.
        if p.done or removed or self._never_grouped():
            self._group_people()

        p.state = "cancelled" if self._cancel.is_set() else "done"
        p.finished = time.time()
        p.current = ""
        log.info("index %s: %d processed, %d faces, %.1fs",
                 p.state, p.done, p.faces, p.finished - p.started)
        return p

    def _never_grouped(self) -> bool:
        """Faces in the index that have never been through grouping — an
        index built before grouping ran on its own."""
        if self.store.get_meta("people_grouped"):
            return False
        return bool(self.store.stats().get("faces"))

    def _group_people(self) -> None:
        from .search import cluster_people

        p = self.progress
        p.state = "grouping"
        p.current = "grouping faces into people…"
        try:
            res = cluster_people(
                self.store,
                progress=lambda done, n: setattr(
                    p, "current", f"grouping faces into people — {done:,} of {n:,}"))
            p.people = int(res.get("people", 0))
            p.message += f", {p.people} people"
        except Exception:                       # never lose an index run to this
            log.exception("grouping people failed")
            p.message += ", grouping people failed — try Regroup on the People tab"

    def _changed(self, found: dict[str, tuple[float, int]],
                 rescan: bool = False) -> tuple[list[str], int]:
        """Which of ``found`` are new or modified since they were indexed."""
        if rescan:
            return sorted(found), 0
        known = self.store.get_known_files()
        todo, same = [], 0
        for f in sorted(found):
            mtime, size = found[f]
            prev = known.get(f)
            if prev and abs(prev[0] - mtime) < 1e-6 and prev[1] == size:
                same += 1
            else:
                todo.append(f)
        return todo, same

    def pending(self, roots: list[str]) -> tuple[int, int]:
        """(new or changed photos, photos gone from disk) under ``roots``.

        Cheap: one directory walk and one query, no image is opened. The
        folder watcher calls this and only starts a run when it is non-zero.
        """
        found: dict[str, tuple[float, int]] = {}
        for r in roots:
            if Path(r).is_dir():
                found.update(scan_folder_stats(r))
        todo, _ = self._changed(found)
        prefixes = tuple(str(Path(r).expanduser().resolve()) + os.sep for r in roots
                         if Path(r).is_dir())
        gone = sum(1 for f in self.store.get_known_files()
                   if f.startswith(prefixes) and f not in found) if prefixes else 0
        return len(todo), gone

    def _process(self, files: list[str], verbose: bool = False) -> None:
        p = self.progress

        def load(path: str):
            t0 = time.perf_counter()
            try:
                st = os.stat(path)
            except OSError:
                return path, None, None, 0.0
            img, ow, oh = load_image_ex(path)
            if img is None:
                return path, None, st, time.perf_counter() - t0
            # Encode the grid thumbnail here -- it parallelises with inference.
            thumb = encode_jpeg(make_thumb(img), config.THUMB_QUALITY)
            taken = exif_taken(path)
            return path, (img, ow, oh, thumb, taken), st, time.perf_counter() - t0

        with ThreadPoolExecutor(max_workers=config.LOADER_THREADS) as pool:
            since_commit = 0
            for path, payload, st, t_read in pool.map(load, files):
                if self._cancel.is_set():
                    break
                p.current = os.path.basename(path)
                p.t_read += t_read

                if payload is None or st is None:
                    p.failed += 1
                    p.done += 1
                    continue

                img, ow, oh, thumb, taken = payload
                t0 = time.perf_counter()
                try:
                    faces = self.engine.analyse(img)
                except Exception as e:
                    log.warning("inference failed on %s: %s", path, e)
                    p.failed += 1
                    p.done += 1
                    continue
                t1 = time.perf_counter()
                p.t_faces += t1 - t0

                photo_id = self.store.add_photo(
                    path=path, mtime=st.st_mtime, size=st.st_size,
                    width=ow, height=oh,
                    work_w=img.shape[1], work_h=img.shape[0],
                    faces=faces, taken=taken, commit=False,
                )
                if thumb:
                    self.store.put_media(f"t:{photo_key(path)}", thumb)

                # Face crops power the results view and the People page.
                # face_ids come back in insertion order, so they line up with
                # `faces` exactly -- no re-sorting, which could mismatch a crop
                # to the wrong id when two faces are the same size.
                if faces:
                    for fid, f in zip(self.store.face_ids_for_photo(photo_id), faces):
                        data = encode_jpeg(crop_face(img, f.bbox), config.FACE_CROP_QUALITY)
                        if data:
                            self.store.put_media(f"f:{fid}", data)

                since_commit += 1
                if since_commit >= config.COMMIT_EVERY:
                    self.store.commit()
                    since_commit = 0
                p.t_save += time.perf_counter() - t1

                p.faces += len(faces)
                p.done += 1
                if verbose and p.done % 25 == 0:
                    el = time.time() - p.started
                    print(f"  {p.done}/{len(files)}  {p.faces} faces  "
                          f"{p.done/el:.1f} img/s", flush=True)
            self.store.commit()


class FolderWatcher:
    """Index new photos as they land in already-indexed folders.

    Made for shooting an event while delivering it: tethered or card-dumped
    photos appear in the folder and become searchable within a minute, with
    no button to press. Fully local -- it polls the disk, nothing else.

    Polling rather than OS file events is deliberate: it needs no extra
    dependency, works the same on macOS, Windows, USB drives and network
    shares (where file events are unreliable), and the check is cheap -- one
    directory walk, no image opened -- because unchanged files are skipped by
    size and modification time.
    """

    def __init__(self, indexer: Indexer, store: Store,
                 interval: float = config.WATCH_INTERVAL) -> None:
        self.indexer = indexer
        self.store = store
        self.interval = max(5.0, float(interval))
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.last_check = 0.0
        self.last_found = 0

    @property
    def enabled(self) -> bool:
        return self.store.get_meta("watch", "0") == "1"

    def set_enabled(self, on: bool) -> None:
        self.store.set_meta("watch", "1" if on else "0")

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True, name="watcher")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def check_once(self) -> int:
        """Start an index run if anything changed. Returns photos to process."""
        if self.indexer.running:
            return 0
        roots = [r for r in (self.store.get_meta("roots", "") or "").splitlines()
                 if r.strip() and Path(r).is_dir()]
        if not roots:
            return 0
        new, gone = self.indexer.pending(roots)
        self.last_check = time.time()
        self.last_found = new
        if new or gone:
            log.info("watch: %d new/changed, %d removed -- indexing", new, gone)
            self.indexer.start_async(roots, watch=True)
        return new

    def status(self) -> dict:
        return {"enabled": self.enabled, "interval": self.interval,
                "last_check": self.last_check, "last_found": self.last_found}

    def _loop(self) -> None:
        while not self._stop.wait(self.interval):
            if not self.enabled:
                continue
            try:
                self.check_once()
            except Exception:  # pragma: no cover - never let the watcher die
                log.exception("folder watch check failed")
