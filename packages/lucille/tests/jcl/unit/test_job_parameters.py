"""
Tests for JOB statement parameters.

Tests BYTES, LINES, PAGES, SYSAFF, SCHENV parameters.
Following TDD - these tests will fail until we add the properties.
"""

import pytest

from lucille.jcl import ParserConfig, parse_jcl, validate_jcl
from lucille.jcl._job_builder import JobBuilder
from lucille.jcl._source_scanner import _xmit_data_delimiter
from lucille.jcl.errors import JCLStructureError, JCLSyntaxError, JCLValidationError
from lucille.jcl.parser import _parse_parameters


class TestJOBParameters:
    """Test JOB statement parameters."""

    def test_bytes_limit(self):
        """Test BYTES (output byte limit)."""
        jcl = "//MYJOB JOB (ACCT),'USER',BYTES=(1000,CANCEL)"

        job = parse_jcl(jcl)
        assert job.bytes_limit is not None
        # BYTES is parsed as a list
        assert isinstance(job.bytes_limit, list)

    def test_lines_limit(self):
        """Test LINES (output line limit)."""
        jcl = "//MYJOB JOB (ACCT),'USER',LINES=(5000,WARNING)"

        job = parse_jcl(jcl)
        assert job.lines_limit is not None

    def test_pages_limit(self):
        """Test PAGES (output page limit)."""
        jcl = "//MYJOB JOB (ACCT),'USER',PAGES=(100,CANCEL)"

        job = parse_jcl(jcl)
        assert job.pages_limit is not None

    def test_sysaff(self):
        """Test SYSAFF (system affinity)."""
        jcl = "//MYJOB JOB (ACCT),'USER',SYSAFF=SYS1"

        job = parse_jcl(jcl)
        assert job.sysaff == "SYS1"

    def test_schenv(self):
        """Test SCHENV (scheduling environment)."""
        jcl = "//MYJOB JOB (ACCT),'USER',SCHENV=PROD"

        job = parse_jcl(jcl)
        assert job.schenv == "PROD"

    def test_multiple_job_parameters(self):
        """Test multiple JOB parameters together."""
        jcl = """//MYJOB JOB (ACCT),'USER',
//       BYTES=(1000,CANCEL),
//       LINES=(5000,WARNING),
//       SYSAFF=SYS1"""

        job = parse_jcl(jcl)
        assert job.bytes_limit is not None
        assert job.lines_limit is not None
        assert job.sysaff == "SYS1"


class TestJOBRealWorldScenarios:
    """Test real-world scenarios."""

    def test_job_with_resource_limits(self):
        """Test JOB with resource limits."""
        jcl = """//PRODJOB JOB (ACCT),'PRODUCTION',
//       CLASS=A,
//       MSGCLASS=X,
//       BYTES=(10000,CANCEL),
//       LINES=(50000,WARNING),
//       SYSAFF=SYS1
//STEP1 EXEC PGM=MYPROG"""

        job = parse_jcl(jcl)
        assert job.name == "PRODJOB"
        assert job.bytes_limit is not None
        assert job.lines_limit is not None
        assert job.sysaff == "SYS1"
        # Existing parameters still work
        assert "CLASS" in job.parameters
        assert "MSGCLASS" in job.parameters

    def test_job_parameters_none_when_not_specified(self):
        """Test that JOB properties return None when not specified."""
        jcl = "//SIMPLEJOB JOB (ACCT),'USER'"

        job = parse_jcl(jcl)
        assert job.bytes_limit is None
        assert job.lines_limit is None
        assert job.pages_limit is None
        assert job.sysaff is None
        assert job.schenv is None


_JOB = "//J JOB (A),'X'\n"


def _messages(jcl: str, level: str = "semantic", **kwargs: object) -> list[str]:
    return [e.message for e in validate_jcl(jcl, level=level, **kwargs)]


# ---------------------------------------------------------------------------
# Pass 10
# ---------------------------------------------------------------------------


