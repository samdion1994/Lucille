"""A paragraph name two SECTIONs share (issue #284): `qualify_shared_paragraphs`
names each `X OF S` and points every reference at the definition COBOL picks,
and a .cut names it the same way."""

import pytest

from lucille.mock.analysis.flow_targets import bare_name, normalize_flow_targets
from lucille.mock.dsl.parser import CutParseError, parse_cut
from lucille.mock.model import MockCategory
from tests.cobol._builders import FAIL_FAST, parse, program

SOURCE = program(
    working_storage="       01 WS-V PIC 9.\n",
    procedure="""\
       MAIN SECTION.
       M0.
           PERFORM X1 OF S2
           PERFORM X1 IN S1 THRU Y1 OF S1
           GO TO X1 OF S1.
       S1 SECTION.
       X1.
           GO TO Y1.
       Y1.
           PERFORM X1.
       S2 SECTION.
       X1.
           ALTER Y1 TO PROCEED TO X1.
       Y1.
           GO TO Z9.
       Z9.
           EXIT.
""",
)


def _normalized(source: str = SOURCE):
    result = parse(source, recovery=FAIL_FAST)
    assert result.success, result.errors
    normalize_flow_targets(result.ast)
    return result.ast


def _statements(ast, type_name):
    return list(ast.find_all_by_type(type_name))


def test_each_shared_paragraph_is_named_by_its_section():
    ast = _normalized()
    names = [p.paragraph_name for p in ast.find_all_by_type("CobolParagraph")]
    assert names == ["M0", "X1 OF S1", "Y1 OF S1", "X1 OF S2", "Y1 OF S2", "Z9"]


def test_every_reference_points_at_the_definition_cobol_picks():
    ast = _normalized()
    performs = [
        (p.target_paragraph, p.thru_paragraph)
        for p in _statements(ast, "PerformStatement")
    ]
    # Qualified as written; unqualified inside S1 means S1's X1.
    assert performs == [
        ("X1 OF S2", None),
        ("X1 OF S1", "Y1 OF S1"),
        ("X1 OF S1", None),
    ]
    gos = [g.target_paragraphs for g in _statements(ast, "GoStatement")]
    # Y1 of S2 is ALTERed, so its GO TO may go to its ALTER target too; a
    # name no section shares (Z9) is left as it is.
    assert gos[0] == ["X1 OF S1"]
    assert gos[1] == ["Y1 OF S1"]
    assert gos[2][0] == "Z9"
    assert "X1 OF S2" in gos[2]
    alter = _statements(ast, "AlterStatement")[0].alterations[0]
    assert (alter["from_paragraph"], alter["to_paragraph"]) == ("Y1 OF S2", "X1 OF S2")


def test_an_ambiguous_reference_keeps_its_bare_name():
    # From MAIN, an unqualified X1 is in neither section: cobc rejects it,
    # and the walk refuses it (UNRESOLVED_FLOW_TARGET), as before.
    ast = _normalized(SOURCE.replace("PERFORM X1 OF S2", "PERFORM X1"))
    assert _statements(ast, "PerformStatement")[0].target_paragraph == "X1"


def test_a_program_with_unique_names_is_left_alone():
    ast = _normalized(
        program(
            procedure="       M0.\n           PERFORM P1.\n       P1.\n           EXIT.\n"
        )
    )
    names = [p.paragraph_name for p in ast.find_all_by_type("CobolParagraph")]
    assert names == ["M0", "P1"]


def test_bare_name():
    assert bare_name("X1 OF S2") == "X1"
    assert bare_name("X1") == "X1"


def _case(body: str):
    return parse_cut(f'TESTSUITE "s"\nTESTCASE "c"\n{body}').test_cases[0]


def test_a_cut_names_a_shared_paragraph_by_its_section():
    case = _case(
        "    MOCK PARAGRAPH x1 OF s1\n        CONTINUE\n    END-MOCK\n"
        "    PERFORM m0 IN main THRU Y1 OF S2\n"
        "    VERIFY PARAGRAPH Y1 IN S1 WAS PERFORMED ONCE\n"
        "    VERIFY PARAGRAPH X1 OF S1 WAS CALLED BEFORE PARAGRAPH Y1 OF S1\n"
    )
    assert case.mocks[0].category is MockCategory.PARAGRAPH
    assert case.mocks[0].key == "X1 OF S1"
    assert (case.perform_target, case.perform_thru) == ("M0 OF MAIN", "Y1 OF S2")
    keys = [key for verification in case.verifications for key in verification.keys()]
    assert (MockCategory.PARAGRAPH, "Y1 OF S1") in keys
    assert (MockCategory.PARAGRAPH, "X1 OF S1") in keys


@pytest.mark.parametrize(
    "line",
    [
        "    MOCK SECTION S1 OF MAIN\n        CONTINUE\n    END-MOCK\n",
        "    MOCK READ IN-FILE OF S1\n    END-MOCK\n",
    ],
)
def test_only_a_paragraph_takes_a_section_qualifier(line):
    with pytest.raises(CutParseError, match="only PARAGRAPH takes one"):
        _case(line + "    PERFORM M0\n")
