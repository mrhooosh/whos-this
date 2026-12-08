"""Keyword export, the focus measure, the system check and the web API."""
from __future__ import annotations

import cv2
import numpy as np

from facefinder import doctor, keywords
from facefinder.engine import face_sharpness


def test_sidecars_written_and_foreign_ones_left_alone(tmp_path):
    raw = tmp_path / "IMG_1.CR3"
    jpg = tmp_path / "IMG_1.JPG"           # RAW+JPEG pair -> one shared sidecar
    other = tmp_path / "IMG_2.CR3"
    for f in (raw, jpg, other):
        f.write_bytes(b"x")
    foreign = tmp_path / "IMG_2.xmp"
    foreign.write_text("<x:xmpmeta>Lightroom edits</x:xmpmeta>")

    out = keywords.write_sidecars({1: str(raw), 2: str(jpg), 3: str(other)},
                                  {1: ["Ann"], 2: ["Bob & Co"], 3: ["Ann"]})
    assert out == {"written": 1, "skipped_existing": 1, "failed": 0}
    xmp = (tmp_path / "IMG_1.xmp").read_text()
    assert "<rdf:li>Ann</rdf:li>" in xmp and "People|Bob &amp; Co" in xmp
    assert foreign.read_text() == "<x:xmpmeta>Lightroom edits</x:xmpmeta>"

    # Our own sidecar is updated on the next export.
    keywords.write_sidecars({1: str(raw)}, {1: ["Cleo"]})
    assert "Cleo" in (tmp_path / "IMG_1.xmp").read_text()


def test_csv(tmp_path):
    out = tmp_path / "people.csv"
    n = keywords.write_csv(out, {1: "/a/x.jpg", 2: "/a/y.jpg"}, {1: ["B", "A"], 2: ["A"]})
    text = out.read_text(encoding="utf-8-sig").splitlines()
    assert n == 2 and text[0] == "path,filename,people" and text[1].endswith("A; B")


def test_sharpness_prefers_focused_faces():
    rng = np.random.default_rng(0)
    chip = (rng.random((112, 112, 3)) * 255).astype(np.uint8)
    chip = cv2.GaussianBlur(chip, (0, 0), 0.8)     # textured, in focus
    blurred = cv2.GaussianBlur(chip, (0, 0), 3)
    assert face_sharpness(chip) > 0.6 > 0.25 > face_sharpness(blurred)


def test_doctor_runs_without_models():
    checks = doctor.run_checks(None)
    names = {c["name"] for c in checks}
    assert {"Python", "Packages", "Face models", "Data folder"} <= names
    assert all(c["status"] in {"ok", "warn", "fail"} for c in checks)
    assert "Python" in doctor.report(checks)


def test_web_api_basics():
    from fastapi.testclient import TestClient
    from facefinder.server import app

    c = TestClient(app)                     # no `with`: skips loading the models
    assert c.get("/").status_code == 200
    s = c.get("/api/stats").json()
    assert {"photos", "faces", "watch", "gpu_fallback"} <= set(s)
    assert c.get("/api/doctor").json()["checks"]
    assert c.post("/api/watch", json={"enabled": False}).json()["enabled"] is False
    assert c.post("/api/people/merge", json={"ids": [1]}).status_code == 400
    assert c.get("/api/people/keywords.csv").status_code == 400   # nobody named yet
