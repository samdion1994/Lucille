"""Under COLLECT_ALL a division parser that raises without consuming a token
must not be retried forever (#41).

The division loop records the exception and, under COLLECT_ALL, loops again.
When the parser raised before consuming anything, the same parser matched the
same token on the next pass and the loop never ended. The loop now notices
that the stream did not move, skips ahead to the next token a division parser
recognizes, and keeps parsing the rest of the program.
"""

from unittest.mock import patch

from lucille.cobol.parser import CobolParser
from lucille.cobol.parsers.divisions.data import DataDivisionParser
from lucille.cobol.plugins.options import ErrorRecoveryMode

SOURCE = (
    "       IDENTIFICATION DIVISION.\n"
    "       PROGRAM-ID. NOPROG.\n"
    "       DATA DIVISION.\n"
    "       WORKING-STORAGE SECTION.\n"
    "       01 WS-A PIC X.\n"
    "       PROCEDURE DIVISION.\n"
    "       MAIN-PARA.\n"
    "           STOP RUN.\n"
)


class _Runaway(BaseException):
    """Escapes ``except Exception`` so a looping parse fails the test."""


def _parse_with_raising_data_division():
    calls = 0

    def boom(_stream):
        nonlocal calls
        calls += 1
        if calls > 50:
            raise _Runaway("division loop retried the same parser 50 times")
        raise RuntimeError("data division exploded")

    parser = CobolParser(error_recovery=ErrorRecoveryMode.COLLECT_ALL)
    with patch.object(DataDivisionParser, "parse", side_effect=boom):
        result = parser.parse(SOURCE)
    return result, calls


def test_a_parser_that_raises_without_consuming_is_not_retried_forever():
    result, calls = _parse_with_raising_data_division()
    assert calls == 1
    (err,) = [e for e in result.errors if "Division parsing error" in e.message]
    assert "RuntimeError: data division exploded" in err.message


def test_parsing_resumes_at_the_next_division():
    result, _ = _parse_with_raising_data_division()
    program = result.ast
    assert program is not None
    assert program.program_name == "NOPROG"
    assert program.has_division("PROCEDURE")
    assert not program.has_division("DATA")


def test_the_skipped_tokens_are_reported():
    result, _ = _parse_with_raising_data_division()
    assert any("made no progress" in w and "DATA" in w for w in result.warnings), (
        result.warnings
    )
