"""Boundary inventory: READ INTO, SIZE ERROR, status fields and non-literal operands."""

from __future__ import annotations

from lucille.cobol.analysis.boundary_inventory import (
    BoundaryInventoryAnalyzer,
)
from lucille.cobol.analysis.constraints import ConstraintExtractor
from lucille.cobol.analysis.program_flow import ProgramFlowAnalyzer
from lucille.cobol.generators import ProgramFixtureGenerator, ProgramLayoutIndex
from lucille.cobol.generators.scenarios import ScenarioPlanner
from tests.cobol._builders import FAIL_FAST, parse
from tests.cobol.unit.analysis.boundary_inventory._helpers import (
    _analyze_2,
)

_READ_INTO_REDEFINES = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. T254.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT IN-FILE ASSIGN TO INFILE.
       DATA DIVISION.
       FILE SECTION.
       FD  IN-FILE.
       01  IN-REC           PIC X(8).
       WORKING-STORAGE SECTION.
       01  WS-HDR.
           05  WS-HDR-TYPE  PIC X.
           05  WS-HDR-DATE  PIC 9(7).
       01  WS-DTL REDEFINES WS-HDR.
           05  WS-DTL-TYPE  PIC X.
           05  WS-DTL-AMT   PIC 9(5)V99.
       PROCEDURE DIVISION.
           OPEN INPUT IN-FILE
           READ IN-FILE INTO WS-DTL
           IF WS-DTL-AMT > 100 DISPLAY 'BIG' END-IF
           CLOSE IN-FILE
           GOBACK.
"""


class TestReadIntoRedefiningRecordIssue254:
    def _bundle(self):  # type: ignore[no-untyped-def]
        result = parse(_READ_INTO_REDEFINES, recovery=FAIL_FAST, filename="t254.cbl")
        assert result.ast is not None and result.errors == [], result.errors
        index = ProgramLayoutIndex.build(result.ast)
        report = BoundaryInventoryAnalyzer().analyze(result.ast, index)
        return ProgramFixtureGenerator().generate_with_scenarios(
            result.ast, index, report, mode="all", seed=1
        )

    def test_read_gets_a_fixture_with_the_redefining_fields(self) -> None:
        bundle = self._bundle()
        assert not any("no generatable fields" in u for u in bundle.unresolved)
        assert bundle.scenarios
        for scenario in bundle.scenarios:
            reads = [
                f
                for f in scenario.fixtures
                if (f.ref.category, f.ref.key) == ("READ", "IN-FILE")
            ]
            assert reads, scenario.name
            layout = [spec.qualified_name for spec in reads[0].layout]
            assert layout == ["WS-DTL.WS-DTL-TYPE", "WS-DTL.WS-DTL-AMT"], layout
            assert all(
                set(row) == {"WS-DTL-TYPE", "WS-DTL-AMT"} for row in reads[0].sequence
            )

    def test_branch_scenarios_are_verified(self) -> None:
        bundle = self._bundle()
        branch = [s for s in bundle.scenarios if "IF@" in s.name]
        assert branch
        for scenario in branch:
            assert scenario.verification["status"] == "verified", (
                scenario.name,
                scenario.verification,
            )


def _ast_4(source: str, filename: str = "audit.cbl"):
    result = parse(source, recovery=FAIL_FAST, filename=filename)
    assert result.ast is not None, result.errors
    return result.ast


def _boundaries(source: str):
    ast = _ast_4(source)
    index = ProgramLayoutIndex.build(ast)
    return ast, index, BoundaryInventoryAnalyzer().analyze(ast, index)


class TestA5SizeErrorBodiesAreWalked:
    """A-A5: on_size_error (and the other missing NOT-variant clause
    bodies) are walked by boundary inventory and constraint extraction."""

    def test_call_inside_on_size_error_is_a_boundary(self):
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SIZECALL.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-A PIC 9(3).
       01  WS-B PIC 9(3).
       PROCEDURE DIVISION.
       MAIN-PARA.
           ADD WS-A TO WS-B
               ON SIZE ERROR CALL 'ERRLOG'
           END-ADD
           STOP RUN.
"""
        _, _, report = _boundaries(source)
        calls = [b for b in report.boundaries if b.ref.category == "CALL"]
        assert [b.ref.key for b in calls] == ["ERRLOG"]

    def test_branch_inside_on_size_error_is_extracted(self):
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SIZEBRANCH.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-X PIC X.
       01  WS-A PIC 9(3).
       PROCEDURE DIVISION.
       MAIN-PARA.
           ACCEPT WS-X
           ADD 1 TO WS-A
               ON SIZE ERROR
                   IF WS-X = 'E'
                       DISPLAY 'ERR'
                   END-IF
           END-ADD
           STOP RUN.
