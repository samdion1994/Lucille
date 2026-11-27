"""Boundary inventory: scenarios, caching and unresolved boundaries."""

from __future__ import annotations

import pytest

from lucille.cobol.analysis.boundary_inventory import (
    BoundaryInventoryAnalyzer,
)
from lucille.cobol.analysis.const_fold import ConstantFolder
from lucille.cobol.analysis.constraints import ConstraintExtractor
from lucille.cobol.analysis.program_flow import ProgramFlowAnalyzer
from lucille.cobol.generators import ProgramFixtureGenerator, ProgramLayoutIndex
from lucille.cobol.generators.scenarios import ScenarioPlanner
from lucille.cobol.layout.options import DataGeneratorOptions
from tests.cobol._builders import FAIL_FAST, parse, program

# Issues #839 and #840: an EVALUATE on a CALL's RETURN-CODE, and a branch
# on the SQLCODE an EXEC SQL statement leaves, are driven by the boundary mock.

RC_SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. RC3.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-IN       PIC X(5).
       01  WS-RC       PIC S9(4) COMP.
       01  WS-MSG      PIC X(20).
       PROCEDURE DIVISION.
       MAIN-PARA.
           CALL 'SUBX' USING WS-IN
           END-CALL
           MOVE RETURN-CODE TO WS-RC
           EVALUATE WS-RC
             WHEN 0 MOVE "OK" TO WS-MSG
             WHEN 12 MOVE "X" TO WS-MSG
             WHEN OTHER MOVE "Z" TO WS-MSG
           END-EVALUATE
           CALL 'SUBY' USING WS-IN
           EVALUATE RETURN-CODE
             WHEN 0 MOVE "OK" TO WS-MSG
             WHEN 4 THRU 8 MOVE "W" TO WS-MSG
           END-EVALUATE
           GOBACK.
"""


SQL_SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SQLN.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
           EXEC SQL INCLUDE SQLCA END-EXEC.
       01  HV-CNT      PIC S9(9) COMP.
       01  HV-ID       PIC X(5).
       01  WS-FLAG     PIC X.
       01  WS-RC       PIC S9(9) COMP.
       PROCEDURE DIVISION.
       MAIN-PARA.
           EXEC SQL DECLARE C1 CURSOR FOR SELECT ID FROM ACCT
           END-EXEC
           EXEC SQL SELECT COUNT(*) INTO :HV-CNT FROM ACCT END-EXEC
           IF SQLCODE < 0
              MOVE 'E' TO WS-FLAG
              GOBACK
           END-IF
           EXEC SQL OPEN C1 END-EXEC
           MOVE SQLCODE TO WS-RC
           EVALUATE WS-RC
             WHEN 0 CONTINUE
             WHEN -805 MOVE 'P' TO WS-FLAG
             WHEN OTHER MOVE 'Q' TO WS-FLAG
           END-EVALUATE
           PERFORM UNTIL SQLCODE NOT = 0
              EXEC SQL FETCH C1 INTO :HV-ID END-EXEC
           END-PERFORM
           IF SQLCODE NOT = 100
              MOVE 'X' TO WS-FLAG
           END-IF
           GOBACK.
"""


def _bundle(source: str):
    result = parse(source, recovery=FAIL_FAST, filename="t.cbl")
    assert result.ast is not None, result.errors
    index = ProgramLayoutIndex.build(result.ast)
    report = BoundaryInventoryAnalyzer().analyze(result.ast, index)
    generator = ProgramFixtureGenerator(DataGeneratorOptions(rows=3))
    return generator.generate_with_scenarios(
        result.ast, index, report, mode="all", seed=7
    )


def _scenario(bundle, fragment: str):
    return next(s for s in bundle.scenarios if fragment in s.name)


def _call_rc(scenario, key: str) -> int:
    (fixture,) = [
        f for f in scenario.fixtures if f.ref.category == "CALL" and f.ref.key == key
    ]
    return int(fixture.sequence[0]["RETURN-CODE"])


def _sqlcode(scenario, key: str) -> int:
    (fixture,) = [
        f for f in scenario.fixtures if f.ref.category == "SQL" and f.ref.key == key
    ]
    return int(fixture.status["SQLCODE"])


