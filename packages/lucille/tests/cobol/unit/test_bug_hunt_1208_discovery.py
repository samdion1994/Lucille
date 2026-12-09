"""Regression tests for the COBOL discovery and COPY findings of the
2026-12-08 bug hunt (scan thread): a stray copybook hides no programs,
Panvalet and Librarian includes count, and a COPY in an inactive >>IF does
not."""

from __future__ import annotations

from pathlib import Path

import pytest

from lucille.cobol.cli.commands.check import discover_layout
from lucille.cobol.deps import program_deps

T1 = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. T1.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-A.
           COPY CPYA.
       01  WS-OUT PIC X(10).
       PROCEDURE DIVISION.
           MOVE A-NAME TO WS-OUT
           DISPLAY WS-OUT
           GOBACK.
"""

CPYA = "           05  A-ID    PIC 9(4).\n           05  A-NAME  PIC X(10).\n"


def test_stray_copybook_does_not_hide_programs(tmp_path: Path) -> None:
    # 2: a folder holding a .cpy dropped every program in it and below it.

    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "T1.cbl").write_text(T1)
    (tmp_path / "src" / "CPYA.cpy").write_text(CPYA)
    (tmp_path / "src" / "CUSTREC.cbl").write_text("       01  CUST-REC PIC X.\n")
    layout = discover_layout(str(tmp_path))
    names = sorted(Path(p).name for p in layout.programs)
    assert names == ["T1.cbl"]


def test_librarian_and_panvalet_includes() -> None:
    # 8: ++INCLUDE and -INC were dropped silently.

    source = (
        "       IDENTIFICATION DIVISION.\n       PROGRAM-ID. PO.\n"
        "       DATA DIVISION.\n       WORKING-STORAGE SECTION.\n"
        "       ++INCLUDE PANV1\n       -INC LIBR1\n"
        "       PROCEDURE DIVISION.\n           GOBACK.\n"
    )
    assert sorted(program_deps(source, "PO.cbl")["copybooks"]) == ["LIBR1", "PANV1"]


def test_copy_in_inactive_branch_is_not_included() -> None:
    # 10

    source = (
        "       IDENTIFICATION DIVISION.\n       PROGRAM-ID. PM.\n"
        "       DATA DIVISION.\n       WORKING-STORAGE SECTION.\n"
        "       COPY C1.\n       >>IF FOO DEFINED\n       COPY C4.\n"
        "       >>END-IF\n       PROCEDURE DIVISION.\n           GOBACK.\n"
    )
    assert program_deps(source, "PM.cbl")["copybooks"] == ["C1"]


def test_a_program_beside_a_copybook_is_checked_when_it_changes(
    tmp_path: Path,
) -> None:
    # review of PR 138: T1 was kept as a program, but kind_of still called it
    # a copybook, so a change to T1 alone checked nothing.
    from lucille.cobol.cli.commands.check import plan_check

    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "T1.cbl").write_text(T1)
    (tmp_path / "src" / "CPYA.cpy").write_text(CPYA)
    layout = discover_layout(str(tmp_path))
    t1 = str(tmp_path / "src" / "T1.cbl")
    assert layout.kind_of(t1) == "program"
    assert plan_check(layout, [t1]).programs == [t1]


HEADERLESS = (
    "       COPY HDR.\n"
    "       DATA DIVISION.\n"
    "       WORKING-STORAGE SECTION.\n"
    "       01  WS-A PIC X.\n"
    "       PROCEDURE DIVISION.\n"
    "           GOBACK.\n"
)


def test_a_program_whose_header_comes_from_copy_stays_a_program(
    tmp_path: Path,
) -> None:
    # review of PR 138: a program that COPYs its IDENTIFICATION DIVISION and
    # PROGRAM-ID still names its own divisions.
    from lucille.cobol.preprocess.path_resolver import may_be_program

    main = tmp_path / "MAIN.cbl"
    main.write_text(HEADERLESS)
    data_only = tmp_path / "REC.cbl"
    data_only.write_text("       01  REC.\n           05  F PIC X.\n")
    assert may_be_program(str(main))
    assert not may_be_program(str(data_only))


def test_the_copybook_order_is_part_of_the_facts_cache_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from lucille.cobol._facts_cache import FactsCache

    monkeypatch.delenv("LUCILLE_COPYBOOK_ORDER", raising=False)
    plain = FactsCache(tmp_path, "ns", ("x",))._digest("P.cbl")
    monkeypatch.setenv("LUCILLE_COPYBOOK_ORDER", "nearest")
    nearest = FactsCache(tmp_path, "ns", ("x",))._digest("P.cbl")
    assert plain != nearest


def test_librarian_directives_end_at_a_crlf() -> None:
    from lucille.cobol.preprocess.copy_statement_parser import (
        extract_copy_statements,
    )

    found = extract_copy_statements("       ++INCLUDE REC\r\n       -INC R2\r\n")
    assert [(c.member_name, c.original_text) for c in found] == [
        ("REC", "++INCLUDE REC"),
        ("R2", "-INC R2"),
    ]
