"""#246: a ``*>`` comment inside a REPLACE statement is a separator.

``_ReplaceScanner`` skipped ``*>`` comments only between statements. One
after a pair, after ``REPLACE`` or before the period made the statement
unparseable, so every pair in it was dropped while the parse still reported
success.
"""

from __future__ import annotations

import pytest

from lucille.cobol import parse_cobol_with_expansion
from lucille.cobol.preprocess.replace_statement import (
    apply_replace_statements,
    find_replace_statement_spans,
)


@pytest.mark.parametrize(
    "statement",
    [
        "REPLACE ==A== BY ==B== *> c\n    ==X== BY ==Y==.",
        "REPLACE *> c\n    ==A== BY ==B==\n    ==X== BY ==Y==.",
        "REPLACE ==A== *> don't\n    BY ==B== ==X== BY ==Y==.",
        "REPLACE ==A== BY ==B==\n *> a full-line comment\n    ==X== BY ==Y==.",
        "REPLACE ==A== BY ==B== ==X== BY ==Y== *> last pair\n    .",
        "REPLACE LEADING ==A-== BY ==B-== *> prefix\n    ==X== BY ==Y==.",
    ],
)
def test_comment_inside_replace_statement_is_a_separator(statement):
    source = f"{statement}\nMOVE A TO X.\nMOVE A-1 TO X.\nREPLACE OFF.\n"
    warnings: list[str] = []
    out = apply_replace_statements(source, warnings)
    assert warnings == []
    assert "REPLACE" not in out
    assert "*>" not in out
    expected = "MOVE B-1 TO Y." if "LEADING" in statement else "MOVE B TO Y."
    assert expected in out


def test_statement_span_covers_the_comment():
    source = "REPLACE ==A== BY ==B== *> note\n    ==X== BY ==Y==. *> after\nMOVE A.\n"
    assert find_replace_statement_spans(source) == [
        (0, source.index("==Y==.") + len("==Y==."))
    ]


def test_replace_off_with_a_comment_is_recognized():
    source = "REPLACE ==A== BY ==B==.\nMOVE A.\nREPLACE *> stop\n OFF.\nMOVE A.\n"
    warnings: list[str] = []
    out = apply_replace_statements(source, warnings)
    assert warnings == []
    assert out.split("\n")[1] == "MOVE B."
    assert out.split("\n")[4] == "MOVE A."


def test_comment_inside_pseudo_text_is_read_as_before():
    # Inside pseudo-text a comment is no text word (#78), so ==A *> x==
    # finds A; the scanner change must not alter that.
    out = apply_replace_statements("REPLACE ==A *> x== BY ==B==.\nMOVE A *> x.\n")
    assert "MOVE B *> x." in out


_PROGRAM = (
    "       IDENTIFICATION DIVISION.\n"
    "       PROGRAM-ID. T.\n"
    "       DATA DIVISION.\n"
    "       WORKING-STORAGE SECTION.\n"
    "       REPLACE ==:PFX:== BY ==WS==      *> work-area prefix\n"
    "               ==:LEN:== BY ==10==.     *> field length\n"
    "       01 :PFX:-NAME PIC X(:LEN:).\n"
    "       PROCEDURE DIVISION.\n"
    "           DISPLAY :PFX:-NAME.\n"
    "           GOBACK.\n"
)


def test_commented_replace_applies_end_to_end():
    result = parse_cobol_with_expansion(_PROGRAM, "t.cbl", copybook_paths=[])
    assert result.success, result.errors
    # Only the notice that the set stays active to the end of the program.
    assert len(result.warnings) == 1
    assert "still active at end of source" in result.warnings[0]
    items = result.ast.find_all_by_type("CobolDataItem")
    assert [it.name for it in items] == ["WS-NAME"]
