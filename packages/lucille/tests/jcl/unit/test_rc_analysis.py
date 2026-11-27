"""Return-code analysis: which steps run after an abend or a condition code."""

import json
import time

import pytest

from lucille.jcl import ConstantComparison, parse_jcl, validate_jcl
from lucille.jcl.cli import main
from lucille.jcl.condition_parser import NOT_RUN, parse_condition
from lucille.jcl.rc_analysis import (
    _collect_optional_steps,
    _evaluate_over_domain,
    _tests_run_or_abend,
    compute_feasible_paths,
)

_NINE = "ABCDEFGHI"

# ---------------------------------------------------------------------------
# #65 item 3: RC analysis must bound the search, not just the step count
# ---------------------------------------------------------------------------


def _wide_or_job(k: int) -> str:
    src = "//J JOB 1\n" + "".join(f"//S{i} EXEC PGM=A\n" for i in range(1, k + 1))
    groups = [f"(S{i}.RC>4|S{i}.RC<8|S{i}.RC=6)" for i in range(1, k + 1)]
    src += "// IF " + " &\n//    ".join(groups) + " |\n//    ABEND THEN\n"
    return src + "//T EXEC PGM=B\n// ENDIF\n"


@pytest.mark.unit
class TestRcSearchBoundIssue65:
    def test_huge_search_is_not_analysed_and_fast(self):
        job = parse_jcl(_wide_or_job(8))
        start = time.perf_counter()
        report = compute_feasible_paths(job)
        # Generous bound: the unbounded search took hours at k=8.
        assert time.perf_counter() - start < 10
        assert report.unreachable_steps == []
        assert report.always_skipped == []
        assert report.contradictory_conditions == []
        assert len(report.unanalysed_conditions) == 1
        condition, reason = report.unanalysed_conditions[0]
        assert condition == job.steps[-1].condition
        assert "combinations" in reason

    def test_small_search_still_analysed(self):
        report = compute_feasible_paths(parse_jcl(_wide_or_job(2)))
        assert report.unanalysed_conditions == []
        assert report.unreachable_steps == []

    def test_more_than_eight_named_steps_still_exact(self):
        # The old 8-step cap dropped ASTEP; with the search bounded by its
        # size instead, a contradiction over nine named steps is still found.
        src = "//J JOB (A)\n" + "".join(f"//{c}STEP EXEC PGM=X\n" for c in _NINE)
        cond = " &\n//    ".join(f"{c}STEP.RC=0" for c in _NINE)
        src += f"// IF {cond} &\n//    ASTEP.RC=4 THEN\n//T EXEC PGM=Y\n// ENDIF\n"
        report = compute_feasible_paths(parse_jcl(src))
        assert report.unreachable_steps == ["T"]
        assert report.unanalysed_conditions == []

    def test_unanalysed_does_not_make_report_non_empty(self):
        report = compute_feasible_paths(parse_jcl(_wide_or_job(8)))
        assert report.is_empty()

    def test_cli_paths_reports_unanalysed(self, tmp_path, capsys):
        path = tmp_path / "wide.jcl"
        path.write_text(_wide_or_job(8))
        assert main([str(path), "paths"]) == 0
        out = capsys.readouterr().out
        assert "(no feasibility issues found)" in out
        assert "Not analysed:" in out
        assert main([str(path), "paths", "--json"]) == 0
        data = json.loads(capsys.readouterr().out)
        assert len(data["unanalysed_conditions"]) == 1
        assert data["unreachable_steps"] == []

    def test_cli_paths_unanalysed_after_findings(self, tmp_path, capsys):
        src = _wide_or_job(8) + "// IF S1.RC GT 4095 THEN\n//X EXEC PGM=B\n// ENDIF\n"
        path = tmp_path / "wide.jcl"
        path.write_text(src)
        assert main([str(path), "paths"]) == 0
        out = capsys.readouterr().out
        assert "Unreachable steps:" in out
        assert out.index("Unreachable steps:") < out.index("Not analysed:")


# ---------------------------------------------------------------------------
# rc_analysis: RC domain
# ---------------------------------------------------------------------------


