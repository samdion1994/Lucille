"""Regression tests for HLASM bugs found in the 2026-12-10 bug hunt."""

from __future__ import annotations

from lucille.asm import parse_hlasm, tokenize_hlasm
from lucille.asm.macros.expander import split_operands, split_sublist
from lucille.asm.macros.expressions import (
    Value,
    evaluate,
    evaluate_arithmetic,
    evaluate_logical,
)
from lucille.asm.models.dependencies import DependencyType


class _DummyEnv:
    def lookup(self, name: str, subscripts: list[int]) -> Value:
        raise AssertionError(f"unexpected lookup {name}")

    def attribute(self, kind: str, name: str, subscripts: list[int]) -> Value:
        raise AssertionError(f"unexpected attribute {kind}'&{name}")

    def substitute(self, text: str) -> str:
        return text


class TestMacroExpressions:
    """Bugs in lucille.asm.macros.expressions."""

    def test_or_not_precedence_lower_than_and_logical(self) -> None:
        env = _DummyEnv()
        # NOT binds tighter than AND, which binds tighter than OR:
        # 0 OR ((NOT 1) AND 0) == 0 OR (0 AND 0) == 0
        assert evaluate_logical("0 OR NOT 1 AND 0", env) == 0

    def test_or_not_precedence_lower_than_and_bitwise(self) -> None:
        env = _DummyEnv()
        # 0 | ((~1) & 0) == 0
        assert evaluate_arithmetic("0 OR NOT 1 AND 0", env) == 0

    def test_xor_not_precedence_lower_than_and_logical(self) -> None:
        env = _DummyEnv()
        # 0 XOR ((NOT 1) AND 0) == 0
        assert evaluate_logical("0 XOR NOT 1 AND 0", env) == 0

    def test_aif_or_not_and_in_macro_expansion(self) -> None:
        source = (
            "         MACRO\n"
            "         MYMAC &A,&B,&C\n"
            "         AIF   ('&A' EQ '1' OR NOT '&B' EQ '1' AND '&C' EQ '1').SKIP\n"
            "         CALL  REALPGM\n"
            ".SKIP    MEND\n"
            "MYPGM    CSECT\n"
            "         MYMAC 0,1,0\n"
            "         END\n"
        )
        res = parse_hlasm(source)
        assert res.ast is not None
        assert res.warnings == []
        calls = [
            d.target
            for d in res.ast.get_dependencies()
            if d.dep_type == DependencyType.SUBPROGRAM_CALL
        ]
        assert calls == ["REALPGM"]

    def test_parenthesized_char_expr_substring(self) -> None:
        env = _DummyEnv()
        assert evaluate("('ABC'.'DEF')(2,4)", env) == "BCDE"


