"""Seeded random-input tests for the COBOL parser.

Each seed builds a few dozen procedure divisions out of random COBOL words.
Whatever the words, the parser must return a result (never raise), in both
error-recovery modes; a COLLECT_ALL parse must keep an AST that serializes
to JSON; and every error must point at a line of the input
(or just past its end, for an error at end of input).
A failing case prints its seed and source, so it replays exactly.
"""

from __future__ import annotations

import json
import random

import pytest

from lucille.cobol import ErrorRecoveryMode
from tests.cobol._builders import parse

WORDS = (
    "MOVE TO IF ELSE END-IF PERFORM UNTIL VARYING FROM BY THRU TIMES EVALUATE "
    "WHEN OTHER ALSO END-EVALUATE COMPUTE = + - * / ( ) > < ADD SUBTRACT "
    "GIVING DISPLAY CALL USING BY REFERENCE CONTENT STOP RUN GOBACK READ AT "
    "END NOT AND OR INVALID KEY WS-A WS-B WS-T PARA-1 'X' \"Y\" 1 0 12.5 "
    "SPACES ZERO HIGH-VALUES . EXEC SQL CICS END-EXEC STRING UNSTRING "
    "DELIMITED SIZE INTO INITIALIZE SET TRUE SEARCH END-PERFORM CONTINUE GO "
    "OF IN ALL INSPECT REPLACING TALLYING FOR CORRESPONDING ON EXCEPTION"
).split()

HEADER = (
    "       IDENTIFICATION DIVISION.\n"
    "       PROGRAM-ID. FUZZ.\n"
    "       DATA DIVISION.\n"
    "       WORKING-STORAGE SECTION.\n"
    "       01 WS-A PIC 9(4).\n"
    "       01 WS-B PIC X(4).\n"
    "       01 WS-T.\n"
    "          05 WS-E PIC X OCCURS 3.\n"
    "       PROCEDURE DIVISION.\n"
    "       PARA-1.\n"
)

CASES_PER_SEED = 40


def _sources(seed: int) -> list[str]:
    rng = random.Random(seed)
    sources = []
    for _ in range(CASES_PER_SEED):
        lines = [
            "           "
            + " ".join(rng.choice(WORDS) for _ in range(rng.randint(1, 10)))
            for _ in range(rng.randint(1, 8))
        ]
        sources.append(HEADER + "\n".join(lines) + "\n")
    return sources


@pytest.mark.parametrize("seed", range(5))
def test_random_procedure_divisions_never_raise(seed: int) -> None:
    for source in _sources(seed):
        # An error at end of input sits on the line after the last newline.
        last_line = source.count("\n") + 1
        for mode in (ErrorRecoveryMode.FAIL_FAST, ErrorRecoveryMode.COLLECT_ALL):
            result = parse(source, recovery=mode)
            for error in result.errors:
                assert error.line_number is None or (
                    1 <= error.line_number <= last_line
                ), (seed, source, error)
            if mode is ErrorRecoveryMode.COLLECT_ALL:
                assert result.ast is not None, (seed, source)
                # to_json() is json.dumps(to_dict()): it raises on any value
                # JSON cannot hold.
                assert json.loads(result.ast.to_json())["program_name"] == "FUZZ", (
                    seed,
                    source,
                )