def test_evaluate_arms_on_return_code_drive_the_call_mock_issues_839_840():
    bundle = _bundle(RC_SOURCE)
    both_zero = _scenario(bundle, "EVALUATE@13 WHEN 0 ")
    assert _call_rc(both_zero, "SUBX") == 0 and _call_rc(both_zero, "SUBY") == 0
    assert _call_rc(_scenario(bundle, "EVALUATE@13 WHEN 12"), "SUBX") == 12
    other = _scenario(bundle, "EVALUATE@13 WHEN OTHER")
    assert _call_rc(other, "SUBX") not in (0, 12)
    assert 4 <= _call_rc(_scenario(bundle, "EVALUATE@19 WHEN 4..8"), "SUBY") <= 8
    edges = {
        _call_rc(s, "SUBY") for s in bundle.scenarios if "at RETURN-CODE" in s.name
    }
    assert edges == {4, 8}


def test_sqlcode_branches_drive_the_sql_mock_with_realistic_codes_issues_839_840():
    bundle = _bundle(SQL_SOURCE)
    assert _sqlcode(_scenario(bundle, "IF@15 THEN"), "SELECT") < 0
    assert _sqlcode(_scenario(bundle, "IF@15 ELSE"), "SELECT") >= 0
    assert _sqlcode(_scenario(bundle, "WHEN -805"), "OPEN") == -805
    assert _sqlcode(_scenario(bundle, "WHEN 0"), "OPEN") == 0
    assert _sqlcode(_scenario(bundle, "WHEN OTHER"), "OPEN") not in (0, -805)
    # A negative witness is a code DB2 really returns, not a picture midpoint.
    assert _sqlcode(_scenario(bundle, "IF@15 THEN"), "SELECT") > -1000


def test_the_happy_path_is_all_zero_and_every_sqlcode_scenario_verifies_issues_839_840():
    bundle = _bundle(SQL_SOURCE)
    happy = _scenario(bundle, "happy path")
    assert {_sqlcode(happy, k) for k in ("SELECT", "OPEN")} == {0}
    for scenario in bundle.scenarios:
        verification = scenario.verification or {}
        if "SQLCODE" in str(verification):
            assert verification["status"] == "verified", scenario.name


def _ast(source: str):
    result = parse(source, recovery=FAIL_FAST)
    assert result.ast is not None, result.errors
    return result.ast


def test_branches_in_an_unreachable_sections_leading_sentences_are_missed():
    source = """       IDENTIFICATION DIVISION.
       PROGRAM-ID. T.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT IN-FILE ASSIGN TO INF.
       DATA DIVISION.
       FILE SECTION.
       FD IN-FILE.
       01 IN-REC.
          05 IN-CODE PIC X.
       PROCEDURE DIVISION.
       MAIN-S SECTION.
       M1.
           OPEN INPUT IN-FILE
           READ IN-FILE AT END CONTINUE END-READ
           IF IN-CODE = 'A' DISPLAY 'A' END-IF
           STOP RUN.
       DEAD-S SECTION.
           IF IN-CODE = 'B' DISPLAY 'B' END-IF
           STOP RUN.
"""
    ast = _ast(source)
    index = ProgramLayoutIndex.build(ast)
    boundaries = BoundaryInventoryAnalyzer().analyze(ast, index)
    constraints = ConstraintExtractor().extract(ast, index, boundaries)
    flow = ProgramFlowAnalyzer().analyze(ast)
    assert flow.unreachable_nodes == ["DEAD-S"]
    plan = ScenarioPlanner().plan(constraints, flow, boundaries, mode="branches")
    dead = [d for d in plan.coverage.details if d.arm_key.startswith("?@20:")]
    assert len(dead) == 2
    assert all(d.status == "missed" and d.reason == "unreachable" for d in dead)
    live = [d for d in plan.coverage.details if d.arm_key.startswith("M1@")]
    assert all(d.status == "targeted" for d in live)


_SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. CACHE374.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT F1 ASSIGN TO F1DD FILE STATUS IS WS-FS1.
       DATA DIVISION.
       FILE SECTION.
       FD F1.
       01 R1.
          05 R1-AMT  PIC 9(5).
       WORKING-STORAGE SECTION.
       01 WS-FS1 PIC XX.
       01 WS-EOF PIC X VALUE 'N'.
       01 WS-A   PIC 9(3).
       01 WS-TOT PIC 9(7) VALUE 0.
       PROCEDURE DIVISION.
       MAIN-PARA.
           OPEN INPUT F1
           MOVE 42 TO WS-A
           READ F1 AT END MOVE 'Y' TO WS-EOF END-READ
           IF R1-AMT > 10
              ADD 1 TO WS-TOT
           ELSE
              ADD 2 TO WS-TOT
           END-IF
           DISPLAY WS-A WS-TOT R1-AMT
           CLOSE F1
           GOBACK.
"""


def _program():
    result = parse(_SOURCE, recovery=FAIL_FAST, filename="cache374.cbl")
    assert result.ast is not None and result.errors == [], result.errors
    return result.ast, ProgramLayoutIndex.build(result.ast)


def _bundle_json() -> str:
    ast, index = _program()
    report = BoundaryInventoryAnalyzer().analyze(ast, index)
    return (
        ProgramFixtureGenerator()
        .generate_with_scenarios(ast, index, report, mode="all", seed=7)
        .to_json()
    )


def test_fixture_bundle_is_unchanged_by_the_cache_issue_374(monkeypatch):
    cached = _bundle_json()

    def uncached(self, ast, index, *, seed_values=None, success_skipped=frozenset()):
        # The pre-#374 fold: no program walk, no memo.
        return self._fold(ast, index, seed_values, frozenset(success_skipped))

    monkeypatch.setattr(ConstantFolder, "fold", uncached)
    assert _bundle_json() == cached


def test_analyzer_keys_are_not_longer_than_needed_issue_48() -> None:
    source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SQLWB.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-A PIC X(5).
       01 WS-B PIC X(5).
       PROCEDURE DIVISION.
       MAIN-PARA.
           EXEC SQL SELECT A INTO :WS-A FROM T END-EXEC.
           EXEC SQL SELECT AB INTO :WS-B FROM T END-EXEC.
           STOP RUN.
"""
    result = parse(source, recovery=FAIL_FAST, filename="sqlwb.cbl")
    assert result.ast is not None, result.errors
    index = ProgramLayoutIndex.build(result.ast)
    report = BoundaryInventoryAnalyzer().analyze(result.ast, index)
    keys = sorted(b.ref.key for b in report.boundaries if b.ref.category == "SQL")
    assert keys == ["SELECT A", "SELECT AB"]


# Issue #498 (option b): a file a SORT / MERGE reads (USING) or writes
# (GIVING) is not a boundary, and nothing said so, so a program whose only I/O
# is ``SORT ... USING IN-FILE GIVING OUT-FILE`` produced an empty bundle with
# nothing unresolved.  Each such file is now an ``unresolved`` entry (and so
# ``gen-fixtures --strict`` fails), pending a decision on a real boundary.


def _program_2(statement: str) -> str:
    return program(
        program_id="SRT3",
        environment=(
            "       INPUT-OUTPUT SECTION.\n"
            "       FILE-CONTROL.\n"
            "           SELECT IN-FILE ASSIGN TO INF.\n"
            "           SELECT IN-FILE2 ASSIGN TO INF2.\n"
            "           SELECT OUT-FILE ASSIGN TO OUTF.\n"
            "           SELECT SRT-FILE ASSIGN TO SRTWK.\n"
        ),
        file_section=(
            "       FD IN-FILE.\n"
            "       01 IN-REC.\n"
            "          05 IN-KEY PIC X(5).\n"
            "          05 IN-AMT PIC 9(5).\n"
            "       FD IN-FILE2.\n"
            "       01 IN-REC2 PIC X(10).\n"
            "       FD OUT-FILE.\n"
            "       01 OUT-REC PIC X(10).\n"
            "       SD SRT-FILE.\n"
            "       01 SRT-REC.\n"
            "          05 SRT-KEY PIC X(5).\n"
            "          05 SRT-AMT PIC 9(5).\n"
        ),
        procedure="       MAIN-PARA.\n" + statement + "           GOBACK.\n",
    )


