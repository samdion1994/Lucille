"""What ``lucille.cobol.jcl`` adds on top of the ``lucille jcl`` package.

The JCL itself is read by ``lucille.jcl``; these tests pin the adapter's own
behaviour: procedure libraries, several jobs per deck, recovering from a card
``lucille.jcl`` rejects, and the notes that keep an unresolved name from passing
for a real one.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from lucille.cli import main as lucille_main
from lucille.cobol.jcl import JclParser, bindings_for_ddname, parse_jcl
from lucille.workspace.agent import CobolTools, Workspace

PROCLIB_MEMBER = """\
//NIGHTLY PROC ENV=TEST
//EXTRACT EXEC PGM=CUSTEXT
//CUSTIN  DD DSN=&ENV..CUST.MASTER,DISP=SHR
//CUSTOUT DD DSN=&&EXTRACT,DISP=(NEW,PASS)
//LOAD    EXEC PGM=CUSTLOAD
//CUSTIN  DD DSN=&&EXTRACT,DISP=(OLD,DELETE)
//        PEND
"""

CALLER = """\
//JOB1 JOB (1),'NIGHTLY'
//RUN  EXEC NIGHTLY,ENV=PROD
//LOAD.SYSOUT DD SYSOUT=*
//
"""


@pytest.fixture()
def proclib(tmp_path: Path) -> Path:
    library = tmp_path / "proclib"
    library.mkdir()
    (library / "NIGHTLY.prc").write_text(PROCLIB_MEMBER)
    (library / "STDDD.jcl").write_text("//STEPLIB DD DSN=PROD.LOADLIB,DISP=SHR\n")
    return library


class TestProcedureLibraries:
    def test_cataloged_procedure_is_expanded_from_the_procedure_path(self, proclib):
        result = parse_jcl(CALLER, proc_paths=[proclib])
        assert result.errors == []
        assert result.unresolved == []
        steps = result.jobs[0].steps
        assert [s.name for s in steps] == ["RUN", "RUN.EXTRACT", "RUN.LOAD"]
        extract = result.jobs[0].step("RUN.EXTRACT")
        assert (extract.program, extract.procedure) == ("CUSTEXT", "NIGHTLY")
        # The EXEC override wins over the procedure default.
        assert extract.dd("CUSTIN").dataset == "PROD.CUST.MASTER"
        # A library member's line numbers are its own, not the caller's.
        assert extract.line == 2
        assert [b.step for b in bindings_for_ddname(result, "CUSTIN")] == [
            "RUN.EXTRACT",
            "RUN.LOAD",
        ]

    def test_without_the_path_the_procedure_is_reported_not_guessed(self):
        result = parse_jcl(CALLER)
        assert [s.name for s in result.jobs[0].steps] == ["RUN"]
        assert any("PROC NIGHTLY (line 2)" in n for n in result.unresolved)

    def test_builtin_ibm_templates_are_the_last_resort(self):
        # #744: lucille.jcl ships templates for IBM-supplied procedures; one
        # expands an invocation found nowhere else, and says it is a template.
        result = parse_jcl("//J JOB 1\n//S1 EXEC DSNUPROC,SYSTEM=DB2P\n//\n")
        assert [s.name for s in result.jobs[0].steps] == ["S1", "S1.DSNUPROC"]
        assert result.template_procedures == ["DSNUPROC"]
        assert any(
            "PROC DSNUPROC (line 2): expanded from lucille jcl's template" in n
            for n in result.unresolved
        )

    def test_builtin_ibm_templates_can_be_turned_off(self):
        result = parse_jcl(
            "//J JOB 1\n//S1 EXEC DSNUPROC,SYSTEM=DB2P\n//\n", ibm_templates=False
        )
        assert [s.name for s in result.jobs[0].steps] == ["S1"]
        assert result.template_procedures == []
        assert any("neither defined in this file" in n for n in result.unresolved)

    def test_a_site_member_beats_the_template(self, tmp_path):
        (tmp_path / "DLIBATCH").write_text(
            "//DLIBATCH PROC MBR=X\n//G EXEC PGM=SITEDLI,PARM='&MBR'\n// PEND\n"
        )
        result = parse_jcl(
            "//J JOB 1\n//S1 EXEC DLIBATCH,MBR=PROG\n//\n", proc_paths=[tmp_path]
        )
        assert result.jobs[0].step("S1.G").program == "SITEDLI"
        assert result.template_procedures == []

    def test_dlibatch_template_runs_its_mbr_program(self):
        # The standard IMS batch invocation: DFSRRC00's PARM names the program.
        text = (
            "//J JOB 1\n"
            "//*\n"
            "//S1 EXEC DLIBATCH,MBR=ACCTPRG,PSB=ACCTPPSB\n"
            "//G.PURGEIN DD DSN=PROD.ACCT.PURGE,DISP=SHR\n"
            "//\n"
        )
        result = parse_jcl(text)
        (step,) = result.steps_running("ACCTPRG")
        assert step.name == "S1.G" and step.program == "DFSRRC00"
        # Cited at the EXEC that invoked the template; the override keeps its
        # own card, the template's cards are in no file of the caller's.
        assert step.line == 3
        lines = {dd.name: dd.line for dd in step.dd_statements}
        assert lines["PURGEIN"] == 4
        assert lines["STEPLIB"] == 0
        assert all(dd.line == 0 for dd in step.dd("STEPLIB").flatten())

    def test_include_member_is_read_from_the_procedure_path(self, proclib):
        result = parse_jcl(
            "//J JOB 1\n//S1 EXEC PGM=A\n// INCLUDE MEMBER=STDDD\n//\n",
            proc_paths=[proclib],
        )
        assert result.unresolved == []
        assert result.dd_map()["STEPLIB"] == ["PROD.LOADLIB"]

    def test_first_directory_wins(self, proclib, tmp_path):
        override = tmp_path / "override"
        override.mkdir()
        (override / "NIGHTLY").write_text(
            PROCLIB_MEMBER.replace("PGM=CUSTEXT", "PGM=NEWEXT")
        )
        result = JclParser([override, proclib, tmp_path / "missing"]).parse(CALLER)
        assert result.jobs[0].step("RUN.EXTRACT").program == "NEWEXT"

    def test_missing_procedure_does_not_stop_the_others(self, proclib):
        result = parse_jcl(
            CALLER.replace("//\n", "//S2 EXEC NOSUCH\n//S3 EXEC NIGHTLY\n//\n"),
            proc_paths=[proclib],
        )
        names = [s.name for s in result.jobs[0].steps]
        assert "S2" in names and "S3.LOAD" in names
        assert any("PROC NOSUCH" in n for n in result.unresolved)

    def test_procedures_dict_holds_bodies_with_their_defaults(self):
        result = parse_jcl(PROCLIB_MEMBER.replace("//NIGHTLY", "//NIGHTLY", 1) + "")
        # A PROC member with no JOB card is a cataloged procedure.
        assert any("no JOB card" in n for n in result.unresolved)
        body = result.procedures["NIGHTLY"]
        assert [s.name for s in body] == ["EXTRACT", "LOAD"]
        assert body[0].dd("CUSTIN").dataset == "TEST.CUST.MASTER"


class TestSeveralJobs:
    def test_job_card_inside_in_stream_data_is_data(self):
        result = parse_jcl("""\
