"""A ``.cbl`` member that opens with ``IDENTIFICATION DIVISION`` is a program,
whatever its line ends: COPY skips it for a later record member.

The shared header check once ran a multi-line regex over raw bytes, which
starts a line after ``\\n`` only, so a CR-only member slipped through as a
copybook (the text-mode read before it turned ``\\r`` into ``\\n``).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from lucille.cobol._suffixes import head_starts_program
from lucille.cobol.preprocess.models import CopybookSearchPath
from lucille.cobol.preprocess.path_resolver import PathResolver

LINES = ["      * note", "       IDENTIFICATION DIVISION."]


@pytest.mark.parametrize("end", ["\n", "\r\n", "\r"])
def test_header_found_after_a_comment_whatever_the_line_end(end: str) -> None:
    assert head_starts_program((end.join(LINES) + end).encode())


@pytest.mark.parametrize("end", ["\n", "\r\n", "\r"])
def test_copy_skips_a_division_header_member(tmp_path: Path, end: str) -> None:
    first, second = tmp_path / "first", tmp_path / "second"
    first.mkdir()
    second.mkdir()
    (first / "XREC.cbl").write_bytes((end.join(LINES) + end).encode())
    (second / "XREC.cpy").write_text("       01 X-REC PIC X.\n")
    resolver = PathResolver(CopybookSearchPath([str(first), str(second)]))
    found = resolver.resolve("XREC")
    assert Path(found).parent.name == "second"


def _late_header(end: str, comments: int) -> bytes:
    return (end.join(["      *"] * comments + [LINES[1]]) + end).encode()


@pytest.mark.parametrize("end", ["\n", "\r\n"])
def test_crlf_ends_see_as_far_as_lf_ends(end: str) -> None:
    # 470 comment lines: 3,760 characters once line ends are one each, but
    # 4,230 bytes with CRLF (past a 4 KiB raw read)
    assert head_starts_program(_late_header(end, 470))
    # the window stays 4,096 characters, whatever the line ends
    assert not head_starts_program(_late_header(end, 520))


def test_copy_skips_a_crlf_member_whose_header_is_past_4_kib_bytes(
    tmp_path: Path,
) -> None:
    early, later = tmp_path / "EARLY", tmp_path / "LATER"
    early.mkdir()
    later.mkdir()
    (early / "XREC.cbl").write_bytes(_late_header("\r\n", 470))
    (later / "XREC.cpy").write_text("       01 X-REC PIC X.\n")
    resolver = PathResolver(CopybookSearchPath([str(early), str(later)]))
    assert Path(resolver.resolve("XREC")).parent.name == "LATER"
