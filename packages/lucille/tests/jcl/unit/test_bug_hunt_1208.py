"""Regression tests for the JCL findings of the 2026-12-08 bug hunt."""

from __future__ import annotations

import pytest

from lucille.jcl import build_lineage, parse_jcl
from lucille.jcl.parameter_validators import DISPValidator

pytestmark = pytest.mark.unit


def _edges(report) -> list[tuple[str, str]]:
    return [(d.producer, d.consumer) for d in report.dependencies]


def _lineage(**jobs: str):
    return build_lineage({name: parse_jcl(text) for name, text in jobs.items()})


def test_deleting_an_old_generation_is_no_whole_gdg_delete() -> None:
    # 1: a roll job deleting (-2) became a deleter of the GDG: a cycle.
    roll = (
        "//ROLL JOB 1\n//S1 EXEC PGM=ROLLPGM\n"
        "//OLDM DD DSN=PROD.MASTER.GDG(-2),DISP=(OLD,DELETE)\n"
        "//NEWM DD DSN=PROD.MASTER.GDG(+1),DISP=(NEW,CATLG)\n"
    )
    rpt = "//RPT JOB 1\n//S1 EXEC PGM=RPTPGM\n//IN DD DSN=PROD.MASTER.GDG(0),DISP=SHR\n"
    report = _lineage(ROLL=roll, RPT=rpt)
    assert _edges(report) == [("ROLL", "RPT")]
    assert report.cycles == []
    idcams = (
        "//ROLL JOB 1\n//S1 EXEC PGM=IDCAMS\n//SYSPRINT DD SYSOUT=*\n//SYSIN DD *\n"
        "  DELETE PROD.MASTER.GDG.G0001V00\n/*\n"
        "//S2 EXEC PGM=X\n//NEWM DD DSN=PROD.MASTER.GDG(+1),DISP=(NEW,CATLG)\n"
    )
    assert _lineage(ROLL=idcams, RPT=rpt).cycles == []


def test_idcams_define_keeps_the_steps_earlier_reads() -> None:
    # 2: DEFINE X erased REPRO IDS(X) and DELETE X before it (all on SYSIN).
    load = (
        "//LOAD JOB 1\n//S1 EXEC PGM=IDCAMS\n//SYSPRINT DD SYSOUT=*\n//SYSIN DD *\n"
        "  DEFINE CLUSTER (NAME(APP.CUST.KSDS) INDEXED KEYS(8 0))\n"
        "  REPRO IDS(APP.CUST.SEQ) ODS(APP.CUST.KSDS)\n/*\n"
    )
    reorg = (
        "//REORG JOB 1\n//S1 EXEC PGM=IDCAMS\n//SYSPRINT DD SYSOUT=*\n//SYSIN DD *\n"
        "  REPRO IDS(APP.CUST.KSDS) ODS(APP.CUST.UNLOAD)\n"
        "  DELETE APP.CUST.KSDS CLUSTER\n"
        "  DEFINE CLUSTER (NAME(APP.CUST.KSDS) INDEXED KEYS(8 0))\n"
        "  REPRO IDS(APP.CUST.UNLOAD) ODS(APP.CUST.KSDS)\n/*\n"
    )
    assert ("LOAD", "REORG") in _edges(_lineage(LOAD=load, REORG=reorg))


