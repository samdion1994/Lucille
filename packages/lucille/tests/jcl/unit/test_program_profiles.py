"""Program profiles: what utilities and compilers read, write and run, from their control statements."""

import json
from pathlib import Path

import pytest

import lucille.jcl as jp
from lucille.jcl import explode_job, parse_jcl
from lucille.jcl.api import build_lineage
from lucille.jcl.cli import main
from lucille.jcl.program_profiles import analyze_job, analyze_step
from lucille.jcl.program_profiles._control import (
    parse_control_statements,
    split_operands,
)
from lucille.jcl.program_profiles.base import ProgramAnalysis
from lucille.jcl.sql_detector import detect_sql_in_job, detect_sql_in_step

# ---------------------------------------------------------------------------
# program profiles
# ---------------------------------------------------------------------------


@pytest.mark.unit
class TestIcetoolAndSortProfiles:
    JCL = (
        "//J JOB 1\n"
        "//S1 EXEC PGM=ICETOOL\n"
        "//TOOLIN DD *\n"
        "* COPY FROM(X) TO(Y)\n"
        "  COPY FROM(IN) TO(OUT1,OUT2)\n"
        "  SORT FROM(IN) -\n"
        "       TO(OUT3) USING(CTL1)\n"
        "/*\n"
        "//S2 EXEC PGM=SORT\n"
        "//SYSIN DD *\n"
        "* OMIT RECORDS WITH BLANK KEY -- (not used any more)\n"
        "  SORT FIELDS=COPY\n"
        "/*\n"
    )

    def _notes(self) -> dict[str, list[str]]:
        return {r.step_name: r.notes for r in analyze_job(parse_jcl(self.JCL))}

    def test_icetool_to_list_and_continuation(self):
        assert self._notes()["S1"] == [
            "COPY FROM(IN) TO(OUT1,OUT2)",
            "SORT FROM(IN) TO(OUT3) USING(CTL1CNTL)",
        ]

    def test_sort_comment_is_not_a_filter(self):
        assert self._notes()["S2"] == ["COPY"]


_JOB = "//J JOB (A),'X'\n"

# ---------------------------------------------------------------------------
# 5. analyze: IEBGENER submit idiom, IDCAMS BLDINDEX / DEFINE ALIAS
# ---------------------------------------------------------------------------


@pytest.mark.unit
class TestAnalyzeProfiles:
    def test_iebgener_instream_to_intrdr(self) -> None:
        jcl = (
            _JOB + "//SUB EXEC PGM=IEBGENER\n//SYSPRINT DD DUMMY\n//SYSIN DD DUMMY\n"
            "//SYSUT1 DD DATA,DLM=$$\n//J2 JOB 1\n$$\n"
            "//SYSUT2 DD SYSOUT=(A,INTRDR)\n"
        )
        (result,) = analyze_job(parse_jcl(jcl))
        assert result.summary == "IEBGENER: copy SYSUT1 -> SYSUT2"
        assert "reads in-stream data" in result.notes
        assert "writes to the internal reader (submits it as a job)" in result.notes

    def test_iebgener_dataset_to_sysout(self) -> None:
        jcl = (
            _JOB + "//P EXEC PGM=IEBGENER\n//SYSUT1 DD DSN=A.B,DISP=SHR\n"
            "//SYSUT2 DD SYSOUT=*\n"
        )
        (result,) = analyze_job(parse_jcl(jcl))
        assert result.notes == ["reads A.B", "writes to SYSOUT class *"]

    def test_iebgener_without_sysut_dds(self) -> None:
        jcl = _JOB + "//P EXEC PGM=IEBGENER\n//SYSPRINT DD SYSOUT=*\n"
        (result,) = analyze_job(parse_jcl(jcl))
        assert result.summary == "IEBGENER (no SYSUT1/SYSUT2)"

    def test_idcams_bldindex(self) -> None:
        jcl = (
            _JOB + "//STEP30 EXEC PGM=IDCAMS\n//SYSPRINT DD SYSOUT=*\n//SYSIN DD *\n"
            "   BLDINDEX                                 -\n"
            "   INDATASET(A.KSDS)                        -\n"
            "   OUTDATASET(A.AIX)\n/*\n"
        )
        (result,) = analyze_job(parse_jcl(jcl))
        assert result.notes == ["IDCAMS BLDINDEX A.KSDS -> A.AIX"]

    def test_idcams_define_alias_is_noted_not_allocated(self) -> None:
        jcl = (
            _JOB + "//ALIAS EXEC PGM=IDCAMS\n//SYSPRINT DD SYSOUT=*\n//SYSIN DD *\n"
            "  DEFINE ALIAS(NAME(BREXX) RELATE(UCPUB001))\n/*\n"
        )
        (result,) = analyze_job(parse_jcl(jcl))
        assert result.notes == ["IDCAMS DEFINE ALIAS BREXX"]
        assert result.dataset_events == []


