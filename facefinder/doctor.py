"""System check: is this machine set up to run fast?

One place that answers the questions behind every "it's slow" or "it won't
start" report -- which Python, which packages, whether the GPU is really in
use and why not, whether the models are there, whether there is disk space.
Used by ``ff.py doctor``, the System check panel in the web app, and the bug
report template (people paste its output).
"""
from __future__ import annotations

import importlib
import os
import platform
import shutil
import sys
from pathlib import Path

from . import config

OK, WARN, FAIL = "ok", "warn", "fail"


def _version(module: str) -> str | None:
    try:
        from importlib.metadata import version
        return version(module)
    except Exception:
        return None


def _check(name: str, status: str, detail: str, fix: str = "") -> dict:
    return {"name": name, "status": status, "detail": detail, "fix": fix}


def run_checks(engine=None) -> list[dict]:
    out: list[dict] = []
    is_win = os.name == "nt"

    # ── Python
    v = sys.version_info
    pyv = f"{v.major}.{v.minor}.{v.micro}"
    if v >= (3, 10):
        out.append(_check("Python", OK, f"{pyv} ({platform.machine()})"))
    else:
        out.append(_check("Python", WARN, f"{pyv} -- works, but an older face engine "
                          "is installed and indexing is slower",
                          "Install Python 3.12 from python.org, delete the .venv "
                          "folder and start again."))

    out.append(_check("System", OK, f"{platform.system()} {platform.release()}, "
                      f"{os.cpu_count() or '?'} CPU threads"))

    # ── Packages
    required = [("numpy", "numpy"), ("cv2", "opencv-python"), ("PIL", "pillow"),
                ("onnxruntime", None), ("insightface", "insightface"),
                ("fastapi", "fastapi")]
    missing = []
    for mod, dist in required:
        try:
            importlib.import_module(mod)
        except Exception:
            missing.append(dist or mod)
    if missing:
        out.append(_check("Packages", FAIL, "missing: " + ", ".join(missing),
                          "Run START again -- it reinstalls missing packages."))
    else:
        out.append(_check("Packages", OK, "all required packages import"))

    optional = []
    for mod, label in (("pillow_heif", "iPhone HEIC"), ("rawpy", "camera RAW")):
        try:
            importlib.import_module(mod)
        except Exception:
            optional.append(label)
    out.append(_check("Formats", WARN if optional else OK,
                      ("no support for " + ", ".join(optional)) if optional
                      else "JPEG, PNG, HEIC, WebP, TIFF and camera RAW"))

    # ── ONNX Runtime build and accelerators
    ort_builds = {d: _version(d) for d in ("onnxruntime", "onnxruntime-directml",
                                           "onnxruntime-gpu", "onnxruntime-silicon")}
    ort_builds = {k: v for k, v in ort_builds.items() if v}
    if len(ort_builds) > 1:
        # Two builds share one import name; whichever installed last wins,
        # and it is very often the CPU-only one. The single most common reason
        # the GPU silently goes unused on Windows.
        out.append(_check(
            "ONNX Runtime", FAIL,
            "several builds installed at once: " + ", ".join(f"{k} {v}" for k, v in ort_builds.items()),
            "Keep only one. On Windows: .venv\\Scripts\\python -m pip uninstall -y "
            "onnxruntime onnxruntime-directml, then pip install onnxruntime-directml."))
    try:
        import onnxruntime as ort
        provs = ort.get_available_providers()
        names = ", ".join(p.replace("ExecutionProvider", "") for p in provs)
        if is_win and "DmlExecutionProvider" not in provs and "CUDAExecutionProvider" not in provs:
            out.append(_check("GPU support", WARN, f"only {names} available",
                              "Install the GPU build: .venv\\Scripts\\python -m pip "
                              "install onnxruntime-directml"))
        else:
            out.append(_check("GPU support", OK, f"available: {names}"))
    except Exception as e:
        out.append(_check("GPU support", FAIL, f"onnxruntime does not load: {e}"))

    # ── What the engine actually runs on
    if engine is not None:
        if getattr(engine, "fallback_reason", None):
            out.append(_check("Running on", WARN, f"CPU -- {engine.fallback_reason}",
                              "Update the graphics driver. If it keeps happening, "
                              "attach this report to a GitHub issue."))
        elif engine.provider_name == "CPU":
            out.append(_check("Running on", WARN, "CPU (no GPU backend available)"))
        else:
            out.append(_check("Running on", OK, engine.provider_name))

    # ── Models
    mdir = Path("~/.insightface/models").expanduser() / config.MODEL_NAME
    onnx = sorted(mdir.glob("*.onnx")) if mdir.is_dir() else []
    if onnx:
        size = sum(f.stat().st_size for f in onnx) / 1e6
        out.append(_check("Face models", OK, f"{config.MODEL_NAME}, {len(onnx)} files, {size:.0f} MB"))
    else:
        out.append(_check("Face models", WARN, "not downloaded yet",
                          "They download automatically (~280 MB) the first time the "
                          "app starts. Needs internet once."))

    # ── Disk
    try:
        config.ensure_dirs()
        probe = config.DATA_DIR / ".write-test"
        probe.write_text("ok")
        probe.unlink()
        free = shutil.disk_usage(config.DATA_DIR).free / 1e9
        status = OK if free > 2 else WARN
        out.append(_check("Data folder", status, f"{config.DATA_DIR} -- {free:.1f} GB free",
                          "" if status == OK else "Free some disk space; the index "
                          "needs ~30 MB per 1,000 photos."))
    except OSError as e:
        out.append(_check("Data folder", FAIL, f"cannot write to {config.DATA_DIR}: {e}",
                          "Move the app folder somewhere you can write to, e.g. Documents."))

    if is_win:
        out.append(_check(
            "Antivirus", OK,
            "tip: if indexing is slow, add the app folder to Windows Security "
            "exclusions (Virus & threat protection -> Exclusions). Real-time "
            "scanning checks every photo read."))
    return out


def report(checks: list[dict]) -> str:
    """Plain-text report for the terminal and for pasting into an issue."""
    mark = {OK: "OK  ", WARN: "WARN", FAIL: "FAIL"}
    width = max(len(c["name"]) for c in checks)
    lines = []
    for c in checks:
        lines.append(f"[{mark[c['status']]}] {c['name']:<{width}}  {c['detail']}")
        if c["fix"] and c["status"] != OK:
            lines.append(f"       {'':<{width}}  -> {c['fix']}")
    return "\n".join(lines)
