"""#215: a ``*>`` comment inside a COPY statement is a separator.

The statement scan skipped ``*>`` comments only between statements. One
after the member name or between REPLACING pairs was read as an unexpected
token, and the COPY was dropped ("was NOT expanded") while the parse still
reported success.
"""

from __future__ import annotations

import pytest

from lucille.cobol import parse_cobol_with_expansion
from lucille.cobol.preprocess.copy_statement_parser import CopyStatementLexer
from lucille.cobol.preprocess.replace_statement import (
    strip_unexpanded_copy_statements,
)
from tests.cobol._builders import FAIL_FAST, parse


def _scan(source: str) -> tuple[list[tuple[str, list[tuple[str, str]]]], list[str]]:
    lexer = CopyStatementLexer(source)
    statements = lexer.tokenize_copy_statements()
    found = [
        (
            s.member_name,
            [(c.find_text, c.replace_text) for c in s.replacing_clauses or []],
        )
        for s in statements
    ]
    return found, lexer.warnings


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        (
            "COPY CUSTREC *> customer record\n    REPLACING ==:P:== BY ==WS==.\n",
            [("CUSTREC", [(":P:", "WS")])],
        ),
        (
            "COPY A *> don't\n    REPLACING ==X== BY ==Y==.\n",
            [("A", [("X", "Y")])],
        ),
        (
            "COPY A REPLACING ==X== BY ==Y== *> first pair\n    ==P== BY ==Q==.\n",
            [("A", [("X", "Y"), ("P", "Q")])],
        ),
        (
            "COPY A REPLACING *> pairs follow\n    ==X== BY ==Y==.\n",
            [("A", [("X", "Y")])],
        ),
        (
            "COPY A REPLACING ==X== *> it's\n    BY ==Y==.\n",
            [("A", [("X", "Y")])],
        ),
        (
            "COPY A *> no clauses\n    .\n",
            [("A", [])],
        ),
    ],
)
def test_comment_inside_copy_statement_is_a_separator(source, expected):
    found, warnings = _scan(source)
    assert found == expected
    assert warnings == []


def test_statement_span_covers_the_comment():
    source = "COPY A *> note\n    REPLACING ==X== BY ==Y==.\nMOVE 1 TO B.\n"
    (statement,) = CopyStatementLexer(source).tokenize_copy_statements()
    assert statement.original_text == source[: source.index("==Y==.") + 6]
    assert statement.end_index == len(statement.original_text)


def test_comment_text_inside_operands_is_unchanged():
    found, warnings = _scan("COPY A REPLACING ==*> X== BY '*> Y'.\n")
    assert found == [("A", [("*> X", "'*> Y'")])]
    assert warnings == []


_PROGRAM = (
    "       IDENTIFICATION DIVISION.\n"
    "       PROGRAM-ID. T.\n"
    "       DATA DIVISION.\n"
    "       WORKING-STORAGE SECTION.\n"
    "           COPY CUSTREC                       *> customer record\n"
    "               REPLACING ==:P:== BY ==WS==.\n"
    "       PROCEDURE DIVISION.\n"
    "           MOVE 'A' TO WS-ID\n"
    "           GOBACK.\n"
)


def test_commented_copy_expands(tmp_path):
    (tmp_path / "CUSTREC.cpy").write_text("       01 :P:-REC. 05 :P:-ID PIC X(5).\n")
    result = parse_cobol_with_expansion(_PROGRAM, "t.cbl", [str(tmp_path)])
    assert result.success, result.errors
    assert result.warnings == []
    names = [it.name for it in result.ast.find_all_by_type("CobolDataItem")]
    assert names == ["WS-REC", "WS-ID"]


def test_unexpanded_commented_copy_is_blanked():
    warnings: list[str] = []
    stripped = strip_unexpanded_copy_statements(_PROGRAM, warnings)
    assert "COPY" not in stripped
    assert "REPLACING" not in stripped
    # The notice every unexpanded COPY gets, not the dropped-statement one.
    assert warnings == [
        "COPY CUSTREC was not expanded; its content is omitted from the parsed program"
    ]
    result = parse(_PROGRAM, recovery=FAIL_FAST)
    assert not [w for w in result.warnings if "Unparsed tokens" in w]
