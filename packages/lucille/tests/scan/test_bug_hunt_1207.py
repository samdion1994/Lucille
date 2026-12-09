"""Regression tests for the scan findings of the 2026-12-07 bug hunt."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

from lucille.scan import runner

PROGRAM = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. T1.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-B.
           COPY CPYB.
       01  WS-OUT PIC X(10).
       PROCEDURE DIVISION.
           MOVE B-NAME TO WS-OUT
           DISPLAY WS-OUT
           GOBACK.
"""


def _rows(db: Path, sql: str) -> list[tuple[Any, ...]]:
    con = sqlite3.connect(db)
    try:
        return con.execute(sql).fetchall()
    finally:
        con.close()


def test_copybook_fields_are_stored_without_config_and_after_init(
    tmp_path: Path,
) -> None:
    # S1 / T1: no lucille.toml copybook_path stored WS-B with length 0, and
    # a scan after `lu init` wrote one carried the stale rows forward.
    (tmp_path / "cbl").mkdir()
    (tmp_path / "cpy").mkdir()
    (tmp_path / "cbl" / "T1.cbl").write_text(PROGRAM)
    (tmp_path / "cpy" / "CPYB.cpy").write_text(
        "           05  B-ID    PIC 9(4).\n           05  B-NAME  PIC X(10).\n"
    )
    db = tmp_path / ".lucille" / "lucille-connections.db"
    sql = "SELECT qualified_name, length FROM data_items ORDER BY 1"
    runner.scan_repository(tmp_path, db, jobs=1, store_results=True)
    assert ("WS-B", 14) in _rows(db, sql)
    assert ("WS-B.B-NAME", 10) in _rows(db, sql)
    context = _rows(db, "SELECT context FROM files WHERE path = 'cbl/T1.cbl'")
    (tmp_path / "lucille.toml").write_text(
        '[cobol]\nversion = 1\n\n[cobol.project]\ncopybook_path = ["cpy"]\n'
    )
    runner.scan_repository(tmp_path, db, jobs=1, store_results=True)
    # The config is part of the program's context: read again, not carried.
    assert _rows(db, "SELECT context FROM files WHERE path = 'cbl/T1.cbl'") != context
    assert ("WS-B.B-NAME", 10) in _rows(db, sql)


P1 = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. P1.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       COPY CPYA REPLACING ==:TAG:== BY ==WS==.
       LINKAGE SECTION.
       01  LK-IOPCB   PIC X.
       01  LK-DBPCB   PIC X(10).
       PROCEDURE DIVISION USING LK-IOPCB LK-DBPCB.
           DISPLAY LK-DBPCB
           IF WS-AMT > 0 DISPLAY WS-ID END-IF
           PERFORM A-PARA THRU A-EXIT.
           GOBACK.
       A-PARA.
           STOP RUN.
       A-EXIT.
           EXIT.
