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
    db = tmp_path / ".lucille" / "lucille-connections.db"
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
    db = tmp_path / ".lucille" / "lucille-connections.db"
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


def test_unscanned_macro_member_is_in_the_assembler_context(tmp_path: Path) -> None:
    # Review: the macro library loads members the scan skips (a .txt), so
    # adding or changing one must change every assembler program's context;
    # moving the checkout must not.
    (tmp_path / "repo" / "maclib").mkdir(parents=True)
    repo = tmp_path / "repo"
    (repo / "ASMP.asm").write_text(ASM)
    (repo / "maclib" / "MYEQU.mac").write_text("R0       EQU   0\n")

    def context(root: Path) -> str:
        return runner._prepare(runner.discover(root)).asm_context

    before = context(repo)
    (repo / "maclib" / "MYMAC.txt").write_text("         MACRO\n         MYMAC\n")
    added = context(repo)
    assert added != before
    (repo / "maclib" / "MYMAC.txt").write_text("         MACRO\n         MYMAC2\n")
    assert context(repo) != added
    moved = repo.rename(tmp_path / "moved")
    (moved / "maclib" / "MYMAC.txt").write_text("         MACRO\n         MYMAC\n")
    assert context(moved) == added
    # a file the library never loads (the scan database) is no member
    (moved / "maclib" / "scan.db").write_bytes(b"x")
    assert context(moved) == added


def test_copybook_saved_as_cbl_is_a_copybook(tmp_path: Path) -> None:
    # 6: a member with no PROGRAM-ID saved as .cbl was filed as a program.
    (tmp_path / "cbl").mkdir()
    (tmp_path / "copylib").mkdir()
    (tmp_path / "cbl" / "PP.cbl").write_text(_program("PP", "CUSTREC"))
    (tmp_path / "copylib" / "CUSTREC.cbl").write_text("           05  C-ID PIC 9(4).\n")
    db = tmp_path / ".lucille" / "lucille-connections.db"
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


def test_asm_line_numbers_after_form_feed() -> None:
    # 11: str.splitlines broke a record at a form feed.
    from lucille.scan import asm

    text = "ASML     CSECT\n* page \x0c eject\n         EXTRN SUBQ\n         END\n"
    found = asm.extract_program(text, "ASML.asm", "ASML")
    lines = {c.target_name: c.line for c in found.connections}
    assert lines["SUBQ"] == 3


XCTL_FROM = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. PGMA.
       PROCEDURE DIVISION.
           EXEC CICS XCTL PROGRAM('PGMB') END-EXEC
           GOBACK.
"""
XCTL_TO = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. PGMB.
       PROCEDURE DIVISION.
           GOBACK.
"""


def test_xctl_is_not_a_dependency_in_the_blast_radius(tmp_path: Path) -> None:
    # floorplan-mcp 4: every CICS program XCTLs to the menu, so counting XCTL
    # made every program depend on every other one.
    from lucille.scan import metrics

    (tmp_path / "PGMA.cbl").write_text(XCTL_FROM)
    (tmp_path / "PGMB.cbl").write_text(XCTL_TO)
    db = tmp_path / "x.db"
    runner.scan_repository(tmp_path, db, jobs=1)
    con = sqlite3.connect(db)
    try:
        graph = metrics.load_graph(con)
        ids = {row[1]: row[0] for row in con.execute("SELECT id, name FROM files")}
    finally:
        con.close()
    assert ids["PGMB"] in graph.targets[ids["PGMA"]]  # still a target
    assert ids["PGMA"] not in graph.dependents[ids["PGMB"]]


def test_scan_keeps_a_program_whose_header_comes_from_copy(tmp_path: Path) -> None:
    # review of PR 138: no PROGRAM-ID in the unexpanded text, but its own
    # PROCEDURE DIVISION; a member with no data entries is not a copybook.
    from lucille.scan.discover import discover

    (tmp_path / "MAIN.cbl").write_text(
        "       COPY HDR.\n       PROCEDURE DIVISION.\n           GOBACK.\n"
    )
    (tmp_path / "ODD.cbl").write_text("      * only a comment\n")
    (tmp_path / "REC.cbl").write_text("       01  REC.\n           05  F PIC X.\n")
    kinds = {s.path.name: s.kind for s in discover(tmp_path)}
    assert kinds == {"MAIN.cbl": "program", "ODD.cbl": "program", "REC.cbl": "copybook"}


def test_a_copybook_read_alone_keeps_both_branches_copies(tmp_path: Path) -> None:
    # review of PR 138: the includer's symbols are not known when the
    # copybook is extracted alone, so neither branch is dropped.
    (tmp_path / "copy").mkdir()
    (tmp_path / "copy" / "C.cpy").write_text(
        "       >>IF FEATURE DEFINED\n           COPY A.\n       >>ELSE\n"
        "           COPY B.\n       >>END-IF\n"
    )
    for name in ("A", "B"):
        (tmp_path / "copy" / f"{name}.cpy").write_text("           05  X PIC X.\n")
    db = tmp_path / "x.db"
    runner.scan_repository(tmp_path, db, jobs=1)
    rows = _rows(
        db,
        "SELECT target_name FROM connections WHERE type = 'includes'"
        " AND source_name = 'C' ORDER BY target_name",
    )
    assert rows == [("A",), ("B",)]


PD = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. PD.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       >>IF PROD DEFINED
       COPY PRODREC.
       >>ELSE
       COPY TESTREC.
       >>END-IF
       PROCEDURE DIVISION.
           GOBACK.
"""


def test_lucille_toml_define_picks_a_programs_if_branch(tmp_path: Path) -> None:
    # 2026-12-09 bug hunt: the >>IF evaluation for COPY rows took no symbol
    # from lucille.toml, so `define = { PROD = "1" }` kept the ELSE COPY.
    (tmp_path / "src").mkdir()
    (tmp_path / "cpy").mkdir()
    (tmp_path / "src" / "PD.cbl").write_text(PD)
    for name in ("PRODREC", "TESTREC"):
        (tmp_path / "cpy" / f"{name}.cpy").write_text(
            f"       01  {name[:4]}-REC PIC X.\n"
        )
    (tmp_path / "lucille.toml").write_text(
        '[cobol.project]\ncopybook_path = ["cpy"]\ndefine = { PROD = "1" }\n'
    )
    db = tmp_path / "x.db"
    runner.scan_repository(tmp_path, db, jobs=1)
    sql = (
        "SELECT target_name FROM connections WHERE type = 'includes'"
        " AND source_name = 'PD' ORDER BY target_name"
    )
    assert _rows(db, sql) == [("PRODREC",)]
    # Without the symbol, the ELSE branch's COPY is the one read.
    (tmp_path / "lucille.toml").write_text('[cobol.project]\ncopybook_path = ["cpy"]\n')
    runner.scan_repository(tmp_path, db, jobs=1)
    assert _rows(db, sql) == [("TESTREC",)]
