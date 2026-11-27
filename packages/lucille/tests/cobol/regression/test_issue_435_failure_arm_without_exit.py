"""Issue #435, follow-up: a failure arm that does not leave the path.

#435 made a scenario whose status witness fails a boundary drop every count
but the failing statement's own, because the counts are worked out with
every status at success and the failure arm may end the run. When no
success-skipped arm can end the run or leave the straight line, a failure
path comes back to the counted code, so its counts still hold (READ counts
excepted: an error arm may set a read loop's end-of-file flag).
"""

from pathlib import Path

import pytest

from lucille.cobol.generators import ProgramFixtureGenerator


def _program(body: str, *, files: str = "", fd: str = "") -> str:
    return (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. FP.\n"
        + files
        + "       DATA DIVISION.\n"
        + fd
        + "       WORKING-STORAGE SECTION.\n"
        "       01 WS-NAME PIC X(10).\n"
        "       01 WS-ID   PIC 9(4).\n"
        "       01 WS-REC  PIC X(20).\n"
        "       01 WS-EOF  PIC X VALUE 'N'.\n"
        "       01 WS-FS   PIC XX.\n"
        "       PROCEDURE DIVISION.\n" + body
    )


SELECT = (
    "       MAIN-PARA.\n"
    "           EXEC SQL SELECT NAME INTO :WS-NAME FROM T WHERE ID = :WS-ID\n"
    "           END-EXEC\n"
)
COMMIT = "           EXEC SQL COMMIT END-EXEC\n           GOBACK.\n"

SQL_EVALUATE = _program(
    SELECT + "           EVALUATE SQLCODE\n"
    "             WHEN 0 DISPLAY 'FOUND'\n"
    "             WHEN 100 DISPLAY 'NOT FOUND'\n"
    "             WHEN OTHER DISPLAY 'ERROR'\n"
    "           END-EVALUATE\n" + COMMIT
)

FETCH_LOOP = _program(
    "       MAIN-PARA.\n"
    "           EXEC SQL OPEN C1 END-EXEC\n"
    "           PERFORM UNTIL WS-EOF = 'Y'\n"
    "             EXEC SQL FETCH C1 INTO :WS-NAME END-EXEC\n"
    "             IF SQLCODE = 100\n"
    "               MOVE 'Y' TO WS-EOF\n"
    "             END-IF\n"
    "           END-PERFORM\n"
    "           EXEC SQL CLOSE C1 END-EXEC\n"
    "           GOBACK.\n"
)

EIB_DISPLAY = _program(
    "       MAIN-PARA.\n"
    "           EXEC CICS READ FILE('CUST') INTO(WS-REC) RIDFLD(WS-ID)\n"
    "             NOHANDLE END-EXEC\n"
    "           IF EIBRESP2 > 0\n"
    "             DISPLAY 'ERR'\n"
    "           END-IF\n"
    "           CALL 'AUDITPGM' USING WS-REC\n"
    "           EXEC CICS WRITEQ TS QUEUE('Q1') FROM(WS-REC) END-EXEC\n"
    "           EXEC CICS RETURN END-EXEC.\n"
)

OPEN_SKIPS_LOOP = _program(
    "       MAIN-PARA.\n"
    "           OPEN INPUT IN-FILE\n"
    "           IF WS-FS NOT = '00'\n"
    "             MOVE 'Y' TO WS-EOF\n"
    "           END-IF\n"
    "           PERFORM UNTIL WS-EOF = 'Y'\n"
    "             READ IN-FILE\n"
    "               AT END MOVE 'Y' TO WS-EOF\n"
    "             END-READ\n"
    "           END-PERFORM\n"
    "           CLOSE IN-FILE\n"
    "           GOBACK.\n",
    files=(
        "       ENVIRONMENT DIVISION.\n"
        "       INPUT-OUTPUT SECTION.\n"
        "       FILE-CONTROL.\n"
        "           SELECT IN-FILE ASSIGN TO INFILE FILE STATUS IS WS-FS.\n"
    ),
    fd="       FILE SECTION.\n       FD  IN-FILE.\n       01  IN-REC PIC X(10).\n",
)


def _arm(body: str) -> str:
    return _program(
        SELECT
        + "           IF SQLCODE NOT = 0\n"
        + body
        + "           END-IF\n"
        + COMMIT
    )


