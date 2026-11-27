"""`lucille mock run --branch-coverage`: paragraph, IF / EVALUATE outcome and
statement coverage read from the whole run's GnuCOBOL trace."""

import json
from pathlib import Path

from lucille.mock.cli.main import main
from tests.mock.integration._docker import requires_docker

FIXTURE = Path(__file__).parent / "fixtures" / "branchcov"
EXAMPLES = Path(__file__).parent.parent.parent.parent / "examples/mock"


def _outcomes(program: dict) -> dict[tuple[int, str], int]:
    return {
        (branch["line"], outcome["label"]): outcome["hits"]
        for branch in program["branches"]["items"]
        for outcome in branch["outcomes"]
    }


@requires_docker
def test_every_case_counts_and_each_outcome_is_attributed(tmp_path: Path, capsys):
    out = tmp_path / "coverage.json"
    code = main(
        [
            "run",
            str(FIXTURE / "BRCOV.cbl"),
            "--cut",
            str(FIXTURE / "BRCOV.cut"),
            "--branch-coverage",
            str(out),
        ]
    )
    assert code == 0
    document = json.loads(out.read_text())
    assert document["version"] == 1
    assert document["casesRun"] == 2
    assert document["traceCut"] is False
    (program,) = document["programs"]
    assert program["programId"] == "BRCOV"
    paragraphs = {p["name"]: p["hits"] for p in program["paragraphs"]["items"]}
    assert paragraphs == {"MAIN-PARA": 2, "FLAG-PARA": 1, "NEVER-PARA": 0}
    assert _outcomes(program) == {
        (13, "true"): 1,
        (13, "false"): 1,
        (16, "true"): 1,
        (16, "false"): 1,
        (21, "WHEN 1"): 1,
        (21, "WHEN 2"): 1,
        (21, "WHEN OTHER"): 0,
        (30, 'WHEN WS-FLAG = "Y"'): 1,
        (30, "no WHEN matched"): 1,
    }
    assert program["branches"]["total"] == 9
    assert program["branches"]["covered"] == 8
    # NEVER-PARA's statement: uncovered, and marked as code nothing reaches
    # (report.unreachable, which needs lucille cobol 4.0's analyzer).
    uncovered = {s["line"]: s for s in program["statements"]["uncovered"]}
    assert uncovered[38]["unreachable"].startswith("no PERFORM")
    never = next(p for p in program["paragraphs"]["items"] if p["name"] == "NEVER-PARA")
    assert never["unreachable"]
    printed = capsys.readouterr().out
    # The summary counts NEVER-PARA, but does not list it as a gap a test
    # could still close: nothing can reach it.
    assert "paragraphs 2/3 (67%) [2/2 reachable (100%)]" in printed
    assert "paragraphs never entered" not in printed
    assert "line 21: EVALUATE never took: WHEN OTHER" in printed


@requires_docker
def test_real_subprograms_are_measured_under_their_own_id(tmp_path: Path):
    out = tmp_path / "coverage.json"
    paymod = EXAMPLES / "paymod"
    code = main(
        [
            "run",
            str(paymod / "PAYMAIN.cbl"),
            "--cut",
            str(paymod / "PAYMAIN.cut"),
            "--branch-coverage",
            str(out),
        ]
    )
    assert code == 0
    programs = {p["programId"]: p for p in json.loads(out.read_text())["programs"]}
    assert set(programs) == {"PAYMAIN", "PAYCALC"}
    assert programs["PAYCALC"]["programFile"].endswith("PAYCALC.cbl")
    assert programs["PAYCALC"]["paragraphs"]["covered"] >= 1
    assert programs["PAYCALC"]["branches"]["total"] > 0


LOOPS = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. TRACELP.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-N PIC 9 VALUE 0.
       PROCEDURE DIVISION.
       FIRST-PARA.
           PERFORM SECOND-PARA UNTIL WS-N = 9
           STOP RUN.
       SECOND-PARA.
           CONTINUE.
"""

LOOPS_SUITE = """\
TESTSUITE "TRACELP loops"

TESTCASE "loops until the timeout"
    PERFORM FIRST-PARA
    EXPECT WS-N TO BE 0
"""


@requires_docker
def test_a_case_that_loops_until_the_timeout_flags_the_cut_trace(tmp_path: Path):
    """A traced loop writes about 47 MB a second, so in 8 s its trace passes
    the cap: the document's counts stop at the cut and say so."""
    (tmp_path / "TRACELP.cbl").write_text(LOOPS, encoding="utf-8")
    (tmp_path / "TRACELP.cut").write_text(LOOPS_SUITE, encoding="utf-8")
    out = tmp_path / "coverage.json"
    main(
        [
            "run",
            str(tmp_path / "TRACELP.cbl"),
            "--cut",
            str(tmp_path / "TRACELP.cut"),
            "--branch-coverage",
            str(out),
            "--timeout",
            "8",
        ]
    )
    document = json.loads(out.read_text())
    assert document["version"] == 1
    assert document["traceCut"] is True
    (program,) = document["programs"]
    assert program["programId"] == "TRACELP"
