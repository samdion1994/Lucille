"""
Tests for enhanced continuation line handling.
"""

import textwrap

import pytest

from lucille.jcl import parse_jcl, validate_jcl
from lucille.jcl.continuation_handler import (
    ContinuationContext,
    ContinuationLineHandler,
)
from lucille.jcl.errors import Severity
from lucille.jcl.program_profiles import analyze_job, analyze_step
from lucille.jcl.utils import normalize_jcl_line


class TestContinuationContext:
    """Test ContinuationContext dataclass."""

    def test_default_context(self):
        """Test default context initialization."""
        ctx = ContinuationContext()

        assert ctx.in_quotes is False
        assert ctx.paren_depth == 0
        assert ctx.bracket_depth == 0
        assert ctx.last_char == ""
        assert ctx.is_complete is False


class TestContinuationLineHandler:
    """Test the ContinuationLineHandler class."""

    def test_standard_continuation_detection(self):
        """Test detection of standard continuation lines."""
        handler = ContinuationLineHandler()

        prev = "//S1 EXEC PGM=X,"  # trailing comma: a continuation is expected

        # Standard continuation (2-14 spaces - columns 4-16)
        assert handler.is_continuation_line("//" + " " * 13 + "PARM=VALUE", prev)

        # Continuation at column 16 (14 spaces)
        assert handler.is_continuation_line("//" + " " * 14 + "PARM=VALUE", prev)

        # Continuation at column 4 (2 spaces) - minimum
        assert handler.is_continuation_line("//" + " " * 2 + "PARM=VALUE", prev)

        # Without a trailing comma the previous statement is complete, so the
        # record is a stray continuation, not merged (issue #123).
        assert not handler.is_continuation_line("//" + " " * 2 + "PARM=VALUE")
        assert handler.is_stray_continuation_record("//" + " " * 2 + "PARM=VALUE")

        # Not a continuation (1 space = column 3)
        assert not handler.is_continuation_line("//" + " " * 1 + "PARM=VALUE")

        # Not a continuation (16+ spaces = column 17+)
        assert not handler.is_continuation_line("//" + " " * 16 + "PARM=VALUE")

        # Not a continuation (statement start)
        assert not handler.is_continuation_line("//STEP1 EXEC PGM=PROG")

    def test_empty_continuation_content(self):
        """Test continuation with empty content after spaces."""
        handler = ContinuationLineHandler()

        # With comma context - empty continuation should be detected
        previous = "//DD1 DD DSN=MY.DATA,"
        current = "//             "  # 13 spaces, no content
        assert handler.is_continuation_line(current, previous)

        # Without context - empty content should NOT be a continuation
        assert not handler.is_continuation_line("//             ")

    def test_alternative_continuation_detection(self):
        """Test detection of alternative continuation formats."""
        handler = ContinuationLineHandler()

        # Alternative continuation (// ,param)
        assert handler.is_continuation_line("// ,PARM=VALUE")

        # With more spaces
        assert handler.is_continuation_line("//  ,UNIT=SYSDA")

    def test_implicit_continuation_comma(self):
        """Test implicit continuation when previous line ends with comma."""
        handler = ContinuationLineHandler()

        previous = "//DD1 DD DSN=MY.DATA,"
        current = "//             DISP=SHR"

        assert handler.is_continuation_line(current, previous)

    def test_unclosed_parentheses_continuation(self):
        """Test continuation detection for unclosed parentheses."""
        handler = ContinuationLineHandler()

        previous = "//DD1 DD SPACE=(CYL,(10,5),"
        current = "//             RLSE)"

        # Note: This test depends on _analyze_line_context working correctly
        # The current line should be detected as continuation due to unclosed paren
        assert handler.is_continuation_line(current, previous)

    def test_comment_not_continuation(self):
        """Test that comments are not treated as continuations."""
        handler = ContinuationLineHandler()

        assert not handler.is_continuation_line("//* This is a comment")

    def test_empty_line_not_continuation(self):
        """Test that empty lines are not continuations."""
        handler = ContinuationLineHandler()

        assert not handler.is_continuation_line("")
        assert not handler.is_continuation_line("   ")

    def test_merge_simple_continuation(self):
        """Test merging simple continuation lines."""
        handler = ContinuationLineHandler()

        lines = ["//STEP1 EXEC PGM=MYPROG,", "//             PARM='VALUE1,VALUE2'"]

        merged = handler.merge_continuation_lines(lines)

        assert len(merged) == 1
        assert "PARM='VALUE1,VALUE2'" in merged[0][0]
        assert merged[0][1] == 1  # Original line number

    def test_merge_complex_dcb_parameters(self):
        """Test merging complex DCB parameters across multiple lines."""
        handler = ContinuationLineHandler()

        lines = [
            "//DD1 DD DSN=MY.DATA,",
            "//             DISP=(NEW,CATLG,DELETE),",
            "//             UNIT=SYSDA,",
            "//             SPACE=(CYL,(100,10),RLSE),",
            "//             DCB=(RECFM=FB,LRECL=80,",
            "//                  BLKSIZE=27920)",
        ]

        merged = handler.merge_continuation_lines(lines)

        assert len(merged) == 1
        merged_line = merged[0][0]

        assert "DSN=MY.DATA" in merged_line
        assert "DISP=(NEW,CATLG,DELETE)" in merged_line
        assert "DCB=(RECFM=FB,LRECL=80" in merged_line
        assert "BLKSIZE=27920)" in merged_line

    def test_merge_with_comments(self):
        """Test merging continuation lines with interspersed comments.

        Per z/OS, a //* comment does not terminate a statement that has a
        pending continuation (trailing comma): the comment is preserved in
        the output, but the continuation resumes past it so operand data
        is not lost.
        """
        handler = ContinuationLineHandler()

        lines = [
            "//DD1 DD DSN=MY.DATA,",
            "//* This is a comment",
            "//             DISP=SHR,",
            "//             UNIT=SYSDA",
        ]

        merged = handler.merge_continuation_lines(lines)

        # Two results: the comment, and the fully-merged DD statement.
        assert len(merged) == 2

        comment_entries = [m for m in merged if m[0].startswith("//*")]
        assert len(comment_entries) == 1
        assert comment_entries[0][0] == "//* This is a comment"

        dd_entries = [m for m in merged if m[0].startswith("//DD1")]
        assert len(dd_entries) == 1
        assert "DSN=MY.DATA" in dd_entries[0][0]
        assert "DISP=SHR" in dd_entries[0][0]
        assert "UNIT=SYSDA" in dd_entries[0][0]

    def test_merge_alternative_continuation_format(self):
        """Test merging alternative continuation format (// ,param)."""
        handler = ContinuationLineHandler()

        lines = ["//DD1 DD DSN=MY.DATA", "// ,DISP=SHR", "// ,UNIT=SYSDA"]

        merged = handler.merge_continuation_lines(lines)

        assert len(merged) == 1
        merged_line = merged[0][0]

        assert "DSN=MY.DATA" in merged_line
        assert "DISP=SHR" in merged_line
        assert "UNIT=SYSDA" in merged_line

    def test_merge_preserves_non_jcl_lines(self):
        """Test that non-JCL lines are preserved as-is."""
        handler = ContinuationLineHandler()

        lines = ["//DD1 DD *", "This is inline data", "More inline data", "/*"]

        merged = handler.merge_continuation_lines(lines)

        # DD statement merged, inline data preserved
        assert len(merged) == 4
        assert merged[0][0].startswith("//DD1")
        assert merged[1][0] == "This is inline data"
        assert merged[2][0] == "More inline data"
        assert merged[3][0] == "/*"

    def test_extract_continuation_content(self):
        """Test extraction of continuation content."""
        handler = ContinuationLineHandler()

        # Standard continuation
        content = handler._extract_continuation_content("//               PARM=VALUE")
        assert content == "PARM=VALUE"

        # Alternative continuation
        content = handler._extract_continuation_content("// ,UNIT=SYSDA")
        assert content == "UNIT=SYSDA"

    def test_analyze_line_context_balanced(self):
        """Test context analysis for balanced line."""
        handler = ContinuationLineHandler()

        ctx = handler._analyze_line_context("//DD1 DD DCB=(RECFM=FB,LRECL=80)")

        assert ctx.paren_depth == 0
        assert ctx.in_quotes is False
        assert ctx.is_complete is True

    def test_analyze_line_context_unclosed_paren(self):
        """Test context analysis for unclosed parenthesis."""
        handler = ContinuationLineHandler()

        ctx = handler._analyze_line_context("//DD1 DD DCB=(RECFM=FB,LRECL=80,")

        assert ctx.paren_depth == 1
        assert ctx.is_complete is False

    def test_analyze_line_context_unclosed_quote(self):
        """Test context analysis for unclosed quote."""
        handler = ContinuationLineHandler()

        ctx = handler._analyze_line_context("//DD1 DD PARM='VALUE1,VALUE2,")

        assert ctx.in_quotes is True
        assert ctx.is_complete is False

    def test_analyze_line_context_escaped_quote(self):
        """Test context analysis with escaped quotes."""
        handler = ContinuationLineHandler()

        ctx = handler._analyze_line_context("//DD1 DD PARM='O''BRIEN'")

        # Should be balanced (escaped quote doesn't toggle state)
        assert ctx.in_quotes is False
        assert ctx.is_complete is True