//SUBMIT JOB 1
//S1 EXEC PGM=IEBGENER
//SYSUT1 DD DATA,DLM=$$
//INNER JOB 2
//X EXEC PGM=Y
$$
//SYSUT2 DD SYSOUT=(A,INTRDR)
//NEXT JOB 3
//S2 EXEC PGM=Z
""")
        assert [job.name for job in result.jobs] == ["SUBMIT", "NEXT"]
        assert result.jobs[0].steps[0].dd("SYSUT1").instream_lines == [
            "//INNER JOB 2",
            "//X EXEC PGM=Y",
        ]
        # Line numbers are the deck's, not the job's.
        assert result.jobs[1].line == 8
        assert result.jobs[1].steps[0].line == 9

    def test_job_card_inside_jes3_dataset_block_is_data(self):
        result = parse_jcl("""\
//J1 JOB 1
//*DATASET DDNAME=IN
//J2 JOB 2
//*ENDDATASET
//S EXEC PGM=X
""")
        assert [job.name for job in result.jobs] == ["J1"]

    def test_a_rejected_job_costs_only_that_job(self):
        result = parse_jcl("""\
//J1 JOB 1
//S1 EXEC
//J2 JOB 2
//S2 EXEC PGM=B
""")
        assert result.errors == [
            {"line": 2, "message": "EXEC statement missing program or procedure"}
        ]
        assert result.jobs[1].steps[0].program == "B"

    def test_unreadable_card_is_reported_and_the_rest_is_read(self):
        result = parse_jcl("""\
