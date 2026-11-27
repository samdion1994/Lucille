"""Issue #488: ``EVALUATE TRUE WHEN IN-N = '5'`` on a ``PIC 9(3)`` field is
a character comparison (``'005'`` against ``'5  '``) and never true, as
``IF IN-N = '5'`` is (#441). The IF path reported the arm unsatisfiable,
but the EVALUATE TRUE / SEARCH WHEN text path dropped the literal's quotes
before building the constraint, so it solved ``IN-N = 5`` and stamped the
scenario verified."""

from __future__ import annotations

from typing import Any

import pytest

from lucille.cobol.analysis.boundary_inventory import BoundaryInventoryAnalyzer
from lucille.cobol.analysis.constraints import _parse_relational_text
from lucille.cobol.generators import ProgramFixtureGenerator, ProgramLayoutIndex
from lucille.cobol.layout.options import DataGeneratorOptions
from tests.cobol._builders import FAIL_FAST, parse

SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. Q488.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT INF ASSIGN TO INF.
       DATA DIVISION.
       FILE SECTION.
       FD INF.
       01 IN-REC.
          05 IN-N PIC 9(3).
          05 IN-S PIC S9(3).
       PROCEDURE DIVISION.
       MAIN.
           OPEN INPUT INF
           READ INF
           EVALUATE TRUE
              WHEN {condition}
                 DISPLAY 'WHEN'
              WHEN OTHER
                 DISPLAY 'OTHER'
           END-EVALUATE
           CLOSE INF
           GOBACK.
"""


def _bundle(condition: str) -> dict[str, Any]:
    source = SOURCE.format(condition=condition)
    result = parse(source, recovery=FAIL_FAST, filename="q.cbl")
    assert result.ast is not None, result.errors
    index = ProgramLayoutIndex.build(result.ast)
    report = BoundaryInventoryAnalyzer().analyze(result.ast, index)
    bundle = ProgramFixtureGenerator(
        DataGeneratorOptions(rows=5)
    ).generate_with_scenarios(result.ast, index, report, mode="all", seed=7)
    return bundle.to_dict()


def _arms(bundle: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {
        detail["arm_key"].rsplit("/", 1)[1]: detail
        for detail in bundle["scenario_coverage"]["details"]
    }


def _scenarios(bundle: dict[str, Any], arm: str) -> list[dict[str, Any]]:
    return [s for s in bundle["scenarios"] if s["intent"].endswith(f"/{arm}")]


def _values(bundle: dict[str, Any], scenario: dict[str, Any]) -> set[str]:
    read = next(ref for ref in scenario["fixtures"] if ref.startswith("READ:"))
    return {row["IN-N"] for row in bundle["fixtures"][read]["sequence"]}


def test_the_issue_program_reports_the_when_arm_unsatisfiable() -> None:
    bundle = _bundle("IN-N = '5'")
    arms = _arms(bundle)
    assert arms["WHEN_1"]["status"] == "missed"
    assert "compares as characters" in arms["WHEN_1"]["reason"]
    assert "'5  '" in arms["WHEN_1"]["reason"]
    assert not _scenarios(bundle, "WHEN_1")
    assert arms["WHEN_OTHER"]["status"] == "targeted"
    (other,) = _scenarios(bundle, "WHEN_OTHER")
    assert other["verification"]["status"] == "verified"


@pytest.mark.parametrize("literal", ["005", "005  "])
def test_a_literal_of_the_fields_width_still_solves_and_verifies(literal) -> None:
    bundle = _bundle(f"IN-N = '{literal}'")
    (when,) = _scenarios(bundle, "WHEN_1")
    assert when["verification"]["status"] == "verified"
    assert _values(bundle, when) == {"5"}  # written as 005


def test_an_unquoted_number_is_still_a_numeric_comparison() -> None:
    bundle = _bundle("IN-N = 5")
    (when,) = _scenarios(bundle, "WHEN_1")
    assert when["verification"]["status"] == "verified"
    assert _values(bundle, when) == {"5"}


@pytest.mark.parametrize(
    ("condition", "reason"),
    [
        ("IN-N > '5'", "collating sequence"),
        ("IN-S = '5'", "unsigned integer DISPLAY"),
    ],
)
def test_what_the_character_comparison_cannot_decide_is_not_targeted(
    condition, reason
) -> None:
    when = _arms(_bundle(condition))["WHEN_1"]
    assert when["status"] == "missed"
    assert reason in when["reason"]


@pytest.mark.parametrize(
    ("text", "quoted"),
    [("IN-N = '5'", True), ('IN-N = "5"', True), ("IN-N = 5", False)],
)
def test_the_relational_text_parser_keeps_the_quotes(text, quoted) -> None:
    # The text path a SEARCH WHEN without a condition tree also takes.
    result = parse(SOURCE.format(condition="IN-N = 1"), recovery=FAIL_FAST)
    assert result.ast is not None, result.errors
    index = ProgramLayoutIndex.build(result.ast)
    unsupported: list[str] = []
    constraint = _parse_relational_text(text, index, {"IN-N"}, "t", unsupported)
    assert constraint is not None, unsupported
    assert (constraint.op, constraint.values, constraint.quoted) == (
        "eq",
        ("5",),
        quoted,
    )
