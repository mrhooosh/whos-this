from pathlib import Path

from facefinder.locate import locate_folder as _locate, score, _clean_samples


def locate_folder(*a, **k):
    res = _locate(*a, **k)
    assert res["complete"]
    return res["candidates"]


def _make(root: Path, rel: str, data: bytes) -> None:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data)


def test_finds_the_folder_whose_files_match(tmp_path):
    real = tmp_path / "drive" / "events" / "Wedding 2026"
    _make(real, "IMG_1.jpg", b"a" * 100)
    _make(real, "day2/IMG_2.jpg", b"b" * 250)
    # Same name, different contents — must not be picked.
    _make(tmp_path / "home" / "Wedding 2026", "IMG_1.jpg", b"x" * 7)

    samples = [{"rel": "IMG_1.jpg", "size": 100}, {"rel": "day2/IMG_2.jpg", "size": 250}]
    hits = locate_folder("Wedding 2026", samples,
                         roots=[tmp_path / "home", tmp_path / "drive"],
                         use_spotlight=False)
    assert [h["path"] for h in hits] == [str(real.resolve())]
    assert hits[0]["score"] == 1.0


def test_identical_copies_are_all_offered(tmp_path):
    for where in ("a", "b"):
        _make(tmp_path / where / "Party", "p.jpg", b"z" * 40)
    hits = locate_folder("party", [{"rel": "p.jpg", "size": 40}],
                         roots=[tmp_path], use_spotlight=False)
    assert len(hits) == 2 and all(h["score"] == 1.0 for h in hits)


def test_hidden_and_skipped_dirs_are_not_walked(tmp_path):
    _make(tmp_path / ".secret" / "Trip", "a.jpg", b"1")
    _make(tmp_path / "node_modules" / "Trip", "a.jpg", b"1")
    assert locate_folder("Trip", [{"rel": "a.jpg", "size": 1}],
                         roots=[tmp_path], use_spotlight=False) == []


def test_rejects_unsafe_input(tmp_path):
    assert locate_folder("../etc", [], roots=[tmp_path], use_spotlight=False) == []
    assert locate_folder("", [], roots=[tmp_path], use_spotlight=False) == []
    cleaned = _clean_samples([{"rel": "../../etc/passwd", "size": 1},
                              {"rel": "/etc/passwd"}, {"rel": "ok/a.jpg", "size": 3}])
    assert [str(r) for r, _ in cleaned] == ["ok/a.jpg"]


def test_score_counts_size_mismatches_as_misses(tmp_path):
    _make(tmp_path, "a.jpg", b"12345")
    samples = _clean_samples([{"rel": "a.jpg", "size": 5}, {"rel": "b.jpg", "size": 1}])
    assert score(tmp_path, samples) == 0.5
