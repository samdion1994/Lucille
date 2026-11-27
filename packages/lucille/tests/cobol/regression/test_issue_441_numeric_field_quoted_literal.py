"""Issue #441: a numeric DISPLAY field compared with a quoted literal is a
character comparison in COBOL: the field's digits, zero-padded to its size,
against the literal padded with spaces. ``IF IN-N = '5'`` on ``PIC 9(3)``
compares ``'005'`` with ``'5  '`` and is never true, yet the solver wrote
5 for its THEN arm and verification stamped it verified (as ``5 == 5``).
The numeric-field counterpart of #383."""

from __future__ import annotations

from typing import Any

import pytest

from lucille.cobol.analysis.boundary_inventory import BoundaryInventoryAnalyzer
from lucille.cobol.analysis.constraints import FieldConstraint
from lucille.cobol.analysis.domains import Unsatisfiable, Witness, solve
from lucille.cobol.generators import ProgramFixtureGenerator, ProgramLayoutIndex
from lucille.cobol.generators.verification import satisfies
from lucille.cobol.layout.fields import FieldCategory, FieldSpec
from lucille.cobol.layout.options import DataGeneratorOptions
from lucille.cobol.layout.program import ResolvedField
from lucille.cobol.models.ast_base import SourceLocation
from lucille.cobol.models.data_items import CobolDataItem
from tests.cobol._builders import FAIL_FAST, parse

SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. Q441.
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
{body}
           CLOSE INF
           GOBACK.
