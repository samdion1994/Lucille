"""Regression test for the `lu testdata` command finding of the 2026-12-08
bug hunt: a run removes the files an earlier run wrote and it does not."""

from __future__ import annotations

from pathlib import Path

from lucille.workspace.testdata.cli import _remove_earlier


def test_files_of_an_earlier_run_are_removed(tmp_path: Path) -> None:
    # 12: --out kept files an earlier run wrote and this one does not.
    (tmp_path / "readable").mkdir()
    for name in ("OLD.PS", "KEEP.PS"):
        (tmp_path / name).write_bytes(b"x")
        (tmp_path / "readable" / f"{name}.csv").write_text("x")
    (tmp_path / "testdata.json").write_text(
        '{"files": [{"file": "OLD.PS"}, {"file": "KEEP.PS"}, {"file": "../x"}]}'
    )
    (tmp_path / "notes.txt").write_text("mine")
    _remove_earlier(tmp_path, {"KEEP.PS"})
    assert not (tmp_path / "OLD.PS").exists()
    assert not (tmp_path / "readable" / "OLD.PS.csv").exists()
    assert (tmp_path / "KEEP.PS").exists() and (tmp_path / "notes.txt").exists()
