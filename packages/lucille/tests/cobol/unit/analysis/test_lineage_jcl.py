"""DD -> dataset bindings from parsed JCL (``analysis.lineage_jcl``).

``bindings_from_jobs`` is duck-typed over lucille jcl's model, so most tests
feed it plain namespaces; the end-to-end test runs lucille jcl itself and is
skipped where it is not installed (lucille cobol does not depend on it).
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from lucille.cobol.analysis.lineage_jcl import (
    _sum_ranges,
    bindings_from_jobs,
    jobs_from_sources,
    load_jobs,
)

SAMPLES = Path(__file__).resolve().parents[2] / "samples" / "lineage"


def dd(name: str, dsn: str | None = None, data: str | None = None) -> NS:
    return NS(name=name, dataset_name=dsn, inline_data=data)


def step(program: str, *dds: NS, name: str = "S1") -> NS:
    return NS(name=name, program=program, dd_statements=list(dds))


def job(*steps: NS, name: str = "J1") -> NS:
    return NS(name=name, steps=list(steps))


class TestOrdinarySteps:
    def test_every_dsn_dd_is_bound_to_the_program(self) -> None:
        bindings, passthroughs = bindings_from_jobs(
            [job(step("PAYROLL", dd("IN", "A.B"), dd("OUT", "&&T"), dd("SYSOUT")))]
        )
        assert [(b.program, b.ddname, b.dataset, b.job) for b in bindings] == [
            ("PAYROLL", "IN", "A.B", "J1"),
            ("PAYROLL", "OUT", "&&T", "J1"),
        ]
        assert passthroughs == []

    def test_conditional_blocks_are_flattened(self) -> None:
        block = NS(
            then_steps=[step("P1", dd("A", "X.A"))],
            else_steps=[step("P2", dd("B", "X.B"))],
        )
        bindings, _ = bindings_from_jobs([job(block)])
        assert {b.program for b in bindings} == {"P1", "P2"}

    def test_tso_batch_binds_the_run_program(self) -> None:
        tso = step(
            "IKJEFT01",
            dd("SYSTSIN", data=" DSN SYSTEM(DB2P)\n RUN PROGRAM(ACCTUPD) PLAN(P)"),
            dd("ACCTIN", "PROD.ACCT"),
        )
        bindings, _ = bindings_from_jobs([job(tso)])
        assert [(b.program, b.ddname) for b in bindings] == [("ACCTUPD", "ACCTIN")]

    def test_tso_without_run_program_binds_nothing(self) -> None:
        bindings, _ = bindings_from_jobs([job(step("IKJEFT01", dd("X", "A")))])
        assert bindings == []

    @pytest.mark.parametrize(
        "parm",
        [
            "BMP,DEPTBMP,DEPTBPSB,,,,,,,,,,Y,N",
            ["DLI", "DEPTBMP", "DEPTBPSB"],
            "(DBB,DEPTBMP)",
            "'dli,deptbmp,deptbpsb'",
        ],
    )
    def test_ims_batch_binds_the_parm_program(self, parm: object) -> None:
        # DFSRRC00 is the IMS region controller: the application program is
        # the second PARM positional (DLI / DBB / BMP regions), and the
        # step's DDs are that program's files.
        ims = step("DFSRRC00", dd("DEPTIN", "PROD.DEPT.INPUT"))
        ims.parameters = {"PARM": parm}
        bindings, _ = bindings_from_jobs([job(ims)])
        assert [(b.program, b.ddname) for b in bindings] == [("DEPTBMP", "DEPTIN")]

    def test_ims_controller_without_program_parm_is_unchanged(self) -> None:
        ims = step("DFSRRC00", dd("X", "A"))
        ims.parameters = {"PARM": "MSG,,,,"}
        bindings, _ = bindings_from_jobs([job(ims)])
        assert [(b.program, b.ddname) for b in bindings] == [("DFSRRC00", "X")]

    def test_step_without_program_is_skipped(self) -> None:
        bindings, _ = bindings_from_jobs([job(step("", dd("X", "A")))])
        assert bindings == []


class TestUtilities:
    def test_sort_copy_with_sum(self) -> None:
        sort = step(
            "SORT",
            dd("SORTIN", "A.IN"),
            dd("SORTIN01", "A.IN2"),
            dd("SORTOUT", "A.OUT"),
            dd("SYSIN", data=" SORT FIELDS=(1,10,CH,A)\n SUM FIELDS=(20,7,ZD)"),
        )
        _, passthroughs = bindings_from_jobs([job(sort)])
        assert [(p.input, p.output, p.kind) for p in passthroughs] == [
            ("A.IN", "A.OUT", "copy"),
            ("A.IN2", "A.OUT", "copy"),
        ]
        assert passthroughs[0].aggregate_ranges == ((19, 7),)

    def test_sort_reformat_and_outfil(self) -> None:
        sort = step(
            "DFSORT",
            dd("SORTIN", "A.IN"),
            dd("OUT1", "A.OUT1"),
            dd("SYSIN", data=" SORT FIELDS=COPY\n OUTFIL FNAMES=OUT1,BUILD=(1,10)"),
        )
        _, passthroughs = bindings_from_jobs([job(sort)])
        assert [(p.output, p.kind) for p in passthroughs] == [("A.OUT1", "reformat")]

    def test_iebgener(self) -> None:
        gener = step("IEBGENER", dd("SYSUT1", "A"), dd("SYSUT2", "B"), dd("SYSIN"))
        _, passthroughs = bindings_from_jobs([job(gener)])
        assert [(p.input, p.output, p.kind) for p in passthroughs] == [
            ("A", "B", "copy")
        ]

    def test_iebgener_with_record_statement_reformats(self) -> None:
        gener = step(
            "IEBGENER",
            dd("SYSUT1", "A"),
            dd("SYSUT2", "B"),
            dd("SYSIN", data=" GENERATE MAXFLDS=1\n RECORD FIELD=(10,1,,1)"),
        )
        _, passthroughs = bindings_from_jobs([job(gener)])
        assert passthroughs[0].kind == "reformat"

    def test_idcams_repro_by_dd_and_by_name(self) -> None:
        idcams = step(
            "IDCAMS",
            dd("IN", "A.KSDS"),
            dd("OUT", "A.BACKUP"),
            dd(
                "SYSIN",
                data=" REPRO INFILE(IN) OUTFILE(OUT)\n"
                " REPRO INDATASET(A.ONE) OUTDATASET(A.TWO)",
            ),
        )
        _, passthroughs = bindings_from_jobs([job(idcams)])
        assert [(p.input, p.output) for p in passthroughs] == [
            ("A.KSDS", "A.BACKUP"),
            ("A.ONE", "A.TWO"),
        ]


class TestConcatenationAndOperands:
    def test_concatenated_dds_inherit_the_name_before_them(self) -> None:
        reader = step("READER", dd("INFILE", "PROD.ONE"), dd("", "PROD.TWO"))
        sort = step(
            "SORT",
            dd("SORTIN", "PROD.ONE"),
            dd("", "PROD.THREE"),
            dd("SORTOUT", "PROD.SORTED"),
            dd("SYSIN", data=" SORT FIELDS=(1,10,CH,A)"),
            name="S2",
        )
        bindings, passthroughs = bindings_from_jobs([job(reader, sort)])
        assert [(b.ddname, b.dataset) for b in bindings] == [
            ("INFILE", "PROD.ONE"),
            ("INFILE", "PROD.TWO"),
        ]
        assert [p.input for p in passthroughs] == ["PROD.ONE", "PROD.THREE"]

    def test_dummy_and_nullfile_bind_nothing(self) -> None:
        # lucille jcl keeps DUMMY as the first positional parameter.
        dummy = NS(
            name="OUT1",
            dataset_name="A.B",
            inline_data=None,
            parameters={"_pos_0": "DUMMY", "DSN": "A.B"},
        )
        writer = step("WRITER", dummy, dd("OUT2", "NULLFILE"), dd("OUT3", "A.C"))
        bindings, _ = bindings_from_jobs([job(writer)])
        assert [b.ddname for b in bindings] == ["OUT3"]

    def test_referback_names_the_earlier_dataset(self) -> None:
        writer = step("WRITER", dd("OUT", "A.B.C"), name="S1")
        reader = step("READER", dd("IN", "*.S1.OUT"), name="S2")
        bindings, _ = bindings_from_jobs([job(writer, reader)])
        assert ("READER", "IN", "A.B.C") in {
            (b.program, b.ddname, b.dataset) for b in bindings
        }

    def test_idcams_repro_operands_in_any_order(self) -> None:
        idcams = step(
            "IDCAMS",
            dd("IN", "A.IN"),
            dd("OUT", "A.OUT"),
            dd(
                "SYSIN",
                data="  REPRO OUTFILE(OUT) INFILE(IN)\n"
                "  REPRO -\n    INDATASET(B.IN) -\n    OUTDATASET(B.OUT)\n",
            ),
        )
        _, passthroughs = bindings_from_jobs([job(idcams)])
        assert [(p.input, p.output) for p in passthroughs] == [
            ("A.IN", "A.OUT"),
            ("B.IN", "B.OUT"),
        ]

    def test_keywords_inside_literals_are_not_reformats(self) -> None:
        sort = step(
            "SORT",
            dd("SORTIN", "C.IN"),
            dd("SORTOUT", "C.OUT"),
            dd(
                "SYSIN",
                data="  SORT FIELDS=(1,5,CH,A)\n  INCLUDE COND=(10,5,CH,EQ,C'BUILD')",
            ),
        )
        _, passthroughs = bindings_from_jobs([job(sort)])
        assert [(p.input, p.output, p.kind) for p in passthroughs] == [
            ("C.IN", "C.OUT", "copy")
        ]


@pytest.mark.parametrize(
    ("control", "expected"),
    [
        (" SUM FIELDS=(20,7,ZD)", ((19, 7),)),
        (" SUM FIELDS=(1,4,BI,9,8,PD)", ((0, 4), (8, 8))),
        (" SUM FIELDS=(1,4,9,8),FORMAT=ZD", ((0, 4), (8, 8))),
        (" SUM FIELDS=NONE", ()),
        (" SUM FIELDS=(NONE)", ()),
    ],
)
def test_sum_ranges(control, expected) -> None:
    assert _sum_ranges(control) == expected


def test_load_jobs_with_jcl_parser(tmp_path) -> None:
    procs = tmp_path / "proc"
    procs.mkdir()
    (procs / "RUNPGM.prc").write_text(
        "//RUNPGM   PROC\n//RUN      EXEC PGM=&PROG\n//INFILE   DD DSN=&DSN,DISP=SHR\n"
    )
    (tmp_path / "PROCJOB.jcl").write_text(
        "//PROCJOB  JOB (A),'X',CLASS=A\n"
        "//STEP1    EXEC RUNPGM,PROG=WRITER,DSN=PROD.TRAN.DAILY\n"
    )
    jobs, problems = load_jobs([SAMPLES / "FEEJOB.jcl", tmp_path], proc_path=procs)
    assert problems == []
    bindings, passthroughs = bindings_from_jobs(jobs)
    found = {(b.job, b.program, b.ddname, b.dataset) for b in bindings}
    assert ("FEEJOB", "READER", "FEEIN", "PROD.FEE.SUMMARY(+1)") in found
    assert ("PROCJOB", "WRITER", "INFILE", "PROD.TRAN.DAILY") in found
    assert [(p.input, p.aggregate_ranges) for p in passthroughs] == [
        ("&&FEES", ((19, 7),))
    ]


def test_load_jobs_reports_unreadable_files(tmp_path) -> None:
    jobs, problems = load_jobs([tmp_path / "NOPE.jcl"])
    assert jobs == []
    assert len(problems) == 1 and "NOPE.jcl" in problems[0]


def test_jobs_from_sources_in_memory() -> None:
    jobs, problems = jobs_from_sources(
        {
            "PROCJOB": "//PROCJOB  JOB (A),'X',CLASS=A\n"
            "//STEP1    EXEC RUNPGM,PROG=WRITER\n",
            "BROKEN": "this is not JCL",
        },
        {
            "RUNPGM": "//RUNPGM   PROC\n//RUN      EXEC PGM=&PROG\n"
            "//INFILE   DD DSN=PROD.IN,DISP=SHR\n"
        },
    )
    bindings, _ = bindings_from_jobs(jobs)
    assert ("WRITER", "INFILE", "PROD.IN") in {
        (b.program, b.ddname, b.dataset) for b in bindings
    }
    assert len(jobs) + len(problems) >= 2


def test_ims_batch_proc_binds_the_application_program() -> None:
    # The IMSBTCH shape: a PROC runs DFSRRC00 with PARM='BMP,&PROG,&PSB',
    # and the job adds the program's own DDs to that step.
    jobs, problems = jobs_from_sources(
        {
            "LOANJOB": "//LOANJOB  JOB (A),'X',CLASS=A\n"
            "//STEP020  EXEC IMSBTCH,PROG=LOANPMT,PSB=LOANPSB\n"
            "//PMTFILE  DD DSN=&&PMTSORT,DISP=(OLD,DELETE)\n"
            "//LOANRPT  DD DSN=PROD.LOAN.RPT,DISP=(NEW,CATLG)\n",
            "DLIJOB": "//DLIJOB   JOB (A),'X',CLASS=A\n"
            "//S1       EXEC PGM=DFSRRC00,PARM=(DLI,ACCTPRG,ACCTPPSB)\n"
            "//PURGEIN  DD DSN=PROD.PURGE.PARM,DISP=SHR\n",
        },
        {
            "IMSBTCH": "//IMSBTCH  PROC PROG=,PSB=\n"
            "//IMSBATCH EXEC PGM=DFSRRC00,PARM='BMP,&PROG,&PSB,,,Y,N'\n"
            "//IMSACB   DD DSN=IMS.ACBLIB,DISP=SHR\n"
            "//         PEND\n"
        },
    )
    assert problems == []
    bindings, _ = bindings_from_jobs(jobs)
    found = {(b.job, b.program, b.ddname, b.dataset) for b in bindings}
    assert ("LOANJOB", "LOANPMT", "PMTFILE", "&&PMTSORT") in found
    assert ("LOANJOB", "LOANPMT", "LOANRPT", "PROD.LOAN.RPT") in found
    assert ("DLIJOB", "ACCTPRG", "PURGEIN", "PROD.PURGE.PARM") in found
    assert not {b for b in bindings if b.program == "DFSRRC00"}


# #338: an IDCAMS REPRO was dropped when a DSN qualifier is a command word.
#
# ``_IDCAMS_COMMAND_RE`` used ``\b``, and ``.`` is a word boundary, so the
# ``DELETE`` in ``PROD.DELETE.MASTER`` was read as the start of a new command:
# the REPRO ended there, never saw its OUTDATASET, and the pass-through
# vanished without a caveat. A command word now starts a command only at the
# start of a statement (or after ``THEN`` / ``ELSE`` / ``DO``), outside
# parentheses, and not as a qualifier.


def idcams(control: str) -> list[tuple[str, str, str]]:
    step = NS(
        name="S1",
        program="IDCAMS",
        dd_statements=[
            NS(name="IN", dataset_name="DD.IN", inline_data=None),
            NS(name="OUT", dataset_name="DD.OUT", inline_data=None),
            NS(name="SYSIN", dataset_name=None, inline_data=control),
        ],
    )
    _, passthroughs = bindings_from_jobs([NS(name="J", steps=[step])])
    return [(p.input, p.output, p.kind) for p in passthroughs]


@pytest.mark.parametrize(
    "word",
    ["DELETE", "PRINT", "SET", "IF", "ALTER", "DEFINE", "EXPORT", "REPRO", "LISTCAT"],
)
def test_command_word_qualifier_keeps_the_repro_issue_338(word: str) -> None:
    assert idcams(
        f"  REPRO INDATASET(PROD.{word}.MASTER) OUTDATASET(PROD.BACKUP)\n"
    ) == [(f"PROD.{word}.MASTER", "PROD.BACKUP", "copy")]


def test_quoted_and_trailing_qualifiers_issue_338() -> None:
    assert idcams(
        "  REPRO INDATASET('PROD.MASTER.DELETE') -\n    OUTDATASET(SET.BACKUP)\n"
    ) == [("PROD.MASTER.DELETE", "SET.BACKUP", "copy")]


def test_commands_still_end_a_repro_issue_338() -> None:
    assert idcams(
        "  DELETE PROD.OLD PURGE\n"
        "  SET MAXCC = 0\n"
        "  REPRO INFILE(IN) OUTFILE(OUT)\n"
        "  IF LASTCC = 0 THEN REPRO INDATASET(A.PRINT) OUTDATASET(B.SET)\n"
        "  ELSE REPRO INDATASET(C.IN) OUTDATASET(C.OUT); PRINT INDATASET(C.OUT)\n"
    ) == [
        ("DD.IN", "DD.OUT", "copy"),
        ("A.PRINT", "B.SET", "copy"),
        ("C.IN", "C.OUT", "copy"),
    ]


@pytest.mark.parametrize(
    "control",
    [
        "  /* COPY THE MASTER */ REPRO INFILE(IN) OUTFILE(OUT)\n",
        "  /* A COMMENT THAT\n     SPANS LINES */ REPRO INFILE(IN) -\n    OUTFILE(OUT)\n",
        "  REPRO INFILE(IN) /* THEN DELETE */ -\n    OUTFILE(OUT)\n",
    ],
)
def test_a_comment_before_a_command_does_not_hide_it_issue_338(control: str) -> None:
    assert idcams(control) == [("DD.IN", "DD.OUT", "copy")]


def run(program: str, *dds: NS) -> tuple[list, list[str]]:
    caveats: list[str] = []
    step = NS(name="S1", program=program, dd_statements=list(dds))
    _, passthroughs = bindings_from_jobs([NS(name="J", steps=[step])], caveats)
    return passthroughs, caveats


@pytest.mark.parametrize("control_dd", ["SYSIN", "DFSPARM"])
def test_sort_control_from_a_dataset_is_a_reformat_issue_339(control_dd: str) -> None:
    passthroughs, caveats = run(
        "SORT",
        dd("SORTIN", "A.IN"),
        dd("SORTOUT", "A.OUT"),
        dd(control_dd, "PROD.CNTL(REFMT)"),
    )
    assert [(p.input, p.output, p.kind) for p in passthroughs] == [
        ("A.IN", "A.OUT", "reformat")
    ]
    assert caveats == [
        "SORT step S1 in job J: control statements are read from "
        "PROD.CNTL(REFMT), which is not in-stream; the step is treated as a "
        "reformat and values are not traced through it"
    ]


def test_inline_sort_control_is_still_a_copy_issue_339() -> None:
    passthroughs, caveats = run(
        "SORT",
        dd("SORTIN", "A.IN"),
        dd("SORTOUT", "A.OUT"),
        dd("SYSIN", data=" SORT FIELDS=(1,5,CH,A)\n"),
    )
    assert [p.kind for p in passthroughs] == ["copy"] and caveats == []


def test_inline_dfsparm_is_read_issue_339() -> None:
    passthroughs, _ = run(
        "SORT",
        dd("SORTIN", "A.IN"),
        dd("SORTOUT", "A.OUT"),
        dd("DFSPARM", data=" OUTREC FIELDS=(1,5)\n"),
    )
    assert [p.kind for p in passthroughs] == ["reformat"]


def test_iebgener_control_from_a_dataset_is_a_reformat_issue_339() -> None:
    passthroughs, caveats = run(
        "IEBGENER",
        dd("SYSUT1", "A.IN"),
        dd("SYSUT2", "A.OUT"),
        dd("SYSIN", "PROD.CNTL(GENCARD)"),
    )
    assert [p.kind for p in passthroughs] == ["reformat"]
    assert len(caveats) == 1 and "PROD.CNTL(GENCARD)" in caveats[0]


def test_iebgener_with_dummy_sysin_is_a_copy_issue_339() -> None:
    passthroughs, caveats = run(
        "IEBGENER",
        dd("SYSUT1", "A.IN"),
        dd("SYSUT2", "A.OUT"),
        dd("SYSIN", "NULLFILE"),
    )
    assert [p.kind for p in passthroughs] == ["copy"] and caveats == []


def dd_2(name: str, dsn: str | None = None) -> NS:
    return NS(name=name, dataset_name=dsn, inline_data=None)


def step_2(name: str, program: str, *dds: NS) -> NS:
    return NS(name=name, program=program, dd_statements=list(dds))


# What lucille jcl hands over once MYPROC (S1 writes &OUTDS, S2 reads
# *.S1.OUT) is expanded twice, as RUNA and RUNB.
EXPANDED = [
    step_2("RUNA.S1", "WRITER", dd_2("OUT", "PROD.A.FILE")),
    step_2("RUNA.S2", "READER", dd_2("IN", "*.S1.OUT")),
    step_2("RUNB.S1", "WRITER", dd_2("OUT", "PROD.B.FILE")),
    step_2("RUNB.S2", "READER", dd_2("IN", "*.S1.OUT")),
    step_2("READB", "READER", dd_2("IN", "*.RUNB.S1.OUT")),
]


def test_referbacks_into_and_inside_a_proc_issue_565() -> None:
    caveats: list[str] = []
    bindings, _ = bindings_from_jobs([NS(name="J2", steps=EXPANDED)], caveats)
    assert [(b.step, b.dataset) for b in bindings if b.program == "READER"] == [
        ("RUNA.S2", "PROD.A.FILE"),
        ("RUNB.S2", "PROD.B.FILE"),
        ("READB", "PROD.B.FILE"),
    ]
    assert caveats == []


def test_plain_referbacks_still_resolve_issue_565() -> None:
    steps = [
        step_2("S1", "WRITER", dd_2("OUT", "PROD.X")),
        step_2("S2", "READER", dd_2("IN", "*.S1.OUT"), dd_2("ALSO", "*.IN")),
    ]
    bindings, _ = bindings_from_jobs([NS(name="J", steps=steps)])
    assert [(b.ddname, b.dataset) for b in bindings if b.step == "S2"] == [
        ("IN", "PROD.X"),
        ("ALSO", "PROD.X"),
    ]


def test_a_referback_never_means_a_step_by_its_last_names_issue_489() -> None:
    """``*.RUNB.S1.DD1`` names step S1 of the PROC call RUNB. With no such
    step it names nothing, not the job's own S1 (the rule lucille jcl uses)."""
    caveats: list[str] = []
    steps = [
        step_2("S1", "WRITER", dd_2("DD1", "PROD.X")),
        step_2("S2", "READER", dd_2("IN", "*.RUNB.S1.DD1")),
    ]
    bindings, _ = bindings_from_jobs([NS(name="J", steps=steps)], caveats)
    assert [b for b in bindings if b.step == "S2"] == []
    assert caveats == [
        "step S2 in job J: DD IN refers back to *.RUNB.S1.DD1, which names "
        "no earlier DD; it is not bound to any dataset"
    ]


