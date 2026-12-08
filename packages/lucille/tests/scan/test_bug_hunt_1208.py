"""Regression tests for the scan findings of the 2026-12-08 bug hunt."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

from lucille.scan import runner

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


def _rows(db: Path, sql: str, *args: Any) -> list[tuple[Any, ...]]:
    con = sqlite3.connect(db)
    try:
        return con.execute(sql, args).fetchall()
    finally:
        con.close()


def test_copybooks_in_the_checkout_root_still_store_fields(tmp_path: Path) -> None:
    # 1: --copybook-path=. stamped the root directory, which the scan's own
    # database write changed, so no program's fields were stored.
    (tmp_path / "T1.cbl").write_text(T1)
    (tmp_path / "CPYA.cpy").write_text(CPYA)
    db = tmp_path / "lucille-connections.db"
    runner.scan_repository(tmp_path, db, jobs=1, store_results=True)
    sql = "SELECT qualified_name, length FROM data_items ORDER BY 1"
    assert ("WS-A.A-NAME", 10) in _rows(db, sql)
    # A second scan carries them (nothing in the root that matters changed).
    runner.scan_repository(tmp_path, db, jobs=1, store_results=True)
    assert ("WS-A.A-NAME", 10) in _rows(db, sql)


def test_directory_stamp_ignores_database_but_sees_new_member(tmp_path: Path) -> None:
    from lucille.cobol.api import facts_stamp

    before = facts_stamp(str(tmp_path))
    (tmp_path / "lucille-connections.db").write_text("x")
    (tmp_path / "lucille-connections.db-journal").write_text("x")
    (tmp_path / ".lucille").mkdir()
    assert facts_stamp(str(tmp_path)) == before
    (tmp_path / "NEWCPY.cpy").write_text("x")
    assert facts_stamp(str(tmp_path)) != before


def test_stray_copybook_does_not_hide_programs(tmp_path: Path) -> None:
    # 2: a folder holding a .cpy dropped every program in it and below it.
    from lucille.cobol.cli.commands.check import discover_layout

    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "T1.cbl").write_text(T1)
    (tmp_path / "src" / "CPYA.cpy").write_text(CPYA)
    (tmp_path / "src" / "CUSTREC.cbl").write_text("       01  CUST-REC PIC X.\n")
    layout = discover_layout(str(tmp_path))
    names = sorted(Path(p).name for p in layout.programs)
    assert names == ["T1.cbl"]


def _program(name: str, copy: str) -> str:
    return (
        "       IDENTIFICATION DIVISION.\n"
        f"       PROGRAM-ID. {name}.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        "       01  WS-REC.\n"
        f"           COPY {copy}.\n"
        "       PROCEDURE DIVISION.\n"
        "           DISPLAY WS-REC.\n"
        "           GOBACK.\n"
    )


def test_duplicate_copybook_names_take_the_nearest(tmp_path: Path) -> None:
    # 3: every program got the first sorted folder's member.
    for folder in ("cbl", "cpy1", "sub/cbl", "sub/cpy2"):
        (tmp_path / folder).mkdir(parents=True)
    (tmp_path / "cbl" / "PA.cbl").write_text(_program("PA", "RECX"))
    (tmp_path / "sub" / "cbl" / "PB.cbl").write_text(_program("PB", "RECX"))
    (tmp_path / "cpy1" / "RECX.cpy").write_text("           05  WS-ONE  PIC X(4).\n")
    (tmp_path / "sub" / "cpy2" / "RECX.cpy").write_text(
        "           05  WS-TWO  PIC X(9).\n           05  WS-THREE PIC 9(3).\n"
    )
    db = tmp_path / "lucille-connections.db"
    runner.scan_repository(tmp_path, db, jobs=1, store_results=True)
    rows = _rows(db, "SELECT program, qualified_name, length FROM data_items")
    assert ("PB", "WS-REC", 12) in rows
    assert ("PA", "WS-REC", 4) in rows


def test_copybook_fields_after_listing_directives() -> None:
    # 4: EJECT / SKIP1 swallowed the next entries; a letter sequence area
    # gave no fields at all.
    from lucille.scan.measures import copybook_fields

    text = (
        "       01  EJ-REC.\n           05  EJ-A PIC X.\n       EJECT\n"
        "           05  EJ-B PIC X.\n       SKIP1\n           05  EJ-C PIC X.\n"
    )
    assert [f[0] for f in copybook_fields(text)] == ["EJ-REC", "EJ-A", "EJ-B", "EJ-C"]
    tagged = "AB0010 01  SEQ-REC.\nAB0020     05  SEQ-A PIC X.\n"
    assert [f[0] for f in copybook_fields(tagged)] == ["SEQ-REC", "SEQ-A"]


ASM = """\
ASMP     CSECT
         COPY  MYEQU
         MYMAC
         BR    14
         END
