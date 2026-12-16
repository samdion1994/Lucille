"""`lu mock app` on a real compiler: examples/appflow's two jobs (a COBOL
step with DB2 and a CALL mocked from app.toml, a program with no source
stubbed, a SORT through a PROC, a report) run in lineage order and match the
recorded datasets; an edited mock changes the first job's output."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from lucille.mock.engine.suite_engine import ENGINE
from lucille.mock.jobstream.app import (
    format_app_console,
    load_app_toml,
    map_application,
    run_application,
)
from tests.mock.integration._docker import requires_docker

APPFLOW = Path(__file__).parent.parent.parent.parent / "examples/mock" / "appflow"


@requires_docker
def test_appflow_matches_its_recording(tmp_path: Path):
    app_dir = tmp_path / "appflow"
    shutil.copytree(APPFLOW, app_dir)
    report = run_application(load_app_toml(app_dir / "app.toml"), engine=ENGINE)
    assert report["verdict"] == "passed", format_app_console(report)
    assert [j["name"] for j in report["jobs"]] == ["NITEXT", "DAYRPT"]
    nitext = {s["name"]: s for s in report["jobs"][0]["steps"]}
    assert nitext["VENDLD"]["kind"] == "stub"

    # The limit DB2 returns is the app.toml mock: raise it and the extract
    # keeps fewer customers, which the report job then shows.
    toml = app_dir / "app.toml"
    toml.write_text(
        toml.read_text().replace("MOVE 100 TO WS-LIMIT", "MOVE 200 TO WS-LIMIT")
    )
    changed = run_application(load_app_toml(toml), engine=ENGINE)
    assert changed["verdict"] == "failed"
    assert changed["first_failure"] == "NITEXT"
    assert any(
        d["name"] == "PROD.CUST.REPORT" and d["status"] == "differs"
        for d in changed["jobs"][1]["datasets"]
    )


@requires_docker
def test_init_maps_appflow(tmp_path: Path):
    # A copy: init writes probe files next to the inputs folder.
    shutil.copytree(APPFLOW, tmp_path / "appflow")
    app = map_application(tmp_path / "appflow", engine=ENGINE)
    assert [j.name for j in app.jobs] == ["NITEXT", "DAYRPT"]
    programs = {p.name: p for p in app.programs}
    assert programs["CUSTEXT"].db2_tables == ["CUST_LIMITS"]
    headers = [h for h, _ in programs["CUSTEXT"].mocks]
    assert 'CALL "RISKCHK"' in headers
    assert any(h.startswith("SQL ") for h in headers)
    assert [s.program for s in app.stubs] == ["VENDLOAD"]
    assert {i.dataset: i.generate for i in app.inputs} == {
        "PROD.CUST.MASTER": "layout",
        "PROD.VEND.FEED": "lines",
    }


_CAP = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. CUSTCAP.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT IN-FILE ASSIGN TO CAPIN.
           SELECT OUT-FILE ASSIGN TO CAPOUT.
       DATA DIVISION.
       FILE SECTION.
       FD IN-FILE.
       01 IN-REC.
          05 IN-ID           PIC X(6).
          05 IN-AMT          PIC 9(5).
          05 FILLER          PIC X(69).
       FD OUT-FILE.
       01 OUT-REC.
          05 OUT-ID          PIC X(6).
          05 OUT-AMT         PIC 9(5).
          05 FILLER          PIC X(69).
       WORKING-STORAGE SECTION.
       01 WS-EOF PIC X VALUE 'N'.
       PROCEDURE DIVISION.
       0000-MAIN.
           OPEN INPUT IN-FILE OUTPUT OUT-FILE
           READ IN-FILE AT END MOVE 'Y' TO WS-EOF END-READ
           PERFORM UNTIL WS-EOF = 'Y'
               MOVE IN-REC TO OUT-REC
               MOVE 100 TO OUT-AMT
               WRITE OUT-REC
               READ IN-FILE AT END MOVE 'Y' TO WS-EOF END-READ
           END-PERFORM
           CLOSE IN-FILE OUT-FILE
           GOBACK.
"""

_GUARD = (
    _CAP.replace("CUSTCAP", "CUSTCHK")
    .replace("CAPIN", "CHKIN")
    .replace("CAPOUT", "CHKOUT")
    .replace("           MOVE 100 TO OUT-AMT\n", "")
)