def _scenarios(tmp_path: Path, source: str, **options) -> dict[str, dict]:
    path = tmp_path / "prog.cbl"
    path.write_text(source)
    bundle = ProgramFixtureGenerator(
        entry_parameters=True, **options
    ).generate_with_scenarios_from_file(str(path), mode="all", seed=1)
    return {s["name"]: s for s in bundle.to_dict(bundle_version=1)["scenarios"]}


def _counts(scenario: dict) -> dict[str, int]:
    return {
        e["ref"]: e["value"]
        for e in scenario["expectations"]
        if e["kind"] == "call_count"
    }


def _folded(scenario: dict) -> list[str]:
    return [e["ref"] for e in scenario["expectations"] if e["kind"] == "field_equals"]


def _failing(scenarios: dict[str, dict]) -> dict[str, dict]:
    return {
        name: s
        for name, s in scenarios.items()
        if any(
            f.get("status", {}).get("SQLCODE") not in (None, "0") for f in s["fixtures"]
        )
    }


def test_an_evaluate_on_sqlcode_with_no_exit_keeps_the_commit(tmp_path):
    failing = _failing(_scenarios(tmp_path, SQL_EVALUATE))

    # WHEN 100, WHEN OTHER, empty input and both boundary values.
    assert len(failing) >= 4
    for name, scenario in failing.items():
        assert _counts(scenario) == {"SQL:SELECT": 1, "SQL:COMMIT": 1}, name
        # The fold still walks only the success path.
        assert _folded(scenario) == [], name


def test_a_fetch_loop_ending_on_sqlcode_100_keeps_open_and_close(tmp_path):
    failing = _failing(_scenarios(tmp_path, FETCH_LOOP))

    assert failing
    for name, scenario in failing.items():
        assert _counts(scenario) == {"SQL:OPEN": 1, "SQL:CLOSE": 1}, name


def test_an_eib_response_arm_that_only_displays_keeps_every_count(tmp_path):
    scenarios = _scenarios(tmp_path, EIB_DISPLAY)
    (then,) = [s for name, s in scenarios.items() if "THEN at EIBRESP2" in name]

    assert then["entry_parameters"]["sequence"] == [{"EIBRESP2": "1"}]
    assert _counts(then) == {
        "CICS:READ": 1,
        "CALL:AUDITPGM": 1,
        "CICS:WRITEQ": 1,
    }


def test_an_error_arm_that_ends_a_read_loop_drops_only_the_read_count(tmp_path):
    from lucille.cobol.layout.options import DataGeneratorOptions

    scenarios = _scenarios(
        tmp_path, OPEN_SKIPS_LOOP, options=DataGeneratorOptions(rows=3)
    )
    failed = scenarios["error status: OPEN IN-FILE not found"]

    assert _counts(scenarios["happy path"]) == {
        "OPEN:IN-FILE": 1,
        "READ:IN-FILE": 4,
        "CLOSE:IN-FILE": 1,
    }
    assert _counts(failed) == {"OPEN:IN-FILE": 1, "CLOSE:IN-FILE": 1}


@pytest.mark.parametrize(
    "arm",
    [
        "             GOBACK\n",
        "             CALL 'CEE3ABD'\n",
        "             GO TO 9000-ERR\n",
        "             EXEC CICS RETURN END-EXEC\n",
        "             PERFORM 9000-ERR\n",
    ],
    ids=["goback", "cee3abd", "go-to", "cics-return", "performed-goback"],
)
def test_a_failure_arm_that_leaves_still_drops_the_downstream_counts(tmp_path, arm):
    source = _arm(arm).replace(
        COMMIT, COMMIT + "       9000-ERR.\n           GOBACK.\n"
    )
    failing = _failing(_scenarios(tmp_path, source))

    assert failing
    for name, scenario in failing.items():
        assert _counts(scenario) == {"SQL:SELECT": 1}, name


def test_a_whenever_go_to_drops_the_downstream_counts(tmp_path):
    source = (
        _arm("             DISPLAY 'ERR'\n")
        .replace(
            "       MAIN-PARA.\n",
            "       MAIN-PARA.\n"
            "           EXEC SQL WHENEVER SQLERROR GO TO 9000-ERR END-EXEC\n",
        )
        .replace(COMMIT, COMMIT + "       9000-ERR.\n           GOBACK.\n")
    )
    failing = _failing(_scenarios(tmp_path, source))

    assert failing
    for name, scenario in failing.items():
        assert _counts(scenario) == {"SQL:SELECT": 1}, name