"""


def test_asm_library_macro_is_an_include(tmp_path: Path) -> None:
    # 5: the scan parsed HLASM with no macro library.
    (tmp_path / "maclib").mkdir()
    (tmp_path / "ASMP.asm").write_text(ASM)
    (tmp_path / "maclib" / "MYEQU.mac").write_text("R0       EQU   0\n")
    (tmp_path / "maclib" / "MYMAC.mac").write_text(
        "         MACRO\n         MYMAC\n         BR    14\n         MEND\n"
    )
    db = tmp_path / "x.db"
    runner.scan_repository(tmp_path, db, jobs=1)
    names = {
        r[0]
        for r in _rows(
            db, "SELECT target_name FROM connections WHERE type = 'includes'"
        )
    }
    assert {"MYEQU", "MYMAC"} <= names


def test_copybook_saved_as_cbl_is_a_copybook(tmp_path: Path) -> None:
    # 6: a member with no PROGRAM-ID saved as .cbl was filed as a program.
    (tmp_path / "cbl").mkdir()
    (tmp_path / "copylib").mkdir()
    (tmp_path / "cbl" / "PP.cbl").write_text(_program("PP", "CUSTREC"))
    (tmp_path / "copylib" / "CUSTREC.cbl").write_text("           05  C-ID PIC 9(4).\n")
    db = tmp_path / "lucille-connections.db"
    report = runner.scan_repository(tmp_path, db, jobs=1, store_results=True)
    kinds = dict(_rows(db, "SELECT path, kind FROM files"))
    assert kinds["copylib/CUSTREC.cbl"] == "copybook"
    assert _rows(
        db, "SELECT resolution FROM connections WHERE target_name = 'CUSTREC'"
    ) == [("resolved",)]
    assert "incomplete" not in str(report)


NESTED = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. OUT2.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  O-A PIC X(3).
       PROCEDURE DIVISION.
           CALL 'IN2' USING O-A
           GOBACK.
       IDENTIFICATION DIVISION.
       PROGRAM-ID. IN2.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  I-UNUSED PIC X(5).
       LINKAGE SECTION.
       01  L-A PIC X(3).
       PROCEDURE DIVISION USING L-A.
           DISPLAY L-A
           GOBACK.
       END PROGRAM IN2.
       END PROGRAM OUT2.
"""


def test_nested_program_needs_no_mock_and_keeps_its_unused_field(
    tmp_path: Path,
) -> None:
    # 7: the nested program was a mock need, its unused field was missing,
    # and `lu metrics IN2` found nothing.
    from lucille.scan.metrics_cli import find_items

    (tmp_path / "OUT2.cbl").write_text(NESTED)
    db = tmp_path / "x.db"
    runner.scan_repository(tmp_path, db, jobs=1)
    assert not _rows(db, "SELECT * FROM mock_needs WHERE name = 'IN2'")
    assert ("I-UNUSED",) in _rows(
        db, "SELECT name FROM unused_code WHERE kind = 'field'"
    )
    summary = _rows(db, "SELECT text FROM summaries")
    assert summary and "Calls IN2" not in str(summary)
    con = sqlite3.connect(db)
    try:
        found = find_items(con, "IN2")
    finally:
        con.close()
    assert found and found[0]["path"] == "OUT2.cbl"


def test_librarian_and_panvalet_includes() -> None:
    # 8: ++INCLUDE and -INC were dropped silently.
    from lucille.cobol.deps import program_deps

    source = (
        "       IDENTIFICATION DIVISION.\n       PROGRAM-ID. PO.\n"
        "       DATA DIVISION.\n       WORKING-STORAGE SECTION.\n"
        "       ++INCLUDE PANV1\n       -INC LIBR1\n"
        "       PROCEDURE DIVISION.\n           GOBACK.\n"
    )
    assert sorted(program_deps(source, "PO.cbl")["copybooks"]) == ["LIBR1", "PANV1"]


def test_pli_exec_sql_include_is_an_include(tmp_path: Path) -> None:
    # 9
    (tmp_path / "PN.pli").write_text(
        " PN: PROC OPTIONS(MAIN);\n   EXEC SQL INCLUDE SQLCA;\n"
        "   EXEC SQL INCLUDE DCLX;\n END PN;\n"
    )
    (tmp_path / "DCLX.inc").write_text(" DCL X CHAR(1);\n")
    db = tmp_path / "x.db"
    runner.scan_repository(tmp_path, db, jobs=1)
    rows = dict(
        _rows(
            db,
            "SELECT target_name, resolution FROM connections WHERE type = 'includes'",
        )
    )
    assert rows == {"SQLCA": "system", "DCLX": "resolved"}


def test_copy_in_inactive_branch_is_not_included() -> None:
    # 10
    from lucille.cobol.deps import program_deps

    source = (
        "       IDENTIFICATION DIVISION.\n       PROGRAM-ID. PM.\n"
        "       DATA DIVISION.\n       WORKING-STORAGE SECTION.\n"
        "       COPY C1.\n       >>IF FOO DEFINED\n       COPY C4.\n"
        "       >>END-IF\n       PROCEDURE DIVISION.\n           GOBACK.\n"
    )
    assert program_deps(source, "PM.cbl")["copybooks"] == ["C1"]


def test_asm_line_numbers_after_form_feed() -> None:
    # 11: str.splitlines broke a record at a form feed.
    from lucille.scan import asm

    text = "ASML     CSECT\n* page \x0c eject\n         EXTRN SUBQ\n         END\n"
    found = asm.extract_program(text, "ASML.asm", "ASML")
    lines = {c.target_name: c.line for c in found.connections}
    assert lines["SUBQ"] == 3
