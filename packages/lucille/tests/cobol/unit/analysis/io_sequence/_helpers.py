"""Helpers shared by the I/O sequence tests."""

from lucille.cobol.analysis.io_sequence import (
    IOSequenceAnalyzer,
    IOSequenceReport,
)
from lucille.cobol.models.ast_base import SourceLocation
from lucille.cobol.models.program import CobolDivision, CobolParagraph, CobolProgram
from lucille.cobol.models.statements.control import StopStatement
from lucille.cobol.models.statements.io import (
    IOCloseStatement,
    IOOpenStatement,
    IOReadStatement,
    IORewriteStatement,
    IOWriteStatement,
)

_LOC = SourceLocation(1, 1)


# ---------------------------------------------------------------------------
# AST builder helpers
# ---------------------------------------------------------------------------


def _make_program(*statements) -> CobolProgram:
    """Build a minimal CobolProgram with the given statements in a single paragraph."""
    prog = CobolProgram("TEST-PROG", _LOC)
    id_div = CobolDivision("IDENTIFICATION", _LOC)
    prog.add_division(id_div)
    proc_div = CobolDivision("PROCEDURE", _LOC)
    para = CobolParagraph("MAIN-LOGIC", _LOC)
    for stmt in statements:
        para.add_statement(stmt)
    proc_div.add_paragraph(para)
    prog.add_division(proc_div)
    return prog


def _open(file_name: str, mode: str = "INPUT") -> IOOpenStatement:
    stmt = IOOpenStatement(_LOC)
    stmt.set_open_mode(mode)
    stmt.add_file(file_name)
    return stmt


def _close(file_name: str) -> IOCloseStatement:
    stmt = IOCloseStatement(_LOC)
    stmt.add_file(file_name)
    return stmt


def _read(file_name: str) -> IOReadStatement:
    stmt = IOReadStatement(_LOC)
    stmt.set_file_name(file_name)
    return stmt


def _write(record_name: str, file_name: str | None = None) -> IOWriteStatement:
    stmt = IOWriteStatement(_LOC)
    stmt.set_record_name(record_name)
    if file_name:
        stmt.file_name = file_name
    return stmt


def _rewrite(record_name: str, file_name: str | None = None) -> IORewriteStatement:
    stmt = IORewriteStatement(_LOC)
    stmt.set_record_name(record_name)
    if file_name:
        stmt.file_name = file_name
    return stmt


def _stop() -> StopStatement:
    return StopStatement(_LOC)


def _analyze(*statements) -> IOSequenceReport:
    prog = _make_program(*statements)
    return IOSequenceAnalyzer().analyze(prog)


# Scan report 2026-11-16: false READ/WRITE_BEFORE_OPEN, DOUBLE_CLOSE and
# CLOSE_NOT_OPEN on programs built around a shared status check.
#
# The shape: every I/O is followed by ``PERFORM 80000-VERIFIER-CODE-GLOBAL
# THRU 80000-EXIT``, whose paragraph is ``IF code-ok GO TO 80000-EXIT`` then
# ``PERFORM 90000-TERMINER-ANORMALEMENT THRU 90000-EXIT``; the abort handler
# closes every file and ends the program.
#
# * The walk took the check's fall-through (the handler's STOP RUN) as the end
#   of the program and never resumed at the queued ``GO TO 80000-EXIT``: the
#   whole walk ended at the first check, and an IF arm that OPENed a file and
#   then checked the status was dropped as "ends the program", so the file
#   was never open on any path that reached the main loop's READ / WRITE.
# * The abort handler, reached from the wrap-up's own status check after the
#   normal CLOSE, or from a check before a later OPEN, reported its defensive
#   CLOSEs as DOUBLE_CLOSE / CLOSE_NOT_OPEN.

HEADER = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. DOBIMG0A.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT F01-PARAMETRE-PGM ASSIGN TO PARAM
               FILE STATUS IS WS-FS.
           SELECT F02-SORTIE ASSIGN TO SORTIE
               FILE STATUS IS WS-FS.
       DATA DIVISION.
       FILE SECTION.
       FD  F01-PARAMETRE-PGM.
       01  F01-ENR                PIC X(80).
       FD  F02-SORTIE.
       01  F02-ENR                PIC X(80).
       WORKING-STORAGE SECTION.
       01  WS-FS                  PIC XX.
       01  WS-FIN                 PIC X VALUE 'N'.
           88 FIN-PARAM           VALUE 'O'.
       01  WS-MODE                PIC X.
       PROCEDURE DIVISION.
"""
