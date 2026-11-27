"""Bugs the parser harness's command cases found in the CLI (CMD-J1..J4).

Each test is the smallest form of a ``cases/jcl/command-*`` case in
samdion1994/parser-harness.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from lucille.jcl import parse_jcl
from lucille.jcl.cli import main
from lucille.jcl.program_profiles import analyze_step

pytestmark = pytest.mark.unit


def test_dd_detail_shows_space_and_dcb_as_coded(tmp_path: Path, capsys) -> None:
    """CMD-J1: SPACE=(CYL,(5,1)) printed as SPACE=(CYL,5,1) (5 cylinders and
    a directory block), and the DCB summary dropped DSORG= and a model DCB."""
    path = tmp_path / "j.jcl"
    path.write_text(
        "//J JOB 1\n//S EXEC PGM=X\n"
        "//D DD DSN=A.B,DISP=(NEW,CATLG),SPACE=(CYL,(5,1)),"
        "DCB=(RECFM=FB,DSORG=PO)\n"
        "//E DD DSN=A.C,DISP=SHR,DCB=A.MODEL,SPACE=(TRK,(1,1,5),RLSE)\n"
    )
    assert main([str(path), "S.D"]) == 0
    assert main([str(path), "S.E"]) == 0
    out = capsys.readouterr().out
    assert "SPACE=(CYL,(5,1))" in out
    assert "DCB=(RECFM=FB,DSORG=PO)" in out
    assert "DCB=A.MODEL" in out
    assert "SPACE=(TRK,(1,1,5),RLSE)" in out


@pytest.mark.parametrize(
    ("sysin", "summary"),
    [
        ("  SORT FIELDS=(1,10,CH,A)\n", "SORT: sort/merge with 1 control clause"),
        (
            "  SORT FIELDS=(1,10,CH,A)\n  OUTREC FIELDS=(1,10)\n",
            "SORT: sort/merge with 2 control clauses",
        ),
        ("", "SORT with no recognised control statements"),
    ],
)
def test_sort_summary_counts_control_statements(sysin: str, summary: str) -> None:
    """CMD-J2: the input: / output: dataset notes were counted as clauses."""
    job = parse_jcl(
        "//J JOB 1\n//S1 EXEC PGM=SORT\n"
        "//SORTIN DD DSN=A.IN,DISP=SHR\n//SORTOUT DD DSN=A.OUT,DISP=OLD\n"
        "//SYSIN DD *\n" + sysin + "/*\n"
    )
    assert analyze_step(job.steps[0]).summary == summary


def test_external_proc_member_keeps_its_line_numbers(tmp_path: Path) -> None:
    """CMD-J3: the loader reads a JOB-less member behind a one-line JOB
    wrapper, and every line number came out one too high."""
    lib = tmp_path / "SYS1.PROCLIB"
    lib.mkdir()
    (lib / "P.jcl").write_text(
        "//P    PROC A=1\n//* NOTE\n//PS1  EXEC PGM=X\n"
        "//DD1  DD DSN=A.B,\n//         DISP=SHR\n//DD2  DD DUMMY\n"
    )
    job = parse_jcl(
        "//J JOB 1\n//S1 EXEC P\n", proc_base_path=tmp_path, enable_external_procs=True
    )
    proc = job.get_procedure("P")
    assert proc is not None and proc.line_number == 1
    step = proc.steps[0]
    assert step.line_number == 3
    assert [dd.line_number for dd in step.dd_statements] == [4, 6]
    exploded = job.explode().steps[0]
    assert [dd.line_number for dd in exploded.dd_statements] == [4, 6]


@pytest.mark.parametrize("fmt", ["dot", "mermaid"])
def test_directory_graph_format_without_the_lineage_word(
    tmp_path: Path, capsys, fmt: str
) -> None:
    """CMD-J4: 'lucille jcl analyze DIR [lineage] [dot|mermaid]': DIR mermaid was
    refused although lineage is the default query of a directory."""
    (tmp_path / "A.jcl").write_text(
        "//A JOB 1\n//S EXEC PGM=X\n//O DD DSN=X.Y,DISP=(NEW,CATLG)\n"
    )
    (tmp_path / "B.jcl").write_text(
        "//B JOB 1\n//S EXEC PGM=Y\n//I DD DSN=X.Y,DISP=SHR\n"
    )
    assert main([str(tmp_path), fmt]) == 0
    short = capsys.readouterr().out
    assert main([str(tmp_path), "lineage", fmt]) == 0
    assert short == capsys.readouterr().out
    assert "X.Y" in short


def test_lint_explode_puts_library_proc_findings_on_the_call(tmp_path: Path) -> None:
    """CMD-J5: a finding inside a PROC library member was reported against
    the job's file at the member's line, an unrelated statement of the job.
    It now sits on the EXEC that brings the PROC in (for a library PROC
    called from an in-stream PROC, on that EXEC inside the in-stream body);
    a DD the call adds keeps its own line."""
    from lucille.jcl.lint import lint_job

    lib = tmp_path / "SYS1.PROCLIB"
    lib.mkdir()
    (lib / "INNER.jcl").write_text(
        "//INNER PROC\n//IS EXEC PGM=X\n"
        "//ID DD DSN=A.B,DISP=(NEW,CATLG),SPACE=(TRK,1,RLSE),UNIT=SYSDA\n"
    )
    job = parse_jcl(
        "//J JOB 1,TIME=1,REGION=0M\n"
        "//OUTER PROC\n//OS EXEC INNER\n//    PEND\n"
        "//S1 EXEC OUTER\n"
        "//S2 EXEC INNER\n"
        "//IS.NEW DD DSN=C.D,DISP=(NEW,CATLG),SPACE=(TRK,1,RLSE),UNIT=SYSDA\n",
        proc_base_path=tmp_path,
        enable_external_procs=True,
    ).explode()
    unit = sorted(
        (f.line_number, f.message.split("'")[3])
        for f in lint_job(job)
        if f.error_code == "JCL-LINT-002"
    )
    assert unit == [(3, "S1.OS.IS"), (6, "S2.IS"), (7, "S2.IS")]
