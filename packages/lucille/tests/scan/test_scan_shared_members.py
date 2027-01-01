"""A ``CopybookFiles`` lookup's member lists, shared by content hash.

Each scan worker otherwise parses a copybook's text once per worker that
touches it. A shared dict keyed by content hash lets the first worker's
read answer the others; the lists are pure functions of the file's bytes,
and containment is still checked before a hit is used.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

from lucille.scan import context


def _library(tmp_path: Path) -> Path:
    copy_dir = tmp_path / "copy"
    copy_dir.mkdir()
    (copy_dir / "TOP.cpy").write_text("       COPY MID.\n       01  T PIC X.\n")
    (copy_dir / "MID.cpy").write_text("       COPY LEAF.\n       01  M PIC X.\n")
    (copy_dir / "LEAF.cpy").write_text("       01  L PIC X.\n")
    return copy_dir


def test_a_shared_lookup_answers_without_parsing(tmp_path: Path) -> None:
    copy_dir = _library(tmp_path)
    shared: dict[str, list[str]] = {}
    first = context.CopybookFiles([str(copy_dir)], {}, shared)
    expected = first.fingerprint(["TOP"])
    assert shared, "the first lookup read the members into the shared cache"
    assert set(first.used_members()) == set(shared)

    second = context.CopybookFiles([str(copy_dir)], {}, shared)
    with patch.object(context, "members", side_effect=AssertionError("parsed again")):
        assert second.fingerprint(["TOP"]) == expected
    # the shared hit is kept local, so the next scan keeps the members
    assert second.used_members() and set(second.used_members()) <= set(shared)


def test_without_a_shared_cache_a_second_lookup_parses_again(
    tmp_path: Path,
) -> None:
    copy_dir = _library(tmp_path)
    first = context.CopybookFiles([str(copy_dir)], {})
    expected = first.fingerprint(["TOP"])
    second = context.CopybookFiles([str(copy_dir)], {})
    calls: list[str] = []
    original = context.members

    def counting(text: str, rel: str) -> list[str]:
        calls.append(rel)
        return original(text, rel)

    with patch.object(context, "members", counting):
        assert second.fingerprint(["TOP"]) == expected
    assert calls, "a lookup with no shared cache reads the members itself"