@pytest.mark.unit
class TestImsMessageRegionIssues172_173:
    def _analysis(self, parm: str):
        job = parse_jcl(f"//J JOB 1\n//S EXEC PGM=DFSRRC00,PARM='{parm}'\n")
        return analyze_step(job.steps[0])

    def test_msg_region_names_no_program(self):
        a = self._analysis("MSG,001002003004,0000,,,,,,,IMS1")
        assert a.summary == "IMS MSG region (DFSRRC00), classes 001 002 003 004"
        assert not any("application program:" in n for n in a.notes)
        assert not any(n.startswith("PSB") for n in a.notes)
        assert "transaction classes: 001 002 003 004" in a.notes

    def test_ifp_region_names_no_program(self):
        a = self._analysis("IFP,ABC,0")
        assert a.summary == "IMS IFP region (DFSRRC00)"
        assert not any("application program:" in n for n in a.notes)

    @pytest.mark.parametrize("region", ["BMP", "DLI", "DBB"])
    def test_batch_regions_keep_program_and_psb(self, region):
        a = self._analysis(f"{region},MYPROG,MYPSB")
        assert a.summary == f"IMS {region} step running MYPROG"
        assert "PSB: MYPSB" in a.notes

    def test_bundled_dfsmpr(self):
        job = explode_job(parse_jcl("//J JOB 1\n//S EXEC DFSMPR\n"))
        a = analyze_step(job.steps[0])
        assert a.summary == "IMS MSG region (DFSRRC00), classes 001 000 000 000"


WRITE = parse_jcl(
    "//JW JOB 1\n//S1 EXEC PGM=X\n"
    "//O1 DD DSN=PROD.DAILY.EXTRACT,DISP=(NEW,CATLG),SPACE=(TRK,1)\n"
)

READ = parse_jcl(
    "//JR JOB 1\n//S1 EXEC PGM=Y\n//I1 DD DSN=PROD.DAILY.EXTRACT,DISP=SHR\n"
)


def _idcams(sysin: str, dds: str = "") -> object:
    return parse_jcl(
        "//JC JOB 1\n//S1 EXEC PGM=IDCAMS\n//SYSPRINT DD SYSOUT=*\n"
        + dds
        + "//SYSIN DD *\n"
        + sysin
        + "/*\n"
    )


@pytest.mark.unit
def test_idcams_delete_cleanup_runs_last_issue_210() -> None:
    clean = _idcams("  DELETE PROD.DAILY.EXTRACT PURGE\n")
    report = build_lineage({"clean.jcl": clean, "write.jcl": WRITE, "read.jcl": READ})
    assert report.run_order == ["write.jcl", "read.jcl", "clean.jcl"]
    assert [(d.producer, d.consumer) for d in report.dependencies] == [
        ("read.jcl", "clean.jcl"),
        ("write.jcl", "clean.jcl"),
        ("write.jcl", "read.jcl"),
    ]
    readers = report.datasets["PROD.DAILY.EXTRACT"].readers
    (use,) = [u for u in readers if u.job == "clean.jcl"]
    # Named in SYSIN: no DD, so no DISP; the command says what happens.
    assert (use.dd, use.disp, use.deletes) == ("SYSIN", "", True)
    assert use.command == "DELETE"
    assert use.to_dict()["command"] == "IDCAMS DELETE"


def _job(name: str, step: str) -> object:
    return parse_jcl(
        f"//{name} JOB 1\n"
        f"//{step} EXEC PGM=IDCAMS\n"
        "//OUT DD DSN=V.KSDS,DISP=SHR\n"
        f"//IN DD DSN=SEQ.{name},DISP=SHR\n"
        "//SYSIN DD *\n"
        "  REPRO INFILE(IN) OUTFILE(OUT)\n"
        "/*\n"
    )


@pytest.mark.unit
@pytest.mark.parametrize(
    ("step_a", "step_b"), [("S1", "S2"), ("S1", "  "), ("  ", "S2"), ("  ", "  ")]
)
def test_unnamed_idcams_load_adds_no_dependency_issue_218(
    step_a: str, step_b: str
) -> None:
    report = build_lineage({"a": _job("JA", step_a), "b": _job("JB", step_b)})
    assert report.dependencies == []
    assert report.cycles == []
    lineage = report.datasets["V.KSDS"]
    assert lineage.readers == []
    assert sorted(u.job for u in lineage.writers) == ["a", "b"]


# Regression tests for issue #82: the copy and sort program profiles missed
# data flow.
#
# 1. IEBCOPY ignored its COPY / COPYMOD / COPYGRP control statements.
# 2. IEBGENER read only the first dataset of a concatenated SYSUT1.
# 3. SORT reported ``input:`` only for SORTIN, never SORTIN01-SORTIN99.
# 4. Text after a DFSORT statement's operands (a remark) read as keywords.
# 5. ``SORT FIELDS=COPY`` / ``OPTION COPY`` were not reported as a copy.


