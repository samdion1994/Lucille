"""#557: ``lucille jcl deps`` and ``lucille scan`` list the same programs for a
job whose steps run launchers (IKJEFT01/1A/1B, DFSRRC00/02, BPXBATCH), PROC
steps included: both read them with ``lucille.jcl.api.step_launched_programs``.
"""

from __future__ import annotations

from pathlib import Path

from lucille.jcl import api as jcl_api
from lucille.scan import jcl as scan_jcl

LAUNCHERS_JOB = """\
//LAUNCH   JOB 1
//DB2RUN   PROC MBR=DEFPGM
//TSO      EXEC PGM=IKJEFT1B
//SYSTSIN  DD *
  RUN PROGRAM(INPROC) PLAN(P1)
/*
//IMS      EXEC PGM=DFSRRC00,PARM=(BMP,&MBR,PSB1)
//         PEND
//T1       EXEC PGM=IKJEFT01
//SYSTSIN  DD *
  DSN SYSTEM(DB2P)
  RUN PROGRAM(PAYROLL) PLAN(PAYPLAN) -
      LIB('PROD.LOAD')
  CALL 'PROD.LOAD(CALLPGM)'
  %MYEXEC
  END
/*
//T2       EXEC PGM=IKJEFT1A,PARM='RUN PROGRAM(PARMPGM)'
//T3       EXEC PGM=IKJEFT01
//SYSTSIN  DD DSN=PROD.CNTL(PAYCMD),DISP=SHR
//T4       EXEC PGM=IKJEFT01
//SYSTSIN  DD DUMMY
//T5       EXEC PGM=IKJEFT01
//SYSTSIN  DD *
/*
//T6       EXEC PGM=IKJEFT01
//SYSTSIN  DD DSN=NULLFILE,DISP=SHR
//I1       EXEC PGM=DFSRRC00,PARM=(BMP,BMPPGM,BMPPSB)
//I2       EXEC PGM=DFSRRC02,PARM='DLI,DLIPGM,DLIPSB'
//I3       EXEC PGM=DFSRRC00,PARM=(MSG,001)
//B1       EXEC PGM=BPXBATCH,PARM='PGM /u/bin/tool'
//B2       EXEC PGM=BPXBATCH,PARM='PGM /u/bin/my-tool'
//B3       EXEC PGM=BPXBATCH
//STDPARM  DD *
PGM /usr/lpp/app/APPMAIN
/*
//P1       EXEC DB2RUN,MBR=APPPGM
//P2       EXEC DB2RUN
//TSO.SYSTSIN DD *
  RUN PROGRAM(OVERRIDE) PLAN(P2)
/*
//D1       EXEC PGM=PAYDIRECT
"""


def test_deps_and_scan_list_the_same_launched_programs(tmp_path: Path) -> None:
    path = tmp_path / "LAUNCH.jcl"
    path.write_text(LAUNCHERS_JOB)
    (deps,) = jcl_api.deps([path])
    scan_rows = scan_jcl.extract_job(
        LAUNCHERS_JOB, "LAUNCH.jcl", "LAUNCH", {}
    ).connections
    rows = [r for r in scan_rows if r.type == "executes"]
    scan_programs = {r.target_name for r in rows if r.target_kind == "program"}
    assert set(deps["programs"]) == scan_programs
    scan_launched = {
        (r.detail["step"], r.target_name, r.target_kind)
        for r in rows
        if str(r.detail.get("via", "")).split(" ", 1)[0] in jcl_api.LAUNCHERS
    }
    deps_launched = {
        (r["step"], r["program"], r["kind"]) for r in deps["launched_programs"]
    }
    assert deps_launched == scan_launched
    assert deps_launched == {
        ("T1", "PAYROLL", "program"),
        ("T1", "CALLPGM", "program"),
        ("T1", "MYEXEC", "exec"),
        ("T2", "PARMPGM", "program"),
        ("I1", "BMPPGM", "program"),
        ("I2", "DLIPGM", "program"),
        ("B1", "TOOL", "program"),
        ("B3", "APPMAIN", "program"),
        ("P1.TSO", "INPROC", "program"),
        ("P1.IMS", "APPPGM", "program"),
        ("P2.TSO", "OVERRIDE", "program"),
        ("P2.IMS", "DEFPGM", "program"),
    }
    # T3's commands are in a dataset: neither reads a program from it, and
    # both mark it alone as unread (T4-T6 name no dataset)
    assert not any(step == "T3" for step, _, _ in scan_launched)
    scan_unread = {
        r.detail["step_name"]
        for r in scan_rows
        if r.type == "reads_file" and r.detail.get("dd_name") == "SYSTSIN"
    } - {step for step, _, _ in scan_launched}
    assert scan_unread == {"T3"}
    assert deps["warnings"] == [
        "step T3: IKJEFT01 reads its TSO commands from PROD.CNTL(PAYCMD); "
        "the programs they run are unknown"
    ]