@pytest.mark.unit
class TestStatementsBeforeJob:
    @pytest.mark.parametrize(
        ("record", "statement"),
        [
            ("//JOBLIB DD DSN=A,DISP=SHR", "DD"),
            ("// SET C=B", "SET"),
            ("//JL JCLLIB ORDER=A", "JCLLIB"),
            ("//O OUTPUT CLASS=A", "OUTPUT"),
        ],
    )
    def test_reported(self, record, statement):
        jcl = record + "\n" + _JOB + "//S EXEC PGM=A\n"
        assert _messages(jcl, "basic") == [
            (
                f"{statement} statement comes before the JOB statement; only JES "
                "control statements and comments may precede it"
            )
        ]

    def test_jes_statement_before_job_accepted(self):
        assert _messages("/*JOBPARM S=X\n" + _JOB + "//S EXEC PGM=A\n") == []

    def test_restart_naming_no_step(self):
        jcl = "//J JOB (A),'X',RESTART=NOPE\n//S EXEC PGM=A\n"
        assert _messages(jcl) == ["RESTART=NOPE names no step of job J"]

    def test_restart_forms_accepted(self):
        for restart in ("*", "S", "(S.PS1)", "(S,CHK1)"):
            jcl = f"//J JOB (A),'X',RESTART={restart}\n//S EXEC PGM=A\n"
            assert _messages(jcl) == [], restart


# ---------------------------------------------------------------------------
# Pass 12
# ---------------------------------------------------------------------------


@pytest.mark.unit
class TestDuplicateKeywords:
    @pytest.mark.parametrize(
        ("jcl", "message"),
        [
            (
                "//J JOB (A),'X',CLASS=A,CLASS=B\n//S EXEC PGM=A\n",
                "keyword CLASS is coded more than once on the JOB statement",
            ),
            (
                _JOB + "//S EXEC PGM=A,PGM=B\n",
                "keyword PGM is coded more than once on the EXEC statement",
            ),
            (
                _JOB + "//S EXEC PGM=A\n//D DD DSN=A,DISP=SHR,\n//   DISP=OLD\n",
                "keyword DISP is coded more than once on the DD statement",
            ),
            (
                _JOB + "//S EXEC PGM=A\n//D DD DSN=A,DSNAME=B,DISP=SHR\n",
                (
                    "DSN and DSNAME are the same keyword and are both coded on the "
                    "DD statement"
                ),
            ),
            (
                _JOB + "//S EXEC PGM=A\n//D DD DSN=A,VOL=SER=X,VOLUME=SER=Y,DISP=OLD\n",
                (
                    "VOL and VOLUME are the same keyword and are both coded on the "
                    "DD statement"
                ),
            ),
        ],
    )
    def test_reported_as_error(self, jcl, message):
        assert _messages(jcl, "basic") == [message]

    def test_strict_parse_rejects(self):
        from lucille.jcl.errors import JCLValidationError

        with pytest.raises(JCLValidationError):
            parse_jcl(
                _JOB + "//S EXEC PGM=A\n//D DD DSN=A,DISP=SHR,DISP=OLD\n",
                strict_mode=True,
            )


# ---------------------------------------------------------------------------
# Passes 13 and 14
# ---------------------------------------------------------------------------


