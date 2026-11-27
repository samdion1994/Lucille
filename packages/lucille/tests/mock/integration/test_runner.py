"""`lucille mock runner` end to end on a LegacyLens-shaped pack of the ordmod
load module: a baseline job scaffolds the suite and records it, then a
compare job with the frozen .cut catches a change in a nested subprogram."""

from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path

from lucille.mock.cli.main import main
from lucille.mock.runner import run_job
from tests.mock.integration._docker import requires_docker

ORDMOD_DIR = Path(__file__).parent.parent.parent.parent / "examples/mock" / "ordmod"
ROOT = "ORDMAIN-integration-tests"
GENERATE = (
    "lucille mock generate src/ORDMAIN.cbl --real src/ORDVAL.cbl "
    "--real src/ORDPUB.cbl --real src/ORDLOG.cbl"
)


def _pack(kind: str, extra: dict[str, str], ordlog: str | None = None) -> bytes:
    suite = {
        "entry": "ORDMAIN",
        "program": "src/ORDMAIN.cbl",
        "cut": "tests/ORDMAIN.cut",
        "generate": GENERATE,
        "baseline": "baselines/ORDMAIN.json" if kind == "compare" else None,
    }
    manifest = {
        "version": 1,
        "kind": kind,
        "load_module": "ORDMAIN",
        "copybook_path": "copybooks",
        "suites": [suite],
    }
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        for source in ORDMOD_DIR.glob("*.cbl"):
            text = source.read_text()
            if source.name == "ORDLOG.cbl" and ordlog is not None:
                text = ordlog
            archive.writestr(f"{ROOT}/src/{source.name}", text)
        archive.writestr(
            f"{ROOT}/copybooks/ORDREC.cpy", (ORDMOD_DIR / "ORDREC.cpy").read_text()
        )
        archive.writestr(f"{ROOT}/oracle.json", json.dumps(manifest))
        for path, text in extra.items():
            archive.writestr(f"{ROOT}/{path}", text)
    return out.getvalue()


@requires_docker
def test_runner_records_then_compares_a_load_module(tmp_path: Path):
    recorded = run_job(_pack("baseline", {}), work_dir=tmp_path)
    (suite,) = recorded["suites"]
    assert "error" not in suite, suite["log"]
    assert suite["baseline"]["cases"], suite["log"]
    assert "USE REAL CALL" in suite["cut_text"]
    frozen = {
        "tests/ORDMAIN.cut": suite["cut_text"],
        "baselines/ORDMAIN.json": json.dumps(suite["baseline"]),
    }

    same = run_job(_pack("compare", frozen), work_dir=tmp_path)
    assert same["suites"][0]["comparison"]["matches"] is True, same["suites"][0]["log"]

    ordlog = (ORDMOD_DIR / "ORDLOG.cbl").read_text()
    changed_source = ordlog.replace('" " DELIMITED BY SIZE', '"-" DELIMITED BY SIZE')
    assert changed_source != ordlog
    changed = run_job(
        _pack("compare", frozen, ordlog=changed_source), work_dir=tmp_path
    )
    comparison = changed["suites"][0]["comparison"]
    assert comparison["matches"] is False
    assert comparison["changed_inputs"] == ["real:ORDLOG"]
    assert changed["suites"][0]["exit_code"] == 1


def _run(tmp_path: Path, name: str, cbl: str, cut: str, *extra: str) -> int:
    (tmp_path / f"{name}.cbl").write_text(cbl)
    (tmp_path / f"{name}.cut").write_text(cut)
    return main(["run", str(tmp_path / f"{name}.cbl"), *extra])


NOADV_CBL = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. NOADV.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-A PIC 9 VALUE 0.
       PROCEDURE DIVISION.
       MAIN-PARA.
           MOVE 1 TO WS-A
           DISPLAY "PROGRESS..." WITH NO ADVANCING.
           GOBACK.
"""

NOADV_CUT = """\
TESTSUITE "noadv"
TESTCASE "one"
PERFORM MAIN-PARA
EXPECT WS-A TO BE 2
TESTCASE "two"
PERFORM MAIN-PARA
EXPECT WS-A TO BE 1
"""

RC_CBL = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. RC.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-FLAG PIC X VALUE "N".
       PROCEDURE DIVISION.
       MAIN-PARA.
           IF WS-FLAG = "Y"
               MOVE 8 TO RETURN-CODE
           END-IF
           GOBACK.
"""