class TestMacroExpander:
    """Bugs in lucille.asm.macros.expander and dialects."""

    def test_computed_ago_with_quoted_paren_dot(self) -> None:
        source = (
            "         MACRO\n"
            "         DISPATCH &P\n"
            "         AGO   (('&P' EQ ').X')+1).S1,.S2\n"
            "         MEXIT\n"
            ".S1      CALL  PGM1\n"
            "         MEXIT\n"
            ".S2      CALL  PGM2\n"
            "         MEND\n"
            "MYPGM    CSECT\n"
            "         DISPATCH ).X\n"
            "         END\n"
        )
        res = parse_hlasm(source)
        assert res.ast is not None
        assert res.warnings == []
        calls = [
            d.target
            for d in res.ast.get_dependencies()
            if d.dep_type == DependencyType.SUBPROGRAM_CALL
        ]
        assert calls == ["PGM2"]

    def test_split_sublist_with_quoted_paren(self) -> None:
        assert split_sublist("(C')',B)") == ["C')'", "B"]

    def test_substitute_subscript_with_quoted_paren(self) -> None:
        source = (
            "         MACRO\n"
            "         MYMAC\n"
            "         LCLC  &ARR(2)\n"
            "&ARR(1)  SETC  'SUBPGM'\n"
            "         CALL  &ARR(C')'-C')'+1)\n"
            "         MEND\n"
            "MYPGM    CSECT\n"
            "         MYMAC\n"
            "         END\n"
        )
        res = parse_hlasm(source)
        assert res.ast is not None
        assert res.warnings == []
        calls = [
            d.target
            for d in res.ast.get_dependencies()
            if d.dep_type == DependencyType.SUBPROGRAM_CALL
        ]
        assert calls == ["SUBPGM"]

    def test_split_operands_national_char_attribute_ref(self) -> None:
        assert split_operands("L'@BUF,SUBPGM") == ["L'@BUF", "SUBPGM"]
        source = (
            "         MACRO\n"
            "         MYMAC &LEN,&PGM\n"
            "         CALL  &PGM\n"
            "         MEND\n"
            "MYPGM    CSECT\n"
            "         MYMAC L'@BUF,SUBPGM\n"
            "         END\n"
        )
        res = parse_hlasm(source)
        assert res.ast is not None
        calls = [
            d.target
            for d in res.ast.get_dependencies()
            if d.dep_type == DependencyType.SUBPROGRAM_CALL
        ]
        assert calls == ["SUBPGM"]

    def test_macro_generated_comment_line_not_executed(self) -> None:
        source = (
            "         MACRO\n"
            "         MYMAC &CMT\n"
            "&CMT     CALL  SHOULD_NOT_CALL\n"
            "         MEND\n"
            "MYPGM    CSECT\n"
            "         MYMAC *\n"
            "         END\n"
        )
        res = parse_hlasm(source)
        assert res.ast is not None
        assert res.ast.get_dependencies() == []

    def test_aifb_and_agob_branch_in_macro(self) -> None:
        source = (
            "         MACRO\n"
            "         MYMAC &FLAG\n"
            "         AIFB  ('&FLAG' EQ 'YES').YES\n"
            "         AGOB  .NO\n"
            ".YES     CALL  YESPGM\n"
            "         MEXIT\n"
            ".NO      CALL  NOPGM\n"
            "         MEND\n"
            "MYPGM    CSECT\n"
            "         MYMAC YES\n"
            "         MYMAC NO\n"
            "         END\n"
        )
        res = parse_hlasm(source)
        assert res.ast is not None
        assert res.warnings == []
        calls = [
            d.target
            for d in res.ast.get_dependencies()
            if d.dep_type == DependencyType.SUBPROGRAM_CALL
        ]
        assert calls == ["YESPGM", "NOPGM"]

    def test_nested_macro_copy_enforces_generation_budget_with_comments(self) -> None:
        inner_body = "\n".join("         NOP" for _ in range(100))
        source = (
            "         MACRO\n"
            "         OUTER &CMT\n"
            "         LCLA  &I\n"
            "         ACTR  262144\n"
            ".LOOP    ANOP\n"
            "         MACRO\n"
            "         INNER\n"
            f"{inner_body}\n"
            "         MEND\n"
            "&CMT     DC    F'0'\n"
            "&I       SETA  &I+1\n"
            "         AIF   (&I LT 5000).LOOP\n"
            "         MEND\n"
            "MYPGM    CSECT\n"
            "         OUTER *\n"
            "         END\n"
        )
        res = parse_hlasm(source)
        assert res.ast is not None
        assert any("not expanded" in w and "limit" in w for w in res.warnings)
        outer_invs = [inv for inv in res.ast.macro_invocations if inv.name == "OUTER"]
        assert len(outer_invs) == 1
        assert outer_invs[0].expanded is False

    def test_generated_comments_do_not_consume_budget(self) -> None:
        source = (
            "         MACRO\n"
            "         CMTS &CMT\n"
            "         LCLA  &I\n"
            ".LOOP    ANOP\n"
            "&CMT     CALL  SKIPPED\n"
            "&I       SETA  &I+1\n"
            "         AIF   (&I LT 5).LOOP\n"
            "         CALL  REALPGM\n"
            "         MEND\n"
            "MYPGM    CSECT\n"
            "         CMTS  *\n"
            "         END\n"
        )
        res = parse_hlasm(source)
        assert res.ast is not None
        assert res.warnings == []
        calls = [
            d.target
            for d in res.ast.get_dependencies()
            if d.dep_type == DependencyType.SUBPROGRAM_CALL
        ]
        assert calls == ["REALPGM"]


