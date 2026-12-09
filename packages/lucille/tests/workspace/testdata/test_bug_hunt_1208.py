"""Regression test for the `lu testdata` command finding of the 2026-12-08
bug hunt: a run removes the files an earlier run wrote and it does not."""

from __future__ import annotations

from pathlib import Path

import pytest

from lucille.workspace.testdata.cli import _earlier_files, _remove_earlier


def test_files_of_an_earlier_run_are_removed(tmp_path: Path) -> None:
    # 12: --out kept files an earlier run wrote and this one does not.
    (tmp_path / "readable").mkdir()
    for name in ("OLD.PS", "KEEP.PS"):
        (tmp_path / name).write_bytes(b"x")
        (tmp_path / "readable" / f"{name}.csv").write_text("x")
    (tmp_path / "testdata.json").write_text(
        '{"version": 1, "files": [{"file": "OLD.PS"}, {"file": "KEEP.PS"},'
        ' {"file": "../x"}, {"file": "notes.txt "}]}'
    )
    (tmp_path / "notes.txt").write_text("mine")
    earlier = _earlier_files(tmp_path)
    assert earlier == ["OLD.PS", "KEEP.PS"]  # no path, nothing but dataset names
    _remove_earlier(tmp_path, earlier, {"KEEP.PS"})
    assert not (tmp_path / "OLD.PS").exists()
    assert not (tmp_path / "readable" / "OLD.PS.csv").exists()
    assert (tmp_path / "KEEP.PS").exists() and (tmp_path / "notes.txt").exists()


def test_cleanup_goes_through_no_readable_link(tmp_path: Path) -> None:
    # review of PR 138: a readable folder that links out of --out is left.
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "OLD.PS.csv").write_text("theirs")
    out = tmp_path / "out"
    out.mkdir()
    try:
        (out / "readable").symlink_to(elsewhere, target_is_directory=True)
    except OSError:
        pytest.skip("symbolic links not available")
    (out / "OLD.PS").write_bytes(b"x")
    _remove_earlier(out, ["OLD.PS"], set())
    assert not (out / "OLD.PS").exists()
    assert (elsewhere / "OLD.PS.csv").exists()
