"""Folder scanning, the indexing pipeline and the folder watcher."""
from __future__ import annotations

import os
import time

from facefinder import config
from facefinder.indexer import FolderWatcher, Indexer, scan_folder, scan_folder_stats
from tests.conftest import make_photo


def test_scan_skips_hidden_junk_and_own_output(tmp_path):
    make_photo(tmp_path / "ev" / "a.jpg", 11)
    make_photo(tmp_path / "ev" / "sub" / "deep" / "b.JPG", 11)
    make_photo(tmp_path / "ev" / ".hidden" / "c.jpg", 11)
    make_photo(tmp_path / "ev" / "node_modules" / "d.jpg", 11)
    (tmp_path / "ev" / "._a.jpg").write_bytes(b"mac resource fork")
    (tmp_path / "ev" / "notes.txt").write_text("x")

    found = scan_folder(tmp_path / "ev")
    assert [os.path.basename(f) for f in found] == ["a.jpg", "b.JPG"]
    assert all(os.path.isabs(f) for f in found)

    stats = scan_folder_stats(tmp_path / "ev")
    mtime, size = stats[found[0]]
    assert size == os.path.getsize(found[0]) and mtime > 0


def test_scan_ignores_the_apps_own_data_dir(tmp_path):
    make_photo(config.DATA_DIR / "thumbs" / "x.jpg", 11)
    make_photo(config.DATA_DIR.parent / "real.jpg", 11)
    names = [os.path.basename(f) for f in scan_folder(config.DATA_DIR.parent)]
    assert "real.jpg" in names and "x.jpg" not in names


def test_index_run_stores_faces_thumbs_and_crops(tmp_path, store, engine):
    make_photo(tmp_path / "ev" / "solo.jpg", 11)       # person 1
    make_photo(tmp_path / "ev" / "pair.jpg", 12)       # persons 1 and 2
    make_photo(tmp_path / "ev" / "empty.jpg", 0)       # nobody

    ix = Indexer(store, engine)
    p = ix.run([str(tmp_path / "ev")])
    assert p.state == "done" and p.done == 3 and p.faces == 3 and p.failed == 0
    assert p.timing()["slowest"] in {"reading photos", "finding faces", "saving"}

    s = store.stats()
    assert (s["photos"], s["faces"], s["photos_with_faces"]) == (3, 3, 2)
    for row in store.photos_by_ids(list(range(1, 4))).values():
        from facefinder.store import photo_key
        assert store.get_media(f"t:{photo_key(row['path'])}")
    for fid in store.face_ids_for_photo(1):
        assert store.get_media(f"f:{fid}")

    # Nothing changed: a second run skips every file.
    p2 = ix.run([str(tmp_path / "ev")])
    assert (p2.done, p2.skipped) == (0, 3)


def test_pending_and_watcher_pick_up_new_photos(tmp_path, store, engine):
    ev = tmp_path / "ev"
    make_photo(ev / "a.jpg", 11)
    ix = Indexer(store, engine)
    ix.run([str(ev)])
    assert ix.pending([str(ev)]) == (0, 0)

    make_photo(ev / "b.jpg", 21)
    (ev / "a.jpg").unlink()
    assert ix.pending([str(ev)]) == (1, 1)

    w = FolderWatcher(ix, store, interval=5)
    w.set_enabled(True)
    assert w.check_once() == 1
    for _ in range(100):
        if not ix.running:
            break
        time.sleep(0.05)
    assert ix.progress.watch and ix.progress.state == "done"
    assert [r["filename"] for r in store.conn.execute("SELECT filename FROM photos")] == ["b.jpg"]
    assert ix.pending([str(ev)]) == (0, 0)


def test_index_run_groups_people_on_its_own(tmp_path, store, engine):
    make_photo(tmp_path / "ev" / "solo.jpg", 11)       # person 1
    make_photo(tmp_path / "ev" / "pair.jpg", 12)       # persons 1 and 2

    ix = Indexer(store, engine)
    p = ix.run([str(tmp_path / "ev")])
    # Person 1 is in both photos -> one group; person 2 appears once, which
    # is below the two-face minimum for a group.
    assert p.state == "done" and p.people == 1
    assert p.snapshot()["people"] == 1 and "1 people" in p.message
    assert store.stats()["people"] == 1

    # A name typed in the People tab survives the regroup a new photo causes.
    pid = store.people()[0]["id"]
    store.conn.execute("UPDATE people SET name='Sara' WHERE id=?", (pid,))
    store.conn.commit()
    make_photo(tmp_path / "ev" / "again.jpg", 11)
    p2 = ix.run([str(tmp_path / "ev")])
    assert p2.done == 1 and p2.people == 1
    assert store.people()[0]["name"] == "Sara"

    # Nothing changed: no regroup.
    p3 = ix.run([str(tmp_path / "ev")])
    assert p3.done == 0 and p3.people is None


def test_old_index_that_was_never_grouped_gets_grouped(tmp_path, store, engine):
    make_photo(tmp_path / "ev" / "a.jpg", 11)
    make_photo(tmp_path / "ev" / "b.jpg", 11)
    ix = Indexer(store, engine)
    ix.run([str(tmp_path / "ev")])
    # Simulate an index built before grouping ran automatically.
    store.reset_people()
    store.conn.execute("DELETE FROM meta WHERE key='people_grouped'")
    store.conn.commit()

    p = ix.run([str(tmp_path / "ev")])          # no file changed
    assert p.done == 0 and p.people == 1
