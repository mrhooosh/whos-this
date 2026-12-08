#!/usr/bin/env python3
"""FaceFinder command line.

    ./ff.py index  ./asset            build/update the index
    ./ff.py serve                     start the local web app
    ./ff.py search face.jpg           search from the terminal
    ./ff.py cluster                   group everyone into people
    ./ff.py stats                     what's in the index
    ./ff.py doctor                    check this machine's setup (paste into bug reports)
    ./ff.py bench ./asset             measure speed, step by step, on your photos
"""
from __future__ import annotations

import argparse
import logging
import shutil
import sys
import time
from pathlib import Path

from facefinder import config


def _engine(args):
    from facefinder.engine import FaceEngine
    tiles = getattr(args, "tiles", config.DET_TILES)
    det = getattr(args, "det_size", config.DET_SIZE)
    print(f"loading models (det_size={det}, tiles={tiles or 'off'}) ...", flush=True)
    t = time.time()
    e = FaceEngine(det_size=det, tiles=tiles)
    print(f"ready in {time.time()-t:.1f}s on {e.provider_name}\n", flush=True)
    if e.provider_name == "CPU":
        print("  (running on CPU — indexing will be slower)\n", flush=True)
    return e


def cmd_index(args) -> int:
    from facefinder.indexer import Indexer
    from facefinder.store import Store

    store = Store()
    ix = Indexer(store, _engine(args))
    p = ix.run([str(Path(r).expanduser()) for r in args.folders],
               rescan=args.rescan, verbose=True)

    if p.state == "error":
        print(f"ERROR: {p.message}", file=sys.stderr)
        return 1
    el = max(p.finished - p.started, 1e-6)
    print(f"\n{p.state}: {p.done} processed, {p.skipped} unchanged, "
          f"{p.failed} failed, {p.faces} faces in {el:.1f}s "
          f"({p.done/el:.1f} img/s)")
    s = store.stats()
    print(f"index now holds {s['photos']} photos / {s['faces']} faces / "
          f"{s['people']} people")
    return 0


def cmd_search(args) -> int:
    import numpy as np
    from facefinder import search as search_mod
    from facefinder.store import Store

    store = Store()
    engine = _engine(args)
    img, faces = engine.analyse_path(args.query)
    if img is None:
        print(f"cannot read {args.query}", file=sys.stderr)
        return 1
    if not faces:
        print("no face found in the query image", file=sys.stderr)
        return 1
    if len(faces) > 1:
        print(f"note: {len(faces)} faces in the query; using the largest "
              f"({int(faces[0].width)}px wide)")

    res = search_mod.search(store, faces[0].embedding[None, :],
                            threshold=args.threshold, limit=args.limit)
    print(f"searched {res['searched_faces']} faces in {res['took_ms']}ms -- "
          f"{res['total_matches']} photos at threshold {args.threshold}\n")
    for r in res["results"]:
        print(f"  {r['score']:.3f}  {r['confidence']:<6}  {r['path']}")

    if args.copy_to and res["results"]:
        dest = Path(args.copy_to).expanduser()
        dest.mkdir(parents=True, exist_ok=True)
        n = 0
        for r in res["results"]:
            src = Path(r["path"])
            if src.exists():
                shutil.copy2(src, dest / src.name)
                n += 1
        print(f"\ncopied {n} photos -> {dest}")

    if not res["results"]:
        print("  (nothing above the threshold -- try --threshold 0.28)")
    return 0


def cmd_sheet(args) -> int:
    import time
    from facefinder.contact import SheetOptions, build_sheets

    src = Path(args.folder).expanduser()
    ext = ".pdf" if args.pdf else ".jpg"
    out = Path(args.out).expanduser() if args.out else src.parent / f"{src.name}-contact{ext}"
    opts = SheetOptions(
        cols=args.cols, rows=args.rows, dpi=args.dpi, page=args.page,
        watermark="" if args.no_watermark else args.watermark,
        wm_opacity=args.wm_opacity, captions=not args.no_captions,
        quality=args.quality, title=args.title, split=args.split,
    )

    t = time.time()
    last = [0]

    def prog(done, total):
        if done - last[0] >= 25 or done == total:
            last[0] = done
            el = time.time() - t
            print(f"  {done}/{total}  {done/max(el,1e-6):.1f} img/s", flush=True)

    print(f"building contact sheets from {src} ...", flush=True)
    try:
        res = build_sheets(src, out, opts, recursive=not args.no_recursive,
                           progress=prog, threads=args.threads)
    except ValueError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 1

    print(f"\n{res['photos']} photos -> {res['pages']} page(s), "
          f"{res['per_page']} per page")
    print(f"each photo ~{res['photo_px'][0]}x{res['photo_px'][1]} px "
          f"on {res['page_px'][0]}x{res['page_px'][1]} px pages ({opts.dpi} dpi)")
    if len(res["files"]) > 1:
        print(f"{res['size_mb']} MB across {len(res['files'])} files -> {res['output']}")
        for f in res["files"][:4]:
            print(f"    {Path(f).name}")
        if len(res["files"]) > 4:
            print(f"    … and {len(res['files']) - 4} more")
    else:
        print(f"{res['size_mb']} MB -> {res['output']}")
    print(f"done in {time.time()-t:.1f}s")
    return 0


