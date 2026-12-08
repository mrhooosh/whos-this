"""Face detection + embedding.

Wraps InsightFace's buffalo_l pack (SCRFD detector + ArcFace w600k_r50
recogniser) behind a small API, adding:

  * fast EXIF-correct image loading with libjpeg DCT downscaling
  * GPU acceleration where the machine has it -- CoreML on Apple Silicon,
    DirectML on any Windows GPU, CUDA when present -- with automatic CPU
    fallback if the accelerator turns out to be broken for these graphs
  * optional tiled detection so small faces in crowd shots are still found
"""
from __future__ import annotations

import contextlib
import io
import logging
import os
import threading
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageOps

from . import config

log = logging.getLogger("facefinder.engine")

# Optional HEIC/HEIF support (iPhone photos).
try:
    import pillow_heif

    pillow_heif.register_heif_opener()
    HEIF_OK = True
except Exception:  # pragma: no cover
    HEIF_OK = False

Image.MAX_IMAGE_PIXELS = None  # event panoramas can be huge; we trust our own files


# ------------------------------------------------------------------ loading
def _load_raw(path: str | Path, long_edge: int) -> Image.Image | None:
    """Open a camera RAW, preferring the embedded preview.

    Every camera writes a large JPEG preview inside the RAW. Decoding that is
    milliseconds; demosaicing the sensor data is seconds, which across a
    10,000-frame event is the difference between minutes and most of a day.
    The preview is the same picture, so for finding and matching faces it is
    all we need. Only fall back to a real develop when there is no usable one.
    """
    try:
        import rawpy
    except ImportError:
        log.warning("RAW file %s needs rawpy: pip install rawpy", path)
        return None

    try:
        with rawpy.imread(str(path)) as raw:
            im = None
            try:
                thumb = raw.extract_thumb()
                if thumb.format == rawpy.ThumbFormat.JPEG:
                    im = Image.open(io.BytesIO(thumb.data))
                    im.draft("RGB", (long_edge, long_edge))
                    im = im.convert("RGB")
                elif thumb.format == rawpy.ThumbFormat.BITMAP:
                    im = Image.fromarray(thumb.data)
            except Exception:
                im = None

            # Some bodies embed only a postage stamp; develop instead.
            if im is None or max(im.size) < long_edge * 0.75:
                rgb = raw.postprocess(use_camera_wb=True, half_size=True,
                                      no_auto_bright=False, output_bps=8)
                im = Image.fromarray(rgb)
            im.load()          # materialise before the RawPy handle closes
            return im
    except Exception as e:
        log.warning("cannot read RAW %s: %s", path, e)
        return None