def _analyse(src: str) -> ProgramAnalysis:
    results = analyze_job(parse_jcl(src))
    assert len(results) == 1
    return results[0]


def _sort(sysin: str, dds: str = "") -> ProgramAnalysis:
    return _analyse(
        "//J JOB 1\n//S1 EXEC PGM=SORT\n" + dds + "//SYSIN DD *\n" + sysin + "/*\n"
    )


@pytest.mark.unit
class TestControlStatementTokeniserIssue82:
    OPS = frozenset({"SORT", "COPY"})

    def test_label_operation_operands_remark(self) -> None:
        (stmt,) = parse_control_statements(
            "LBL SORT FIELDS=(1,5,CH,A) REMARK", self.OPS
        )
        assert (stmt.label, stmt.operation, stmt.operands) == (
            "LBL",
            "SORT",
            "FIELDS=(1,5,CH,A)",
        )

    def test_blank_inside_quotes_and_parens_is_operand(self) -> None:
        (stmt,) = parse_control_statements(
            "  SORT X=(C'A B',( 1 )) rest", frozenset({"SORT"})
        )
        assert stmt.operands == "X=(C'A B',( 1 ))"

    def test_comma_continuation_and_comments(self) -> None:
        stmts = parse_control_statements(
            "* comment\n  SORT FIELDS=(1,5,CH,A),   remark\n        EQUALS\n\n  COPY\n",
            self.OPS,
        )
        assert [(s.operation, s.operands) for s in stmts] == [
            ("SORT", "FIELDS=(1,5,CH,A),EQUALS"),
            ("COPY", ""),
        ]

    def test_column_72_continuation(self) -> None:
        first = "  SORT FIELDS=(1,5,".ljust(71) + "X" + "00000010"
        stmts = parse_control_statements(f"{first}\n               CH,A)\n", self.OPS)
        assert stmts[0].operands == "FIELDS=(1,5,CH,A)"

    def test_operands_only_statement(self) -> None:
        (stmt,) = parse_control_statements("INDD=A", self.OPS)
        assert (stmt.operation, stmt.operands) == ("", "INDD=A")

    def test_split_operands(self) -> None:
        assert split_operands("A=(1,2),B='X,Y',C") == ["A=(1,2)", "B='X,Y'", "C"]


@pytest.mark.unit
class TestIebcopyControlStatementsIssue82:
    JCL = (
        "//J JOB 1\n"
        "//S1 EXEC PGM=IEBCOPY\n"
        "//INLIB DD DSN=IN.LIB,DISP=SHR\n"
        "//OUTLIB DD DSN=OUT.LIB,DISP=OLD\n"
        "//SYSUT1 DD DSN=SPILL.X,DISP=(NEW,DELETE)\n"
        "//SYSIN DD *\n"
    )

    def test_copy_uses_indd_outdd_not_spill_file(self) -> None:
        r = _analyse(self.JCL + "  COPY OUTDD=OUTLIB,INDD=INLIB\n/*\n")
        assert r.summary == "IEBCOPY: copy INLIB -> OUTLIB"
        assert r.notes == ["reads IN.LIB", "writes OUT.LIB"]
        assert [(e.dd_name, e.action) for e in r.dataset_events] == [
            ("INLIB", "OPEN_SHARED"),
            ("OUTLIB", "OPEN_EXCLUSIVE"),
        ]
        assert not any("SPILL" in n for n in r.notes)

    def test_abbreviations_lists_and_replace_option(self) -> None:
        src = (
            "//J JOB 1\n"
            "//S1 EXEC PGM=IEBCOPY\n"
            "//A DD DSN=A.LIB,DISP=SHR\n"
            "//B DD DSN=B.LIB,DISP=SHR\n"
            "//  DD DSN=B2.LIB,DISP=SHR\n"
            "//O DD DSN=O.LIB,DISP=OLD\n"
            "//P DD DSN=P.LIB,DISP=OLD\n"
            "//SYSIN DD *\n"
            "STEP1 C O=O,I=((A,R),B)   COPY TWO LIBRARIES\n"
            "  COPYMOD OUTDD=P,\n"
            "          INDD=(A,(B,R))\n"
            "  CG OUTDD=O,INDD=A\n"
            "/*\n"
        )
        r = _analyse(src)
        assert r.summary == ("IEBCOPY: copy A,B -> O; copymod A,B -> P; copygrp A -> O")
        assert r.notes == [
            "reads A.LIB",
            "reads B.LIB",
            "reads B2.LIB",
            "writes O.LIB",
            "writes P.LIB",
        ]

    def test_separate_indd_statement_and_member_lists(self) -> None:
        r = _analyse(
            self.JCL + "  COPY OUTDD=OUTLIB\n"
            "  INDD=INLIB\n"
            "  SELECT MEMBER=(M1,(M2,NEWM2,R))\n"
            "  EXCLUDE M=X1\n"
            "/*\n"
        )
        assert r.summary == "IEBCOPY: copy INLIB -> OUTLIB"
        assert r.notes == [
            "reads IN.LIB",
            "writes OUT.LIB",
            "select members M1,M2",
            "exclude members X1",
        ]

    def test_missing_dds_marked(self) -> None:
        r = _analyse(self.JCL + "  COPY LIST=NO\n/*\n")
        assert r.summary == "IEBCOPY: copy ? -> ?"
        assert r.notes == []

    def test_no_control_statements_copies_sysut1_to_sysut2(self) -> None:
        r = _analyse(
            "//J JOB 1\n"
            "//S1 EXEC PGM=IEBCOPY\n"
            "//SYSUT1 DD DSN=IN.LIB,DISP=SHR\n"
            "//SYSUT2 DD DSN=OUT.LIB,DISP=OLD\n"
        )
        assert r.summary == "IEBCOPY: copy SYSUT1 -> SYSUT2"
        assert r.notes == ["reads IN.LIB", "writes OUT.LIB"]

    def test_only_member_list_falls_back(self) -> None:
        r = _analyse(
            "//J JOB 1\n"
            "//S1 EXEC PGM=IEBCOPY\n"
            "//SYSUT1 DD DSN=IN.LIB,DISP=SHR\n"
            "//SYSUT2 DD DSN=OUT.LIB,DISP=OLD\n"
            "//SYSIN DD *\n"
            "* nothing but a comment\n"
            "  SELECT MEMBER=A\n"
            "/*\n"
        )
        assert r.summary == "IEBCOPY: copy SYSUT1 -> SYSUT2"


