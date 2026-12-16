"""Issue #284: a paragraph name defined in two SECTIONs. Every analysis
keys paragraphs by bare name, so the reachability walk followed only the
first definition's body: a CALL only the second one reaches ran for real
after a clean lint, and the right MOCK was refused UNMATCHED_MOCK.

`flow_targets.qualify_shared_paragraphs` (run by `normalize_flow_targets`
right after parsing) now names each such paragraph `P-INIT OF S1`, the way
COBOL qualifies it, and points every reference at the definition the
COBOL rule picks: the walk tells the two bodies apart, and a test case
PERFORMs or mocks one by that name. A name defined twice in ONE section
cannot be told apart and is still refused AMBIGUOUS_PARAGRAPH."""

import pytest

from lucille.cobol.api import normalize_fixed_format
from lucille.mock.analysis.flow_targets import normalize_flow_targets
from lucille.mock.analysis.mock_surface import analyze
from lucille.mock.analysis.refusal import check_test_case, duplicated_paragraph_names
from lucille.mock.analysis.source_map import annotate_nested_sites, collect_scope_map
from lucille.mock.dsl.generator import ProgramContext, scaffold_cut
from lucille.mock.dsl.parser import parse_cut
from tests.cobol._builders import FAIL_FAST, parse

SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. DP3.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-A PIC 9(4) VALUE 0.
       PROCEDURE DIVISION.
       S0 SECTION.
       P-MAIN.
           PERFORM S1
           PERFORM S2.
       P-MAIN-EXIT.
           EXIT.
       S1 SECTION.
       P-INIT.
           CALL "LOG1" USING WS-A.
       S1-EXIT.
           EXIT.
       S2 SECTION.
       P-INIT.
           ADD 10 TO WS-A
           PERFORM S3.
       S2-EXIT.
           EXIT.
       S3 SECTION.
       H3.
           CALL "AUDITLOG" USING WS-A.
       S3-EXIT.
           EXIT.
