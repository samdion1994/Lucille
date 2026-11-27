"""Tests for PROCESS/CBL compiler directive handling."""

import json
import textwrap
from pathlib import Path
from unittest.mock import patch

import pytest

from lucille.cobol import expand_copybooks, parse_cobol
from lucille.cobol._source_directive import source_format_directive
from lucille.cobol._source_text.normalize import validate_copybook_content
from lucille.cobol.cli import main
from lucille.cobol.preprocess import (
    preprocess_conditional_compilation,
    strip_compiler_directives,
)


class TestCompilerDirectives:
    """Test stripping of PROCESS and CBL directives."""

    def test_simple_process_directive(self):
        """Test basic PROCESS directive removal."""
        source = """PROCESS APOST
       IDENTIFICATION DIVISION.
       PROGRAM-ID. TEST."""

        result = strip_compiler_directives(source)
        assert "PROCESS" not in result
        assert "IDENTIFICATION DIVISION" in result

    def test_multiple_process_directives(self):
        """Test multiple PROCESS lines."""
        source = """PROCESS &OPTION1& &OPTION2&
PROCESS APOST
       IDENTIFICATION DIVISION."""

        result = strip_compiler_directives(source)
        assert result.count("PROCESS") == 0

    def test_cbl_directive(self):
        """Test CBL directive (synonym for PROCESS)."""
        source = """CBL APOST,NODYNAM
       IDENTIFICATION DIVISION."""

        result = strip_compiler_directives(source)
        assert "CBL" not in result

    def test_fixed_format_process(self):
        """Test PROCESS in fixed-format (columns 8-72)."""
        source = """000100 PROCESS APOST
000200        IDENTIFICATION DIVISION."""

        result = strip_compiler_directives(source)
        assert "PROCESS" not in result

    def test_continuation_lines(self):
        """Test PROCESS with continuation."""
        source = """PROCESS OPTION1,
      -        OPTION2,
      -        OPTION3
       IDENTIFICATION DIVISION."""

        result = strip_compiler_directives(source)
        assert "PROCESS" not in result
        assert "OPTION" not in result

    def test_preserve_line_numbers(self):
        """Test that line numbers are preserved."""
        source = """PROCESS APOST
PROCESS NODYNAM
       IDENTIFICATION DIVISION.
       PROGRAM-ID. TEST."""

        result = strip_compiler_directives(source, preserve_line_numbers=True)
        lines = result.splitlines()

        # First two lines should be blank
        assert lines[0].strip() == ""
        assert lines[1].strip() == ""
        # Rest should be preserved
        assert "IDENTIFICATION" in lines[2]

    def test_no_preserve_line_numbers(self):
        """Test that lines are removed when preserve_line_numbers=False."""
        source = """PROCESS APOST
PROCESS NODYNAM
       IDENTIFICATION DIVISION.
       PROGRAM-ID. TEST."""

        result = strip_compiler_directives(source, preserve_line_numbers=False)
        lines = result.splitlines()

        # Should have only 2 lines (IDENTIFICATION and PROGRAM-ID)
        assert len(lines) == 2
        assert "IDENTIFICATION" in lines[0]
        assert "PROGRAM-ID" in lines[1]

    def test_no_directives(self):
        """Test source without directives."""
        source = """       IDENTIFICATION DIVISION.
       PROGRAM-ID. TEST."""

        result = strip_compiler_directives(source)
        assert result == source

    def test_process_after_identification(self):
        """Test that PROCESS after IDENTIFICATION is not removed."""
        source = """       IDENTIFICATION DIVISION.
       PROGRAM-ID. PROCESS-TEST.
       AUTHOR. PROCESS ENGINEER."""

        result = strip_compiler_directives(source)
        # PROCESS in AUTHOR should remain
        assert "PROCESS ENGINEER" in result

    def test_real_world_example(self):
        """Test with real-world example from prgchq0a.cbl."""
        source = """PROCESS &IMSBATCH-ST-31& &HAUTE-PERFORM&
PROCESS APOST
       IDENTIFICATION DIVISION.
       PROGRAM-ID.    PRGCHQ0A."""

        result = strip_compiler_directives(source)
        assert "PROCESS" not in result
        assert "IMSBATCH" not in result
        assert "IDENTIFICATION DIVISION" in result
        assert "PRGCHQ0A" in result

    def test_empty_source(self):
        """Test with empty source."""
        source = ""
        result = strip_compiler_directives(source)
        assert result == ""

    def test_only_directives(self):
        """Test source with only directives (no IDENTIFICATION)."""
        source = """PROCESS APOST
CBL NODYNAM"""

        result = strip_compiler_directives(source, preserve_line_numbers=True)
        lines = result.splitlines()

        # Both lines should be blank
        assert all(line.strip() == "" for line in lines)

    def test_process_with_tabs(self):
        """Test PROCESS directive with tabs."""
        source = """PROCESS\tAPOST
       IDENTIFICATION DIVISION."""

        result = strip_compiler_directives(source)
        assert "PROCESS" not in result
        assert "APOST" not in result

    def test_cbl_standalone(self):
        """Test standalone CBL without options."""
        source = """CBL
       IDENTIFICATION DIVISION."""

        result = strip_compiler_directives(source)
        assert "CBL" not in result

    def test_process_standalone(self):
        """Test standalone PROCESS without options."""
        source = """PROCESS
       IDENTIFICATION DIVISION."""

        result = strip_compiler_directives(source)
        assert "PROCESS" not in result

    def test_mixed_process_and_cbl(self):
        """Test mix of PROCESS and CBL directives."""
        source = """PROCESS APOST
CBL NODYNAM
PROCESS OPT
       IDENTIFICATION DIVISION."""

        result = strip_compiler_directives(source)
        assert "PROCESS" not in result
        assert "CBL" not in result
        assert "NODYNAM" not in result

    def test_id_division_variant(self):
        """Test ID DIVISION (short form) stops directive processing."""
        source = """PROCESS APOST
       ID DIVISION.
       PROGRAM-ID. TEST."""

        result = strip_compiler_directives(source)
        assert "PROCESS" not in result
        assert "ID DIVISION" in result

    def test_preserve_line_endings(self):
        """Test that line endings are preserved."""
        source = "PROCESS APOST\r\n       IDENTIFICATION DIVISION.\r\n"

        result = strip_compiler_directives(source, preserve_line_numbers=True)

        # Should preserve \r\n line endings
        assert "\r\n" in result

    def test_continuation_without_directive(self):
        """Test continuation line that's not part of a directive."""
        source = """       IDENTIFICATION DIVISION.
      -PROGRAM-ID. TEST."""

        result = strip_compiler_directives(source)
        # Should not remove continuation lines after IDENTIFICATION
        assert "PROGRAM-ID" in result