@pytest.mark.unit
class TestIebgenerConcatenationIssue82:
    def test_every_sysut1_dataset_reported(self) -> None:
        r = _analyse(
            "//J JOB 1\n"
            "//S1 EXEC PGM=IEBGENER\n"
            "//SYSUT1 DD DSN=A.ONE,DISP=SHR\n"
            "//       DD DSN=A.TWO,DISP=SHR\n"
            "//SYSUT2 DD DSN=B.OUT,DISP=(NEW,CATLG)\n"
            "//SYSIN DD DUMMY\n"
        )
        assert r.notes == ["reads A.ONE", "reads A.TWO", "writes B.OUT"]
        assert [e.dd_name for e in r.dataset_events] == ["SYSUT1", "SYSUT1", "SYSUT2"]


@pytest.mark.unit
class TestSortInputsIssue82:
    def test_merge_inputs_reported(self) -> None:
        r = _sort(
            "  MERGE FIELDS=(1,10,CH,A)\n",
            "//SORTIN01 DD DSN=M.ONE,DISP=SHR\n"
            "//SORTIN02 DD DSN=M.TWO,DISP=SHR\n"
            "//         DD DSN=M.TWO2,DISP=SHR\n"
            "//SORTOUT DD DSN=M.OUT,DISP=(NEW,CATLG)\n",
        )
        assert r.notes == [
            "MERGE FIELDS",
            "input: M.ONE",
            "input: M.TWO",
            "input: M.TWO2",
            "output: M.OUT",
        ]

    def test_sortin_concatenation_and_non_input_dds(self) -> None:
        r = _sort(
            "  SORT FIELDS=(1,5,CH,A)\n",
            "//SORTIN DD DSN=I.ONE,DISP=SHR\n"
            "//       DD DSN=I.TWO,DISP=SHR\n"
            "//SORTIN100 DD DSN=NOT.INPUT,DISP=SHR\n"
            "//SORTWK01 DD UNIT=SYSDA,SPACE=(CYL,1)\n",
        )
        assert r.notes == ["SORT FIELDS", "input: I.ONE", "input: I.TWO"]


@pytest.mark.unit
class TestSortRemarksIssue82:
    def test_remark_is_not_a_keyword(self) -> None:
        r = _sort("  SORT FIELDS=(1,5,CH,A)   OUTREC NOT USED\n")
        assert r.notes == ["SORT FIELDS"]

    def test_continued_statement_remark(self) -> None:
        r = _sort(
            "  SORT FIELDS=(1,5,CH,A),   INCLUDE OMIT\n"
            "       EQUALS               OUTREC\n"
            "  INCLUDE COND=(1,1,CH,EQ,C'X OMIT')\n"
        )
        assert r.notes == ["SORT FIELDS", "INCLUDE filter"]

    def test_outfil_operands_still_reported(self) -> None:
        r = _sort(
            "  SORT FIELDS=(1,5,CH,A)\n"
            "  OUTFIL FNAMES=OUT1,INCLUDE=(1,1,CH,EQ,C'A'),OUTREC=(1,10)\n"
        )
        assert r.notes == ["SORT FIELDS", "INCLUDE filter", "OUTREC reformat"]

    def test_comment_card(self) -> None:
        r = _sort("* OMIT COND=(1,1,CH,EQ,C'X')\n  SORT FIELDS=(1,5,CH,A)\n")
        assert r.notes == ["SORT FIELDS"]