class TestContinuationEdgeCases:
    """Test edge cases in continuation handling."""

    def test_continuation_with_quoted_comma(self):
        """Test continuation with comma inside quotes."""
        handler = ContinuationLineHandler()

        lines = [
            "//STEP1 EXEC PGM=MYPROG,",
            "//         PARM='VALUE1,VALUE2,",
            "//               VALUE3'",
        ]

        merged = handler.merge_continuation_lines(lines)

        assert len(merged) == 1
        merged_line = merged[0][0]

        # Should preserve comma inside quotes
        assert "VALUE1,VALUE2" in merged_line
        assert "VALUE3" in merged_line

    def test_multiple_statements_with_continuation(self):
        """Test multiple statements each with continuation."""
        handler = ContinuationLineHandler()

        lines = [
            "//STEP1 EXEC PGM=PROG1,",
            "//         PARM='VALUE1'",
            "//DD1   DD DSN=DATA1,",
            "//         DISP=SHR",
            "//STEP2 EXEC PGM=PROG2,",
            "//         PARM='VALUE2'",
            "//DD2   DD DSN=DATA2,",
            "//         DISP=SHR",
        ]

        merged = handler.merge_continuation_lines(lines)

        # Should have 4 merged statements
        assert len(merged) == 4

        # Verify each statement
        assert "STEP1" in merged[0][0] and "PARM='VALUE1'" in merged[0][0]
        assert "DD1" in merged[1][0] and "DISP=SHR" in merged[1][0]
        assert "STEP2" in merged[2][0] and "PARM='VALUE2'" in merged[2][0]
        assert "DD2" in merged[3][0] and "DISP=SHR" in merged[3][0]

    def test_continuation_line_numbers_preserved(self):
        """Test that original line numbers are preserved."""
        handler = ContinuationLineHandler()

        lines = [
            "//* Comment line 1",
            "//STEP1 EXEC PGM=PROG,",  # Line 2
            "//         PARM='VALUE'",  # Line 3 (continuation)
            "//* Comment line 4",
            "//DD1 DD DSN=DATA",  # Line 5
        ]

        merged = handler.merge_continuation_lines(lines)

        # Check line numbers
        assert merged[0][1] == 1  # Comment
        assert merged[1][1] == 2  # EXEC (merged from lines 2-3)
        assert merged[2][1] == 4  # Comment
        assert merged[3][1] == 5  # DD

    def test_deeply_nested_parentheses(self):
        """Test handling of deeply nested parentheses."""
        handler = ContinuationLineHandler()

        lines = ["//DD1 DD PARM='((A,B),(C,(D,E)))',", "//         UNIT=SYSDA"]

        merged = handler.merge_continuation_lines(lines)

        assert len(merged) == 1
        assert "((A,B),(C,(D,E)))" in merged[0][0]


