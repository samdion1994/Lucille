"""Seeded random PL/I statement soup: the parser returns, never raises.

Whatever the words, the parse returns a program with no errors, and the only
warnings it gives are an unterminated comment on a line of the input and a
stray ``=`` or ``*/`` ending a line where a statement may begin (#539). A crash would
escape as an exception instead. A failing case prints its seed.
"""

from __future__ import annotations

import random
import re

import pytest

from lucille.pl1 import parse_pl1

UNTERMINATED = re.compile(r"Unterminated block comment starting at line ([123])")
STRAY = re.compile(r"Stray '.'( '.')* between statements at line [123] ignored")

WORDS = (
    "PROC OPTIONS (MAIN) ; CALL FETCH RELEASE %INCLUDE ENTRY DCL DECLARE END DO "
    "WHILE TO BY IF THEN ELSE SELECT WHEN OTHERWISE X Y Z = 1 'A' /* */ ( ) , "
    "RETURNS EXTERNAL BUILTIN CHAR FIXED BIN"
).split()
CASES_PER_SEED = 60


@pytest.mark.parametrize("seed", range(5))
def test_random_statements_never_raise(seed: int) -> None:
    rng = random.Random(seed)
    for _ in range(CASES_PER_SEED):
        body = " ".join(rng.choice(WORDS) for _ in range(rng.randint(1, 20)))
        source = f"P: PROC OPTIONS(MAIN);\n {body}\nEND P;\n"
        result = parse_pl1(source)
        assert type(result.ast).__name__ == "PL1Program", (seed, source)
        assert result.errors == [], (seed, source)
        for warning in result.warnings:
            assert UNTERMINATED.fullmatch(warning) or STRAY.fullmatch(warning), (
                seed,
                source,
                warning,
            )
