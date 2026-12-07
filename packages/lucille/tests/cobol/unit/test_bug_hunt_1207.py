"""Regression tests for the COBOL findings of the 2026-12-07 bug hunt."""

from __future__ import annotations

from lucille.cobol.analysis.dead_code import DeadCodeAnalyzer
from lucille.cobol.analysis.redundancy import RedundancyAnalyzer
from lucille.cobol.analysis.unused_variables import UnusedVariableAnalyzer
from lucille.cobol.deps import program_deps
from lucille.cobol.parser import parse_cobol

FREE = (
    ">>SOURCE FORMAT FREE\nIDENTIFICATION DIVISION.\nPROGRAM-ID. F4.\n"
    'DATA DIVISION.\nWORKING-STORAGE SECTION.\ncopy "CPYQ.cpy".\n'
    "COPY CPYR.\ncopy 'cpys'.\nPROCEDURE DIVISION.\n    CALL \"freesub\".\n"
    "    GOBACK.\n"
)


def test_free_format_copies_and_calls_in_deps() -> None:
    # S2: a directive from column 1; the member named without its suffix.
    deps = program_deps(FREE, "F4.cbl")
    assert deps["copybooks"] == ["CPYQ", "CPYR", "CPYS"]
    assert deps["calls"] == ["FREESUB"]


USING = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. U1.
       DATA DIVISION.
       LINKAGE SECTION.
       01  LK-IOPCB   PIC X.
       01  LK-DBPCB   PIC X(10).
       01  LK-SPARE   PIC X.
       PROCEDURE DIVISION USING LK-IOPCB LK-DBPCB.
           DISPLAY LK-DBPCB
           PERFORM A-PARA THRU A-EXIT
           GOBACK.
       A-PARA.
           STOP RUN.
       A-EXIT.
           EXIT.
"""


def test_using_parameters_and_thru_ends_are_flagged() -> None:
    # S3 / S6: named in USING; the end of a PERFORM ... THRU range.
    ast = parse_cobol(USING).ast
    unused = {
        i.name: i.in_using for i in UnusedVariableAnalyzer().analyze(ast).unused_items
    }
    assert unused == {"LK-IOPCB": True, "LK-SPARE": False}
    dead = {i.name: i.thru_end for i in DeadCodeAnalyzer().analyze(ast).dead_items}
    assert dead == {"A-EXIT": True}
    redundancy = RedundancyAnalyzer().analyze(ast)
    assert [i.name for i in redundancy.unused_items] == ["LK-SPARE"]
