"""Index storage, face search and the People features (names, merge, fixes)."""
from __future__ import annotations

import numpy as np

from facefinder import search as search_mod
from tests.conftest import fake_face, person_vector


def add(store, path, faces, taken=None, commit=True):
    return store.add_photo(path=path, mtime=1.0, size=10, width=640, height=480,
                           work_w=640, work_h=480, faces=faces, taken=taken, commit=commit)


def test_search_finds_only_the_right_person(store):
    add(store, "/ev/a.jpg", [fake_face(1, seed=1)])
    add(store, "/ev/b.jpg", [fake_face(1, seed=2), fake_face(2, x=300, seed=3)])
    add(store, "/ev/c.jpg", [fake_face(2, seed=4)])

    res = search_mod.search(store, person_vector(1)[None, :])
    assert {r["filename"] for r in res["results"]} == {"a.jpg", "b.jpg"}
    assert all(r["confidence"] == "high" for r in res["results"])


def test_together_mode_requires_everyone(store):
    add(store, "/ev/a.jpg", [fake_face(1, seed=1)])
    add(store, "/ev/b.jpg", [fake_face(1, seed=2), fake_face(2, x=300, seed=3)])
    q = np.stack([person_vector(1), person_vector(2)])
    res = search_mod.search(store, q, mode="all")
    assert [r["filename"] for r in res["results"]] == ["b.jpg"]


def test_results_carry_best_shot_fields(store):
    add(store, "/ev/sharp.jpg", [fake_face(1, sharp=0.9, seed=1)], taken=100.0)
    add(store, "/ev/soft.jpg", [fake_face(1, sharp=0.1, seed=2)], taken=101.0)
    res = {r["filename"]: r for r in search_mod.search(store, person_vector(1)[None, :])["results"]}
    assert res["sharp.jpg"]["sharp"] == 0.9 and not res["sharp.jpg"]["blurry"]
    assert res["soft.jpg"]["blurry"]
    assert res["soft.jpg"]["taken"] == 101.0


def test_uncommitted_batch_is_visible_and_committed(store):
    for i in range(5):
        add(store, f"/ev/{i}.jpg", [fake_face(1, seed=i)], commit=False)
    store.commit()
    assert store.stats()["photos"] == 5


def test_media_round_trip_and_cleanup(store):
    pid = add(store, "/ev/a.jpg", [fake_face(1)])
    fid = store.face_ids_for_photo(pid)[0]
    store.put_media(f"f:{fid}", b"jpeg-bytes", commit=True)
    assert store.get_media(f"f:{fid}") == b"jpeg-bytes"
    # Re-indexing the photo replaces its faces; the old crop must go with them.
    add(store, "/ev/a.jpg", [fake_face(1)])
    assert store.get_media(f"f:{fid}") is None


def _cluster(store):
    return search_mod.cluster_people(store, min_face_px=0, min_cluster=1)


def test_names_survive_regrouping(store):
    add(store, "/ev/a.jpg", [fake_face(1, seed=1)])
    add(store, "/ev/b.jpg", [fake_face(1, seed=2)])
    add(store, "/ev/c.jpg", [fake_face(2, seed=3)])
    _cluster(store)
    alice = next(p for p in store.people() if p["n_photos"] == 2)
    store.rename_person(alice["id"], "Alice")

    add(store, "/ev/d.jpg", [fake_face(1, seed=4)])   # more photos arrive
    out = _cluster(store)
    assert out["names_kept"] == 1
    named = [p for p in store.people() if p["name"] == "Alice"]
    assert len(named) == 1 and named[0]["n_photos"] == 3


def test_merge_and_remove_face(store):
    add(store, "/ev/a.jpg", [fake_face(1, seed=1)])
    add(store, "/ev/b.jpg", [fake_face(2, seed=2)])
    _cluster(store)
    ids = [p["id"] for p in store.people()]
    assert len(ids) == 2
    store.rename_person(ids[1], "Bob")
    into = store.merge_people(ids)
    people = store.people()
    assert len(people) == 1 and people[0]["id"] == into
    assert people[0]["name"] == "Bob" and people[0]["n_photos"] == 2

    photo, face = store.person_faces(into)[0]
    store.remove_face_from_person(face)
    assert store.people()[0]["n_photos"] == 1


def test_forget_folder_keeps_other_names(store):
    add(store, "/ev1/a.jpg", [fake_face(1, seed=1)])
    add(store, "/ev2/b.jpg", [fake_face(1, seed=2)])
    add(store, "/ev2/c.jpg", [fake_face(2, seed=3)])
    _cluster(store)
    for p in store.people():
        store.rename_person(p["id"], f"P{p['id']}")
    store.forget_folder("/ev1")
    names = {p["name"] for p in store.people()}
    assert len(names) == 2 and None not in names


def test_named_people_by_photo(store):
    pid = add(store, "/ev/a.jpg", [fake_face(1, seed=1), fake_face(2, x=300, seed=2)])
    _cluster(store)
    for p in store.people():
        store.rename_person(p["id"], "Ann" if p["id"] == 0 else None)
    assert store.named_people_by_photo() == {pid: ["Ann"]}