@pytest.mark.unit
class TestSortCopyIssue82:
    @pytest.mark.parametrize(
        "sysin",
        [
            "  SORT FIELDS=COPY\n",
            "  SORT FIELDS=(COPY)\n",
            "  OPTION COPY\n",
            "  OPTION EQUALS,COPY\n",
            "  MERGE FIELDS=COPY\n",
        ],
    )
    def test_copy_reported(self, sysin: str) -> None:
        r = _sort(
            sysin,
            "//SORTIN DD DSN=C.IN,DISP=SHR\n//SORTOUT DD DSN=C.OUT,DISP=OLD\n",
        )
        assert r.notes == ["COPY", "input: C.IN", "output: C.OUT"]
        # One control statement; the input: / output: notes are DDs (CMD-J2).
        assert r.summary == "SORT: copy with 1 control clause"

    def test_option_without_copy_is_not_a_copy(self) -> None:
        r = _sort("  OPTION EQUALS\n  SORT FIELDS=(1,5,CH,A)\n")
        assert r.notes == ["SORT FIELDS"]
        assert r.summary.startswith("SORT: sort/merge")

    def test_no_control_statements(self) -> None:
        r = _sort("")
        assert r.summary == "SORT with no recognised control statements"


# --- #131 -------------------------------------------------------------------


@pytest.fixture
def job_file(tmp_path: Path) -> str:
    path = tmp_path / "a.jcl"
    path.write_text("//J1 JOB\n//S1 EXEC PGM=A\n//DD1 DD DSN=A.B,DISP=SHR\n")
    return str(path)


@pytest.mark.unit
def test_profile_text_output(job_file, capsys):
    assert main([job_file, "--profile", "--profile-top-n", "2"]) == 0
    out = capsys.readouterr().out
    assert "J1" in out
    assert "Profiling:" in out
    assert "Peak memory:" in out
    assert "Top functions" in out


@pytest.mark.unit
@pytest.mark.parametrize("query", [[], ["metrics"], ["S1"]])
def test_profile_json_dict_views(job_file, capsys, query):
    assert main([job_file, *query, "--json", "--profile"]) == 0
    doc = json.loads(capsys.readouterr().out)
    assert "wall_clock_s" in doc["profiling"]


@pytest.mark.unit
def test_profile_json_list_view_is_wrapped(job_file, capsys):
    assert main([job_file, "steps", "--json", "--profile"]) == 0
    doc = json.loads(capsys.readouterr().out)
    assert doc["result"][0]["name"] == "S1"
    assert "profiling" in doc


@pytest.mark.unit
def test_profile_output_written(job_file, tmp_path, capsys):
    prof = tmp_path / "x.prof"
    assert main([job_file, "--profile", "--profile-output", str(prof)]) == 0
    assert prof.exists()
    assert f"cProfile:    {prof}" in capsys.readouterr().out


@pytest.mark.unit
def test_profile_output_requires_profile(job_file, capsys):
    with pytest.raises(SystemExit) as exc:
        main([job_file, "--profile-output", "x.prof"])
    assert exc.value.code == 2
    assert "--profile-output requires --profile" in capsys.readouterr().err


def _analysis(src: str) -> dict[str, object]:
    return {r.step_name: r for r in analyze_job(jp.parse_jcl(src))}


IEHINITT_JCL = """\
//J1       JOB (1),'X',CLASS=A
//S1       EXEC PGM=IEHINITT
//SYSPRINT DD SYSOUT=*
//TAPE1    DD UNIT=(TAPE,1,DEFER),LABEL=(,SL)
//SYSIN    DD *
TAPE1    INITT SER=TAP001,OWNER='J SMITH',NUMBTAPE=2
TAPE1    INITT SER=TAP010,DISP=UNLOAD
* a comment
         INITT VOL=SER=OLD001
/*
"""


