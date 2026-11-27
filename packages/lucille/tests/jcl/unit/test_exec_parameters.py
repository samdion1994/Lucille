"""
Tests for EXEC statement parameters.

Tests DYNAMNBR, MEMLIMIT, ACCT, ADDRSPC, DPRTY, PERFORM, RD parameters.
Following TDD - these tests will fail until we add the properties.
"""

import pytest

import lucille.jcl as jp
from lucille.jcl import explode_job, parse_jcl, validate_jcl
from lucille.jcl.errors import Severity
from lucille.jcl.program_profiles import analyze_job


class TestEXECParameters:
    """Test EXEC statement parameters."""

    def test_dynamnbr(self):
        """Test DYNAMNBR (dynamic allocation count)."""
        jcl = """//TEST JOB (ACCT),'TEST'
//STEP1 EXEC PGM=IKJEFT01,DYNAMNBR=50"""

        job = parse_jcl(jcl)
        assert job.steps[0].dynamnbr == 50

    def test_memlimit(self):
        """Test MEMLIMIT (memory limit above the bar)."""
        jcl = """//TEST JOB (ACCT),'TEST'
//STEP1 EXEC PGM=MYPROG,MEMLIMIT=2G"""

        job = parse_jcl(jcl)
        assert job.steps[0].memlimit == "2G"

    def test_acct(self):
        """Test ACCT (step-level accounting)."""
        jcl = """//TEST JOB (ACCT),'TEST'
//STEP1 EXEC PGM=MYPROG,ACCT=(1234,DEPT)"""

        job = parse_jcl(jcl)
        assert job.steps[0].acct is not None
        # ACCT is parsed as a list
        assert isinstance(job.steps[0].acct, list)

    def test_addrspc(self):
        """Test ADDRSPC (address space type)."""
        jcl = """//TEST JOB (ACCT),'TEST'
//STEP1 EXEC PGM=MYPROG,ADDRSPC=REAL"""

        job = parse_jcl(jcl)
        assert job.steps[0].addrspc == "REAL"

    def test_dprty(self):
        """Test DPRTY (dispatching priority)."""
        jcl = """//TEST JOB (ACCT),'TEST'
//STEP1 EXEC PGM=MYPROG,DPRTY=(10,5)"""

        job = parse_jcl(jcl)
        assert job.steps[0].dprty is not None

    def test_perform(self):
        """Test PERFORM (performance group)."""
        jcl = """//TEST JOB (ACCT),'TEST'
//STEP1 EXEC PGM=MYPROG,PERFORM=5"""

        job = parse_jcl(jcl)
        assert job.steps[0].perform == 5

    def test_rd(self):
        """Test RD (restart definition)."""
        jcl = """//TEST JOB (ACCT),'TEST'
//STEP1 EXEC PGM=MYPROG,RD=R"""

        job = parse_jcl(jcl)
        assert job.steps[0].rd == "R"

    def test_multiple_exec_parameters(self):
        """Test multiple EXEC parameters together."""
        jcl = """//TEST JOB (ACCT),'TEST'
//STEP1 EXEC PGM=MYPROG,
//       DYNAMNBR=50,
//       MEMLIMIT=2G,
//       ADDRSPC=REAL,
//       PERFORM=5"""

        job = parse_jcl(jcl)
        step = job.steps[0]
        assert step.dynamnbr == 50
        assert step.memlimit == "2G"
        assert step.addrspc == "REAL"
        assert step.perform == 5


