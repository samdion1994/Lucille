"""A comment may follow a comma that interrupts a parenthesised list."""

import pytest

from lucille.jcl import parse_jcl
from lucille.jcl._statement_parser import split_comment_field


@pytest.mark.unit
class TestCommentInParenthesisedList:
    def test_comment_after_comma_inside_parens(self):
        job = parse_jcl(
            "//J JOB 1\n//S EXEC PGM=X\n"
            "//D1 DD DSN=A.B,DISP=(NEW,     COMMENT\n"
            "//             CATLG)\n"
        )
        assert job.steps[0].dd_statements[0].parameters["DISP"] == ["NEW", "CATLG"]

    def test_comment_on_record_continuing_a_paren_list(self):
        job = parse_jcl(
            "//J JOB 1\n//S EXEC PGM=X\n"
            "//D1 DD DSN=A.B,SPACE=(CYL,\n"
            "//             (1,1)),          PRIMARY AND SECONDARY\n"
            "//             UNIT=SYSDA\n"
        )
        params = job.steps[0].dd_statements[0].parameters
        assert params["SPACE"] == ["CYL", "(1,1)"]
        assert params["UNIT"] == "SYSDA"

    def test_jcllib_order_matches_prescan(self):
        job = parse_jcl(
            "//J JOB 1\n//L JCLLIB ORDER=(A.LIB,   FIRST\n//*  NOTE\n"
            "//   B.LIB,\n//   C.LIB)\n//S EXEC PGM=X\n"
        )
        assert job.jcllib_order == ["A.LIB", "B.LIB", "C.LIB"]

    def test_blank_inside_closed_list_still_tolerated(self):
        job = parse_jcl("//J JOB 1\n//S EXEC PGM=X\n//D1 DD DISP=(NEW, CATLG)\n")
        assert job.steps[0].dd_statements[0].parameters["DISP"] == ["NEW", "CATLG"]


_JOB = "//J JOB (A),'X'\n"


@pytest.mark.unit
class TestCommentAfterTrailingComma:
    def test_unknown_keyword_comment_does_not_eat_continuation(self):
        job = parse_jcl(
            _JOB
            + "//S1 EXEC PGM=A\n"
            + "//O DD DSN=A.B,         RETAIN=30 DAYS PER AUDIT\n"
            + "//      DISP=SHR\n"
        )
        assert job.steps[0].dd_statements[0].parameters == {
            "DSN": "A.B",
            "DISP": "SHR",
        }
        assert any("RETAIN=30 DAYS" in w for w in job.warnings)

    def test_known_keyword_after_blank_still_resumes(self):
        job = parse_jcl(_JOB + "//S1 EXEC PGM=A\n//O DD DSN=A.B,   DISP=SHR\n")
        assert job.steps[0].dd_statements[0].parameters == {
            "DSN": "A.B",
            "DISP": "SHR",
        }

    def test_job_and_exec_pgm_keywords(self):
        job = parse_jcl(
            "//J JOB (A),'X',   CLASS=A\n//S1 EXEC PGM=A,   REGION=4M\n"
            "//S2 EXEC PGM=B,   NOTE=SOMETHING\n//          COND=(0,NE)\n"
        )
        assert job.parameters.get("CLASS") == "A"
        assert job.steps[0].parameters.get("REGION") == "4M"
        assert job.steps[1].parameters.get("COND") == ["0", "NE"]
        assert "NOTE" not in job.steps[1].parameters

    def test_proc_call_symbolics_stay_lenient(self):
        job = parse_jcl(
            _JOB + "//P PROC HLQ=X\n//PS EXEC PGM=A\n// PEND\n//S EXEC P,   HLQ=Y\n"
        )
        assert job.steps[0].parameters.get("HLQ") == "Y"


def _dd_params(source: str) -> dict:
    return parse_jcl(source).steps[0].dd_statements[0].parameters