@pytest.mark.unit
class TestRcDomain:
    def test_range_between_default_values_is_reachable(self):
        report = compute_feasible_paths(
            parse_jcl(
                "//J JOB 1\n"
                "//S1 EXEC PGM=A\n"
                "// IF (S1.RC GT 4 AND S1.RC LT 8) THEN\n"
                "//S2 EXEC PGM=B\n"
                "// ENDIF\n"
            )
        )
        assert report.unreachable_steps == []

    def test_rc_above_sixteen_is_reachable(self):
        report = compute_feasible_paths(
            parse_jcl(
                "//J JOB 1\n//S1 EXEC PGM=A\n"
                "// IF S1.RC GT 16 THEN\n//S3 EXEC PGM=B\n// ENDIF\n"
            )
        )
        assert report.unreachable_steps == []

    def test_empty_range_still_unreachable(self):
        report = compute_feasible_paths(
            parse_jcl(
                "//J JOB 1\n//S1 EXEC PGM=A\n"
                "// IF (S1.RC GT 5 AND S1.RC LT 6) THEN\n//S2 EXEC PGM=B\n"
                "// ENDIF\n"
            )
        )
        assert report.unreachable_steps == ["S2"]

    def test_above_max_rc_unreachable(self):
        report = compute_feasible_paths(
            parse_jcl(
                "//J JOB 1\n//S1 EXEC PGM=A\n"
                "// IF S1.RC GT 4095 THEN\n//S2 EXEC PGM=B\n// ENDIF\n"
            )
        )
        assert report.unreachable_steps == ["S2"]

    def test_unqualified_rc_range_reachable(self):
        report = compute_feasible_paths(
            parse_jcl(
                "//J JOB 1\n//S1 EXEC PGM=A\n//S2 EXEC PGM=A\n"
                "// IF (RC GT 4 AND RC LT 8) THEN\n//S3 EXEC PGM=B\n// ENDIF\n"
            )
        )
        assert report.unreachable_steps == []

    def test_many_constants_stay_fast(self):
        cond = " AND ".join(f"(S{i}.RC EQ {i * 3 + 1} OR S{i}.ABEND)" for i in range(6))
        ast = parse_condition(cond + " AND S0.RC GT 4095")
        start = time.perf_counter()
        result = _evaluate_over_domain(
            ast, [f"S{i}" for i in range(6)], (0, 4, 8, 12, 16), (False, True)
        )
        # The bug took minutes. About 0.3 s alone, 2 s under coverage, and
        # over 5 s with coverage on a loaded 8-worker run, so the bound
        # leaves room for load and still catches the blow-up.
        assert time.perf_counter() - start < 30
        assert result == (False, True, False)


# ---------------------------------------------------------------------------
# condition_parser / rc_analysis: steps that did not run
# ---------------------------------------------------------------------------


@pytest.mark.unit
class TestNotRun:
    def test_rc_of_step_not_run_is_false(self):
        assert parse_condition("S2.RC GE 0").evaluate({"S2": NOT_RUN}) is False

    def test_abend_of_step_not_run_is_false(self):
        assert parse_condition("S2.ABEND").evaluate({"S2": NOT_RUN}) is False

    def test_run_of_step_not_run_is_false(self):
        ast = parse_condition("S2.RUN")
        assert ast.evaluate({"S2": NOT_RUN}) is False
        assert parse_condition("NOT S2.RUN").evaluate({"S2": NOT_RUN}) is True

    def test_unknown_step_still_none(self):
        assert parse_condition("S2.RC GE 0").evaluate({}) is None
        assert parse_condition("S2.ABEND").evaluate({}) is None

    def test_unqualified_atoms_ignore_steps_not_run(self):
        results = {"S1": (4, False), "S2": NOT_RUN}
        assert parse_condition("RC EQ 4").evaluate(results) is True
        assert parse_condition("ABEND").evaluate(results) is False
        assert parse_condition("RC EQ 0").evaluate({"S2": NOT_RUN}) is None

    def test_else_of_test_on_optional_step_reachable(self):
        report = compute_feasible_paths(
            parse_jcl(
                "//J JOB 1\n"
                "//S1 EXEC PGM=A\n"
                "// IF S1.RC = 0 THEN\n"
                "//S2 EXEC PGM=B\n"
                "// ENDIF\n"
                "// IF S2.RC GE 0 THEN\n"
                "//S3 EXEC PGM=C\n"
                "// ELSE\n"
                "//S4 EXEC PGM=D\n"
                "// ENDIF\n"
            )
        )
        assert report.always_skipped == []
        assert report.unreachable_steps == []


