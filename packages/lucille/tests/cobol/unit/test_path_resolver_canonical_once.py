"""PathResolver canonicalizes each path once, not five times per member.

Every ``resolve()`` canonicalized the excluded program path twice, the
candidate once, and the candidate and its search directory again for the
containment check: five ``realpath`` calls per member, each expensive on
Windows (about 40% of a warm 3,000-COPY expansion there). The answers must
not change: exclusion, containment and the search order behave as before.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from lucille.cobol.preprocess import PathTraversalError
from lucille.cobol.preprocess import path_resolver as resolver_module
from lucille.cobol.preprocess.models import CopybookSearchPath
from lucille.cobol.preprocess.path_resolver import PathResolver


def _members(folder: Path, count: int) -> None:
    for i in range(count):
        (folder / f"M{i}.cpy").write_text(f"       01  M{i}-REC PIC X.\n")


def test_each_member_is_canonicalized_once(tmp_path: Path, monkeypatch) -> None:
    _members(tmp_path, 50)
    program = str(tmp_path / "PROG.cbl")
    resolver = PathResolver(CopybookSearchPath(directories=[str(tmp_path)]))
    calls = 0
    real = os.path.realpath

    def counting(path, *args, **kwargs):  # type: ignore[no-untyped-def]
        nonlocal calls
        calls += 1
        return real(path, *args, **kwargs)

    monkeypatch.setattr(os.path, "realpath", counting)
    found = [resolver.resolve(f"M{i}", exclude=[program]) for i in range(50)]
    assert found == [os.path.abspath(tmp_path / f"M{i}.cpy") for i in range(50)]
    # One per member, plus the program and the search directory once each.
    assert calls <= 50 + 2, calls


def test_an_excluded_file_is_still_skipped(tmp_path: Path) -> None:
    first = tmp_path / "a"
    second = tmp_path / "b"
    first.mkdir()
    second.mkdir()
    (first / "INQ.cbl").write_text("       01  X PIC X.\n")
    (second / "INQ.cpy").write_text("       01  Y PIC X.\n")
    resolver = PathResolver(CopybookSearchPath(directories=[str(first), str(second)]))
    assert resolver.resolve("INQ") == os.path.abspath(first / "INQ.cbl")
    # Spelled differently from the indexed path, the same file is excluded.
    spelled = str(first / "." / "INQ.cbl")
    assert resolver.resolve("INQ", exclude=[spelled]) == os.path.abspath(
        second / "INQ.cpy"
    )


@pytest.mark.skipif(not hasattr(os, "symlink"), reason="needs symlinks")
def test_a_symlink_leaving_the_search_directory_is_refused(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    library = tmp_path / "lib"
    outside.mkdir()
    library.mkdir()
    (outside / "SECRET.cpy").write_text("       01  S PIC X.\n")
    try:
        os.symlink(outside / "SECRET.cpy", library / "LEAK.cpy")
    except OSError:
        pytest.skip("symlinks not permitted here")
    resolver = PathResolver(CopybookSearchPath(directories=[str(library)]))
    for _ in range(2):  # refused again, not served from a memo
        with pytest.raises(PathTraversalError):
            resolver.resolve("LEAK")


def test_module_still_exposes_the_shared_helpers() -> None:
    assert resolver_module._path_key(".") == os.path.normcase(os.path.realpath("."))
