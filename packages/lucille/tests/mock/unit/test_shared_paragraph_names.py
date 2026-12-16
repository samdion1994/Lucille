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


# --- review fixes (stacked on PR 208) ----------------------------------------


def test_a_second_definition_in_one_section_is_still_seen_as_a_duplicate():
    """X1 twice in S1 and once in S2: both S1 bodies are `X1 OF S1`, so
    AMBIGUOUS_PARAGRAPH still refuses a case reaching them. Left bare, the
    second read as a unique paragraph `X1` and the gate let it through."""
    from lucille.mock.analysis.refusal._reachability import (
        duplicated_paragraph_names,
    )

    ast = _normalized(
        program(
            procedure="""\
       S1 SECTION.
       M0.
           PERFORM X1.
       X1.
           EXIT.
       X1.
           CALL 'SUB1'.
       S2 SECTION.
       X1.
           EXIT.
"""
        )
    )
    names = [p.paragraph_name for p in ast.find_all_by_type("CobolParagraph")]
    assert names == ["M0", "X1 OF S1", "X1 OF S1", "X1 OF S2"]
    assert duplicated_paragraph_names(ast) == {"X1 OF S1"}


TWO_SECTIONS = """\
       S1 SECTION.
       M0.
{body}
       X1.
           EXIT.
       Y1.
           EXIT.
       S2 SECTION.
       X1.
           EXIT.
       Y1.
           EXIT.
"""


def _two_sections(body: str, working_storage: str = ""):
    return _normalized(
        program(
            working_storage=working_storage, procedure=TWO_SECTIONS.format(body=body)
        )
    )


def test_a_computed_go_to_resolves_each_target_by_its_own_qualifier():
    ast = _two_sections(
        "           GO TO X1 OF S2 Y1 X1 IN S1 DEPENDING ON WS-V.",
        "       01 WS-V PIC 9.\n",
    )
    go = _statements(ast, "GoStatement")[0]
    assert go.target_paragraphs == ["X1 OF S2", "Y1 OF S1", "X1 OF S1"]


@pytest.mark.parametrize(
    ("body", "type_name", "attrs"),
    [
        (
            "           SORT SF ON ASCENDING KEY SK\n"
            "               INPUT PROCEDURE X1 OF S2 THRU Y1 IN S2\n"
            "               OUTPUT PROCEDURE X1 THRU Y1.",
            "SortStatement",
            {
                "input_procedure": "X1 OF S2",
                "input_procedure_thru": "Y1 OF S2",
                "output_procedure": "X1 OF S1",
                "output_procedure_thru": "Y1 OF S1",
            },
        ),
        (
            "           MERGE SF ON ASCENDING KEY SK USING F1 F2\n"
            "               OUTPUT PROCEDURE IS X1 OF S2 THRU Y1 OF S2.",
            "MergeStatement",
            {"output_procedure": "X1 OF S2", "output_procedure_thru": "Y1 OF S2"},
        ),
        (
            "           XML PARSE WS-DOC PROCESSING PROCEDURE X1 OF S2\n"
            "               THRU Y1 OF S2\n"
            "           END-XML.",
            "XmlJsonStatement",
            {
                "processing_procedure": "X1 OF S2",
                "processing_procedure_thru": "Y1 OF S2",
            },
        ),
    ],
)
def test_a_procedure_clause_resolves_by_its_qualifier(body, type_name, attrs):
    """`INPUT PROCEDURE X1 OF S2` written in S1 is S2's X1, not S1's."""
    ast = _two_sections(body, "       01 WS-DOC PIC X(10).\n")
    statement = _statements(ast, type_name)[0]
    assert {attr: getattr(statement, attr) for attr in attrs} == attrs


@pytest.mark.parametrize(
    ("key", "hint"),
    [
        ("X1", "name one as 'X1 OF S1' or 'X1 OF S2'"),
        ("U1 OF S1", "'U1' is the only paragraph of that name"),
        ("NOPE", ""),
        ("X1 OF S1", ""),
    ],
)
def test_section_name_hint(key, hint):
    from lucille.mock.analysis.flow_targets import section_name_hint

    got = section_name_hint(key, ["M0", "X1 OF S1", "X1 OF S2", "U1"])
    assert (hint in got) if hint else got == ""


SECTION_MOCK = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SMOCK.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-OUT       PIC X(10) VALUE SPACES.
       PROCEDURE DIVISION.
       MAIN SECTION.
       M0.
{call}
           PERFORM S2
           GOBACK.
       S1 SECTION.
       X1.
           MOVE "1" TO WS-OUT.
       S2 SECTION.
       X1.
           MOVE "2" TO WS-OUT.
"""


def _flow_mock_reasons(source: str, cut: str):
    from lucille.cobol.api import normalize_fixed_format
    from lucille.mock.analysis.flow_mocks import find_flow_mock_plans

    result = parse(source, recovery=FAIL_FAST)
    assert result.success, result.errors
    normalize_flow_targets(result.ast)
    lines = normalize_fixed_format(source.splitlines()).splitlines()
    return find_flow_mock_plans(result.ast, parse_cut(cut), lines)


@pytest.mark.parametrize("qualifier", ["OF", "IN"])
def test_a_section_mock_is_refused_when_the_program_names_a_shared_member_by_it(
    qualifier,
):
    """Issue #293 for a shared name: `PERFORM X1 OF S2` stops resolving once
    S2's paragraphs move under the relocated real section. The member is
    keyed `X1 OF S2`, which the source-text check must match as `X1`."""
    plans, reasons = _flow_mock_reasons(
        SECTION_MOCK.format(call=f"           PERFORM X1 {qualifier} S2"),
        'TESTSUITE "s"\nTESTCASE "c"\n    MOCK SECTION S2\n    END-MOCK\n'
        "    PERFORM M0\n",
    )
    assert plans == []
    assert [r.code for r in reasons] == ["UNSUPPORTED_FLOW_MOCK_TARGET"]
    assert "'X1 OF S2'" in reasons[0].message


def test_a_section_mock_is_refused_when_a_case_performs_a_member_by_it():
    plans, reasons = _flow_mock_reasons(
        SECTION_MOCK.format(call="           CONTINUE"),
        'TESTSUITE "s"\nTESTCASE "c"\n    MOCK SECTION S2\n    END-MOCK\n'
        "    PERFORM M0\n"
        'TESTCASE "d"\n    PERFORM X1 OF S2\n',
    )
    assert plans == []
    assert [r.code for r in reasons] == ["UNSUPPORTED_FLOW_MOCK_TARGET"]
    assert "'PERFORM X1 OF S2'" in reasons[0].message
