"""Unit tests for invoked-program extraction from SYSTSIN/SYSIN control text.

Covers the shared :func:`extract_invoked_programs` helper and the
IKJEFT01 / DB2-batch profiles that surface application programs hidden behind
TSO / DSN wrappers.
"""

from __future__ import annotations

import pytest

import lucille.jcl as jp
from lucille.jcl.program_profiles import analyze_job, get_profile
from lucille.jcl.program_profiles._invoked import (
    _normalize_control_text,
    extract_invoked_programs,
)
from lucille.jcl.program_profiles.idcams import idcams_dataset_uses


class TestExtractInvokedPrograms:
    def test_empty_and_none(self):
        assert extract_invoked_programs(None) == []
        assert extract_invoked_programs("") == []
        assert extract_invoked_programs("  LISTCAT ENTRIES(X)\n") == []

    def test_run_program(self):
        progs = extract_invoked_programs(
            "DSN SYSTEM(DB2P)\nRUN PROGRAM(PAYROLL) PLAN(PAYPLAN)"
        )
        assert [(p.name, p.via) for p in progs] == [("PAYROLL", "RUN PROGRAM")]

    def test_call_quoted_dataset_member(self):
        progs = extract_invoked_programs("CALL 'PROD.LOAD.LIB(BILLRUN)'")
        assert [(p.name, p.via) for p in progs] == [("BILLRUN", "CALL")]

    def test_call_current_lib_member(self):
        progs = extract_invoked_programs("CALL *(REPORTX)")
        assert [p.name for p in progs] == ["REPORTX"]

    def test_call_bare_name_with_parms(self):
        progs = extract_invoked_programs("CALL PGMABC 'PARM1,PARM2'")
        assert [p.name for p in progs] == ["PGMABC"]

    def test_call_quoted_simple_name(self):
        progs = extract_invoked_programs("CALL 'PGMXYZ'")
        assert [p.name for p in progs] == ["PGMXYZ"]

    def test_call_parens_in_parameters_not_treated_as_member(self):
        # Parentheses inside the parameter operand must not be read as a member.
        progs = extract_invoked_programs("CALL PGM,'PARM(MEM)'")
        assert [p.name for p in progs] == ["PGM"]

    @pytest.mark.parametrize(
        ("text", "expected"),
        [
            # userid.LOADLIB.LOAD(PAYROLL): the member is the program (#256).
            ("CALL LOADLIB(PAYROLL)", ["PAYROLL"]),
            ("CALL 'MYLIB(PGMY)'", ["PGMY"]),
            # userid.LOAD(PGMX)
            ("CALL (PGMX)", ["PGMX"]),
            ("CALL MYLIB(PGMZ) 'PARM(1)'", ["PGMZ"]),
            # Not a valid member name: nothing to report.
            ("CALL PROC(1)", []),
            ("CALL LIB(TOOLONGNAME)", []),
            # A parameter or ``;`` right after the member (no blank).
            ("CALL HLQ.LIB(PGM)'P(1)'", ["PGM"]),
            ("CALL LIB(PGMA)'PARM'", ["PGMA"]),
            ("CALL HLQ.LIB(PGMB);", ["PGMB"]),
            # Not a data set name before the member.
            ("CALL .(PGM)", []),
            ("CALL 1.2(PGM)", []),
            ("CALL A..B(PGM)", []),
            ("CALL TOOLONGQUAL.LIB(PGM)", []),
        ],
    )
    def test_call_library_member_runs_the_member(self, text, expected):
        assert [p.name for p in extract_invoked_programs(text)] == expected

    @pytest.mark.parametrize(
        ("text", "expected"),
        [
            # SQL CALL: the parentheses hold arguments (#256 review).
            ("CALL MYPROC(1);", ["MYPROC"]),
            ("CALL MYPROC(ABC)", ["MYPROC"]),
            ("CALL SCHEMA.PROC(:HV);", ["PROC"]),
            ("CALL RPTGEN", ["RPTGEN"]),
            # A quoted operand is the TSO command, not SQL.
            ("CALL 'LIB.LOAD(PGMQ)'", ["PGMQ"]),
        ],
    )
    def test_sql_call_reads_the_procedure(self, text, expected):
        progs = extract_invoked_programs(text, sql_call=True)
        assert [p.name for p in progs] == expected

    def test_dotted_dataset_without_member_is_ambiguous(self):
        # No member, dotted name -> not an extractable module name.
        assert extract_invoked_programs("CALL 'PROD.LOAD.LIB'") == []

    def test_dedup_preserves_first_occurrence(self):
        progs = extract_invoked_programs(
            "RUN PROGRAM(PAYROLL)\nCALL 'X.LOAD(PAYROLL)'\nRUN PROGRAM(AUDIT)"
        )
        assert [p.name for p in progs] == ["PAYROLL", "AUDIT"]

    def test_case_insensitive(self):
        progs = extract_invoked_programs("run program(payroll)\ncall mypgm")
        assert {p.name for p in progs} == {"PAYROLL", "MYPGM"}


