"""Tests for national-char macro names ($, #, @, _) and continued quoted strings."""

from __future__ import annotations

import pytest

from lucille.asm import HlasmParser
from lucille.asm.lexer import TokenType, tokenize_hlasm
from lucille.asm.models.statements import MachineInstruction


class TestNationalCharMacroNames:
    """Macros starting with $, #, @, or _ must expand and remain in ast.children."""

    @pytest.mark.parametrize("prefix", ["$", "#", "@", "_"])
    def test_inline_macro_with_national_prefix_expands(self, prefix: str) -> None:
        macro_name = f"{prefix}MYCALL"
        source = f"""\
         MACRO
         {macro_name} &TGT
         CALL  &TGT
         MEND
PROG     CSECT
         {macro_name} SUBPGM
         END   PROG
"""
        result = HlasmParser().parse(source)
        assert result.ast is not None
        expanded_calls = [
            s
            for s in result.ast.children
            if isinstance(s, MachineInstruction)
            and s.mnemonic.upper() == "CALL"
            and s.macro_origin is not None
        ]
        assert len(expanded_calls) == 1
        assert expanded_calls[0].operands == "SUBPGM"
        assert any(dep.target == "SUBPGM" for dep in result.ast.dependencies)

    @pytest.mark.parametrize("prefix", ["$", "#", "@", "_"])
    def test_undefined_macro_with_national_prefix_not_dropped(
        self, prefix: str
    ) -> None:
        macro_name = f"{prefix}EXTMAC"
        source = f"""\
PROG     CSECT
         {macro_name} ARG1,ARG2
         END   PROG
"""
        result = HlasmParser().parse(source)
        assert result.ast is not None
        mnemonics = [
            s.mnemonic for s in result.ast.children if isinstance(s, MachineInstruction)
        ]
        assert macro_name in mnemonics


class TestContinuedQuotedStringLeadingSpaces:
    """Continuation of a quoted string literal must preserve leading spaces at col 16."""

    def test_preserves_leading_spaces_at_column_16_inside_string(self) -> None:
        # Line 1 fills columns 1-71 with an open C'...' literal, 'X' in col 72.
        prefix = "MSG      DC    C'HELLO"
        line1 = prefix.ljust(71) + "X"
        # Continuation starts at col 16 (0-based index 15) with 3 leading spaces.
        line2 = (" " * 15) + "   WORLD'"
        source = f"{line1}\n{line2}\n"

        tokens = tokenize_hlasm(source)
        operands = [t for t in tokens if t.type == TokenType.OPERAND]
        assert len(operands) == 1
        expected = "C'HELLO" + (" " * (71 - len(prefix))) + "   WORLD'"
        assert operands[0].value == expected

    def test_preserves_all_blank_continuation_line_inside_string(self) -> None:
        prefix = "MSG      DC    C'A"
        line1 = prefix.ljust(71) + "X"
        # Continuation line 2: cols 16-71 are all spaces (56 spaces), continued again.
        line2 = (" " * 71) + "X"
        # Continuation line 3: starts at col 16 with 2 spaces then B'.
        line3 = (" " * 15) + "  B'"
        source = f"{line1}\n{line2}\n{line3}\n"

        tokens = tokenize_hlasm(source)
        operands = [t for t in tokens if t.type == TokenType.OPERAND]
        assert len(operands) == 1
        expected = "C'A" + (" " * (71 - len(prefix))) + (" " * (71 - 15)) + "  B'"
        assert operands[0].value == expected

    def test_non_quoted_continuation_still_skips_leading_spaces(self) -> None:
        line1 = "         CALL  SUBPGM,".ljust(71) + "X"
        line2 = (" " * 15) + "   (A,B)"
        source = f"{line1}\n{line2}\n"

        tokens = tokenize_hlasm(source)
        operands = [t for t in tokens if t.type == TokenType.OPERAND]
        assert len(operands) == 1
        assert operands[0].value == "SUBPGM,(A,B)"