UTILS = """\
//UTILS    JOB 1
//COPY1    EXEC PGM=IEBCOPY
//INLIB    DD DSN=SRC.LOADLIB,DISP=SHR
//OUTLIB   DD DSN=PROD.LOADLIB,DISP=OLD
//SYSIN    DD *
  COPY OUTDD=OUTLIB,INDD=INLIB
/*
//TOOL1    EXEC PGM=ICETOOL
//IN1      DD DSN=SRC.DATA,DISP=SHR
//OUT1     DD DSN=PROD.VSAM.KSDS,DISP=OLD
//TOOLIN   DD *
  COPY FROM(IN1) TO(OUT1)
/*
//UPD      EXEC PGM=IEBUPDTE,PARM=MOD
//SYSUT1   DD DSN=PROD.PARMLIB,DISP=OLD
//SYSUT2   DD DSN=PROD.PARMLIB,DISP=OLD
//SYSIN    DD DATA
./ ADD NAME=MEMB
./ ENDUP
/*
//DSS      EXEC PGM=ADRDSSU
//TAPE     DD DSN=PROD.BACKUP.DUMP,DISP=OLD
//SYSIN    DD *
  DUMP DATASET(INCLUDE(PROD.DATA.**)) OUTDDNAME(TAPE)
/*
"""


@pytest.mark.parametrize(
    "dataset", ["PROD.LOADLIB", "PROD.VSAM.KSDS", "PROD.PARMLIB", "PROD.BACKUP.DUMP"]
)
def test_utility_output_dds_coded_old_are_writes(dataset: str) -> None:
    # 3: IEBCOPY OUTDD, ICETOOL TO(), IEBUPDTE SYSUT2, ADRDSSU OUTDDNAME.
    reader = f"//READER JOB 1\n//S1 EXEC PGM=R\n//D DD DSN={dataset},DISP=SHR\n"
    report = _lineage(UTILS=UTILS, READER=reader)
    assert ("UTILS", "READER") in _edges(report)
    assert ("READER", "UTILS") not in _edges(report)


def test_repro_through_a_backward_reference_and_print() -> None:
    # 4 and 6: REPRO INFILE(IN) with IN coded DSN=*.S1.NEWDD made a phantom
    # dataset; PRINT INDATASET(X) was no read of X.
    bkref = (
        "//BKREF JOB 1\n//S1 EXEC PGM=IEFBR14\n"
        "//NEWDD DD DSN=PROD.MASTER.FILE,DISP=(NEW,CATLG),UNIT=SYSDA,SPACE=(TRK,1)\n"
        "//S2 EXEC PGM=IDCAMS\n//IN DD DSN=*.S1.NEWDD,DISP=SHR\n"
        "//OUT DD DSN=PROD.COPY.FILE,DISP=SHR\n//SYSPRINT DD SYSOUT=*\n//SYSIN DD *\n"
        "  REPRO INFILE(IN) OUTFILE(OUT)\n  PRINT INDATASET(PROD.OTHER.FILE)\n/*\n"
    )
    deljob = (
        "//DELJOB JOB 1\n//S1 EXEC PGM=IDCAMS\n//SYSPRINT DD SYSOUT=*\n//SYSIN DD *\n"
        "  DELETE PROD.OTHER.FILE\n/*\n"
    )
    report = _lineage(BKREF=bkref, DELJOB=deljob)
    assert not any(k.startswith("*") for k in report.datasets)
    assert ("BKREF", "DELJOB") in _edges(report)
    readers = report.datasets["PROD.OTHER.FILE"].reader_jobs
    assert "BKREF" in readers


def test_same_job_rebuild_and_read_back_is_no_cycle() -> None:
    # 5: two jobs that each delete, recreate and read back a work file.
    def job(name: str) -> str:
        return (
            f"//{name} JOB 1\n//DEL EXEC PGM=IEFBR14\n"
            "//DD1 DD DSN=WORK.EXTRACT,DISP=(MOD,DELETE),UNIT=SYSDA,SPACE=(TRK,1)\n"
            "//EXT EXEC PGM=EXTRACT\n"
            "//OUT DD DSN=WORK.EXTRACT,DISP=(NEW,CATLG),UNIT=SYSDA,SPACE=(TRK,1)\n"
            "//RPT EXEC PGM=REPORT\n//IN DD DSN=WORK.EXTRACT,DISP=SHR\n"
        )

    report = _lineage(A=job("A"), B=job("B"))
    assert report.cycles == []
    assert _edges(report) == []