@pytest.mark.unit
class TestTsoStepWithSystsinInADataset:
    """#199: SYSTSIN in a dataset hides the DSN command, not the SQL."""

    SQL = (
        "//SYSIN DD *\n"
        "  SELECT ACCT_NO FROM PROD.ACCOUNT WHERE BAL < 0;\n"
        "  DELETE FROM PROD.TEMP_ROWS;\n"
        "/*\n"
    )

    def test_sysin_sql_is_reported_and_the_step_is_db2(self) -> None:
        src = (
            "//J JOB 1\n//S1 EXEC PGM=IKJEFT01\n//SYSTSPRT DD SYSOUT=*\n"
            "//SYSTSIN DD DSN=PROD.CNTL(RUNTEP2),DISP=SHR\n" + self.SQL
        )
        (result,) = detect_sql_in_job(jp.parse_jcl(src))
        assert result.is_db2_program
        assert [kw for kw, _, _ in result.sql_statements] == ["SELECT", "DELETE"]

    def test_ddname_to_a_dataset_is_unread_too(self) -> None:
        src = (
            "//J JOB 1\n//S1 EXEC PGM=IKJEFT01\n//SYSTSIN DD DDNAME=CMDS\n"
            "//CMDS DD DSN=PROD.CNTL(X),DISP=SHR\n" + self.SQL
        )
        (result,) = detect_sql_in_job(jp.parse_jcl(src))
        assert result.is_db2_program

    def test_in_stream_commands_without_dsn_stay_tso_only(self) -> None:
        # The #196 case: commands readable via DDNAME=, no DSN, so no SQL.
        src = (
            "//J JOB 1\n//S1 EXEC PGM=IKJEFT01\n//SYSTSIN DD DDNAME=RACF\n"
            "//RACF DD *\n  LISTUSER IBMUSER\n  DELETE PROFILE(X)\n/*\n"
        )
        assert detect_sql_in_job(jp.parse_jcl(src)) == []


@pytest.mark.unit
def test_iebupdte_labelled_control_statement() -> None:
    # #202
    src = (
        "//J1       JOB (A),'X',CLASS=A\n"
        "//S1       EXEC PGM=IEBUPDTE,PARM=NEW\n"
        "//SYSUT2   DD DSN=MY.PDS,DISP=OLD\n"
        "//SYSIN    DD DATA,DLM=$$\n"
        "./ ADD NAME=MEM1,LIST=ALL\n LINE ONE\n"
        "./LBL2 ADD NAME=MEM2\n LINE TWO\n"
        "./ ADD   LIST=ALL,NAME=MEM3\n./ ENDUP\n$$\n"
    )
    assert _analysis(src)["S1"].notes == [
        "ADD NAME=MEM1",
        "ADD NAME=MEM2",
        "ADD NAME=MEM3",
    ]


@pytest.mark.unit
def test_iebptpch_and_iebdg_labelled_statements() -> None:
    # #204
    src = (
        "//J1       JOB (A),'X',CLASS=A\n"
        "//S1       EXEC PGM=IEBPTPCH\n"
        "//SYSUT1   DD DSN=MY.PDS,DISP=SHR\n"
        "//SYSIN    DD *\n"
        "PRT1     PRINT TYPORG=PO,MAXNAME=2\n"
        "LBL2     MEMBER NAME=MEMA\n"
        "         MEMBER NAME=MEMB\n/*\n"
        "//S2       EXEC PGM=IEBDG\n"
        "//OUT1     DD DSN=TEST.DATA,DISP=(NEW,CATLG),UNIT=SYSDA,SPACE=(TRK,1)\n"
        "//SYSIN    DD *\n"
        "GEN1     DSD   OUTPUT=(OUT1)\n"
        "         FD    NAME=F1,LENGTH=10,FORMAT=AL\n"
        "         CREATE QUANTITY=5,NAME=F1\n"
        "         END\n/*\n"
    )
    by_step = _analysis(src)
    assert by_step["S1"].notes == [
        "PRINT",
        "MEMBER MEMA",
        "MEMBER MEMB",
        "reads MY.PDS",
    ]
    assert by_step["S2"].notes == [
        "DSD OUTPUT=OUT1",
        "FD fields: F1",
        "CREATE QUANTITY=5",
    ]


@pytest.mark.unit
def test_iehinitt_reads_ibm_initt_statements() -> None:
    # #206: the ddname name field, SER= and a quoted OWNER=.
    results = analyze_job(jp.parse_jcl(IEHINITT_JCL))
    assert results[0].summary == "IEHINITT: 3 tape initialization(s)"
    assert results[0].notes == [
        "INITT TAPE1 (SER=TAP001, OWNER=J SMITH, NUMBTAPE=2)",
        "INITT TAPE1 (SER=TAP010)",
        "INITT (SER=OLD001)",
    ]


def _step(src: str):  # type: ignore[no-untyped-def]
    (result,) = analyze_job(jp.parse_jcl(src))
    return result