@pytest.mark.unit
class TestCommentAfterTrailingComma_2:
    """#120: a comment starting with ``(`` or ``'`` after a trailing comma."""

    def test_parenthesised_comment_is_not_an_operand(self):
        params = _dd_params(
            "//J1 JOB (A),'X'\n//S1 EXEC PGM=A\n"
            "//IN DD DSN=PROD.CUST.MASTER,   (CUSTOMER MASTER FILE)\n"
            "//      DISP=SHR\n"
        )
        assert params == {"DSN": "PROD.CUST.MASTER", "DISP": "SHR"}

    def test_quoted_word_then_prose_is_a_comment(self):
        params = _dd_params(
            "//J1 JOB (A),'X'\n//S1 EXEC PGM=A\n"
            "//IN DD DSN=PROD.CUST.MASTER,   'CUSTOMER' MASTER\n"
            "//      DISP=SHR\n"
        )
        assert params == {"DSN": "PROD.CUST.MASTER", "DISP": "SHR"}

    def test_job_programmer_name_after_blank_ending_the_record(self):
        # Illegal blank before a quoted string, deliberately tolerated.
        job = parse_jcl("//J1 JOB (ACCT), 'PGMR'\n//S1 EXEC PGM=A\n")
        assert job.accounting_info == "ACCT"
        assert job.parameters == {"_pos_1": "PGMR"}

    def test_job_programmer_name_followed_by_comma_keeps_operands(self):
        job = parse_jcl("//J1 JOB (ACCT), 'PGMR',CLASS=A\n//S1 EXEC PGM=A\n")
        assert job.parameters == {"_pos_1": "PGMR", "CLASS": "A"}

    @pytest.mark.parametrize(
        ("record", "expected"),
        [
            # A blank inside quotes within the group is still operand text.
            ("//IN DD DSN=A.B,   ('X Y',Z)", ("//IN DD DSN=A.B,   ('X Y',Z)", "")),
            ("//IN DD DSN=A.B,   (X Y)", ("//IN DD DSN=A.B,", "(X Y)")),
            ("//IN DD DSN=A.B,   'IT''S',", ("//IN DD DSN=A.B,   'IT''S',", "")),
            ("//IN DD DSN=A.B,   'OPEN", ("//IN DD DSN=A.B,", "'OPEN")),
            ("//IN DD DSN=A.B,   (A,(B", ("//IN DD DSN=A.B,", "(A,(B")),
            ("//IN DD DSN=A.B,   ('OPEN", ("//IN DD DSN=A.B,", "('OPEN")),
            (
                "//IN DD DSN=A.B,   (A,(B,C)),X=1  CMT",
                ("//IN DD DSN=A.B,   (A,(B,C)),X=1", "CMT"),
            ),
        ],
    )
    def test_split_comment_field(self, record, expected):
        assert split_comment_field(record) == expected


# ---------------------------------------------------------------------------
# PROC parameters after a "<===" comment
# ---------------------------------------------------------------------------


@pytest.mark.unit
class TestArrowComments:
    def test_proc_parameters_kept(self) -> None:
        job = parse_jcl(
            "//J JOB 1\n"
            "//P PROC A=1,      <=== FIRST\n"
            "//      B=2         <=== SECOND\n"
            "//PS EXEC PGM=X\n// PEND\n"
        )
        assert job.procedures[0].parameters == {"A": "1", "B": "2"}

    def test_exec_proc_call_overrides_kept(self) -> None:
        job = parse_jcl(
            "//J JOB 1\n//P PROC A=1,B=2\n//PS EXEC PGM=X\n// PEND\n"
            "//S EXEC P,A=3,      <=== FIRST\n"
            "//      B=4\n"
        )
        assert job.steps[0].parameters == {"A": "3", "B": "4"}

    def test_blank_inside_operands_still_resumes(self) -> None:
        job = parse_jcl(
            "//J JOB 1\n//P PROC A=1,B=2\n//PS EXEC PGM=X\n// PEND\n"
            "//S EXEC P,A=3,   B=4\n"
        )
        assert job.steps[0].parameters == {"A": "3", "B": "4"}