def test_a_procs_own_step_wins_over_a_job_step_of_that_name_issue_489() -> None:
    steps = [
        step_2("S1", "WRITER", dd_2("OUT", "JOB.FILE")),
        *EXPANDED[:2],
    ]
    bindings, _ = bindings_from_jobs([NS(name="J", steps=steps)])
    assert [(b.step, b.dataset) for b in bindings if b.program == "READER"] == [
        ("RUNA.S2", "PROD.A.FILE")
    ]


def test_unresolved_referback_binds_nothing_and_is_a_caveat_issue_565() -> None:
    caveats: list[str] = []
    bindings, _ = bindings_from_jobs(
        [NS(name="J2", steps=[step_2("READC", "READER", dd_2("IN", "*.NOPE.OUT"))])],
        caveats,
    )
    assert bindings == []
    assert caveats == [
        "step READC in job J2: DD IN refers back to *.NOPE.OUT, which names "
        "no earlier DD; it is not bound to any dataset"
    ]


def run_2(*dds: NS, program: str = "ICETOOL") -> tuple[list, list, list[str]]:
    caveats: list[str] = []
    step = NS(name="S1", program=program, dd_statements=list(dds))
    bindings, passthroughs = bindings_from_jobs([NS(name="J4", steps=[step])], caveats)
    return bindings, passthroughs, caveats