@pytest.mark.unit
def test_ftp_reports_every_host_user_and_file() -> None:
    # #222
    src = (
        "//FTPJ JOB (ACCT),'FTP',CLASS=A\n//STEP1 EXEC PGM=FTP\n"
        "//SYSPRINT DD SYSOUT=*\n//INPUT DD *\n"
        "open hosta\nuser u1 p1\nput 'A.ONE' one.txt\nclose\n"
        "open hostb\nuser u2 p2\nput 'B.TWO' two.txt\n"
        "mput 'C.X' 'C.Y'\nbinary\nget remote.bin 'D.BIN'\nget only.bin\nquit\n/*\n"
    )
    assert _step(src).notes == [
        "OPEN hosta",
        "USER u1",
        "PUT 'A.ONE'",
        "OPEN hostb",
        "USER u2",
        "PUT 'B.TWO'",
        "MPUT 'C.X' 'C.Y'",
        "GET 'D.BIN'",
        "GET only.bin",
        "BINARY",
    ]


@pytest.mark.unit
def test_iehprogm_member_scratch_and_rename_newname() -> None:
    # #221
    src = (
        "//J JOB 1\n//S1 EXEC PGM=IEHPROGM\n"
        "//DD1 DD UNIT=3390,VOL=SER=VOL001,DISP=OLD\n//SYSIN DD *\n"
        "  SCRATCH DSNAME=PROD.LOAD.LIB,VOL=3390=VOL001,MEMBER=OLDPGM\n"
        "  RENAME DSNAME=PROD.SRC.LIB,VOL=3390=VOL001,NEWNAME=PROD.SRC.OLD\n"
        "  RENAME DSNAME=PROD.SRC.LIB,VOL=3390=VOL001,MEMBER=A,NEWNAME=B\n"
        "  SCRATCH DSNAME=PROD.TEMP,VOL=3390=VOL001\n/*\n"
    )
    result = _step(src)
    assert result.notes == [
        "SCRATCH PROD.LOAD.LIB(OLDPGM)",
        "RENAME PROD.SRC.LIB -> PROD.SRC.OLD",
        "RENAME PROD.SRC.LIB(A) -> PROD.SRC.LIB(B)",
        "SCRATCH PROD.TEMP",
    ]
    # Only the whole-dataset SCRATCH deletes a dataset.
    assert [e.action for e in result.dataset_events] == ["DELETE"]


@pytest.mark.unit
def test_icetool_ignores_literals_and_notes_using_dd() -> None:
    # #220
    src = (
        "//J JOB 1\n//S1 EXEC PGM=ICETOOL\n//TOOLIN DD *\n"
        "  SORT FROM(IN1) -\n       TO(SRT) USING(CTL1)\n"
        "  DISPLAY FROM(IN1) LIST(RPT) ON(1,8,CH) -\n"
        "       HEADER('ACCOUNT TO(X)') TITLE('IT''S FROM(Y)')\n/*\n"
    )
    assert _step(src).notes == [
        "SORT FROM(IN1) TO(SRT) USING(CTL1CNTL)",
        "DISPLAY FROM(IN1) LIST(RPT)",
    ]


@pytest.mark.unit
class TestTsoExecs:
    """#217: REXX/CLIST execs run under IKJEFT01 are invoked programs."""

    def test_systsin_implicit_and_explicit_execs(self) -> None:
        src = (
            "//J JOB 1\n//S1 EXEC PGM=IKJEFT01\n"
            "//SYSEXEC DD DSN=PROD.REXX.EXEC,DISP=SHR\n//SYSTSPRT DD SYSOUT=*\n"
            "//SYSTSIN DD *\n  %GDGMGR PROD.DAILY\n"
            "  EXEC 'PROD.REXX.EXEC(CLEANUP)' 'ARG1'\n"
            "  EX PROD.CLIST(SETUP)\n  CALL 'PROD.LOADLIB(PAYCALC)'\n/*\n"
        )
        result = _step(src)
        assert result.invoked_programs == ["PAYCALC", "GDGMGR", "CLEANUP", "SETUP"]
        assert "EXEC(GDGMGR)" in result.notes
        assert "EXEC(CLEANUP)" in result.notes

    def test_parm_exec(self) -> None:
        src = (
            "//J JOB 1\n//S4 EXEC PGM=IKJEFT01,PARM='%EXEC4 A B'\n//SYSTSIN DD DUMMY\n"
        )
        assert _step(src).invoked_programs == ["EXEC4"]

    def test_unqualified_exec_name_is_left_out(self) -> None:
        src = "//J JOB 1\n//S1 EXEC PGM=IKJEFT01\n//SYSTSIN DD *\n  EXEC MYEXEC\n/*\n"
        assert _step(src).invoked_programs == []


@pytest.mark.unit
class TestSystsinConcatenation:
    def test_unnamed_dd_after_systsin_is_tso_input(self):
        job = parse_jcl(
            "//J JOB 1\n"
            "//S1 EXEC PGM=IKJEFT01\n"
            "//SYSTSIN DD *\n"
            " DSN SYSTEM(DB2P)\n"
            "/*\n"
            "//        DD *\n"
            " DELETE 'MY.DATA.SET'\n"
            " BIND PLAN(X)\n"
            "/*\n"
            "//SYSIN DD *\n"
            " DELETE FROM T WHERE A=1;\n"
            "/*\n"
        )
        stmts = detect_sql_in_step(job.steps[0]).sql_statements
        assert stmts == [("BIND", "UTILITY", ""), ("DELETE", "DML", "SYSIN")]