class TestIKJEFT01InvokedPrograms:
    def test_run_program_surfaced_as_invoked(self):
        src = (
            "//MYJOB    JOB  (ACCT)\n"
            "//STEP1    EXEC PGM=IKJEFT01\n"
            "//SYSTSIN  DD *\n"
            "  DSN SYSTEM(DB2P)\n"
            "  RUN PROGRAM(PAYROLL) PLAN(PAYPLAN)\n"
            "  END\n"
            "/*\n"
        )
        job = jp.parse_jcl(src)
        results = analyze_job(job)
        assert len(results) == 1
        assert results[0].invoked_programs == ["PAYROLL"]

    def test_tso_call_surfaced_as_invoked(self):
        src = (
            "//MYJOB    JOB  (ACCT)\n"
            "//STEP1    EXEC PGM=IKJEFT1B\n"
            "//SYSTSIN  DD *\n"
            "  CALL 'PROD.LOAD.LIB(BILLRUN)'\n"
            "/*\n"
        )
        job = jp.parse_jcl(src)
        results = analyze_job(job)
        assert results[0].invoked_programs == ["BILLRUN"]

    def test_run_program_in_parm_surfaced_as_invoked(self):
        """The DSN command stream can ride PARM= instead of SYSTSIN.

        `SYSTSIN DD DUMMY` alongside a PARM-borne command is a normal way to
        run one program under the TSO batch driver, and reading only the DD
        misses the real program entirely.
        """
        src = (
            "//MYJOB    JOB  (ACCT)\n"
            "//MQCONS   EXEC PGM=IKJEFT01,REGION=4M,\n"
            "//         PARM='DSN SYSTEM(DB2P) RUN PROGRAM(DEPTMQC) "
            "PLAN(DEPTPLAN)'\n"
            "//SYSTSIN  DD  DUMMY\n"
        )
        job = jp.parse_jcl(src)
        results = analyze_job(job)
        assert results[0].invoked_programs == ["DEPTMQC"]

    def test_parm_and_systsin_are_both_read(self):
        """A step may carry a command in each place; neither hides the other,
        and `extract_invoked_programs` de-duplicates a program named twice."""
        src = (
            "//MYJOB    JOB  (ACCT)\n"
            "//STEP1    EXEC PGM=IKJEFT01,\n"
            "//         PARM='DSN SYSTEM(DB2P) RUN PROGRAM(FROMPARM)'\n"
            "//SYSTSIN  DD *\n"
            "  RUN PROGRAM(FROMDD) PLAN(APLAN)\n"
            "/*\n"
        )
        job = jp.parse_jcl(src)
        results = analyze_job(job)
        assert results[0].invoked_programs == ["FROMPARM", "FROMDD"]

    def test_parm_implicit_exec_is_invoked(self):
        """``%name`` in the PARM runs a REXX exec / CLIST member (#217)."""
        src = (
            "//MYJOB    JOB  (ACCT)\n"
            "//STEP1    EXEC PGM=IKJEFT01,PARM='%MYCLIST PARM1 PARM2'\n"
            "//SYSTSIN  DD  DUMMY\n"
        )
        job = jp.parse_jcl(src)
        results = analyze_job(job)
        assert results[0].invoked_programs == ["MYCLIST"]

    def test_no_invocation_leaves_list_empty(self):
        src = (
            "//MYJOB    JOB  (ACCT)\n"
            "//STEP1    EXEC PGM=IKJEFT01\n"
            "//SYSTSIN  DD *\n"
            "  LISTCAT LEVEL(PROD)\n"
            "/*\n"
        )
        job = jp.parse_jcl(src)
        results = analyze_job(job)
        assert results[0].invoked_programs == []


