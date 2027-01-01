"""#39: the COPY scan does no lexer work on text that holds no COPY word.

``strip_unexpanded_copy_statements`` runs on every standalone parse. Its old
prefilter (``"COPY" in source.upper()``) let ``COPYRIGHT`` comments and
``COPY`` inside literals through, and the lexer then tried a keyword match at
every word and separator run of the program.
"""

from __future__ import annotations

import pytest

from lucille.cobol.preprocess import copy_statement_parser, replace_statement
from lucille.cobol.preprocess.copy_statement_parser import CopyStatementLexer
from lucille.cobol.preprocess.replace_statement import (
    strip_unexpanded_copy_statements,
)

_NO_COPY_WORD = (
    "       IDENTIFICATION DIVISION.\n"
    "      *> COPYRIGHT 1985 ACME CORP\n"
    "       PROGRAM-ID. COPYPROG.\n"
    "       PROCEDURE DIVISION.\n"
    "           MOVE COPY-COUNT TO WS-COPYS\n"
    "           DISPLAY 'NO-COPY' MY-COPY\n"
    "           STOP RUN.\n"
)


def test_strip_skips_the_lexer_without_a_copy_word(monkeypatch):
    def _boom(*_args, **_kwargs):
        raise AssertionError("lexer must not run")

    monkeypatch.setattr(replace_statement, "CopyStatementLexer", _boom)
    warnings: list[str] = []
    assert strip_unexpanded_copy_statements(_NO_COPY_WORD, warnings) is _NO_COPY_WORD
    assert warnings == []


@pytest.mark.parametrize(
    "source",
    ["COPY A.\n", "       copy a.\n", "X.COPY A.\n", "MOVE 1 TO X\nCOPY A.\n"],
)
def test_strip_still_finds_a_copy_word(source):
    warnings: list[str] = []
    out = strip_unexpanded_copy_statements(source, warnings)
    assert "COPY" not in out.upper()
    assert len(out) == len(source)
    assert out.count("\n") == source.count("\n")
    assert [w.upper() for w in warnings] == [
        "COPY A WAS NOT EXPANDED; ITS CONTENT IS OMITTED FROM THE PARSED PROGRAM"
    ]


def test_lexer_tries_keywords_only_at_candidates(monkeypatch):
    calls = 0
    original = CopyStatementLexer._match_keyword

    def counting(self, keyword):
        nonlocal calls
        calls += 1
        return original(self, keyword)

    monkeypatch.setattr(CopyStatementLexer, "_match_keyword", counting)
    line = "           MOVE WS-B TO WS-C, ADD 1 TO WS-D; DISPLAY 'COPY' WS-E\n"
    source = line * 2000 + "           COPY LAST.\n"
    statements = CopyStatementLexer(source).tokenize_copy_statements()
    assert [s.member_name for s in statements] == ["LAST"]
    # One try for the COPY word, a few for its clauses; the 2,000 lines of
    # other words are never tried.
    assert calls < 20


@pytest.mark.parametrize(
    ("source", "members"),
    [
        ("COPY A.\n", ["A"]),
        ("  copy a.  Copy B.\n", ["a", "B"]),
        ("X.COPY A.\n", ["A"]),
        ("GOODCOPY. COPY-FILE. MY_COPY. COPY A.\n", ["A"]),
        ("DISPLAY \"COPY X.\" 'COPY Y.'\nCOPY A.\n", ["A"]),
        ("MOVE 1 TO X *> COPY X.\nCOPY A.\n", ["A"]),
        ("MOVE 1 TO X*>COPY X.\nCOPY A.\n", ["A"]),
        ("COPY A REPLACING ==COPY== BY ==X==.\nCOPY B.\n", ["A", "B"]),
        ("COPY A OF LIB.\n", ["A"]),
    ],
)
def test_lexer_finds_the_same_statements(source, members):
    statements = CopyStatementLexer(source).tokenize_copy_statements()
    assert [s.member_name for s in statements] == members


def test_sql_include_still_recognized():
    source = "MOVE INCLUDED TO X\nEXEC SQL INCLUDE SQLCA END-EXEC.\nCOPY A.\n"
    statements = CopyStatementLexer(source, sql_include=True).tokenize_copy_statements()
    assert [(s.member_name, s.sql_include) for s in statements] == [
        ("SQLCA", True),
        ("A", False),
    ]


@pytest.mark.parametrize(
    ("source", "members"),
    [
        # lowercase INCLUDE: the first-character prefilter must try the
        # candidate pattern at `i` as well as at `I`.
        ("EXEC SQL include SQLCA END-EXEC.\nCOPY A.\n", ["SQLCA", "A"]),
        # lowercase librarian / Panvalet forms.
        ("++include MEM1\ncopy A.\n", ["MEM1", "A"]),
        ("-inc MEM2\nCOPY B.\n", ["MEM2", "B"]),
    ],
)
def test_candidate_scan_finds_lowercase_first_chars(source, members):
    statements = CopyStatementLexer(source, sql_include=True).tokenize_copy_statements()
    assert [s.member_name for s in statements] == members


def test_module_patterns_are_compiled():
    assert copy_statement_parser._COPY_WORD_RE.search("x copy y")
    assert not copy_statement_parser._COPY_WORD_RE.search("COPYRIGHT MY-COPY")
