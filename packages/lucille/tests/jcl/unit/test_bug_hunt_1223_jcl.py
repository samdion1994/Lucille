"""Regression tests for Wave 2 deep-hunt JCL fixes (2026-12-23)."""

from __future__ import annotations

import pytest

from lucille.jcl import (
    analyze_step,
    compute_feasible_paths,
    explode_job,
    failure_only_steps,
    parse_jcl,
)
from lucille.jcl.condition_parser import AbendCodeCondition, parse_condition
from lucille.jcl.program_profiles._launched import step_launched_programs
from lucille.jcl.program_profiles.idcams import idcams_command_uses
from lucille.jcl.rc_analysis import abend_only_steps
from lucille.jcl.utility_outputs import idcams_repro_links, utility_output_dds

pytestmark = pytest.mark.unit


def test_export_symlist_is_positional_and_replaces_prior_list() -> None:
    jcl = """\
//EXPJOB   JOB (ACCT),'EXP'
//         SET A=ONE,B=TWO
//S1       EXEC PGM=IEBGENER
//SYSIN    DD *,SYMBOLS=JCLONLY
A=&A B=&B
/*
//         EXPORT SYMLIST=(A)
//S2       EXEC PGM=IEBGENER
//SYSIN    DD *,SYMBOLS=JCLONLY
A=&A B=&B
/*
//         EXPORT SYMLIST=(B)
//S3       EXEC PGM=IEBGENER
//SYSIN    DD *,SYMBOLS=JCLONLY
A=&A B=&B
/*
"""
    parsed = parse_jcl(jcl)
    assert parsed.steps[0].dd_statements[0].inline_data == "A=&A B=&B"
    assert parsed.steps[1].dd_statements[0].inline_data == "A=ONE B=&B"
    assert parsed.steps[2].dd_statements[0].inline_data == "A=&A B=TWO"

    exploded = explode_job(parsed)
    assert exploded.steps[0].dd_statements[0].inline_data == "A=&A B=&B"
    assert exploded.steps[1].dd_statements[0].inline_data == "A=ONE B=&B"
    assert exploded.steps[2].dd_statements[0].inline_data == "A=&A B=TWO"


def test_export_symlist_positional_propagates_to_proc_steps() -> None:
    jcl = """\
//EXPPRC   JOB (ACCT),'EXPPRC'
//         SET A=ONE,B=TWO
//P1       PROC
//PS1      EXEC PGM=IEBGENER
//SYSIN    DD *,SYMBOLS=JCLONLY
A=&A B=&B
/*
//         PEND
//C1       EXEC P1
//         EXPORT SYMLIST=(A)
//C2       EXEC P1
//         EXPORT SYMLIST=(B)
//C3       EXEC P1
"""
    steps = explode_job(parse_jcl(jcl)).steps
    assert steps[0].dd_statements[0].inline_data == "A=&A B=&B"
    assert steps[1].dd_statements[0].inline_data == "A=ONE B=&B"
    assert steps[2].dd_statements[0].inline_data == "A=&A B=TWO"


def test_rc_condition_evaluates_false_for_abended_step() -> None:
    node = parse_condition("S1.ABEND AND S1.RC = 0")
    assert node is not None
    assert node.evaluate({"S1": (0, True)}) is False

    unqual = parse_condition("RC = 0")
    assert unqual is not None
    assert unqual.evaluate({"S1": (0, True)}) is False
    assert unqual.evaluate({"S1": (0, False), "S2": (8, True)}) is True

    jcl = """\
//ABRC     JOB (ACCT),'ABRC'
//S1       EXEC PGM=PGM1
//IF1      IF (S1.ABEND AND S1.RC = 0) THEN
//DEAD     EXEC PGM=PGM2
//         ENDIF
"""
    report = compute_feasible_paths(parse_jcl(jcl))
    assert "DEAD" in report.unreachable_steps