class TestIcetoolIssue566:
    def test_copy_from_to(self) -> None:
        _, passthroughs, caveats = run_2(
            dd("INDD", "PROD.D.FILE"),
            dd("OUTDD", "PROD.E.FILE"),
            dd("TOOLIN", data="  COPY FROM(INDD) TO(OUTDD)\n"),
        )
        assert [(p.input, p.output, p.kind, p.program) for p in passthroughs] == [
            ("PROD.D.FILE", "PROD.E.FILE", "copy", "ICETOOL")
        ]
        assert caveats == []

    def test_sort_using_cntl_with_sum_and_several_outputs(self) -> None:
        _, passthroughs, _ = run_2(
            dd("IN", "A.IN"),
            dd("O1", "A.O1"),
            dd("O2", "A.O2"),
            dd("CTL1CNTL", data="  SORT FIELDS=(1,5,CH,A)\n  SUM FIELDS=(10,4,ZD)\n"),
            dd(
                "TOOLIN",
                data="* a comment\n  SORT FROM(IN) -\n    TO(O1,O2) USING(CTL1)\n",
            ),
        )
        assert [(p.output, p.kind, p.aggregate_ranges) for p in passthroughs] == [
            ("A.O1", "copy", ((9, 4),)),
            ("A.O2", "copy", ((9, 4),)),
        ]

    def test_using_cntl_that_reformats(self) -> None:
        _, passthroughs, _ = run_2(
            dd("IN", "A.IN"),
            dd("OUT", "A.OUT"),
            dd("CTL1CNTL", data="  OUTREC FIELDS=(1,5)\n"),
            dd("TOOLIN", data="  COPY FROM(IN) TO(OUT) USING(CTL1)\n"),
        )
        assert [p.kind for p in passthroughs] == ["reformat"]

    def test_splice_is_a_reformat_and_select_discard_is_an_output(self) -> None:
        _, passthroughs, _ = run_2(
            dd("IN", "A.IN"),
            dd("KEEP", "A.KEEP"),
            dd("DROP", "A.DROP"),
            dd("SPL", "A.SPL"),
            dd(
                "TOOLIN",
                data="  SELECT FROM(IN) TO(KEEP) ON(1,5,CH) FIRST DISCARD(DROP)\n"
                "  SPLICE FROM(IN) TO(SPL) ON(1,5,CH) WITH(6,4)\n"
                "  COUNT FROM(IN)\n",
            ),
        )
        assert [(p.output, p.kind) for p in passthroughs] == [
            ("A.KEEP", "copy"),
            ("A.DROP", "copy"),
            ("A.SPL", "reformat"),
        ]

    def test_toolin_from_a_dataset_is_a_caveat(self) -> None:
        _, passthroughs, caveats = run_2(
            dd("IN", "A.IN"), dd("OUT", "A.OUT"), dd("TOOLIN", "PROD.CNTL(TOOL)")
        )
        assert passthroughs == []
        assert caveats == [
            "ICETOOL step S1 in job J4: TOOLIN is not in-stream (PROD.CNTL(TOOL)); "
            "the flow through it is not traced"
        ]

    def test_unknown_dd_is_a_caveat(self) -> None:
        _, passthroughs, caveats = run_2(
            dd("IN", "A.IN"), dd("TOOLIN", data="  COPY FROM(IN) TO(NOWHERE)\n")
        )
        assert passthroughs == []
        assert (
            caveats and "COPY operator's FROM/TO datasets not recognised" in caveats[0]
        )


