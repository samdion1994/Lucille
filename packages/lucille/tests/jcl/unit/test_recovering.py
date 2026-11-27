"""Statement-level recovery: ``parse_jcl_recovering`` and ``parse_deck``'s
``COLLECT_ALL`` mode."""

import pytest

from lucille.core.recovery import ErrorRecoveryMode
from lucille.jcl.api import (
    JCLParseError,
    SkippedStatement,
    parse_deck,
    parse_jcl_recovering,
)

pytestmark = pytest.mark.unit

BAD_JOB = """\
//BADJOB   JOB (ACCT)
//STEP1    EXEC PGM=GOODONE
//STEP2    EXEC PGM=TESTPGM,PARM='UNCLOSED
//STEP3    EXEC PGM=GOODTWO
//IN       DD DSN=PROD.IN,DISP=SHR
"""


class TestParseJclRecovering:
    def test_a_bad_statement_costs_only_itself(self) -> None:
        job, skipped = parse_jcl_recovering(BAD_JOB, enable_external_procs=False)
        assert [s.program for s in job.steps] == ["GOODONE", "GOODTWO"]
        (only,) = skipped
        assert isinstance(only, SkippedStatement)
        assert only.line == 3
        assert only.message and not only.message.startswith("Line")
        assert str(only.error).startswith("Line 3")
        # Line numbers after the skipped statement do not move.
        assert job.steps[1].dd_statements[0].line_number == 5

    def test_a_clean_job_skips_nothing(self) -> None:
        job, skipped = parse_jcl_recovering("//J JOB\n//S EXEC PGM=X\n")
        assert skipped == [] and job.steps[0].program == "X"

    def test_too_many_bad_statements_raise(self) -> None:
        text = "//J JOB\n" + "".join(f"//S{i} EXEC PGM=X,PARM='U\n" for i in range(60))
        with pytest.raises(JCLParseError):
            parse_jcl_recovering(text, enable_external_procs=False)

    def test_max_skipped_sets_the_limit(self) -> None:
        text = "//J JOB\n" + "".join(f"//S{i} EXEC PGM=X,PARM='U\n" for i in range(3))
        with pytest.raises(JCLParseError):
            parse_jcl_recovering(text, max_skipped=2, enable_external_procs=False)
        job, skipped = parse_jcl_recovering(
            text, max_skipped=3, enable_external_procs=False
        )
        assert len(skipped) == 3 and job.name == "J"

    def test_an_error_without_a_line_is_raised(self) -> None:
        with pytest.raises(JCLParseError):
            parse_jcl_recovering("//S1 EXEC PGM=X\n")