def test_utilities_query_word_and_disp_validation() -> None:
    # 8 and 9
    from lucille.jcl.validators import validate_dd_statement

    assert not DISPValidator.validate("(SHR,CATLG,DELETE,EXTRA)").is_valid
    job = parse_jcl("//J JOB 1\n//S1 EXEC PGM=X\n//D DD DSN=A.B,DISP=(BOGUS,KEEP)\n")
    dd = job.steps[0].dd_statements[0]
    messages = [e.message for e in validate_dd_statement(dd)]
    assert any("'(BOGUS,KEEP)'" in m for m in messages), messages


def test_file_utilities_query(tmp_path, capsys) -> None:
    # 8: `lu jcl analyze FILE utilities` said no step or DD named UTILITIES.
    from lucille.jcl.cli import main

    path = tmp_path / "UTILS.jcl"
    path.write_text(UTILS)
    assert main([str(path), "utilities"]) == 0
    assert "IEBCOPY" in capsys.readouterr().out


# -- review of PR 138 ---------------------------------------------------------

_MAKER = "//B JOB 1\n//S1 EXEC PGM=MAKE\n//OUT DD DSN={dsn},DISP=(NEW,CATLG)\n"


def test_reading_generation_zero_after_writing_plus_one_needs_its_maker() -> None:
    a = (
        "//A JOB 1\n//S1 EXEC PGM=W\n//OUT DD DSN=APP.HIST(+1),DISP=(NEW,CATLG)\n"
        "//S2 EXEC PGM=R\n//IN DD DSN=APP.HIST(0),DISP=SHR\n"
    )
    report = _lineage(A=a, B=_MAKER.format(dsn="APP.HIST(+1)"))
    assert ("B", "A") in _edges(report)


def test_an_append_then_read_still_needs_the_maker() -> None:
    a = (
        "//A JOB 1\n//S1 EXEC PGM=ADD\n//OUT DD DSN=APP.DATA,DISP=MOD\n"
        "//S2 EXEC PGM=R\n//IN DD DSN=APP.DATA,DISP=SHR\n"
    )
    assert ("B", "A") in _edges(_lineage(A=a, B=_MAKER.format(dsn="APP.DATA")))


def test_a_write_in_then_does_not_satisfy_a_read_in_else() -> None:
    a = (
        "//A JOB 1\n//CHK EXEC PGM=CHK\n"
        "//IF1 IF (CHK.RC = 0) THEN\n"
        "//S1 EXEC PGM=W\n//OUT DD DSN=APP.DATA,DISP=(NEW,CATLG)\n"
        "//    ELSE\n"
        "//S2 EXEC PGM=R\n//IN DD DSN=APP.DATA,DISP=SHR\n"
        "//    ENDIF\n"
    )
    assert ("B", "A") in _edges(_lineage(A=a, B=_MAKER.format(dsn="APP.DATA")))


def test_deleting_one_generation_follows_its_reader() -> None:
    deleter = (
        "//D JOB 1\n//S1 EXEC PGM=IDCAMS\n//SYSPRINT DD SYSOUT=*\n//SYSIN DD *\n"
        "  DELETE APP.HIST.G0001V00\n/*\n"
    )
    reader = "//R JOB 1\n//S1 EXEC PGM=R\n//IN DD DSN=APP.HIST.G0001V00,DISP=SHR\n"
    other = "//O JOB 1\n//S1 EXEC PGM=R\n//IN DD DSN=APP.HIST.G0002V00,DISP=SHR\n"
    edges = _edges(_lineage(D=deleter, R=reader, O=other))
    assert ("R", "D") in edges
    assert ("O", "D") not in edges


