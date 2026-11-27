"""Regressions for META-J5 (parser-harness's ``continue-quoted`` rewrite) and
GEN-J2 (its JCL generator).

z/OS continues a quoted string by coding it through column 71 and resuming
in column 16 of the next record, even where that splits it at a blank. Three
things went wrong when the first record was not an 80-column card:

* blanks written out through column 71 were dropped, so
  ``PARM='SH sleep 1 && exit 1'`` broken after ``exit`` read ``exit1``;
* a blank of the string in column 16 drew a "continuation must start in
  columns 4-16" warning;
* the SET pre-scan that resolves ``JCLLIB ORDER=&HLQ`` did not follow a
  quoted SET value onto its next record and raised ``JCLSyntaxError``.

GEN-J2: the META-J5 fix still joined leniently after a short record whose
text, not a blank, filled column 71, so a blank in column 16 of the next
record was dropped (``TRACE`` + `` RUN`` read ``TRACERUN``).
"""

from __future__ import annotations

import pytest

from lucille.jcl import parse_jcl
from lucille.jcl.utils import reaches_column_71

pytestmark = pytest.mark.unit

_JOB = "//J1       JOB (ACCT),'X',CLASS=A\n"


def _break(head: str, operand: str, value: str, at: int) -> str:
    """Statement *head* (name and operation), then *operand* and the quoted
    *value*, the operand field moved right so the record breaks after *at*
    characters of the value; the rest resumes in column 16."""
    tail = operand + "'" + value[:at]
    pad = 71 - len(head) - len(tail)
    assert pad >= 1
    first = head + " " * pad + tail
    return first + "\n//" + " " * 13 + value[at:] + "'\n"


class TestBlanksThroughColumn71:
    def test_blank_in_column_71_is_kept(self) -> None:
        src = _JOB + _break("//S1 EXEC", "PGM=X,PARM=", "SH sleep 1 && exit 1", 19)
        job = parse_jcl(src)
        assert job.steps[0].parameters["PARM"] == "SH sleep 1 && exit 1"
        assert job.warnings == []

    def test_trailing_blanks_of_the_value_are_kept(self) -> None:
        src = _JOB + _break("//    SET", "MACLIB=", "SYS1.MACLIB          ", 20)
        src += "//S1 EXEC PGM=X\n//D DD DISP=SHR,DSN=&MACLIB\n"
        job = parse_jcl(src)
        assert job.to_dict()["set_statements"]["MACLIB"] == "SYS1.MACLIB          "
        assert job.warnings == []

    def test_text_in_column_71_then_column_16_as_written(self) -> None:
        # GEN-J2: the string runs through column 71, so the blank in
        # column 16 of the next record is part of it.
        tail = "PGM=X,PARM='LIST TRACE"
        first = "//S1 EXEC" + " " * (71 - 9 - len(tail)) + tail
        job = parse_jcl(_JOB + first + "\n//              RUN'\n")
        assert job.steps[0].parameters["PARM"] == "LIST TRACE RUN"
        assert job.warnings == []

    def test_short_record_stays_lenient(self) -> None:
        job = parse_jcl(_JOB + "//S1 EXEC PGM=X,PARM='A,\n//                   B'\n")
        assert job.steps[0].parameters["PARM"] == "A,B"

    def test_reaches_column_71(self) -> None:
        assert reaches_column_71("//X".ljust(71))
        assert reaches_column_71("//X".ljust(80))
        assert reaches_column_71("//" + "X" * 69)
        assert not reaches_column_71("//X".ljust(70))
        assert not reaches_column_71("//" + "X" * 69 + "Y")  # text in column 72


class TestQuotedSetBeforeJcllib:
    def test_continued_set_value_resolves_jcllib(self) -> None:
        src = _JOB + _break("//    SET", "HLQ=", "IBMUSER", 4)
        src += "// JCLLIB ORDER=&HLQ..PROCS\n//S1 EXEC PGM=X\n"
        job = parse_jcl(src)
        assert job.to_dict()["set_statements"]["HLQ"] == "IBMUSER"