def test_exec_cond_even_does_not_suppress_job_cond() -> None:
    jcl = """\
//JCOND    JOB (ACCT),'JCOND',COND=(4,LT)
//S1       EXEC PGM=PGM1
//IF1      IF (S1.RC = 8) THEN
//S2       EXEC PGM=PGM2,COND=EVEN
//         ENDIF
//IF2      IF (S1.ABEND) THEN
//S3       EXEC PGM=RECOV,COND=EVEN
//         ENDIF
"""
    report = compute_feasible_paths(parse_jcl(jcl))
    assert "S2" in report.always_skipped
    assert "S3" not in report.always_skipped
    assert "S3" not in report.unreachable_steps


def test_failure_and_abend_only_steps_support_caret_tilde_not_and_value_first() -> None:
    jcl = """\
//FAIL4    JOB (ACCT),'F4'
//S1       EXEC PGM=PGM1
//IF1      IF (~S1.RUN) THEN
//CLN1     EXEC PGM=IDCAMS
//         ENDIF
//IF2      IF (^S1.ABEND) THEN
//OK1      EXEC PGM=PGM2
//         ELSE
//REC1     EXEC PGM=IDCAMS
//         ENDIF
//IF3      IF (0 < S1.RC) THEN
//CLN2     EXEC PGM=IDCAMS
//         ENDIF
//IF4      IF (0 NE S1.RC) THEN
//CLN3     EXEC PGM=IDCAMS
//         ENDIF
//IF5      IF (S1.ABENDCC >= U0100) THEN
//REC2     EXEC PGM=IDCAMS
//         ENDIF
"""
    job = parse_jcl(jcl)
    assert [s.name for s in failure_only_steps(job)] == [
        "CLN1",
        "REC1",
        "CLN2",
        "CLN3",
        "REC2",
    ]
    assert [s.name for s in abend_only_steps(job)] == ["REC1", "REC2"]


@pytest.mark.parametrize(
    ("expr", "expected_op", "expected_code"),
    [
        ("S1.ABENDCC >= U0100", "GE", "U0100"),
        ("S1.ABENDCC GT S0C4", "GT", "S0C4"),
        ("S1.ABENDCC <= U0999", "LE", "U0999"),
        ("S1.ABENDCC LT S806", "LT", "S806"),
        ("ABENDCC NE S0C7", "NE", "S0C7"),
    ],
)
def test_condition_parser_accepts_ordering_ops_on_abendcc(
    expr: str, expected_op: str, expected_code: str
) -> None:
    node = parse_condition(expr)
    assert isinstance(node, AbendCodeCondition)
    assert node.operator == expected_op
    assert node.code == expected_code
    assert node.negated is (expected_op == "NE")


def test_ikjeft01_reads_concatenated_systsin_inline_data() -> None:
    jcl = """\
//TSOCAT   JOB (ACCT),'TSOCAT'
//S1       EXEC PGM=IKJEFT01
//SYSTSIN  DD *
  DSN SYSTEM(DB2P)
/*
//         DD *
  RUN PROGRAM(MYCOBOL) PLAN(MYPLAN)
  END
/*
"""
    step = parse_jcl(jcl).steps[0]
    assert analyze_step(step).invoked_programs == ["MYCOBOL"]
    assert [p.name for p in step_launched_programs(step)] == ["MYCOBOL"]


def test_utility_profiles_follow_ddname_forward_reference_on_sysin() -> None:
    jcl = """\
//DDNJOB   JOB (ACCT),'DDN'
//S1       EXEC PGM=IDCAMS
//SYSIN    DD DDNAME=MYCARDS
//MYCARDS  DD *
  DELETE APP.OLD.DATA PURGE
/*
//S2       EXEC PGM=IDCAMS
//SYSIN    DD DDNAME=SELF
//SELF     DD DDNAME=SYSIN
"""
    job = parse_jcl(jcl)
    s1, s2 = job.steps
    assert "IDCAMS DELETE APP.OLD.DATA" in analyze_step(s1).notes
    assert idcams_command_uses(s1) == [("delete", "APP.OLD.DATA", "SYSIN", "DELETE")]
    # Cyclic DDNAME= must terminate cleanly without recursion error
    assert idcams_command_uses(s2) == []


