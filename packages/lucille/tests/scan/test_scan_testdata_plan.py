"""`lucille.scan.testdata.plan`: what the planner reads from JCL."""

from __future__ import annotations

from lucille.scan.testdata import plan as planner


def test_a_repro_in_a_jcl_comment_is_no_load() -> None:
    """`//* REPRO INFILE(..) OUTFILE(..)` documents a step; it loads nothing."""
    text = (
        "//LOADJOB  JOB 1\n"
        "//STEP1    EXEC PGM=IDCAMS\n"
        "//* REPRO INFILE(INDD) OUTFILE(OUTDD)\n"
        "//INDD     DD DSN=A.FLAT,DISP=SHR\n"
        "//OUTDD    DD DSN=A.KSDS,DISP=SHR\n"
        "//SYSIN    DD *\n"
        "  LISTCAT ENTRIES(A.KSDS)\n"
        "/*\n"
    )
    by_job_step, _ = planner._step_texts(text)
    assert not planner._REPRO.findall(by_job_step[("LOADJOB", "STEP1")])

    live = text.replace(
        "  LISTCAT ENTRIES(A.KSDS)", "  REPRO INFILE(INDD) OUTFILE(OUTDD)"
    )
    by_job_step, _ = planner._step_texts(live)
    assert planner._REPRO.findall(by_job_step[("LOADJOB", "STEP1")]) == [
        ("INDD", "OUTDD")
    ]
