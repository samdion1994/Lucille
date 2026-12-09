"""Regression tests for the COBOL discovery and COPY findings of the
2026-12-08 bug hunt (scan thread): a stray copybook hides no programs,
Panvalet and Librarian includes count, and a COPY in an inactive >>IF does
not."""

from __future__ import annotations

from pathlib import Path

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
