"""Similarity search and face clustering.

Embeddings are L2-normalised, so cosine similarity is a plain dot product and
the whole search is one matrix-vector product over the index.
"""
from __future__ import annotations

import logging
import time

import numpy as np

from . import config
from .store import Store

log = logging.getLogger("facefinder.search")


def _normalise(v: np.ndarray) -> np.ndarray:
    v = np.asarray(v, dtype=np.float32)
    if v.ndim == 1:
        v = v[None, :]
    n = np.linalg.norm(v, axis=1, keepdims=True)
    n[n == 0] = 1e-9
    return v / n


def search(
    store: Store,
    embeddings: np.ndarray,
    threshold: float = config.SIM_DEFAULT,
    min_face_px: float = 0.0,
    limit: int = config.MAX_RESULTS,
    folder: str | None = None,
    mode: str = "any",
) -> dict:
    """Find photos containing the queried face(s).

    ``mode="any"`` treats the embeddings as several reference shots of one
    person: a face scores as its best match against any of them, which lifts
    recall on profiles and awkward angles without diluting the signal the way
    averaging the references would.

    ``mode="all"`` treats them as different people and returns only photos
    containing *every* one of them -- the shot of both teammates, not their
    solo frames. Such a photo is scored by its weakest person, since that is
    what decides whether the group is really all there.
    """
    t0 = time.time()
    store.load_matrix()
    mat = store.matrix
    if mat.shape[0] == 0:
        return {"results": [], "total_matches": 0, "searched_faces": 0,
                "took_ms": 0, "threshold": threshold, "mode": mode, "by_folder": []}

    q = _normalise(embeddings)                 # [k, 512]
    sims = mat @ q.T                           # [N, k]
    k = sims.shape[1]

    usable = np.ones(sims.shape[0], bool)
    if min_face_px > 0:
        usable = store.face_px >= min_face_px

    pids = store.photo_ids
    fids = store.face_ids
    sharp = store.face_sharp if len(store.face_sharp) == len(fids) else np.full(len(fids), -1.0)

    # Compact photo ids so results can be aggregated with array maths rather
    # than a Python loop over every face in the library.
    uniq, inv = np.unique(pids, return_inverse=True)
    P = len(uniq)
    best_per_photo = np.full((P, k), -1.0, np.float32)
    np.maximum.at(best_per_photo, inv[usable], sims[usable])

    if mode == "all" and k > 1:
        qualifies = (best_per_photo >= threshold).all(axis=1)
        photo_score = best_per_photo.min(axis=1)     # weakest link
    else:
        qualifies = (best_per_photo >= threshold).any(axis=1)
        photo_score = best_per_photo.max(axis=1)

    hit = np.nonzero(qualifies)[0]
    order = hit[np.argsort(-photo_score[hit])]
    total = len(order)
    order = order[:limit]

    # For each surviving photo, the face that best matched the first query.
    ranked: list[tuple[int, tuple[float, int]]] = []
    if len(order):
        wanted = set(order.tolist())
        best_face: dict[int, tuple[float, int, float]] = {}
        for i in np.nonzero(usable)[0]:
            slot = int(inv[i])
            if slot not in wanted:
                continue
            s = float(sims[i, 0])
            cur = best_face.get(slot)
            if cur is None or s > cur[0]:
                best_face[slot] = (s, int(fids[i]), float(sharp[i]))
        for slot in order:
            slot = int(slot)
            face = best_face.get(slot, (0.0, 0, -1.0))
            ranked.append((int(uniq[slot]), (float(photo_score[slot]), face[1], face[2])))

    rows = store.photos_by_ids([pid for pid, _ in ranked])
    face_rows = store.faces_by_ids([fid for _, (_, fid, _) in ranked])
    results = []
    for pid, (score, fid, fsharp) in ranked:
        r = rows.get(pid)
        if r is None:
            continue
        if folder and folder not in r["folder"]:
            continue

        # Where the matched face sits, as a fraction of the frame. The grid
        # uses this to centre each thumbnail on the person instead of on the
        # middle of the photo -- otherwise a portrait crops down to a torso.
        fx = fy = 0.5
        fr = face_rows.get(fid)
        if fr and r["work_w"] and r["work_h"]:
            fx = min(1.0, max(0.0, ((fr["x1"] + fr["x2"]) / 2) / r["work_w"]))
            fy = min(1.0, max(0.0, ((fr["y1"] + fr["y2"]) / 2) / r["work_h"]))

        results.append({
            "photo_id": pid,
            "face_id": fid,
            "score": round(score, 4),
            "confidence": ("high" if score >= config.SIM_STRONG
                           else "medium" if score >= config.SIM_DEFAULT else "low"),
            "filename": r["filename"],
            "folder": r["folder"],
            "path": r["path"],
            "width": r["width"],
            "height": r["height"],
            "n_faces": r["n_faces"],
            "focus_x": round(fx, 4),
            "focus_y": round(fy, 4),
            **quality_fields(r, fsharp),
        })

    # Where the matches actually came from, so the UI can light up the real
    # folders that contained this person instead of guessing.
    by_folder: dict[str, int] = {}
    for r in results:
        by_folder[r["folder"]] = by_folder.get(r["folder"], 0) + 1

    return {
        "results": results,
        "total_matches": total,
        "searched_faces": int(mat.shape[0]),
        "took_ms": round((time.time() - t0) * 1000, 1),
        "threshold": threshold,
        "mode": mode,
        "people_in_query": int(k),
        "by_folder": [{"folder": f, "matches": v}
                      for f, v in sorted(by_folder.items(), key=lambda kv: -kv[1])],
    }