def cmd_cluster(args) -> int:
    from facefinder import search as search_mod
    from facefinder.store import Store

    store = Store()
    print("clustering faces into people ...", flush=True)
    out = search_mod.cluster_people(store, threshold=args.threshold,
                                    min_face_px=args.min_face)
    print(f"{out['people']} people from {out['clustered']}/{out['considered']} "
          f"faces in {out['took_s']}s")
    return 0


def cmd_stats(args) -> int:
    from facefinder.store import Store
    s = Store().stats()
    print(f"photos           : {s['photos']}")
    print(f"  with faces     : {s['photos_with_faces']}")
    print(f"faces            : {s['faces']}")
    print(f"people (clusters): {s['people']}")
    if s["roots"]:
        print("indexed folders  :")
        for r in s["roots"].splitlines():
            print(f"  {r}")
    print(f"database         : {config.DB_PATH}")
    return 0


def cmd_doctor(args) -> int:
    from facefinder import doctor
    engine = None
    if not args.quick:
        try:
            engine = _engine(args)
        except Exception as e:
            print(f"the face engine did not load: {e}\n")
    checks = doctor.run_checks(engine)
    print(doctor.report(checks))
    bad = [c for c in checks if c["status"] == doctor.FAIL]
    print("\nall good." if not bad else f"\n{len(bad)} problem(s) found -- see the -> lines.")
    return 1 if bad else 0


def cmd_bench(args) -> int:
    """Time each indexing step on real photos, without touching the index."""
    from facefinder.engine import crop_face, encode_jpeg, load_image_ex, make_thumb
    from facefinder.indexer import scan_folder

    files = scan_folder(Path(args.folder).expanduser())[: args.n]
    if not files:
        print("no images found in that folder", file=sys.stderr)
        return 1
    engine = _engine(args)
    # One untimed photo first: the first inference pays one-off setup costs.
    img0, _, _ = load_image_ex(files[0])
    if img0 is not None:
        engine.analyse(img0)

    t_read = t_faces = t_save = 0.0
    n = faces = 0
    for f in files:
        t0 = time.perf_counter()
        img, _, _ = load_image_ex(f)
        t1 = time.perf_counter()
        if img is None:
            continue
        found = engine.analyse(img)
        t2 = time.perf_counter()
        encode_jpeg(make_thumb(img), config.THUMB_QUALITY)
        for fc in found:
            encode_jpeg(crop_face(img, fc.bbox), config.FACE_CROP_QUALITY)
        t3 = time.perf_counter()
        t_read += t1 - t0
        t_faces += t2 - t1
        t_save += t3 - t2
        n += 1
        faces += len(found)

    if not n:
        print("none of those photos could be read", file=sys.stderr)
        return 1
    ms = lambda t: t / n * 1000
    threads = config.LOADER_THREADS
    # Reading runs on `threads` threads in parallel with the model, so the
    # pipeline runs at the pace of whichever side is slower.
    per_photo = max(ms(t_read) / threads, ms(t_faces) + ms(t_save))
    print(f"{n} photos, {faces} faces, running on {engine.provider_name}\n")
    print(f"  read + decode   {ms(t_read):7.1f} ms/photo  (on {threads} threads in parallel)")
    print(f"  find faces      {ms(t_faces):7.1f} ms/photo")
    print(f"  thumbnails      {ms(t_save):7.1f} ms/photo")
    print(f"\n  expected speed  ~{1000 / per_photo:.1f} photos/sec "
          f"-> 10,000 photos in ~{10000 * per_photo / 60000:.0f} min")
    slow = max([("reading photos", ms(t_read) / threads), ("finding faces", ms(t_faces)),
                ("thumbnails", ms(t_save))], key=lambda kv: kv[1])[0]
    print(f"  slowest step    {slow}")
    if slow == "reading photos":
        print("\n  tip: photos on a USB/network drive read slowly; copy the event to the\n"
              "  internal disk first. On Windows, exclude the folder from antivirus scanning.")
    elif engine.provider_name == "CPU":
        print("\n  tip: the model is running on the CPU. Run `ff.py doctor` to see why\n"
              "  the GPU is not used.")
    return 0