class TestEXECRealWorldScenarios:
    """Test real-world scenarios from audit."""

    def test_db2_batch_job(self):
        """Test DB2 batch job from audit (Example 3)."""
        jcl = """//DB2JOB JOB (ACCT),'DB2 BATCH'
//STEP1 EXEC PGM=IKJEFT01,DYNAMNBR=50
//SYSTSPRT DD SYSOUT=*
//SYSTSIN DD *
  DSN SYSTEM(DB2P)
  RUN PROGRAM(MYPROG) PLAN(MYPLAN)
  END
/*
//SYSPRINT DD SYSOUT=*"""

        job = parse_jcl(jcl)
        assert job.name == "DB2JOB"
        assert len(job.steps) == 1
        assert job.steps[0].program == "IKJEFT01"
        assert job.steps[0].dynamnbr == 50

    def test_exec_with_region_and_time(self):
        """Test EXEC with existing parameters plus new ones."""
        jcl = """//TEST JOB (ACCT),'TEST'
//STEP1 EXEC PGM=MYPROG,
//       REGION=4096K,
//       TIME=1440,
//       DYNAMNBR=50,
//       MEMLIMIT=2G"""

        job = parse_jcl(jcl)
        step = job.steps[0]
        # Existing parameters still work
        assert "REGION" in step.parameters
        assert "TIME" in step.parameters
        # New parameters accessible via properties
        assert step.dynamnbr == 50
        assert step.memlimit == "2G"


_JOB = "//J JOB (A),'X'\n"


def _messages(jcl: str, level: str = "semantic") -> list[str]:
    return [e.message for e in validate_jcl(jcl, level=level)]


@pytest.mark.unit
class TestDDBeforeFirstExec:
    def test_misplaced_dd_is_an_error(self):
        jcl = _JOB + "//INPUT DD DSN=A.B,DISP=SHR\n//S1 EXEC PGM=A\n"
        job = parse_jcl(jcl)
        assert job.steps[0].get_dd("INPUT") is not None
        assert job.statement_findings[0][0] == 2
        findings = validate_jcl(jcl, level="basic")
        assert [(e.line_number, e.severity) for e in findings] == [(2, Severity.ERROR)]
        assert "DD INPUT comes before the first EXEC" in findings[0].message

    @pytest.mark.parametrize("name", ["JOBLIB", "JOBCAT", "SYSCHK"])
    def test_job_level_dds_allowed(self, name):
        jcl = _JOB + f"//{name} DD DSN=A.B,DISP=SHR\n// DD DSN=A.C,DISP=SHR\n"
        jcl += "//S1 EXEC PGM=A\n"
        assert _messages(jcl) == []

    def test_strict_parse_raises(self):
        from lucille.jcl.errors import JCLValidationError

        with pytest.raises(JCLValidationError, match="before the first EXEC"):
            parse_jcl(_JOB + "//I DD DUMMY\n//S1 EXEC PGM=A\n", strict_mode=True)


@pytest.mark.unit
class TestUnnamedDDAfterExec:
    def test_reported(self):
        jcl = _JOB + "//S EXEC PGM=A\n//  DD DSN=A.B,DISP=SHR\n"
        findings = validate_jcl(jcl, level="basic")
        assert [f.line_number for f in findings] == [3]
        assert "unnamed DD statement right after EXEC" in findings[0].message

    def test_concatenation_is_fine(self):
        jcl = (
            _JOB + "//S EXEC PGM=A\n//L DD DSN=A.B,DISP=SHR\n//  DD DSN=A.C,DISP=SHR\n"
        )
        assert _messages(jcl) == []


def _messages_2(jcl: str, level: str = "semantic", **kwargs: object) -> list[str]:
    return [e.message for e in validate_jcl(jcl, level=level, **kwargs)]


def _has(messages: list[str], fragment: str) -> bool:
    return any(fragment in m for m in messages)


# ---------------------------------------------------------------------------
# Pass 7
# ---------------------------------------------------------------------------


@pytest.mark.unit
class TestParenthesisedProgramName:
    @pytest.mark.parametrize(
        ("operand", "message"),
        [
            ("PGM=(A,B)", "EXEC PGM= must name one program, got (A,B)"),
            ("PROC=(A,B)", "EXEC PROC= must name one procedure, got (A,B)"),
            ("(A,B)", "EXEC PROC= must name one procedure, got (A,B)"),
        ],
    )
    def test_clean_error(self, operand, message):
        from lucille.jcl.errors import JCLSyntaxError

        jcl = _JOB + f"//S EXEC {operand}\n"
        with pytest.raises(JCLSyntaxError, match=r"must name one"):
            parse_jcl(jcl)
        assert _messages_2(jcl) == [message]