"""
        ast, index, report = _boundaries(source)
        creport = ConstraintExtractor().extract(ast, index, report)
        assert any(
            c.field.spec.name == "WS-X"
            for branch in creport.branches
            for arm in branch.arms.values()
            for c in arm
        )


class TestA7OpenBoundariesCarryStatusField:
    """A-A7: OPEN (and CLOSE) boundaries resolve the declared FILE STATUS
    field, so the planner's OPEN error-status family can fire."""

    SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. OPENSTAT.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT F1 ASSIGN TO 'F1.DAT'
               FILE STATUS IS WS-FS.
       DATA DIVISION.
       FILE SECTION.
       FD  F1.
       01  F1-REC PIC X(10).
       WORKING-STORAGE SECTION.
       01  WS-FS PIC XX.
       PROCEDURE DIVISION.
       MAIN-PARA.
           OPEN INPUT F1
           READ F1
               AT END DISPLAY 'EOF'
           END-READ
           CLOSE F1
           STOP RUN.
"""

    def test_open_and_close_boundaries_have_the_status_field(self):
        _, _, report = _boundaries(self.SOURCE)
        by_category = {b.ref.category: b for b in report.boundaries}
        assert by_category["OPEN"].status_field == "WS-FS"
        assert by_category["CLOSE"].status_field == "WS-FS"

    def test_scenario_planner_emits_the_open_error_status_family(self):
        ast, index, report = _boundaries(self.SOURCE)
        creport = ConstraintExtractor().extract(ast, index, report)
        flow = ProgramFlowAnalyzer().analyze(ast)
        plan = ScenarioPlanner().plan(creport, flow, report, mode="all")
        open_error = [
            s for s in plan.scenarios if s.name == "error status: OPEN F1 not found"
        ]
        assert open_error, [s.name for s in plan.scenarios]
        # Keyed to the OPEN statement's line: it fails that statement only.
        assert open_error[0].status_overrides == {"OPEN:F1@16": "35"}


class TestB2ExecKeysAreOrderIndependentPrefixes:
    """A-B2: SQL/CICS/DLI keys are computed against every OTHER site's FULL
    normalized text, so they are order-independent and prefix-unique."""

    def test_two_selects_from_the_same_table_get_distinct_keys(self):
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SQLKEYS.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-A PIC X(5).
       01 WS-B PIC X(5).
       PROCEDURE DIVISION.
       MAIN-PARA.
           EXEC SQL SELECT A INTO :WS-A FROM T END-EXEC.
           EXEC SQL SELECT B INTO :WS-B FROM T END-EXEC.
           STOP RUN.
"""
        _, _, report = _boundaries(source)
        keys = [b.ref.key for b in report.boundaries if b.ref.category == "SQL"]
        assert sorted(keys) == ["SELECT A", "SELECT B"]
        # The first site must not have kept a bare "SELECT" key (a prefix of
        # its sibling's text) just because it was assigned first.
        assert "SELECT" not in keys

    def test_keys_do_not_depend_on_site_order(self):
        template = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SQLORDER.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-A PIC X(5).
       01 WS-B PIC X(5).
       PROCEDURE DIVISION.
       MAIN-PARA.
{stmts}           STOP RUN.
"""
        first = "           EXEC SQL SELECT A INTO :WS-A FROM T END-EXEC.\n"
        second = "           EXEC SQL SELECT B INTO :WS-B FROM T END-EXEC.\n"

        def keys(stmts: str) -> set[str]:
            _, _, report = _boundaries(template.format(stmts=stmts))
            return {b.ref.key for b in report.boundaries if b.ref.category == "SQL"}

        assert keys(first + second) == keys(second + first)


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def _ast_5(source: str):
    result = parse(source, recovery=FAIL_FAST, filename="audit.cbl")
    assert result.ast is not None, result.errors
    return result.ast


def _constraints(source: str):
    ast = _ast_5(source)
    index = ProgramLayoutIndex.build(ast)
    boundaries = BoundaryInventoryAnalyzer().analyze(ast, index)
    return ConstraintExtractor().extract(ast, index, boundaries)


_DATA_HEADER = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. AUDIT.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
"""


