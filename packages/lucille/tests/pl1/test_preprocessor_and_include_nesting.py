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


class TestRuntimeIfAcrossPreprocessorAlternatives:
    """Runtime IF/ELSE state is preserved across %IF/%THEN/%ELSE branches."""

    def test_runtime_if_else_with_percent_if_else_alternatives(self) -> None:
        source = """\
MAIN: PROC OPTIONS(MAIN);
  IF X THEN
    %IF DEBUG %THEN CALL A;
    %ELSE CALL B;
  ELSE CALL C;
  CALL AFTER;
END MAIN;
"""
        program = PL1Parser().parse(source).ast
        assert program is not None
        by_target = {c.target: c for c in program.calls}
        assert [(ctx.type, ctx.condition) for ctx in by_target["A"].nesting] == [
            ("IF", "X")
        ]
        assert [(ctx.type, ctx.condition) for ctx in by_target["B"].nesting] == [
            ("IF", "X")
        ]
        assert [(ctx.type, ctx.condition) for ctx in by_target["C"].nesting] == [
            ("ELSE", "NOT (X)")
        ]
        assert by_target["AFTER"].nesting == []

    def test_sequential_statement_still_closes_single_statement_if(self) -> None:
        source = """\
MAIN: PROC OPTIONS(MAIN);
  IF X THEN
    %IF DEBUG %THEN CALL A;
    %ELSE CALL B;
  CALL AFTER;
END MAIN;
"""
        program = PL1Parser().parse(source).ast
        assert program is not None
        by_target = {c.target: c for c in program.calls}
        assert [(ctx.type, ctx.condition) for ctx in by_target["A"].nesting] == [
            ("IF", "X")
        ]
        assert [(ctx.type, ctx.condition) for ctx in by_target["B"].nesting] == [
            ("IF", "X")
        ]
        assert by_target["AFTER"].nesting == []

    def test_runtime_if_else_with_percent_do_end_alternatives(self) -> None:
        source = """\
MAIN: PROC OPTIONS(MAIN);
  IF X THEN
    %IF DEBUG %THEN %DO;
      CALL A;
    %END;
    %ELSE %DO;
      CALL B;
    %END;
  ELSE CALL C;
END MAIN;
"""
        program = PL1Parser().parse(source).ast
        assert program is not None
        by_target = {c.target: c for c in program.calls}
        assert [(ctx.type, ctx.condition) for ctx in by_target["A"].nesting] == [
            ("IF", "X")
        ]
        assert [(ctx.type, ctx.condition) for ctx in by_target["B"].nesting] == [
            ("IF", "X")
        ]
        assert [(ctx.type, ctx.condition) for ctx in by_target["C"].nesting] == [
            ("ELSE", "NOT (X)")
        ]

    def test_runtime_if_else_with_chained_percent_else_if(self) -> None:
        source = """\
MAIN: PROC OPTIONS(MAIN);
  IF X THEN
    %IF MODE = 1 %THEN CALL A;
    %ELSE %IF MODE = 2 %THEN CALL B;
    %ELSE CALL C;
  ELSE CALL D;
END MAIN;
"""
        program = PL1Parser().parse(source).ast
        assert program is not None
        by_target = {c.target: c for c in program.calls}
        for name in ("A", "B", "C"):
            assert [(ctx.type, ctx.condition) for ctx in by_target[name].nesting] == [
                ("IF", "X")
            ]
        assert [(ctx.type, ctx.condition) for ctx in by_target["D"].nesting] == [
            ("ELSE", "NOT (X)")
        ]

    def test_runtime_else_with_percent_if_else_alternatives(self) -> None:
        source = """\
MAIN: PROC OPTIONS(MAIN);
  IF X THEN
    CALL A;
  ELSE
    %IF DEBUG %THEN CALL B;
    %ELSE CALL C;
  CALL AFTER;
END MAIN;
"""
        program = PL1Parser().parse(source).ast
        assert program is not None
        by_target = {c.target: c for c in program.calls}
        assert [(ctx.type, ctx.condition) for ctx in by_target["A"].nesting] == [
            ("IF", "X")
        ]
        assert [(ctx.type, ctx.condition) for ctx in by_target["B"].nesting] == [
            ("ELSE", "NOT (X)")
        ]
        assert [(ctx.type, ctx.condition) for ctx in by_target["C"].nesting] == [
            ("ELSE", "NOT (X)")
        ]
        assert by_target["AFTER"].nesting == []

    def test_completed_then_unit_does_not_leak_into_pp_else_without_runtime_else(
        self,
    ) -> None:
        source = """
        PROG: PROC OPTIONS(MAIN);
          IF X THEN CALL A;
          %IF DEBUG %THEN ELSE CALL B;
          %ELSE CALL C;
        END PROG;
        """
        program = PL1Parser().parse(source).ast
        assert program is not None
        by_target = {c.target: c for c in program.calls}
        assert [(ctx.type, ctx.condition) for ctx in by_target["A"].nesting] == [
            ("IF", "X")
        ]
        assert [(ctx.type, ctx.condition) for ctx in by_target["B"].nesting] == [
            ("ELSE", "NOT (X)")
        ]
        assert by_target["C"].nesting == []

    def test_completed_then_unit_preserved_for_runtime_else_in_pp_else(self) -> None:
        source = """
        PROG: PROC OPTIONS(MAIN);
          IF X THEN CALL A;
          %IF DEBUG %THEN CALL B;
          %ELSE ELSE CALL C;
        END PROG;
        """
        program = PL1Parser().parse(source).ast
        assert program is not None
        by_target = {c.target: c for c in program.calls}
        assert [(ctx.type, ctx.condition) for ctx in by_target["A"].nesting] == [
            ("IF", "X")
        ]
        assert by_target["B"].nesting == []
        assert [(ctx.type, ctx.condition) for ctx in by_target["C"].nesting] == [
            ("ELSE", "NOT (X)")
        ]
