"""lucille.core.discovery.iter_sources."""

import os
from pathlib import Path

import pytest

from lucille.core.discovery import iter_sources


def _tree(root: Path, *names: str) -> None:
    for name in names:
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x")


def _rel(paths: list[Path], root: Path) -> list[str]:
    return [p.relative_to(root).as_posix() for p in paths]


def test_suffixes_any_case_sorted_and_recursive(tmp_path: Path) -> None:
    _tree(tmp_path, "b/B.CBL", "a.cbl", "a.cpy", "c/d/e.cob", "notes.txt")
    found = iter_sources([tmp_path], suffixes=[".cbl", ".COB"])
    assert _rel(found, tmp_path) == ["a.cbl", "b/B.CBL", "c/d/e.cob"]


def test_not_recursive(tmp_path: Path) -> None:
    _tree(tmp_path, "a.cbl", "sub/b.cbl")
    found = iter_sources([tmp_path], suffixes=[".cbl"], recursive=False)
    assert _rel(found, tmp_path) == ["a.cbl"]


def test_hidden_files_and_directories_are_skipped(tmp_path: Path) -> None:
    _tree(tmp_path, ".git/x.cbl", ".hidden.cbl", "ok/.x.cbl", "ok/y.cbl")
    assert _rel(iter_sources([tmp_path], [".cbl"]), tmp_path) == ["ok/y.cbl"]


def test_globs_and_no_filter(tmp_path: Path) -> None:
    _tree(tmp_path, "PAYROLL", "JOB1.jcl", "x.txt")
    assert _rel(iter_sources([tmp_path], globs=["JOB*"]), tmp_path) == ["JOB1.jcl"]
    assert _rel(iter_sources([tmp_path], [".jcl"], globs=["PAY*"]), tmp_path) == [
        "JOB1.jcl",
        "PAYROLL",
    ]
    assert len(iter_sources([tmp_path])) == 3


def test_exclude_by_relative_path_or_name(tmp_path: Path) -> None:
    _tree(tmp_path, "gen/a.cbl", "src/b.cbl", "src/OLD.cbl")
    found = iter_sources([tmp_path], [".cbl"], exclude=["gen/*", "OLD.*"])
    assert _rel(found, tmp_path) == ["src/b.cbl"]


def test_files_are_taken_as_given_and_deduplicated(tmp_path: Path) -> None:
    _tree(tmp_path, "a.cbl", "README")
    found = iter_sources(
        [tmp_path / "README", tmp_path, tmp_path / "a.cbl", tmp_path / "gone.cbl"],
        suffixes=[".cbl"],
    )
    assert _rel(found, tmp_path) == ["README", "a.cbl", "gone.cbl"]


def test_the_same_file_spelled_two_ways_is_listed_once(
    tmp_path: Path, monkeypatch
) -> None:
    _tree(tmp_path, "src/a.cbl")
    monkeypatch.chdir(tmp_path)
    found = iter_sources(["src/a.cbl", "./src/a.cbl", "src", tmp_path / "src"])
    assert found == [Path("src/a.cbl")]


def test_a_path_that_cannot_be_resolved_is_kept_not_raised(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # #391: on Python 3.11 / 3.12 Path.resolve() raises RuntimeError for a
    # symlink loop; 3.13 returns the path. Pin the 3.11 behavior on every
    # Python so the guard is tested wherever this runs.
    _tree(tmp_path, "good.cbl", "bad.cbl")
    real_resolve = Path.resolve

    def resolve(self: Path, strict: bool = False) -> Path:
        if self.name == "bad.cbl":
            raise RuntimeError(f"Symlink loop from {str(self)!r}")
        return real_resolve(self, strict=strict)

    monkeypatch.setattr(Path, "resolve", resolve)
    found = iter_sources([tmp_path], [".cbl"])
    assert _rel(found, tmp_path) == ["bad.cbl", "good.cbl"]
    # Named twice, still listed once.
    again = iter_sources([tmp_path, tmp_path / "bad.cbl"], [".cbl"])
    assert _rel(again, tmp_path) == ["bad.cbl", "good.cbl"]


def test_a_self_referencing_symlink_does_not_stop_discovery(tmp_path: Path) -> None:
    _tree(tmp_path, "good.cbl")
    try:
        os.symlink("bad.cbl", tmp_path / "bad.cbl")
    except OSError as exc:  # Windows without the symlink privilege
        pytest.skip(f"cannot create a symlink here: {exc}")
    found = iter_sources([tmp_path], [".cbl"])
    assert "good.cbl" in _rel(found, tmp_path)
    assert iter_sources([tmp_path / "bad.cbl"])