class TestDB2BatchInvokedPrograms:
    def test_profile_registered(self):
        assert get_profile("DSNTEP2") is not None
        assert get_profile("DSNTIAD") is not None

    def test_call_in_sysin_surfaced(self):
        src = (
            "//MYJOB    JOB  (ACCT)\n"
            "//STEP1    EXEC PGM=DSNTEP2\n"
            "//SYSIN    DD *\n"
            "  CALL RPTGEN\n"
            "  SELECT * FROM T1;\n"
            "/*\n"
        )
        job = jp.parse_jcl(src)
        results = analyze_job(job)
        assert len(results) == 1
        assert results[0].invoked_programs == ["RPTGEN"]
        notes = " | ".join(results[0].notes)
        assert "embedded SQL" in notes

    def test_sql_call_with_arguments_reports_the_procedure(self):
        src = (
            "//MYJOB    JOB  (ACCT)\n"
            "//STEP1    EXEC PGM=DSNTEP2\n"
            "//SYSIN    DD *\n"
            "  CALL MYPROC(1);\n"
            "/*\n"
        )
        results = analyze_job(jp.parse_jcl(src))
        assert results[0].invoked_programs == ["MYPROC"]


class TestTsoControlTextForms:
    """Real SYSTSIN spellings of RUN PROGRAM that used to be missed.

    TSO accepts an abbreviated keyword (``PROG``), a ``-``/``+`` continuation
    anywhere between operands, and a quoted name; and a ``/* ... */`` TSO
    comment is not a command -- it used to yield a phantom program.
    """

    @pytest.mark.parametrize(
        "text",
        [
            " RUN PROG(DB2PGM) PLAN(P)\n",
            " RUN PROGR(DB2PGM) PLAN(P)\n",
            " RUN -\n   PROGRAM(DB2PGM) PLAN(P)\n",
            " RUN +\n PROG(DB2PGM) +\n PLAN(P)\n",
            " RUN PROGRAM('DB2PGM') PLAN(P)\n",
        ],
    )
    def test_run_program_variants(self, text):
        assert [p.name for p in extract_invoked_programs(text)] == ["DB2PGM"]

    def test_commented_out_run_is_not_a_program(self):
        text = "/* RUN PROGRAM(OLDPGM) PLAN(P) */\n RUN PROGRAM(NEWPGM) PLAN(P)\n"
        assert [p.name for p in extract_invoked_programs(text)] == ["NEWPGM"]

    def test_unterminated_comment_ends_at_line_end(self):
        text = " RUN PROGRAM(REALPGM) /* nightly run\n END\n"
        assert [p.name for p in extract_invoked_programs(text)] == ["REALPGM"]

    def test_commented_out_call_is_not_a_program(self):
        text = " /* CALL 'OLD.LOAD(OLDPGM)' */\n CALL 'NEW.LOAD(NEWPGM)'\n"
        assert [p.name for p in extract_invoked_programs(text)] == ["NEWPGM"]

    def test_plan_and_parms_are_not_programs(self):
        text = " RUN PLAN(PLANX) PROGRAM(DB2PGM) PARMS('/A-B')\n"
        assert [p.name for p in extract_invoked_programs(text)] == ["DB2PGM"]


# A CALL or RUN PROGRAM inside a quoted TSO string is not a program (#255).
#
# ``extract_invoked_programs`` scanned the whole control text with no notion of
# quoted literals, so after the real ``CALL`` operand the scan resumed inside
# its parameter string and read a word ``CALL`` (or ``RUN ... PROGRAM(x)``)
# there as a second invoked program.  The same blindness let ``/*`` inside a
# literal start a TSO comment and cut the rest of the line.


def _names(text: str) -> list[tuple[str, str]]:
    return [(p.name, p.via) for p in extract_invoked_programs(text)]


