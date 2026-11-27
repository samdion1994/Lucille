"""The one resolver for the program a launcher step runs (R1).

``lucille.jcl.api.launched_programs`` replaced four copies (the COBOL JCL
model, field lineage, the ``dataset_users`` MCP tool, ``lucille scan``); this
pins the union of the spellings those copies accepted.
"""

from __future__ import annotations

import pytest

import lucille.jcl as jp
from lucille.jcl.api import (
    IMS_LAUNCHERS,
    LAUNCHERS,
    TSO_LAUNCHERS,
    USS_LAUNCHERS,
    LaunchedProgram,
    launched_programs,
    step_launched_programs,
)


def _names(program: str, **kwargs: object) -> list[tuple[str, str]]:
    return [(p.name, p.via) for p in launched_programs(program, **kwargs)]


def test_launcher_sets() -> None:
    assert {"IKJEFT01", "IKJEFT1A", "IKJEFT1B"} == TSO_LAUNCHERS
    assert {"DFSRRC00", "DFSRRC02"} == IMS_LAUNCHERS
    assert {"BPXBATCH"} == USS_LAUNCHERS
    assert TSO_LAUNCHERS | IMS_LAUNCHERS | USS_LAUNCHERS == LAUNCHERS


@pytest.mark.parametrize("launcher", sorted(TSO_LAUNCHERS))
@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("RUN PROGRAM(PAYDB2) PLAN(P)", "PAYDB2"),
        ("run program( paydb2 )", "PAYDB2"),
        ("RUN PROG(PAYDB2)", "PAYDB2"),
        ("RUN PROGR(PAYDB2)", "PAYDB2"),
        ("RUN PROGRA(PAYDB2)", "PAYDB2"),
        ("RUN PLAN(P) PROGRAM(PAYDB2)", "PAYDB2"),
        ("RUN PROGRAM('PAYDB2')", "PAYDB2"),
        ("DSN SYSTEM(DB2P)\nRUN PROGRAM(PAYDB2) -\n  PLAN(P)\nEND", "PAYDB2"),
    ],
)
def test_tso_run_program_spellings(launcher: str, text: str, expected: str) -> None:
    assert _names(launcher, control_text=text) == [(expected, "RUN PROGRAM")]


def test_tso_programs_in_order_each_once() -> None:
    text = "RUN PROGRAM(A1)\nRUN PROGRAM(B2)\nRUN PROGRAM(A1)\nCALL 'LIB(C3)'"
    assert _names("IKJEFT01", control_text=text) == [
        ("A1", "RUN PROGRAM"),
        ("B2", "RUN PROGRAM"),
        ("C3", "CALL"),
    ]


def test_tso_parm_is_read_as_commands() -> None:
    parm = "DSN SYSTEM(DB2P) RUN PROGRAM(PAYDB2) PLAN(P)"
    assert _names("IKJEFT1B", parm=parm) == [("PAYDB2", "RUN PROGRAM")]
    assert _names("IKJEFT01", parm=[parm]) == [("PAYDB2", "RUN PROGRAM")]


def test_tso_exec_is_an_exec_not_a_program() -> None:
    (found,) = launched_programs("IKJEFT01", control_text="%MYEXEC ARG")
    assert found == LaunchedProgram(name="MYEXEC", via="EXEC", kind="exec")


def test_tso_comment_and_literal_are_not_commands() -> None:
    text = "/* RUN PROGRAM(NOTME) */\nSEND 'RUN PROGRAM(NOTME)'"
    assert _names("IKJEFT01", control_text=text) == []


@pytest.mark.parametrize(
    "parm",
    [
        "BMP,LOANPMT,LOANPSB",
        "'BMP,LOANPMT,LOANPSB'",
        "(BMP,LOANPMT,LOANPSB)",
        "bmp,loanpmt,loanpsb",
        ["BMP", "LOANPMT", "LOANPSB"],
        ("BMP", "'LOANPMT'", "LOANPSB"),
    ],
)
def test_ims_batch_region_parm_spellings(parm: object) -> None:
    (found,) = launched_programs("DFSRRC00", parm=parm)
    assert found == LaunchedProgram(
        name="LOANPMT", via="PARM", region="BMP", psb="LOANPSB"
    )


@pytest.mark.parametrize("region", ["DLI", "DBB", "BMP"])
def test_ims_every_batch_region(region: str) -> None:
    assert _names("DFSRRC02", parm=f"{region},PGM1") == [("PGM1", "PARM")]


def test_ims_unresolved_region_symbol_may_be_batch() -> None:
    (found,) = launched_programs("DFSRRC00", parm="(&RGN,MYPGM,PSB)")
    assert (found.name, found.region, found.psb) == ("MYPGM", "&RGN", "PSB")
    assert _names("DFSRRC00", parm=",MYPGM") == [("MYPGM", "PARM")]


def test_tso_numbered_card_keeps_its_continuation() -> None:
    card = "  RUN PLAN(P) -".ljust(72) + "00000100"
    text = card + "\n  PROGRAM(X)"
    assert _names("IKJEFT01", control_text=text) == [("X", "RUN PROGRAM")]


@pytest.mark.parametrize(
    "parm", ["MSG,001002003004", "IFP,X", "BMP", "BMP,,PSB", "", None]
)
def test_ims_parm_naming_no_program(parm: object) -> None:
    assert launched_programs("DFSRRC00", parm=parm) == []


def test_bpxbatch() -> None:
    assert _names("BPXBATCH", parm="PGM /u/bin/myprog arg") == [("MYPROG", "PGM")]
    assert _names("BPXBATCH", parm="SH ls -l") == []
    # An in-stream STDPARM overrides PARM.
    assert _names("BPXBATCH", parm="PGM A", control_text="PGM B") == [("B", "PGM")]


def test_other_programs_launch_nothing() -> None:
    assert launched_programs("IEFBR14", parm="RUN PROGRAM(X)") == []
    assert launched_programs(None) == []


DECK = """\
//J        JOB (ACCT),'T',CLASS=A
//S1       EXEC PGM=IKJEFT01,PARM='RUN PROGRAM(FROMPARM)'
//SYSTSIN  DD *
  DSN SYSTEM(DB2P)
  RUN PROGRAM(PAYDB2) PLAN(PAYPLAN)
/*
//S2       EXEC PGM=DFSRRC00,PARM='DLI,IMSPGM,IMSPSB'
//S3       EXEC PGM=BPXBATCH,PARM='PGM /bin/x'
//STDPARM  DD *
PGM /u/prog/real
/*
//S4       EXEC PGM=BPXBATCH,PARM='PGM /bin/x'
//STDPARM  DD DSN=MY.PARMS,DISP=SHR
//S5       EXEC PGM=IEFBR14
"""


def test_step_launched_programs() -> None:
    job = jp.parse_jcl(DECK)
    found = {s.name: [p.name for p in step_launched_programs(s)] for s in job.steps}
    assert found == {
        "S1": ["FROMPARM", "PAYDB2"],
        "S2": ["IMSPGM"],
        "S3": ["REAL"],
        "S4": [],
        "S5": [],
    }


def test_profiles_agree_with_the_resolver() -> None:
    job = jp.parse_jcl(DECK)
    for step in job.steps:
        profile = jp.get_profile(step.program)
        if profile is None or step.program not in LAUNCHERS:
            continue
        assert profile.analyze(step).invoked_programs == [
            p.name for p in step_launched_programs(step)
        ], step.name