class TestSkippedExecKeepsItsDds:
    """#369: the DDs of a rejected EXEC never join the step before it."""

    JOB = (
        "//J1 JOB 1\n"
        "//S1 EXEC PGM=PGMA\n"
        "//IN1 DD DSN=A.INPUT,DISP=SHR\n"
        "//S2 EXEC PGM=PGMB,\n"
        "//   PARM='X,\n"
        "//   COND=(4,LT)\n"
        "//OUT2 DD DSN=B.MASTER,DISP=OLD\n"
        "//SYSIN DD *\n"
        "DATA FOR PGMB\n"
        "/*\n"
        "//S3 EXEC PGM=PGMC\n"
        "//IN3 DD DSN=C.INPUT,DISP=SHR\n"
    )

    def test_dds_of_the_skipped_step_are_skipped_too(self) -> None:
        job, skipped = parse_jcl_recovering(self.JOB, enable_external_procs=False)
        steps = {s.name: [d.name for d in s.dd_statements] for s in job.steps}
        assert steps == {"S1": ["IN1"], "S3": ["IN3"]}
        assert [s.line for s in skipped] == [4, 7, 8]
        assert "S2" in skipped[1].message and "line 4" in skipped[1].message
        assert job.steps[1].line_number == 11

    def test_a_skipped_exec_at_the_end_drops_its_dds(self) -> None:
        text = "\n".join(self.JOB.splitlines()[:7]) + "\n"
        job, skipped = parse_jcl_recovering(text, enable_external_procs=False)
        assert [(s.name, len(s.dd_statements)) for s in job.steps] == [("S1", 1)]
        assert [s.line for s in skipped] == [4, 7]

    def test_a_rejected_dd_takes_its_continuations_only(self) -> None:
        text = (
            "//J1 JOB 1\n"
            "//S1 EXEC PGM=PGMA\n"
            "//BAD DD DSN=A.B,\n"
            "//   VOL=SER='X,\n"
            "//   DISP=SHR\n"
            "//OK DD DSN=C.D,DISP=SHR\n"
        )
        job, skipped = parse_jcl_recovering(text, enable_external_procs=False)
        assert [d.name for d in job.steps[0].dd_statements] == ["OK"]
        assert [s.line for s in skipped] == [3]

    def test_dd_skips_do_not_count_toward_max_skipped(self) -> None:
        dds = "".join(f"//D{i} DD DSN=X.Y{i},DISP=SHR\n" for i in range(5))
        text = "//J JOB\n//S1 EXEC PGM=A\n//S2 EXEC PGM=B,PARM='U\n" + dds
        job, skipped = parse_jcl_recovering(
            text, max_skipped=1, enable_external_procs=False
        )
        assert len(skipped) == 6 and job.steps[0].dd_statements == []

    @pytest.mark.parametrize(
        ("records", "skipped_lines"),
        [
            (["//OUT1 OUTPUT CLASS=A"], [4, 7, 8]),
            (["//C1 CNTL", "//*PRINTDEV BUFNO=20", "// ENDCNTL"], [4, 7, 9, 10]),
            (["//  INCLUDE MEMBER=NOTFOUND"], [4, 7, 8]),
            (["// SET X=1"], [4, 8]),
        ],
        ids=["output", "cntl", "unresolved-include", "set"],
    )
    def test_in_step_statements_do_not_end_the_skipped_step(
        self, records: list[str], skipped_lines: list[int]
    ) -> None:
        # #385: the scan for the skipped step's DDs runs past statements that
        # may sit between a step's DDs.
        text = (
            "//J1 JOB 1\n//S1 EXEC PGM=PGMA\n//IN1 DD DSN=A.INPUT,DISP=SHR\n"
            "//S2 EXEC PGM=PGMB,\n//   PARM='X,\n//   COND=(4,LT)\n"
            + "".join(f"{r}\n" for r in records)
            + "//OUT2 DD DSN=B.MASTER,DISP=OLD\n//S3 EXEC PGM=PGMC\n"
        )
        job, skipped = parse_jcl_recovering(text, enable_external_procs=False)
        steps = {s.name: [d.name for d in s.dd_statements] for s in job.steps}
        assert steps == {"S1": ["IN1"], "S3": []}
        assert [s.line for s in skipped] == skipped_lines

    def test_a_set_inside_the_skipped_step_still_applies(self) -> None:
        text = (
            "//J1 JOB 1\n//S2 EXEC PGM=PGMB,PARM='X\n"
            "// SET HLQ=PROD\n//OUT2 DD DSN=B.MASTER,DISP=OLD\n"
            "//S3 EXEC PGM=PGMC\n//IN3 DD DSN=&HLQ..IN,DISP=SHR\n"
        )
        job, skipped = parse_jcl_recovering(text, enable_external_procs=False)
        assert [s.line for s in skipped] == [2, 4]
        assert job.steps[0].dd_statements[0].dataset_name == "PROD.IN"


class TestParseDeckRecovery:
    DECK = "//JOBA JOB\n//S1 EXEC PGM=A,PARM='U\n//S2 EXEC PGM=B\n//JOBB JOB\n//S1 EXEC PGM=C\n"

    def test_fail_fast_loses_the_job(self) -> None:
        jobs = parse_deck(self.DECK, enable_external_procs=False)
        assert jobs[0].job is None
        assert [e.line for e in jobs[0].errors] == [2]
        assert jobs[1].job is not None

    def test_collect_all_keeps_the_job_and_records_the_skip(self) -> None:
        jobs = parse_deck(
            self.DECK,
            error_recovery=ErrorRecoveryMode.COLLECT_ALL,
            enable_external_procs=False,
        )
        assert jobs[0].job is not None
        assert [s.program for s in jobs[0].job.steps] == ["B"]
        (error,) = jobs[0].errors
        assert error.line == 2 and error.error is not None
        assert jobs[1].job is not None and not jobs[1].errors

    def test_collect_all_gives_up_after_max_skipped(self) -> None:
        text = "//J JOB\n" + "".join(f"//S{i} EXEC PGM=X,PARM='U\n" for i in range(3))
        (only,) = parse_deck(
            text,
            error_recovery=ErrorRecoveryMode.COLLECT_ALL,
            max_skipped=2,
            enable_external_procs=False,
        )
        assert only.job is None
        # The two skipped statements and the error that stopped the job.
        assert [e.line for e in only.errors] == [2, 3, 4]


def test_profiling_is_refused() -> None:
    with pytest.raises(TypeError):
        parse_jcl_recovering("//J JOB\n", enable_profiling=True)
    with pytest.raises(TypeError):
        parse_deck("//J JOB\n", enable_profiling=True)
