"""#197: ``lu scan`` on templated JCL hung in the analysis commands while
their memory grew. Programs stacked in one file with no END PROGRAM are separate
programs, not a chain each nested in the one before (time and memory grew
as their number squared)."""

from __future__ import annotations

from pathlib import Path

from lucille.cobol import parse_cobol
from lucille.cobol.analysis.recursion_risk import RecursionRiskAnalyzer
from lucille.cobol.preprocess.path_resolver import sniff_member


def _stacked(count: int, end_program: bool = False) -> str:
    lines: list[str] = []
    for k in range(count):
        lines += [
            "       IDENTIFICATION DIVISION.",
            f"       PROGRAM-ID. P{k}.",
            "       DATA DIVISION.",
            "       WORKING-STORAGE SECTION.",
            f"       01 F{k} PIC X(4).",
            "       PROCEDURE DIVISION.",
            f"           CALL 'P0' USING F{k}" if k else "           DISPLAY F0",
            "           GOBACK.",
        ]
        if end_program:
            lines.append(f"       END PROGRAM P{k}.")
    return "\n".join(lines) + "\n"


def test_stacked_programs_without_end_program_are_not_nested() -> None:
    ast = parse_cobol(_stacked(4)).ast
    units = ast.program_units()
    assert [u.program_name for u in units] == ["P0", "P1", "P2", "P3"]
    assert all(u.enclosing_program is None for u in units)


def test_a_closed_nested_program_keeps_its_container() -> None:
    source = (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. OUTER.\n"
        "       PROCEDURE DIVISION.\n"
        "           CALL 'INNER'.\n"
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. INNER.\n"
        "       PROCEDURE DIVISION.\n"
        "           GOBACK.\n"
        "       END PROGRAM INNER.\n"
        "       END PROGRAM OUTER.\n"
    )
    outer, inner = parse_cobol(source).ast.program_units()
    assert inner.enclosing_program is outer


def test_a_stacked_program_calling_the_first_is_no_container_call() -> None:
    ast = parse_cobol(_stacked(3)).ast
    for unit in ast.program_units()[1:]:
        risks = RecursionRiskAnalyzer().analyze(unit).risks
        assert not [r for r in risks if r.mechanism == "CALL"]


COMPILE_JOB = (
    "//@jobname@ JOB (@acct@),'COMPILE',CLASS=@class@\n"
    "//ST1 EXEC IGYWCL,PARM.COBOL='@opts@'\n"
    "//COBOL.SYSIN DD *\n"
    "       IDENTIFICATION DIVISION.\n"
    "       PROGRAM-ID. INLINE1.\n"
    "       PROCEDURE DIVISION.\n"
    "           STOP RUN.\n"
    "/*\n"
    "//LKED.SYSLMOD DD DSN=@hlq@.LOAD(INLINE1),DISP=SHR\n"
)


def test_a_templated_job_member_is_jcl_not_a_program(tmp_path: Path) -> None:
    job = tmp_path / "COMPJOB"
    job.write_text(COMPILE_JOB)
    assert sniff_member(str(job)) == "jcl"
    proc = tmp_path / "PRC"
    proc.write_text("//@procname@ PROC ENV=@env@\n//S1 EXEC PGM=X\n")
    assert sniff_member(str(proc)) == "proc"
