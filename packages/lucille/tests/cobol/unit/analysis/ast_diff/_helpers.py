"""Helpers shared by the structural diff tests."""

from __future__ import annotations

from typing import Any

from lucille.cobol.analysis.ast_diff import DiffChange, DiffReport, ProgramDiffer
from lucille.cobol.models.program import CobolProgram
from tests.cobol._builders import FAIL_FAST, parse

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _parse(source: str) -> CobolProgram:
    result = parse(source, recovery=FAIL_FAST, filename="prog.cbl")
    assert result.ast is not None, result.errors
    return result.ast


def _diff(old_source: str, new_source: str, **kwargs: Any) -> DiffReport:
    return ProgramDiffer(**kwargs).diff(_parse(old_source), _parse(new_source))


def _kinds(report: DiffReport) -> list[str]:
    return [change.kind for change in report.changes]


def _of_kind(report: DiffReport, kind: str) -> list[DiffChange]:
    return [change for change in report.changes if change.kind == kind]


def _program(procedure: str, data: str = "", program_id: str = "DIFFPROG") -> str:
    """A minimal, parseable program with the given DATA/PROCEDURE bodies."""
    data_division = f"       DATA DIVISION.\n{data}" if data else ""
    return (
        "       IDENTIFICATION DIVISION.\n"
        f"       PROGRAM-ID. {program_id}.\n"
        f"{data_division}"
        "       PROCEDURE DIVISION.\n"
        f"{procedure}"
    )


_WS = (
    "       WORKING-STORAGE SECTION.\n"
    "       01  WS-A             PIC 9(5).\n"
    "       01  WS-B             PIC X(10).\n"
)
