"""Regression tests for real bugs found in lucille.scan (2026-12-10 bug hunt)."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from types import SimpleNamespace

from lucille.scan import (
    asm,
    cobol,
    cobol_screens,
    cobol_sql,
    datasets,
    defs,
    measures,
    pl1,
    rexx,
    rules,
    runner,
    store,
    traits,
)
from lucille.scan.cics_text import command_rows as cics_text_rows
from lucille.scan.model import (
    CALLS,
    COBOL_DATASET_READS,
    CREATES_DATASET,
    DEPENDS_ON_DATASET,
    EXECUTES,
    MODIFIES_DATABASE,
    READS_FILE,
    Connection,
    ScannedFile,
)
from lucille.scan.testdata import build as td_build
from lucille.scan.testdata import match as td_match
from lucille.scan.testdata import plan as td_plan

# ---------------------------------------------------------------------------
# S1: incremental _reuse must not reuse a stored record whose language changed
# ---------------------------------------------------------------------------


def test_incremental_reuse_rejects_language_change(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    member = repo / "DATA.sql"
    member.write_text("       01 WS-X PIC X.\n")
    db = tmp_path / "scan.db"

    # First scan: DATA.sql is language="defs" (not_parsed)
    s1 = runner.scan_repository(repo, db, jobs=1)
    assert s1.files[0].language == "defs"

    # Now configure .sql as a COBOL extension so discover classifies it as cobol
    (repo / "lucille.toml").write_text('[cobol.project]\nextensions = [".sql"]\n')
    s2 = runner.scan_repository(repo, db, incremental=True, jobs=1)
    found = [f for f in s2.files if f.path == "DATA.sql"]
    assert len(found) == 1
    assert found[0].language == "cobol"


# ---------------------------------------------------------------------------
# S3-S4: cobol_sql CALL host-variable bugs & FINAL TABLE UPDATE database_rows
# ---------------------------------------------------------------------------


def test_sql_call_host_variable_does_not_emit_bogus_procedure() -> None:
    rows_using = cobol_sql.text_sql_connections(
        [("CALL :WS-PROC USING DESCRIPTOR :SQLDA", 10)], "PGM1"
    )
    assert not [r for r in rows_using if r.type == "uses_procedure"]

    rows_underscore = cobol_sql.text_sql_connections(
        [("CALL :my_proc(:arg1)", 20)], "PGM1"
    )
    assert not [r for r in rows_underscore if r.type == "uses_procedure"]


def test_sql_from_final_table_update_emits_modifies_database() -> None:
    rows = cobol_sql.text_sql_connections(
        [
            (
                "SELECT ID INTO :WS-ID FROM FINAL TABLE "
                "(UPDATE PROD.ACCT SET BAL = 0 WHERE ID = 1)",
                15,
            )
        ],
        "PGM1",
    )
    db_rows = [r for r in rows if r.target_kind == "database"]
    assert any(r.type == MODIFIES_DATABASE and r.target_name == "PROD" for r in db_rows)


# ---------------------------------------------------------------------------
# S5-S6: CICS dedupe preserves literal vs variable & skips empty literals
# ---------------------------------------------------------------------------


def test_cics_dedupe_keeps_variable_and_literal_of_same_name() -> None:
    dyn = Connection(
        "PGM1",
        "program",
        CALLS,
        "SUBPGM",
        "variable",
        0.3,
        10,
        {"cics_command": "LINK", "is_dynamic": True},
        resolution="unresolved",
    )
    lit = Connection(
        "PGM1",
        "program",
        CALLS,
        "SUBPGM",
        "program",
        0.85,
        20,
        {"cics_command": "LINK", "is_dynamic": False},
    )
    merged = cobol._dedupe_cics([dyn, lit])
    assert len(merged) == 2
    assert {(r.target_kind, r.target_name) for r in merged} == {
        ("variable", "SUBPGM"),
        ("program", "SUBPGM"),
    }


def test_cics_file_dedupe_keeps_variable_and_literal_of_same_name() -> None:
    src = (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. TESTCICS.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        "       01 CUSTFIL PIC X(8).\n"
        "       01 WS-REC  PIC X(10).\n"
        "       PROCEDURE DIVISION.\n"
        "           EXEC CICS READ FILE(CUSTFIL) INTO(WS-REC) END-EXEC.\n"
        "           EXEC CICS READ FILE('CUSTFIL') INTO(WS-REC) END-EXEC.\n"
        "           GOBACK.\n"
    )
    ext = cobol.extract_program(src, "TESTCICS.cbl", "TESTCICS")
    reads = [c for c in ext.connections if c.type == READS_FILE]
    assert {r.target_kind for r in reads} == {"variable", "cics_file"}


def test_cics_empty_literal_emits_no_empty_target_row() -> None:
    assert cics_text_rows("LINK", "PROGRAM('')", "PGM1", 5, lambda _: []) == []
    node = SimpleNamespace(
        cics_command="SEND",
        options={"MAP": "''"},
        literal_options={"MAP"},
        location=SimpleNamespace(line=5),
    )
    assert (
        cobol_screens.screen_connections(
            [node], lambda _: ("PGM1", 5), lambda _u, _v: ([], False)
        )
        == []
    )
    link_node = SimpleNamespace(
        cics_command="LINK",
        options={"PROGRAM": "''"},
        literal_options={"PROGRAM"},
        location=SimpleNamespace(line=6),
    )
    units = cobol._Units(None, "PGM1", cobol._LineMap(None, "PGM1.cbl"))
    assert cobol._cics_connections(link_node, units) == []


# ---------------------------------------------------------------------------
# S7: scan/defs.py must not define "NONE" for unnamed DDL view/alias
# ---------------------------------------------------------------------------


def test_scan_defs_unnamed_view_and_alias_do_not_define_none() -> None:
    ext = defs.extract_definitions(
        "CREATE VIEW (A) AS SELECT 1 FROM T;\nCREATE ALIAS FOR T;\n",
        "ddl",
        "BADDDL",
    )
    assert "NONE" not in ext.defines.get("view", [])
    assert "NONE" not in ext.defines.get("table", [])


# ---------------------------------------------------------------------------
# S8: PL/I PACKAGE with EXEC SQL SELECT must still export following PROCs
# ---------------------------------------------------------------------------


def test_pl1_package_exports_procedures_after_exec_sql_select() -> None:
    source = (
        " MYPKG: PACKAGE EXPORTS(*);\n"
        "   FIRST: PROC;\n"
        "     EXEC SQL SELECT COL1 INTO :V1 FROM MYTBL;\n"
        "   END FIRST;\n"
        "   SECOND: PROC;\n"
        "     RETURN;\n"
        "   END SECOND;\n"
        " END MYPKG;\n"
    )
    ext = pl1.extract_program(source, "MYPKG.pli", "MYPKG")
    assert "FIRST" in ext.names
    assert "SECOND" in ext.names


# ---------------------------------------------------------------------------
# S9: HLASM _logical_lines banner comment swallowing & continued SQL/CICS glue
# ---------------------------------------------------------------------------


def test_asm_banner_comment_does_not_swallow_next_statement() -> None:
    banner = "*" * 72
    source = (
        f"{banner}\n"
        "MYPGM    CSECT\n"
        f"{banner}\n"
        "         EXTRN SUBA\n"
        f"{'*' + '-' * 71}\n"
        "         EXTRN SUBB\n"
        "         END\n"
    )
    ext = asm.extract_program(source, "MYPGM.asm", "MYPGM")
    targets = {c.target_name for c in ext.connections if c.type == CALLS}
    assert {"SUBA", "SUBB"} <= targets


def test_asm_continued_sql_and_cics_keep_word_boundary() -> None:
    sql1 = "         EXEC SQL SELECT COL1".ljust(71) + "X"
    sql2 = " " * 15 + "FROM PRODTBL"
    cics1 = "         EXEC CICS SEND".ljust(71) + "X"
    cics2 = " " * 15 + "MAP('M1') MAPSET('MS1')"
    source = "\n".join(
        [
            "MYPGM    CSECT",
            sql1,
            sql2,
            cics1,
            cics2,
            "         END",
        ]
    )
    ext = asm.extract_program(source, "MYPGM.asm", "MYPGM")
    assert any(
        c.type == "reads_table" and c.target_name == "PRODTBL" for c in ext.connections
    )
    assert any(
        c.type == "sends_map" and c.target_name == "MS1" for c in ext.connections
    )


# ---------------------------------------------------------------------------
# S10: REXX ALLOCATE ignores DISP-like words inside FI(...) / DA(...(NEW))
# ---------------------------------------------------------------------------


def test_rexx_allocate_does_not_read_disp_from_dd_or_member_name() -> None:
    src = (
        "/* REXX */\n"
        "\"ALLOC FI(NEW) DA('PROD.DATA') SHR\"\n"
        "\"ALLOC FI(INDD) DA('PROD.PDS(MOD)') SHR\"\n"
    )
    ext = rexx.extract_exec(src, "TEST.rexx", "TEST")
    ds_rows = [
        c for c in ext.connections if c.type in (CREATES_DATASET, DEPENDS_ON_DATASET)
    ]
    assert len(ds_rows) == 2
    assert all(c.type == DEPENDS_ON_DATASET for c in ds_rows)
    assert all(c.detail["disp"] == "SHR" for c in ds_rows)


# ---------------------------------------------------------------------------
# S11: rules._literal_message handles lowercase TO/INTO and space-separated SET
# ---------------------------------------------------------------------------


def test_rules_literal_message_case_insensitive_and_space_separated_set() -> None:
    names = {"ERR-FLAG": "Account number is invalid"}
    assert rules._literal_message("set err-flag to true", names) == (
        "Account number is invalid"
    )
    assert rules._literal_message("SET OTHER-FLAG ERR-FLAG TO TRUE", names) == (
        "Account number is invalid"
    )
    assert (
        rules._literal_message("string 'Invalid account' into ws-msg", {})
        == "Invalid account"
    )


# ---------------------------------------------------------------------------
# S12: traits.opening fixed-format '*>' comments & RETURN ... START TRANSID
# ---------------------------------------------------------------------------


def test_traits_opening_strips_inline_comments_and_bounds_return_transid() -> None:
    src = (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. SUB1.\n"
        "       PROCEDURE DIVISION.\n"
        "       MAIN-PARA.\n"
        "           *> IF EIBCALEN = 0\n"
        "           *> EXEC CICS RECEIVE MAP('M1') END-EXEC\n"
        "           IF FLAG = 'Y'\n"
        "               EXEC CICS RETURN END-EXEC\n"
        "           END-IF\n"
        "           EXEC CICS START TRANSID('TRN2') END-EXEC.\n"
    )
    found: dict[str, object] = {"cics": {"commands": ["RETURN", "START"]}}
    traits.opening_traits(src, found)
    assert "startup" not in found["cics"]  # type: ignore[operator]


# ---------------------------------------------------------------------------
# S13: measures.copybook_fields handles column-7 debug ('D') lines
# ---------------------------------------------------------------------------


def test_copybook_fields_reads_fixed_format_debug_line() -> None:
    src = (
        "000010 01  REC-OUT.\n"
        "000020D    05  DBG-FIELD PIC X(4).\n"
        "000030     05  NORM-FIELD PIC X(4).\n"
    )
    fields = measures.copybook_fields(src)
    assert [f[0] for f in fields] == ["REC-OUT", "DBG-FIELD", "NORM-FIELD"]


# ---------------------------------------------------------------------------
# S14: metrics multi-job JCL deck step attribution and OPEN mode separation
# ---------------------------------------------------------------------------


def test_metrics_multi_job_deck_keeps_same_step_names_separate(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "PGMA.cbl").write_text(
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. PGMA.\n"
        "       ENVIRONMENT DIVISION.\n"
        "       INPUT-OUTPUT SECTION.\n"
        "       FILE-CONTROL.\n"
        "           SELECT F1 ASSIGN TO DD1.\n"
        "       DATA DIVISION.\n"
        "       FILE SECTION.\n"
        "       FD F1.\n"
        "       01 R1 PIC X(10).\n"
        "       PROCEDURE DIVISION.\n"
        "           OPEN INPUT F1.\n"
        "           CLOSE F1.\n"
        "           STOP RUN.\n"
    )
    (repo / "PGMB.cbl").write_text(
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. PGMB.\n"
        "       ENVIRONMENT DIVISION.\n"
        "       INPUT-OUTPUT SECTION.\n"
        "       FILE-CONTROL.\n"
        "           SELECT F2 ASSIGN TO DD1.\n"
        "       DATA DIVISION.\n"
        "       FILE SECTION.\n"
        "       FD F2.\n"
        "       01 R2 PIC X(10).\n"
        "       PROCEDURE DIVISION.\n"
        "           OPEN OUTPUT F2.\n"
        "           CLOSE F2.\n"
        "           STOP RUN.\n"
    )
    (repo / "DECK.jcl").write_text(
        "//JOB1     JOB (ACCT)\n"
        "//STEP1    EXEC PGM=PGMA\n"
        "//DD1      DD DSN=PROD.FILE.A,DISP=SHR\n"
        "//JOB2     JOB (ACCT)\n"
        "//STEP1    EXEC PGM=PGMB\n"
        "//DD1      DD DSN=PROD.FILE.B,DISP=SHR\n"
    )
    db = tmp_path / "scan.db"
    runner.scan_repository(repo, db, jobs=1)
    con = sqlite3.connect(db)
    try:
        rows = con.execute(
            "SELECT job, step, seq, dataset, program, mode"
            " FROM dataset_touches ORDER BY job, seq"
        ).fetchall()
    finally:
        con.close()
    assert rows == [
        ("JOB1", "STEP1", 1, "PROD.FILE.A", "PGMA", "read"),
        ("JOB2", "STEP1", 1, "PROD.FILE.B", "PGMB", "write"),
    ]


# ---------------------------------------------------------------------------
# S15: datasets._lookup matches ddname case-insensitively
# ---------------------------------------------------------------------------


def test_datasets_lookup_case_insensitive_ddname() -> None:
    jcl_file = ScannedFile(
        "RUN.jcl",
        "jcl",
        "job",
        "RUNJOB",
        "a",
        0.0,
        connections=[
            Connection(
                "RUNJOB",
                "job",
                EXECUTES,
                "PGM1",
                "program",
                0.95,
                2,
                {"step": "S1"},
                resolution="resolved",
                target_path="PGM1.cbl",
            ),
            Connection(
                "RUNJOB",
                "job",
                DEPENDS_ON_DATASET,
                "PROD.CUST",
                "dataset",
                0.8,
                3,
                {"step": "S1", "ddname": "INDD"},
                resolution="external",
            ),
        ],
    )
    pgm_file = ScannedFile(
        "PGM1.cbl",
        "cobol",
        "program",
        "PGM1",
        "b",
        0.0,
        connections=[
            Connection(
                "PGM1",
                "program",
                READS_FILE,
                "CUSTFILE",
                "file",
                0.85,
                10,
                {"ddname": "indd"},
                resolution="internal",
            )
        ],
    )
    datasets.resolve_datasets([jcl_file, pgm_file])
    derived = [c for c in pgm_file.connections if c.type == COBOL_DATASET_READS]
    assert len(derived) == 1
    assert derived[0].target_name == "PROD.CUST"


# ---------------------------------------------------------------------------
# S16: testdata plan & build EBCDIC (cp037) decoding and IFILE/OFILE REPRO
# ---------------------------------------------------------------------------


def test_testdata_repro_and_program_records_handle_ebcdic_and_ifile_ofile(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    jcl_text = (
        "//LOADJOB  JOB (ACCT)\n"
        "//S1       EXEC PGM=IDCAMS\n"
        "//IN$1     DD DSN=PROD.FLAT.IN,DISP=SHR\n"
        "//OUT#1    DD DSN=PROD.VSAM.OUT,DISP=SHR\n"
        "//SYSIN    DD *\n"
        "  REPRO IFILE(IN$1) OFILE(OUT#1)\n"
        "/*\n"
    )
    (repo / "LOAD.jcl").write_bytes(jcl_text.encode("cp037"))

    cbl_text = (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. EBPGM.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        "       01  CUST-REC.\n"
        "           05 CUST-ID PIC X(4).\n"
        "       PROCEDURE DIVISION.\n"
        "           STOP RUN.\n"
    )
    (repo / "EBPGM.cbl").write_bytes(cbl_text.encode("cp037"))

    con = sqlite3.connect(":memory:")
    con.executescript(store.SCHEMA)
    con.execute(
        "CREATE TABLE dataset_touches (id INTEGER PRIMARY KEY, dataset TEXT, file_id INTEGER, job TEXT, step TEXT, seq INTEGER, ddname TEXT, mode TEXT, program TEXT, line INTEGER, generation TEXT)"
    )
    con.execute(
        "INSERT INTO files (id, path, language, kind, name, sha256, mtime, parse_status)"
        " VALUES (1, 'LOAD.jcl', 'jcl', 'job', 'LOADJOB', 'x', 0.0, 'ok')"
    )
    con.execute(
        "INSERT INTO dataset_touches VALUES (1, 'PROD.FLAT.IN', 1, 'LOADJOB', 'S1', 1, 'IN$1', 'read', 'IDCAMS', 3, '')"
    )
    con.execute(
        "INSERT INTO dataset_touches VALUES (2, 'PROD.VSAM.OUT', 1, 'LOADJOB', 'S1', 1, 'OUT#1', 'write', 'IDCAMS', 4, '')"
    )
    pairs = list(td_plan._repro_pairs(con, repo))
    con.close()
    assert pairs == [("LOADJOB", "PROD.FLAT.IN", "PROD.VSAM.OUT")]

    # EBCDIC program_records & _text/_declares_record
    recs = td_build.program_records(repo / "EBPGM.cbl", [])
    assert any(str(r.name).upper() == "CUST-REC" for r in recs)

    p = td_plan.Plan(root=repo)
    raw = td_plan._text(p, "EBPGM.cbl", {})
    assert raw is not None and td_plan._declares_record(raw, "CUST-REC")


# ---------------------------------------------------------------------------
# S17: testdata.match._rebuild must not erase target rows when a feed is empty
# ---------------------------------------------------------------------------


def test_testdata_match_rebuild_does_not_wipe_target_on_empty_feed() -> None:
    def _table(
        name: str, rows: list[list[str]], key: tuple[int, int] | None
    ) -> td_build.Table:
        layout = td_plan.Layout(
            dataset=name,
            program="P",
            path="P.cbl",
            fd="F",
            record="R",
            length=4,
            dirs=[],
            key=key,
        )
        data = SimpleNamespace(rows=rows, fields=[])
        return td_build.Table(layout, data, [(0, 2), (2, 2)])

    tables = {
        "SRC_EMPTY": _table("SRC_EMPTY", [], None),
        "SRC_OK": _table("SRC_OK", [["01", "AA"]], None),
        "TGT": _table("TGT", [["10", "BB"], ["20", "CC"]], (0, 4)),
    }
    cover = [
        td_match._Feed("SRC_EMPTY", [0], [0]),
        td_match._Feed("SRC_OK", [1], [1]),
    ]
    import random

    changed = td_match._rebuild(tables, "TGT", cover, rows=5, rng=random.Random(1))
    assert changed is False
    assert tables["TGT"].data.rows == [["10", "BB"], ["20", "CC"]]


# ---------------------------------------------------------------------------
# PR 144 review follow-ups: asm comment '*', quote-aware INTO / '*>', EXTRACT_VERSION
# ---------------------------------------------------------------------------


def test_asm_ordinary_comment_continued_with_star_stays_comment() -> None:
    continued_cmt = "* ORDINARY COMMENT CONTINUED ON NEXT CARD".ljust(71) + "*"
    fake_code = " " * 15 + "EXTRN FAKE"
    box_banner = "*" + "-" * 70 + "*"
    heading_banner = "*  SECTION  " + "*" * 60
    source = "\n".join(
        [
            "MYPGM    CSECT",
            continued_cmt,
            fake_code,
            box_banner,
            " " * 15 + "EXTRN REAL1",
            heading_banner,
            " " * 15 + "EXTRN REAL2",
            "         END",
        ]
    )
    ext = asm.extract_program(source, "MYPGM.asm", "MYPGM")
    targets = {c.target_name for c in ext.connections if c.type == CALLS}
    assert "FAKE" not in targets
    assert {"REAL1", "REAL2"} <= targets


def test_rules_string_into_ignores_quoted_into() -> None:
    assert (
        rules._literal_message("STRING 'Sign into your account' INTO WS-MSG", {})
        == "Sign into your account"
    )
    assert (
        rules._literal_message(
            "STRING 'Can''t log into account' into ws-msg",
            {},
        )
        == "Can't log into account"
    )
    assert (
        rules._literal_message(
            'STRING "Sign INTO ""your"" account" into ws-msg',
            {},
        )
        == 'Sign INTO "your" account'
    )
    report = {
        "rules": [
            {
                "rule_id": "R1",
                "kind": "validation",
                "condition": "WS-OK = 'N'",
                "branches": [
                    {
                        "actions": [
                            {"text": "STRING 'Sign into your account' INTO WS-MSG"}
                        ]
                    }
                ],
                "location": {"line": 10},
            }
        ],
        "condition_names": [],
    }
    plain = rules.plain_rules(report, "PGM.cbl")
    assert plain["rules"][0][0] == "Sign into your account"
    assert plain["rules"][0][3] == "message"


def test_traits_opening_preserves_quoted_inline_comment_marker() -> None:
    fixed = (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. ENT1.\n"
        "       PROCEDURE DIVISION.\n"
        "       MAIN-PARA.\n"
        "           DISPLAY '*>'. ENTRY 'ALT1'.\n"
        "           DISPLAY 'IT''S *> LITERAL'. ENTRY 'ALT2'. *> ENTRY 'NOPE'\n"
        '           DISPLAY "SAY ""*>"" NOW". ENTRY \'ALT3\'. *> ENTRY \'NOPE2\'\n'
        "           GOBACK.\n"
    )
    found: dict[str, object] = {}
    traits.opening_traits(fixed, found)
    assert found["entries"] == ["ALT1", "ALT2", "ALT3"]

    free = (
        ">>SOURCE FORMAT FREE\n"
        "IDENTIFICATION DIVISION.\n"
        "PROGRAM-ID. ENT2.\n"
        "PROCEDURE DIVISION.\n"
        "MAIN-PARA.\n"
        "DISPLAY '*>'. ENTRY 'FREE1'. *> ENTRY 'NOPE'\n"
        "GOBACK.\n"
    )
    found_free: dict[str, object] = {}
    traits.opening_traits(free, found_free)
    assert found_free["entries"] == ["FREE1"]


def test_extract_version_bumped_invalidates_x21_incremental_cache(
    tmp_path: Path,
) -> None:
    assert runner.EXTRACT_VERSION >= 22

    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "MYPKG.pli").write_text(
        " MYPKG: PACKAGE EXPORTS(*);\n"
        "   FIRST: PROC;\n"
        "     EXEC SQL SELECT COL1 INTO :V1 FROM MYTBL;\n"
        "   END FIRST;\n"
        "   SECOND: PROC;\n"
        "     RETURN;\n"
        "   END SECOND;\n"
        " END MYPKG;\n"
    )
    db = tmp_path / "scan.db"
    s1 = runner.scan_repository(repo, db, jobs=1)
    assert "SECOND" in s1.files[0].names

    # Simulate a pre-fix x21 database whose cached PL/I extract omitted SECOND.
    con = sqlite3.connect(db)
    try:
        row = con.execute(
            "SELECT id, context, extract_json FROM files WHERE path = 'MYPKG.pli'"
        ).fetchone()
        assert row is not None
        file_id, context, extract_json = row
        assert context.startswith(f"x{runner.EXTRACT_VERSION}:")
        stale_context = "x21:" + context.split(":", 1)[1]
        stale_extract = extract_json.replace('"SECOND"', '"STALE"')
        con.execute(
            "UPDATE files SET context = ?, extract_json = ? WHERE id = ?",
            (stale_context, stale_extract, file_id),
        )
        con.commit()
    finally:
        con.close()

    s2 = runner.scan_repository(repo, db, incremental=True, jobs=1)
    assert "SECOND" in s2.files[0].names
    assert "STALE" not in s2.files[0].names


# ---------------------------------------------------------------------------
# PR 144 round 2 review follow-ups: SET qualifiers, RETURN literal END-EXEC,
# ENTRY inside literals
# ---------------------------------------------------------------------------


def test_rules_set_skips_of_and_in_qualifier_chains() -> None:
    names = {
        "GROUP-A": "Wrong group level message",
        "TOP-REC": "Wrong top record message",
        "ERR-FLAG": "Account number is invalid",
        "END-OF-FILE": "Reached end of input",
    }
    # Qualifier matches an unrelated condition name; target ACTIVE has no message.
    assert rules._literal_message("SET ACTIVE OF GROUP-A TO TRUE", names) == ""
    assert (
        rules._literal_message("set active in group-a of top-rec to true", names) == ""
    )
    # Target itself still resolves, and later targets after a qualifier chain do too.
    assert (
        rules._literal_message(
            "SET ACTIVE OF GROUP-A, ERR-FLAG IN TOP-REC TO TRUE", names
        )
        == "Account number is invalid"
    )
    assert (
        rules._literal_message(
            "SET ACTIVE OF GROUP-A ERR-FLAG OF TOP-REC TO TRUE", names
        )
        == "Account number is invalid"
    )
    # Hyphenated names containing OF/IN and subscripted targets still resolve.
    assert (
        rules._literal_message("SET END-OF-FILE(1) OF GROUP-A(IDX) TO TRUE", names)
        == "Reached end of input"
    )


def test_traits_return_transid_ignores_end_exec_inside_quoted_literals() -> None:
    src = (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. RET1.\n"
        "       PROCEDURE DIVISION.\n"
        "       MAIN-PARA.\n"
        "           EXEC CICS RETURN CHANNEL('END-EXEC') TRANSID('ABCD') END-EXEC.\n"
    )
    found: dict[str, object] = {"cics": {"commands": ["RETURN"]}}
    traits.opening_traits(src, found)
    assert found["cics"]["startup"] == ["return_transid"]  # type: ignore[index]

    src_double_quote = (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. RET2.\n"
        "       PROCEDURE DIVISION.\n"
        "       MAIN-PARA.\n"
        '           EXEC CICS RETURN CHANNEL("A.END-EXEC") TRANSID("ABCD") END-EXEC.\n'
    )
    found_dq: dict[str, object] = {"cics": {"commands": ["RETURN"]}}
    traits.opening_traits(src_double_quote, found_dq)
    assert found_dq["cics"]["startup"] == ["return_transid"]  # type: ignore[index]

    # Real END-EXEC still stops RETURN from matching a later command's TRANSID,
    # and TRANSID inside a literal does not falsely trigger return_transid.
    src_no_transid = (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. RET3.\n"
        "       PROCEDURE DIVISION.\n"
        "       MAIN-PARA.\n"
        "           EXEC CICS RETURN CHANNEL('END-EXEC') END-EXEC\n"
        "           EXEC CICS START TRANSID('TRN2') END-EXEC.\n"
    )
    found_none: dict[str, object] = {"cics": {"commands": ["RETURN", "START"]}}
    traits.opening_traits(src_no_transid, found_none)
    assert "startup" not in found_none["cics"]  # type: ignore[operator]

    src_lit_transid = (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. RET4.\n"
        "       PROCEDURE DIVISION.\n"
        "       MAIN-PARA.\n"
        "           EXEC CICS RETURN CHANNEL('TRANSID') END-EXEC.\n"
    )
    found_lit: dict[str, object] = {"cics": {"commands": ["RETURN"]}}
    traits.opening_traits(src_lit_transid, found_lit)
    assert "startup" not in found_lit["cics"]  # type: ignore[operator]


def test_traits_opening_ignores_entry_inside_quoted_literals() -> None:
    free_fake = (
        ">>SOURCE FORMAT FREE\n"
        "IDENTIFICATION DIVISION.\n"
        "PROGRAM-ID. NOENT.\n"
        "PROCEDURE DIVISION.\n"
        "MAIN-PARA.\n"
        "DISPLAY \"*> ENTRY 'FAKE'\".\n"
        "DISPLAY 'ENTRY ''FAKE2'''.\n"
        "GOBACK.\n"
    )
    found_fake: dict[str, object] = {}
    traits.opening_traits(free_fake, found_fake)
    assert "entries" not in found_fake

    free_mixed = (
        ">>SOURCE FORMAT FREE\n"
        "IDENTIFICATION DIVISION.\n"
        "PROGRAM-ID. MIXENT.\n"
        "PROCEDURE DIVISION.\n"
        "MAIN-PARA.\n"
        "DISPLAY \"*> ENTRY 'FAKE'\". ENTRY 'ALT'.\n"
        'DISPLAY "SAY ""ENTRY \'NOPE\'""". ENTRY "ALT2".\n'
        "GOBACK.\n"
    )
    found_mixed: dict[str, object] = {}
    traits.opening_traits(free_mixed, found_mixed)
    assert found_mixed["entries"] == ["ALT", "ALT2"]

    fixed_fake = (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. FIXENT.\n"
        "       PROCEDURE DIVISION.\n"
        "       MAIN-PARA.\n"
        "           DISPLAY \"*> ENTRY 'FAKE'\".\n"
        "           ENTRY 'REAL1'.\n"
        "           GOBACK.\n"
    )
    found_fixed: dict[str, object] = {}
    traits.opening_traits(fixed_fake, found_fixed)
    assert found_fixed["entries"] == ["REAL1"]


