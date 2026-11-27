"""Issue #383: fixture verification compared an alphanumeric field as a
number whenever both sides looked numeric, so '1' "equalled" '01'. On an
alphanumeric field COBOL compares characters (the shorter operand padded
with spaces); a numeric comparison is only right for a numeric field."""

from __future__ import annotations

import pytest

from lucille.cobol.analysis.boundary_inventory import BoundaryInventoryAnalyzer
from lucille.cobol.analysis.constraints import FieldConstraint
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
       PROGRAM-ID. P3.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT IN-FILE ASSIGN TO "IN.DAT".
       DATA DIVISION.
       FILE SECTION.
       FD  IN-FILE.
       01  IN-REC.
           05  IN-CODE   PIC X(2).
           05  IN-AMT    PIC 9(3).
       WORKING-STORAGE SECTION.
       01  WS-EOF        PIC X VALUE 'N'.
       PROCEDURE DIVISION.
       MAIN-PARA.
           OPEN INPUT IN-FILE
           READ IN-FILE AT END MOVE 'Y' TO WS-EOF END-READ
           IF IN-CODE NOT = 'XX'
               IF IN-CODE NOT = '01'
                   IF IN-CODE NOT = '1'
                       DISPLAY 'OTHER'
                   END-IF
               END-IF
           END-IF
           CLOSE IN-FILE
           STOP RUN.
"""


def test_the_issue_program_verifies_every_scenario() -> None:
    result = parse(SOURCE, recovery=FAIL_FAST, filename="p3.cbl")
    assert result.ast is not None, result.errors
    index = ProgramLayoutIndex.build(result.ast)
    report = BoundaryInventoryAnalyzer().analyze(result.ast, index)
    bundle = ProgramFixtureGenerator(
        DataGeneratorOptions(rows=10)
    ).generate_with_scenarios(result.ast, index, report, mode="all", seed=7)
    failing = [
        verdict
        for scenario in bundle.scenarios
        for verdict in (scenario.verification or {}).get("fields", [])
        if "IN-CODE" in verdict["field"] and verdict["status"] != "satisfied"
    ]
    assert failing == []


def _field(category: FieldCategory, picture: str, size: int) -> ResolvedField:
    numeric = category is FieldCategory.NUMERIC
    spec = FieldSpec(
        name="IN-CODE",
        path=("IN-CODE",),
        column="IN-CODE",
        level=5,
        picture=picture,
        usage="DISPLAY",
        category=category,
        size=size,
        integer_digits=size if numeric else 0,
        decimal_digits=0,
        is_signed=False,
    )
    record = CobolDataItem(name="IN-REC", level=1, location=SourceLocation(1, 1))
    return ResolvedField(spec=spec, section="file", record=record)


ALPHANUMERIC = _field(FieldCategory.ALPHANUMERIC, "X(3)", 3)
NUMERIC = _field(FieldCategory.NUMERIC, "9(3)", 3)


@pytest.mark.parametrize(
    ("op", "value", "literals", "expected"),
    [
        ("eq", "1  ", ("01",), False),
        ("eq", "+1", ("1",), False),
        ("eq", " 1", ("1",), False),
        ("eq", "1E1", ("10",), False),
        ("in_set", "1.0", ("1",), False),
        ("ne", "01 ", ("1",), True),
        ("eq", "01 ", ("01",), True),
        ("eq", "AB ", ("AB",), True),
        ("gt", "9  ", ("10",), True),
        ("not_in_set", "1  ", ("01", "02"), True),
    ],
)
def test_alphanumeric_field_compares_characters(
    op: str, value: str, literals: tuple[str, ...], expected: bool
) -> None:
    constraint = FieldConstraint(ALPHANUMERIC, op, literals, origin="test")
    assert satisfies(constraint, value) is expected


def test_mixed_ordering_on_an_alphanumeric_field_stays_undecidable() -> None:
    """Letters sort before digits in EBCDIC and after them in ASCII, so
    'XXXX' > '0' has no answer a rendered string can give."""
    constraint = FieldConstraint(ALPHANUMERIC, "gt", ("0",), origin="test")
    assert satisfies(constraint, "XXX") is None


@pytest.mark.parametrize(
    ("op", "value", "literals", "expected"),
    [
        ("eq", "001", ("1",), True),
        ("eq", "010", ("10",), True),
        ("gt", "009", ("10",), False),
        ("in_set", "001", ("01", "05"), True),
    ],
)
def test_numeric_field_still_compares_values(
    op: str, value: str, literals: tuple[str, ...], expected: bool
) -> None:
    constraint = FieldConstraint(NUMERIC, op, literals, origin="test")
    assert satisfies(constraint, value) is expected
