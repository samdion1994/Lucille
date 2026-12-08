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


TWO_UNITS = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. P1.
       DATA DIVISION.
       LINKAGE SECTION.
       01  LK-SPARE   PIC X.
       PROCEDURE DIVISION.
           GOBACK.
       END PROGRAM P1.
       IDENTIFICATION DIVISION.
       PROGRAM-ID. P2.
       DATA DIVISION.
       LINKAGE SECTION.
       01  LK-SPARE   PIC X.
       PROCEDURE DIVISION USING LK-SPARE.
           GOBACK.
       END PROGRAM P2.
"""


def test_using_of_another_program_does_not_hide_an_unused_item() -> None:
    # CodeRabbit on PR 133: USING names were collected from every unit.
    first, second = parse_cobol(TWO_UNITS).ast.program_units()
    [p1] = UnusedVariableAnalyzer().analyze(first).unused_items
    assert (p1.name, p1.in_using) == ("LK-SPARE", False)
    [p2] = UnusedVariableAnalyzer().analyze(second).unused_items
    assert (p2.name, p2.in_using) == ("LK-SPARE", True)


def test_overlapping_folders_list_each_program_once(tmp_path) -> None:
    # CodeRabbit on PR 133: `check calls src src/nested` read nested twice.
    import argparse

    from lucille.cobol.cli.commands.codebase import _program_files

    (tmp_path / "nested").mkdir()
    (tmp_path / "TOP.cbl").write_text("")
    (tmp_path / "nested" / "LOW.cbl").write_text("")
    args = argparse.Namespace(
        paths=[str(tmp_path), str(tmp_path / "nested")], extensions=None
    )
    found = sorted(
        p.replace("\\", "/").rsplit("/", 1)[-1] for p in _program_files(args)
    )
    assert found == ["LOW.cbl", "TOP.cbl"]
