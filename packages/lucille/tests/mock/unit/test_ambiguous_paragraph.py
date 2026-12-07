"""Issue #284: a paragraph name defined in two SECTIONs. Every analysis
keys paragraphs by bare name, so the reachability walk followed only the
first definition's body: a CALL only the second one reaches ran for real
after a clean lint, and the right MOCK was refused UNMATCHED_MOCK. Until
name resolution is section-aware, a case reaching such a name is refused
AMBIGUOUS_PARAGRAPH, and `generate --per-paragraph` does not scaffold it."""

import pytest

from lucille.cobol.api import normalize_fixed_format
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


def _program():
    result = parse(SOURCE, recovery=FAIL_FAST, filename="DP3.cbl")
    assert result.success, result.errors
    lines = normalize_fixed_format(SOURCE.splitlines()).splitlines()
    surface = analyze(result.ast)
    annotate_nested_sites(surface, collect_scope_map(result.ast, lines), lines)
    return result.ast, surface, lines


def _case(body: str):
    return parse_cut(f'TESTSUITE "s"\nTESTCASE "c"\n{body}').test_cases[0]


def test_duplicated_paragraph_names():
    program, _, _ = _program()
    assert duplicated_paragraph_names(program) == {"P-INIT"}


@pytest.mark.parametrize(
    "body",
    [
        # The second P-INIT reaches AUDITLOG; the walk used to follow S1's.
        '    MOCK CALL "AUDITLOG"\n        CONTINUE\n    END-MOCK\n    PERFORM S2\n',
        "    PERFORM S2\n",
        # The first P-INIT's LOG1 was demanded for a case that never runs it.
        '    MOCK CALL "LOG1"\n        CONTINUE\n    END-MOCK\n    PERFORM S1\n',
        "    PERFORM P-MAIN\n",
    ],
)
def test_case_reaching_a_duplicated_name_is_refused(body):
    program, surface, _ = _program()
    reasons = check_test_case(surface, program, _case(body))
    assert [reason.code for reason in reasons] == ["AMBIGUOUS_PARAGRAPH"]
    assert "'P-INIT'" in reasons[0].message


def test_case_clear_of_duplicated_names_is_checked_as_usual():
    program, surface, _ = _program()
    case = _case(
        '    MOCK CALL "AUDITLOG"\n        CONTINUE\n    END-MOCK\n    PERFORM S3\n'
    )
    assert check_test_case(surface, program, case) == []
    unmocked = check_test_case(surface, program, _case("    PERFORM S3\n"))
    assert [reason.code for reason in unmocked] == ["UNMOCKED_CALL"]


def test_per_paragraph_scaffold_skips_a_duplicated_name():
    program, surface, lines = _program()
    context = ProgramContext.build(program, lines, surface)
    text = scaffold_cut("DP3", surface, None, frozenset(), context)
    assert "PERFORM P-INIT" not in text
    assert "*>   P-INIT" in text
    assert "PERFORM H3" in text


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