"""


def test_unused_code_leaves_out_using_params_thru_exits_and_replaced_fields(
    tmp_path: Path,
) -> None:
    # S3: a USING parameter; S4: COPY REPLACING; S6: a THRU range's end.
    (tmp_path / "cbl").mkdir()
    (tmp_path / "cpy").mkdir()
    (tmp_path / "cbl" / "P1.cbl").write_text(P1)
    (tmp_path / "cpy" / "CPYA.cpy").write_text(
        "       01  :TAG:-REC.\n"
        "           05  :TAG:-ID   PIC X(4).\n"
        "           05  :TAG:-AMT  PIC 9(4).\n"
        "           05  :TAG:-NOPE PIC 9(4).\n"
    )
    db = tmp_path / ".lucille" / "lucille-connections.db"
    runner.scan_repository(tmp_path, db, jobs=1)
    unused = set(_rows(db, "SELECT kind, name FROM unused_code"))
    assert ("field", "LK-IOPCB") not in unused
    assert ("paragraph", "A-EXIT") not in unused
    assert ("copybook_field", ":TAG:-ID") not in unused
    assert ("copybook_field", ":TAG:-AMT") not in unused
    # A field nothing names is still reported, by its copybook spelling.
    assert ("copybook_field", ":TAG:-NOPE") in unused


def test_a_level_88_value_continuation_names_no_field() -> None:
    # S7: ``1 THROUGH 12.`` continuing a VALUE clause.
    from lucille.scan.measures import copybook_fields

    text = (
        "       01  WS-DATE.\n"
        "           05  WS-MONTH  PIC 99.\n"
        "               88  VALID-MONTH VALUES 2 3\n"
        "                1 THROUGH 12.\n"
        "           05  WS-DAY PIC 99.\n"
    )
    assert [f[0] for f in copybook_fields(text)] == ["WS-DATE", "WS-MONTH", "WS-DAY"]


def test_free_format_copy_is_an_include(tmp_path: Path) -> None:
    # S2: >>SOURCE FORMAT FREE from column 1, a quoted member with a suffix.
    text = (
        ">>SOURCE FORMAT FREE\nIDENTIFICATION DIVISION.\nPROGRAM-ID. F4.\n"
        'DATA DIVISION.\nWORKING-STORAGE SECTION.\ncopy "CPYQ.cpy".\n'
        'COPY CPYR.\nPROCEDURE DIVISION.\n    CALL "freesub".\n    GOBACK.\n'
    )
    (tmp_path / "cbl").mkdir()
    (tmp_path / "cpy").mkdir()
    (tmp_path / "cbl" / "F4.cbl").write_text(text)
    (tmp_path / "cpy" / "CPYQ.cpy").write_text("       01  Q-REC PIC X(4).\n")
    db = tmp_path / ".lucille" / "lucille-connections.db"
    runner.scan_repository(tmp_path, db, jobs=1)
    assert ("CPYQ",) in _rows(
        db, "SELECT target_name FROM connections WHERE type = 'includes'"
    )
    assert ("copybook", "CPYQ") not in set(
        _rows(db, "SELECT kind, name FROM unused_code")
    )


def test_pli_include_members_are_scanned(tmp_path: Path) -> None:
    # S5: ``.inc`` members, and an include saved as ``.pli``.
    (tmp_path / "main.pli").write_text(
        " MAIN: PROC OPTIONS(MAIN);\n  %INCLUDE INCA;\n  %INCLUDE INCB;\n END MAIN;\n"
    )
    (tmp_path / "INCA.inc").write_text(" DCL X CHAR(4);\n")
    (tmp_path / "INCB.pli").write_text(" DCL Y FIXED;\n")
    db = tmp_path / ".lucille" / "lucille-connections.db"
    summary = runner.scan_repository(tmp_path, db, jobs=1, store_results=True)
    kinds = dict(_rows(db, "SELECT path, kind FROM files"))
    assert kinds == {
        "INCA.inc": "copybook",
        "INCB.pli": "copybook",
        "main.pli": "program",
    }
    assert _rows(db, "SELECT resolution FROM connections WHERE type = 'includes'") == [
        ("resolved",),
        ("resolved",),
    ]
    # S8: no COBOL program: nothing to store, and no error for it.
    assert summary.results["error"] is None


def test_a_nested_program_is_not_callable_from_another_file(tmp_path: Path) -> None:
    # S9
    (tmp_path / "OUTER.cbl").write_text(
        "       IDENTIFICATION DIVISION.\n       PROGRAM-ID. OUTER.\n"
        "       PROCEDURE DIVISION.\n           CALL 'INNER1'\n           GOBACK.\n"
        "       IDENTIFICATION DIVISION.\n       PROGRAM-ID. INNER1 IS COMMON.\n"
        "       PROCEDURE DIVISION.\n           GOBACK.\n"
        "       END PROGRAM INNER1.\n       END PROGRAM OUTER.\n"
    )
    (tmp_path / "OTHER.cbl").write_text(
        "       IDENTIFICATION DIVISION.\n       PROGRAM-ID. OTHER.\n"
        "       PROCEDURE DIVISION.\n           CALL 'INNER1'\n           GOBACK.\n"
    )
    db = tmp_path / ".lucille" / "lucille-connections.db"
    runner.scan_repository(tmp_path, db, jobs=1)
    calls = dict(
        _rows(
            db,
            "SELECT f.path, c.resolution FROM connections c"
            " JOIN files f ON f.id = c.source_file_id WHERE c.type = 'calls'",
        )
    )
    assert calls == {"OTHER.cbl": "unresolved", "OUTER.cbl": "resolved"}


TRANEXTR = """\
//TRANEXTR JOB 'X'
//STEP30   EXEC PGM=IEFBR14
//DD01     DD DSN=APP.TRANCATG.PS,DISP=(MOD,DELETE,DELETE),
//            SPACE=(TRK,(1,1))
//STEP50   EXEC PGM=DSNTIAUL
//SYSREC00 DD DSN=APP.TRANCATG.PS,DISP=(NEW,CATLG,DELETE)
//SYSIN    DD *
SELECT * FROM TRANCATG;
/*
"""
DEFGDG = """\
//DALYREJS JOB 'X'
//STEP05   EXEC PGM=IDCAMS
//SYSPRINT DD SYSOUT=*
//SYSIN    DD *
  DEFINE GENERATIONDATAGROUP (NAME(APP.DALYREJS) LIMIT(5) SCRATCH)
/*
"""


def test_iefbr14_delete_and_gdg_define_are_no_writes(tmp_path: Path) -> None:
    # T9 side note / F10: IEFBR14 DISP=(MOD,DELETE) was stored as a write,
    # and a DEFINE GDG counted as a write of the GDG (`lu metrics` "2 write").
    (tmp_path / "jcl").mkdir()
    (tmp_path / "jcl" / "TRANEXTR.jcl").write_text(TRANEXTR)
    (tmp_path / "jcl" / "DALYREJS.jcl").write_text(DEFGDG)
    db = tmp_path / ".lucille" / "lucille-connections.db"
    runner.scan_repository(tmp_path, db, jobs=1, store_results=True)
    modes = set(_rows(db, "SELECT job, step, program, mode FROM dataset_touches"))
    assert ("TRANEXTR", "STEP30", "IEFBR14", "delete") in modes
    assert ("TRANEXTR", "STEP50", "DSNTIAUL", "write") in modes
    assert ("DALYREJS", "STEP05", "IDCAMS", "define") in modes


def test_a_db2_unload_does_not_make_the_file_a_job_loads(monkeypatch) -> None:
    # T9: TRANEXTR's DSNTIAUL write made TRANCATG.PS count as "made", so the
    # README said no job loads TRANCATG.VSAM.KSDS.
    from lucille.scan.testdata import plan as testdata_plan

    con = sqlite3.connect(":memory:")
    con.execute("CREATE TABLE dataset_touches (dataset TEXT, mode TEXT, program TEXT)")
    con.execute(
        "INSERT INTO dataset_touches VALUES ('APP.TRANCATG.PS', 'write', 'DSNTIAUL')"
    )
    layout = testdata_plan.Layout.__new__(testdata_plan.Layout)
    layout.dataset = "APP.TRANCATG.KSDS"
    layout.load_from, layout.load_job = None, None
    layout.writers = ["job TRANCATG (IDCAMS)"]

    class _Plan:
        layouts = [layout]
        root = Path(".")

    monkeypatch.setattr(
        testdata_plan,
        "_repro_pairs",
        lambda _con, _root: [("TRANCATG", "APP.TRANCATG.PS", "APP.TRANCATG.KSDS")],
    )
    testdata_plan._loads(con, _Plan())  # type: ignore[arg-type]
    assert (layout.load_from, layout.load_job) == ("APP.TRANCATG.PS", "TRANCATG")
    assert layout.writers == []


# -- CodeRabbit review on PR 133 ---------------------------------------------


def test_a_pli_procedure_header_with_a_comment_is_a_program(tmp_path: Path) -> None:
    from lucille.scan.discover import SNIFF_BYTES, _pl1_kind

    program = tmp_path / "PAYROLL.pli"
    program.write_text("PAYROLL: /* entry */ PROC OPTIONS(MAIN);\nEND PAYROLL;\n")
    assert _pl1_kind(program, "pl1", "program") == ("pl1", "program")
    member = tmp_path / "DECLS.pli"
    member.write_text("DCL X FIXED BIN(31);\n")
    assert _pl1_kind(member, "pl1", "program") == ("pl1", "copybook")
    # a header past the bytes read is not taken as missing
    late = tmp_path / "LATE.pli"
    late.write_text(" " * SNIFF_BYTES + "LATE: PROC;\nEND LATE;\n")
    assert _pl1_kind(late, "pl1", "program") == ("pl1", "program")


