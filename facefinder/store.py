"""SQLite-backed index of photos, faces and embeddings.

The database is the single source of truth. Embeddings live as float32 BLOBs
next to their face row, and are loaded into one contiguous matrix at startup
so a search is a single matrix-vector product.
"""
from __future__ import annotations

import hashlib
import logging
import os
import sqlite3
import threading
import time
from pathlib import Path

import numpy as np

from . import config

log = logging.getLogger("facefinder.store")

SCHEMA = """
PRAGMA journal_mode=WAL;
PRAGMA synchronous=NORMAL;
-- SQLite ignores REFERENCES ... ON DELETE CASCADE unless this is on, and it is
-- off by default. Without it, replacing a photo row silently orphaned all of
-- its face rows: they stayed in the index, got loaded into the search matrix,
-- and inflated every count.
PRAGMA foreign_keys=ON;

CREATE TABLE IF NOT EXISTS photos (
    id          INTEGER PRIMARY KEY,
    path        TEXT UNIQUE NOT NULL,
    filename    TEXT NOT NULL,
    folder      TEXT NOT NULL,
    mtime       REAL,
    size        INTEGER,
    width       INTEGER,
    height      INTEGER,
    work_w      INTEGER,
    work_h      INTEGER,
    n_faces     INTEGER DEFAULT 0,
    status      TEXT DEFAULT 'ok',
    indexed_at  REAL
);
CREATE INDEX IF NOT EXISTS idx_photos_folder ON photos(folder);

CREATE TABLE IF NOT EXISTS faces (
    id          INTEGER PRIMARY KEY,
    photo_id    INTEGER NOT NULL REFERENCES photos(id) ON DELETE CASCADE,
    x1 REAL, y1 REAL, x2 REAL, y2 REAL,
    det_score   REAL,
    face_px     REAL,
    good        INTEGER DEFAULT 1,
    person_id   INTEGER,
    emb         BLOB NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_faces_photo  ON faces(photo_id);
CREATE INDEX IF NOT EXISTS idx_faces_person ON faces(person_id);

CREATE TABLE IF NOT EXISTS people (
    id        INTEGER PRIMARY KEY,
    name      TEXT,
    cover     INTEGER,
    n_faces   INTEGER DEFAULT 0,
    n_photos  INTEGER DEFAULT 0
);

CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);

-- Thumbnails and face crops. They used to be one file each in data/thumbs
-- and data/faces: a 10,000-photo event wrote ~40,000 tiny files, and on
-- Windows every one of them is opened and scanned by Defender. As rows in
-- the same database they cost one write each, in the same transaction.
-- key: 't:<photo_key>' for a thumbnail, 'f:<face_id>' for a face crop.
CREATE TABLE IF NOT EXISTS media (key TEXT PRIMARY KEY, data BLOB NOT NULL);
"""

# Columns added after the first release. CREATE TABLE IF NOT EXISTS leaves an
# existing table alone, so older databases get them here instead.
MIGRATIONS = [
    ("faces", "sharp", "ALTER TABLE faces ADD COLUMN sharp REAL"),
    ("photos", "taken", "ALTER TABLE photos ADD COLUMN taken REAL"),
]


def photo_key(path: str) -> str:
    """Stable short id used for thumbnail filenames."""
    return hashlib.sha1(str(path).encode("utf-8")).hexdigest()[:20]