@pytest.mark.unit
class TestCntlAndOutput:
    def test_undefined_cntl_reference(self):
        jcl = _JOB + "//S EXEC PGM=A\n//D DD SYSOUT=A,CNTL=*.NOPE\n"
        assert _messages(jcl) == ["CNTL=*.NOPE references an undefined CNTL statement"]

    def test_defined_cntl_reference_accepted(self):
        jcl = _JOB + (
            "//S EXEC PGM=A\n//C CNTL\n PRINTDEV X\n// ENDCNTL\n"
            "//D DD SYSOUT=A,CNTL=*.C\n"
        )
        assert _messages(jcl) == []

    def test_stray_endcntl(self):
        jcl = _JOB + "//S EXEC PGM=A\n// ENDCNTL\n"
        assert _messages(jcl, "basic") == ["ENDCNTL statement with no CNTL to end"]

    def test_cntl_without_endcntl(self):
        jcl = _JOB + "//S EXEC PGM=A\n//C CNTL\n PRINTDEV X\n//D DD DUMMY\n"
        assert _messages(jcl, "basic") == ["CNTL C has no matching ENDCNTL"]

    def test_duplicate_output_names(self):
        jcl = _JOB + "//O1 OUTPUT CLASS=A\n//O1 OUTPUT CLASS=B\n//S EXEC PGM=A\n"
        assert _messages(jcl, "basic") == [
            (
                "OUTPUT statement O1 repeats the name of the OUTPUT statement on "
                "line 2 in the same scope"
            )
        ]

    def test_same_output_name_in_another_step_accepted(self):
        jcl = _JOB + (
            "//S1 EXEC PGM=A\n//O1 OUTPUT CLASS=A\n//S2 EXEC PGM=B\n"
            "//O1 OUTPUT CLASS=B\n"
        )
        assert _messages(jcl) == []

    def test_nameless_output(self):
        jcl = _JOB + "// OUTPUT CLASS=A\n//S EXEC PGM=A\n"
        assert _messages(jcl, "basic") == [
            "OUTPUT statement has no name; z/OS requires one"
        ]

    @pytest.mark.parametrize("sysout", ["A", "*", "(A,,F1)", "(,)", "&C"])
    def test_sysout_class_accepted(self, sysout):
        jcl = _JOB + f"//S EXEC PGM=A\n//D DD SYSOUT={sysout}\n"
        assert _messages(jcl) == []

    def test_sysout_class_too_long(self):
        jcl = _JOB + "//S EXEC PGM=A\n//D DD SYSOUT=AB\n"
        assert _messages(jcl) == [
            "SYSOUT class 'AB' on DD D must be one character (A-Z, 0-9) or *"
        ]


_JOB_2 = "//J JOB (A),'X',CLASS=A\n"


@pytest.mark.unit
class TestJes2CommentField:
    def _jes(self, line: str):
        job = parse_jcl(_JOB_2 + line + "\n//S1 EXEC PGM=IEFBR14\n")
        return job.jes_typed_statements[0]

    def test_route(self):
        stmt = self._jes("/*ROUTE PRINT RMT5                    ROUTE OUTPUT TO REMOTE")
        assert stmt.subcommand == "PRINT"
        assert stmt.destination == "RMT5"

    def test_notify(self):
        assert self._jes("/*NOTIFY USER1       TELL USER1").destination == "USER1"

    def test_priority(self):
        assert self._jes("/*PRIORITY 5          HIGH").value == 5

    def test_netacct(self):
        assert self._jes("/*NETACCT ACCT01     NETWORK ACCT").account == "ACCT01"

    def test_xmit(self):
        stmt = self._jes("/*XMIT NODE2 DLM=ZZ       SEND")
        assert stmt.destination == "NODE2"
        assert stmt.dlm == "ZZ"


@pytest.mark.unit
class TestJesQuotedComma:
    """#190: a quoted value keeps its comma."""

    def test_netacct_pname_with_comma(self):
        job = parse_jcl(
            "//MYJOB JOB (1),'X'\n"
            "//*NETACCT PNAME='SMITH,J',DEPT=D1\n"
            "//S1 EXEC PGM=IEFBR14\n"
        )
        assert job.jes_typed_statements[0].parameters == {
            "PNAME": "'SMITH,J'",
            "DEPT": "D1",
        }

    def test_jobparm_forms_with_comma_and_doubled_quote(self):
        job = parse_jcl(
            "//MYJOB JOB (1),'X'\n"
            "/*JOBPARM ROOM=A1,FORMS='AB,C''D'\n"
            "//S1 EXEC PGM=IEFBR14\n"
        )
        params = job.jes_typed_statements[0].parameters
        assert params["ROOM"] == "A1"
        assert params["FORMS"] == "'AB,C''D'"
        assert "_pos0" not in params


