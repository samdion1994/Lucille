"""#197: ``lu scan`` on templated JCL hung in the analysis commands while
their memory grew. A templated JCL member (``//@jobname@ JOB``) that compiles a
program from in-stream data is JCL, not a COBOL program."""

from __future__ import annotations

from pathlib import Path

from lucille.workspace.agent.workspace import Workspace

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

PROGRAM = (
    "       IDENTIFICATION DIVISION.\n"
    "       PROGRAM-ID. REALPGM.\n"
    "       PROCEDURE DIVISION.\n"
    "           STOP RUN.\n"
)


def test_the_workspace_leaves_jcl_members_out_of_the_programs(tmp_path: Path) -> None:
    (tmp_path / "jcl").mkdir()
    (tmp_path / "jcl" / "COMPJOB").write_text(COMPILE_JOB)
    (tmp_path / "cbl").mkdir()
    (tmp_path / "cbl" / "PGM").write_text(PROGRAM)
    files = Workspace(tmp_path).program_files()
    assert [p.name for p in files] == ["PGM"]


def test_a_sequence_area_before_a_comment_keeps_the_program(tmp_path: Path) -> None:
    # ``//0001`` in columns 1-6 and ``*`` in column 7: a COBOL comment
    (tmp_path / "PGMX").write_text(
        "//0001* JOB DESCRIPTION: NIGHTLY UPDATE\n//0002* PROC NOTES\n" + PROGRAM
    )
    assert [p.name for p in Workspace(tmp_path).program_files()] == ["PGMX"]


def test_a_paragraph_after_a_sequence_area_keeps_the_program(tmp_path: Path) -> None:
    # ``//0001`` in columns 1-6, then the paragraph name ``PROC.``
    (tmp_path / "PGMY").write_text(PROGRAM + "//0001 PROC.\n           GOBACK.\n")
    assert [p.name for p in Workspace(tmp_path).program_files()] == ["PGMY"]