class Store:
    def __init__(self, db_path: Path = config.DB_PATH) -> None:
        config.ensure_dirs()
        self.db_path = Path(db_path)
        self._lock = threading.RLock()
        self.conn = sqlite3.connect(self.db_path, check_same_thread=False, timeout=30.0)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)
        for table, col, sql in MIGRATIONS:
            cols = {r[1] for r in self.conn.execute(f"PRAGMA table_info({table})")}
            if col not in cols:
                self.conn.execute(sql)
        self.conn.commit()
        self.purge_orphans()

        # In-memory search matrix
        self.matrix: np.ndarray = np.zeros((0, config.EMBED_DIM), np.float32)
        self.face_ids: np.ndarray = np.zeros((0,), np.int64)
        self.photo_ids: np.ndarray = np.zeros((0,), np.int64)
        self.face_px: np.ndarray = np.zeros((0,), np.float32)
        self.face_sharp: np.ndarray = np.zeros((0,), np.float32)
        self._dirty = True

    # ------------------------------------------------------------- writing
    def purge_orphans(self) -> int:
        """Delete face rows whose photo is gone, and their cached crops.

        Indexes built before the cascade was enforced carry one dead copy of
        every re-indexed face, so repair on open instead of making people
        rebuild from scratch.
        """
        with self._lock:
            rows = self.conn.execute(
                "SELECT id FROM faces WHERE photo_id NOT IN (SELECT id FROM photos)"
            ).fetchall()
            if not rows:
                return 0
            ids = [r["id"] for r in rows]
            self.conn.executemany("DELETE FROM faces WHERE id=?", [(i,) for i in ids])
            self.conn.executemany("DELETE FROM media WHERE key=?", [(f"f:{i}",) for i in ids])
            self.conn.commit()
            self._dirty = True

        for fid in ids:
            try:
                (config.FACE_DIR / f"{fid}.jpg").unlink(missing_ok=True)
            except OSError:
                pass
        log.info("removed %d orphaned face rows", len(ids))
        return len(ids)

    # ------------------------------------------------------------- media
    def put_media(self, key: str, data: bytes, commit: bool = False) -> None:
        with self._lock:
            self.conn.execute("INSERT OR REPLACE INTO media(key, data) VALUES(?,?)",
                              (key, data))
            if commit:
                self.conn.commit()

    def get_media(self, key: str) -> bytes | None:
        with self._lock:
            r = self.conn.execute("SELECT data FROM media WHERE key=?", (key,)).fetchone()
        return bytes(r[0]) if r else None

    def commit(self) -> None:
        with self._lock:
            self.conn.commit()

    def get_known_files(self) -> dict[str, tuple[float, int]]:
        """path -> (mtime, size) for everything already indexed."""
        with self._lock:
            rows = self.conn.execute("SELECT path, mtime, size FROM photos").fetchall()
        return {r["path"]: (r["mtime"], r["size"]) for r in rows}

    def add_photo(self, *, path: str, mtime: float, size: int, width: int, height: int,
                  work_w: int, work_h: int, faces: list, status: str = "ok",
                  taken: float | None = None, commit: bool = True) -> int:
        """Insert (or replace) a photo and all of its faces.

        ``commit=False`` leaves the transaction open so the indexer can write
        many photos per commit; it calls ``commit()`` itself.
        """
        p = Path(path)
        with self._lock:
            cur = self.conn.cursor()
            # Drop the old faces explicitly rather than relying on the cascade:
            # this is the hot path for re-indexing, and leaking here corrupts
            # every count in the app.
            old = [r[0] for r in cur.execute(
                "SELECT id FROM faces WHERE photo_id IN (SELECT id FROM photos WHERE path=?)",
                (str(path),))]
            if old:
                cur.executemany("DELETE FROM media WHERE key=?", [(f"f:{i}",) for i in old])
            cur.execute(
                "DELETE FROM faces WHERE photo_id IN (SELECT id FROM photos WHERE path=?)",
                (str(path),))
            cur.execute("DELETE FROM photos WHERE path=?", (str(path),))
            cur.execute(
                """INSERT INTO photos (path, filename, folder, mtime, size, width, height,
                                       work_w, work_h, n_faces, status, indexed_at, taken)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (str(path), p.name, str(p.parent), mtime, size, width, height,
                 work_w, work_h, len(faces), status, time.time(), taken),
            )
            photo_id = cur.lastrowid
            if faces:
                cur.executemany(
                    """INSERT INTO faces (photo_id, x1,y1,x2,y2, det_score, face_px, good,
                                          emb, sharp)
                       VALUES (?,?,?,?,?,?,?,?,?,?)""",
                    [
                        (photo_id, float(f.bbox[0]), float(f.bbox[1]),
                         float(f.bbox[2]), float(f.bbox[3]), f.det_score, f.width,
                         1 if f.width >= config.MIN_FACE_PX else 0,
                         f.embedding.astype(np.float32).tobytes(),
                         float(getattr(f, "sharpness", 0.0) or 0.0))
                        for f in faces
                    ],
                )
            if commit:
                self.conn.commit()
            self._dirty = True
        return photo_id

    def face_ids_for_photo(self, photo_id: int) -> list[int]:
        """Face ids in insertion order -- i.e. the order they were passed to
        ``add_photo``, so callers can zip them against their own face list."""
        with self._lock:
            rows = self.conn.execute(
                "SELECT id FROM faces WHERE photo_id=? ORDER BY id", (photo_id,)
            ).fetchall()
        return [r["id"] for r in rows]

    def remove_missing(self, existing: set[str], roots: list[str] | None = None) -> int:
        """Drop rows whose file no longer exists on disk.

        ``roots`` scopes the cleanup to the folders that were actually just
        scanned. Without it, indexing a second event would delete every photo
        from the first one -- they are "missing" only because this run never
        looked at them.
        """
        prefixes = tuple(str(Path(r)) + os.sep for r in (roots or []))
        with self._lock:
            rows = self.conn.execute("SELECT id, path FROM photos").fetchall()
            gone = [
                r["id"] for r in rows
                if r["path"] not in existing
                and (not prefixes or r["path"].startswith(prefixes))
            ]
            if gone:
                self._delete_media_for(gone, [r["path"] for r in rows if r["id"] in set(gone)])
                self.conn.executemany("DELETE FROM faces WHERE photo_id=?", [(i,) for i in gone])
                self.conn.executemany("DELETE FROM photos WHERE id=?", [(i,) for i in gone])
                self.conn.commit()
                self._dirty = True
        return len(gone)

    def _delete_media_for(self, photo_ids: list[int], paths: list[str]) -> list[int]:
        """Drop stored thumbnails and crops for these photos. Caller holds the lock."""
        face_ids: list[int] = []
        for i in range(0, len(photo_ids), 400):
            chunk = photo_ids[i:i + 400]
            q = "SELECT id FROM faces WHERE photo_id IN (%s)" % ",".join("?" * len(chunk))
            face_ids += [r[0] for r in self.conn.execute(q, chunk)]
        self.conn.executemany("DELETE FROM media WHERE key=?",
                              [(f"f:{i}",) for i in face_ids]
                              + [(f"t:{photo_key(p)}",) for p in paths])
        return face_ids

    def forget_folder(self, folder: str) -> dict:
        """Drop a folder from the index: its photos, faces, thumbnails and crops.

        Removing a source has to be a real removal. Dropping it from a list in
        the UI while its photos stay searchable — and while it reappears on the
        next reload because it is still recorded as a root — is worse than not
        offering the button at all.

        The photo files themselves are never touched; only what we stored
        about them.
        """
        root = str(Path(folder).expanduser().resolve())
        prefix = root + os.sep
        with self._lock:
            rows = self.conn.execute("SELECT id, path FROM photos").fetchall()
            gone = [r["id"] for r in rows
                    if r["path"] == root or r["path"].startswith(prefix)]
            paths = [r["path"] for r in rows
                     if r["path"] == root or r["path"].startswith(prefix)]
            face_ids: list[int] = []
            if gone:
                face_ids = self._delete_media_for(gone, paths)
                self.conn.executemany("DELETE FROM faces WHERE photo_id=?", [(i,) for i in gone])
                self.conn.executemany("DELETE FROM photos WHERE id=?", [(i,) for i in gone])

            # Stop listing it as a source, or it returns on the next start.
            roots = [r for r in (self.get_meta("roots", "") or "").splitlines() if r.strip()]
            kept = [r for r in roots
                    if r != root and not r.startswith(prefix) and not root.startswith(r + os.sep)]
            self.conn.execute(
                "INSERT INTO meta(key,value) VALUES('roots',?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value", ("\n".join(kept),))

            # The deleted faces took their person links with them; recount
            # rather than wiping the groups, so names people typed survive.
            self._refresh_people()
            self.conn.commit()
            self._dirty = True

        for fid in face_ids:
            try:
                (config.FACE_DIR / f"{fid}.jpg").unlink(missing_ok=True)
            except OSError:
                pass
        for p in paths:
            try:
                (config.THUMB_DIR / f"{photo_key(p)}.jpg").unlink(missing_ok=True)
            except OSError:
                pass

        log.info("forgot %s: %d photos, %d faces", root, len(gone), len(face_ids))
        return {"folder": root, "photos": len(gone), "faces": len(face_ids),
                "roots_left": kept}

    def set_meta(self, key: str, value: str) -> None:
        with self._lock:
            self.conn.execute(
                "INSERT INTO meta(key,value) VALUES(?,?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, str(value)))
            self.conn.commit()

    def get_meta(self, key: str, default=None):
        with self._lock:
            r = self.conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return r["value"] if r else default

    # ------------------------------------------------------------- reading
    def load_matrix(self, force: bool = False) -> None:
        """Pull every embedding into one contiguous float32 matrix."""
        if not self._dirty and not force:
            return
        with self._lock:
            rows = self.conn.execute(
                "SELECT id, photo_id, face_px, sharp, emb FROM faces ORDER BY id"
            ).fetchall()
        n = len(rows)
        mat = np.zeros((n, config.EMBED_DIM), np.float32)
        fids = np.zeros(n, np.int64)
        pids = np.zeros(n, np.int64)
        fpx = np.zeros(n, np.float32)
        shp = np.full(n, -1.0, np.float32)      # -1 = indexed before sharpness existed
        for i, r in enumerate(rows):
            mat[i] = np.frombuffer(r["emb"], dtype=np.float32, count=config.EMBED_DIM)
            fids[i] = r["id"]
            pids[i] = r["photo_id"]
            fpx[i] = r["face_px"] or 0.0
            if r["sharp"] is not None:
                shp[i] = r["sharp"]
        self.matrix, self.face_ids, self.photo_ids, self.face_px = mat, fids, pids, fpx
        self.face_sharp = shp
        self._dirty = False

    def photo(self, photo_id: int) -> sqlite3.Row | None:
        with self._lock:
            return self.conn.execute("SELECT * FROM photos WHERE id=?", (photo_id,)).fetchone()

    def photos_by_ids(self, ids: list[int]) -> dict[int, sqlite3.Row]:
        if not ids:
            return {}
        out: dict[int, sqlite3.Row] = {}
        with self._lock:
            for i in range(0, len(ids), 500):
                chunk = ids[i:i + 500]
                q = "SELECT * FROM photos WHERE id IN (%s)" % ",".join("?" * len(chunk))
                for r in self.conn.execute(q, chunk):
                    out[r["id"]] = r
        return out

    def face(self, face_id: int) -> sqlite3.Row | None:
        with self._lock:
            return self.conn.execute("SELECT * FROM faces WHERE id=?", (face_id,)).fetchone()

    def faces_by_ids(self, ids: list[int]) -> dict[int, sqlite3.Row]:
        if not ids:
            return {}
        out: dict[int, sqlite3.Row] = {}
        with self._lock:
            for i in range(0, len(ids), 500):
                chunk = ids[i:i + 500]
                q = "SELECT * FROM faces WHERE id IN (%s)" % ",".join("?" * len(chunk))
                for r in self.conn.execute(q, chunk):
                    out[r["id"]] = r
        return out

    def folder_map(self, limit: int = 12, samples: int = 8) -> list[dict]:
        """Per-folder photo/face counts plus a few real filenames.

        This is what the neural field is built from -- each hub is an actual
        folder in the library, sized by how many photos it holds, so the
        visual is a picture of the real index rather than decoration.
        """
        with self._lock:
            rows = self.conn.execute(
                """SELECT folder, COUNT(*) AS photos, COALESCE(SUM(n_faces),0) AS faces
                     FROM photos GROUP BY folder
                     ORDER BY photos DESC LIMIT ?""", (limit,)).fetchall()
            out = []
            for r in rows:
                names = self.conn.execute(
                    "SELECT filename FROM photos WHERE folder=? ORDER BY id LIMIT ?",
                    (r["folder"], samples)).fetchall()
                out.append({
                    "path": r["folder"],
                    "name": Path(r["folder"]).name or r["folder"],
                    "photos": r["photos"],
                    "faces": r["faces"],
                    "samples": [n["filename"] for n in names],
                })
        return out

    def stats(self) -> dict:
        with self._lock:
            c = self.conn.cursor()
            n_photos = c.execute("SELECT COUNT(*) FROM photos").fetchone()[0]
            n_faces = c.execute("SELECT COUNT(*) FROM faces").fetchone()[0]
            n_with = c.execute("SELECT COUNT(*) FROM photos WHERE n_faces>0").fetchone()[0]
            n_people = c.execute("SELECT COUNT(*) FROM people").fetchone()[0]
            folders = [r[0] for r in c.execute(
                "SELECT DISTINCT folder FROM photos LIMIT 50").fetchall()]
        return {
            "photos": n_photos,
            "faces": n_faces,
            "photos_with_faces": n_with,
            "people": n_people,
            "folders": folders,
            "roots": self.get_meta("roots", "") or "",
        }

    # ------------------------------------------------------------- people
    def reset_people(self) -> None:
        with self._lock:
            self.conn.execute("DELETE FROM people")
            self.conn.execute("UPDATE faces SET person_id=NULL")
            self.conn.commit()

    def save_people(self, labels: np.ndarray, face_ids: np.ndarray) -> int:
        """Persist cluster assignments (label -1 means unclustered).

        Names survive regrouping: each new group inherits the name of the old
        named person that most of its faces belonged to. Before, pressing
        "Group faces into people" after indexing a few more photos erased
        every name typed in so far. Returns how many names were carried over.
        """
        with self._lock:
            old_person = {r[0]: r[1] for r in self.conn.execute(
                "SELECT id, person_id FROM faces WHERE person_id IS NOT NULL")}
            old_names = {r[0]: r[1] for r in self.conn.execute(
                "SELECT id, name FROM people WHERE name IS NOT NULL AND name != ''")}

            # votes[new_label][old_person] = faces shared
            votes: dict[int, dict[int, int]] = {}
            for l, fid in zip(labels, face_ids):
                if l < 0:
                    continue
                op = old_person.get(int(fid))
                if op in old_names:
                    v = votes.setdefault(int(l), {})
                    v[op] = v.get(op, 0) + 1
            new_names: dict[int, str] = {}
            taken: set[int] = set()
            # Biggest overlaps first, so a name goes to the group that is
            # most clearly the same person when an old group was split.
            for l, op, n in sorted(((l, op, n) for l, v in votes.items() for op, n in v.items()),
                                   key=lambda t: -t[2]):
                if l in new_names or op in taken:
                    continue
                new_names[l] = old_names[op]
                taken.add(op)

            self.conn.execute("UPDATE faces SET person_id=NULL")
            self.conn.executemany(
                "UPDATE faces SET person_id=? WHERE id=?",
                [(int(l), int(fid)) for l, fid in zip(labels, face_ids) if l >= 0],
            )
            self.conn.execute("DELETE FROM people")
            self.conn.execute("INSERT INTO people (id) SELECT DISTINCT person_id FROM faces "
                              "WHERE person_id IS NOT NULL")
            self.conn.executemany("UPDATE people SET name=? WHERE id=?",
                                  [(n, l) for l, n in new_names.items()])
            self._refresh_people()
            self.conn.commit()
            self._dirty = True
        return len(new_names)

    def _refresh_people(self) -> None:
        """Recompute counts and cover faces; drop people with no faces left.

        Caller holds the lock and commits. The cover is the person's largest
        face, preferring sharp ones, so the People wall shows a clear shot.
        """
        self.conn.execute(
            "DELETE FROM people WHERE id NOT IN "
            "(SELECT DISTINCT person_id FROM faces WHERE person_id IS NOT NULL)")
        self.conn.execute(
            """UPDATE people SET
                 n_faces  = (SELECT COUNT(*) FROM faces f WHERE f.person_id = people.id),
                 n_photos = (SELECT COUNT(DISTINCT photo_id) FROM faces f
                              WHERE f.person_id = people.id),
                 cover    = (SELECT id FROM faces f WHERE f.person_id = people.id
                              ORDER BY f.face_px * (0.5 + COALESCE(f.sharp, 0.5)) DESC
                              LIMIT 1)""")

    def merge_people(self, ids: list[int]) -> int:
        """Fold several people into the first one. Keeps the first name found."""
        ids = [int(i) for i in ids]
        if len(ids) < 2:
            raise ValueError("pick at least two people to merge")
        into, rest = ids[0], ids[1:]
        with self._lock:
            names = {r[0]: r[1] for r in self.conn.execute(
                "SELECT id, name FROM people WHERE id IN (%s)" % ",".join("?" * len(ids)), ids)}
            name = next((names[i] for i in ids if names.get(i)), None)
            self.conn.executemany("UPDATE faces SET person_id=? WHERE person_id=?",
                                  [(into, i) for i in rest])
            self.conn.execute("UPDATE people SET name=? WHERE id=?", (name, into))
            self._refresh_people()
            self.conn.commit()
        return into

    def remove_face_from_person(self, face_id: int) -> None:
        """'Not this person': unlink one face from its group."""
        with self._lock:
            self.conn.execute("UPDATE faces SET person_id=NULL WHERE id=?", (int(face_id),))
            self._refresh_people()
            self.conn.commit()

    def person_faces(self, person_id: int) -> list[tuple[int, int]]:
        """(photo_id, face_id) for each photo of a person: their best face in it."""
        with self._lock:
            rows = self.conn.execute(
                """SELECT photo_id, id FROM faces WHERE person_id=?
                   ORDER BY photo_id, face_px DESC""", (person_id,)).fetchall()
        out, seen = [], set()
        for pid, fid in rows:
            if pid not in seen:
                seen.add(pid)
                out.append((pid, fid))
        return out

    def named_people_by_photo(self) -> dict[int, list[str]]:
        """photo_id -> names of the named people in it (for keyword export)."""
        with self._lock:
            rows = self.conn.execute(
                """SELECT DISTINCT f.photo_id, p.name FROM faces f
                   JOIN people p ON p.id = f.person_id
                   WHERE p.name IS NOT NULL AND p.name != ''""").fetchall()
        out: dict[int, list[str]] = {}
        for pid, name in rows:
            out.setdefault(pid, []).append(name)
        return out

    def people(self, limit: int = 500) -> list[sqlite3.Row]:
        with self._lock:
            return self.conn.execute(
                "SELECT * FROM people ORDER BY n_photos DESC, n_faces DESC LIMIT ?", (limit,)
            ).fetchall()

    def person_photos(self, person_id: int) -> list[int]:
        with self._lock:
            rows = self.conn.execute(
                "SELECT DISTINCT photo_id FROM faces WHERE person_id=?", (person_id,)
            ).fetchall()
        return [r[0] for r in rows]

    def rename_person(self, person_id: int, name: str) -> None:
        with self._lock:
            self.conn.execute("UPDATE people SET name=? WHERE id=?", (name, person_id))
            self.conn.commit()

    def close(self) -> None:
        with self._lock:
            self.conn.close()