def test_icetool_continuation_with_remark_intervening_comment_and_quoted_hyphen() -> (
    None
):
    jcl = """\
//ICECONT  JOB (ACCT),'ICE'
//S1       EXEC PGM=ICETOOL
//IN1      DD DSN=APP.IN,DISP=SHR
//OUT1     DD DSN=APP.OUT,DISP=(NEW,CATLG,DELETE)
//RPT1     DD SYSOUT=*
//TOOLIN   DD *
  COPY FROM(IN1) -  COPY MASTER TO OUT
       TO(OUT1)
  SORT FROM(IN1) -
* INTERVENING COMMENT
       TO(OUT1) USING(CTL1)
  DISPLAY FROM(IN1) LIST(RPT1) TITLE('A - B')
/*
"""
    step = parse_jcl(jcl).steps[0]
    notes = analyze_step(step).notes
    assert notes == [
        "COPY FROM(IN1) TO(OUT1)",
        "SORT FROM(IN1) TO(OUT1) USING(CTL1CNTL)",
        "DISPLAY FROM(IN1) LIST(RPT1)",
    ]
    assert set(utility_output_dds(step)) == {"OUT1", "RPT1"}


def test_idcams_alter_member_parens_end_else_do_and_repro_links() -> None:
    jcl = """\
//IDCBUG   JOB (ACCT),'IDC'
//S1       EXEC PGM=IDCAMS
//IN1      DD DSN=PROD.A,DISP=SHR
//OUT1     DD DSN=PROD.B,DISP=OLD
//SYSIN    DD *
  REPRO INFILE(IN1) OUTFILE(OUT1)
  ALTER APP.PDS(OLDMEM) NEWNAME(APP.PDS(NEWMEM))
  ALTER (APP.OLD.DS) NEWNAME(APP.NEW.DS)
  IF LASTCC > 0 THEN DO
    DELETE APP.FAIL.DS
  END ELSE DO
    DEFINE CLUSTER (NAME(APP.OK.VSAM))
  END
  DEFINE CLUSTER (NAME(APP.AFTER.VSAM))
/*
"""
    step = parse_jcl(jcl).steps[0]
    uses = idcams_command_uses(step)
    assert ("delete", "APP.PDS(OLDMEM)", "SYSIN", "ALTER") in uses
    assert ("write", "APP.PDS(NEWMEM)", "SYSIN", "ALTER NEWNAME") in uses
    assert ("delete", "APP.OLD.DS", "SYSIN", "ALTER") in uses
    assert ("write", "APP.NEW.DS", "SYSIN", "ALTER NEWNAME") in uses
    assert ("delete", "APP.FAIL.DS", "SYSIN", "DELETE (ON FAILURE)") in uses
    assert ("write", "APP.OK.VSAM", "SYSIN", "DEFINE CLUSTER") in uses
    assert ("write", "APP.AFTER.VSAM", "SYSIN", "DEFINE CLUSTER") in uses

    dd_sources, dsn_sources, dsn_keys = idcams_repro_links(step)
    assert dd_sources == {"OUT1": ["IN1"]}
    assert dsn_sources["APP.PDS(NEWMEM)"] == ["#ALTER1"]
    assert dsn_keys["APP.PDS(OLDMEM)"] == ["#ALTER1"]
    assert dsn_sources["APP.NEW.DS"] == ["#ALTER2"]
    assert dsn_keys["APP.OLD.DS"] == ["#ALTER2"]


