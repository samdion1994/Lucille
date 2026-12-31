"""Wave-4 regression tests for lucille.jcl utility profiles, db2_tables, and outputs."""

from __future__ import annotations

from lucille.jcl.db2_tables import db2_step_tables
from lucille.jcl.parser import parse_jcl
from lucille.jcl.program_profiles import analyze_step
from lucille.jcl.utility_outputs import utility_output_dds


def test_iebcopy_profile_resolves_ddname_forward_ref_and_concat_sysin() -> None:
    """IEBCOPYProfile resolves //SYSIN DD DDNAME=CTL and concatenated SYSIN."""
    jcl = """\
//IEBJOB   JOB (ACCT),'IEBCOPY'
//S1       EXEC PGM=IEBCOPY
//IN1      DD DSN=PROD.SRC1.PDS,DISP=SHR
//OUT1     DD DSN=PROD.DST1.PDS,DISP=SHR
//SYSIN    DD DDNAME=CTL
//CTL      DD *
  COPY OUTDD=OUT1,INDD=IN1
/*
//S2       EXEC PGM=IEBCOPY
//IN1      DD DSN=PROD.SRC1.PDS,DISP=SHR
//OUT1     DD DSN=PROD.DST1.PDS,DISP=SHR
//IN2      DD DSN=PROD.SRC2.PDS,DISP=SHR
//OUT2     DD DSN=PROD.DST2.PDS,DISP=SHR
//SYSIN    DD *
  COPY OUTDD=OUT1,INDD=IN1
/*
//         DD *
  COPY OUTDD=OUT2,INDD=IN2
/*
"""
    job = parse_jcl(jcl)
    s1, s2 = job.steps

    a1 = analyze_step(s1)
    assert a1 is not None
    assert "no SYSUT1/SYSUT2" not in a1.summary
    assert {ev.dd_name for ev in a1.dataset_events} == {"IN1", "OUT1"}
    assert "writes PROD.DST1.PDS" in a1.notes

    a2 = analyze_step(s2)
    assert a2 is not None
    assert {"IN1", "OUT1", "IN2", "OUT2"} <= {ev.dd_name for ev in a2.dataset_events}
    assert "writes PROD.DST1.PDS" in a2.notes
    assert "writes PROD.DST2.PDS" in a2.notes


def test_dsnutilb_profile_preserves_underscores_in_table_and_index_names() -> None:
    """DSNUTILBProfile preserves underscores in DB2 schema/table/index identifiers."""
    jcl = """\
//DB2JOB   JOB (ACCT),'DB2'
//S1       EXEC PGM=DSNUTILB,PARM='DB2P,LD1'
//SYSREC   DD DSN=PROD.CUST.IN,DISP=SHR
//SYSIN    DD *
  LOAD DATA INDDN SYSREC REPLACE INTO TABLE PROD_OWN.CUST_MASTER
  UNLOAD FROM TABLE APP_OWN.ORDER_LINES
  REBUILD INDEX (PROD_OWN.IX_CUST_01)
/*
"""
    job = parse_jcl(jcl)
    analysis = analyze_step(job.steps[0])
    assert analysis is not None
    assert "LOAD TABLE PROD_OWN.CUST_MASTER" in analysis.notes
    assert "UNLOAD TABLE APP_OWN.ORDER_LINES" in analysis.notes
    assert "REBUILD INDEX PROD_OWN.IX_CUST_01" in analysis.notes


def test_db2_step_tables_ignores_report_and_reorg_unload_option_lines() -> None:
    """Option lines like REPORT NO and REORG UNLOAD CONTINUE do not split statements."""
    jcl = """\
//LDJOB    JOB (ACCT),'LOAD'
//S1       EXEC PGM=DSNUTILB,PARM='DB2P,LD1'
//SYSREC   DD DSN=PROD.CUST.IN,DISP=SHR
//SYSIN    DD *
  LOAD DATA INDDN SYSREC REPLACE
    REPORT NO
    INTO TABLE PROD_OWN.CUST_MASTER
  REORG TABLESPACE DB1.TS1
    UNLOAD CONTINUE
    REPORT YES
  UNLOAD FROM TABLE APP_OWN.ORDER_LINES
    UNLDDN SYSREC01
/*
"""
    job = parse_jcl(jcl)
    tables = db2_step_tables(job.steps[0])
    assert any(
        t.table == "PROD_OWN.CUST_MASTER"
        and t.access == "write"
        and t.verb == "DSNUTILB LOAD"
        and t.dd == "SYSREC"
        for t in tables
    )
    assert any(
        t.table == "APP_OWN.ORDER_LINES"
        and t.access == "read"
        and t.verb == "DSNUTILB UNLOAD"
        and t.dd == "SYSREC01"
        for t in tables
    )


def test_utility_outputs_reorg_unload_options_classified_as_reorg() -> None:
    """REORG TABLESPACE with UNLOAD CONTINUE/PAUSE/ONLY is classified as REORG."""
    for opt in ("CONTINUE", "PAUSE", "ONLY", "EXTERNAL", "NONE"):
        jcl = f"""\
//REORGJ   JOB (ACCT),'REORG'
//S1       EXEC PGM=DSNUTILB,PARM='DB2P,RG1'
//SYSREC   DD DSN=PROD.REORG.UNLD,DISP=(NEW,CATLG,DELETE)
//SYSIN    DD *
  REORG TABLESPACE DB1.TS1
    UNLOAD {opt}
/*
"""
        job = parse_jcl(jcl)
        assert utility_output_dds(job.steps[0]) == {"SYSREC": "DSNUTILB REORG"}


def test_utility_outputs_standalone_unload_still_classified_as_unload() -> None:
    """Standalone DSNUTILB UNLOAD TABLESPACE/FROM TABLE remains DSNUTILB UNLOAD."""
    jcl = """\
//UNLDJ    JOB (ACCT),'UNLOAD'
//S1       EXEC PGM=DSNUTILB,PARM='DB2P,UL1'
//SYSREC   DD DSN=PROD.UNLD.OUT,DISP=(NEW,CATLG,DELETE)
//SYSIN    DD *
  UNLOAD FROM TABLE PROD_OWN.CUST_MASTER
/*
"""
    job = parse_jcl(jcl)
    assert utility_output_dds(job.steps[0]) == {"SYSREC": "DSNUTILB UNLOAD"}