def cmd_serve(args) -> int:
    import uvicorn
    host, port = args.host, args.port
    print(f"\n  FaceFinder -> http://{host}:{port}\n")
    uvicorn.run("facefinder.server:app", host=host, port=port, log_level="info")
    return 0


def main() -> int:
    logging.basicConfig(level=logging.WARNING,
                        format="%(levelname)s %(name)s: %(message)s")
    ap = argparse.ArgumentParser(
        prog="ff.py", description="FaceFinder -- local face search for photographers",
        formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)

    def add_model_flags(p):
        p.add_argument("--det-size", type=int, default=config.DET_SIZE,
                       help="detector input size (default 640)")
        p.add_argument("--tiles", type=int, default=config.DET_TILES,
                       help="extra NxN tiled pass to catch small faces in "
                            "crowd shots (0=off, 2=2x2, 3=3x3)")

    pi = sub.add_parser("index", help="scan folders and build the index")
    pi.add_argument("folders", nargs="+")
    pi.add_argument("--rescan", action="store_true",
                    help="re-process files even if unchanged")
    add_model_flags(pi)
    pi.set_defaults(func=cmd_index)

    ps = sub.add_parser("search", help="find a person's photos")
    ps.add_argument("query", help="photo containing the face to look for")
    ps.add_argument("--threshold", type=float, default=config.SIM_DEFAULT)
    ps.add_argument("--limit", type=int, default=config.MAX_RESULTS)
    ps.add_argument("--copy-to", help="copy matching originals into this folder")
    add_model_flags(ps)
    ps.set_defaults(func=cmd_search)

    ph = sub.add_parser("sheet", help="build watermarked contact sheets for client selection")
    ph.add_argument("folder", help="folder of photos")
    ph.add_argument("--out", help="output path; extension picks the format "
                    "(default: <folder>-contact.jpg, one JPG per page)")
    ph.add_argument("--pdf", action="store_true",
                    help="produce a single multi-page PDF instead of JPG pages")
    ph.add_argument("--cols", type=int, default=4)
    ph.add_argument("--rows", type=int, default=5)
    ph.add_argument("--dpi", type=int, default=400,
                    help="page resolution; 400 keeps detail for zooming, "
                         "300 makes smaller files (default 400)")
    ph.add_argument("--page", default="a4", choices=sorted(["a4", "a3", "letter", "tabloid"]))
    ph.add_argument("--watermark", default="TEST")
    ph.add_argument("--wm-opacity", type=int, default=70, help="0-255 (default 70)")
    ph.add_argument("--no-watermark", action="store_true")
    ph.add_argument("--no-captions", action="store_true", help="hide filenames")
    ph.add_argument("--no-recursive", action="store_true", help="skip subfolders")
    ph.add_argument("--title", help="heading printed on every page")
    ph.add_argument("--split", type=int, default=0,
                    help="pages per PDF; splits big events into parts (0 = one file)")
    ph.add_argument("--quality", type=int, default=92)
    ph.add_argument("--threads", type=int, default=4)
    ph.set_defaults(func=cmd_sheet)

    pc = sub.add_parser("cluster", help="group all faces into people")
    pc.add_argument("--threshold", type=float, default=0.55)
    pc.add_argument("--min-face", type=float, default=40.0)
    pc.set_defaults(func=cmd_cluster)

    pt = sub.add_parser("stats", help="show index contents")
    pt.set_defaults(func=cmd_stats)

    pd = sub.add_parser("doctor", help="check this machine's setup")
    pd.add_argument("--quick", action="store_true", help="skip loading the face models")
    add_model_flags(pd)
    pd.set_defaults(func=cmd_doctor)

    pb = sub.add_parser("bench", help="measure indexing speed step by step")
    pb.add_argument("folder")
    pb.add_argument("-n", type=int, default=40, help="photos to time (default 40)")
    add_model_flags(pb)
    pb.set_defaults(func=cmd_bench)

    pv = sub.add_parser("serve", help="run the local web app")
    pv.add_argument("--host", default=config.HOST)
    pv.add_argument("--port", type=int, default=config.PORT)
    pv.set_defaults(func=cmd_serve)

    args = ap.parse_args()
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