_JOB = "//J JOB (A),'X'\n"

# ---------------------------------------------------------------------------
# 1. IF comparing two constants (a SET symbol substituted into the condition)
# ---------------------------------------------------------------------------

# Zowe SZWESAMP(ZWEKRING) shape: the security product is chosen by SET.
_ZOWE_IF = (
    _JOB + "// SET OPTION=1\n"
    "//IFOPT1 IF (&OPTION EQ 1) THEN\n"
    "//RUNOPT1 EXEC PGM=IKJEFT01\n"
    "//IFOPT1E ENDIF\n"
    "//IFOPT2 IF (&OPTION EQ 2) THEN\n"
    "//RUNOPT2 EXEC PGM=IKJEFT01\n"
    "//IFOPT2E ENDIF\n"
)


@pytest.mark.unit
class TestConstantComparison:
    @pytest.mark.parametrize(
        ("text", "expected"),
        [
            ("(0 EQ 1)", False),
            ("(1 EQ 1)", True),
            ("1 = 1", True),
            ("2 GT 1", True),
            ("2 < 1", False),
            ("3 NE 3", False),
            ("1 LE 1", True),
            ("0 GE 1", False),
        ],
    )
    def test_parses_and_evaluates(self, text: str, expected: bool) -> None:
        ast = parse_condition(text)
        assert isinstance(ast, ConstantComparison)
        assert ast.evaluate({}) is expected

    def test_combines_with_step_tests(self) -> None:
        ast = parse_condition("(1 EQ 1) AND S1.RC = 0")
        assert ast is not None
        assert ast.evaluate({"S1": (0, False)}) is True
        assert ast.evaluate({"S1": (4, False)}) is False

    def test_value_first_rc_comparison_unchanged(self) -> None:
        ast = parse_condition("4 LT RC")
        assert ast is not None and not isinstance(ast, ConstantComparison)

    def test_set_symbol_in_if_validates_clean(self) -> None:
        assert validate_jcl(_ZOWE_IF, level="semantic") == []

    def test_dead_branch_is_unreachable(self) -> None:
        report = compute_feasible_paths(parse_jcl(_ZOWE_IF))
        assert "RUNOPT2" in report.unreachable_steps
        assert "RUNOPT1" not in report.unreachable_steps
        assert not report.unanalysed_conditions


def _job(condition: str) -> str:
    return (
        "//J1  JOB (A),'X'\n"
        "//S0  EXEC PGM=A\n"
        "//S1  EXEC PGM=A\n"
        f"//IF1 IF {condition} THEN\n"
        "//S2  EXEC PGM=B\n"
        "//    ELSE\n"
        "//S3  EXEC PGM=C\n"
        "//    ENDIF\n"
    )


@pytest.mark.unit
class TestNotRunAfterPossibleAbendIssue86:
    @pytest.mark.parametrize("condition", ["NOT S1.RUN", "S1.RUN = FALSE"])
    def test_negated_run_of_later_step_reachable(self, condition):
        report = compute_feasible_paths(parse_jcl(_job(condition)))
        assert report.unreachable_steps == []
        assert report.contradictory_conditions == []
        assert report.always_skipped == []

    def test_run_of_later_step_else_not_always_skipped(self):
        report = compute_feasible_paths(parse_jcl(_job("S1.RUN")))
        assert report.always_skipped == []

    def test_first_step_always_runs(self):
        report = compute_feasible_paths(parse_jcl(_job("NOT S0.RUN")))
        assert report.unreachable_steps == ["S2"]
        report = compute_feasible_paths(parse_jcl(_job("S0.RUN")))
        assert report.always_skipped == ["S3"]

    def test_rc_contradiction_still_flagged(self):
        report = compute_feasible_paths(parse_jcl(_job("(S1.RC EQ 0 AND S1.RC EQ 4)")))
        assert report.unreachable_steps == ["S2"]

    def test_tautology_on_later_step_no_longer_skips_else(self):
        # S1 may not run (S0 abended); both tests are then false.
        report = compute_feasible_paths(parse_jcl(_job("(S1.RC EQ 0 OR S1.RC NE 0)")))
        assert report.always_skipped == []

    def test_optional_steps_after_abends(self):
        job = parse_jcl(_job("S1.RUN"))
        assert _collect_optional_steps(job) == frozenset({"S2", "S3"})
        assert _collect_optional_steps(job, after_abends=True) == frozenset(
            {"S1", "S2", "S3"}
        )