@pytest.mark.unit
def test_job_with_nothing_to_run_is_still_an_error_issue_98():
    src = "//J JOB 1\n//* only a comment\n"
    messages = [e.message for e in validate_jcl(src)]
    assert "Job must contain at least one execution step" in messages
    with pytest.raises(JCLValidationError):
        parse_jcl(src, strict_mode=True)


@pytest.mark.unit
def test_job_level_orphan_dd_still_reported_issue_98():
    src = "//J JOB 1\n//D DD DSN=A.B,DISP=SHR\n"
    with pytest.raises(JCLStructureError):
        parse_jcl(src, strict_mode=True)


@pytest.mark.unit
class TestJesOperandFieldComment:
    def test_jobparm_comment_not_in_last_value(self):
        job = parse_jcl(
            "//J JOB 1\n/*JOBPARM LINES=100,CARDS=5 SOME COMMENT\n//S1 EXEC PGM=X\n"
        )
        (jobparm,) = job.jes_typed_statements
        assert jobparm.parameters == {"LINES": "100", "CARDS": "5"}
        assert jobparm.raw == "LINES=100,CARDS=5 SOME COMMENT"

    def test_jes3_main_comment_not_in_last_value(self):
        job = parse_jcl("//J JOB 1\n//*MAIN CLASS=A RUN FIRST\n//S1 EXEC PGM=X\n")
        (main,) = job.jes_typed_statements
        assert main.parameters == {"CLASS": "A"}

    def test_jes3_operator_message_kept_whole(self):
        job = parse_jcl("//J JOB 1\n//*OPERATOR MOUNT TAPE NOW\n//S1 EXEC PGM=X\n")
        (op,) = job.jes_typed_statements
        assert op.parameters == {"_pos0": "MOUNT TAPE NOW"}


_REMOTE = "//J2 JOB (B),'Y'\n//S9 EXEC PGM=REMOTE\n"


