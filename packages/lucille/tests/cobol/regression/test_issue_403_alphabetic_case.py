"""Issue #403: ``IS ALPHABETIC-LOWER`` / ``IS ALPHABETIC-UPPER`` were read as
plain ``IS ALPHABETIC``. The witness for the THEN arm of ALPHABETIC-LOWER was
"XXXX" (which takes the ELSE branch) and verification stamped it verified.

IBM Enterprise COBOL: ALPHABETIC is true for any mix of A-Z, a-z and space;
ALPHABETIC-UPPER for A-Z and space; ALPHABETIC-LOWER for a-z and space. An
all-spaces value passes all three.
"""

from __future__ import annotations

import string
from types import SimpleNamespace

import pytest

from lucille.cobol.analysis.boundary_inventory import BoundaryInventoryAnalyzer
from lucille.cobol.analysis.constraints import FieldConstraint
from lucille.cobol.generators import ProgramFixtureGenerator, ProgramLayoutIndex
from lucille.cobol.generators.scenarios import _render_constraint
from lucille.cobol.generators.verification import satisfies
from lucille.cobol.layout.fields import FieldCategory
from lucille.cobol.layout.options import DataGeneratorOptions
from tests.cobol._builders import FAIL_FAST, parse

_CHARS = {
    "ALPHABETIC": set(string.ascii_letters + " "),
    "ALPHABETIC-UPPER": set(string.ascii_uppercase + " "),
    "ALPHABETIC-LOWER": set(string.ascii_lowercase + " "),
}

SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. P2.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT IN-FILE ASSIGN TO "IN.DAT".
       DATA DIVISION.
       FILE SECTION.
       FD  IN-FILE.
       01  IN-REC.
           05  IN-CODE   PIC X(4).
       WORKING-STORAGE SECTION.
       01  WS-FLAG       PIC X.
       PROCEDURE DIVISION.
       MAIN-PARA.
           OPEN INPUT IN-FILE
           READ IN-FILE
           IF IN-CODE IS {word}
              MOVE 'L' TO WS-FLAG
           ELSE
              MOVE 'O' TO WS-FLAG
           END-IF
           CLOSE IN-FILE
           STOP RUN.
"""


def _holds(word: str, value: str) -> bool:
    return all(ch in _CHARS[word] for ch in value)


def _arm_rows(word: str) -> dict[str, tuple[str, list[str]]]:
    """``{arm: (verification status, IN-CODE values)}`` per branch arm."""
    result = parse(SOURCE.format(word=word), recovery=FAIL_FAST, filename="p2.cbl")
    assert result.ast is not None, result.errors
    index = ProgramLayoutIndex.build(result.ast)
    report = BoundaryInventoryAnalyzer().analyze(result.ast, index)
    bundle = ProgramFixtureGenerator(
        DataGeneratorOptions(rows=5)
    ).generate_with_scenarios(result.ast, index, report, mode="all", seed=7)
    arms: dict[str, tuple[str, list[str]]] = {}
    for scenario in bundle.scenarios:
        arm = next((a for a in ("THEN", "ELSE") if a in scenario.name), None)
        if arm is None:
            continue
        values = [
            row["IN-CODE"]
            for fixture in scenario.fixtures
            if fixture.ref.category == "READ"
            for row in fixture.sequence
            if "IN-CODE" in row
        ]
        arms[arm] = ((scenario.verification or {}).get("status", ""), values)
    return arms


@pytest.mark.parametrize("word", sorted(_CHARS))
def test_each_arm_gets_data_that_takes_it(word: str) -> None:
    arms = _arm_rows(word)
    assert set(arms) == {"THEN", "ELSE"}
    for arm, (status, values) in arms.items():
        assert status == "verified", (arm, values)
        assert values
        assert any(_holds(word, v) is (arm == "THEN") for v in values), (arm, values)


def _constraint(word: str, negated: bool = False) -> FieldConstraint:
    return FieldConstraint(
        None,  # type: ignore[arg-type]
        "class_alphabetic",
        (word,),
        origin="test",
        negated=negated,
    )


@pytest.mark.parametrize("word", sorted(_CHARS))
def test_the_scenario_text_names_the_case(word: str) -> None:
    field_ = SimpleNamespace(
        spec=SimpleNamespace(name="IN-CODE", category=FieldCategory.ALPHANUMERIC)
    )
    constraint = FieldConstraint(
        field_,  # type: ignore[arg-type]
        "class_alphabetic",
        (word,),
        origin="test",
        negated=True,
    )
    assert _render_constraint(constraint) == f"IN-CODE IS NOT {word}"


@pytest.mark.parametrize(
    ("word", "value", "expected"),
    [
        ("ALPHABETIC-LOWER", "XXXX", False),
        ("ALPHABETIC-LOWER", "abcd", True),
        ("ALPHABETIC-LOWER", "ab C", False),
        ("ALPHABETIC-UPPER", "abcd", False),
        ("ALPHABETIC-UPPER", "AB C", True),
        ("ALPHABETIC", "Ab c", True),
        ("ALPHABETIC", "AB1", False),
        # Not on z/OS: an accented letter is not A-Z / a-z.
        ("ALPHABETIC", "\u00e9t\u00e9", False),
        # All spaces passes every alphabetic test.
        ("ALPHABETIC", "    ", True),
        ("ALPHABETIC-UPPER", "    ", True),
        ("ALPHABETIC-LOWER", "    ", True),
    ],
)
def test_satisfies_checks_the_case(word: str, value: str, expected: bool) -> None:
    assert satisfies(_constraint(word), value) is expected
    assert satisfies(_constraint(word, negated=True), value) is (not expected)
