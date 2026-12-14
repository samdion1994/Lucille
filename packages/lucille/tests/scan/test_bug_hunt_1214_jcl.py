"""Regression tests for the 2026-12-14 ``lu jcl`` / data lineage / IMS
regions bug hunt (fixtures in ``fixtures/bug_hunt_1214_jcl``)."""

from __future__ import annotations

import json
import shutil
import sqlite3
from pathlib import Path
from typing import Any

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