# ---------------------------------------------------------------------------
# PR 144 round 3 review follow-ups: nested subscripts in SET targets
# ---------------------------------------------------------------------------


def test_rules_set_skips_nested_parenthesized_subscripts() -> None:
    only_mod = {
        "MOD": "Wrong modulus condition message",
        "FUNCTION": "Wrong function condition message",
        "ORD": "Wrong ord condition message",
        "GROUP-A": "Wrong group message",
    }
    assert (
        rules._literal_message(
            "SET ERR-FLAG(FUNCTION MOD(3 2)) OF GROUP-A TO TRUE", only_mod
        )
        == ""
    )
    assert (
        rules._literal_message(
            "SET ERR-FLAG(FUNCTION ORD(')')) OF GROUP-A TO TRUE", only_mod
        )
        == ""
    )

    with_targets = {
        **only_mod,
        "ERR-FLAG": "Account number is invalid",
        "NEXT-FLAG": "Balance cannot be negative",
    }
    assert (
        rules._literal_message(
            "SET ERR-FLAG(FUNCTION MOD(3 2)) OF GROUP-A TO TRUE", with_targets
        )
        == "Account number is invalid"
    )
    assert (
        rules._literal_message(
            "SET ACTIVE(FUNCTION MOD(3 2)) OF GROUP-A(FUNCTION LENGTH(X)), "
            "NEXT-FLAG(1) TO TRUE",
            with_targets,
        )
        == "Balance cannot be negative"
    )
