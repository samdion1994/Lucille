"""#557: ``lucille jcl deps`` lists the programs a launcher step runs.

A step whose ``PGM=`` is a launcher (IKJEFT01/1A/1B, DFSRRC00/02, BPXBATCH)
runs another program: ``RUN PROGRAM`` / ``CALL`` in its TSO commands, the
second field of an IMS batch region's PARM, BPXBATCH's ``PGM name``. deps
listed only the launcher; it now adds what ``step_launched_programs`` reads,
as ``lucille scan`` does, and lists each find in ``launched_programs``.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from lucille.jcl import api

pytestmark = pytest.mark.unit


def _deps(tmp_path: Path, text: str) -> dict[str, Any]:
    job = tmp_path / "JOB.jcl"
    job.write_text(text)
    (entry,) = api.deps([job])
    return entry


def _launched(entry: dict[str, Any]) -> list[tuple[str, str, str, str, str]]:
    return [
        (r["step"], r["launcher"], r["program"], r["via"], r["kind"])
        for r in entry["launched_programs"]
    ]


ISSUE_JOB = """\
//J1       JOB (A),'X'
//S1       EXEC PGM=IKJEFT01
//SYSTSIN  DD *
  DSN SYSTEM(DB2P)
  RUN PROGRAM(PAYROLL) PLAN(PAYPLAN) -
      LIB('PROD.LOAD')
  END