//J JOB 1
BAD CARD ONE
//S1 EXEC PGM=A
//S2 EXEC PGM=B
//S3 EXEC
//S4 EXEC PGM=D
""")
        assert [e["line"] for e in result.errors] == [2, 5]
        assert [s.program for s in result.jobs[0].steps] == ["A", "B", "D"]
        assert result.success is False


class TestReviewRegressions:
    def test_member_name_resolves_whatever_the_proc_label_says(self, tmp_path):
        (tmp_path / "MYPROC.jcl").write_text(
            "//OTHER PROC\n//S1 EXEC PGM=X\n//         PEND\n"
        )
        result = parse_jcl("//J JOB 1\n//R EXEC MYPROC\n//\n", proc_paths=[tmp_path])
        assert result.unresolved == []
        step = result.jobs[0].step("R.S1")
        assert (step.program, step.procedure) == ("X", "MYPROC")

    def test_member_without_a_proc_statement_is_its_own_body(self, tmp_path):
        (tmp_path / "BARE.jcl").write_text(
            "//* NO PROC CARD\n//S1 EXEC PGM=NOPROC\n//IN DD DSN=A.B,DISP=SHR\n"
        )
        result = parse_jcl("//J JOB 1\n//R2 EXEC BARE\n//\n", proc_paths=[tmp_path])
        assert result.unresolved == []
        step = result.jobs[0].step("R2.S1")
        assert step.program == "NOPROC"
        # The member's own line numbers.
        assert (step.line, step.dd("IN").line) == (2, 3)

    def test_each_member_is_parsed_once_per_parse(self, proclib, monkeypatch):
        from lucille.cobol.jcl import parser as adapter

        calls: list[str] = []
        real = adapter._library_proc
        monkeypatch.setattr(
            adapter,
            "_library_proc",
            lambda text, name: calls.append(name) or real(text, name),
        )
        deck = "//J JOB 1\n" + "".join(f"//R{i} EXEC NIGHTLY\n" for i in range(5))
        parse_jcl(deck, proc_paths=[proclib])
        assert calls == ["NIGHTLY"]

    def test_else_negates_the_whole_compound_condition(self):
        result = parse_jcl("""\
//J JOB 1
//S1 EXEC PGM=A
// IF RC = 0 | RC = 4 THEN
//S2 EXEC PGM=B
// ELSE
//S3 EXEC PGM=C
//   IF S1.RC = 8 THEN
//S4 EXEC PGM=D
//   ENDIF
// ENDIF
""")
        job = result.jobs[0]
        s3 = job.step("S3").condition
        assert s3.startswith("NOT (") and s3.endswith(")")
        s4 = job.step("S4").condition
        assert s4.startswith(f"({s3}) AND (")

    def test_preamble_procedure_keeps_its_file_line_numbers_in_every_job(self):
        result = parse_jcl("""\