@pytest.mark.parametrize(
    ("statement", "expected"),
    [
        (
            "           SORT SRT-FILE ON ASCENDING KEY SRT-KEY\n"
            "               USING IN-FILE GIVING OUT-FILE\n",
            ["SORT USING file IN-FILE", "SORT GIVING file OUT-FILE"],
        ),
        (
            "           MERGE SRT-FILE ON ASCENDING KEY SRT-KEY\n"
            "               USING IN-FILE IN-FILE2 GIVING OUT-FILE\n",
            [
                "MERGE USING file IN-FILE ",
                "MERGE USING file IN-FILE2",
                "MERGE GIVING file OUT-FILE",
            ],
        ),
    ],
)
def test_sort_merge_files_are_reported_unresolved_issue_498(
    statement: str, expected: list[str]
) -> None:
    result = parse(_program_2(statement), recovery=FAIL_FAST, filename="srt3.cbl")
    assert result.ast is not None, result.errors
    index = ProgramLayoutIndex.build(result.ast)
    report = BoundaryInventoryAnalyzer().analyze(result.ast, index)
    assert report.boundaries == []
    assert len(report.unresolved) == len(expected)
    for prefix, note in zip(expected, report.unresolved, strict=True):
        assert note.startswith(prefix)
        assert "not modelled as a boundary" in note
    bundle = ProgramFixtureGenerator().generate(result.ast, index, report, seed=1)
    assert len(bundle.unresolved) == len(expected)


# Issue #505: a SQL host variable, ACCEPT target, READ record or WRITE
# record that did not resolve went only into the report-level ``unresolved``,
# never the boundary's own, so ``gen-fixtures`` coverage counted the boundary
# resolved although it got no fixture.  A host-variable array (OCCURS) never
# resolves at all and now says so explicitly.


def _program_3(statements: str) -> str:
    return program(
        program_id="F2",
        working_storage=(
            "           EXEC SQL INCLUDE SQLCA END-EXEC.\n"
            "       01  WS-TAB.\n"
            "           05 TB-NO   PIC X(6) OCCURS 5 TIMES.\n"
            "       01  I          PIC 9.\n"
            "       01  WS-OK      PIC X(6).\n"
        ),
        procedure="       MAIN-PARA.\n" + statements + "           GOBACK.\n",
    )


def _bundle_2(statements: str):
    result = parse(_program_3(statements), recovery=FAIL_FAST, filename="f2.cbl")
    assert result.ast is not None, result.errors
    index = ProgramLayoutIndex.build(result.ast)
    report = BoundaryInventoryAnalyzer().analyze(result.ast, index)
    bundle = ProgramFixtureGenerator().generate(result.ast, index, report, seed=1)
    return result.ast, bundle


def test_unresolved_host_variables_are_unresolved_boundaries_issue_505() -> None:
    _, bundle = _bundle_2(
        "           EXEC SQL SELECT NO INTO :NOPE FROM T END-EXEC\n"
        "           EXEC SQL SELECT NO INTO :TB-NO FROM T END-EXEC\n"
        "           DISPLAY TB-NO(1)\n"
    )
    assert bundle.scenarios[0].fixtures == []
    assert bundle.coverage.resolved_boundaries == 0
    assert bundle.coverage.unresolved_boundaries == 2
    assert any("host-variable array" in note for note in bundle.unresolved)
    # Each gap is listed once, not once from the report and again from
    # the boundary.
    assert len(bundle.unresolved) == len(set(bundle.unresolved))


def test_accept_into_a_table_element_is_unresolved_issue_505() -> None:
    ast, bundle = _bundle_2("           ACCEPT TB-NO(I)\n")
    assert bundle.coverage.unresolved_boundaries == 1
    report = BoundaryInventoryAnalyzer().analyze(ast, ProgramLayoutIndex.build(ast))
    (boundary,) = report.boundaries
    assert boundary.unresolved and "OCCURS" in boundary.unresolved[0]


def test_resolved_host_variable_still_counts_resolved_issue_505() -> None:
    _, bundle = _bundle_2("           EXEC SQL SELECT NO INTO :WS-OK FROM T END-EXEC\n")
    assert bundle.coverage.resolved_boundaries == 1
    assert bundle.coverage.unresolved_boundaries == 0
    assert len(bundle.scenarios[0].fixtures) == 1