class TestNormalizeLongLines:
    """Regression tests for long-line JCL that must not be truncated."""

    def test_line_between_72_and_80_chars_not_truncated(self):
        """Lines between 73 and 79 chars (modern-editor JCL) must not be truncated."""
        # 74-char line: content runs into what would be the seq-number area on a
        # mainframe record, but here every character is genuine JCL content.
        line = (
            "//DD1     DD DSN=OUTPUT.DATASET.NAME,DCB=(RECFM=FB,LRECL=80,BLKSIZE=23440)"
        )
        assert 72 < len(line) < 80, f"Expected 73-79 chars, got {len(line)}"
        result = normalize_jcl_line(line)
        assert result == line.rstrip()

    def test_80col_mainframe_record_still_truncated(self):
        """Lines of exactly 80 chars (mainframe records) lose cols 73-80."""
        content = "//DD1 DD DSN=MY.DATA,DISP=SHR"
        # Pad to 72, add sequence numbers to reach 80
        padded = content.ljust(72) + "SEQ00001"
        assert len(padded) == 80
        result = normalize_jcl_line(padded)
        assert "SEQ00001" not in result
        assert content in result

    def test_exact_bug_report_single_long_line(self):
        """Regression: DD with all parameters on a 73-79 char line must parse without error.

        Previously, normalize_jcl_line truncated lines > 72 chars, cutting off
        the closing parenthesis of DCB and raising 'Unmatched parentheses'.
        """
        # This DD line is between 73-79 chars — fits in one modern-editor line with
        # all parens closed, but was truncated at char 72 before the fix.
        dd_line = (
            "//DD1     DD DSN=OUTPUT.DATASET.NAME,DCB=(RECFM=FB,LRECL=80,BLKSIZE=23440)"
        )
        assert 72 < len(dd_line) < 80, f"Expected 73-79 chars, got {len(dd_line)}"

        jcl = "//JOBNAME JOB ACCT,NAME\n//STEP1   EXEC PGM=PROG\n" + dd_line + "\n"
        job = parse_jcl(jcl)
        dd = job.steps[0].dd_statements[0]
        params = dd.parameters
        assert "DSN" in params
        # Closing paren must not have been lost — DCB must be present with BLKSIZE
        assert "DCB" in params
        dcb_val = str(params["DCB"])
        assert "BLKSIZE" in dcb_val or "23440" in dcb_val

    def test_multiline_dd_aws_m2_carddemo_no_unmatched_parens(self):
        """Regression: multi-param DD with DISP/DCB/SPACE on continuation lines must not
        raise 'Unmatched parentheses'.

        Reported error:
            JCL_PARSE_ERROR: Unmatched parentheses in parameter:
            DISP=(NEW,CATLG,DELETE),UNIT=SYSDA,DCB=(LRECL=80,BLKSIZE=8000,RECFM=FB),
            SPACE=(CYL,(1,1),RLSE), 00,RECFM=FB), ATA.VSAM.KSDSDSN=AWS.M2.CARDDEMO.STATEMNT.PS

        The garbled parameter string shows that a second DD statement's parameters were
        incorrectly merged into the first one because normalize_jcl_line() truncated 73-79
        char continuation lines, leaving DCB's closing parenthesis.
        """
        jcl = textwrap.dedent("""\
            //JOBNAME  JOB ACCT,NAME
            //STEP1    EXEC PGM=PROG
            //SYSUT2   DD  DSN=AWS.M2.CARDDEMO.STATEMNT.PS,
            //             DISP=(NEW,CATLG,DELETE),
            //             UNIT=SYSDA,
            //             DCB=(LRECL=80,BLKSIZE=8000,RECFM=FB),
            //             SPACE=(CYL,(1,1),RLSE)
            """)
        job = parse_jcl(jcl)
        dd = job.steps[0].dd_statements[0]
        params = dd.parameters
        assert "DSN" in params
        assert "DISP" in params
        assert "DCB" in params
        assert "SPACE" in params
        # Verify the dataset name is intact
        assert "AWS.M2.CARDDEMO.STATEMNT.PS" in str(params["DSN"])

    def test_creastmt_job_corrupted_line_reports_garbled_text(self):
        """Regression: CREASTMT JCL with a garbled continuation line.

        The STMTFILE DD in STEP040 has garbage text on one continuation line:
            //         SPACE=(CYL,(1,1),RLSE), 00,RECFM=FB), ATA.VSAM.KSDS
        Everything after the blank that follows ``RLSE),`` sits in the record's
        comment field, so z/OS reads the statement as ``SPACE=(CYL,(1,1),RLSE),``
        continued on the next record — and so does this parser.  The clean
        operands must all survive, and because the discarded text looks like
        operands rather than prose it must be reported on ``job.warnings``
        instead of vanishing.
        """
        jcl = textwrap.dedent("""\
            //CREASTMT JOB 'Create Statement',CLASS=A,MSGCLASS=H,MSGLEVEL=(1,1),
            //         NOTIFY=&SYSUID,TIME=1440
            //*
            //STEP040  EXEC PGM=CBSTM03A,COND=(0,NE)
            //STMTFILE DD DISP=(NEW,CATLG,DELETE),
            //         UNIT=SYSDA,
            //         DCB=(LRECL=80,BLKSIZE=8000,RECFM=FB),
            //         SPACE=(CYL,(1,1),RLSE), 00,RECFM=FB), ATA.VSAM.KSDS
            //         DSN=AWS.M2.CARDDEMO.STATEMNT.PS
            """)
        job = parse_jcl(jcl)

        dd = job.steps[0].dd_statements[0]
        assert dd.name == "STMTFILE"
        assert dd.parameters["DSN"] == "AWS.M2.CARDDEMO.STATEMNT.PS"
        assert dd.parameters["UNIT"] == "SYSDA"
        assert "DISP" in dd.parameters and "DCB" in dd.parameters
        assert "SPACE" in dd.parameters
        # The garbled tail is reported, not silently dropped.
        assert any(
            "ATA.VSAM.KSDS" in warning and "line 8" in warning.lower()
            for warning in job.warnings
        ), job.warnings

    def test_creastmt_job_clean_parses_fully(self):
        """Regression: full CREASTMT JCL without the corrupted line must parse cleanly.

        Verifies that parsing the same job with a correct STMTFILE DD (no garbled
        text) produces the expected steps and DD statements.
        """
        jcl = textwrap.dedent("""\
            //CREASTMT JOB 'Create Statement',CLASS=A,MSGCLASS=H,MSGLEVEL=(1,1),
            //         NOTIFY=&SYSUID,TIME=1440
            //*
            //DELDEF01 EXEC PGM=IDCAMS
            //SYSPRINT DD  SYSOUT=*
            //SYSIN    DD  *
              DELETE    AWS.M2.CARDDEMO.TRXFL.SEQ
            /*
            //STEP010  EXEC PGM=SORT
            //SORTIN   DD  DISP=SHR,DSN=AWS.M2.CARDDEMO.TRANSACT.VSAM.KSDS
            //SYSPRINT DD  SYSOUT=*
            //SORTOUT  DD  DSN=AWS.M2.CARDDEMO.TRXFL.SEQ,
            //             DISP=(NEW,CATLG,DELETE),UNIT=SYSDA,
            //             DCB=(LRECL=350,BLKSIZE=3500,RECFM=FB),
            //             SPACE=(CYL,(1,1),RLSE)
            //SYSIN    DD *
              SORT FIELDS=(263,16,CH,A,1,16,CH,A)
            /*
            //STEP040  EXEC PGM=CBSTM03A,COND=(0,NE)
            //STMTFILE DD DISP=(NEW,CATLG,DELETE),
            //         UNIT=SYSDA,
            //         DCB=(LRECL=80,BLKSIZE=8000,RECFM=FB),
            //         SPACE=(CYL,(1,1),RLSE),
            //         DSN=AWS.M2.CARDDEMO.STATEMNT.PS
            //HTMLFILE DD  DISP=(NEW,CATLG,DELETE),
            //         UNIT=SYSDA,
            //         DCB=(LRECL=100,BLKSIZE=800,RECFM=FB),
            //         SPACE=(CYL,(1,1),RLSE),
            //         DSN=AWS.M2.CARDDEMO.STATEMNT.HTML
            """)
        job = parse_jcl(jcl)
        assert job.name == "CREASTMT"
        step_names = [s.name for s in job.steps]
        assert "DELDEF01" in step_names
        assert "STEP010" in step_names
        assert "STEP040" in step_names

        step040 = next(s for s in job.steps if s.name == "STEP040")
        dd_names = [dd.name for dd in step040.dd_statements]
        assert "STMTFILE" in dd_names
        assert "HTMLFILE" in dd_names

        stmtfile = next(dd for dd in step040.dd_statements if dd.name == "STMTFILE")
        assert "DSN" in stmtfile.parameters
        assert "AWS.M2.CARDDEMO.STATEMNT.PS" in str(stmtfile.parameters["DSN"])
        assert "DCB" in stmtfile.parameters
        assert "SPACE" in stmtfile.parameters

    def test_adjacent_dds_not_merged_when_first_ends_with_closed_parens(self):
        """Regression: two adjacent DD statements must remain independent.

        When the first DD's last continuation line is 73-79 chars and ends with a
        closing paren (e.g. SPACE=(CYL,(1,1),RLSE)), the old bug would truncate that
        paren, causing the second DD to be absorbed as a continuation of the first.
        """
        jcl = textwrap.dedent("""\
            //JOBNAME  JOB ACCT,NAME
            //STEP1    EXEC PGM=PROG
            //DD1      DD  DSN=AWS.M2.CARDDEMO.DATA.VSAM.KSDS,
            //             DISP=(NEW,CATLG,DELETE),
            //             UNIT=SYSDA,
            //             DCB=(LRECL=80,BLKSIZE=8000,RECFM=FB),
            //             SPACE=(CYL,(1,1),RLSE)
            //DD2      DD  DSN=AWS.M2.CARDDEMO.STATEMNT.PS,
            //             DISP=SHR
            """)
        job = parse_jcl(jcl)
        assert len(job.steps[0].dd_statements) == 2
        dd1, dd2 = job.steps[0].dd_statements
        assert "AWS.M2.CARDDEMO.DATA.VSAM.KSDS" in str(dd1.parameters.get("DSN", ""))
        assert "AWS.M2.CARDDEMO.STATEMNT.PS" in str(dd2.parameters.get("DSN", ""))
        # DD2 must NOT have DCB or SPACE (those belong to DD1)
        assert "DCB" not in dd2.parameters
        assert "SPACE" not in dd2.parameters