# ---------------------------------------------------------------------------
# Pass 18 / 19
# ---------------------------------------------------------------------------


@pytest.mark.unit
class TestParm:
    def test_parm_over_100_characters(self):
        part = "A" * 45
        jcl = "//J    JOB 1\n" + (
            f"//S    EXEC PGM=X,PARM=('{part}',\n//             '{part}',\n"
            f"//             '{part}')\n"
        )
        assert _messages_2(jcl, "basic") == [
            (
                "PARM on step S is 137 characters long; z/OS passes at most 100 "
                "(use PARMDD for more)"
            )
        ]

    def test_parm_of_100_characters_accepted(self):
        jcl = "//J JOB 1\n//S EXEC PGM=X,PARM='" + "A" * 50 + "',\n"
        jcl += "//  REGION=0M\n"
        assert _messages_2(jcl) == []

    def test_long_parm_after_proc_substitution(self):
        jcl = "//J JOB 1\n//P PROC V=\n//S EXEC PGM=X,PARM='&V.&V'\n// PEND\n"
        jcl += "//R EXEC P,V='" + "B" * 60 + "'\n"
        job = parse_jcl(jcl)
        assert parse_jcl(jcl).validate() == []
        findings = explode_job(job).validate()
        assert any("characters long" in f.message for f in findings)

    def test_parm_and_parmdd(self):
        jcl = "//J JOB 1\n//T EXEC PGM=Y,PARM=ABC,PARMDD=MYDD\n//MYDD DD *\nX\n/*\n"
        assert _messages_2(jcl, "basic") == [
            "PARM and PARMDD are both coded on step T; they are mutually exclusive"
        ]

    def test_parm_override_and_parmdd_override(self):
        jcl = "//J JOB 1\n//P PROC\n//S EXEC PGM=X\n// PEND\n"
        jcl += "//R EXEC P,PARM.S=A,PARMDD.S=DD1\n"
        assert _has(_messages_2(jcl), "PARM.S and PARMDD.S are both coded on step R")


def _analysis(src: str) -> dict[str, object]:
    return {r.step_name: r for r in analyze_job(jp.parse_jcl(src))}


@pytest.mark.unit
def test_dfsrrc00_batch_region_names_its_application_program() -> None:
    # #201
    src = (
        "//IMSJOB   JOB (ACCT),'IMS',CLASS=A\n"
        "//BMP      EXEC PGM=DFSRRC00,PARM='BMP,ACCTUPD,ACCTPSB'\n"
        "//DLI      EXEC PGM=DFSRRC00,PARM=(DLI,LOANPMT,LOANPSB)\n"
        "//MSG      EXEC PGM=DFSRRC00,PARM='MSG,001'\n"
    )
    by_step = _analysis(src)
    assert by_step["BMP"].invoked_programs == ["ACCTUPD"]
    assert by_step["DLI"].invoked_programs == ["LOANPMT"]
    assert by_step["MSG"].invoked_programs == []


@pytest.mark.unit
class TestExecIntegerAccessors:
    def test_unresolved_symbol_returns_none(self):
        job = parse_jcl("//J JOB 1\n//S1 EXEC PGM=X,DYNAMNBR=&N,PERFORM=&P\n")
        step = job.steps[0]
        assert step.dynamnbr is None
        assert step.perform is None

    def test_numeric_values_still_parsed(self):
        job = parse_jcl("//J JOB 1\n//S1 EXEC PGM=X,DYNAMNBR=20,PERFORM=3\n")
        assert job.steps[0].dynamnbr == 20
        assert job.steps[0].perform == 3


class TestUnknownStatementWarning:
    """An unrecognized statement type must be recorded, not just DEBUG-logged
    and forgotten."""

    def test_unknown_statement_recorded_on_job_warnings(self):
        jcl = "//J JOB 1\n//S EXEC PGM=IEFBR14\n//BOGUS FROBNICATE FOO=BAR\n"
        job = parse_jcl(jcl)
        assert any("FROBNICATE" in w for w in job.warnings)
        assert len(job.steps) == 1
