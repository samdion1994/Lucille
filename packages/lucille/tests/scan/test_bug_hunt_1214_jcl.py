"""Regression tests for the 2026-12-14 ``lu jcl`` / data lineage / IMS
regions bug hunt (fixtures in ``fixtures/bug_hunt_1214_jcl``)."""

from __future__ import annotations

import json
import shutil
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from lucille.jcl import api as jcl_api
from lucille.scan import runner

FIXTURES = Path(__file__).parent / "fixtures" / "bug_hunt_1214_jcl"


def _scan(tmp_path: Path, name: str) -> sqlite3.Connection:
    root = tmp_path / name
    shutil.copytree(FIXTURES / name, root)
    db = tmp_path / "scan.db"
    runner.scan_repository(root, db, jobs=1)
    return sqlite3.connect(db)


def _edges(con: sqlite3.Connection) -> set[tuple[str, str, str]]:
    rows = con.execute("SELECT source_name, target_name, step FROM data_relations")
    return {tuple(r) for r in rows}


def _entries(con: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = con.execute("SELECT kind, name, detail_json FROM entry_points")
    return [{"kind": k, "name": n, "detail": json.loads(d or "{}")} for k, n, d in rows]


def test_repro_and_iebcopy_pair_their_own_inputs_and_outputs(tmp_path: Path) -> None:
    edges = _edges(_scan(tmp_path, "01-utility-cross-edges"))
    assert ("PROD.A", "PROD.B", "S1") in edges
    assert ("PROD.C", "PROD.D", "S1") in edges
    assert ("PROD.A", "PROD.D", "S1") not in edges
    assert ("PROD.C", "PROD.B", "S1") not in edges
    assert ("PROD.LIBA", "PROD.LIBA.BKP", "S1") in edges
    assert ("PROD.LIBA", "PROD.LIBB.BKP", "S1") not in edges
    # REPRO INFILE(dd) beside a REPRO INDATASET in one step
    assert ("PROD.R1", "PROD.R1.COPY", "S5") in edges
    assert ("PROD.R2", "PROD.R2.COPY", "S5") in edges
    assert ("PROD.R1", "PROD.R2.COPY", "S5") not in edges
    assert ("PROD.R2", "PROD.R1.COPY", "S5") not in edges


def test_db2_load_unload_and_dsntiaul_link_tables_and_datasets(
    tmp_path: Path,
) -> None:
    edges = _edges(_scan(tmp_path, "02-db2-load-unload"))
    assert ("PROD.CUST.LOADIN", "PRODSCH.CUSTOMER", "LOAD") in edges
    assert ("PRODSCH.ORDERS", "PROD.ORDERS.UNL", "UNL") in edges
    assert ("PRODSCH.CUSTOMER", "PROD.CUST.UNLOAD", "UNL2") in edges


def test_db2_step_tables_reads_sql_of_the_batch_sql_programs() -> None:
    text = (
        "//J JOB\n//S EXEC PGM=IKJEFT01\n//SYSTSIN DD *\n"
        " DSN SYSTEM(DB2P)\n RUN PROGRAM(DSNTEP2) PLAN(DSNTEP2)\n/*\n"
        "//SYSIN DD *\n INSERT INTO A.T1 SELECT * FROM A.T2;\n"
        " DELETE FROM A.T3 WHERE X = 'FROM A.T9';\n CREATE TABLE A.T4 (X INT);\n/*\n"
    )
    step = jcl_api.parse_jcl(text).steps[0]
    uses = {(u.table, u.access) for u in jcl_api.db2_step_tables(step)}
    assert uses == {("A.T1", "write"), ("A.T2", "read"), ("A.T3", "write")}


def test_abend_only_steps_are_no_producers(tmp_path: Path) -> None:
    root = tmp_path / "abend"
    shutil.copytree(FIXTURES / "03-abend-only-steps", root)
    report = jcl_api.load_job_stream(root).lineage()
    assert report.cycles == []
    assert report.run_order
    con = _scan(tmp_path, "03-abend-only-steps")
    rows = con.execute(
        "SELECT step, detail_json FROM data_relations WHERE job = 'JOBA'"
    ).fetchall()
    flags = {step: json.loads(d).get("on_failure", False) for step, d in rows}
    assert flags["RECOV"] and flags["FIX"] and not flags["S1"]


def test_mpp_run_by_a_transaction_is_no_dli_batch_entry(tmp_path: Path) -> None:
    entries = _entries(_scan(tmp_path, "04-mpp-listed-as-dli-batch"))
    assert not [e for e in entries if e["detail"].get("dli_batch")]
    assert [e["name"] for e in entries if e["kind"] == "ims_transaction"] == ["TROK"]


def test_mpp_shapes_seen_from_code(tmp_path: Path) -> None:
    entries = _entries(_scan(tmp_path, "05-mpp-classified-from-code"))
    regions = {e["name"]: e["detail"].get("ims_region") for e in entries}
    for name in ("MPPAIB", "MPPALT", "MPPALT2", "MPPNORSP"):
        assert regions.get(name) == "MPP", name
    assert not [e for e in entries if e["detail"].get("dli_batch")]


def test_ims_database_dds_are_not_dataset_inputs(tmp_path: Path) -> None:
    edges = _edges(_scan(tmp_path, "06-ims-db-dds"))
    sources = {s for s, _, _ in edges}
    assert "CUSTSEG" in sources
    assert not sources & {"PROD.IMS.CUSTDB", "PROD.IMS.CUSTIX"}


def test_applctn_fpath_size_is_fast_path(tmp_path: Path) -> None:
    entries = _entries(_scan(tmp_path, "07-fpath-size"))
    assert [e["detail"].get("ims_region") for e in entries] == ["IFP"]


def test_pds_member_copied_as_data_keeps_its_lineage(tmp_path: Path) -> None:
    edges = _edges(_scan(tmp_path, "08-pds-member-input"))
    assert ("PROD.LIB(MEMBER1)", "PROD.FROMMEM", "S2") in edges


def test_db2_step_tables_skip_comments_ctes_and_the_catalog() -> None:
    text = (
        "//J JOB\n//S EXEC PGM=IKJEFT01\n//SYSTSIN DD *\n"
        " DSN SYSTEM(DB2P)\n RUN PROGRAM(DSNTEP4) PLAN(DSNTEP4)\n/*\n"
        "//SYSIN DD *\n /* UPDATE A.OLD SET X = 1 */\n"
        " INSERT INTO A.T6\n"
        "   WITH RECENT AS (SELECT * FROM A.T5) SELECT * FROM RECENT;\n"
        " SELECT * FROM SYSIBM.SYSTABLES;\n/*\n"
    )
    step = jcl_api.parse_jcl(text).steps[0]
    uses = {(u.table, u.access) for u in jcl_api.db2_step_tables(step)}
    assert uses == {("A.T5", "read"), ("A.T6", "write")}


# ---- CodeRabbit review of PR 192 ----


def test_db2_step_tables_read_dsntep2_sql_named_in_a_parm() -> None:
    text = (
        "//J JOB\n//S EXEC PGM=IKJEFT1B,PARM='RUN PROGRAM(DSNTEP2) PLAN(P)'\n"
        "//SYSIN DD *\n SELECT * FROM APP.T;\n/*\n"
    )
    step = jcl_api.parse_jcl(text).steps[0]
    assert {(u.table, u.access) for u in jcl_api.db2_step_tables(step)} == {
        ("APP.T", "read")
    }


def test_dsntiaul_without_sql_parm_unloads_one_table_per_record() -> None:
    text = (
        "//J JOB\n//S EXEC PGM=IKJEFT01\n//SYSTSIN DD *\n"
        " RUN PROGRAM(DSNTIAUL) PLAN(DSNTIAUL)\n/*\n"
        "//SYSIN DD *\nAPP.A\nAPP.B WHERE X = 1\n/*\n"
    )
    step = jcl_api.parse_jcl(text).steps[0]
    assert {(u.table, u.access) for u in jcl_api.db2_step_tables(step)} == {
        ("APP.A", "read"),
        ("APP.B", "read"),
    }


def test_repro_through_an_earlier_target_keeps_the_first_source() -> None:
    text = (
        "//J JOB\n//S EXEC PGM=IDCAMS\n//SYSPRINT DD SYSOUT=*\n//SYSIN DD *\n"
        " REPRO INDATASET(A) OUTDATASET(T)\n"
        " REPRO INDATASET(T) OUTDATASET(B)\n/*\n"
    )
    step = jcl_api.parse_jcl(text).steps[0]
    _dd, targets, keys = jcl_api.idcams_repro_links(step)
    # B is fed by T and, through T, by A
    assert set(targets["B"]) == set(keys["A"]) | set(keys["T"])
    assert set(targets["T"]) == set(keys["A"])


def test_two_loads_from_different_inputs_stay_two_refs() -> None:
    from lucille.scan.relations import _dedupe_refs, _StoreRef

    one = _StoreRef("S.T", "db2", written_from=("IN1",))
    two = _StoreRef("S.T", "db2", written_from=("IN2",))
    assert _dedupe_refs([one, two, one]) == [one, two]


def test_fill_commands_are_read_after_the_binarys_own_words(
    monkeypatch: Any,
) -> None:
    from lucille.core import selfexec
    from lucille.scan import results

    monkeypatch.setattr(selfexec, "frozen", lambda: True)
    command = [*selfexec.module_command("lucille"), "cobol", "analyze", "reach"]
    assert results._label(command) == "cobol analyze reach"
    assert results._is_expected_fill_exit(
        [*selfexec.module_command("lucille"), "cobol", "analyze", "change-scope"],
        1,
        "",
    )


def test_an_output_another_idcams_command_writes_keeps_every_input() -> None:
    text = (
        "//J JOB\n//S EXEC PGM=IDCAMS\n//SYSPRINT DD SYSOUT=*\n"
        "//A DD DSN=X.A,DISP=SHR\n//C DD DSN=X.C,DISP=SHR\n"
        "//O DD DSN=X.O,DISP=MOD\n//P DD DSN=X.P,DISP=MOD\n//SYSIN DD *\n"
        " REPRO INFILE(A) OUTFILE(O)\n PRINT INFILE(C) OUTFILE(O)\n"
        " REPRO INFILE(A) OUTFILE(P)\n/*\n"
    )
    step = jcl_api.parse_jcl(text).steps[0]
    dd_sources, _, _ = jcl_api.idcams_repro_links(step)
    assert dd_sources == {"P": ["A"]}  # O: PRINT's source is unknown


@pytest.mark.parametrize("item", ["WS-DD", "DDVAR"])
def test_ims_step_keeps_dds_a_program_assigns_at_run_time(
    tmp_path: Path, item: str
) -> None:
    # CodeRabbit on PR 192: ASSIGN USING WS-DD may open any DD of the step;
    # DDVAR is spelled like a DD name, the ASSIGN USING evidence decides
    root = tmp_path / "src"
    shutil.copytree(FIXTURES / "06-ims-db-dds", root)
    (root / "cbl" / "INRDR.cbl").write_text(
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. INRDR.\n"
        "       ENVIRONMENT DIVISION.\n"
        "       INPUT-OUTPUT SECTION.\n"
        "       FILE-CONTROL.\n"
        f"           SELECT IN-FILE ASSIGN USING {item}.\n"
        "           SELECT RPT-FILE ASSIGN TO RPTOUT.\n"
        "       DATA DIVISION.\n"
        "       FILE SECTION.\n"
        "       FD  IN-FILE.\n"
        "       01  IN-REC PIC X(80).\n"
        "       FD  RPT-FILE.\n"
        "       01  RPT-REC PIC X(80).\n"
        "       WORKING-STORAGE SECTION.\n"
        f"       01  {item} PIC X(8) VALUE 'IN1'.\n"
        "       PROCEDURE DIVISION.\n"
        "           OPEN INPUT IN-FILE OUTPUT RPT-FILE.\n"
        "           READ IN-FILE.\n"
        "           MOVE IN-REC TO RPT-REC.\n"
        "           WRITE RPT-REC.\n"
        "           GOBACK.\n"
    )
    (root / "jcl" / "INJOB.jcl").write_text(
        "//INJOB    JOB (ACCT),'X',CLASS=A\n"
        "//S1       EXEC PGM=DFSRRC00,PARM='DLI,INRDR,BMPRPT'\n"
        "//IN1      DD DSN=PROD.IN.DATA,DISP=SHR\n"
        "//RPTOUT   DD DSN=PROD.IN.RPT,DISP=(NEW,CATLG),UNIT=SYSDA\n"
    )
    db = tmp_path / "scan.db"
    runner.scan_repository(root, db, jobs=1)
    edges = _edges(sqlite3.connect(db))
    assert ("PROD.IN.DATA", "PROD.IN.RPT", "S1") in edges
    # the static ASSIGN TO case still drops the database DDs
    assert not {s for s, _, _ in edges} & {"PROD.IMS.CUSTDB", "PROD.IMS.CUSTIX"}


def test_iopcb_evidence_is_the_called_aibs_own_unwritten_name() -> None:
    # CodeRabbit on PR 192: another AIB's 'IOPCB', or one overwritten by a
    # MOVE, is no evidence the read is a message read
    from types import SimpleNamespace

    from lucille.cobol import api as cobol_api
    from lucille.scan.traits import _aib_io_pcb_read

    def program(move: str) -> Any:
        return cobol_api.parse_cobol(
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. AIBP.\n"
            "       DATA DIVISION.\n"
            "       WORKING-STORAGE SECTION.\n"
            "       01  AIB-A.\n"
            "           05 AIBRSNM1  PIC X(8) VALUE 'DBPCB   '.\n"
            "       01  AIB-B.\n"
            "           05 AIBRSNM1  PIC X(8) VALUE 'IOPCB   '.\n"
            "       PROCEDURE DIVISION.\n"
            f"{move}"
            "           GOBACK.\n"
        ).ast

    def gu(aib: str) -> list[Any]:
        return [
            SimpleNamespace(
                interface="AIBTDLI", function_code="GU", pcb_name=aib, ssa_names=[]
            )
        ]

    plain = program("")
    assert _aib_io_pcb_read(plain, gu("AIB-A")) == ""
    assert _aib_io_pcb_read(plain, gu("AIB-B")) == "AIB-B"
    moved = program("           MOVE 'CUSTPCB ' TO AIBRSNM1 OF AIB-B.\n")
    assert _aib_io_pcb_read(moved, gu("AIB-B")) == ""


def test_iopcb_evidence_is_dropped_by_any_write_that_may_reach_it() -> None:
    # CodeRabbit on PR 192: a STRING INTO, a write of the whole AIB (or a
    # group above it) and a qualifier chain through CONTROL all overwrite it
    from types import SimpleNamespace

    from lucille.cobol import api as cobol_api
    from lucille.scan.traits import _aib_io_pcb_read

    def read_by(statement: str) -> str:
        ast = cobol_api.parse_cobol(
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. AIBP.\n"
            "       DATA DIVISION.\n"
            "       WORKING-STORAGE SECTION.\n"
            "       01  WS-ALL.\n"
            "           05  AIB-B.\n"
            "               10 CONTROL.\n"
            "                  15 AIBRSNM1  PIC X(8) VALUE 'IOPCB   '.\n"
            "       01  AIB-DB.\n"
            "           05 AIBRSNM1  PIC X(8) VALUE 'CUSTPCB '.\n"
            "       01  OTHER.\n"
            "           05 AIBRSNM1  PIC X(8).\n"
            "       PROCEDURE DIVISION.\n"
            f"{statement}"
            "           GOBACK.\n"
        ).ast
        gu = SimpleNamespace(
            interface="AIBTDLI", function_code="GU", pcb_name="AIB-B", ssa_names=[]
        )
        return _aib_io_pcb_read(ast, [gu])

    assert read_by("") == "AIB-B"
    # a MOVE target keeps no qualifier: any AIBRSNM1 written may be this one
    assert read_by("           MOVE 'X' TO AIBRSNM1 OF OTHER.\n") == ""
    assert read_by("           MOVE 'X' TO OTHER.\n") == "AIB-B"
    for overwrite in (
        "           STRING 'X' DELIMITED BY SIZE\n"
        "               INTO AIBRSNM1 OF AIB-B.\n",
        "           MOVE AIB-DB TO AIB-B.\n",
        "           MOVE SPACES TO WS-ALL.\n",
        "           MOVE 'X' TO AIBRSNM1 OF CONTROL.\n",
        "           UNSTRING 'X' DELIMITED BY SIZE\n"
        "               INTO AIBRSNM1 OF CONTROL.\n",
    ):
        assert read_by(overwrite) == "", overwrite


def _tep2_uses(sql: str) -> set[tuple[str, str]]:
    text = (
        "//J JOB\n//S EXEC PGM=IKJEFT01\n//SYSTSIN DD *\n"
        " RUN PROGRAM(DSNTEP2) PLAN(DSNTEP2)\n/*\n"
        f"//SYSIN DD *\n{sql}\n/*\n"
    )
    step = jcl_api.parse_jcl(text).steps[0]
    return {(u.table, u.access) for u in jcl_api.db2_step_tables(step)}


def test_db2_sql_reads_every_source_table() -> None:
    # CodeRabbit on PR 192 (review body, db2_tables.py)
    assert _tep2_uses(" DELETE FROM APP.T WHERE EXISTS (SELECT 1 FROM APP.S);") == {
        ("APP.T", "write"),
        ("APP.S", "read"),
    }
    assert _tep2_uses(" SELECT '/*' FROM APP.A;\n SELECT '*/' FROM APP.B;") == {
        ("APP.A", "read"),
        ("APP.B", "read"),
    }
    assert _tep2_uses(
        " MERGE INTO APP.T T USING APP.S S ON T.ID = S.ID\n"
        "   WHEN MATCHED THEN UPDATE SET T.X = S.X;"
    ) == {("APP.T", "write"), ("APP.S", "read")}
    assert _tep2_uses(" SELECT * FROM APP.A A, APP.B B WHERE A.ID = B.ID;") == {
        ("APP.A", "read"),
        ("APP.B", "read"),
    }
    assert _tep2_uses(" WITH C(ID) AS (SELECT ID FROM APP.T) SELECT * FROM C;") == {
        ("APP.T", "read")
    }
    assert _tep2_uses(" SELECT EXTRACT(YEAR FROM D), X FROM APP.Z;") == {
        ("APP.Z", "read")
    }
    assert _tep2_uses(" SELECT 'X FROM APP.FAKE' FROM APP.REAL;") == {
        ("APP.REAL", "read")
    }


def test_a_batch_application_with_no_job_keeps_its_entry(tmp_path: Path) -> None:
    # CodeRabbit on PR 192: APPLCTN PGMTYPE=BATCH with no TRANSACT and no
    # job runs only from JCL; its ENTRY 'DLITCBL' stays its way in
    root = tmp_path / "src"
    shutil.copytree(
        FIXTURES / "06-ims-db-dds", root, ignore=shutil.ignore_patterns("jcl")
    )
    (root / "gen").mkdir()
    (root / "gen" / "IMSGEN.gen").write_text(
        "         APPLCTN PSB=BMPRPT,PGMTYPE=BATCH\n"
    )
    db = tmp_path / "scan.db"
    runner.scan_repository(root, db, jobs=1)
    entries = _entries(sqlite3.connect(db))
    assert any(
        e["name"] == "BMPRPT" and e["detail"].get("dli_batch") for e in entries
    ), entries


def test_one_table_read_by_two_names_keeps_both_pair_keys() -> None:
    from lucille.scan.relations import _dedupe_refs, _StoreRef

    # CodeRabbit on PR 192: T and APP.T are one table in the store
    one = _StoreRef("APP.T", "db2", pair_keys=("#TABLE:T",))
    two = _StoreRef("APP.T", "db2", pair_keys=("#TABLE:APP.T",))
    assert _dedupe_refs([one, two]) == [
        _StoreRef("APP.T", "db2", pair_keys=("#TABLE:APP.T", "#TABLE:T"))
    ]


def test_db2_step_tables_read_past_delimited_names() -> None:
    # CodeRabbit on PR 192: "A/*" opened a comment, "EXTRACT(" a function
    text = (
        "//J JOB\n//S EXEC PGM=IKJEFT01\n//SYSTSIN DD *\n"
        " DSN SYSTEM(DB2P)\n RUN PROGRAM(DSNTEP2) PLAN(DSNTEP2)\n/*\n"
        "//SYSIN DD *\n"
        ' SELECT * FROM APP."A/*";\n SELECT * FROM APP.B;\n'
        ' SELECT "EXTRACT(" FROM APP.C;\n'
        " SELECT EXTRACT(YEAR FROM D) FROM APP.E;\n/*\n"
    )
    step = jcl_api.parse_jcl(text).steps[0]
    tables = {u.table for u in jcl_api.db2_step_tables(step)}
    assert {"APP.B", "APP.C", "APP.E"} <= tables and "D" not in tables
