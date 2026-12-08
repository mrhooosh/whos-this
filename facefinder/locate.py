"""Find where a folder that was dragged into the browser actually lives.

A browser never tells a web page the real path of something dropped on it —
only the folder's name and what is inside. So the page sends the name plus a
handful of sample files (path inside the folder + size), and this module looks
for folders with that name on this machine and keeps the ones whose contents
match. Everything happens locally; nothing leaves the computer.

Two ways to find candidates:
  * Spotlight (macOS, `mdfind`) — instant when the disk is indexed.
  * A bounded breadth-first walk over home and attached drives — works
    everywhere, shallow folders first, and stops after a time budget.
"""
from __future__ import annotations

import os
import subprocess
import sys
import time
from collections import deque
from pathlib import Path, PurePosixPath

from .indexer import SKIP_DIRS, _norm

# System areas that never hold someone's event photos but are huge to walk.
_SKIP_WALK = SKIP_DIRS | {
    "Windows", "Program Files", "Program Files (x86)", "ProgramData",
    "AppData", "$WinREAgent", "Recovery", "PerfLogs", "System", "private",
    "usr", "bin", "sbin", "opt", "proc", "sys", "dev", "snap", "site-packages",
    "Caches", "cache", ".cache", "build", "dist", "target", "vendor",
}

MIN_SCORE = 0.6


def _clean_name(name: str) -> str | None:
    name = (name or "").strip()
    if not name or name in (".", "..") or "/" in name or "\\" in name:
        return None
    return name


def _clean_samples(samples) -> list[tuple[PurePosixPath, int | None]]:
    out = []
    for s in (samples or [])[:40]:
        if not isinstance(s, dict):
            continue
        rel = str(s.get("rel") or "").replace("\\", "/")
        if not rel or rel.startswith("/") or ":" in rel.split("/")[0]:
            continue            # only paths inside the dropped folder
        rel = rel.rstrip("/")
        p = PurePosixPath(rel)
        if p.is_absolute() or any(part in ("", ".", "..") for part in p.parts):
            continue
        size = s.get("size")
        out.append((p, int(size) if isinstance(size, (int, float)) and size >= 0 else None))
    return out


def score(folder: Path, samples) -> float:
    """Share of the sample files that exist in `folder` with the same size."""
    if not samples:
        return 0.5           # nothing to compare: a name match is all we have
    hits = 0
    for rel, size in samples:
        try:
            st = (folder.joinpath(*rel.parts)).stat()
        except OSError:
            continue
        if size is None or st.st_size == size:
            hits += 1
    return hits / len(samples)


def _spotlight(name: str, roots: list[Path], timeout: float) -> list[Path]:
    if sys.platform != "darwin":
        return []
    esc = name.replace("\\", "\\\\").replace('"', '\\"')
    cmd = ["mdfind"]
    for r in roots:
        cmd += ["-onlyin", str(r)]
    cmd.append(f'kMDItemFSName == "{esc}"c && kMDItemContentType == "public.folder"')
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return []
    out = []
    for line in res.stdout.splitlines():
        p = Path(line.strip())
        if p.name.casefold() == name.casefold() and p.is_dir():
            out.append(p)
    return out


def _walk(name: str, roots: list[Path], budget: float, max_depth: int,
          ) -> tuple[list[Path], bool]:
    """Breadth-first over all roots at once, so shallow folders come first.

    Also says whether the walk finished, or ran out of time — on macOS the
    first look into Desktop/Documents waits on a permission prompt.
    """
    want = name.casefold()
    deadline = time.monotonic() + budget
    seen: set[str] = set()
    found: list[Path] = []
    q: deque[tuple[str, int]] = deque()
    for r in roots:
        key = _norm(r)
        if key in seen:
            continue
        seen.add(key)
        if r.name.casefold() == want:
            found.append(r)
        q.append((str(r), 0))

    while q and time.monotonic() < deadline:
        path, depth = q.popleft()
        try:
            it = os.scandir(path)
        except OSError:
            continue
        with it:
            for e in it:
                n = e.name
                if n.startswith(".") or n in _SKIP_WALK or n.endswith(".app"):
                    continue
                try:
                    if not e.is_dir(follow_symlinks=False):
                        continue
                except OSError:
                    continue
                key = _norm(e.path)
                if key in seen:
                    continue
                seen.add(key)
                if n.casefold() == want:
                    found.append(Path(e.path))
                if depth + 1 < max_depth:
                    q.append((e.path, depth + 1))
    return found, not q


def default_roots(extra: list[Path] | None = None) -> list[Path]:
    """Home first (where most photos live), then attached drives."""
    home = Path.home()
    roots = [home / "Desktop", home / "Pictures", home / "Downloads",
             home / "Documents", home]
    for p in extra or []:
        try:
            # macOS lists the boot disk under /Volumes as a link to "/".
            if os.path.realpath(p) == os.path.realpath(os.sep):
                continue
        except OSError:
            continue
        roots.append(p)
    return [r for r in roots if r.is_dir()]


def locate_folder(name: str, samples, roots: list[Path] | None = None,
                  budget: float = 4.0, max_depth: int = 6,
                  use_spotlight: bool = True) -> list[dict]:
    """Folders on this machine that look like the one dropped in the browser.

    Returns {"candidates": [{path, score}] best first (only convincing
    matches), "complete": False if the search ran out of time}.
    """
    name = _clean_name(name)
    if not name:
        return {"candidates": [], "complete": True}
    samples = _clean_samples(samples)
    roots = roots if roots is not None else default_roots()

    cands: list[Path] = []
    if use_spotlight:
        cands = _spotlight(name, roots, timeout=min(3.0, budget))

    def ranked(paths):
        best: dict[str, dict] = {}
        for p in paths:
            key = _norm(p)
            if key in best:
                continue
            s = score(p, samples)
            if s >= MIN_SCORE:
                best[key] = {"path": str(p.resolve()), "score": round(s, 3)}
        return sorted(best.values(), key=lambda d: (-d["score"], len(d["path"])))

    hits = ranked(cands)
    complete = True
    # Spotlight skips drives with indexing off and anything excluded in
    # Privacy settings — walk as well unless it already found a sure thing.
    if not hits or hits[0]["score"] < 1.0:
        walked, complete = _walk(name, roots, budget, max_depth)
        hits = ranked(cands + walked)
    return {"candidates": hits[:8], "complete": complete}
