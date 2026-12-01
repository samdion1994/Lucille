"""Tests for symbolic PROC names, nested PROC SET propagation, and empty DLM=''."""

from __future__ import annotations

from pathlib import Path

from lucille.jcl import explode_job, parse_jcl
from lucille.jcl._source_scanner import merge_source_lines


class TestSymbolicProcNames:
    """EXEC &SUB resolves symbolic PROC names at job level and inside PROCs."""

    def test_symbolic_proc_name_inside_outer_proc(self) -> None:
        jcl = """\
//TESTJOB  JOB (ACCT),'TEST'
//INNER    PROC
//IS1      EXEC PGM=IEFBR14
//         PEND
//OUTER    PROC SUB=INNER
//OS1      EXEC &SUB
//         PEND
//S1       EXEC OUTER
"""
        job = parse_jcl(jcl)
        exploded = explode_job(job)
        assert len(exploded.steps) == 1
        assert exploded.steps[0].name == "S1.OS1.IS1"
        assert exploded.steps[0].program == "IEFBR14"

    def test_symbolic_proc_name_overridden_on_outer_exec(self) -> None:
        jcl = """\
//TESTJOB  JOB (ACCT),'TEST'
//PROCA    PROC
//SA       EXEC PGM=PGMA
//         PEND
//PROCB    PROC
//SB       EXEC PGM=PGMB
//         PEND
//OUTER    PROC SUB=PROCA
//CALLSUB  EXEC &SUB
//         PEND
//S1       EXEC OUTER,SUB=PROCB
"""
        job = parse_jcl(jcl)
        exploded = explode_job(job)
        assert len(exploded.steps) == 1
        assert exploded.steps[0].name == "S1.CALLSUB.SB"
        assert exploded.steps[0].program == "PGMB"

    def test_job_level_symbolic_proc_name_loads_external_proc(
        self, tmp_path: Path
    ) -> None:
        proclib = tmp_path / "MY.PROCLIB"
        proclib.mkdir()
        (proclib / "EXTPROC.jcl").write_text(
            "//EXTPROC  PROC\n//ES1      EXEC PGM=EXTPGM\n//         PEND\n",
            encoding="utf-8",
        )
        jcl = """\
//TESTJOB  JOB (ACCT),'TEST'
//JCLLIB   JCLLIB ORDER=(MY.PROCLIB)
//         SET SUB=EXTPROC
//S1       EXEC &SUB
"""
        job = parse_jcl(jcl, proc_base_path=tmp_path, strict_mode=True)
        assert job.steps[0].procedure == "EXTPROC"
        assert job.get_procedure("EXTPROC") is not None

        exploded = explode_job(job)
        assert len(exploded.steps) == 1
        assert exploded.steps[0].program == "EXTPGM"

    def test_job_level_symbolic_proc_name_redefined_set(self, tmp_path: Path) -> None:
        proclib = tmp_path / "MY.PROCLIB"
        proclib.mkdir()
        (proclib / "P1.jcl").write_text(
            "//P1       PROC\n//S1       EXEC PGM=PGM1\n//         PEND\n",
            encoding="utf-8",
        )
        (proclib / "P2.jcl").write_text(
            "//P2       PROC\n//S2       EXEC PGM=PGM2\n//         PEND\n",
            encoding="utf-8",
        )
        jcl = """\
//TESTJOB  JOB (ACCT),'TEST'
//JCLLIB   JCLLIB ORDER=(MY.PROCLIB)
//         SET SUB=P1
//STEP1    EXEC &SUB
//         SET SUB=P2
//STEP2    EXEC &SUB
"""
        job = parse_jcl(jcl, proc_base_path=tmp_path, strict_mode=True)
        assert [s.procedure for s in job.steps] == ["P1", "P2"]
        exploded = explode_job(job)
        assert [s.program for s in exploded.steps] == ["PGM1", "PGM2"]