# ---------------------------------------------------------------------------
# 1. Column-71 truncation
# ---------------------------------------------------------------------------


class TestSequenceNumberStripping:
    """Lines with 8-char sequence numbers in cols 73-80 must parse cleanly."""

    def _pad(self, jcl_line: str, seq: str = "00001000") -> str:
        """Pad a JCL line to 80 chars with a sequence number in cols 73-80."""
        content = jcl_line.ljust(72)[:72]
        return content + seq

    def test_job_card_with_sequence_numbers(self):
        lines = [
            self._pad("//SEQJOB  JOB CLASS=A,MSGCLASS=X"),
            self._pad("//STEP1   EXEC PGM=IEFBR14"),
            self._pad("//SYSOUT  DD   SYSOUT=*"),
        ]
        jcl = "\n".join(lines)
        job = parse_jcl(jcl)
        assert job.name == "SEQJOB"
        assert len(job.steps) == 1
        assert job.steps[0].name == "STEP1"

    def test_parameter_value_not_corrupted(self):
        """DSN value must not include sequence number characters."""
        lines = [
            self._pad("//SEQJOB  JOB CLASS=A"),
            self._pad("//STEP1   EXEC PGM=IEFBR14"),
            self._pad("//MYFILE  DD   DSN=MY.DATASET,DISP=SHR"),
        ]
        jcl = "\n".join(lines)
        job = parse_jcl(jcl)
        dd = job.steps[0].get_dd("MYFILE")
        assert dd is not None
        assert dd.dataset_name == "MY.DATASET"

    def test_continuation_with_sequence_numbers(self):
        """Continuation lines padded to 80 cols must still merge correctly."""
        lines = [
            self._pad("//SEQJOB  JOB CLASS=A"),
            self._pad("//STEP1   EXEC PGM=IEFBR14"),
            # DSN on a continuation line
            self._pad("//MYFILE  DD   DSN=MY.LONG.DATASET.NAME,"),
            self._pad("//             DISP=SHR"),
        ]
        jcl = "\n".join(lines)
        job = parse_jcl(jcl)
        dd = job.steps[0].get_dd("MYFILE")
        assert dd is not None
        assert dd.dataset_name == "MY.LONG.DATASET.NAME"
        assert dd.disposition == "SHR"

    def test_lines_shorter_than_73_unaffected(self):
        """Normal (short) JCL lines must not be altered."""
        jcl = (
            "//SHORTJOB JOB CLASS=A\n"
            "//STEP1    EXEC PGM=IEFBR14\n"
            "//SYSOUT   DD   SYSOUT=*\n"
        )
        job = parse_jcl(jcl)
        assert job.name == "SHORTJOB"


# ---------------------------------------------------------------------------
# 4. validate_jcl fallback merges continuations
# ---------------------------------------------------------------------------


class TestValidateJclContinuationFallback:
    def test_multi_line_valid_jcl_no_false_errors(self):
        """
        A syntactically correct multi-line JCL that previously failed
        parse_jcl (e.g. due to a different issue) should not produce false
        continuation-related errors in the fallback path.

        We force the fallback by providing a JCL string that parse_jcl in
        strict_mode would reject (missing program), then call validate_jcl.
        """
        # This JCL has no EXEC statement at all — parse_jcl strict will fail
        # and validate_jcl will use its fallback path.  The fallback must not
        # produce false errors about the continuation-merged DD statement.
        jcl = (
            "//CNTJOB   JOB CLASS=A\n"
            # Intentionally no EXEC so strict parse fails → fallback is triggered
            # The DD line below is a multi-line continuation:
        )
        errors = validate_jcl(jcl)
        # The only expected error is "No JOB steps / no EXEC"
        # There must be no spurious "continuation line" parse errors
        for err in errors:
            assert "continuation" not in err.message.lower(), (
                f"Unexpected continuation error: {err.message}"
            )

    def test_continuation_dd_does_not_produce_duplicate_errors(self):
        """
        A valid JCL with a multi-line DD should produce zero errors from
        validate_jcl.
        """
        jcl = (
            "//VALJOB   JOB CLASS=A\n"
            "//STEP1    EXEC PGM=IEFBR14\n"
            "//LONGDD   DD   DSN=MY.VERY.LONG.DATASET.NAME,\n"
            "//              DISP=SHR\n"
        )
        errors = validate_jcl(jcl)
        assert errors == []


_JOB = "//J JOB (A),'X'\n"


def _messages(jcl: str, level: str = "semantic") -> list[str]:
    return [e.message for e in validate_jcl(jcl, level=level)]


def _findings(jcl: str, level: str = "semantic") -> list[tuple[str, Severity]]:
    return [(e.message, e.severity) for e in validate_jcl(jcl, level=level)]


@pytest.mark.unit
class TestLateContinuation:
    def test_continuation_after_column_16_warns(self):
        jcl = _JOB + "//S1 EXEC PGM=A\n//O DD DSN=A.B,\n//" + " " * 18 + "DISP=SHR\n"
        job = parse_jcl(jcl)
        assert job.steps[0].dd_statements[0].parameters["DISP"] == "SHR"
        assert _findings(jcl) == [
            (
                (
                    "continuation record starts in column 21; a continuation "
                    "must start in columns 4-16"
                ),
                Severity.WARNING,
            )
        ]
        # Only a warning: a strict parse still succeeds.
        parse_jcl(jcl, strict_mode=True)

    def test_column_16_is_fine(self):
        jcl = _JOB + "//S1 EXEC PGM=A\n//O DD DSN=A.B,\n//" + " " * 13 + "DISP=SHR\n"
        assert _messages(jcl) == []


@pytest.mark.unit
class TestMissingContinuation:
    def test_trailing_comma_before_next_statement(self):
        jcl = _JOB + "//S EXEC PGM=A\n//D DD DSN=A.B,\n//E DD DUMMY\n"
        job = parse_jcl(jcl)
        assert [d.name for d in job.steps[0].dd_statements] == ["D", "E"]
        findings = validate_jcl(jcl, level="basic")
        assert len(findings) == 1
        assert findings[0].line_number == 3
        assert "expected continuation not received" in findings[0].message

    def test_trailing_comma_at_end_of_file(self):
        jcl = _JOB + "//S EXEC PGM=A,\n"
        assert any("no continuation record follows" in m for m in _messages(jcl))

    def test_comment_between_comma_and_continuation_is_fine(self):
        jcl = _JOB + "//S EXEC PGM=A\n//D DD DSN=A.B,\n//* note\n//   DISP=SHR\n"
        assert _messages(jcl) == []

    def test_records_after_null_statement_not_reported(self):
        jcl = _JOB + "//S EXEC PGM=A\n//\n//D DD DSN=A.B,\n"
        job = parse_jcl(jcl)
        assert job.statement_findings == []
        assert not any("continuation" in w for w in job.warnings)