class TestTsoSystsinDatasetIssue566:
    @pytest.mark.parametrize("program", ["IKJEFT01", "IKJEFT1A", "IKJEFT1B"])
    def test_dataset_systsin_is_a_caveat(self, program: str) -> None:
        bindings, _, caveats = run_2(
            dd("IN", "PROD.H.FILE"),
            dd("SYSTSPRT"),
            dd("SYSTSIN", "PROD.CNTL(RUNRDR)"),
            program=program,
        )
        assert bindings == []
        assert caveats == [
            f"{program} step S1 in job J4: SYSTSIN is not in-stream "
            "(PROD.CNTL(RUNRDR)); the programs it runs are not known, so its "
            "DDs are not bound"
        ]

    def test_dataset_systsin_beside_a_parm_program_is_a_caveat(self) -> None:
        """R1: a PARM program is bound, but the dataset SYSTSIN may run more."""
        caveats: list[str] = []
        step = NS(
            name="S1",
            program="IKJEFT1B",
            parameters={"PARM": "RUN PROGRAM(A)"},
            dd_statements=[dd("IN", "PROD.H.FILE"), dd("SYSTSIN", "PROD.CNTL(B)")],
        )
        bindings, _ = bindings_from_jobs([NS(name="J4", steps=[step])], caveats)
        assert {(b.program, b.ddname) for b in bindings} == {
            ("A", "IN"),
            ("A", "SYSTSIN"),
        }
        assert caveats == [
            "IKJEFT1B step S1 in job J4: SYSTSIN is not in-stream "
            "(PROD.CNTL(B)); only the programs its PARM runs (A) are bound to "
            "its DDs"
        ]

    def test_inline_systsin_without_run_program_stays_quiet(self) -> None:
        bindings, _, caveats = run_2(
            dd("X", "A"), dd("SYSTSIN", data=" LISTCAT\n"), program="IKJEFT01"
        )
        assert bindings == [] and caveats == []