def _profile_notes(src: str) -> list[str]:
    from lucille.jcl.program_profiles import analyze_job

    results = analyze_job(jp.parse_jcl(src))
    assert len(results) == 1
    return results[0].notes


@pytest.mark.unit
class TestSortOutfilJoinkeysDatasets:
    """#110: OUTFIL FNAMES=/FILES= outputs and JOINKEYS inputs are reported."""

    def test_outfil_fnames_outputs(self):
        src = (
            "//J JOB\n"
            "//S EXEC PGM=SORT\n"
            "//SORTIN DD DSN=A.IN,DISP=SHR\n"
            "//OUT1 DD DSN=A.OUT1,DISP=(NEW,CATLG)\n"
            "//OUT2 DD DSN=A.OUT2,DISP=(NEW,CATLG)\n"
            "//OTHER DD DSN=A.OTHER,DISP=SHR\n"
            "//SYSIN DD *\n"
            "  SORT FIELDS=COPY\n"
            "  OUTFIL FNAMES=OUT1,\n"
            "    INCLUDE=(1,1,CH,EQ,C'A')\n"
            "  OUTFIL FNAMES=OUT2,SAVE\n"
            "/*\n"
        )
        notes = _profile_notes(src)
        assert "input: A.IN" in notes
        assert "output: A.OUT1" in notes
        assert "output: A.OUT2" in notes
        assert not any("A.OTHER" in n for n in notes)

    def test_outfil_fnames_list_files_and_default(self):
        src = (
            "//J JOB\n"
            "//S EXEC PGM=SORT\n"
            "//SORTIN DD DSN=A.IN,DISP=SHR\n"
            "//SORTOUT DD DSN=A.MAIN,DISP=(NEW,CATLG)\n"
            "//SORTOF1 DD DSN=A.OF1,DISP=(NEW,CATLG)\n"
            "//SORTOFAB DD DSN=A.OFAB,DISP=(NEW,CATLG)\n"
            "//X DD DSN=A.X,DISP=(NEW,CATLG)\n"
            "//Y DD DSN=A.Y,DISP=(NEW,CATLG)\n"
            "//SYSIN DD *\n"
            "  SORT FIELDS=(1,4,CH,A)\n"
            "  OUTFIL FILES=(1,AB)\n"
            "  OUTFIL FNAMES=(X,Y)\n"
            "  OUTFIL INCLUDE=(1,1,CH,EQ,C'B')\n"
            "/*\n"
        )
        notes = _profile_notes(src)
        for dsn in ("A.MAIN", "A.OF1", "A.OFAB", "A.X", "A.Y"):
            assert f"output: {dsn}" in notes

    def test_joinkeys_default_ddnames(self):
        src = (
            "//J JOB\n"
            "//S EXEC PGM=SORT\n"
            "//SORTJNF1 DD DSN=A.LEFT,DISP=SHR\n"
            "//SORTJNF2 DD DSN=A.RIGHT,DISP=SHR\n"
            "//SORTOUT DD DSN=A.JOINED,DISP=(NEW,CATLG)\n"
            "//SYSIN DD *\n"
            "  JOINKEYS FILE=F1,FIELDS=(1,10,A)\n"
            "  JOINKEYS FILE=F2,FIELDS=(1,10,A)\n"
            "  REFORMAT FIELDS=(F1:1,80,F2:11,20)\n"
            "  SORT FIELDS=COPY\n"
            "/*\n"
        )
        notes = _profile_notes(src)
        assert "input: A.LEFT" in notes
        assert "input: A.RIGHT" in notes
        assert "output: A.JOINED" in notes

    def test_joinkeys_named_ddnames(self):
        src = (
            "//J JOB\n"
            "//S EXEC PGM=SORT\n"
            "//LEFT DD DSN=A.LEFT,DISP=SHR\n"
            "//RIGHT DD DSN=A.RIGHT,DISP=SHR\n"
            "//SORTOUT DD DSN=A.JOINED,DISP=(NEW,CATLG)\n"
            "//SYSIN DD *\n"
            "  JOINKEYS F1=LEFT,FIELDS=(1,10,A)\n"
            "  JOINKEYS F2=RIGHT,\n"
            "    FIELDS=(1,10,A)\n"
            "  SORT FIELDS=COPY\n"
            "/*\n"
        )
        notes = _profile_notes(src)
        assert "input: A.LEFT" in notes
        assert "input: A.RIGHT" in notes