/*
//S2       EXEC PGM=DFSRRC00,PARM=(BMP,MYPGM,MYPSB)
//S3       EXEC PGM=BPXBATCH,PARM='PGM /u/bin/tool'
"""


def test_the_issue_job(tmp_path: Path) -> None:
    entry = _deps(tmp_path, ISSUE_JOB)
    assert entry["programs"] == [
        "BPXBATCH",
        "DFSRRC00",
        "IKJEFT01",
        "MYPGM",
        "PAYROLL",
        "TOOL",
    ]
    assert _launched(entry) == [
        ("S1", "IKJEFT01", "PAYROLL", "RUN PROGRAM", "program"),
        ("S2", "DFSRRC00", "MYPGM", "PARM", "program"),
        ("S3", "BPXBATCH", "TOOL", "PGM", "program"),
    ]
    # steps keep the launcher as coded; nothing else changes
    assert [s["program"] for s in entry["steps"]] == [
        "IKJEFT01",
        "DFSRRC00",
        "BPXBATCH",
    ]
    assert entry["warnings"] == []
    assert entry["program_references"] == []


@pytest.mark.parametrize("launcher", ["IKJEFT01", "IKJEFT1A", "IKJEFT1B"])
def test_tso_commands_in_systsin(tmp_path: Path, launcher: str) -> None:
    entry = _deps(
        tmp_path,
        "//J1       JOB 1\n"
        f"//S1       EXEC PGM={launcher}\n"
        "//SYSTSIN  DD *\n"
        "  DSN SYSTEM(DB2P)\n"
        "  RUN PROGRAM(RUNPGM) PLAN(P1)\n"
        "  CALL 'PROD.LOAD(CALLPGM)'\n"
        "  %MYEXEC\n"
        "  END\n"
        "/*\n",
    )
    assert entry["programs"] == sorted([launcher, "CALLPGM", "RUNPGM"])
    assert _launched(entry) == [
        ("S1", launcher, "RUNPGM", "RUN PROGRAM", "program"),
        ("S1", launcher, "CALLPGM", "CALL", "program"),
        ("S1", launcher, "MYEXEC", "EXEC", "exec"),
    ]


def test_tso_command_in_parm(tmp_path: Path) -> None:
    entry = _deps(
        tmp_path,
        "//J1       JOB 1\n//S1       EXEC PGM=IKJEFT01,PARM='RUN PROGRAM(PARMPGM)'\n",
    )
    assert entry["programs"] == ["IKJEFT01", "PARMPGM"]
    assert _launched(entry) == [("S1", "IKJEFT01", "PARMPGM", "RUN PROGRAM", "program")]


@pytest.mark.parametrize(
    ("parm", "program"),
    [
        ("(BMP,BMPPGM,BMPPSB)", "BMPPGM"),
        ("'DLI,DLIPGM,DLIPSB'", "DLIPGM"),
        ("(DBB,DBBPGM)", "DBBPGM"),
    ],
)
@pytest.mark.parametrize("launcher", ["DFSRRC00", "DFSRRC02"])
def test_ims_batch_region(
    tmp_path: Path, launcher: str, parm: str, program: str
) -> None:
    entry = _deps(tmp_path, f"//J1 JOB 1\n//S1 EXEC PGM={launcher},PARM={parm}\n")
    assert entry["programs"] == sorted([launcher, program])
    assert _launched(entry) == [("S1", launcher, program, "PARM", "program")]


def test_an_ims_message_region_names_no_program(tmp_path: Path) -> None:
    entry = _deps(tmp_path, "//J1 JOB 1\n//S1 EXEC PGM=DFSRRC00,PARM=(MSG,001)\n")
    assert entry["programs"] == ["DFSRRC00"]
    assert entry["launched_programs"] == []


@pytest.mark.parametrize(
    ("step", "launched"),
    [
        ("//S1 EXEC PGM=BPXBATCH,PARM='PGM /u/bin/tool -v'", ["TOOL"]),
        (
            "//S1 EXEC PGM=BPXBATCH\n//STDPARM DD *\nPGM /usr/lpp/app/APPMAIN\n/*",
            ["APPMAIN"],
        ),
        ("//S1 EXEC PGM=BPXBATCH,PARM='PGM /u/bin/my-tool'", []),  # no member name
        ("//S1 EXEC PGM=BPXBATCH,PARM='SH ls -l'", []),
    ],
)
def test_bpxbatch(tmp_path: Path, step: str, launched: list[str]) -> None:
    entry = _deps(tmp_path, f"//J1 JOB 1\n{step}\n")
    assert entry["programs"] == sorted(["BPXBATCH", *launched])
    assert [r["program"] for r in entry["launched_programs"]] == launched


PROC_JOB = """\
//J1       JOB 1
//DB2RUN   PROC MBR=DEFPGM
//TSO      EXEC PGM=IKJEFT01
//SYSTSIN  DD *
  RUN PROGRAM(INPROC) PLAN(P1)
/*
//IMS      EXEC PGM=DFSRRC00,PARM=(BMP,&MBR,PSB1)
//         PEND
//S1       EXEC DB2RUN,MBR=APPPGM
//S2       EXEC DB2RUN
//TSO.SYSTSIN DD *
  RUN PROGRAM(OVERRIDE) PLAN(P2)
/*
"""


def test_a_launcher_inside_a_proc(tmp_path: Path) -> None:
    entry = _deps(tmp_path, PROC_JOB)
    assert entry["programs"] == [
        "APPPGM",
        "DEFPGM",
        "DFSRRC00",
        "IKJEFT01",
        "INPROC",
        "OVERRIDE",
    ]
    assert _launched(entry) == [
        ("S1.TSO", "IKJEFT01", "INPROC", "RUN PROGRAM", "program"),
        ("S1.IMS", "DFSRRC00", "APPPGM", "PARM", "program"),
        ("S2.TSO", "IKJEFT01", "OVERRIDE", "RUN PROGRAM", "program"),
        ("S2.IMS", "DFSRRC00", "DEFPGM", "PARM", "program"),
    ]
    assert entry["procedures"] == ["DB2RUN"]
    assert entry["warnings"] == []


def test_an_unresolved_symbol_is_no_program(tmp_path: Path) -> None:
    entry = _deps(
        tmp_path,
        "//J1       JOB 1\n"
        "//P        PROC\n"
        "//IMS      EXEC PGM=DFSRRC00,PARM=(BMP,&MBR,PSB1)\n"
        "//         PEND\n"
        "//S1       EXEC P\n",
    )
    assert entry["programs"] == ["DFSRRC00"]
    assert entry["launched_programs"] == []
    assert any("MBR" in w for w in entry["warnings"])


def test_tso_commands_in_a_dataset_are_not_read(tmp_path: Path) -> None:
    entry = _deps(
        tmp_path,
        "//J1       JOB 1\n"
        "//S1       EXEC PGM=IKJEFT01\n"
        "//SYSTSIN  DD DSN=PROD.CNTL(PAYCMD),DISP=SHR\n",
    )
    assert entry["programs"] == ["IKJEFT01"]
    assert entry["launched_programs"] == []
    assert entry["warnings"] == [
        "step S1: IKJEFT01 reads its TSO commands from PROD.CNTL(PAYCMD); "
        "the programs they run are unknown"
    ]


@pytest.mark.parametrize(
    "systsin",
    [
        "//SYSTSIN  DD DUMMY",
        "//SYSTSIN  DD *\n/*",  # in-stream, but empty
        "//SYSTSIN  DD DSN=NULLFILE,DISP=SHR",
        "//SYSTSIN  DD DSN=&&CMDS,DISP=(OLD,PASS)",
    ],
    ids=["dummy", "empty-in-stream", "nullfile", "temporary"],
)
def test_a_systsin_that_names_no_dataset_gets_no_warning(
    tmp_path: Path, systsin: str
) -> None:
    entry = _deps(
        tmp_path, f"//J1       JOB 1\n//S1       EXEC PGM=IKJEFT01\n{systsin}\n"
    )
    assert entry["programs"] == ["IKJEFT01"]
    assert entry["launched_programs"] == []
    assert entry["warnings"] == []


def test_a_parm_program_beside_a_systsin_dataset_needs_no_warning(
    tmp_path: Path,
) -> None:
    entry = _deps(
        tmp_path,
        "//J1       JOB 1\n"
        "//S1       EXEC PGM=IKJEFT01,PARM='RUN PROGRAM(PARMPGM)'\n"
        "//SYSTSIN  DD DSN=PROD.CNTL(PAYCMD),DISP=SHR\n",
    )
    assert entry["programs"] == ["IKJEFT01", "PARMPGM"]
    assert entry["warnings"] == []


def test_a_job_without_launchers_has_an_empty_list(tmp_path: Path) -> None:
    entry = _deps(tmp_path, "//J1 JOB 1\n//S1 EXEC PGM=PAYROLL\n")
    assert entry["programs"] == ["PAYROLL"]
    assert entry["launched_programs"] == []


def test_cli(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    job = tmp_path / "J1.jcl"
    job.write_text(ISSUE_JOB)
    assert api.main(["deps", str(job)]) == 0
    entry = json.loads(capsys.readouterr().out)
    assert "PAYROLL" in entry["programs"]
    assert entry["launched_programs"][0] == {
        "step": "S1",
        "launcher": "IKJEFT01",
        "program": "PAYROLL",
        "via": "RUN PROGRAM",
        "kind": "program",
    }