@pytest.mark.unit
class TestIdcamsPlusContinuation:
    def test_name_split_with_plus(self):
        from lucille.jcl.program_profiles.idcams import idcams_dataset_uses

        jcl = _JOB + (
            "//S EXEC PGM=IDCAMS\n//SYSIN DD *\n"
            "  DEFINE CLUSTER (NAME(A.K+\n  SDS) -\n  INDEXED)\n/*\n"
        )
        step = parse_jcl(jcl).steps[0]
        assert idcams_dataset_uses(step) == [("write", "A.KSDS", "SYSIN")]


# ---------------------------------------------------------------------------
# Pass 6
# ---------------------------------------------------------------------------


@pytest.mark.unit
class TestCommentAfterContinuedQuote:
    def _step(self, second: str):
        jcl = _JOB + "//S EXEC PGM=A,PARM='AAA,\n" + second + "\n"
        return parse_jcl(jcl).steps[0]

    def test_comment_stripped(self):
        step = self._step("//             BBB'   COMMENT")
        assert step.parameters["PARM"] == "AAA,BBB"

    def test_operand_after_string(self):
        step = self._step("//             BBB',REGION=4M   COMMENT")
        assert step.parameters == {"PARM": "AAA,BBB", "REGION": "4M"}

    def test_doubled_apostrophe(self):
        step = self._step("//             B''B'   COMMENT")
        assert step.parameters["PARM"] == "AAA,B'B"

    def test_blank_inside_string_kept(self):
        step = self._step("//             B B'")
        assert step.parameters["PARM"] == "AAA,B B"

    def test_card_image(self):
        first = "//S EXEC PGM=A,PARM='AAA,".ljust(71) + "X" + "00000020"
        jcl = _JOB + first + "\n//             BBB'   COMMENT\n"
        parm = parse_jcl(jcl).steps[0].parameters["PARM"]
        assert parm.endswith("BBB") and "COMMENT" not in parm

    def test_job_field(self):
        jcl = "//J JOB (A),'SMITH,\n//   JOHN',CLASS=A   CMT\n//S EXEC PGM=A\n"
        assert parse_jcl(jcl).job_class == "A"

    def test_path_operand(self):
        jcl = _JOB + (
            "//S EXEC PGM=A\n//D DD PATH='/u/a,\n//   b',PATHOPTS=ORDONLY   COMMENT\n"
        )
        dd = parse_jcl(jcl).steps[0].dd_statements[0]
        assert dd.parameters["PATHOPTS"] == "ORDONLY"


@pytest.mark.unit
class TestJes3ContinuationIssues183_186:
    def test_continued_format_keeps_its_keywords(self) -> None:
        job = parse_jcl(
            "//J1 JOB (1),'X'\n"
            "//*FORMAT PR,DDNAME=S1.DD1,DEST=ANYLOCAL,\n"
            "//*COPIES=3\n"
            "//S1 EXEC PGM=IEFBR14\n"
        )
        assert job.jes_statements == [
            "//*FORMAT PR,DDNAME=S1.DD1,DEST=ANYLOCAL,COPIES=3"
        ]
        params = job.jes_typed_statements[0].parameters
        assert params["COPIES"] == "3" and params["DEST"] == "ANYLOCAL"

    def test_blank_indented_continuation_and_comment_after(self) -> None:
        job = parse_jcl(
            "//J1 JOB (1),'X'\n"
            "//*MAIN CLASS=A,   first line\n"
            "//*      LINES=(10,W),\n"
            "//*      HOLD=YES\n"
            "//* AN ORDINARY COMMENT\n"
            "//S1 EXEC PGM=IEFBR14\n"
        )
        assert len(job.jes_typed_statements) == 1
        params = job.jes_typed_statements[0].parameters
        assert params["CLASS"] == "A"
        assert params["LINES"] == "(10,W)"
        assert params["HOLD"] == "YES"

    def test_statement_without_trailing_comma_takes_no_continuation(self) -> None:
        job = parse_jcl(
            "//J1 JOB (1),'X'\n//*MAIN CLASS=A\n//*COPIES=3\n//S1 EXEC PGM=IEFBR14\n"
        )
        assert job.jes_typed_statements[0].parameters == {"CLASS": "A"}


# --- #112 / #113 ------------------------------------------------------------


def _analyze(program: str, sysin: str):
    job = parse_jcl(f"//J JOB\n//S EXEC PGM={program}\n//SYSIN DD *\n{sysin}/*\n")
    return analyze_step(job.steps[0])


@pytest.mark.unit
def test_iehprogm_scratch_continued_on_next_card():
    sysin = (
        "  SCRATCH VOL=3390=VOL001,".ljust(71)
        + "X".ljust(9)
        + "\n"
        + "               DSNAME=PROD.OLD.FILE\n"
        + "  UNCATLG DSNAME=PROD.OLD.FILE\n"
    )
    result = _analyze("IEHPROGM", sysin)
    assert result.notes == ["SCRATCH PROD.OLD.FILE", "UNCATLG PROD.OLD.FILE"]
    assert [e.action for e in result.dataset_events] == ["DELETE", "UNCATALOG"]


@pytest.mark.unit
def test_iehprogm_trailing_comma_continuation_and_catlg():
    sysin = (
        "  CATLG VOL=3390=V1,\n"
        "        DSNAME=NEW.FILE\n"
        "  RENAME DSNAME=A.B,VOL=3390=V1,NEWNAME=A.C\n"
        "  BLDG INDEX=G.H,ENTRIES=5\n"
        "  CONNECT HIGHQUAL=X,VOL=3390=V1\n"
    )
    result = _analyze("IEHPROGM", sysin)
    assert result.notes == [
        "CATLG NEW.FILE",
        "RENAME A.B -> A.C",
        "BLDG (build generation data group index)",
        "CONNECT (add user catalog connection)",
    ]
    assert [e.action for e in result.dataset_events] == ["ALLOCATE"]


def _card(content: str, indicator: str = "X", seq: str = "00000010") -> str:
    """An 80-column card image: columns 1-71, column 72, columns 73-80."""
    assert len(content) <= 71
    return content.ljust(71) + indicator + seq


@pytest.mark.unit
class TestCommentInsideContinuedInstreamDd:
    """Issue #58."""

    def test_dd_star_continued_around_comment_keeps_its_data(self) -> None:
        src = (
            "//J JOB\n"
            "//S1 EXEC PGM=X\n"
            "//IN DD *,\n"
            "//* comment\n"
            "//   DCB=BLKSIZE=80\n"
            "REC1\n"
            "REC2\n"
            "/*\n"
        )
        job = parse_jcl(src)
        dds = job.steps[0].dd_statements
        assert [(d.name, d.inline_data) for d in dds] == [("IN", "REC1\nREC2")]
        assert dds[0].parameters.get("DCB") is not None
        assert not any("SYSIN" in w for w in job.warnings)

    def test_dd_data_dlm_continued_around_comment_keeps_comment_out(self) -> None:
        src = (
            "//J JOB\n"
            "//S1 EXEC PGM=X\n"
            "//IN DD DATA,\n"
            "//* comment\n"
            "//   DLM=$$\n"
            "REC1\n"
            "//REC2\n"
            "$$\n"
            "//S2 EXEC PGM=Y\n"
        )
        job = parse_jcl(src)
        dds = job.steps[0].dd_statements
        assert [(d.name, d.inline_data) for d in dds] == [("IN", "REC1\n//REC2")]
        assert [s.name for s in job.steps] == ["S1", "S2"]

    def test_comment_line_number_order_is_kept(self) -> None:
        from lucille.jcl.parser import _merge_source_lines

        src = "//J JOB\n//S1 EXEC PGM=X\n//IN DD *,\n//* c\n//   DCB=BLKSIZE=80\nR\n"
        merged = _merge_source_lines(src)[0]
        assert merged[2] == ("//* c", 4)
        assert merged[3][1] == 3


