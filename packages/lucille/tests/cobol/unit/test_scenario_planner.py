"""Unit tests for ScenarioPlanner (lucille.cobol.generators.scenarios).

A program with one IF yields >= 2 scenarios whose witnesses differ on the
conditioned field; two disjoint-field IFs merge into one scenario; an
unsatisfiable arm lands in ScenarioCoverage.missed with a reason; the fixed
families (`mode="all"`) add empty-input / error-status / boundary-values
scenarios; coverage accounting is exact (targeted + merged + missed == total).
"""

from __future__ import annotations

from lucille.cobol.analysis.boundary_inventory import BoundaryInventoryAnalyzer
from lucille.cobol.analysis.constraints import ConstraintExtractor
from lucille.cobol.analysis.program_flow import ProgramFlowAnalyzer
from lucille.cobol.generators import ProgramLayoutIndex
from lucille.cobol.generators.scenarios import ScenarioPlanner
from tests.cobol._builders import FAIL_FAST, parse

_HEADER = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SCENTEST.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT F1 ASSIGN TO 'F1.DAT'.
       DATA DIVISION.
       FILE SECTION.
       FD  F1.
       01  F1-REC.
           05  F1-QTY          PIC 9(3).
           05  F1-CODE         PIC 9(2).
           05  F1-STATUS       PIC X.
       WORKING-STORAGE SECTION.
       01  WS-EOF              PIC X VALUE 'N'.
       PROCEDURE DIVISION.
       MAIN-PARA.
           READ F1
               AT END MOVE 'Y' TO WS-EOF
           END-READ