@pytest.mark.unit
class TestXmitData:
    """#117: XMIT honours DLM=, and JES2 ``/*XMIT`` data is not parsed."""

    def test_xmit_dlm_ends_transmitted_data(self):
        job = parse_jcl(
            "//J1 JOB (A),'X'\n//X1 XMIT DEST=NODE2,DLM=$$\n"
            + _REMOTE
            + "$$\n//S1 EXEC PGM=LOCAL\n"
        )
        assert [s.program for s in job.steps] == ["LOCAL"]
        assert not any("never closed" in w for w in job.warnings)

    def test_jes2_xmit_dlm_ends_transmitted_data(self):
        job = parse_jcl(
            "//J1 JOB (A),'X'\n/*XMIT NODE2 DLM=$$\n"
            + _REMOTE
            + "$$\n//S1 EXEC PGM=LOCAL\n"
        )
        assert job.name == "J1"
        assert [s.program for s in job.steps] == ["LOCAL"]
        assert job.jes_statements == ["/*XMIT NODE2 DLM=$$"]

    @pytest.mark.parametrize("xmit", ["//X1 XMIT DEST=NODE2", "/*XMIT NODE2"])
    def test_default_delimiter_is_slash_star_not_slash_slash(self, xmit):
        job = parse_jcl(
            "//J1 JOB (A),'X'\n" + xmit + "\n" + _REMOTE + "/*\n//S1 EXEC PGM=LOCAL\n"
        )
        assert [s.program for s in job.steps] == ["LOCAL"]

    def test_xmit_dlm_on_continuation_record_and_slash_star_is_data(self):
        job = parse_jcl(
            "//J1 JOB (A),'X'\n//S0 EXEC PGM=A\n//X1 XMIT DEST=NODE2,\n//   DLM=$$\n"
            "//J2 JOB (B),'Y'\n/*\n$$\n//S1 EXEC PGM=LOCAL\n"
        )
        xmit = job.steps[0].dd_statements[0]
        assert xmit.parameters == {"DEST": "NODE2", "DLM": "$$"}
        assert xmit.inline_data == "//J2 JOB (B),'Y'\n/*"
        assert [s.name for s in job.steps] == ["S0", "S1"]

    def test_quoted_dlm_and_jes3_dialect(self):
        job = parse_jcl(
            "//J1 JOB (A),'X'\n/*XMIT NODE2 DLM='ZZ'\n" + _REMOTE + "ZZ\n"
            "//S1 EXEC PGM=LOCAL\n",
            config=ParserConfig(dialect="jes3"),
        )
        assert [s.program for s in job.steps] == ["LOCAL"]

    def test_unterminated_xmit_data_is_reported(self):
        job = parse_jcl("//J1 JOB (A),'X'\n//X1 XMIT DEST=NODE2,DLM=$$\n" + _REMOTE)
        assert job.steps == []
        assert any("never closed by its delimiter '$$'" in w for w in job.warnings)

    def test_malformed_xmit_dlm_raises(self):
        with pytest.raises(JCLSyntaxError, match="DLM= must be"):
            parse_jcl(
                "//J1 JOB (A),'X'\n//X1 XMIT DEST=NODE2,DLM=(A,B)\n" + _REMOTE + "/*\n"
            )

    def test_unbalanced_xmit_operands_keep_default_delimiter(self):
        assert _xmit_data_delimiter("DEST=(NODE2") == ("/*", False)
        assert _xmit_data_delimiter("") == ("/*", False)

    def test_dd_star_right_after_unfinished_dd_opens_data(self):
        job = parse_jcl(
            "//J1 JOB (A),'X'\n//S0 EXEC PGM=A\n//D1 DD DSN=A,\n//D2 DD *\n"
            "DATA\n/*\n//S1 EXEC PGM=B\n"
        )
        dds = job.steps[0].dd_statements
        assert dds[1].inline_data == "DATA"
        assert [s.name for s in job.steps] == ["S0", "S1"]


class TestDuplicateParameterWarning:
    """A repeated keyword parameter overwrites the earlier value; that must
    now be recorded on Job.warnings instead of vanishing silently."""

    def test_duplicate_dsn_overwrites_but_warns(self):
        jcl = (
            "//J JOB 1\n//S EXEC PGM=X\n//D1 DD DSN=FIRST.DSN,DISP=SHR,DSN=SECOND.DSN\n"
        )
        job = parse_jcl(jcl)
        dd = job.steps[0].dd_statements[0]
        assert dd.parameters["DSN"] == "SECOND.DSN"
        assert any("duplicate parameter 'DSN'" in w for w in job.warnings)
        assert any("FIRST.DSN" in w and "SECOND.DSN" in w for w in job.warnings)

    def test_no_warning_when_no_duplicate(self):
        jcl = "//J JOB 1\n//S EXEC PGM=X\n//D1 DD DSN=A.B,DISP=SHR\n"
        job = parse_jcl(jcl)
        assert job.warnings == []

    def test_parse_parameters_records_duplicate_directly(self):
        warnings: list[str] = []
        params = _parse_parameters(
            "DSN=A,DSN=B,DSN=C", line_number=5, warnings=warnings
        )
        assert params["DSN"] == "C"
        assert len(warnings) == 2
        assert all("Line 5" in w for w in warnings)

    def test_parse_parameters_no_warnings_list_is_safe(self):
        # Default call (no warnings list) must not raise or change behavior.
        params = _parse_parameters("DSN=A,DSN=B")
        assert params["DSN"] == "B"

    def test_duplicate_symbolics_proc_exec_first_wins_and_set_last_wins(self):
        from lucille.jcl import explode_job

        jcl = (
            "//DUPJOB   JOB (ACCT),'DUP'\n"
            "//         SET S=FIRST,S=LAST\n"
            "//P1       PROC A=FIRSTA,A=LASTA,B=DEF1,C=,C=LATER\n"
            "//S1       EXEC PGM=MYPGM,PARM='&S/&A/&B/&C'\n"
            "//         PEND\n"
            "//C1       EXEC P1,B=FIRSTB,B=LASTB\n"
        )
        job = parse_jcl(jcl)
        assert job.set_statements["S"] == "LAST"
        proc = job.procedures[0]
        assert proc.name == "P1"
        assert proc.parameters["A"] == "FIRSTA"
        assert proc.parameters["C"] == ""
        assert job.steps[0].parameters["B"] == "FIRSTB"
        exploded = explode_job(job)
        assert exploded.steps[0].parameters["PARM"] == "LAST/FIRSTA/FIRSTB/"


