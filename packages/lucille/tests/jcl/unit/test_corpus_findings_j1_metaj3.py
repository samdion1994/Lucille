"""Findings from the larger open-source corpus (2026-11-15).

CORPUS-J1: a comment that starts with ``KEY=value`` after a trailing comma
is a comment when the next record continues the statement.
META-J3: a continuation record starting with a comma keeps the null
positional that comma marks.
"""

import pytest

from lucille.jcl import parse_jcl
from lucille.jcl._statement_parser import split_comment_field


@pytest.mark.unit
class TestKeywordShapedCommentBeforeAContinuation:
    def test_dd_comment_starting_with_a_keyword(self):
        job = parse_jcl(
            "//J JOB 1\n//S EXEC PGM=X\n"
            "//DD1 DD DSN=A.B,                        UNIT=TAPE IS NOT USED\n"
            "//             DISP=SHR\n"
        )
        params = job.steps[0].dd_statements[0].parameters
        assert params == {"DSN": "A.B", "DISP": "SHR"}

    def test_proc_comment_on_a_continuation_record(self):
        job = parse_jcl(
            "//J JOB 1\n"
            "//MAPGEN   PROC MEMBER=,                      NAME OF MAPSET\n"
            "//             A=,                            A=A FOR ALIGNED MAP\n"
            "//             AMODE=31\n"
            "//ASM      EXEC PGM=ASMA90\n"
            "//         PEND\n"
            "//S1 EXEC PGM=IEFBR14\n"
        )
        params = job.procedures[0].parameters
        assert params == {"MEMBER": "", "A": "", "AMODE": "31"}

    def test_operands_after_a_blank_still_resume_on_the_last_record(self):
        # Blanks inside the operand field are illegal but common; with no
        # continuation record after it, the text is still read as operands.
        statement, comment = split_comment_field(
            "//DD1 DD DSN=A.B,   UNIT=TAPE", "DD", next_continues=False
        )
        assert statement.endswith("UNIT=TAPE")
        assert comment == ""

    def test_resumed_operands_ending_with_a_comma_are_kept(self):
        statement, comment = split_comment_field(
            "//DD1 DD DSN=A.B,   UNIT=TAPE,", "DD", next_continues=True
        )
        assert statement.endswith("UNIT=TAPE,")
        assert comment == ""


@pytest.mark.unit
class TestLeadingCommaContinuation:
    def test_null_positional_survives_the_break(self):
        split = parse_jcl(
            "//J JOB ,\n//             ,CLASS=A,MSGCLASS=H\n//S EXEC PGM=X\n"
        )
        whole = parse_jcl("//J JOB ,,CLASS=A,MSGCLASS=H\n//S EXEC PGM=X\n")
        assert split.parameters == whole.parameters
        assert split.parameters["_pos_1"] == ""

    def test_leading_comma_without_a_trailing_one_is_a_separator(self):
        job = parse_jcl(
            "//J JOB 1\n//S EXEC PGM=X\n//D1 DD DSN=A.B\n//             ,DISP=SHR\n"
        )
        assert job.steps[0].dd_statements[0].parameters == {
            "DSN": "A.B",
            "DISP": "SHR",
        }