def test_an_inline_comment_does_not_hide_the_next_field() -> None:
    from lucille.scan.measures import copybook_fields

    text = (
        "       01 REC.\n"
        "          05 A PIC X. *> explanation\n"
        "          05 B PIC X.\n"
        "          05 C PIC X(4) VALUE '*>'.\n"
        "          05 D PIC X.\n"
    )
    assert [name for name, _level, _line in copybook_fields(text)] == [
        "REC",
        "A",
        "B",
        "C",
        "D",
    ]


def test_copybook_folders_are_passed_as_one_word(tmp_path: Path) -> None:
    from lucille.scan import results

    db = tmp_path / "x.db"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE files (path TEXT, kind TEXT, language TEXT)")
    con.execute("INSERT INTO files VALUES ('-cpy/CUST.cpy', 'copybook', 'cobol')")
    con.commit()
    con.close()
    assert results._copybook_args(db, tmp_path) == ["--copybook-path=-cpy"]


# -- CodeRabbit review round 2 on PR 133 -------------------------------------


def test_a_compiler_directive_does_not_hide_the_next_field() -> None:
    from lucille.scan.measures import copybook_fields

    text = "       >>SOURCE FORMAT FIXED\n       01 REC PIC X.\n"
    assert [name for name, _level, _line in copybook_fields(text)] == ["REC"]


# -- CodeRabbit review round 3 on PR 133 -------------------------------------


def test_free_format_fields_past_column_72_end_their_entry() -> None:
    from lucille.scan.measures import copybook_fields

    long = "       01 REC.\n" + " " * 60 + "05 A PIC X(10) VALUE 'ABCDEFGHIJ'.\n"
    text = ">>SOURCE FORMAT FREE\n" + long + "       05 B PIC X.\n"
    assert [name for name, _level, _line in copybook_fields(text)] == [
        "REC",
        "A",
        "B",
    ]


def test_a_form_feed_in_a_comment_does_not_shift_field_lines() -> None:
    from lucille.scan.measures import copybook_fields

    text = "      * page\x0cbreak\n       01 REC.\n          05 A PIC X.\n"
    assert copybook_fields(text) == [["REC", 1, 2], ["A", 5, 3]]