# ---------------------------------------------------------------------------
# H1 -- a non-literal comparison operand is not a value
# ---------------------------------------------------------------------------


class TestH1NonLiteralOperand:
    """`IF WS-IN = WS-E (IDX)` used to become `WS-IN eq 'WS-E ( IDX )'`.

    The layout index cannot resolve a subscripted operand, so the extractor
    fell through to its "right side is a literal" branch and used the
    operand's own source text as the compared-against value. Nothing landed
    in `unsupported`, the arm was counted as targeted, and the negated arm
    was trivially satisfied by any generated value -- so a scenario that
    never reaches its branch was stamped verified.
    """

    SOURCE = (
        _DATA_HEADER
        + """\
       01  WS-IN     PIC 9(4).
       01  WS-TAB.
           05 WS-E OCCURS 3 TIMES PIC 9(4).
       01  IDX       PIC 9(1) VALUE 1.
       PROCEDURE DIVISION.
       MAIN.
           ACCEPT WS-IN
           IF WS-IN = WS-E (IDX)
               DISPLAY "B"
           END-IF
           STOP RUN.
"""
    )

    def test_subscripted_operand_yields_no_constraint(self):
        report = _constraints(self.SOURCE)
        for branch in report.branches:
            for constraints in branch.arms.values():
                for constraint in constraints:
                    assert "WS-E" not in constraint.values[0], (
                        "the operand's source text was used as a literal value"
                    )

    def test_the_gap_is_reported_rather_than_fabricated(self):
        report = _constraints(self.SOURCE)
        assert any("non-literal operand" in reason for reason in report.unsupported), (
            report.unsupported
        )

    def test_a_real_literal_still_builds_a_constraint(self):
        """The guard is a whitelist, so the forms that must keep working are
        pinned here: quoted, integer, decimal, and a negative (whose sign
        reaches the extractor as its own token, `- 45`, and is stored
        reattached as `-45` -- the 2026-09-09 review found the spaced form
        made the solver drop the constraint)."""
        for literal, expected in [
            ('"AB"', "AB"),
            ("'AB'", "AB"),
            ("123", "123"),
            ("-45", "-45"),
            ("1.5", "1.5"),
        ]:
            source = (
                _DATA_HEADER
                + f"""\
       01  WS-T PIC X(6).
       PROCEDURE DIVISION.
       MAIN.
           ACCEPT WS-T
           IF WS-T = {literal}
               DISPLAY "x"
           END-IF
           STOP RUN.
"""
            )
            report = _constraints(source)
            values = [
                constraint.values[0]
                for branch in report.branches
                for constraints in branch.arms.values()
                for constraint in constraints
            ]
            assert expected in values, f"{literal} produced {values}"

    def test_evaluate_when_naming_a_data_item_is_not_a_literal(self):
        """The lexer unquotes a selector before it reaches the extractor, so
        `WHEN "AB"` and `WHEN WS-OTHER` arrive identical. Whether the value
        names a real data item is the only discriminator left."""
        source = (
            _DATA_HEADER
            + """\
       01  WS-CODE  PIC X(3).
       01  WS-OTHER PIC X(3) VALUE 'ZZZ'.
       PROCEDURE DIVISION.
       MAIN.
           ACCEPT WS-CODE
           ACCEPT WS-OTHER
           EVALUATE WS-CODE
               WHEN "AB"     DISPLAY "1"
               WHEN WS-OTHER DISPLAY "2"
           END-EVALUATE
           STOP RUN.
"""
        )
        # WS-OTHER is ACCEPTed, so its value is only known at run time (a
        # never-changed VALUE item is folded to its VALUE since 2026-11-02).
        report = _constraints(source)
        values = [
            constraint.values[0]
            for branch in report.branches
            for constraints in branch.arms.values()
            for constraint in constraints
        ]
        assert "AB" in values, "a genuine literal selector must still work"
        assert "WS-OTHER" not in values
        assert any("names a data item" in r for r in report.unsupported)

    def test_search_when_string_literal_survives_unquoting(self):
        """SEARCH WHEN / EVALUATE TRUE text is already unquoted, so the
        strict whitelist cannot apply there without rejecting every string
        literal. A bare word stays admissible; a subscript does not."""
        source = (
            _DATA_HEADER
            + """\
       01  F1-STATUS PIC X.
       PROCEDURE DIVISION.
       MAIN.
           ACCEPT F1-STATUS
           EVALUATE TRUE
               WHEN F1-STATUS = 'Z'
                   DISPLAY 'B'
           END-EVALUATE
           STOP RUN.
"""
        )
        report = _constraints(source)
        values = [
            constraint.values[0]
            for branch in report.branches
            for constraints in branch.arms.values()
            for constraint in constraints
        ]
        assert "Z" in values