@pytest.mark.unit
class TestRecordsBreakOnlyOnNewlines:
    """Issue #62."""

    SRC = "//J JOB\n//S1 EXEC PGM=X\n//IN DD *\nREC1\x0cMORE\n/*\n//S2 EXEC PGM=Y\n"

    def test_form_feed_inside_a_record_is_data(self) -> None:
        job = parse_jcl(self.SRC)
        assert job.steps[0].dd_statements[0].inline_data == "REC1\x0cMORE"
        assert [s.line_number for s in job.steps] == [2, 6]

    @pytest.mark.parametrize("char", ["\x0b", "\x1c", "\x1d", "\x1e", "\x85", " "])
    def test_other_unicode_line_breaks_are_data(self, char: str) -> None:
        job = parse_jcl(self.SRC.replace("\x0c", char))
        assert job.steps[0].dd_statements[0].inline_data == f"REC1{char}MORE"
        assert [s.line_number for s in job.steps] == [2, 6]

    @pytest.mark.parametrize("newline", ["\n", "\r\n", "\r"])
    def test_real_line_ends_still_split(self, newline: str) -> None:
        job = parse_jcl(self.SRC.replace("\n", newline))
        assert job.steps[0].dd_statements[0].inline_data == "REC1\x0cMORE"
        assert [s.line_number for s in job.steps] == [2, 6]

    def test_split_source_lines_helper(self) -> None:
        from lucille.jcl.utils import split_source_lines

        assert split_source_lines("") == []
        assert split_source_lines("a\x0cb\r\nc\rd\ne\n") == ["a\x0cb", "c", "d", "e"]
        assert split_source_lines("a\n\n") == ["a", ""]
        assert split_source_lines("a b") == ["a b"]
        assert split_source_lines("a\r\nb\rc", keepends=True) == ["a\r\n", "b\r", "c"]
        assert split_source_lines("a\n", keepends=True) == ["a\n"]

    def test_include_expansion_keeps_form_feed_records(self) -> None:
        from lucille.jcl.include_loader import resolve_includes

        class _Loader:
            def load_member(self, member, libraries=None):
                return "//INC DD DSN=INC.DS,DISP=SHR\n" if member == "M" else None

        src = "//J JOB\n//S1 EXEC PGM=X\n//IN DD *\nA\x0cB\n/*\n// INCLUDE MEMBER=M\n"
        out = resolve_includes(src, loader=_Loader())
        assert "A\x0cB\n" in out
        assert "//INC DD DSN=INC.DS" in out

    def test_strict_dd_scan_and_jcllib_prescan_use_records(self) -> None:
        from lucille.jcl._statement_parser import _extract_jcllib_order

        assert _extract_jcllib_order("//J JOB\x0c\n//L JCLLIB ORDER=A.B\n") == ["A.B"]

    def test_cp1252_file_decodes_before_latin1(self, tmp_path) -> None:
        path = tmp_path / "w.jcl"
        path.write_bytes(b"//J JOB\n//S1 EXEC PGM=X,PARM='WAIT\x85DONE'\n")
        job = parse_jcl(path)
        assert "WAIT…DONE" in job.steps[0].parameters["PARM"]

    def test_undefined_cp1252_bytes_fall_back_to_latin1(self, tmp_path) -> None:
        from lucille.jcl.utils import _read_file_with_fallback

        path = tmp_path / "u.jcl"
        path.write_bytes(b"//J JOB \x81\n")
        assert _read_file_with_fallback(path) == "//J JOB \x81\n"


@pytest.mark.unit
class TestQuotedContinuationKeepsBlanks:
    """Issue #65 item 5: a quoted string is coded through column 71 and
    resumes in column 16 of the next record."""

    PREFIX = "//S1 EXEC PGM=X,PARM='"

    def _parm(self, *records: str) -> str:
        job = parse_jcl("//J JOB\n" + "\n".join(records) + "\n")
        return job.steps[0].parameters["PARM"]

    def test_blank_in_column_71_inside_quotes_is_kept(self) -> None:
        a_run = "A" * (70 - len(self.PREFIX))
        first = _card(self.PREFIX + a_run + " ")
        assert first[70] == " " and first[71] == "X"
        assert self._parm(first, "//" + " " * 13 + "BCD'") == a_run + " BCD"

    def test_several_trailing_blanks_through_column_71_are_kept(self) -> None:
        first = _card(self.PREFIX + "AB")  # columns 25-71 blank
        expected = "AB" + " " * (71 - len(self.PREFIX) - 2) + "CD"
        assert self._parm(first, "//" + " " * 13 + "CD'") == expected

    def test_text_resumes_in_column_16_with_its_leading_blanks(self) -> None:
        a_run = "A" * (71 - len(self.PREFIX))
        first = _card(self.PREFIX + a_run)
        # Column 16 blank, text from column 17: the blank is part of the value.
        assert self._parm(first, "//" + " " * 14 + "X'") == a_run + " X"

    def test_three_records(self) -> None:
        first = _card(self.PREFIX + "ONE")
        middle = _card("//" + " " * 13 + "TWO", seq="00000020")
        value = self._parm(first, middle, "//" + " " * 13 + "THREE'")
        gap1 = " " * (71 - len(self.PREFIX) - 3)
        gap2 = " " * (71 - 15 - 3)
        assert value == "ONE" + gap1 + "TWO" + gap2 + "THREE"

    def test_72_column_record_with_indicator_counts_as_a_card(self) -> None:
        a_run = "A" * (70 - len(self.PREFIX))
        first = (self.PREFIX + a_run + " ").ljust(71) + "X"  # sequence trimmed
        assert len(first) == 72
        assert self._parm(first, "//" + " " * 13 + "BCD'") == a_run + " BCD"

    def test_short_editor_lines_keep_current_behaviour(self) -> None:
        value = self._parm(self.PREFIX + "AAA ", "//             BCD'")
        assert value == "AAABCD"

    def test_continuation_starting_before_column_16_is_lstripped(self) -> None:
        a_run = "A" * (71 - len(self.PREFIX))
        first = _card(self.PREFIX + a_run)
        assert self._parm(first, "//   BCD'") == a_run + "BCD"

    def test_unquoted_card_continuation_is_unchanged(self) -> None:
        first = _card("//S1 EXEC PGM=X,")
        job = parse_jcl("//J JOB\n" + first + "\n//             REGION=4M\n")
        assert job.steps[0].parameters["REGION"] == "4M"
        assert job.steps[0].program == "X"


def _notes(src: str, step: str) -> list[str]:
    for analysis in analyze_job(parse_jcl(src)):
        if analysis.step_name == step:
            return list(analysis.notes)
    raise AssertionError(step)


def _summary(src: str, step: str) -> str:
    for analysis in analyze_job(parse_jcl(src)):
        if analysis.step_name == step:
            return analysis.summary
    raise AssertionError(step)


BINDER = (
    "//LKED     JOB (ACCT),'LINK',CLASS=A\n"
    "//LKED     EXEC PGM=IEWL,PARM='LIST,MAP'\n"
    "//SYSLMOD  DD DSN=PROD.LOADLIB,DISP=SHR\n"
    "//OBJLIB   DD DSN=PROD.OBJLIB,DISP=SHR\n"
    "//SYSLIN   DD *\n"
    "  INCLUDE OBJLIB(PGMA,PGMB,\n"
    "               PGMC,PGMD)\n"
    "  INCLUDE OBJLIB(SUB1)\n"
    "  LIBRARY SYSLIB1,\n"
    "               SYSLIB2\n"
    "  ENTRY PGMA\n"
    "  NAME PGMA(R)\n"
    "/*\n"
)


