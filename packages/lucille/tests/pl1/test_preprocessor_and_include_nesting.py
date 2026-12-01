"""Tests for PL/I %IF/%THEN/%ELSE preprocessor handling and %INCLUDE nesting."""

from __future__ import annotations

from lucille.pl1 import PL1Parser


class TestPreprocessorConditionalDirectives:
    """%IF ... %THEN <stmt>; / %ELSE <stmt>; must not swallow controlled statements."""

    def test_percent_if_then_else_preserves_calls(self) -> None:
        source = """\
MAIN: PROC OPTIONS(MAIN);
  %IF DEBUG = 1 %THEN CALL LOG_IT;
  %ELSE CALL PROD_IT;
END MAIN;
"""
        program = PL1Parser().parse(source).ast
        assert program is not None
        targets = [c.target for c in program.calls]
        assert targets == ["LOG_IT", "PROD_IT"]

    def test_percent_if_then_preserves_fetch_and_dcl(self) -> None:
        source = """\
MAIN: PROC OPTIONS(MAIN);
  %IF USE_DYN = 1 %THEN DCL DYNMOD ENTRY EXTERNAL;
  %IF USE_DYN = 1 %THEN FETCH DYNMOD;
  %IF USE_DYN = 1 %THEN CALL DYNMOD;
END MAIN;
"""
        program = PL1Parser().parse(source).ast
        assert program is not None
        assert [f.target for f in program.fetches] == ["DYNMOD"]
        assert [c.target for c in program.calls] == ["DYNMOD"]

    def test_percent_if_then_do_end_block_preserves_statements(self) -> None:
        source = """\
MAIN: PROC OPTIONS(MAIN);
  %IF MODE = 'A' %THEN %DO;
    CALL SUB_A1;
    FETCH MOD_A;
  %END;
  %ELSE %DO;
    CALL SUB_B1;
  %END;
END MAIN;
"""
        program = PL1Parser().parse(source).ast
        assert program is not None
        assert [c.target for c in program.calls] == ["SUB_A1", "SUB_B1"]
        assert [f.target for f in program.fetches] == ["MOD_A"]

    def test_percent_if_then_include_still_recorded(self) -> None:
        source = """\
MAIN: PROC OPTIONS(MAIN);
  %IF HAS_INC %THEN %INCLUDE MYHDR;
  CALL AFTER_INC;
END MAIN;
"""
        program = PL1Parser().parse(source).ast
        assert program is not None
        assert [inc.member_name for inc in program.includes] == ["MYHDR"]
        assert [c.target for c in program.calls] == ["AFTER_INC"]


class TestIncludeDoesNotCloseEnclosingIfElse:
    """%INCLUDE trailing ';' must be consumed and not close an enclosing IF/ELSE."""

    def test_include_inside_if_then_keeps_if_nesting(self) -> None:
        source = """\
MAIN: PROC OPTIONS(MAIN);
  IF X > 0 THEN
    %INCLUDE MYINC;
    CALL FOO;
  CALL OUTSIDE;
END MAIN;
"""
        program = PL1Parser().parse(source).ast
        assert program is not None
        assert [inc.member_name for inc in program.includes] == ["MYINC"]
        by_target = {c.target: c for c in program.calls}
        assert [ctx.type for ctx in by_target["FOO"].nesting] == ["IF"]
        assert [ctx.type for ctx in by_target["OUTSIDE"].nesting] == []

    def test_include_inside_else_keeps_else_nesting(self) -> None:
        source = """\
MAIN: PROC OPTIONS(MAIN);
  IF X > 0 THEN
    CALL THEN_SUB;
  ELSE
    %INCLUDE ELSEINC;
    CALL ELSE_SUB;
  CALL AFTER_IF;
END MAIN;
"""
        program = PL1Parser().parse(source).ast
        assert program is not None
        assert [inc.member_name for inc in program.includes] == ["ELSEINC"]
        by_target = {c.target: c for c in program.calls}
        assert [ctx.type for ctx in by_target["THEN_SUB"].nesting] == ["IF"]
        assert [ctx.type for ctx in by_target["ELSE_SUB"].nesting] == ["ELSE"]
        assert [ctx.type for ctx in by_target["AFTER_IF"].nesting] == []