# ---------------------------------------------------------------------------
# M2 -- branch-level gaps reach the documented report-level list
# ---------------------------------------------------------------------------


def test_m2_branch_gaps_roll_up_into_report_unsupported():
    """`ConstraintReport.unsupported` is documented as the place gaps are
    never silently dropped, but branch-level gaps used to live only on the
    branch, so a caller following the documented API saw a clean list for a
    program with unmodelled branches."""
    report = _constraints(
        _DATA_HEADER
        + """\
       01  WS-IN     PIC 9(4).
       01  WS-LIMIT  PIC 9(4) VALUE 100.
       PROCEDURE DIVISION.
       MAIN.
           ACCEPT WS-IN
           ACCEPT WS-LIMIT
           IF WS-IN = WS-LIMIT
               DISPLAY "A"
           END-IF
           STOP RUN.
"""
    )
    branch_gaps = [gap for branch in report.branches for gap in branch.unsupported]
    assert branch_gaps, "expected the two-resolved-fields gap"
    for gap in branch_gaps:
        assert gap in report.unsupported

    # Rolled up, not moved: a caller that wants to know which decision point
    # a gap belongs to still needs it on the branch.
    assert all(branch.unsupported for branch in report.branches)


def test_m2_a_clean_program_still_reports_nothing():
    """The rollup must not invent gaps -- a program with no unmodelled
    branch keeps an empty list."""
    report = _constraints(
        _DATA_HEADER
        + """\
       01  WS-IN  PIC 9(4).
       PROCEDURE DIVISION.
       MAIN.
           ACCEPT WS-IN
           IF WS-IN = 5
               DISPLAY "A"
           END-IF
           STOP RUN.
"""
    )
    assert report.unsupported == []


_HEADER = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. HUNT.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT IN-F ASSIGN TO INDD
               FILE STATUS IS WS-FS.
       DATA DIVISION.
       FILE SECTION.
       FD  IN-F.
       01  IN-REC.
           05  IN-TYPE        PIC X.
               88  TYPE-RETAIL  VALUE "R".
               88  TYPE-CORP    VALUE "C".
           05  IN-AGE         PIC 9(3).
           05  IN-STAT        PIC XX.
       WORKING-STORAGE SECTION.
       01  WS-FS              PIC XX.
       01  WS-EOF             PIC X VALUE "N".
           88  END-OF-FILE    VALUE "Y".
       01  WS-OUT             PIC X(10).
       PROCEDURE DIVISION.
"""


COMPOUND = (
    _HEADER
    + """\
       MAIN-PARA.
           OPEN INPUT IN-F
           READ IN-F
           EVALUATE TRUE
               WHEN TYPE-RETAIL AND IN-AGE < 18
                   MOVE "MINOR" TO WS-OUT
               WHEN TYPE-RETAIL
                   MOVE "RETAIL" TO WS-OUT
               WHEN TYPE-CORP OR IN-AGE > 900
                   MOVE "CORP" TO WS-OUT
               WHEN OTHER
                   MOVE "OTHER" TO WS-OUT
           END-EVALUATE
           EVALUATE IN-AGE
               WHEN 0 THRU 17
                   MOVE "YOUNG" TO WS-OUT
               WHEN 18 THRU 64
                   MOVE "ADULT" TO WS-OUT
               WHEN OTHER
                   MOVE "SENIOR" TO WS-OUT
           END-EVALUATE
           CLOSE IN-F
           STOP RUN.
"""
)


PRIMING = (
    _HEADER
    + """\
       MAIN-PARA.
           OPEN INPUT IN-F
           PERFORM 1000-PRIME
           PERFORM 2000-LOOP UNTIL END-OF-FILE
           CLOSE IN-F
           STOP RUN.
       1000-PRIME.
           READ IN-F
           EVALUATE IN-STAT
               WHEN "OK"
                   CONTINUE
               WHEN "GB"
                   SET END-OF-FILE TO TRUE
           END-EVALUATE.
       2000-LOOP.
           IF IN-AGE > 50
               MOVE "OLD" TO WS-OUT
           END-IF
           READ IN-F
               AT END SET END-OF-FILE TO TRUE
           END-READ.
