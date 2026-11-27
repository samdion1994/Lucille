"""A paragraph name written without its period is flagged as an error (#31).

COBOL requires the period after a paragraph name, so a compiler rejects
``P2`` alone on its line. The parser does not guess the period: it reports
the missing period as an error naming the paragraph, drops the name, and the
statements after it stay in the paragraph before it. It used to give only
the generic "Unparsed tokens starting at 'P2'" warning.
"""

import pytest

from lucille.cobol import ErrorRecoveryMode, parse_cobol
from tests.cobol._builders import parse

FIXED = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. NOPER.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-A                PIC X.
       PROCEDURE DIVISION.
       MAIN-PARA.
           PERFORM P2
           STOP RUN.
       P2
           DISPLAY "A"
           DISPLAY "B".
       P3.
           DISPLAY "C".
"""

MESSAGE = (
    "Paragraph name 'P2' has no period; a paragraph name must end with a "
    "period, so it is not a paragraph and the statements after it stay in "
    "the paragraph before it"
)


def _parse(source: str, mode=ErrorRecoveryMode.COLLECT_ALL):
    result = parse(source, recovery=mode, filename="noper.cbl")
    assert result.ast is not None
    return result


def _paragraphs(result):
    return {
        p.paragraph_name: [s.to_dict()["statement_type"] for s in p.statements]
        for p in result.ast.procedure_division.paragraphs
    }


@pytest.mark.parametrize(
    "mode", [ErrorRecoveryMode.COLLECT_ALL, ErrorRecoveryMode.FAIL_FAST]
)
def test_missing_paragraph_period_is_an_error(mode):
    result = _parse(FIXED, mode)
    assert [e.message for e in result.errors] == [MESSAGE]
    (err,) = result.errors
    assert err.line_number == 10
    # The specific error replaces the generic drop warning.
    assert not any("Unparsed tokens" in w for w in result.warnings)
    assert _paragraphs(result) == {
        "MAIN-PARA": ["PERFORM", "STOP", "DISPLAY", "DISPLAY"],
        "P3": ["DISPLAY"],
    }


def test_free_format_name_alone_on_its_line():
    source = (
        "IDENTIFICATION DIVISION.\n"
        "PROGRAM-ID. NOPER.\n"
        "PROCEDURE DIVISION.\n"
        "MAIN-PARA.\n"
        "    PERFORM P2\n"
        "    STOP RUN.\n"
        "P2\n"
        "    DISPLAY 'A'.\n"
    )
    result = parse_cobol(
        source,
        "noper.cbl",
        error_recovery=ErrorRecoveryMode.COLLECT_ALL,
        free_form=True,
    )
    assert [e.message for e in result.errors] == [MESSAGE]


def test_a_word_left_on_a_statement_line_keeps_the_generic_warning():
    # Not alone on its line: the rest of a sentence, not a header.
    source = FIXED.replace("       P2\n", "       P2 WS-A\n")
    result = _parse(source)
    assert result.errors == []
    assert any("Unparsed tokens starting at 'P2'" in w for w in result.warnings)


def test_an_area_b_word_is_not_taken_for_a_header():
    source = FIXED.replace("       P2\n", "           P2\n")
    result = _parse(source)
    assert result.errors == []
    assert any("Unparsed tokens starting at 'P2'" in w for w in result.warnings)


def test_a_declared_data_name_is_not_taken_for_a_header():
    source = FIXED.replace("       P2\n", "       WS-A\n")
    result = _parse(source)
    assert not any("has no period" in e.message for e in result.errors)