def _run_cli(argv: list[str]) -> None:
    with patch("sys.argv", ["lucille cobol", "--no-config", *argv]):
        main()


# -- CLI --define keeps >>SOURCE FORMAT for normalization ------------------------------


_SF_PROGRAM = """000100 IDENTIFICATION DIVISION.
000200 PROGRAM-ID. SF3.
000300 DATA DIVISION.
000400 WORKING-STORAGE SECTION.
000500 01 WS-A PIC X(10).
000600 01 WS-B PIC X(10).
000700 PROCEDURE DIVISION.
000800     MOVE "A" TO WS-A.
000900     MOVE "B" TO WS-B.
001000 >>SOURCE FORMAT IS FREE
DISPLAY "FREE LINE".
>>IF DBG DEFINED
DISPLAY "DEBUG".
>>END-IF
STOP RUN.
"""

# -- >>EVALUATE FALSE / >>WHEN ... THRU ... ----------------------------------------------


def _kept(source: str) -> tuple[list[str], list[str]]:
    warnings: list[str] = []
    out = preprocess_conditional_compilation(source, warnings=warnings)
    return [line for line in out.split("\n") if line], warnings


class TestDefineKeepsSourceFormat:
    def test_parse_define_keeps_source_format_free(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        program = tmp_path / "sf3.cbl"
        program.write_text(_SF_PROGRAM)
        _run_cli(["parse", str(program), "--define", "DBG", "--errors", "--compact"])
        captured = capsys.readouterr()
        data = json.loads(captured.out)
        assert data["errors"] == []
        assert data["warnings"] == []
        assert "unknown compiler directive" not in captured.err
        text = json.dumps(data)
        assert "FREE LINE" in text
        assert "DEBUG" in text

    def test_preprocess_define_keeps_source_format_free(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        program = tmp_path / "sf3.cbl"
        program.write_text(_SF_PROGRAM)
        _run_cli(["preprocess", str(program), "--define", "DBG"])
        lines = capsys.readouterr().out.splitlines()
        assert lines[10] == 'DISPLAY "FREE LINE".'
        assert lines[12] == 'DISPLAY "DEBUG".'
        assert lines[14] == "STOP RUN."


class TestEvaluateDirective:
    def test_when_thru_range_selects_branch(self) -> None:
        kept, warnings = _kept(
            ">>DEFINE LVL AS 3\n>>EVALUATE LVL\n>>WHEN 1 THRU 5\nLOW\n"
            ">>WHEN OTHER\nHIGH\n>>END-EVALUATE\n"
        )
        assert kept == ["LOW"]
        assert warnings == []

    def test_when_through_range_outside_is_not_selected(self) -> None:
        kept, _ = _kept(
            ">>DEFINE LVL AS 3\n>>EVALUATE LVL\n>>WHEN 4 THROUGH 9\nIN\n"
            ">>WHEN OTHER\nOUT\n>>END-EVALUATE\n"
        )
        assert kept == ["OUT"]

    def test_evaluate_false_selects_first_false_condition(self) -> None:
        kept, warnings = _kept(
            ">>DEFINE LVL AS 3\n>>EVALUATE FALSE\n>>WHEN LVL = 3\nIS-3\n"
            ">>WHEN LVL = 4\nNOT-4\n>>WHEN OTHER\nOTHER\n>>END-EVALUATE\n"
        )
        assert kept == ["NOT-4"]
        assert warnings == []

    def test_evaluate_false_undefined_symbol_is_not_selected(self) -> None:
        kept, warnings = _kept(
            ">>EVALUATE FALSE\n>>WHEN NOPE = 1\nX\n>>WHEN OTHER\nY\n>>END-EVALUATE\n"
        )
        assert kept == ["Y"]
        assert any("NOPE" in w for w in warnings)


# -- numeric comparison only for numeric literals -------------------------------------


class TestDirectiveNumbers:
    def test_nan_text_equals_itself(self) -> None:
        kept, _ = _kept(">>DEFINE X AS 'nan'\n>>IF X = 'nan'\nEQ\n>>END-IF\n")
        assert kept == ["EQ"]

    def test_inf_and_infinity_are_different_text(self) -> None:
        kept, _ = _kept(">>DEFINE Y AS 'INF'\n>>IF Y = 'Infinity'\nBAD\n>>END-IF\n")
        assert kept == []

    def test_decimal_numbers_still_compare_numerically(self) -> None:
        kept, _ = _kept(
            ">>DEFINE Z AS 2.50\n>>IF Z = 2.5\nNUM\n>>END-IF\n"
            ">>IF Z > -1\nGT\n>>END-IF\n"
        )
        assert kept == ["NUM", "GT"]


@pytest.mark.parametrize(
    "text, expected",
    [
        (">>SOURCE FORMAT IS FREE", "FREE"),
        (">>SOURCE FREE", "FREE"),
        ("  >> source format fixed  ", "FIXED"),
        (">>SOURCE FORMAT FIXED *> back", "FIXED"),
        (">>SOURCE IS FREE", "FREE"),
        (">>SOURCE FORMAT", None),
        (">>IF X DEFINED", None),
        ("MOVE 1 TO X", None),
    ],
)
def test_source_format_directive(text, expected):
    assert source_format_directive(text) == expected


def _prog(*body: str) -> str:
    return "\n".join(body) + "\n"


# ---------------------------------------------------------------------------
# Finding 8 -- directives in sequence-numbered programs; DEFINE suffixes
# ---------------------------------------------------------------------------


class TestFinding8ConditionalDirectives:
    SRC = _prog(
        "000100 IDENTIFICATION DIVISION.",
        "000200 PROGRAM-ID. T9.",
        "000300 PROCEDURE DIVISION.",
        "000400     >>IF DEBUG IS DEFINED",
        "000500     DISPLAY 'DEBUG'.",
        "000600     >>END-IF",
        "000700     STOP RUN.",
    )

    def test_sequence_numbered_directives_are_honored(self):
        warnings: list[str] = []
        out = preprocess_conditional_compilation(self.SRC, {}, warnings=warnings)
        assert "DISPLAY" not in out
        assert ">>IF" not in out
        assert warnings == []
        assert out.count("\n") == self.SRC.count("\n") - 1
        out = preprocess_conditional_compilation(self.SRC, {"DEBUG": "TRUE"})
        assert "DISPLAY 'DEBUG'" in out

    def test_expansion_path_honors_them_too(self):
        exp = expand_copybooks(self.SRC, [], process_conditionals=True)
        assert "DISPLAY" not in exp.expanded_source
        assert exp.statistics.warnings == []

    def test_define_override_suffix_is_not_part_of_the_value(self):
        src = ">>DEFINE LVL AS 2 OVERRIDE\n>>IF LVL = 2\n       DISPLAY 'TWO'.\n>>END-IF\n"
        warnings: list[str] = []
        out = preprocess_conditional_compilation(src, warnings=warnings)
        assert out == "\n\n       DISPLAY 'TWO'.\n"
        assert warnings == []

    def test_define_without_as_and_bare_override(self):
        src = ">>DEFINE LVL 3\n>>DEFINE FLAG OVERRIDE\n>>IF LVL = 3 AND FLAG\n       DISPLAY 'Y'.\n>>END-IF\n"
        out = preprocess_conditional_compilation(src)
        assert "DISPLAY 'Y'" in out

    def test_define_off_undefines(self):
        src = ">>DEFINE DEBUG AS OFF\n>>IF DEBUG IS DEFINED\n       DISPLAY 'D'.\n>>END-IF\n"
        out = preprocess_conditional_compilation(src, {"DEBUG": "TRUE"})
        assert "DISPLAY" not in out

    def test_define_parameter_takes_caller_value(self):
        src = ">>DEFINE LVL AS PARAMETER\n>>IF LVL = 7\n       DISPLAY 'P'.\n>>END-IF\n"
        assert "DISPLAY" in preprocess_conditional_compilation(src, {"LVL": 7})
        warnings: list[str] = []
        out = preprocess_conditional_compilation(src, {}, warnings=warnings)
        assert "DISPLAY" not in out
        assert any("PARAMETER" in w for w in warnings)


class TestA5ListingDirectives:
    @pytest.mark.parametrize(
        "directive", ["EJECT", "EJECT.", "SKIP1", "SKIP3", "TITLE 'PAGE TWO'"]
    )
    def test_no_missing_period_warning(self, directive: str) -> None:
        content = "\n".join(
            [
                " 01  A.",
                "     05  B  PIC X.",
                f"     {directive}",
                "     05  C  PIC X.",
            ]
        )
        warnings = validate_copybook_content(content, "M.cpy", indicator_position=0)
        assert not any("terminating period" in w for w in warnings)

    def test_real_missing_period_still_reported(self) -> None:
        content = " 01  A.\n     05  B  PIC X\n     EJECT\n     05  C  PIC X.\n"
        # The entry for B ends at EJECT with no period.
        warnings = validate_copybook_content(content, "M.cpy", indicator_position=0)
        assert any("Line 2" in w and "terminating period" in w for w in warnings)


# ===========================================================================
# Group 5 — CBL/PROCESS directives in API path
# ===========================================================================

_PROGRAM_BODY = textwrap.dedent("""\
    IDENTIFICATION DIVISION.
    PROGRAM-ID. REGTEST.
    DATA DIVISION.
    WORKING-STORAGE SECTION.
    01 WS-X PIC X.
    PROCEDURE DIVISION.
    STOP RUN.
    """)


class TestCblProcessDirectivesInApiPath:
    """Before the fix, strip_compiler_directives() was only called from the CLI.
    Calling parse_cobol() directly with CBL/PROCESS lines failed with parse errors."""

    def test_cbl_directive_via_api_succeeds(self):
        src = "       CBL RENT,APOST\n" + _PROGRAM_BODY
        result = parse_cobol(src, filename="reg.cbl")
        assert result.success, (
            f"parse_cobol() must succeed with CBL directive — was broken before fix. "
            f"Errors: {result.errors}"
        )

    def test_cbl_directive_via_api_no_errors(self):
        src = "       CBL RENT,APOST\n" + _PROGRAM_BODY
        result = parse_cobol(src, filename="reg.cbl")
        assert not result.errors, (
            f"parse_cobol() must produce zero errors with CBL directive. "
            f"Got: {result.errors}"
        )

    def test_process_directive_via_api_succeeds(self):
        src = "       PROCESS RENT,APOST\n" + _PROGRAM_BODY
        result = parse_cobol(src, filename="reg.cbl")
        assert result.success, (
            f"parse_cobol() must succeed with PROCESS directive — was broken before fix. "
            f"Errors: {result.errors}"
        )

    def test_multiple_cbl_directives_via_api(self):
        src = "       CBL RENT\n       CBL APOST\n" + _PROGRAM_BODY
        result = parse_cobol(src, filename="reg.cbl")
        assert result.success

    def test_cbl_directive_ast_is_not_none(self):
        """The AST must be populated, not just result.success=True with a None ast."""
        src = "       CBL RENT,APOST\n" + _PROGRAM_BODY
        result = parse_cobol(src, filename="reg.cbl")
        assert result.ast is not None, (
            "ast must not be None when CBL directive is stripped"
        )

    def test_program_without_directive_unaffected(self):
        """The fix must not break programs that have no CBL/PROCESS lines."""
        result = parse_cobol(_PROGRAM_BODY, filename="reg.cbl")
        assert result.success