RC_CUT = """\
TESTSUITE "rc"
TESTCASE "good"
MOVE "N" TO WS-FLAG
PERFORM MAIN-PARA
EXPECT RETURN-CODE TO BE 0
TESTCASE "bad sets rc 8"
MOVE "Y" TO WS-FLAG
PERFORM MAIN-PARA
EXPECT RETURN-CODE TO BE 8
TESTCASE "good again"
MOVE "N" TO WS-FLAG
PERFORM MAIN-PARA
EXPECT RETURN-CODE TO BE 0
"""

SQLL_CBL = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SQLL.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
           EXEC SQL INCLUDE SQLCA END-EXEC.
       01  HV-NAME   PIC X(10).
       01  WS-FOUND  PIC X VALUE "N".
       PROCEDURE DIVISION.
       MAIN-PARA.
           EXEC SQL SELECT NAME INTO :HV-NAME FROM CUST END-EXEC
           IF SQLCODE = 0
               MOVE "Y" TO WS-FOUND
           ELSE
               MOVE "N" TO WS-FOUND
           END-IF
           GOBACK.
"""

SQLL_CUT = """\
TESTSUITE "sqll"
TESTCASE "not found"
MOCK SQL "SELECT"
    MOVE 100 TO SQLCODE
END-MOCK
PERFORM MAIN-PARA
EXPECT WS-FOUND TO BE "N"
TESTCASE "found, mock leaves SQLCODE alone"
MOCK SQL "SELECT"
    MOVE "SAM" TO HV-NAME
END-MOCK
PERFORM MAIN-PARA
EXPECT WS-FOUND TO BE "Y"
"""

GOTO1_CBL = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. GOTO1.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-A PIC 9 VALUE 0.
       PROCEDURE DIVISION.
       MAIN-PARA.
           MOVE 1 TO WS-A
           GO TO LAST-PARA.
       LAST-PARA.
           MOVE 2 TO WS-A.
"""

GOTO1_CUT = """\
TESTSUITE "goto"
TESTCASE "one"
PERFORM MAIN-PARA
EXPECT WS-A TO BE 2
TESTCASE "two"
PERFORM MAIN-PARA
EXPECT WS-A TO BE 2
"""


@requires_docker
def test_139_no_advancing_does_not_turn_a_failure_into_a_pass(
    tmp_path: Path, capsys
) -> None:
    exit_code = _run(tmp_path, "NOADV", NOADV_CBL, NOADV_CUT)
    out = capsys.readouterr().out
    assert exit_code == 1, out
    assert "[FAIL] one" in out
    assert "[PASS] two" in out
    assert "CRASH" not in out


@requires_docker
def test_140_return_code_does_not_leak_and_an_all_pass_suite_exits_0_issues_139_150(
    tmp_path: Path, capsys
) -> None:
    exit_code = _run(tmp_path, "RC", RC_CBL, RC_CUT)
    out = capsys.readouterr().out
    assert exit_code == 0, out
    assert "3 run, 0 failed" in out

    exit_code = _run(tmp_path, "RC", RC_CBL, RC_CUT, "--case", "bad sets rc 8")
    out = capsys.readouterr().out
    assert exit_code == 0, out


@requires_docker
def test_145_dibstat_program_compiles_and_runs_issues_139_150(
    tmp_path: Path, capsys
) -> None:
    from tests.mock.unit.test_cics_eib import DIB_CBL, DIB_CUT

    exit_code = _run(tmp_path, "DIB", DIB_CBL, DIB_CUT)
    out = capsys.readouterr().out
    assert exit_code == 0, out
    assert "3 run, 0 failed" in out


@requires_docker
def test_147_cases_pass_in_the_suite_not_just_alone_issues_139_150(
    tmp_path: Path, capsys
) -> None:
    from tests.mock.unit.test_reset import LS_CBL, LS_CUT

    exit_code = _run(tmp_path, "LS", LS_CBL, LS_CUT)
    out = capsys.readouterr().out
    assert exit_code == 0, out


@requires_docker
def test_148_sqlcode_does_not_leak_into_the_next_case_issues_139_150(
    tmp_path: Path, capsys
) -> None:
    exit_code = _run(tmp_path, "SQLL", SQLL_CBL, SQLL_CUT)
    out = capsys.readouterr().out
    assert exit_code == 0, out


@requires_docker
def test_150_a_case_the_run_never_reached_is_reported(tmp_path: Path, capsys) -> None:
    junit = tmp_path / "junit.xml"
    exit_code = _run(tmp_path, "GOTO1", GOTO1_CBL, GOTO1_CUT, "--junit-xml", str(junit))
    out = capsys.readouterr().out
    assert exit_code == 1, out
    assert "[NOT RUN] two" in out
    assert 'tests="2"' in junit.read_text()