//P1 PROC
//S1 EXEC PGM=A
//   PEND
//J1 JOB 1
//R1 EXEC P1
//J2 JOB 2
//R2 EXEC P1
""")
        assert result.jobs[0].step("R1.S1").line == 2
        assert result.jobs[1].step("R2.S1").line == 2

    @pytest.mark.parametrize(
        ("card", "values"),
        [
            ("//J JOB 'A,B','S DION'", ["'A,B'", "'S DION'"]),
            ("//J JOB 1", ["1"]),
            ("//J JOB (1,(A,B)),CLASS=A", ["(1,(A,B))"]),
        ],
    )
    def test_job_positionals_keep_their_coded_text(self, card, values):
        job = parse_jcl(card + "\n//S1 EXEC PGM=A\n").jobs[0]
        positional = [p.value for p in job.parameters if not p.keyword]
        assert positional == values

    def test_parenthesised_accounting_splits_at_top_level_only(self):
        job = parse_jcl("//J JOB (1,(A,B),'X,Y')\n//S1 EXEC PGM=A\n").jobs[0]
        assert job.parameters[0].positional == ["1", "(A,B)", "'X,Y'"]

    def test_empty_in_stream_dd_has_no_records(self):
        result = parse_jcl("//J JOB 1\n//S1 EXEC PGM=A\n//D1 DD *\n//D2 DD *\nX\n")
        step = result.jobs[0].steps[0]
        assert step.dd("D1").instream_lines == []
        assert step.dd("D2").instream_lines == ["X"]

    def test_nameless_job_card_still_starts_a_job(self):
        result = parse_jcl("//J1 JOB 1\n//S1 EXEC PGM=A\n// JOB 2\n//S2 EXEC PGM=B\n")
        assert [s.program for job in result.jobs for s in job.steps] == ["A", "B"]
        assert any(
            "no job name" in e["message"] and e["line"] == 3 for e in result.errors
        )


class TestUnresolvedNotes:
    def test_backward_reference_is_reported(self):
        result = parse_jcl("""\
//J JOB 1
//S1 EXEC PGM=A
//IN DD DSN=*.S0.OUT,DISP=SHR
//
""")
        assert any("backward reference" in n for n in result.unresolved)

    def test_non_numeric_lrecl_inside_dcb_is_reported(self):
        result = parse_jcl("""\
//J JOB 1
//S1 EXEC PGM=A
//IN DD DSN=A.B,DCB=(RECFM=FB,LRECL=ABC)
//
""")
        dd = result.jobs[0].steps[0].dd("IN")
        assert (dd.record_format, dd.record_length) == ("FB", None)
        assert any("LRECL=ABC" in n for n in result.unresolved)

    def test_job_without_a_name_is_an_error(self):
        result = parse_jcl("// JOB (1)\n//S1 EXEC PGM=A\n//\n")
        assert any("no job name" in e["message"] for e in result.errors)


class TestCli:
    def test_proc_path_flag(self, proclib, tmp_path, capsys):
        job = tmp_path / "JOB1.jcl"
        job.write_text(CALLER)
        from lucille.cli import main as lucille_main

        argv = [str(job), "--dd-map", "--proc-path", str(proclib), "--compact"]
        assert lucille_main(["jcl", "analyze", "programs", *argv]) == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["dd_map"]["CUSTIN"] == ["PROD.CUST.MASTER", "&&EXTRACT"]
        assert payload["unresolved"] == []


# -- JCL --------------------------------------------------------------------


def test_job_card_ends_an_unterminated_in_stream_proc() -> None:
    # A PROC missing its PEND swallowed every later card -- the next JOB and
    # all of its steps vanished from `jobs`.
    result = parse_jcl("""\
//J1 JOB
//P PROC
//S1 EXEC PGM=A
//IN DD DSN=X.Y
//J2 JOB
//S2 EXEC PGM=B
//OUT DD DSN=Y.Z
""")
    assert [job.name for job in result.jobs] == ["J1", "J2"]
    assert result.jobs[1].step("S2").program == "B"
    assert result.dd_map()["OUT"] == ["Y.Z"]
    assert any("PROC P has no PEND" in note for note in result.unresolved)
    assert result.errors == []


def test_in_stream_procedures_are_local_to_their_job() -> None:
    # Two jobs in one deck each defining their own `P`: the second was an
    # error ("defined more than once") and job 2 ran job 1's procedure.
    result = parse_jcl("""\
//J1 JOB
//P PROC
//S1 EXEC PGM=FIRST
// PEND
//RUN EXEC P
//J2 JOB
//P PROC
//S1 EXEC PGM=SECOND
// PEND
//RUN EXEC P
""")
    assert result.errors == []
    assert result.jobs[0].step("RUN.S1").program == "FIRST"
    assert result.jobs[1].step("RUN.S1").program == "SECOND"


def test_in_stream_procedure_is_not_visible_to_a_later_job() -> None:
    result = parse_jcl("""\
//J1 JOB
//P PROC
//S1 EXEC PGM=FIRST
// PEND
//RUN EXEC P
//J2 JOB
//RUN EXEC P
""")
    assert result.jobs[1].step("RUN.S1") is None
    assert any("PROC P (line 7)" in note for note in result.unresolved)


def test_procedure_defined_before_the_first_job_still_expands() -> None:
    result = parse_jcl("""\