@pytest.mark.parametrize("program", ["IKJEFT01", "IKJEFT1A", "IKJEFT1B"])
def test_every_run_program_is_bound_issue_584(program: str) -> None:
    tso = NS(
        name="STEP2",
        program=program,
        dd_statements=[
            dd("SYSTSPRT"),
            dd("OUTFILE", "PROD.AMT.FILE"),
            dd(
                "SYSTSIN",
                data=" DSN SYSTEM(DB2P)\n RUN PROGRAM(PGMX) PLAN(PLANX)\n"
                " RUN PROGRAM(PGMB) PLAN(PLANB)\n RUN PROGRAM(PGMX) PLAN(PLANX)\n END\n",
            ),
        ],
    )
    bindings, _ = bindings_from_jobs([NS(name="J1", steps=[tso])])
    assert [(b.program, b.ddname, b.dataset, b.step) for b in bindings] == [
        ("PGMX", "OUTFILE", "PROD.AMT.FILE", "STEP2"),
        ("PGMB", "OUTFILE", "PROD.AMT.FILE", "STEP2"),
    ]


def sort_job(*dds: NS) -> list[NS]:
    return [
        NS(name="J1", steps=[NS(name="STEP2", program="SORT", dd_statements=list(dds))])
    ]


JOIN_CONTROL = (
    "  JOINKEYS FILE=F1,FIELDS=(1,5,A)\n"
    "  JOINKEYS FILE=F2,FIELDS=(1,5,A)\n"
    "  REFORMAT FIELDS=(F1:1,5)\n"
    "  SORT FIELDS=COPY\n"
)