"""


def _program(source: str = SOURCE):
    result = parse(source, recovery=FAIL_FAST, filename="DP3.cbl")
    assert result.success, result.errors
    normalize_flow_targets(result.ast)
    lines = normalize_fixed_format(source.splitlines()).splitlines()
    surface = analyze(result.ast)
    annotate_nested_sites(surface, collect_scope_map(result.ast, lines), lines)
    return result.ast, surface, lines


def _case(body: str):
    return parse_cut(f'TESTSUITE "s"\nTESTCASE "c"\n{body}').test_cases[0]


def test_a_name_two_sections_share_is_qualified():
    program, _, _ = _program()
    assert duplicated_paragraph_names(program) == set()
    procedure = program.get_division("PROCEDURE")
    names = [
        p.paragraph_name for s in procedure._sections.values() for p in s.paragraphs
    ]
    assert "P-INIT OF S1" in names
    assert "P-INIT OF S2" in names


@pytest.mark.parametrize(
    ("body", "codes"),
    [
        # The second P-INIT reaches AUDITLOG; the walk used to follow S1's.
        (
            '    MOCK CALL "AUDITLOG"\n        CONTINUE\n    END-MOCK\n    PERFORM S2\n',
            [],
        ),
        ("    PERFORM S2\n", ["UNMOCKED_CALL"]),
        # The first P-INIT's LOG1 was demanded for a case that never runs it.
        ('    MOCK CALL "LOG1"\n        CONTINUE\n    END-MOCK\n    PERFORM S1\n', []),
        (
            '    MOCK CALL "AUDITLOG"\n        CONTINUE\n    END-MOCK\n    PERFORM S1\n',
            ["UNMOCKED_CALL", "UNMATCHED_MOCK"],
        ),
        # Each definition by its qualified name.
        (
            '    MOCK CALL "LOG1"\n        CONTINUE\n    END-MOCK\n'
            "    PERFORM P-INIT OF S1\n",
            [],
        ),
        (
            '    MOCK CALL "AUDITLOG"\n        CONTINUE\n    END-MOCK\n'
            "    PERFORM P-INIT IN S2\n",
            [],
        ),
    ],
)
def test_case_reaching_a_shared_name_is_checked_against_its_own_body(body, codes):
    program, surface, _ = _program()
    reasons = check_test_case(surface, program, _case(body))
    assert sorted(reason.code for reason in reasons) == sorted(codes)


def test_a_mock_paragraph_names_one_definition():
    program, surface, _ = _program()
    case = _case(
        "    MOCK PARAGRAPH P-INIT OF S2\n        CONTINUE\n    END-MOCK\n"
        "    PERFORM S2\n"
    )
    assert case.mocks[0].key == "P-INIT OF S2"
    # S2's P-INIT is mocked, so its PERFORM S3 (and AUDITLOG) never runs.
    assert check_test_case(surface, program, case) == []


def test_case_clear_of_duplicated_names_is_checked_as_usual():
    program, surface, _ = _program()
    case = _case(
        '    MOCK CALL "AUDITLOG"\n        CONTINUE\n    END-MOCK\n    PERFORM S3\n'
    )
    assert check_test_case(surface, program, case) == []
    unmocked = check_test_case(surface, program, _case("    PERFORM S3\n"))
    assert [reason.code for reason in unmocked] == ["UNMOCKED_CALL"]


def test_per_paragraph_scaffold_names_each_shared_paragraph_by_its_section():
    program, surface, lines = _program()
    context = ProgramContext.build(program, lines, surface)
    text = scaffold_cut("DP3", surface, None, frozenset(), context)
    # S1's P-INIT holds a CALL; S2's holds none, so it gets no case.
    assert "PERFORM P-INIT OF S1" in text
    assert "PERFORM H3" in text
    assert "Not scaffolded" not in text


SAME_SECTION = SOURCE.replace(
    "       S3-EXIT.\n           EXIT.\n",
    "       S3-EXIT.\n           EXIT.\n       H3.\n           ADD 1 TO WS-A.\n",
)


def test_a_name_defined_twice_in_one_section_is_still_refused():
    program, surface, lines = _program(SAME_SECTION)
    assert duplicated_paragraph_names(program) == {"H3"}
    reasons = check_test_case(surface, program, _case("    PERFORM S3\n"))
    assert [reason.code for reason in reasons] == ["AMBIGUOUS_PARAGRAPH"]
    assert "'H3'" in reasons[0].message
    context = ProgramContext.build(program, lines, surface)
    text = scaffold_cut("DP3", surface, None, frozenset(), context)
    assert "PERFORM H3" not in text
    assert "*>   H3" in text


INERT = SOURCE.replace(
    "       S1-EXIT.\n           EXIT.\n",
    "       S1-EXIT.\n           EXIT.\n       P-DONE.\n           EXIT.\n",
).replace(
    "       S2-EXIT.\n           EXIT.\n",
    "       S2-EXIT.\n           EXIT.\n       P-DONE.\n           CONTINUE.\n",
)


def test_a_name_whose_every_body_is_a_plain_exit_is_not_ambiguous():
    # CardDemo's COACTVWC defines `0000-MAIN-EXIT. EXIT.` twice: whichever
    # body a walk reads, nothing runs and no boundary is there.
    result = parse(INERT, recovery=FAIL_FAST, filename="DP3.cbl")
    assert result.success, result.errors
    assert duplicated_paragraph_names(result.ast) == {"P-INIT"}


def test_a_name_with_one_body_doing_more_stays_ambiguous():
    source = INERT.replace(
        "       P-DONE.\n           CONTINUE.\n",
        "       P-DONE.\n           ADD 1 TO WS-A.\n",
    )
    result = parse(source, recovery=FAIL_FAST, filename="DP3.cbl")
    assert result.success, result.errors
    assert duplicated_paragraph_names(result.ast) == {"P-INIT", "P-DONE"}


def test_an_inert_name_a_go_to_or_perform_names_stays_ambiguous():
    # Where a GO TO to it falls through next depends on which definition
    # it reaches; a PERFORM ... THRU range ends at one of them.
    for reference in ("GO TO P-DONE", "PERFORM S1 THRU P-DONE", "PERFORM P-DONE"):
        source = INERT.replace(
            "           PERFORM S2.\n",
            f"           PERFORM S2\n           {reference}.\n",
        )
        result = parse(source, recovery=FAIL_FAST, filename="DP3.cbl")
        assert result.success, result.errors
        assert duplicated_paragraph_names(result.ast) == {"P-INIT", "P-DONE"}
    result = parse(INERT, recovery=FAIL_FAST, filename="DP3.cbl")
    assert duplicated_paragraph_names(result.ast, every=True) == {"P-INIT", "P-DONE"}


def test_an_inert_name_opening_a_section_a_jump_names_stays_ambiguous():
    # A jump to S4 enters its first paragraph, P-DONE, without naming it.
    source = INERT + "       S4 SECTION.\n       P-DONE.\n           EXIT.\n"
    result = parse(source, recovery=FAIL_FAST, filename="DP3.cbl")
    assert result.success, result.errors
    assert duplicated_paragraph_names(result.ast) == {"P-INIT"}
    for reference in ("GO TO S4", "PERFORM S4"):
        jumped = source.replace(
            "           PERFORM S2.\n",
            f"           PERFORM S2\n           {reference}.\n",
        )
        result = parse(jumped, recovery=FAIL_FAST, filename="DP3.cbl")
        assert result.success, result.errors
        assert duplicated_paragraph_names(result.ast) == {"P-INIT", "P-DONE"}


def test_a_case_performing_an_inert_duplicated_name_is_refused():
    result = parse(INERT, recovery=FAIL_FAST, filename="DP3.cbl")
    lines = normalize_fixed_format(INERT.splitlines()).splitlines()
    surface = analyze(result.ast)
    annotate_nested_sites(surface, collect_scope_map(result.ast, lines), lines)
    reasons = check_test_case(surface, result.ast, _case("    PERFORM P-DONE\n"))
    assert "AMBIGUOUS_PARAGRAPH" in [reason.code for reason in reasons]