class TestValidateJclReturnsStructureErrors:
    """validate_jcl() must return a list of ParseError, never raise, even
    for structural failures like a DD statement with no EXEC in the job."""

    def test_dd_before_any_exec_returns_error_not_raise(self):
        jcl = "//J JOB 1\n//DD1 DD DSN=ORPHAN,DISP=SHR\n"
        errors = validate_jcl(jcl, level="semantic")
        assert len(errors) == 1
        assert "DD statement found before any EXEC step" in errors[0].message

    def test_strict_parse_still_raises_directly(self):
        import pytest

        jcl = "//J JOB 1\n//DD1 DD DSN=ORPHAN,DISP=SHR\n"
        with pytest.raises(JCLStructureError):
            parse_jcl(jcl, strict_mode=True)


class TestPreJobJesStatementsPreserved:
    """JES2/JES3 control cards (e.g. /*JOBPARM) may legally precede the JOB
    statement; they must not be silently dropped."""

    def test_jes_statement_before_job_recorded(self):
        jcl = "/*JOBPARM SYSAFF=SYS1\n//J JOB\n//S EXEC PGM=A\n"
        job = parse_jcl(jcl)
        assert any("JOBPARM" in s for s in job.jes_statements)

    def test_jes_statement_after_job_still_recorded(self):
        jcl = "//J JOB\n/*JOBPARM SYSAFF=SYS1\n//S EXEC PGM=A\n"
        job = parse_jcl(jcl)
        assert any("JOBPARM" in s for s in job.jes_statements)


class TestJobSecondPositionalParameterPreserved:
    """//job JOB (acct),'programmer-name',keyword=value,... has two legal
    positional operands. _create_job_from_statement() only ever read _pos_0
    (into accounting_info); its dict comprehension then stripped *every*
    positional key -- including _pos_1 -- from job.parameters, discarding
    the programmer-name operand with no trace anywhere on the Job object."""

    def test_split_parameters_preserves_leading_empty_positional(self):
        # A leading comma (omitted accounting info) must leave an empty
        # placeholder, not silently shift every later positional down one
        # index -- mirrors the existing DISP=(,CATLG,DELETE) fix for
        # _parse_list_parameter.
        params = _parse_parameters(",PROGRAMMER1,CLASS=A", line_number=1)
        assert params.get("_pos_0") == ""
        assert params.get("_pos_1") == "PROGRAMMER1"

    def test_second_positional_survives_to_job_parameters(self):
        jcl = "//J JOB (ACCT),'PROGRAMMER NAME',CLASS=A\n//S EXEC PGM=X\n"
        job = parse_jcl(jcl)
        assert job.accounting_info == "ACCT"
        assert "PROGRAMMER NAME" in job.parameters.values()