class TestDependencyExtractorAndLexer:
    """Bugs in lucille.asm.analysis.dependency_extractor and lexer."""

    def test_call_with_omitted_entry_point_no_phantom_dep(self) -> None:
        source = "MYPGM    CSECT\n         CALL  ,PARM1,MF=(E,PARMLIST)\n         END\n"
        res = parse_hlasm(source)
        assert res.ast is not None
        assert res.ast.get_dependencies() == []

    def test_exec_cics_program_inline_char_literal(self) -> None:
        source = (
            "MYPGM    CSECT\n"
            "         EXEC  CICS LINK PROGRAM(=CL8'SUBPGM1')\n"
            "         EXEC  CICS XCTL PROGRAM(=CL(8)'SUBPGM2')\n"
            "         END\n"
        )
        res = parse_hlasm(source)
        assert res.ast is not None
        calls = [
            d.target
            for d in res.ast.get_dependencies()
            if d.dep_type == DependencyType.SUBPROGRAM_CALL
        ]
        assert calls == ["SUBPGM1", "SUBPGM2"]

    def test_displaced_inline_char_literal_not_reported_as_target(self) -> None:
        source = (
            "MYPGM    CSECT\n"
            "         EXEC  CICS LINK PROGRAM(=CL9'XSUBPGM01'+1)\n"
            "         EXEC  CICS XCTL PROGRAM(=CL9'YSUBPGM02'-1)\n"
            "         LINK  EPLOC==CL9'ZSUBPGM03'+1\n"
            "         END\n"
        )
        res = parse_hlasm(source)
        assert res.ast is not None
        calls = [
            d.target
            for d in res.ast.get_dependencies()
            if d.dep_type == DependencyType.SUBPROGRAM_CALL
        ]
        assert calls == []

    def test_non_ebcdic_inline_char_literals_rejected_and_ebcdic_kept(self) -> None:
        source = (
            "MYPGM    CSECT\n"
            "         EXEC  CICS LINK PROGRAM(=CA'PAYROLL1')\n"
            "         EXEC  CICS XCTL PROGRAM(=CAL8'PAYROLL2')\n"
            "         EXEC  CICS LOAD PROGRAM(=CU'PAYROLL3')\n"
            "         EXEC  CICS LINK PROGRAM(=CUL16'PAYROLL4')\n"
            "         LINK  EPLOC==CA'PAYROLL5'\n"
            "         LINK  EPLOC==CU'PAYROLL6'\n"
            "         EXEC  CICS LINK PROGRAM(=C'EBCPGM1')\n"
            "         EXEC  CICS XCTL PROGRAM(=CE'EBCPGM2')\n"
            "         EXEC  CICS LOAD PROGRAM(=CEL8'EBCPGM3')\n"
            "         LINK  EPLOC==CE'EBCPGM4'\n"
            "         END\n"
        )
        res = parse_hlasm(source)
        assert res.ast is not None
        calls = [
            d.target
            for d in res.ast.get_dependencies()
            if d.dep_type == DependencyType.SUBPROGRAM_CALL
        ]
        assert calls == ["EBCPGM1", "EBCPGM2", "EBCPGM3", "EBCPGM4"]

    def test_blank_line_with_col72_does_not_swallow_next_statement(self) -> None:
        blank_with_col72 = " " * 71 + "X"
        source = (
            f"MYPGM    CSECT\n{blank_with_col72}\n         CALL  SUB2\n         END\n"
        )
        tokens = tokenize_hlasm(source)
        opcodes = [t.value for t in tokens if t.type.name == "OPCODE"]
        assert "CALL" in opcodes
        res = parse_hlasm(source)
        assert res.ast is not None
        calls = [
            d.target
            for d in res.ast.get_dependencies()
            if d.dep_type == DependencyType.SUBPROGRAM_CALL
        ]
        assert calls == ["SUB2"]