def load_image_ex(
    path: str | Path, long_edge: int = config.WORK_LONG_EDGE
) -> tuple[np.ndarray | None, int, int]:
    """Decode an image to BGR, capped at ``long_edge``. Returns (img, ow, oh).

    Uses PIL's ``draft`` so JPEGs are decoded straight to a 1/2, 1/4 or 1/8
    scale by libjpeg -- far cheaper than decoding full size and resizing.
    EXIF orientation is applied, which matters: a portrait frame stored
    rotated will not be detected as a face if the tag is ignored.

    ``ow``/``oh`` are the true full-resolution dimensions after orientation,
    so bounding boxes can be mapped back onto the original file.
    """
    try:
        scale = 1
        is_raw = (isinstance(path, (str, Path))
                  and Path(path).suffix.lower() in config.RAW_EXTS)
        if is_raw:
            im = _load_raw(path, long_edge)
            if im is None:
                return None, 0, 0
            ow, oh = im.size
        else:
            im = Image.open(path)
            ow, oh = im.size
            if not ow or not oh:
                return None, 0, 0

            # Pick the largest DCT reduction that still leaves us >= long_edge.
            scale = 1
            while max(ow, oh) / (scale * 2) >= long_edge and scale < 8:
                scale *= 2
            if scale > 1:
                im.draft("RGB", (max(1, ow // scale), max(1, oh // scale)))

        im = ImageOps.exif_transpose(im)
        im = im.convert("RGB")

        # An orientation tag may have swapped the axes.
        if scale > 1 or im.size != (ow, oh):
            sw, sh = im.size
            if (sw > sh) != (ow > oh):
                ow, oh = oh, ow

        # draft() only reduces in powers of two, so the result usually
        # overshoots the target a little (4608 -> 2304 for a 1920 target).
        # Resizing that last stretch would cost time and soften every face
        # chip for no benefit, so anything within 1.4x is kept as decoded.
        w, h = im.size
        if max(w, h) > long_edge * 1.4:
            r = long_edge / max(w, h)
            im = im.resize((max(1, round(w * r)), max(1, round(h * r))), Image.BILINEAR)

        return np.asarray(im)[:, :, ::-1].copy(), ow, oh  # RGB -> BGR
    except Exception as e:
        log.warning("cannot read %s: %s", path, e)
        return None, 0, 0


def exif_taken(path: str | Path) -> float | None:
    """When the photo was taken, from EXIF, as a Unix timestamp (local time).

    Used to spot bursts: several frames of the same moment. File modification
    times are a poor stand-in -- copying a card often rewrites them all to the
    same second. Only the header is read, so this is cheap. RAW files and
    images without EXIF return None and the caller falls back to mtime.
    """
    import datetime as _dt
    try:
        with Image.open(path) as im:
            ex = im.getexif()
            raw = ex.get_ifd(0x8769).get(36867) or ex.get(306)   # DateTimeOriginal / DateTime
            if not raw:
                return None
            ts = _dt.datetime.strptime(str(raw).strip("\x00 ")[:19], "%Y:%m:%d %H:%M:%S")
            sub = ex.get_ifd(0x8769).get(37521)                   # SubSecTimeOriginal
            frac = float(f"0.{str(sub).strip()}") if sub and str(sub).strip().isdigit() else 0.0
            return ts.timestamp() + frac
    except Exception:
        return None


def load_image(path: str | Path, long_edge: int = config.WORK_LONG_EDGE) -> np.ndarray | None:
    return load_image_ex(path, long_edge)[0]


def load_image_from_bytes(data: bytes, long_edge: int = config.WORK_LONG_EDGE) -> np.ndarray | None:
    return load_image(io.BytesIO(data), long_edge)


# ------------------------------------------------------------------ geometry
def nms(boxes: np.ndarray, scores: np.ndarray, thresh: float = 0.4) -> list[int]:
    """Plain IoU non-maximum suppression. boxes = [[x1,y1,x2,y2], ...]."""
    if len(boxes) == 0:
        return []
    x1, y1, x2, y2 = boxes[:, 0], boxes[:, 1], boxes[:, 2], boxes[:, 3]
    areas = (x2 - x1 + 1) * (y2 - y1 + 1)
    order = scores.argsort()[::-1]
    keep: list[int] = []
    while order.size > 0:
        i = order[0]
        keep.append(int(i))
        xx1 = np.maximum(x1[i], x1[order[1:]])
        yy1 = np.maximum(y1[i], y1[order[1:]])
        xx2 = np.minimum(x2[i], x2[order[1:]])
        yy2 = np.minimum(y2[i], y2[order[1:]])
        w = np.maximum(0.0, xx2 - xx1 + 1)
        h = np.maximum(0.0, yy2 - yy1 + 1)
        inter = w * h
        iou = inter / (areas[i] + areas[order[1:]] - inter)
        order = order[1:][iou <= thresh]
    return keep


def _pick_providers(det_size: int, prefer_accelerator: bool = True) -> list[str]:
    """Choose the fastest ONNX Runtime backend this machine actually offers.

    CoreML on Apple Silicon, DirectML on Windows GPUs, CUDA where present,
    and plain CPU everywhere else. CoreML is skipped above det_size 640: its
    shape inference mis-handles SCRFD's dynamic outputs at larger inputs, so
    the session builds and then fails at run time.
    """
    cpu = ["CPUExecutionProvider"]
    if not prefer_accelerator:
        return cpu
    try:
        import onnxruntime as ort
        have = set(ort.get_available_providers())
    except Exception:
        return cpu

    for name in ("CUDAExecutionProvider", "DmlExecutionProvider", "CoreMLExecutionProvider"):
        if name not in have:
            continue
        if name == "CoreMLExecutionProvider" and det_size > 640:
            continue
        return [name] + cpu
    return cpu


def _session_options(providers: list[str]):
    """ONNX Runtime session options tuned for the chosen backend.

    InsightFace builds its sessions with no options at all, which hurts most
    on Windows:

      * DirectML requires memory-pattern optimisation off and sequential
        execution. With the defaults, session creation or the first run fails
        on many drivers, the warm-up probe catches it, and the whole app
        quietly drops to the CPU -- the classic "it's so slow on Windows".
      * On CPU, ONNX Runtime's default thread count can pick logical cores
        (hyper-threads), which is slower for these convolution-heavy graphs
        than one thread per physical core.
    """
    import onnxruntime as ort

    so = ort.SessionOptions()
    so.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
    so.log_severity_level = 3          # errors only; DirectML warns a lot
    if providers and providers[0] == "DmlExecutionProvider":
        so.enable_mem_pattern = False
        so.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
    elif providers and providers[0] == "CPUExecutionProvider":
        threads = config.CPU_THREADS
        if threads > 0:
            so.intra_op_num_threads = threads
    return so


@contextlib.contextmanager
def _patched_sessions(providers: list[str]):
    """Make InsightFace pass our SessionOptions to every session it builds.

    ``insightface.model_zoo.get_model`` forwards only providers and
    provider_options to ``InferenceSession``, so there is no supported way to
    hand it session options. Wrapping the session class for the duration of
    model loading is the least invasive fix and leaves the library untouched.
    """
    try:
        from insightface.model_zoo import model_zoo as mz
    except Exception:
        yield
        return

    cls = mz.PickableInferenceSession
    original = cls.__init__
    so = _session_options(providers)

    def init(self, model_path, **kwargs):
        kwargs.setdefault("sess_options", so)
        original(self, model_path, **kwargs)

    cls.__init__ = init
    try:
        yield
    finally:
        cls.__init__ = original


@dataclass
class DetectedFace:
    bbox: np.ndarray        # [x1,y1,x2,y2] on the working image
    kps: np.ndarray         # [5,2] landmarks
    det_score: float
    embedding: np.ndarray   # [512] L2-normalised
    chip: np.ndarray | None = None  # aligned 112x112 BGR crop
    sharpness: float = 0.0  # 0..1, from the aligned chip; drives "best shot"

    @property
    def width(self) -> float:
        return float(self.bbox[2] - self.bbox[0])

    @property
    def height(self) -> float:
        return float(self.bbox[3] - self.bbox[1])


# ------------------------------------------------------------------ engine
class FaceEngine:
    """Thread-safe wrapper around the detector + recogniser."""

    def __init__(
        self,
        det_size: int = config.DET_SIZE,
        det_thresh: float = config.DET_THRESH,
        tiles: int = config.DET_TILES,
        prefer_accelerator: bool = True,
        fallback_reason: str | None = None,
    ) -> None:
        from insightface.app import FaceAnalysis

        self.det_size = det_size
        self.det_thresh = det_thresh
        self.tiles = tiles
        self._lock = threading.Lock()
        # Why the GPU is not in use, when it was available but failed. Shown
        # in the status bar and by `ff.py doctor`, so a slow CPU run is never
        # a mystery again.
        self.fallback_reason = fallback_reason

        providers = _pick_providers(det_size, prefer_accelerator=prefer_accelerator)

        # The 106-point landmark net is loaded but never run during indexing --
        # it only powers the face-scan visual for a query photo, where one
        # extra forward pass costs nothing.
        try:
            with contextlib.redirect_stdout(io.StringIO()), _patched_sessions(providers):
                app = FaceAnalysis(
                    name=config.MODEL_NAME,
                    providers=providers,
                    allowed_modules=["detection", "recognition", "landmark_2d_106"],
                )
                app.prepare(ctx_id=0, det_size=(det_size, det_size), det_thresh=det_thresh)
        except Exception as e:
            if providers[0] == "CPUExecutionProvider":
                raise
            # Building the accelerated session itself can fail (DirectML on an
            # old driver, for one); CPU always works.
            name = providers[0].replace("ExecutionProvider", "")
            log.warning("%s session failed (%s); falling back to CPU", name, str(e)[:160])
            self.__init__(det_size, det_thresh, tiles, prefer_accelerator=False,
                          fallback_reason=f"{name} could not start: {str(e)[:160]}")
            return

        self.app = app
        self.det = app.models["detection"]
        self.rec = app.models["recognition"]
        self.lmk = app.models.get("landmark_2d_106")
        self.providers = providers
        raw = providers[0].replace("ExecutionProvider", "")
        # What people recognise, not what onnxruntime calls it.
        self.provider_name = {"Dml": "DirectML GPU", "CUDA": "NVIDIA GPU",
                              "CoreML": "CoreML", "CPU": "CPU"}.get(raw, raw)
        # CoreML recompiles the recogniser for every new batch size (see
        # analyse()), so it gets one face per call. Every other backend is
        # fastest with all of a photo's faces in one call -- on a GPU each
        # call is a round trip, and a 20-face group shot was paying for 20.
        self.batch_faces = raw != "CoreML"

        self._verify()

    def _verify(self) -> None:
        """Smoke-test and warm every model; drop to CPU if the GPU misbehaves.

        The first inference through an accelerated session pays a one-off
        compile cost -- about 4s for CoreML here. Warming all three nets at
        load time moves that cost into startup instead of the user's first
        search, which would otherwise stall for seconds for no visible reason.

        It doubles as the safety net: a GPU backend that builds a session
        happily and then fails at run time (CoreML and DirectML both can,
        depending on driver and model) is caught here, on a blank probe image,
        rather than part-way through indexing someone's event.
        """
        probe = np.full((640, 480, 3), 127, np.uint8)
        try:
            with self._lock:
                self.det.detect(probe, max_num=0)
                # Recognition: a blank 112x112 chip is enough to compile it.
                self.rec.get_feat([np.zeros((112, 112, 3), np.uint8)])
                if self.lmk is not None:
                    from insightface.app.common import Face
                    self.lmk.get(probe, Face(
                        bbox=np.array([160.0, 120.0, 480.0, 440.0], np.float32),
                        kps=np.array([[240, 220], [400, 220], [320, 300],
                                      [260, 370], [380, 370]], np.float32),
                        det_score=1.0))
        except Exception as e:
            # Any accelerator can be present but broken for these graphs; CPU
            # always works, so drop to it rather than failing to start.
            if self.provider_name != "CPU":
                log.warning("%s failed (%s); falling back to CPU",
                            self.provider_name, str(e)[:120])
                self.__init__(self.det_size, self.det_thresh, self.tiles,
                              prefer_accelerator=False,
                              fallback_reason=f"{self.provider_name} failed its "
                                              f"warm-up test: {str(e)[:160]}")
            else:
                raise

    # -------------------------------------------------------------- detect
    def _detect_raw(self, img: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        with self._lock:
            bboxes, kpss = self.det.detect(img, max_num=0, metric="default")
        if bboxes is None or len(bboxes) == 0:
            return np.zeros((0, 5), np.float32), np.zeros((0, 5, 2), np.float32)
        return bboxes, kpss

    def _detect_tiled(self, img: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """Whole-frame pass plus an n x n overlapping pass.

        Each tile is detected at the same det_size, so a 2x2 grid doubles the
        effective resolution -- which is how we reach small faces without
        raising det_size (and without tripping the CoreML shape bug).
        """
        all_b, all_k = [], []
        b, k = self._detect_raw(img)
        if len(b):
            all_b.append(b)
            all_k.append(k)

        n = self.tiles
        if n >= 2:
            H, W = img.shape[:2]
            ov = config.TILE_OVERLAP
            th, tw = H / n, W / n
            for r in range(n):
                for c in range(n):
                    y0 = max(0, int(r * th - th * ov))
                    y1 = min(H, int((r + 1) * th + th * ov))
                    x0 = max(0, int(c * tw - tw * ov))
                    x1 = min(W, int((c + 1) * tw + tw * ov))
                    tile = img[y0:y1, x0:x1]
                    if tile.shape[0] < 64 or tile.shape[1] < 64:
                        continue
                    tb, tk = self._detect_raw(tile)
                    if not len(tb):
                        continue
                    tb = tb.copy()
                    tk = tk.copy()
                    tb[:, [0, 2]] += x0
                    tb[:, [1, 3]] += y0
                    tk[:, :, 0] += x0
                    tk[:, :, 1] += y0
                    all_b.append(tb)
                    all_k.append(tk)

        if not all_b:
            return np.zeros((0, 5), np.float32), np.zeros((0, 5, 2), np.float32)

        bboxes = np.vstack(all_b)
        kpss = np.vstack(all_k)
        keep = nms(bboxes[:, :4], bboxes[:, 4], thresh=0.35)
        return bboxes[keep], kpss[keep]

    # -------------------------------------------------------------- embed
    def analyse(self, img: np.ndarray, want_chips: bool = False) -> list[DetectedFace]:
        """Detect every face in a BGR image and embed them in one batch."""
        from insightface.utils import face_align

        if img is None or img.size == 0:
            return []

        bboxes, kpss = self._detect_tiled(img) if self.tiles >= 2 else self._detect_raw(img)
        if len(bboxes) == 0:
            return []

        chips = [face_align.norm_crop(img, landmark=kpss[i], image_size=112)
                 for i in range(len(bboxes))]

        # On CoreML: one chip per call, deliberately.
        #
        # The CoreML execution provider recompiles the recogniser whenever the
        # batch dimension changes, and does not cache it: measured here, a
        # batch of 2 costs ~3.2s *every* call while a batch of 1 costs ~0.004s.
        # Feeding a fixed batch of 1 keeps a single compiled graph hot, so a
        # group shot with five faces takes ~20ms instead of several seconds.
        #
        # Everywhere else, batch: one call per 32 faces instead of one per face.
        with self._lock:
            if self.batch_faces:
                feats = np.vstack([
                    np.asarray(self.rec.get_feat(chips[i:i + 32]), dtype=np.float32)
                    .reshape(len(chips[i:i + 32]), -1)
                    for i in range(0, len(chips), 32)
                ])
            else:
                feats = np.vstack([
                    np.asarray(self.rec.get_feat([c]), dtype=np.float32).reshape(1, -1)
                    for c in chips
                ])
        norms = np.linalg.norm(feats, axis=1, keepdims=True)
        norms[norms == 0] = 1e-9
        feats = feats / norms

        out = []
        for i in range(len(bboxes)):
            out.append(
                DetectedFace(
                    bbox=bboxes[i, :4].astype(np.float32),
                    kps=kpss[i].astype(np.float32),
                    det_score=float(bboxes[i, 4]),
                    embedding=feats[i],
                    chip=chips[i] if want_chips else None,
                    sharpness=face_sharpness(chips[i]),
                )
            )
        out.sort(key=lambda f: f.width * f.height, reverse=True)
        return out

    def analyse_path(self, path: str | Path, want_chips: bool = False):
        img = load_image(path)
        if img is None:
            return None, []
        return img, self.analyse(img, want_chips=want_chips)

    # ---------------------------------------------------------- landmarks
    def landmarks(self, img: np.ndarray, face: DetectedFace) -> np.ndarray | None:
        """106 facial landmarks for one detected face, in image coordinates.

        Used only for the on-screen face scan, so what the user watches being
        traced is the model's real read of their photo, not a canned overlay.
        """
        if self.lmk is None:
            return None
        from insightface.app.common import Face

        try:
            f = Face(bbox=np.asarray(face.bbox, dtype=np.float32),
                     kps=np.asarray(face.kps, dtype=np.float32),
                     det_score=face.det_score)
            with self._lock:
                self.lmk.get(img, f)
            pts = getattr(f, "landmark_2d_106", None)
            return None if pts is None else np.asarray(pts, dtype=np.float32)[:, :2]
        except Exception as e:
            log.warning("landmark pass failed: %s", e)
            return None


def mesh_edges(points: np.ndarray, max_edge_ratio: float = 0.34) -> list[list[int]]:
    """Delaunay-triangulate landmarks into a wireframe.

    Long edges are dropped: the triangulation of a point cloud fills its convex
    hull, which would otherwise sling lines straight across the face.
    """
    try:
        from scipy.spatial import Delaunay
    except Exception:
        return []
    if points is None or len(points) < 4:
        return []
    try:
        tri = Delaunay(points)
    except Exception:
        return []

    span = float(max(points[:, 0].max() - points[:, 0].min(),
                     points[:, 1].max() - points[:, 1].min())) or 1.0
    limit = span * max_edge_ratio

    seen: set[tuple[int, int]] = set()
    for simplex in tri.simplices:
        for a, b in ((simplex[0], simplex[1]), (simplex[1], simplex[2]), (simplex[2], simplex[0])):
            key = (int(min(a, b)), int(max(a, b)))
            if key in seen:
                continue
            if float(np.hypot(*(points[key[0]] - points[key[1]]))) <= limit:
                seen.add(key)
    return [list(k) for k in sorted(seen)]


# ------------------------------------------------------------------ helpers
def face_sharpness(chip: np.ndarray) -> float:
    """How in-focus a face is, 0..1, from its aligned 112x112 chip.

    Variance of the Laplacian over the inner face (eyes, nose, mouth) -- the
    standard focus measure, and nearly free on a 112 px chip. Aligned chips
    are all the same size and framing, so scores compare fairly across
    photos. Squashed through a soft curve centred on the median measured over
    ~2,900 real event faces (variance ~23 -> 0.5): the blurriest ~12% land
    below 0.25, crisp close-ups above 0.75.
    """
    if chip is None or chip.size == 0:
        return 0.0
    inner = chip[24:100, 20:92]
    gray = cv2.cvtColor(inner, cv2.COLOR_BGR2GRAY) if inner.ndim == 3 else inner
    var = float(cv2.Laplacian(gray, cv2.CV_64F).var())
    return round(var / (var + 23.0), 4)


def encode_jpeg(img: np.ndarray, quality: int = 85) -> bytes:
    ok, buf = cv2.imencode(".jpg", img, [int(cv2.IMWRITE_JPEG_QUALITY), quality])
    return buf.tobytes() if ok else b""


def make_thumb(img: np.ndarray, long_edge: int = config.THUMB_LONG_EDGE) -> np.ndarray:
    h, w = img.shape[:2]
    if max(h, w) <= long_edge:
        return img
    r = long_edge / max(h, w)
    return cv2.resize(img, (max(1, round(w * r)), max(1, round(h * r))), interpolation=cv2.INTER_AREA)


def _crop_box(img: np.ndarray, bbox: np.ndarray, margin: float) -> tuple[int, int, int, int]:
    h, w = img.shape[:2]
    x1, y1, x2, y2 = bbox
    cx, cy = (x1 + x2) / 2, (y1 + y2) / 2
    half = max(x2 - x1, y2 - y1) * (1 + margin) / 2
    return (int(max(0, cx - half)), int(max(0, cy - half)),
            int(min(w, cx + half)), int(min(h, cy + half)))


def crop_face(img: np.ndarray, bbox: np.ndarray, size: int = config.FACE_CROP_SIZE,
              margin: float = 0.35) -> np.ndarray:
    """Square crop around a face with breathing room, for display."""
    x1, y1, x2, y2 = _crop_box(img, bbox, margin)
    if x2 <= x1 or y2 <= y1:
        return np.zeros((size, size, 3), np.uint8)
    return cv2.resize(img[y1:y2, x1:x2], (size, size), interpolation=cv2.INTER_AREA)


def crop_face_with_points(img: np.ndarray, bbox: np.ndarray, points: np.ndarray | None,
                          size: int = 320, margin: float = 0.35):
    """Face crop plus its landmarks remapped to 0..1 within that crop.

    Normalised coordinates let the browser draw the mesh over the crop at any
    display size without knowing anything about the original resolution.
    """
    x1, y1, x2, y2 = _crop_box(img, bbox, margin)
    if x2 <= x1 or y2 <= y1:
        return np.zeros((size, size, 3), np.uint8), []
    crop = cv2.resize(img[y1:y2, x1:x2], (size, size), interpolation=cv2.INTER_AREA)
    if points is None or not len(points):
        return crop, []
    bw, bh = max(1, x2 - x1), max(1, y2 - y1)
    norm = [[round(float((px - x1) / bw), 5), round(float((py - y1) / bh), 5)]
            for px, py in points]
    return crop, norm