def test_a_quoted_to_in_icetool_report_text_is_no_output() -> None:
    from lucille.jcl.utility_outputs import utility_output_dds

    job = parse_jcl(
        "//T JOB 1\n//S1 EXEC PGM=ICETOOL\n//TOOLMSG DD SYSOUT=*\n"
        "//IN1 DD DSN=APP.IN,DISP=SHR\n//OUT1 DD DSN=APP.OUT,DISP=SHR\n"
        "//TOOLIN DD *\n"
        "  DISPLAY FROM(IN1) LIST(OUT1) ON(1,8,CH) HEADER('TO(IN1)')\n"
        "* COPY FROM(IN1) TO(IN1)\n"
        "  COPY FROM(IN1) TO(OUT1)\n/*\n"
    )
    (step,) = job.steps
    assert set(utility_output_dds(step)) == {"OUT1"}


def test_comment_markers_inside_literals_keep_the_statements_between() -> None:
    # Review: HEADER('/*') ... HEADER('*/') hid the COPY between them.
    from lucille.jcl.utility_outputs import utility_output_dds

    job = parse_jcl(
        "//T JOB 1\n//S1 EXEC PGM=ICETOOL\n//TOOLMSG DD SYSOUT=*\n"
        "//IN1 DD DSN=APP.IN,DISP=SHR\n//OUT1 DD DSN=APP.OUT,DISP=SHR\n"
        "//TOOLIN DD DATA,DLM=@@\n"
        "  DISPLAY FROM(IN1) LIST(IN1) ON(1,8,CH) HEADER('/*')\n"
        "  COPY FROM(IN1) TO(OUT1)\n"
        "  DISPLAY FROM(IN1) LIST(IN1) ON(1,8,CH) HEADER('*/')\n"
        "* COPY FROM(IN1) TO(IN1) 'QUOTE\n@@\n"
    )
    (step,) = job.steps
    assert set(utility_output_dds(step)) == {"OUT1"}


def test_deleting_then_recreating_a_generation_makes_no_cycle() -> None:
    # Review: D deletes G0001V00 then makes it again; R reads D's new copy.
    deleter = (
        "//D JOB 1\n//S1 EXEC PGM=IEFBR14\n"
        "//DD1 DD DSN=APP.HIST.G0001V00,DISP=(MOD,DELETE,DELETE)\n"
        "//S2 EXEC PGM=W\n"
        "//OUT DD DSN=APP.HIST.G0001V00,DISP=(NEW,CATLG,DELETE)\n"
    )
    reader = "//R JOB 1\n//S1 EXEC PGM=R\n//IN DD DSN=APP.HIST.G0001V00,DISP=SHR\n"
    edges = _edges(_lineage(D=deleter, R=reader))
    assert ("D", "R") in edges
    assert ("R", "D") not in edges


def test_a_read_in_the_other_branch_does_not_cancel_a_generation_delete() -> None:
    # review of PR 138: D deletes G0001V00 in THEN and reads it in ELSE;
    # the ELSE read came last in flattened order and cancelled R -> D.
    deleter = (
        "//D JOB 1\n//CHK EXEC PGM=CHK\n"
        "//IF1 IF (CHK.RC = 0) THEN\n"
        "//S1 EXEC PGM=IEFBR14\n"
        "//DD1 DD DSN=APP.HIST.G0001V00,DISP=(OLD,DELETE)\n"
        "//    ELSE\n"
        "//S2 EXEC PGM=R\n//IN DD DSN=APP.HIST.G0001V00,DISP=SHR\n"
        "//    ENDIF\n"
    )
    reader = "//R JOB 1\n//S1 EXEC PGM=R\n//IN DD DSN=APP.HIST.G0001V00,DISP=SHR\n"
    assert ("R", "D") in _edges(_lineage(D=deleter, R=reader))


