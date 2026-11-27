"""Regressions for GEN-J1, MUT-J1 and MUT-J2, found by parser-harness.

GEN-J1: a continuation-like record that cannot continue anything was reported
when its text started in column 5 or later, and silently dropped when it
started in column 4, the first column a continuation may use.

MUT-J1: a quoted string continued from an 80-column record whose column 72 is
blank lost the blanks it has through column 71; they were kept only when
column 72 held a character.

MUT-J2: an IF statement's condition text lost the blanks around its first
comparison when the expression had no parentheses (``IF RC = 0 THEN`` gave
``RC=0``), because the operands were split at the ``=`` as a keyword.
"""

from __future__ import annotations

import pytest

from lucille.jcl import parse_jcl, parse_statement
from lucille.jcl.continuation_handler import ContinuationLineHandler

pytestmark = pytest.mark.unit

_JOB = "//J1       JOB (ACCT),'X',CLASS=A\n"


class TestStrayRecordInColumn4:
    def test_column_4_record_is_a_stray_continuation(self) -> None:
        handler = ContinuationLineHandler()
        assert handler.is_stray_continuation_record("// DISP=SHR")
        assert handler.is_stray_continuation_record("//  DISP=SHR")

    def test_column_4_record_after_complete_statement_is_reported(self) -> None:
        job = parse_jcl(_JOB + "//S1 EXEC PGM=A\n//DD1 DD DSN=A.B\n// DISP=SHR\n")
        assert job.steps[0].dd_statements[0].parameters == {"DSN": "A.B"}
        assert len(job.warnings) == 1
        assert job.warnings[0].startswith("Line 4: continuation record ignored")
        assert "DISP=SHR" in job.warnings[0]

    def test_column_4_record_still_continues_after_a_comma(self) -> None:
        job = parse_jcl(_JOB + "//S1 EXEC PGM=A\n//DD1 DD DSN=A.B,\n// DISP=SHR\n")
        assert job.steps[0].dd_statements[0].parameters == {
            "DSN": "A.B",
            "DISP": "SHR",
        }
        assert job.warnings == []

    def test_nameless_statement_in_column_4_is_not_stray(self) -> None:
        handler = ContinuationLineHandler()
        assert not handler.is_stray_continuation_record("// DD DUMMY")
        assert not handler.is_stray_continuation_record("// SET X=1")


def _card(text: str, seq: int, column_72: str = " ") -> str:
    return text.ljust(71) + column_72 + f"{seq:08d}"


class TestQuotedStringFromAnEightyColumnRecord:
    @pytest.mark.parametrize("column_72", [" ", "X"])
    def test_blanks_through_column_71_are_kept(self, column_72: str) -> None:
        source = "\n".join(
            [
                _card("//J1       JOB (ACCT),'X',CLASS=A", 100),
                _card("//S1       EXEC PGM=PROG1,PARM='ABC", 200, column_72),
                _card("//             DEF'", 300),
            ]
        )
        job = parse_jcl(source)
        assert job.steps[0].parameters["PARM"] == "ABC" + " " * 36 + "DEF"

    def test_short_record_is_not_padded(self) -> None:
        source = _JOB + "//S1 EXEC PGM=PROG1,PARM='ABC\n//             DEF'\n"
        assert parse_jcl(source).steps[0].parameters["PARM"] == "ABCDEF"


class TestIfConditionTextKeepsItsBlanks:
    @pytest.mark.parametrize(
        "expression",
        [
            "RC = 0",
            "STEP1.RC = 0 OR STEP1.RC = 4",
            "STEP1.RC=0 OR STEP1.RC = 4",
            "(RC = 0)",
            "RC <= 4",
            "STEP1.ABEND = FALSE",
        ],
    )
    def test_condition_is_the_text_as_coded(self, expression: str) -> None:
        jcl = (
            _JOB
            + "//STEP1 EXEC PGM=A\n"
            + f"//CHK IF {expression} THEN\n"
            + "//S2 EXEC PGM=B\n// ENDIF\n"
        )
        block = parse_jcl(jcl).steps[1]
        assert block.condition == expression
        assert block.condition_ast is not None

    def test_operands_are_not_split_at_the_first_comparison(self) -> None:
        stmt = parse_statement("//CHK IF RC = 0 THEN", 1)
        assert stmt is not None
        assert stmt.parameters == {"_pos_0": "RC = 0 THEN"}
