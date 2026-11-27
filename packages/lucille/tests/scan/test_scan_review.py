"""lucille scan: EXEC PROC steps without names or with repeated names, PROC
members without a PROC statement, DB2 catalog tables, the standard IMS entry
name, and a COBOL parser that raises."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from lucille.scan import api, cobol, cobol_sql, resolve
from lucille.scan import jcl as scan_jcl
from lucille.scan.model import Connection

PROCS = {
    "PA": "//PA PROC\n//S1 EXEC PGM=PROGA\n//IN DD DSN=PA.INPUT,DISP=SHR\n",
    "PB": "//PB PROC\n//S1 EXEC PGM=PROGB\n//IN DD DSN=PB.INPUT,DISP=SHR\n",
}


def _executes(rows: list[Connection]) -> dict[str, Connection]:
    return {r.target_name: r for r in rows if r.type == "executes"}


def _datasets(rows: list[Connection]) -> dict[str, Connection]:
    return {r.target_name: r for r in rows if r.type == "depends_on_dataset"}


def test_unnamed_proc_calls_keep_their_own_proc_and_line() -> None:
    text = "//J2 JOB\n//  EXEC PA\n//  EXEC PB\n"
    found = scan_jcl.extract_job(text, "J2.jcl", "J2", PROCS)
    executes = _executes(found.connections)
    assert executes["PROGA"].detail["proc"] == "PA"
    assert executes["PROGA"].line == 2
    assert executes["PROGB"].detail["proc"] == "PB"
    assert executes["PROGB"].line == 3
    steps = {r.detail["step"] for r in executes.values()}
    assert len(steps) == 2
    datasets = _datasets(found.connections)
    assert datasets["PA.INPUT"].detail["step"] == executes["PROGA"].detail["step"]
    assert datasets["PB.INPUT"].detail["step"] == executes["PROGB"].detail["step"]


def test_repeated_step_names_are_told_apart() -> None:
    text = (
        "//J3 JOB\n//STEPX EXEC PA\n//STEPX EXEC PB\n"
        "//STEPY EXEC PGM=ONE\n//STEPY EXEC PGM=TWO\n"
    )
    found = scan_jcl.extract_job(text, "J3.jcl", "J3", PROCS)
    executes = _executes(found.connections)
    assert (executes["PROGA"].detail["proc"], executes["PROGA"].line) == ("PA", 2)
    assert (executes["PROGB"].detail["proc"], executes["PROGB"].line) == ("PB", 3)
    assert executes["PROGA"].detail["step"] == "STEPX.S1"
    assert executes["PROGB"].detail["step"] == "STEPX@3.S1"
    assert executes["ONE"].detail["step"] == "STEPY"
    assert executes["TWO"].detail["step"] == "STEPY@5"


def test_a_proc_member_without_a_proc_statement() -> None:
    text = "//S1 EXEC PGM=X\n//DD1 DD DSN=A.B,DISP=SHR\n//S2 EXEC PA\n"
    found = scan_jcl.extract_proc(text, "proc/NOPROC.prc", "NOPROC", PROCS)
    assert found.warning is None
    executes = _executes(found.connections)
    assert executes["X"].line == 1
    assert executes["PROGA"].detail["proc"] == "PA"
    assert _datasets(found.connections)["A.B"].line == 2
    assert found.name == "NOPROC"


def test_a_proc_member_whose_stem_is_no_jcl_name() -> None:
    text = "//S1 EXEC PGM=X\n"
    found = scan_jcl.extract_proc(text, "proc/my-long-proc.prc", "MY-LONG-PROC", {})
    assert found.warning is None
    assert "X" in _executes(found.connections)
    assert found.names == ["MY-LONG-PROC"]


def test_a_job_runs_a_proc_member_without_a_proc_statement(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    (root / "proc").mkdir(parents=True)
    (root / "jcl").mkdir()
    (root / "proc/NOPROC.prc").write_text("//S1 EXEC PGM=X\n", newline="\n")
    (root / "jcl/RUN.jcl").write_text("//RUN JOB\n//GO EXEC NOPROC\n", newline="\n")
    summary = api.scan_repository(root, tmp_path / "s.db")
    assert [f.path for f in summary.files if f.parse_status != "ok"] == []
    job = next(f for f in summary.files if f.path == "jcl/RUN.jcl")
    rows = {(c.type, c.target_name, c.resolution) for c in job.connections}
    assert ("includes", "NOPROC", "resolved") in rows
    assert ("executes", "X", "unresolved") in rows
    proc = next(f for f in summary.files if f.path == "proc/NOPROC.prc")
    assert proc.kind == "proc"


@pytest.mark.parametrize(
    ("table", "resolution"),
    [
        ("SYSIBM.SYSDUMMY1", "system"),
        ("SYSCAT.TABLES", "system"),
        ("SYSSTAT.COLUMNS", "system"),
        ("APP.SYSIBMX", "external"),
        ("SYSIBM", "external"),
    ],
)
def test_db2_catalog_tables_are_the_systems(table: str, resolution: str) -> None:
    row = Connection("P", "program", "reads_table", table, "table", 0.85)
    resolve.resolve_connection(row, resolve.build_index([]))
    assert row.resolution == resolution


def test_a_db2_catalog_schema_is_the_systems_database() -> None:
    rows = [
        Connection("P", "program", "reads_table", "SYSIBM.SYSDUMMY1", "table", 0.85),
        Connection("P", "program", "reads_table", "APP.CUST", "table", 0.85),
    ]
    found = {
        (r.target_name, r.resolution, r.detail.get("system_type"))
        for r in cobol_sql.database_rows(rows)
    }
    assert found == {("SYSIBM", "system", "DB2"), ("APP", "external", None)}


ENTRY_PGM = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. IMSPGM.
       DATA DIVISION.
       LINKAGE SECTION.
       01  PCB-AREA PIC X(10).
       PROCEDURE DIVISION.
           ENTRY 'DLITCBL' USING PCB-AREA.
           ENTRY 'ALTNAME' USING PCB-AREA.
           GOBACK.
"""


def test_the_standard_ims_entry_name_is_no_program_name() -> None:
    found = cobol.extract_program(ENTRY_PGM, "IMSPGM.cbl", "IMSPGM")
    assert "DLITCBL" not in found.names
    assert "ALTNAME" in found.names
    entries = {r.target_name for r in found.connections if r.type == "subroutine"}
    assert entries == {"DLITCBL", "ALTNAME"}


def test_a_parser_that_raises_still_reports_the_copies(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def boom(*_args: Any) -> Any:
        raise RecursionError("maximum recursion depth exceeded")

    monkeypatch.setattr(cobol, "_parse", boom)
    text = ENTRY_PGM.replace(
        "       PROCEDURE DIVISION.",
        "           COPY CPYA.\n       PROCEDURE DIVISION.",
    )
    found = cobol.extract_program(text, "IMSPGM.cbl", "IMSPGM")
    assert found.status == "error"
    assert found.error is not None and "RecursionError" in found.error
    assert [r.target_name for r in found.connections if r.type == "includes"] == [
        "CPYA"
    ]
    assert found.copy_members == ["CPYA"]