def test_recreating_a_generation_in_both_branches_makes_no_cycle() -> None:
    # review of PR 138: D deletes G0001V00, then makes it again in THEN and
    # in ELSE; neither branch alone was on every path, so R -> D was added
    # beside D -> R and both jobs fell into a cycle.
    deleter = (
        "//D JOB 1\n//S1 EXEC PGM=IEFBR14\n"
        "//DD1 DD DSN=APP.HIST.G0001V00,DISP=(OLD,DELETE)\n"
        "//IF1 IF (S1.RC = 0) THEN\n"
        "//S2 EXEC PGM=W\n//OUT DD DSN=APP.HIST.G0001V00,DISP=(NEW,CATLG)\n"
        "//    ELSE\n"
        "//S3 EXEC PGM=W\n//OUT DD DSN=APP.HIST.G0001V00,DISP=(NEW,CATLG)\n"
        "//    ENDIF\n"
    )
    reader = "//R JOB 1\n//S1 EXEC PGM=R\n//IN DD DSN=APP.HIST.G0001V00,DISP=SHR\n"
    edges = _edges(_lineage(D=deleter, R=reader))
    assert ("D", "R") in edges and ("R", "D") not in edges
    # one branch only: the delete still orders after R
    one = deleter.replace(
        "//S3 EXEC PGM=W\n//OUT DD DSN=APP.HIST.G0001V00,DISP=(NEW,CATLG)\n",
        "//S3 EXEC PGM=X\n",
    )
    assert ("R", "D") in _edges(_lineage(D=one, R=reader))


def test_an_idcams_write_in_then_does_not_satisfy_a_read_in_else() -> None:
    # review of PR 138: IDCAMS command uses had no branch path, so a REPRO
    # in THEN looked unconditional to a read in ELSE.
    a = (
        "//A JOB 1\n//CHK EXEC PGM=CHK\n"
        "//IF1 IF (CHK.RC = 0) THEN\n"
        "//S1 EXEC PGM=IDCAMS\n//SYSPRINT DD SYSOUT=*\n"
        "//IN DD DSN=APP.SRC,DISP=SHR\n//OUT DD DSN=APP.DATA,DISP=SHR\n"
        "//SYSIN DD *\n  REPRO INFILE(IN) OUTFILE(OUT)\n/*\n"
        "//    ELSE\n"
        "//S2 EXEC PGM=R\n//IN DD DSN=APP.DATA,DISP=SHR\n"
        "//    ENDIF\n"
    )
    assert ("B", "A") in _edges(_lineage(A=a, B=_MAKER.format(dsn="APP.DATA")))


def test_an_idcams_define_in_then_with_only_sysin_keeps_its_branch() -> None:
    # review of PR 138: a step with no dataset DD recorded no branch path,
    # so DEFINE in THEN still looked unconditional to a read in ELSE.
    a = (
        "//A JOB 1\n//CHK EXEC PGM=CHK\n"
        "//IF1 IF (CHK.RC = 0) THEN\n"
        "//S1 EXEC PGM=IDCAMS\n//SYSPRINT DD SYSOUT=*\n"
        "//SYSIN DD *\n  DEFINE CLUSTER (NAME(APP.DATA) INDEXED)\n/*\n"
        "//    ELSE\n"
        "//S2 EXEC PGM=R\n//IN DD DSN=APP.DATA,DISP=SHR\n"
        "//    ENDIF\n"
    )
    assert ("B", "A") in _edges(_lineage(A=a, B=_MAKER.format(dsn="APP.DATA")))


def test_a_utility_output_coded_delete_on_a_generation_follows_its_reader() -> None:
    # review of PR 138: IEBGENER SYSUT2 DISP=(OLD,DELETE) on one generation
    # became a writer, so the delete ran before the generation's reader.
    deleter = (
        "//D JOB 1\n//S1 EXEC PGM=IEBGENER\n//SYSPRINT DD SYSOUT=*\n"
        "//SYSIN DD DUMMY\n//SYSUT1 DD DSN=APP.IN,DISP=SHR\n"
        "//SYSUT2 DD DSN=APP.HIST.G0001V00,DISP=(OLD,DELETE)\n"
    )
    reader = "//R JOB 1\n//S1 EXEC PGM=R\n//IN DD DSN=APP.HIST.G0001V00,DISP=SHR\n"
    edges = _edges(_lineage(D=deleter, R=reader))
    assert ("R", "D") in edges and ("D", "R") not in edges
