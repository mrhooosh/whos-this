"""Test setup: every test gets an empty data folder, and no face models are needed.

The real detector/recogniser is swapped for FakeEngine, which "finds" faces
from a colour code painted into synthetic test images. That keeps the suite
fast (seconds) and runnable on GitHub's machines without downloading 280 MB of
models, while exercising the real indexer, store, search and web API.
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

# Must happen before anything imports facefinder.config.
_TMP = Path(tempfile.mkdtemp(prefix="whosthis-test-"))
os.environ["FF_DATA_DIR"] = str(_TMP / "data")
os.environ["FF_PERSONS_DIR"] = str(_TMP / "persons")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import numpy as np  # noqa: E402
import pytest  # noqa: E402
from PIL import Image  # noqa: E402

from facefinder.engine import DetectedFace  # noqa: E402


def person_vector(person: int, noise: float = 0.0, seed: int = 0) -> np.ndarray:
    """A stable 512-d unit 'fingerprint' per person, optionally jittered."""
    base = np.random.default_rng(1000 + person).standard_normal(512).astype(np.float32)
    if noise:
        base = base + noise * np.random.default_rng(seed).standard_normal(512).astype(np.float32)
    return base / np.linalg.norm(base)


def fake_face(person: int, x: float = 100, size: float = 120, sharp: float = 0.6,
              noise: float = 0.05, seed: int = 0) -> DetectedFace:
    return DetectedFace(
        bbox=np.array([x, 100, x + size, 100 + size], np.float32),
        kps=np.zeros((5, 2), np.float32),
        det_score=0.9,
        embedding=person_vector(person, noise, seed),
        sharpness=sharp,
    )


class FakeEngine:
    """Stands in for FaceEngine. The red channel encodes who is in the
    picture: code 10*k + n (red = 4*code) means persons k..k+n-1 (n<=3)."""

    provider_name = "CPU"
    fallback_reason = None

    def analyse(self, img, want_chips=False):
        code = int(round(img[0, 0, 2] / 4))   # BGR -> red; codes are spaced 4 apart
        first, n = divmod(code, 10)
        return [fake_face(first + i, x=50 + 200 * i, seed=code) for i in range(n)]


def make_photo(path: Path, people_code: int, size=(640, 480)) -> Path:
    """A real JPEG on disk whose colour tells FakeEngine who is in it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    # One flat colour, codes spaced 4 apart: JPEG can shift a value by one.
    im = Image.new("RGB", size, (people_code * 4, 0, 0))
    im.save(path, quality=100, subsampling=0)
    return path


@pytest.fixture
def store(tmp_path):
    from facefinder.store import Store
    s = Store(tmp_path / "index.db")
    yield s
    s.close()


@pytest.fixture
def engine():
    return FakeEngine()