class TestStatementsBeforeJobStatement:
    """SET/EXPORT/JCLLIB/INCLUDE/OUTPUT handlers all began with ``if
    self.job:``, so in a JOB-less member -- a cataloged procedure, an
    included member -- every one of them was dropped without a trace."""

    def test_set_before_job_is_applied(self):
        jcl = (
            "// SET HLQ=PROD\n"
            "//J JOB (A)\n"
            "//S1 EXEC PGM=X\n"
            "//D1 DD DSN=&HLQ..FILE,DISP=SHR\n"
        )
        job = parse_jcl(jcl)
        assert job.set_statements["HLQ"] == "PROD"
        assert job.steps[0].dd_statements[0].dataset_name == "PROD.FILE"

    def test_later_set_wins_over_one_seen_before_the_job_card(self):
        jcl = "// SET HLQ=OLD\n//J JOB (A)\n// SET HLQ=NEW\n//S1 EXEC PGM=X\n"
        assert parse_jcl(jcl).set_statements["HLQ"] == "NEW"

    def test_job_less_proc_member_keeps_set_include_jcllib_and_output(self):
        jcl = (
            "//MYPROC PROC P=A\n"
            "// SET FOO=BAR\n"
            "// JCLLIB ORDER=(MY.PROCLIB)\n"
            "// EXPORT SYMLIST=(FOO)\n"
            "//OUT1 OUTPUT CLASS=A\n"
            "//S1 EXEC PGM=IEFBR14\n"
            "//    PEND\n"
        )
        job = parse_jcl(jcl)
        assert job.set_statements == {"FOO": "BAR"}
        assert job.jcllib_order == ["MY.PROCLIB"]
        assert job.exported_symbols == {"FOO"}
        assert [o.name for o in job.output_statements] == ["OUT1"]

    def test_conditional_before_job_is_kept(self):
        builder = JobBuilder()
        from lucille.jcl.parser import parse_statement

        builder.handle_statement(parse_statement("// IF (RC = 0) THEN", 1), 1)
        builder.handle_statement(parse_statement("//J JOB (A)", 2), 2)
        job = builder.finish()
        assert len(job.conditionals) == 1
        assert "RC" in job.conditionals[0].condition


class TestJes3ControlStatements:
    """JES3 control statements share the ``//*`` prefix with comments and were
    thrown away with them."""

    def test_jes3_statements_are_captured(self):
        jcl = (
            "//*MAIN CLASS=A,LINES=(50,W)\n"
            "//J JOB (A)\n"
            "//*FORMAT PR,DDNAME=,DEST=RMT10\n"
            "//S1 EXEC PGM=X\n"
        )
        job = parse_jcl(jcl)
        names = [s.name.upper() for s in job.jes_typed_statements]
        assert names == ["FORMAT", "MAIN"]
        main = next(s for s in job.jes_typed_statements if s.name.upper() == "MAIN")
        assert main.parameters["CLASS"] == "A"

    def test_ordinary_comments_are_not_mistaken_for_jes3_statements(self):
        jcl = (
            "//J JOB (A)\n"
            "//* MAIN PROCESSING STEP\n"
            "//*  FORMAT THE REPORT\n"
            "//S1 EXEC PGM=X\n"
        )
        job = parse_jcl(jcl)
        assert job.jes_typed_statements == []
        assert job.jes_statements == []

    def test_jes3_route_xeq_still_typed(self):
        jcl = "//J JOB (A)\n//*ROUTE XEQ NODE1\n//S1 EXEC PGM=X\n"
        route = parse_jcl(jcl).jes_typed_statements[0]
        assert route.node == "NODE1"


class TestJobLevelXmitWarns:
    """Job-level XMIT data has nowhere to be stored, so it is discarded -- but
    the job now says so instead of losing the records quietly."""

    def test_job_level_xmit_reports_the_discarded_data(self):
        jcl = "//J JOB (A)\n//    XMIT DEST=NODE1\n//DATA HERE\n/*\n//S1 EXEC PGM=X\n"
        job = parse_jcl(jcl)
        assert any("XMIT" in w for w in job.warnings)
