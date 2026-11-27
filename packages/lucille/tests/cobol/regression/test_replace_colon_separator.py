"""#340: a colon is a separator for REPLACE, as in reference modification.

``_tokenize_text_words`` read ``POS:LEN`` as one text word, so
``REPLACE ==POS== BY ==WS-POS==`` skipped ``X(POS:LEN)`` while
``X(POS : LEN)`` and ``COPY ... REPLACING`` were replaced.
"""

from __future__ import annotations

import pytest

from lucille.cobol import parse_cobol
from lucille.cobol.analysis.compiler_checks import CompilerCheckAnalyzer
from lucille.cobol.preprocess.replace_statement import (
    _tokenize_text_words,
    apply_replace_statements,
)


def _apply(pairs: str, line: str) -> str:
    warnings: list[str] = []
    out = apply_replace_statements(
        f"REPLACE {pairs}.\n{line}\nREPLACE OFF.\n", warnings
    )
    assert warnings == []
    return out.split("\n")[1]


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("MOVE A(POS:LEN) TO B.", "MOVE A(WS-POS:WS-LEN) TO B."),
        ("MOVE A(POS : LEN) TO B.", "MOVE A(WS-POS : WS-LEN) TO B."),
        ("MOVE A(1:LEN) TO B.", "MOVE A(1:WS-LEN) TO B."),
        ("MOVE A(POS:) TO B.", "MOVE A(WS-POS:) TO B."),
        ("MOVE A(I POS:LEN) TO B.", "MOVE A(I WS-POS:WS-LEN) TO B."),
    ],
)
def test_names_around_a_colon_are_replaced(line, expected):
    assert _apply("==POS== BY ==WS-POS== ==LEN== BY ==WS-LEN==", line) == expected


def test_pattern_with_a_colon_matches_word_by_word():
    pairs = "==A(1:2)== BY ==B=="
    assert _apply(pairs, "MOVE A(1:2) TO C.") == "MOVE B TO C."
    assert _apply(pairs, "MOVE A ( 1 : 2 ) TO C.") == "MOVE B TO C."


def test_partial_word_tags_keep_their_colons():
    pairs = "==:PFX:== BY ==WS=="
    assert _apply(pairs, "MOVE :PFX:-A(:PFX:-I:2) TO B.") == "MOVE WS-A(WS-I:2) TO B."
    assert _apply(pairs, "MOVE X-:PFX:-Y TO B.") == "MOVE X-WS-Y TO B."


def test_colon_inside_a_literal_is_untouched():
    assert _apply("==POS== BY ==WS-POS==", "DISPLAY 'POS:LEN' POS.") == (
        "DISPLAY 'POS:LEN' WS-POS."
    )


@pytest.mark.parametrize(
    ("text", "words"),
    [
        ("A(POS:LEN)", ["A", "(", "POS", ":", "LEN", ")"]),
        (":TAG:-REC", [":TAG:-REC"]),
        ("X(:P:-I:3)", ["X", "(", ":P:-I", ":", "3", ")"]),
    ],
)
def test_text_words(text, words):
    assert [w[0] for w in _tokenize_text_words(text)] == words


_PROGRAM = (
    "       IDENTIFICATION DIVISION.\n"
    "       PROGRAM-ID. R1.\n"
    "       DATA DIVISION.\n"
    "       WORKING-STORAGE SECTION.\n"
    "       01 WS-REC   PIC X(20).\n"
    "       01 WS-POS   PIC 99 VALUE 1.\n"
    "       01 WS-LEN   PIC 99 VALUE 5.\n"
    "       01 OUT-X    PIC X(20).\n"
    "       REPLACE ==POS== BY ==WS-POS== ==LEN== BY ==WS-LEN==.\n"
    "       PROCEDURE DIVISION.\n"
    "           MOVE WS-REC(POS:LEN) TO OUT-X.\n"
    "           MOVE WS-REC(POS : LEN) TO OUT-X.\n"
    "           GOBACK.\n"
)


def test_issue_program_has_no_undefined_names():
    result = parse_cobol(_PROGRAM)
    assert result.success, result.errors
    report = CompilerCheckAnalyzer(["undefined-name"]).analyze(result.ast)
    assert report.to_dict()["findings"] == []