@pytest.mark.unit
class TestBinderContinuation:
    def test_trailing_comma_continues_the_include(self):
        notes = _notes(BINDER, "LKED")
        assert notes[0] == "INCLUDE OBJLIB(PGMA,PGMB,PGMC,PGMD), OBJLIB(SUB1)"
        assert "LIBRARY SYSLIB1,SYSLIB2" in notes
        assert "ENTRY PGMA" in notes
        assert "NAME PGMA" in notes

    def test_module_count_includes_continued_members(self):
        assert _summary(BINDER, "LKED") == "IEWL: link-edits 5 object module(s)"


def _dd_params(source: str) -> dict:
    return parse_jcl(source).steps[0].dd_statements[0].parameters


@pytest.mark.unit
class TestBackslashIsNotAnEscape:
    """#122: JCL has no backslash escape; only ``''`` escapes a quote."""

    def test_backslash_before_closing_quote_ends_the_string(self):
        job = parse_jcl(
            "//J1 JOB (A),'X'\n// SET DIR='C:\\'\n// SET HLQ=PROD\n//S1 EXEC PGM=X\n"
        )
        assert job.set_statements == {"DIR": "C:\\", "HLQ": "PROD"}

    def test_context_scan_closes_quote_after_backslash(self):
        ctx = ContinuationLineHandler()._analyze_line_context("// SET DIR='C:\\'")
        assert not ctx.in_quotes
        assert ctx.is_complete

    def test_doubled_apostrophe_is_still_an_escape(self):
        ctx = ContinuationLineHandler()._analyze_line_context("//S EXEC PARM='IT''S'")
        assert not ctx.in_quotes


@pytest.mark.unit
class TestMissingCommaDoesNotMerge:
    """#123: a record continues a statement only after a trailing comma."""

    def test_missing_comma_keeps_dsn_and_warns(self):
        job = parse_jcl(
            "//J1 JOB (A),'X'\n//S1 EXEC PGM=A\n"
            "//IN DD DSN=PROD.MASTER\n//      DISP=SHR\n"
        )
        assert job.steps[0].dd_statements[0].parameters == {"DSN": "PROD.MASTER"}
        assert len(job.warnings) == 1
        assert job.warnings[0].startswith("Line 4: continuation record ignored")
        assert "DISP=SHR" in job.warnings[0]

    def test_stray_group_is_reported_once_and_next_statement_survives(self):
        job = parse_jcl(
            "//J1 JOB (A),'X'\n//S1 EXEC PGM=A\n"
            "//IN DD DSN=PROD.MASTER\n//      DISP=SHR,\n//      UNIT=SYSDA\n"
            "//OUT DD DUMMY\n"
        )
        dds = job.steps[0].dd_statements
        assert [dd.name for dd in dds] == ["IN", "OUT"]
        assert dds[0].parameters == {"DSN": "PROD.MASTER"}
        assert len(job.warnings) == 1

    def test_comma_continuation_still_merges(self):
        params = _dd_params(
            "//J1 JOB (A),'X'\n//S1 EXEC PGM=A\n"
            "//IN DD DSN=PROD.MASTER,\n//      DISP=SHR\n"
        )
        assert params == {"DSN": "PROD.MASTER", "DISP": "SHR"}

    def test_open_quote_still_continues_without_comma(self):
        handler = ContinuationLineHandler()
        assert handler.is_continuation_line("//         B'", "//S EXEC PARM='A")

    def test_leading_comma_record_after_complete_statement_continues(self):
        handler = ContinuationLineHandler()
        assert handler.is_continuation_line("//   ,DISP=SHR", "//IN DD DSN=A")

    def test_stray_record_classification(self):
        handler = ContinuationLineHandler()
        assert handler.is_stray_continuation_record("//      DISP=SHR")
        assert handler.is_stray_continuation_record("// ,DISP=SHR")
        assert not handler.is_stray_continuation_record("//S2 EXEC PGM=X")
        assert not handler.is_stray_continuation_record("//   STEP2 EXEC PGM=X")
        assert not handler.is_stray_continuation_record("//  DD DUMMY")
        # Column 4 is the first column a continuation may use (GEN-J1).
        assert handler.is_stray_continuation_record("// DISP=SHR")
        assert not handler.is_stray_continuation_record("//")

    @staticmethod
    def _card(text: str, column_72: str = " ", seq: str = "00000100") -> str:
        return text.ljust(71) + column_72 + seq

    def test_column_72_continues_the_comment_field_without_a_warning(self):
        """A complete statement with a non-blank column 72 continues its
        comment field on the next record (IBM: "Continuing the comment
        field"); that record is a comment, not a missing comma (nightly
        2026-10-15; #123 reported it as a stray continuation)."""
        card = self._card
        job = parse_jcl(
            "\n".join(
                [
                    card("//J1       JOB (A),'X'"),
                    card("//S1       EXEC PGM=A          RUNS THE MONTHLY", "X"),
                    card("//             UPDATE OF THE LEDGER AND", "X"),
                    card("//             REPORTS ITS TOTALS"),
                    card("//IN       DD DSN=PROD.MASTER   SHORT", "X"),
                    "//             COMMENT ON A TRIMMED CARD".ljust(72),
                    card("//OUT      DD DSN=PROD.OUT"),
                    card("//             DISP=SHR"),
                ]
            )
            + "\n"
        )
        step = job.steps[0]
        assert step.program == "A"
        assert [(dd.name, dd.parameters) for dd in step.dd_statements] == [
            ("IN", {"DSN": "PROD.MASTER"}),
            ("OUT", {"DSN": "PROD.OUT"}),
        ]
        # Only the real missing comma (no column-72 mark) is reported.
        assert len(job.warnings) == 1
        assert job.warnings[0].startswith("Line 8: continuation record ignored")

    def test_unnamed_notify_is_its_own_statement(self):
        job = parse_jcl(
            "//J1 JOB (A),'X'\n// NOTIFY EMAIL='a@b.com'\n"
            "//N2 NOTIFY USER=IBMUSER\n//S1 EXEC PGM=A\n"
        )
        assert job.parameters == {"_pos_1": "X"}
        assert [(c.type, c.name, c.parameters) for c in job.control_statements] == [
            ("NOTIFY", "", {"EMAIL": "a@b.com"}),
            ("NOTIFY", "N2", {"USER": "IBMUSER"}),
        ]
        assert job.warnings == []
        assert [s.name for s in job.steps] == ["S1"]