def test_cond_even_reachable_on_abend_under_if_and_job_cond() -> None:
    from lucille.jcl.rc_analysis import always_bypassed_steps

    # Finding 8a: ELSE of IF (S1.RC >= 0) with COND=EVEN is reachable on abend,
    # whereas a sibling step without COND=EVEN/ONLY is flushed by z/OS.
    if_else_jcl = """\
//ABIF     JOB (ACCT),'ABIF'
//S1       EXEC PGM=PGM1
//IF1      IF (S1.RC >= 0) THEN
//S2       EXEC PGM=PGM2
//         ELSE
//S3       EXEC PGM=RECOV,COND=EVEN
//S4       EXEC PGM=FLUSHED
//         ENDIF
"""
    job_if = parse_jcl(if_else_jcl)
    report_if = compute_feasible_paths(job_if, include_abends=True)
    assert "S3" not in report_if.always_skipped
    assert "S4" in report_if.always_skipped
    bypassed_if = [s.name for s in always_bypassed_steps(job_if)]
    assert "S3" not in bypassed_if
    assert "S4" in bypassed_if

    # Finding 8b: JOB COND=(0,LE) + IF (NOT (S1.RC = 4)) + S2 COND=EVEN runs
    # when S1 abends (abended step has no RC, so JOB COND does not bypass S2).
    job_cond_jcl = """\
//ABJOB    JOB (ACCT),'ABJOB',COND=(0,LE)
//S1       EXEC PGM=PGM1
//IF1      IF (NOT (S1.RC = 4)) THEN
//S2       EXEC PGM=RECOV,COND=EVEN
//         ENDIF
"""
    job_cond = parse_jcl(job_cond_jcl)
    assert (
        "S2" not in compute_feasible_paths(job_cond, include_abends=True).always_skipped
    )
    assert (
        "S2"
        not in compute_feasible_paths(job_cond, include_abends=False).always_skipped
    )
    assert "S2" not in [s.name for s in always_bypassed_steps(job_cond)]


def test_export_inside_instream_proc_does_not_mutate_job_active_exported() -> None:
    jcl = """\
//EXPPRC2  JOB (ACCT),'EXPPRC2'
//         SET A=ONE,B=TWO
//         EXPORT SYMLIST=(A)
//P1       PROC
//         EXPORT SYMLIST=(B)
//PS1      EXEC PGM=IEBGENER
//         PEND
//S1       EXEC PGM=IEBGENER
//SYSIN    DD *,SYMBOLS=JCLONLY
A=&A B=&B
/*
"""
    parsed = parse_jcl(jcl)
    assert parsed.steps[0].dd_statements[0].inline_data == "A=ONE B=&B"


def test_sysin_known_follows_ddname_forward_references() -> None:
    from lucille.jcl.utility_outputs import _sysin_known

    jcl = """\
//SYSK     JOB (ACCT),'SYSK'
//S1       EXEC PGM=IDCAMS
//SYSIN    DD DDNAME=MYIN
//MYIN     DD *
  LISTCAT
/*
//S2       EXEC PGM=IDCAMS
//SYSIN    DD DDNAME=DUM
//DUM      DD DUMMY
//S3       EXEC PGM=IDCAMS
//SYSIN    DD DDNAME=EXT
//EXT      DD DSN=APP.CNTL(MEM),DISP=SHR
//S4       EXEC PGM=IDCAMS
//SYSIN    DD DDNAME=LOOP
//LOOP     DD DDNAME=SYSIN
"""
    s1, s2, s3, s4 = parse_jcl(jcl).steps
    assert _sysin_known(s1) is True
    assert _sysin_known(s2) is True
    assert _sysin_known(s3) is False
    assert _sysin_known(s4) is False


def test_idcams_alter_zero_space_parentheses() -> None:
    jcl = """\
//ALT0     JOB (ACCT),'ALT0'
//S1       EXEC PGM=IDCAMS
//SYSIN    DD *
  ALTER(APP.ZERO.OLD) NEWNAME(APP.ZERO.NEW)
/*
"""
    step = parse_jcl(jcl).steps[0]
    uses = idcams_command_uses(step)
    assert ("delete", "APP.ZERO.OLD", "SYSIN", "ALTER") in uses
    assert ("write", "APP.ZERO.NEW", "SYSIN", "ALTER NEWNAME") in uses