_TWO_STEPS = """\
//NIGHTLY  JOB (ACCT),'NIGHTLY',CLASS=A
//STEP010  EXEC PGM=CUSTCAP
//CAPIN    DD DSN=PROD.CUST.MASTER,DISP=SHR
//CAPOUT   DD DSN=PROD.CUST.CAPPED,DISP=(NEW,CATLG,DELETE),
//            DCB=(RECFM=FB,LRECL=80)
//STEP020  EXEC PGM=CUSTCHK
//CHKIN    DD DSN=PROD.CUST.CAPPED,DISP=SHR
//CHKOUT   DD DSN=PROD.CUST.CHECKED,DISP=(NEW,CATLG,DELETE),
//            DCB=(RECFM=FB,LRECL=80)
"""


@requires_docker
@pytest.mark.parametrize("probes", [True, False])
def test_probes_reach_a_guard_the_module_data_never_trips(tmp_path: Path, probes: bool):
    # CUSTCAP caps every amount at 100, so a new guard `IF IN-AMT > 50000`
    # in CUSTCHK never fires on what the module hands it: only CUSTCHK's own
    # probe records (both sides of 50000) show that its output can change.
    (tmp_path / "src").mkdir()
    (tmp_path / "jcl").mkdir()
    (tmp_path / "src" / "CUSTCAP.cbl").write_text(_CAP)
    chk = tmp_path / "src" / "CUSTCHK.cbl"
    guarded = _GUARD.replace(
        "               WRITE OUT-REC\n",
        "               IF IN-AMT > 50000\n"
        "                   MOVE ZERO TO OUT-AMT\n"
        "               END-IF\n"
        "               WRITE OUT-REC\n",
    )
    chk.write_text(guarded)
    (tmp_path / "jcl" / "NIGHTLY.jcl").write_text(_TWO_STEPS)
    from lucille.mock.jobstream.app import write_app_toml

    write_app_toml(
        map_application(tmp_path, engine=ENGINE, rows=3, probes=probes),
        tmp_path / "app.toml",
    )
    app = load_app_toml(tmp_path / "app.toml")
    chk.write_text(_GUARD)  # record the module as it was before the guard
    recorded = run_application(app, record=True, engine=ENGINE)
    assert recorded["verdict"] == "recorded", format_app_console(recorded)
    chk.write_text(guarded)
    changed = run_application(app, engine=ENGINE)
    differs = {
        d["name"]
        for job in changed["jobs"]
        for d in job["datasets"]
        if d["status"] == "differs"
    }
    assert differs == ({"PROD.CUST.CHECKED"} if probes else set())


@requires_docker
def test_trace_records_the_execution_path_of_the_whole_app(tmp_path: Path):
    import json

    app_dir = tmp_path / "appflow"
    shutil.copytree(APPFLOW, app_dir)
    trace = tmp_path / "trace"
    report = run_application(
        load_app_toml(app_dir / "app.toml"),
        engine=ENGINE,
        trace_dir=trace,
        work_dir=tmp_path / "work" / "new",
    )
    assert report["verdict"] == "passed", format_app_console(report)
    path = json.loads((trace / "path.json").read_text(encoding="utf-8"))
    assert report["execution_path"] == str(trace / "path.json")
    assert [s["job"] for s in path["steps"]][0] == "NITEXT"
    assert path["steps"][-1]["job"] == "DAYRPT"
    traced = {s["program"]: s for s in path["steps"] if s.get("trace")}
    assert set(traced) == {"CUSTEXT", "CUSTRPT"}
    extract = json.loads((trace / traced["CUSTEXT"]["trace"]).read_text())
    assert any(e.get("paragraph") for e in extract["path"])
    coverage = json.loads((trace / traced["CUSTEXT"]["coverage"]).read_text())
    assert coverage["programs"][0]["programId"] == "CUSTEXT"
    page = (trace / "path.md").read_text(encoding="utf-8")
    assert "## NITEXT, step " in page and ": CUSTEXT" in page
    assert "| Passes | Route of one pass |" in page
    assert f"execution path: {trace / 'path.md'}" in format_app_console(report)
    # The source of each traced program, with the lines that ran marked.
    assert traced["CUSTEXT"]["source"].endswith(".CUSTEXT.html")
    source = (trace / traced["CUSTEXT"]["source"]).read_text(encoding="utf-8")
    assert 'class="ran"' in source and "PROCEDURE DIVISION" in source
    assert traced["CUSTEXT"]["source"] in (trace / "index.html").read_text()
    assert f"on the source: {trace / 'index.html'}" in format_app_console(report)