@pytest.mark.unit
class TestAbendsNotModelledIssue86:
    @pytest.mark.parametrize(
        "condition",
        ["NOT S1.RUN", "S1.RUN = FALSE", "S1.RUN", "S0.ABEND", "ABEND"],
    )
    def test_run_or_abend_test_not_judged(self, condition):
        report = compute_feasible_paths(
            parse_jcl(_job(condition)), include_abends=False
        )
        assert report.unreachable_steps == []
        assert report.always_skipped == []
        assert report.contradictory_conditions == []
        assert len(report.unanalysed_conditions) == 1
        assert "include_abends=False" in report.unanalysed_conditions[0][1]

    def test_rc_only_condition_still_judged(self):
        report = compute_feasible_paths(
            parse_jcl(_job("S1.RC GT 4095")), include_abends=False
        )
        assert report.unreachable_steps == ["S2"]
        assert report.unanalysed_conditions == []

    def test_tests_run_or_abend(self):
        assert _tests_run_or_abend(parse_condition("S1.RC EQ 0 OR NOT S1.RUN"))
        assert _tests_run_or_abend(parse_condition("S1.RC EQ 0 AND ABEND"))
        assert not _tests_run_or_abend(parse_condition("S1.RC EQ 0 OR RC GT 4"))


@pytest.mark.unit
class TestRcAnalysis:
    def test_run_of_conditional_step_can_be_false(self):
        job = parse_jcl(
            "//J JOB 1\n"
            "//S1 EXEC PGM=A\n"
            "// IF S1.RC > 4 THEN\n"
            "//S2 EXEC PGM=B\n"
            "// ENDIF\n"
            "// IF S2.RUN THEN\n"
            "//S3 EXEC PGM=C\n"
            "// ELSE\n"
            "//S4 EXEC PGM=D\n"
            "// ENDIF\n"
        )
        assert compute_feasible_paths(job).always_skipped == []

    def test_run_of_cond_step_can_be_false(self):
        job = parse_jcl(
            "//J JOB 1\n"
            "//S1 EXEC PGM=A\n"
            "//S2 EXEC PGM=B,COND=(4,LT)\n"
            "// IF NOT S2.RUN THEN\n"
            "//S3 EXEC PGM=C\n"
            "// ENDIF\n"
        )
        assert compute_feasible_paths(job).unreachable_steps == []

    def test_run_of_unconditional_step_still_always_true(self):
        job = parse_jcl(
            "//J JOB 1\n"
            "//S1 EXEC PGM=A\n"
            "// IF S1.RUN THEN\n"
            "//S3 EXEC PGM=C\n"
            "// ELSE\n"
            "//S4 EXEC PGM=D\n"
            "// ENDIF\n"
        )
        assert compute_feasible_paths(job).always_skipped == ["S4"]

    def test_many_steps_are_fast_and_still_flag_dead_code(self):
        src = "//J JOB 1\n" + "".join(f"//S{i} EXEC PGM=A\n" for i in range(12))
        src += "// IF S0.RC GT 4095 THEN\n//X EXEC PGM=B\n// ENDIF\n"
        src += "// IF RC GE 0 THEN\n//Y EXEC PGM=B\n// ELSE\n//Z EXEC PGM=B\n// ENDIF\n"
        start = time.perf_counter()
        report = compute_feasible_paths(parse_jcl(src))
        assert time.perf_counter() - start < 5
        assert report.unreachable_steps == ["X"]
        assert report.always_skipped == ["Z"]