class TestJoinkeysIssue585:
    def test_sortjnf_inputs_are_a_reformat(self) -> None:
        caveats: list[str] = []
        _, passthroughs = bindings_from_jobs(
            sort_job(
                dd("SORTJNF1", "PROD.AMT.FILE"),
                dd("SORTJNF2", "PROD.OTHER"),
                dd("SORTOUT", "PROD.JOINED"),
                dd("SYSIN", data=JOIN_CONTROL),
            ),
            caveats,
        )
        assert [(p.input, p.output, p.kind) for p in passthroughs] == [
            ("PROD.AMT.FILE", "PROD.JOINED", "reformat"),
            ("PROD.OTHER", "PROD.JOINED", "reformat"),
        ]
        assert caveats == []

    def test_f1_f2_name_the_input_dds(self) -> None:
        _, passthroughs = bindings_from_jobs(
            sort_job(
                dd("LEFT", "PROD.L"),
                dd("RIGHT", "PROD.R"),
                dd("SORTOUT", "PROD.JOINED"),
                dd(
                    "SYSIN",
                    data="  JOINKEYS F1=LEFT,FIELDS=(1,5,A)\n"
                    "  JOINKEYS F2=RIGHT,FIELDS=(1,5,A)\n"
                    "  REFORMAT FIELDS=(F1:1,5,F2:6,4)\n",
                ),
            )
        )
        assert {(p.input, p.kind) for p in passthroughs} == {
            ("PROD.L", "reformat"),
            ("PROD.R", "reformat"),
        }