def _step(program: str, sysin_dd: str, sysin: str):
    job = jp.parse_jcl(
        f"//J        JOB (A)\n//S1       EXEC PGM={program}\n"
        f"//{sysin_dd:<8} DD *\n{sysin}/*\n"
    )
    return job.steps[0]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("CALL 'PROD.LOAD(PGMA)' 'MODE=CALL BATCH'", [("PGMA", "CALL")]),
        ("CALL *(PGMB) 'PLEASE CALL ME'", [("PGMB", "CALL")]),
        (
            "DSN SYSTEM(DB2P)\n RUN PROGRAM(P1) PLAN(P1) PARMS('/RUN PROGRAM(P9)')",
            [("P1", "RUN PROGRAM")],
        ),
        # The CALL operand's own parameters, after a comma.
        ("CALL PGMC,'X CALL Y'", [("PGMC", "CALL")]),
        # A PROGRAM(...) in PARMS before the real keyword is not the program.
        (
            " RUN PLAN(P) PARMS('PROGRAM(P9)') PROGRAM(REAL)",
            [("REAL", "RUN PROGRAM")],
        ),
        # A doubled quote stays inside the literal.
        ("CALL *(PGMD) 'IT''S CALL TIME'", [("PGMD", "CALL")]),
        # A literal continued over a TSO continuation is still one literal.
        ("CALL *(PGME) 'A -\n CALL B'", [("PGME", "CALL")]),
    ],
)
def test_call_inside_a_quoted_string_is_not_a_program_issue_255(text, expected):
    assert _names(text) == expected


def test_quoted_names_still_resolve_issue_255():
    assert _names(" RUN PROGRAM('DB2PGM') PLAN(P)\n") == [("DB2PGM", "RUN PROGRAM")]
    assert _names("CALL 'PROD.LOAD(BILLRUN)'") == [("BILLRUN", "CALL")]
    assert _names(" EXEC 'MY.EXEC(MYREXX)' 'ARG CALL X'") == [("MYREXX", "EXEC")]


def test_comment_opener_inside_a_literal_does_not_cut_the_line_issue_255():
    text = " CALL *(PGMA) '/* NOT A COMMENT' \n CALL *(PGMB)\n"
    assert _names(text) == [("PGMA", "CALL"), ("PGMB", "CALL")]
    # The rest of the line after the literal is still read.
    text = " RUN PLAN(P) PARMS('/*') PROGRAM(REAL)\n"
    assert _names(text) == [("REAL", "RUN PROGRAM")]


def test_real_comments_are_still_dropped_issue_255():
    text = " /* CALL *(OLD) 'X' */\n CALL *(NEW) 'Y' /* CALL *(GONE)\n"
    assert _names(text) == [("NEW", "CALL")]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        # An apostrophe inside a comment opens no string.
        ("/* DON'T RUN OLD */ CALL 'A.B(PGMA)'", [("PGMA", "CALL")]),
        (
            " /* IT'S */ CALL *(P1) 'X'\n /* ' */ CALL *(P2)\n",
            [("P1", "CALL"), ("P2", "CALL")],
        ),
        # A string continued over a line end keeps its ``/*`` and its quote.
        ("CALL *(P1) 'A /* -\n B' /* X'S CALL *(OLD) */", [("P1", "CALL")]),
    ],
)
def test_comments_and_strings_are_read_in_one_pass_issue_255(text, expected):
    assert _names(text) == expected


def test_normalized_text_keeps_the_command_after_a_comment_issue_255():
    assert _normalize_control_text("/* DON'T */ DELETE 'A.B' PURGE").strip() == (
        "DELETE 'A.B' PURGE"
    )
    assert _normalize_control_text("CALL *(P1) 'A /* -\n B'") == "CALL *(P1) 'A /*   B'"


def test_idcams_comment_with_an_apostrophe_keeps_its_command_issue_255():
    step = _step("IDCAMS", "SYSIN", " /* DON'T KEEP */ DELETE 'A.B' PURGE\n")
    uses = idcams_dataset_uses(step)
    assert [(role, dsn) for role, dsn, _ in uses] == [("delete", "A.B")]


def test_ikjeft01_dsn_inside_a_string_is_no_command_issue_255():
    step = _step("IKJEFT01", "SYSTSIN", " CALL *(P1) 'X DSN SYSTEM(DB2Z)'\n")
    analysis = get_profile("IKJEFT01").analyze(step)
    assert analysis.notes == ["CALL(P1)"]
    assert analysis.invoked_programs == ["P1"]
