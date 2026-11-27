"""Helpers shared by the ConstantFolder tests."""

from __future__ import annotations

from lucille.cobol.analysis.const_fold import ConstantFolder
from lucille.cobol.layout.program import ProgramLayoutIndex
from tests.cobol._builders import FAIL_FAST, parse

_HEADER = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. FOLDTEST.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-A                PIC 9(3).
       01  WS-B                PIC 9(3).
       01  WS-TOTAL            PIC 9(4).
       01  WS-SIGNED           PIC S9(3).
       01  WS-NAME             PIC X(5).
       01  WS-FLAG              PIC X.
"""


def _fold(procedure_body: str, extra_data: str = "", seed_values=None):
    source = _HEADER + extra_data + "       PROCEDURE DIVISION.\n" + procedure_body
    result = parse(source, recovery=FAIL_FAST, filename="t.cbl")
    assert result.ast is not None, result.errors
    assert result.errors == [], result.errors
    index = ProgramLayoutIndex.build(result.ast)
    return ConstantFolder().fold(result.ast, index, seed_values=seed_values)