"""
)


def _scenarios(source: str, seed: int = 1):
    ast, index, report = _analyze_2(source)
    return ProgramFixtureGenerator().generate_with_scenarios(
        ast, index, report, mode="branches", seed=seed
    )


def test_compound_when_is_modeled_and_negated_by_later_arms():
    ast, index, report = _analyze_2(COMPOUND)
    first = next(b for b in ConstraintExtractor().extract(ast, index, report).branches)
    assert sorted((c.field.spec.name, c.op) for c in first.arms["WHEN_1"]) == [
        ("IN-AGE", "lt"),
        ("IN-TYPE", "in_set"),
    ]
    # NOT (RETAIL AND AGE < 18) for a retail row is AGE >= 18.
    assert ("IN-AGE", "ge", ("18",)) in [
        (c.field.spec.name, c.op, c.values) for c in first.arms["WHEN_2"]
    ]
    # The OR arm is one variant per leg.
    assert {"WHEN_3#1", "WHEN_3#2"} <= set(first.arms)


def test_a_loop_ending_arm_is_never_merged():
    ast, index, report = _analyze_2(PRIMING)
    branches = ConstraintExtractor().extract(ast, index, report).branches
    prime = next(b for b in branches if b.parent_proc == "1000-PRIME")
    assert prime.ending_arms == frozenset({"WHEN_2"})
    bundle = _scenarios(PRIMING)
    (ending,) = [s for s in bundle.scenarios if "WHEN GB" in s.name]
    assert "+" not in ending.name, ending.name
    assert any("2000-LOOP: IF@" in s.name for s in bundle.scenarios)


_PROGRAM_HEAD = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. REVIEW.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT IN-FILE ASSIGN TO 'IN' FILE STATUS IS WS-FS.
       DATA DIVISION.
       FILE SECTION.
       FD  IN-FILE.
       01  IN-REC.
           05 IN-CODE     PIC X(3).
           05 IN-NUM      PIC S9(3).
           05 IN-SN       PIC S9(2).
              88 CV-NEG   VALUE -9 THRU -1.
           05 IN-X1       PIC X.
       WORKING-STORAGE SECTION.
       01  WS-FS          PIC XX.
       01  WS-GRP.
           05 WS-A        PIC 9(3).
           05 WS-B        PIC X(3).
       01  WS-GRP2.
           05 WS-C        PIC 9(3).
           05 WS-D        PIC X(3).
       01  WS-J           PIC X(3) JUSTIFIED RIGHT.
       01  WS-R           PIC X(3).
       01  WS-RR REDEFINES WS-R PIC 9(3).
       01  WS-G           PIC X(3).
       01  WS-EOF         PIC X VALUE 'N'.
       PROCEDURE DIVISION.
       MAIN.
"""


def _parse_3(procedure: str):
    result = parse(_PROGRAM_HEAD + procedure, recovery=FAIL_FAST, filename="review.cbl")
    assert result.ast is not None, result.errors
    return result.ast


class TestFinding11ConditionReadsCallArgument:
    def test_argument_read_only_in_a_condition_is_in(self):
        ast = _parse_3(
            "           CALL 'SUB5' USING WS-G\n"
            "           IF WS-G = 'Y'\n"
            "              DISPLAY 'Y'\n"
            "           END-IF\n"
            "           CALL 'SUB6' USING WS-D\n"
            "           PERFORM UNTIL WS-D = 'Q'\n"
            "              MOVE 'Q' TO WS-D\n"
            "           END-PERFORM\n"
            "           CALL 'SUB7' USING WS-C\n"
            "           EVALUATE WS-C\n"
            "              WHEN 1 DISPLAY 'ONE'\n"
            "           END-EVALUATE\n"
            "           STOP RUN.\n"
        )
        index = ProgramLayoutIndex.build(ast)
        report = BoundaryInventoryAnalyzer().analyze(ast, index)
        by_key = {b.ref.key: b for b in report.boundaries if b.ref.category == "CALL"}
        for key in ("SUB5", "SUB6", "SUB7"):
            (arg,) = by_key[key].call_args
            assert (arg.direction, arg.provenance) == ("IN", "caller-dataflow"), key