class TestCommentFieldStripping:
    """A JCL statement's operand field ends at the first blank outside quotes
    and parens; the rest of the record is a comment. Keeping it corrupted the
    last parameter value and, worse, hid the trailing comma that marks a
    continued statement -- silently dropping every continued operand."""

    def test_comment_after_complete_statement_is_not_part_of_the_operand(self):
        jcl = (
            "//J JOB (A)\n"
            "//S1 EXEC PGM=MYPGM               RUN THE THING\n"
            "//D1 DD DSN=A.B,DISP=SHR          INPUT FILE\n"
        )
        step = parse_jcl(jcl).steps[0]
        assert step.program == "MYPGM"
        assert step.dd_statements[0].parameters["DISP"] == "SHR"

    def test_comment_after_trailing_comma_keeps_the_continuation(self):
        jcl = (
            "//J JOB (A)\n"
            "//S1 EXEC PGM=X\n"
            "//D1 DD DSN=A.B.C,DISP=SHR,       THE INPUT FILE\n"
            "//    SPACE=(CYL,(1,1))\n"
        )
        dd = parse_jcl(jcl).steps[0].dd_statements[0]
        assert dd.parameters["SPACE"] == ["CYL", "(1,1)"]
        assert "THE" not in str(dd.parameters)

    def test_comment_on_a_continuation_record_is_stripped_too(self):
        jcl = (
            "//J JOB (A)\n"
            "//S1 EXEC PGM=X\n"
            "//D1 DD DSN=A.B,\n"
            "//       DISP=SHR              THE DISP\n"
        )
        dd = parse_jcl(jcl).steps[0].dd_statements[0]
        assert dd.parameters["DISP"] == "SHR"

    def test_blank_after_comma_inside_operands_is_not_a_comment(self):
        # Illegal per z/OS but common in the wild: the operand field carries
        # blanks after commas.  A quoted string or KEY=VALUE after the blank
        # means the operands are still going.
        jcl = "//J JOB (ACCT), 'PGMR NAME',CLASS=A\n//S1 EXEC PGM=X\n"
        job = parse_jcl(jcl)
        assert job.parameters["CLASS"] == "A"

    def test_blanks_inside_quotes_and_parens_are_kept(self):
        jcl = (
            "//J JOB (A)\n//S1 EXEC PGM=IKJEFT01,PARM='%REXXPGM ARG1 ARG2'  CALL REXX\n"
        )
        step = parse_jcl(jcl).steps[0]
        assert step.parameters["PARM"] == "%REXXPGM ARG1 ARG2"

    def test_if_statement_keeps_its_blank_delimited_syntax(self):
        jcl = (
            "//J JOB (A)\n"
            "//S1 EXEC PGM=X\n"
            "// IF (S1.RC = 0) THEN\n"
            "//S2 EXEC PGM=Y\n"
            "// ENDIF\n"
        )
        job = parse_jcl(jcl)
        conditional = job.steps[1]
        assert "S1.RC" in conditional.condition
        assert [s.name for s in conditional.then_steps] == ["S2"]

    def test_pend_comment_does_not_become_an_operand(self):
        jcl = (
            "//J JOB (A)\n"
            "//PR PROC\n"
            "//PS1 EXEC PGM=X\n"
            "//    PEND      END OF PROCEDURE\n"
            "//S1 EXEC PR\n"
        )
        job = parse_jcl(jcl)
        assert [p.name for p in job.procedures] == ["PR"]
        assert job.steps[0].procedure == "PR"

    def test_garbled_comment_that_looks_like_operands_is_reported(self):
        jcl = (
            "//J JOB (A)\n"
            "//S1 EXEC PGM=X\n"
            "//D1 DD SPACE=(CYL,(1,1),RLSE), 00,RECFM=FB), ATA.VSAM.KSDS\n"
            "//       DSN=A.B.C\n"
        )
        job = parse_jcl(jcl)
        assert job.steps[0].dd_statements[0].parameters["DSN"] == "A.B.C"
        assert any("looks like operands" in w for w in job.warnings)

    def test_suspect_comment_is_reported_once(self):
        # The look-ahead for continuations used to record the next record's
        # comment before learning it starts a new statement, which then
        # recorded it again.
        jcl = "//J JOB (A)\n//S1 EXEC PGM=X  CMT X=1\n"
        warnings = [w for w in parse_jcl(jcl).warnings if "looks like operands" in w]
        assert warnings == [
            (
                "Line 2: text after the operand field ignored as a comment, "
                "but it looks like operands: 'CMT X=1'"
            )
        ]

    def test_suspect_comment_on_continuation_record_is_reported_once(self):
        jcl = "//J JOB (A)\n//S1 EXEC PGM=X,\n//  REGION=0M  CMT X=1\n//S2 EXEC PGM=Y\n"
        warnings = [w for w in parse_jcl(jcl).warnings if "looks like operands" in w]
        assert len(warnings) == 1
        assert warnings[0].startswith("Line 3:")

    def test_ordinary_comment_field_produces_no_warning(self):
        jcl = "//J JOB (A)\n//S1 EXEC PGM=X                  RUN IT\n"
        assert parse_jcl(jcl).warnings == []