class TestNestedProcSetPropagation:
    """// SET inside an outer PROC propagates to nested PROC calls."""

    def test_outer_proc_set_propagates_to_inner_proc(self) -> None:
        jcl = """\
//TESTJOB  JOB (ACCT),'TEST'
//INNER    PROC
//IS1      EXEC PGM=IEBGENER
//SYSUT1   DD DSN=&HLQ..DATA,DISP=SHR
//         PEND
//OUTER    PROC
//         SET HLQ=PROD
//OS1      EXEC INNER
//         PEND
//S1       EXEC OUTER
"""
        job = parse_jcl(jcl)
        exploded = explode_job(job)
        assert len(exploded.steps) == 1
        dd = exploded.steps[0].dd_statements[0]
        assert dd.dataset_name == "PROD.DATA"

    def test_outer_proc_set_redefinition_across_nested_calls(self) -> None:
        jcl = """\
//TESTJOB  JOB (ACCT),'TEST'
//INNER    PROC
//IS1      EXEC PGM=IEBGENER
//SYSUT1   DD DSN=&HLQ..DATA,DISP=SHR
//         PEND
//OUTER    PROC
//         SET HLQ=FIRST
//OS1      EXEC INNER
//         SET HLQ=SECOND
//OS2      EXEC INNER
//         PEND
//S1       EXEC OUTER
"""
        job = parse_jcl(jcl)
        exploded = explode_job(job)
        assert len(exploded.steps) == 2
        assert exploded.steps[0].dd_statements[0].dataset_name == "FIRST.DATA"
        assert exploded.steps[1].dd_statements[0].dataset_name == "SECOND.DATA"

    def test_outer_proc_set_referencing_outer_param_propagates(self) -> None:
        jcl = """\
//TESTJOB  JOB (ACCT),'TEST'
//INNER    PROC
//IS1      EXEC PGM=IEBGENER
//SYSUT1   DD DSN=&HLQ..FILE,DISP=SHR
//         PEND
//OUTER    PROC ENV=DEV
//         SET HLQ=&ENV..APP
//OS1      EXEC INNER
//         PEND
//S1       EXEC OUTER,ENV=PROD
"""
        job = parse_jcl(jcl)
        exploded = explode_job(job)
        assert exploded.steps[0].dd_statements[0].dataset_name == "PROD.APP.FILE"


class TestEmptyDlmInstream:
    """Empty DLM='' on DD * / DD DATA must not terminate in-stream data on line 1."""

    def test_dd_star_empty_dlm_preserves_instream_data(self) -> None:
        jcl = """\
//TESTJOB  JOB (ACCT),'TEST'
//S1       EXEC PGM=IEBGENER
//SYSIN    DD *,DLM=''
LINE ONE
LINE TWO
/*
//S2       EXEC PGM=IEFBR14
"""
        scanned = merge_source_lines(jcl)
        # Lines 4, 5, 6 (0-based indices 3, 4, 5) are in-stream data + terminator.
        assert {3, 4, 5}.issubset(scanned.inline_data_indices)

        job = parse_jcl(jcl)
        assert len(job.steps) == 2
        dd = job.steps[0].dd_statements[0]
        assert dd.inline_data == "LINE ONE\nLINE TWO"
        assert job.steps[1].program == "IEFBR14"

    def test_dd_star_empty_dlm_terminated_by_next_jcl_statement(self) -> None:
        jcl = """\
//TESTJOB  JOB (ACCT),'TEST'
//S1       EXEC PGM=IEBGENER
//SYSIN    DD *,DLM=''
DATA RECORD 1
DATA RECORD 2
//S2       EXEC PGM=IEFBR14
"""
        job = parse_jcl(jcl)
        assert len(job.steps) == 2
        dd = job.steps[0].dd_statements[0]
        assert dd.inline_data == "DATA RECORD 1\nDATA RECORD 2"
        assert job.steps[1].program == "IEFBR14"