//P PROC
//S1 EXEC PGM=A
// PEND
//J JOB
//RUN EXEC P
""")
    assert result.jobs[0].step("RUN.S1").program == "A"


def test_set_values_do_not_leak_into_the_next_job() -> None:
    result = parse_jcl("""\
//J1 JOB
// SET HLQ=PROD
//S1 EXEC PGM=A
//IN DD DSN=&HLQ..X
//J2 JOB
//S1 EXEC PGM=A
//IN DD DSN=&HLQ..X
""")
    assert result.jobs[0].steps[0].dd("IN").dataset == "PROD.X"
    # Job 2 never SET HLQ: the name stays as coded and is reported.
    assert result.jobs[1].steps[0].dd("IN").dataset == "&HLQ..X"
    assert any("(line 7): DSN=&HLQ..X keeps &HLQ" in n for n in result.unresolved)
    assert result.symbols == {"HLQ": "PROD"}


def test_delimiter_with_comment_is_not_a_jes_statement() -> None:
    # `/* END OF DATA` is a delimiter whose remainder is a comment; it was
    # reported as a JES control statement named "END".
    result = parse_jcl("""\
//J JOB
//S1 EXEC PGM=A
//IN DD *
DATA1
/* END OF DATA
/* ALSO A COMMENT
/*JOBPARM SYSAFF=SYS2
""")
    assert result.jobs[0].steps[0].dd("IN").instream_lines == ["DATA1"]
    assert not any("END" in note or "ALSO" in note for note in result.unresolved)


def test_dd_star_data_may_end_at_end_of_file() -> None:
    # `DD *` without DLM= ends at the next `//` card or at the end of the
    # input; a member ending in its SYSIN control cards is not an error.
    result = parse_jcl("""\
//J JOB
//S EXEC PGM=SORT
//SYSIN DD *
  SORT FIELDS=COPY
""")
    assert result.errors == []
    assert result.jobs[0].steps[0].dd("SYSIN").instream_lines == ["  SORT FIELDS=COPY"]


def test_jcl_bindings_program_filter_is_per_job(tmp_path: Path, capsys) -> None:
    # `--bindings --program INVUPDT` also returned the DDs of a same-named
    # step (`S1`) in another job running a different program.
    path = tmp_path / "TWO.jcl"
    path.write_text(
        "//J1 JOB\n//S1 EXEC PGM=INVUPDT\n//IN DD DSN=A.B,DISP=SHR\n"
        "//J2 JOB\n//S1 EXEC PGM=OTHER\n//IN DD DSN=C.D,DISP=SHR\n",
        encoding="utf-8",
    )
    argv = [str(path), "--bindings", "--program", "INVUPDT", "--compact"]
    assert lucille_main(["jcl", "analyze", "programs", *argv]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert [(b["job"], b["dataset"]) for b in payload["bindings"]] == [("J1", "A.B")]


DECK = """\
//MYJOB    JOB (ACCT),'TEST',CLASS=A
//STEP1    EXEC PGM=PAYRTN
//INFILE   DD DSN=PROD.PAY.INPUT,DISP=SHR
//STEP2    EXEC PGM=IKJEFT01
//DBIN     DD DSN=PROD.DB.IN,DISP=SHR
//SYSTSIN  DD *
  DSN SYSTEM(DB2P)
  RUN PROGRAM(PAYDB2) PLAN(PAYPLAN)
  RUN PROGRAM(PAYRPT) PLAN(PAYPLAN)
/*
//STEP3    EXEC PGM=DFSRRC00,PARM='DLI,IMSPGM,IMSPSB'
//IMSIN    DD DSN=PROD.IMS.IN,DISP=SHR
//STEP4    EXEC PGM=IKJEFT01
//SYSTSIN  DD DSN=PROD.CNTL(RUNRDR),DISP=SHR
"""


@pytest.mark.parametrize(
    ("program", "step"),
    [
        ("PAYRTN", "STEP1"),
        ("PAYDB2", "STEP2"),
        ("PAYRPT", "STEP2"),
        ("imspgm", "STEP3"),
    ],
)
def test_steps_running_sees_through_launchers_issue_493(
    program: str, step: str
) -> None:
    result = parse_jcl(DECK)
    assert [s.name for s in result.steps_running(program)] == [step]


def test_launcher_name_still_matches_its_own_steps_issue_493() -> None:
    result = parse_jcl(DECK)
    assert [s.name for s in result.steps_running("IKJEFT01")] == ["STEP2", "STEP4"]
    assert result.jobs[0].step("STEP2").effective_programs() == ["PAYDB2", "PAYRPT"]


def test_a_dataset_systsin_is_unresolved_issue_493() -> None:
    result = parse_jcl(DECK)
    assert any(
        "STEP4" in note and "reads SYSTSIN from PROD.CNTL(RUNRDR)" in note
        for note in result.unresolved
    ), result.unresolved


def test_launchers_follow_the_jcl_resolver_issue_493() -> None:
    """R1: the model reads launchers through ``lucille.jcl.api.launched_programs``,
    so a TSO ``CALL``, a PARM-borne ``RUN PROGRAM`` and DFSRRC02 are seen."""
    deck = """\
//J        JOB (ACCT),'T',CLASS=A
//S1       EXEC PGM=IKJEFT1B,PARM='RUN PROGRAM(VIAPARM)'
//SYSTSIN  DD *
  CALL 'PROD.LOAD(VIACALL)'
  %ANEXEC
/*
//S2       EXEC PGM=DFSRRC02,PARM='BMP,IMS2PGM,PSB'
//S3       EXEC PGM=DFSRRC00,PARM='MSG,001002003004'
"""
    job = parse_jcl(deck).jobs[0]
    assert job.step("S1").effective_programs() == ["VIAPARM", "VIACALL"]
    assert job.step("S2").effective_programs() == ["IMS2PGM"]
    assert job.step("S3").effective_programs() == ["DFSRRC00"]


# Issue #896: a step inside ``// IF`` that also codes ``COND=`` kept only
# the COND in ``JobStep.condition``. ``if_condition`` and ``cond`` now keep
# the two apart, and the MCP job tools show both.

JCL = """\
//TJOB     JOB (ACCT),'T',CLASS=A
//S1       EXEC PGM=IEFBR14
//         IF (S1.RC = 4) THEN
//S2       EXEC PGM=IEFBR14,COND=(16,LT)
//         ELSE
//S2B      EXEC PGM=IEFBR14
//         ENDIF
//S3       EXEC PGM=IEFBR14,COND=(0,NE)
"""


def _steps():
    return {s.name: s for s in parse_jcl(JCL).jobs[0].steps}


def test_step_keeps_both_conditions_issue_896():
    s2 = _steps()["S2"]
    assert s2.condition == "(16,LT)"  # unchanged, for existing readers
    assert s2.cond == "(16,LT)"
    assert s2.if_condition == "(S1.RC = 4)"
    assert s2.to_dict()["if_condition"] == "(S1.RC = 4)"
    assert s2.to_dict()["cond"] == "(16,LT)"


def test_if_only_cond_only_and_neither_issue_896():
    steps = _steps()
    assert (steps["S2B"].condition, steps["S2B"].if_condition, steps["S2B"].cond) == (
        "NOT (S1.RC = 4)",
        "NOT (S1.RC = 4)",
        None,
    )
    assert (steps["S3"].if_condition, steps["S3"].cond) == (None, "(0,NE)")
    assert (steps["S1"].condition, steps["S1"].if_condition, steps["S1"].cond) == (
        None,
        None,
        None,
    )


def test_mcp_job_shows_the_if_beside_the_cond_issue_896(tmp_path):
    (tmp_path / "T.jcl").write_text(JCL)
    job = CobolTools(Workspace(tmp_path)).jcl_job("T.jcl")["answer"]["jobs"][0]
    rows = {row["name"]: row for row in job["steps"]}
    assert rows["S2"]["condition"] == "(16,LT)"
    assert rows["S2"]["if_condition"] == "(S1.RC = 4)"
    assert "if_condition" not in rows["S2B"]
    assert "if_condition" not in rows["S3"]
    assert "S2 (IEFBR14, only if IF (S1.RC = 4) holds and every" in job["run_order"]