"""


def _plan(procedure_body: str, mode: str = "branches"):
    source = _HEADER + procedure_body
    result = parse(source, recovery=FAIL_FAST, filename="t.cbl")
    assert result.ast is not None, result.errors
    assert result.errors == []
    index = ProgramLayoutIndex.build(result.ast)
    boundary_report = BoundaryInventoryAnalyzer().analyze(result.ast, index)
    constraint_report = ConstraintExtractor().extract(
        result.ast, index, boundary_report
    )
    flow_report = ProgramFlowAnalyzer().analyze(result.ast)
    plan = ScenarioPlanner().plan(
        constraint_report, flow_report, boundary_report, mode=mode
    )
    return plan, constraint_report, boundary_report


class TestSingleIf:
    def test_then_and_else_are_both_targeted_with_differing_witnesses(self):
        plan, _, _ = _plan(
            "           IF F1-QTY > 100\n"
            "               DISPLAY 'HIGH'\n"
            "           END-IF.\n"
        )
        # The two arms, then each again at the edge of `> 100`.
        assert [s.name for s in plan.scenarios][2:] == [
            "MAIN-PARA: IF@21 ELSE at F1-QTY = 100",
            "MAIN-PARA: IF@21 THEN at F1-QTY = 101",
        ]
        assert [s.witnesses["F1-REC.F1-QTY"] for s in plan.scenarios[2:]] == [
            "100",
            "101",
        ]
        witnesses = [s.witnesses["F1-REC.F1-QTY"] for s in plan.scenarios[:2]]
        assert float(witnesses[0]) != float(witnesses[1])
        assert plan.coverage.total_arms == 2
        assert plan.coverage.targeted == 2
        assert plan.coverage.merged == 0
        assert plan.coverage.missed == 0

    def test_coverage_accounting_is_exact(self):
        plan, _, _ = _plan(
            "           IF F1-QTY > 100\n"
            "               DISPLAY 'HIGH'\n"
            "           END-IF.\n"
        )
        c = plan.coverage
        assert c.targeted + c.merged + c.missed == c.total_arms
        assert len(c.details) == c.total_arms


class TestMerging:
    def test_disjoint_field_arms_merge_into_one_scenario(self):
        plan, _, _ = _plan(
            "           IF F1-QTY > 100\n"
            "               DISPLAY 'HIGH'\n"
            "           END-IF\n"
            "           IF F1-CODE = 5\n"
            "               DISPLAY 'FIVE'\n"
            "           END-IF.\n"
        )
        # Four arms total (THEN/ELSE x2); THEN(qty)+THEN(code) touch disjoint
        # fields and should merge, same for the two ELSE arms.
        assert plan.coverage.total_arms == 4
        assert plan.coverage.merged >= 1
        merged_outcomes = [d for d in plan.coverage.details if d.status == "merged"]
        assert merged_outcomes
        target_name = merged_outcomes[0].merged_into
        target = next(s for s in plan.scenarios if s.name == target_name)
        assert "F1-REC.F1-QTY" in target.witnesses
        assert "F1-REC.F1-CODE" in target.witnesses
        assert len(target.arm_keys) == 2


class TestUnsatisfiable:
    def test_contradictory_conjunction_is_missed(self):
        plan, _, _ = _plan(
            "           IF F1-QTY = 5 AND F1-QTY = 6\n"
            "               DISPLAY 'IMPOSSIBLE'\n"
            "           END-IF.\n"
        )
        then_outcome = next(
            d for d in plan.coverage.details if d.arm_key.endswith("/THEN")
        )
        assert then_outcome.status == "missed"
        assert "unsatisfiable" in then_outcome.reason


class TestFixedFamilies:
    def test_all_mode_adds_empty_input_scenario(self):
        plan, _, _ = _plan(
            "           IF F1-QTY > 100\n"
            "               DISPLAY 'HIGH'\n"
            "           END-IF.\n",
            mode="all",
        )
        names = {s.name for s in plan.scenarios}
        assert "empty input" in names
        empty = next(s for s in plan.scenarios if s.name == "empty input")
        assert any(sc.length == 0 for sc in empty.sequence_constraints)

    def test_all_mode_adds_error_status_for_declared_invalid_key_handler(self):
        plan, _, _ = _plan(
            "           READ F1\n"
            "               INVALID KEY DISPLAY 'BAD'\n"
            "           END-READ.\n",
            mode="all",
        )
        error_scenarios = [s for s in plan.scenarios if "INVALID KEY" in s.name]
        assert error_scenarios
        assert error_scenarios[0].status_overrides

    def test_all_mode_adds_boundary_value_scenarios_for_touched_numeric_fields(self):
        plan, _, _ = _plan(
            "           IF F1-QTY > 100\n"
            "               DISPLAY 'HIGH'\n"
            "           END-IF.\n",
            mode="all",
        )
        names = {s.name for s in plan.scenarios}
        assert "boundary values: minimum" in names
        assert "boundary values: maximum" in names
        minimum = next(
            s for s in plan.scenarios if s.name == "boundary values: minimum"
        )
        assert float(minimum.witnesses["F1-REC.F1-QTY"]) == 0

    def test_branches_mode_does_not_add_fixed_families(self):
        plan, _, _ = _plan(
            "           IF F1-QTY > 100\n"
            "               DISPLAY 'HIGH'\n"
            "           END-IF.\n",
            mode="branches",
        )
        names = {s.name for s in plan.scenarios}
        assert "empty input" not in names
        assert not any(n.startswith("boundary values") for n in names)


class TestScenarioNamesAreUnique:
    """#267: distinct branch scenarios used to share one name -- the name
    was only ``"<proc>: <arm label>"``, so two IFs in a paragraph (or two
    OR-disjuncts of one IF) all read ``"MAIN-PARA: THEN"``."""

    _TWOIF = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. TWOIF.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-A PIC X.
       01 WS-B PIC X.
       PROCEDURE DIVISION.
       MAIN-PARA.
           ACCEPT WS-A.
           ACCEPT WS-B.
           IF WS-A = 'Y' OR WS-A = 'Z'
               DISPLAY 'A'
           END-IF.
           IF WS-B = 'Y'
               DISPLAY 'B'
           END-IF.
           STOP RUN.
"""

    @staticmethod
    def _plan_source(source: str, filename: str, mode: str):
        result = parse(source, recovery=FAIL_FAST, filename=filename)
        if result.ast is None:
            return None
        index = ProgramLayoutIndex.build(result.ast)
        boundary_report = BoundaryInventoryAnalyzer().analyze(result.ast, index)
        constraint_report = ConstraintExtractor().extract(
            result.ast, index, boundary_report
        )
        flow_report = ProgramFlowAnalyzer().analyze(result.ast)
        return ScenarioPlanner().plan(
            constraint_report, flow_report, boundary_report, mode=mode
        )

    def test_two_ifs_and_or_disjuncts_get_distinct_names(self):
        plan = self._plan_source(self._TWOIF, "TWOIF.cbl", "branches")
        assert plan is not None
        names = [s.name for s in plan.scenarios]
        assert len(names) == 3
        assert len(set(names)) == len(names), names
        assert "MAIN-PARA: IF@11 THEN [WS-A = 'Z']" in names
        # A merged scenario is named for every arm it targets.
        assert "MAIN-PARA: IF@11 THEN [WS-A = 'Y'] + IF@14 THEN" in names
        assert "MAIN-PARA: IF@11 ELSE + IF@14 ELSE" in names
        # merged_into follows the final (rebuilt) name.
        for detail in plan.coverage.details:
            if detail.status == "merged":
                assert detail.merged_into in names

    def test_names_unique_over_every_sample_program(self):
        from pathlib import Path

        samples = Path(__file__).parent.parent / "samples"
        paths = sorted(samples.glob("*.cbl")) + sorted(
            (samples / "enterprise").glob("*.cbl")
        )
        assert len(paths) > 20
        planned = 0
        for path in paths:
            source = path.read_text(encoding="utf-8", errors="replace")
            for mode in ("branches", "all"):
                plan = self._plan_source(source, str(path), mode)
                if plan is None:  # a sample the parser cannot read at all
                    continue
                names = [s.name for s in plan.scenarios]
                planned += len(names)
                assert len(set(names)) == len(names), (path.name, mode, names)
                targets = {s.name for s in plan.scenarios}
                for detail in plan.coverage.details:
                    if detail.status == "merged":
                        assert detail.merged_into in targets, (path.name, detail)
        assert planned > 0
