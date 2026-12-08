"""Central configuration for FaceFinder."""
from __future__ import annotations

import os
from pathlib import Path

# ---------------------------------------------------------------- paths
ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.environ.get("FF_DATA_DIR", ROOT / "data"))
DB_PATH = DATA_DIR / "index.db"
THUMB_DIR = DATA_DIR / "thumbs"
FACE_DIR = DATA_DIR / "faces"

# ---------------------------------------------------------------- images
IMAGE_EXTS = {
    ".jpg", ".jpeg", ".jpe", ".png", ".webp", ".bmp",
    ".tif", ".tiff", ".heic", ".heif", ".avif",
}

# Camera RAW. Read through LibRaw (rawpy); indexing prefers the large JPEG
# preview every camera embeds, which is far quicker than demosaicing and is
# plenty for finding and matching faces.
RAW_EXTS = {
    ".cr2", ".cr3", ".crw",      # Canon
    ".nef", ".nrw",              # Nikon
    ".arw", ".srf", ".sr2",      # Sony
    ".raf",                      # Fujifilm
    ".orf",                      # Olympus / OM
    ".rw2",                      # Panasonic
    ".pef",                      # Pentax
    ".srw",                      # Samsung
    ".dng",                      # Adobe / Leica / phones
    ".raw", ".rwl", ".3fr", ".iiq",
}
IMAGE_EXTS |= RAW_EXTS

# ---------------------------------------------------------------- delivery
# One folder per person, written next to the app so they're easy to hand over.
PERSONS_DIR = Path(os.environ.get("FF_PERSONS_DIR", ROOT / "persons"))

# Long edge (px) the photo is decoded to for detection + embedding.
# Big enough that a modest face still yields a sharp 112x112 chip,
# small enough that JPEG decode stays cheap.
WORK_LONG_EDGE = int(os.environ.get("FF_WORK_LONG_EDGE", 1920))

THUMB_LONG_EDGE = 512      # grid thumbnails
THUMB_QUALITY = 80
FACE_CROP_SIZE = 128       # stored face crops (used by results + people view)
FACE_CROP_QUALITY = 82

# ---------------------------------------------------------------- model
MODEL_NAME = os.environ.get("FF_MODEL", "buffalo_l")
EMBED_DIM = 512

# SCRFD input size. 640 is the sweet spot: fastest, and the only size the
# macOS CoreML execution provider handles reliably (larger sizes hit a
# shape-inference bug in onnxruntime's CoreML EP). Small faces are recovered
# with the tiled pass instead of by raising this.
DET_SIZE = int(os.environ.get("FF_DET_SIZE", 640))
DET_THRESH = float(os.environ.get("FF_DET_THRESH", 0.5))

# Tiled detection: 0 = off (one pass over the whole frame), 2 = extra 2x2
# overlapping pass, 3 = 3x3. Each step multiplies detection cost but finds
# progressively smaller faces in crowd shots.
DET_TILES = int(os.environ.get("FF_DET_TILES", 0))
TILE_OVERLAP = 0.20

# Faces smaller than this (px, measured on the working image) are indexed but
# flagged low quality -- their embeddings are unreliable.
MIN_FACE_PX = 28

# ---------------------------------------------------------------- search
# Cosine similarity on L2-normalised ArcFace (w600k_r50) embeddings.
#
# Measured on 189 faces / 24 people from a real shoot in ./asset:
#   same person      min 0.506   median 0.860
#   different person max 0.366   median 0.036
# -- an empty gap between 0.37 and 0.50, and 100% recall with zero false
# matches across 33,356 pairs anywhere in 0.40-0.45.
#
# The default sits below that gap on purpose. Missing a client's photo is the
# problem being solved here; a stray extra face is obvious at a glance in the
# results grid and takes one click to drop.
SIM_STRONG = 0.55     # green  -- certain
SIM_DEFAULT = 0.35    # default cut-off
SIM_LOOSE = 0.28      # amber  -- worth a look
MAX_RESULTS = 500

# ---------------------------------------------------------------- runtime
_CORES = os.cpu_count() or 4

# Threads that decode/resize JPEGs while the model runs. JPEG decode releases
# the GIL, so this genuinely overlaps with inference. Sized to the machine:
# a fixed 4 starved 12-core desktops and oversubscribed dual-core laptops.
LOADER_THREADS = int(os.environ.get("FF_LOADER_THREADS", max(2, min(8, _CORES - 2))))

# ONNX Runtime threads when running on the CPU (0 = let ONNX Runtime decide).
# Roughly one per physical core: os.cpu_count() counts hyper-threads, which
# slow these convolution-heavy models down rather than speeding them up.
CPU_THREADS = int(os.environ.get("FF_CPU_THREADS", max(1, _CORES // 2)))

# Rows written to the database per transaction while indexing. One commit per
# photo meant one fsync per photo -- slow everywhere, very slow on Windows.
COMMIT_EVERY = 50

# Watch folders: re-check indexed folders this often (seconds) and index any
# new or changed photos automatically. Fully local -- it only looks at disk.
WATCH_INTERVAL = int(os.environ.get("FF_WATCH_INTERVAL", 30))

# A face sharper than this (0..1, see engine.face_sharpness) counts as
# in focus; below SHARP_BLURRY it is flagged as blurry in results.
SHARP_GOOD = 0.55
SHARP_BLURRY = 0.25

# Photos of the same person taken within this many seconds of each other in
# the same folder are treated as one burst; "hide bursts" keeps the best one.
BURST_SECONDS = 2.0

HOST = os.environ.get("FF_HOST", "127.0.0.1")
PORT = int(os.environ.get("FF_PORT", 8000))


def ensure_dirs() -> None:
    for d in (DATA_DIR, THUMB_DIR, FACE_DIR):
        d.mkdir(parents=True, exist_ok=True)