"""


def _bundle(body: str) -> dict[str, Any]:
    result = parse(SOURCE.format(body=body), recovery=FAIL_FAST, filename="q.cbl")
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


def _scenario(bundle: dict[str, Any], arm: str) -> dict[str, Any]:
    (scenario,) = [s for s in bundle["scenarios"] if s["name"].endswith(f" {arm}")]
    return scenario


def _values(bundle: dict[str, Any], scenario: dict[str, Any]) -> set[str]:
    read = next(ref for ref in scenario["fixtures"] if ref.startswith("READ:"))
    return {row["IN-N"] for row in bundle["fixtures"][read]["sequence"]}


IF_EQ = """\
           IF IN-N = '{literal}'
              DISPLAY 'THEN'
           ELSE
              DISPLAY 'ELSE'
           END-IF"""


def test_the_issue_program_reports_the_then_arm_unsatisfiable() -> None:
    bundle = _bundle(IF_EQ.format(literal="5"))
    arms = _arms(bundle)
    assert arms["THEN"]["status"] == "missed"
    assert "compares as characters" in arms["THEN"]["reason"]
    assert "'5  '" in arms["THEN"]["reason"]
    assert not [s for s in bundle["scenarios"] if s["name"].endswith(" THEN")]
    assert arms["ELSE"]["status"] == "targeted"
    assert _scenario(bundle, "ELSE")["verification"]["status"] == "verified"


@pytest.mark.parametrize("literal", ["005", "005  "])
def test_a_literal_of_the_fields_width_still_solves_and_verifies(literal) -> None:
    bundle = _bundle(IF_EQ.format(literal=literal))
    then = _scenario(bundle, "THEN")
    assert then["verification"]["status"] == "verified"
    assert _values(bundle, then) == {"5"}  # written as 005
    assert _arms(bundle)["ELSE"]["status"] == "targeted"


def test_not_equal_to_a_shorter_literal_is_always_true() -> None:
    bundle = _bundle(
        """\
           IF IN-N NOT = '5'
              DISPLAY 'THEN'
           ELSE
              DISPLAY 'ELSE'
           END-IF"""
    )
    arms = _arms(bundle)
    assert arms["THEN"]["status"] == "targeted"
    assert _scenario(bundle, "THEN")["verification"]["status"] == "verified"
    assert arms["ELSE"]["status"] == "missed"
    assert "compares as characters" in arms["ELSE"]["reason"]


def test_evaluate_when_a_quoted_literal_compares_as_characters() -> None:
    bundle = _bundle(
        """\
           EVALUATE IN-N
              WHEN '5'
                 DISPLAY 'FIVE'
              WHEN '007'
                 DISPLAY 'SEVEN'
              WHEN 9
                 DISPLAY 'NINE'
              WHEN OTHER
                 DISPLAY 'OTHER'
           END-EVALUATE"""
    )
    arms = _arms(bundle)
    assert arms["WHEN_1"]["status"] == "missed"
    assert "compares as characters" in arms["WHEN_1"]["reason"]
    assert [arms[key]["status"] for key in ("WHEN_2", "WHEN_3", "WHEN_OTHER")] == [
        "targeted"
    ] * 3
    for scenario in bundle["scenarios"]:
        verification = scenario.get("verification")
        if verification is not None:
            assert verification["status"] == "verified", scenario["name"]
    assert _values(bundle, _scenario(bundle, "007")) == {"7"}
    assert _values(bundle, _scenario(bundle, "9")) == {"9"}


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
    bundle = _bundle(
        f"""\
           IF {condition}
              DISPLAY 'THEN'
           END-IF"""
    )
    then = _arms(bundle)["THEN"]
    assert then["status"] == "missed"
    assert reason in then["reason"]


def test_an_ordering_against_a_literal_of_the_fields_width_is_numeric() -> None:
    bundle = _bundle(
        """\
           IF IN-N > '500'
              DISPLAY 'THEN'
           ELSE
              DISPLAY 'ELSE'
           END-IF"""
    )
    then = _scenario(bundle, "THEN")
    assert then["verification"]["status"] == "verified"
    assert all(int(value) > 500 for value in _values(bundle, then))


def _field(picture: str = "9(3)", size: int = 3) -> ResolvedField:
    spec = FieldSpec(
        name="IN-N",
        path=("IN-N",),
        column="IN-N",
        level=5,
        picture=picture,
        usage="DISPLAY",
        category=FieldCategory.NUMERIC,
        size=size,
        integer_digits=size,
        decimal_digits=0,
        is_signed=False,
    )
    record = CobolDataItem(name="IN-REC", level=1, location=SourceLocation(1, 1))
    return ResolvedField(spec=spec, section="file", record=record)


def _quoted(op: str, literal: str) -> FieldConstraint:
    return FieldConstraint(_field(), op, (literal,), "test", quoted=True)


@pytest.mark.parametrize(
    ("op", "literal", "value", "expected"),
    [
        ("eq", "5", "5", False),
        ("eq", "5", "005", False),
        ("eq", "5", "500", False),
        ("eq", "005", "5", True),
        ("eq", "005", "005", True),
        ("eq", "005  ", "5", True),
        ("eq", "0050", "5", False),
        ("eq", "AB", "5", False),
        ("ne", "5", "5", True),
        ("ne", "005", "5", False),
        ("gt", "005", "7", True),
        ("le", "005", "7", False),
        ("gt", "5", "7", None),
        ("eq", "5", "-5", None),
        ("eq", "5", "1234", None),
    ],
)
def test_verification_compares_the_padded_characters(op, literal, value, expected):
    assert satisfies(_quoted(op, literal), value) is expected


def test_without_quotes_the_comparison_stays_numeric() -> None:
    constraint = FieldConstraint(_field(), "eq", ("5",), "test")
    assert satisfies(constraint, "5") is True
    assert solve(constraint.field.spec, [constraint]) == Witness("5")


def test_the_solver_agrees_with_verification() -> None:
    spec = _field().spec
    unsat = solve(spec, [_quoted("eq", "5")])
    assert isinstance(unsat, Unsatisfiable)
    assert "compares as characters" in unsat.reason
    assert solve(spec, [_quoted("eq", "005")]) == Witness("5")
    witness = solve(spec, [_quoted("ne", "5")])
    assert isinstance(witness, Witness)
    assert satisfies(_quoted("ne", "5"), witness.value) is True


def test_the_flag_is_kept_by_negation_and_shown_in_to_dict() -> None:
    from lucille.cobol.analysis.constraints import _negate_constraint

    negated = _negate_constraint(_quoted("eq", "5"))
    assert negated is not None and negated.op == "ne" and negated.quoted
    assert _quoted("eq", "5").to_dict()["quoted"] is True
    assert "quoted" not in FieldConstraint(_field(), "eq", ("5",), "t").to_dict()
