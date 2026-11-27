"""Findings from the parser-harness COBOL generator (GEN-C1).

GEN-C1: in free format, a file name that is the last operand of OPEN, CLOSE
or SORT ... USING / GIVING, alone on its line with the sentence's period
(``SORT S1 ... GIVING`` / ``F1.``), opened a paragraph ``F1`` with a
"statement missing its terminating period" warning. Free format has no Area
A, so only the name tells the operand from a paragraph header: a file name
declared by a SELECT is an operand, as a declared data name already was.
"""

from __future__ import annotations

from typing import Any

import pytest

from lucille.cobol import CobolParser, ErrorRecoveryMode

_HEAD = """\
IDENTIFICATION DIVISION.
PROGRAM-ID. GENC1.
ENVIRONMENT DIVISION.
INPUT-OUTPUT SECTION.
FILE-CONTROL.
SELECT F1 ASSIGN TO DD1.
SELECT F2 ASSIGN TO DD2.
SELECT S1 ASSIGN TO SORTWK1.
DATA DIVISION.
FILE SECTION.
FD F1.
01 F1-REC PIC X(10).
FD F2.
01 F2-REC PIC X(10).
SD S1.
01 S1-REC.
   05 S1-KEY PIC X(5).
   05 S1-DATA PIC X(5).
PROCEDURE DIVISION.
PARA-1.
"""


def _parse(procedure: str) -> Any:
    result = CobolParser(
        error_recovery=ErrorRecoveryMode.COLLECT_ALL, free_form=True
    ).parse(_HEAD + procedure + "PARA-2.\nGOBACK.\n")
    assert result.errors == []
    return result


def _paragraphs(result: Any) -> list[tuple[str, list[str]]]:
    return [
        (p.paragraph_name, [s.statement_type for s in p.statements])
        for p in result.ast.procedure_division.find_all_by_type("CobolParagraph")
    ]


@pytest.mark.parametrize(
    ("procedure", "verb"),
    [
        ("SORT S1 ON ASCENDING KEY S1-KEY USING F1 GIVING\nF2.\n", "SORT"),
        ("SORT S1 ON ASCENDING KEY S1-KEY USING\nF1 GIVING F2.\n", "SORT"),
        ("OPEN INPUT\nF1.\n", "OPEN"),
        ("OPEN INPUT F1 OUTPUT\nF2.\n", "OPEN"),
        ("CLOSE\nF1.\n", "CLOSE"),
        ("CLOSE F1\nF2.\n", "CLOSE"),
    ],
)
def test_file_name_on_the_last_line_of_a_sentence_is_an_operand(
    procedure: str, verb: str
) -> None:
    result = _parse(procedure)
    assert result.warnings == []
    assert _paragraphs(result) == [("PARA-1", [verb]), ("PARA-2", ["GOBACK"])]


def test_sort_giving_keeps_the_file_on_the_next_line() -> None:
    result = _parse("SORT S1 ON ASCENDING KEY S1-KEY USING F1 GIVING\nF2.\n")
    sort = result.ast.find_all_by_type("SortStatement")[0]
    assert sort.using_files == ["F1"]
    assert sort.giving_files == ["F2"]


def test_undeclared_name_after_a_missing_period_still_opens_a_paragraph() -> None:
    # The H9 recovery is unchanged for a name no SELECT declares.
    result = _parse("CLOSE F1\nPARA-1B.\n")
    assert [name for name, _ in _paragraphs(result)] == ["PARA-1", "PARA-1B", "PARA-2"]
    assert len(result.warnings) == 1
    assert "missing its terminating period" in result.warnings[0]