class TestCommentInsideContinuation:
    """A //* comment must not terminate a statement with a pending
    comma-continuation; the operand data after the comment must survive."""

    def test_comment_inside_comma_continuation_preserves_operand(self):
        jcl = "//J JOB 1\n//S1 EXEC PGM=X,\n//* inline comment\n//         PARM=VALUE\n"
        job = parse_jcl(jcl)
        assert job.steps[0].parameters.get("PARM") == "VALUE"

    def test_comment_between_complete_statements_still_breaks(self):
        # A comment that is NOT inside a pending continuation must still
        # separate two independent statements as before.
        jcl = (
            "//J JOB 1\n"
            "//S1 EXEC PGM=X\n"
            "//* a normal comment\n"
            "//D1 DD DSN=A.B,DISP=SHR\n"
        )
        job = parse_jcl(jcl)
        assert job.steps[0].dd_statements[0].dataset_name == "A.B"

    def test_interspersed_comment_does_not_reorder_before_its_statement(self):
        # The statement must keep its place in the merged output; a comment
        # discovered mid-continuation is emitted right after it, not before.
        handler = ContinuationLineHandler()
        lines = [
            "//DD1 DD DSN=MY.DATA,",
            "//* This is a comment",
            "//             DISP=SHR,",
            "//             UNIT=SYSDA",
        ]
        merged = handler.merge_continuation_lines(lines)
        assert len(merged) == 2
        assert merged[0][0].startswith("//DD1")
        assert merged[1][0] == "//* This is a comment"


class TestDanglingCommaDoesNotSwallowNextStatement:
    """A trailing comma with no real continuation must not absorb the next
    named statement into the previous one's parameters."""

    def test_next_named_exec_survives(self):
        jcl = "//J JOB 1\n//S1 EXEC PGM=X,\n//S2 EXEC PGM=Y\n"
        job = parse_jcl(jcl)
        assert [s.name for s in job.steps] == ["S1", "S2"]
        assert job.steps[0].parameters == {}
        assert job.steps[1].program == "Y"

    def test_next_named_dd_survives(self):
        jcl = "//J JOB 1\n//S1 EXEC PGM=X\n//D1 DD DSN=A.B,\n//D2 DD DSN=C.D,DISP=SHR\n"
        job = parse_jcl(jcl)
        names = [dd.name for dd in job.steps[0].dd_statements]
        assert names == ["D1", "D2"]
        assert job.steps[0].get_dd("D2").dataset_name == "C.D"

    def test_next_named_statement_with_unrecognized_keyword_survives(self):
        # A name field is non-blank regardless of whether the operation
        # keyword is one this parser recognizes; the name-field rule alone
        # must exclude it from being swallowed as a continuation.
        jcl = "//J JOB 1\n//S1 EXEC PGM=X,\n//S2 UNKNOWNOP FOO=BAR\n"
        job = parse_jcl(jcl)
        assert [s.name for s in job.steps] == ["S1"]
        assert job.steps[0].parameters == {}
        assert any("UNKNOWNOP" in w for w in job.warnings)


class TestContinuationHandlerKeywordDrift:
    """ContinuationLineHandler.JCL_KEYWORDS was an independently-maintained
    copy of _STATEMENT_TYPES that had drifted: EXPORT/COMMAND/SCHEDULE/XMIT/
    THEN/NULL were missing. A nameless statement of one of these types,
    indented after a *complete* previous statement, was misclassified as a
    continuation and merged into the previous statement's last field --
    corrupting it and making the new statement disappear entirely, with no
    warning of any kind."""

    def test_export_statement_after_complete_exec_is_not_merged(self):
        jcl = (
            "//MYJOB JOB (ACCT)\n"
            "//STEP1 EXEC PGM=A\n"
            "//         EXPORT SYMLIST=(X,Y)\n"
            "//STEP2 EXEC PGM=B\n"
        )
        job = parse_jcl(jcl)
        assert job.steps[0].program == "A"
        assert [s.name for s in job.steps] == ["STEP1", "STEP2"]

    def test_schedule_statement_after_complete_exec_is_not_merged(self):
        jcl = (
            "//MYJOB JOB (ACCT)\n"
            "//STEP1 EXEC PGM=A\n"
            "//         SCHEDULE CLASS=A\n"
            "//STEP2 EXEC PGM=B\n"
        )
        job = parse_jcl(jcl)
        assert job.steps[0].program == "A"
        assert [s.name for s in job.steps] == ["STEP1", "STEP2"]

    def test_command_statement_after_complete_exec_is_not_merged(self):
        jcl = (
            "//MYJOB JOB (ACCT)\n"
            "//STEP1 EXEC PGM=A\n"
            "//         COMMAND 'DISPLAY A'\n"
            "//STEP2 EXEC PGM=B\n"
        )
        job = parse_jcl(jcl)
        assert job.steps[0].program == "A"
        assert [s.name for s in job.steps] == ["STEP1", "STEP2"]


class TestColumn72ContinuationIndicator:
    """Column 72 of a fixed-format record holds the continuation indicator,
    not JCL content. It used to be kept and merged into the next record's
    first operand, renaming (and so losing) that parameter."""

    @staticmethod
    def _record(text, cont=" "):
        """Build an 80-column record: content, continuation column, sequence."""
        return text.ljust(71) + cont + "SEQ00001"

    def test_continuation_indicator_does_not_corrupt_next_parameter(self):
        jcl = "\n".join(
            [
                self._record("//J JOB (ACCT),'NAME',CLASS=A"),
                self._record("//S1 EXEC PGM=IEFBR14"),
                self._record("//D1 DD DSN=A.B.C,DISP=SHR,", cont="X"),
                self._record("//        SPACE=(CYL,(1,1))"),
            ]
        )
        dd = parse_jcl(jcl).steps[0].dd_statements[0]
        assert dd.parameters["DSN"] == "A.B.C"
        assert dd.parameters["SPACE"] == ["CYL", "(1,1)"]
        assert not any(key.startswith("X") for key in dd.parameters)

    def test_trimmed_record_keeps_continuation_indicator_out_of_operands(self):
        # Same record with the sequence field trimmed away: 72 characters,
        # blank column 71, continuation indicator in column 72.
        jcl = "\n".join(
            [
                "//J JOB (ACCT)",
                "//S1 EXEC PGM=IEFBR14",
                "//D1 DD DSN=A.B.C,DISP=SHR,".ljust(71) + "X",
                "//        SPACE=(CYL,(1,1))",
            ]
        )
        dd = parse_jcl(jcl).steps[0].dd_statements[0]
        assert dd.parameters["SPACE"] == ["CYL", "(1,1)"]

    def test_modern_long_line_is_not_truncated(self):
        line = (
            "//DD1     DD DSN=OUTPUT.DATASET.NAME,DCB=(RECFM=FB,LRECL=80,BLKSIZE=23440)"
        )
        assert 72 < len(line) < 80
        from lucille.jcl.utils import normalize_jcl_line

        assert normalize_jcl_line(line) == line


class TestMisindentedStatementIsNotAContinuation:
    """A statement whose name field starts after column 3 has a blank name
    field, so it looked like a continuation record and was folded into (and
    so corrupted) the statement before it."""

    def test_late_name_field_exec_starts_a_new_step(self):
        jcl = "//J JOB (A)\n//STEP1 EXEC PGM=IEFBR14\n//   STEP2 EXEC PGM=IEBGENER\n"
        job = parse_jcl(jcl)
        assert [s.name for s in job.steps] == ["STEP1", "STEP2"]
        assert job.steps[0].program == "IEFBR14"

    def test_late_name_field_dd_belongs_to_the_step(self):
        jcl = "//J JOB (A)\n//STEP1 EXEC PGM=SORT\n//   SORTOUT DD DSN=A.B,DISP=SHR\n"
        dd = parse_jcl(jcl).steps[0].get_dd("SORTOUT")
        assert dd is not None and dd.dataset_name == "A.B"

    def test_genuine_continuation_record_still_merges(self):
        jcl = "//J JOB (A)\n//S1 EXEC PGM=X,\n//   PARM='ABC'\n"
        assert parse_jcl(jcl).steps[0].parameters["PARM"] == "ABC"