def quality_fields(photo_row, sharpness: float) -> dict:
    """Best-shot data for one result: how sharp the matched face is, and when
    the frame was taken (EXIF, else file time) so bursts can be grouped."""
    keys = photo_row.keys()
    taken = photo_row["taken"] if "taken" in keys else None
    sharp = None if sharpness is None or sharpness < 0 else round(float(sharpness), 3)
    return {
        "sharp": sharp,
        "blurry": sharp is not None and sharp < config.SHARP_BLURRY,
        "taken": taken if taken else photo_row["mtime"],
    }


def score_histogram(store: Store, embeddings: np.ndarray) -> list[dict]:
    """Match counts per threshold -- lets the UI show the cost of loosening."""
    store.load_matrix()
    if store.matrix.shape[0] == 0:
        return []
    q = _normalise(embeddings)
    sims = store.matrix @ q.T
    best = sims.max(axis=1)
    out = []
    for t in (0.60, 0.55, 0.50, 0.45, 0.40, 0.35, 0.30, 0.25, 0.20):
        idx = np.nonzero(best >= t)[0]
        out.append({"threshold": t, "photos": len(set(store.photo_ids[idx].tolist()))})
    return out


# ---------------------------------------------------------------- clustering
class _UnionFind:
    def __init__(self, n: int) -> None:
        self.p = list(range(n))

    def find(self, a: int) -> int:
        while self.p[a] != a:
            self.p[a] = self.p[self.p[a]]
            a = self.p[a]
        return a

    def union(self, a: int, b: int) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.p[rb] = ra


def cluster_people(
    store: Store,
    threshold: float = 0.55,
    min_face_px: float = 40.0,
    min_cluster: int = 2,
    chunk: int = 2048,
    progress=None,
) -> dict:
    """Group every indexed face into people.

    Deliberately conservative: a high threshold splits one person into two
    clusters now and then, which is easy to live with. The opposite error --
    merging two guests into one person -- would send a client someone else's
    photos, so it is the one to avoid.
    """
    t0 = time.time()
    store.load_matrix()
    mat, fids = store.matrix, store.face_ids
    if mat.shape[0] == 0:
        return {"people": 0, "clustered": 0, "took_s": 0.0}

    sel = np.nonzero(store.face_px >= min_face_px)[0]
    if len(sel) == 0:
        sel = np.arange(mat.shape[0])
    sub = np.ascontiguousarray(mat[sel])
    n = sub.shape[0]

    uf = _UnionFind(n)
    for start in range(0, n, chunk):
        end = min(n, start + chunk)
        sims = sub[start:end] @ sub.T                  # [chunk, n]
        for local, row in enumerate(sims):
            i = start + local
            row[i] = -1.0                              # ignore self
            for j in np.nonzero(row >= threshold)[0]:
                if j > i:
                    uf.union(i, int(j))
        if progress is not None:
            progress(end, n)

    groups: dict[int, list[int]] = {}
    for i in range(n):
        groups.setdefault(uf.find(i), []).append(i)

    labels = np.full(mat.shape[0], -1, np.int64)
    pid = 0
    for members in sorted(groups.values(), key=len, reverse=True):
        if len(members) < min_cluster:
            continue
        for m in members:
            labels[sel[m]] = pid
        pid += 1

    kept = store.save_people(labels, fids)
    store.set_meta("people_grouped", str(time.time()))
    took = time.time() - t0
    log.info("clustered %d faces into %d people in %.1fs", n, pid, took)
    return {"people": pid, "clustered": int((labels >= 0).sum()),
            "considered": n, "took_s": round(took, 1), "names_kept": kept}