class TestOutfilFilesIssue585:
    @pytest.mark.parametrize(
        ("control", "outputs"),
        [
            (" OUTFIL FILES=01\n", ["PROD.ONE"]),
            (" OUTFIL FILES=(01,A)\n", ["PROD.ONE", "PROD.A"]),
            (" OUTFIL FILES=A\n", ["PROD.A"]),
        ],
    )
    def test_sortof_dds_are_outputs(self, control: str, outputs: list[str]) -> None:
        _, passthroughs = bindings_from_jobs(
            sort_job(
                dd("SORTIN", "PROD.IN"),
                dd("SORTOF01", "PROD.ONE"),
                dd("SORTOFA", "PROD.A"),
                dd("SYSIN", data=" SORT FIELDS=(1,5,CH,A)\n" + control),
            )
        )
        assert [(p.input, p.output, p.kind) for p in passthroughs] == [
            ("PROD.IN", out, "copy") for out in outputs
        ]


def test_unrecognised_sort_step_is_a_caveat_issue_585() -> None:
    caveats: list[str] = []
    _, passthroughs = bindings_from_jobs(
        sort_job(dd("WEIRDIN", "PROD.IN"), dd("SYSIN", data=" SORT FIELDS=COPY\n")),
        caveats,
    )
    assert passthroughs == []
    assert caveats == [
        "SORT step STEP2 in job J1: inputs and outputs not recognised; "
        "the flow through it is not traced"
    ]


def bound(jcl: dict[str, str]) -> tuple[dict[tuple[str, str], str], set]:
    jobs, problems = jobs_from_sources(jcl)
    assert problems == []
    bindings, passthroughs = bindings_from_jobs(jobs)
    return (
        {(b.program, b.ddname): b.dataset for b in bindings},
        {(p.input, p.output) for p in passthroughs},
    )


READER_JOB = "//JOBB JOB\n//S1 EXEC PGM=READER\n//IN DD DSN=WORK.F1,DISP=SHR\n"


@pytest.mark.parametrize(
    "disp",
    ["", ",DISP=NEW", ",DISP=(NEW,DELETE)", ",DISP=(NEW,,DELETE)", ",DISP=(NEW,PASS)"],
)
def test_a_scratch_dataset_is_bound_to_its_own_job_issue_442(disp: str) -> None:
    # z/OS deletes it before another job runs: JOBB's WORK.F1 is another one.
    bindings, _ = bound(
        {
            "A": f"//JOBA JOB\n//S1 EXEC PGM=WRITER\n//OUT DD DSN=WORK.F1{disp}\n",
            "B": READER_JOB,
        }
    )
    assert bindings == {
        ("WRITER", "OUT"): "JOBA/WORK.F1",
        ("READER", "IN"): "WORK.F1",
    }


@pytest.mark.parametrize(
    "steps",
    [
        "//S1 EXEC PGM=WRITER\n//OUT DD DSN=WORK.F1,DISP=(NEW,CATLG)\n",
        "//S1 EXEC PGM=WRITER\n//OUT DD DSN=WORK.F1,DISP=(NEW,KEEP)\n",
        "//S1 EXEC PGM=WRITER\n//OUT DD DSN=WORK.F1,DISP=MOD\n",
        "//S1 EXEC PGM=WRITER\n//OUT DD DSN=WORK.F1,DISP=(NEW,PASS)\n"
        "//S2 EXEC PGM=KEEPER\n//IN DD DSN=WORK.F1,DISP=(OLD,CATLG)\n",
    ],
)
def test_a_kept_dataset_keeps_its_name_issue_442(steps: str) -> None:
    bindings, _ = bound({"A": "//JOBA JOB\n" + steps, "B": READER_JOB})
    assert bindings[("WRITER", "OUT")] == "WORK.F1"
    assert bindings[("READER", "IN")] == "WORK.F1"


def test_the_steps_of_a_job_still_share_its_scratch_dataset_issue_442() -> None:
    bindings, passthroughs = bound(
        {
            "A": "//JOBA JOB\n//S1 EXEC PGM=WRITER\n"
            "//OUT DD DSN=WORK.F1,DISP=(NEW,PASS)\n//OWN DD DSN=&&T,DISP=(NEW,PASS)\n"
            "//S2 EXEC PGM=SORT\n//SORTIN DD DSN=*.S1.OUT,DISP=(OLD,DELETE)\n"
            "//SORTOUT DD DSN=WORK.F2,DISP=(NEW,PASS)\n//SYSIN DD *\n"
            "  SORT FIELDS=COPY\n/*\n"
            "//S3 EXEC PGM=READER\n//IN DD DSN=WORK.F2,DISP=(OLD,DELETE)\n"
            "//AFTER DD DSN=WORK.F1,DISP=SHR\n"
        }
    )
    assert bindings == {
        ("WRITER", "OUT"): "JOBA/WORK.F1",
        ("WRITER", "OWN"): "&&T",
        ("READER", "IN"): "JOBA/WORK.F2",
        ("READER", "AFTER"): "WORK.F1",  # deleted in S2: not the job's own
    }
    assert passthroughs == {("JOBA/WORK.F1", "JOBA/WORK.F2")}
