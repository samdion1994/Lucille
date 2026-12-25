"""Regression tests for PL/I bug hunt fixes (2026-12-23)."""

from __future__ import annotations

from lucille.pl1 import parse_pl1


class TestPreprocessorFixes:
    def test_bit_suffix_and_float_exponent_not_clobbered(self) -> None:
        src = (
            "MAIN: PROC OPTIONS(MAIN);\n"
            "  %DCL B CHAR;\n"
            "  %DCL E FIXED;\n"
            "  %DCL D FIXED;\n"
            "  %B = 'OOOPS';\n"
            "  %E = 99;\n"
            "  %D = 88;\n"
            "  IF X = '1'B & Z = '0F'BX & W = '10'B4 & Y = 1.5E-3 & Q = 2.5D+2 & R = 1E5 THEN CALL SUB1;\n"
            "END MAIN;\n"
        )
        res = parse_pl1(src)
        assert res.success and res.ast is not None
        cond = res.ast.calls[0].nesting[0].condition
        assert "OOOPS" not in cond
        assert "1.599" not in cond
        assert "2.588" not in cond
        assert "199" not in cond
        assert "'1'B" in cond
        assert "1.5E-3" in cond

    def test_unfactored_multi_dcl_declares_all_variables(self) -> None:
        src = (
            "MAIN: PROC OPTIONS(MAIN);\n"
            "  %DCL A CHAR, B CHAR, (C, D) FIXED;\n"
            "  %A = 'SUB1';\n"
            "  %B = 'SUB2';\n"
            "  %C = 1;\n"
            "  %D = 2;\n"
            "  %IF C = 1 %THEN CALL A;\n"
            "  %IF D = 2 %THEN CALL B;\n"
            "END MAIN;\n"
        )
        res = parse_pl1(src)
        assert res.success and res.ast is not None
        assert [c.target for c in res.ast.calls] == ["SUB1", "SUB2"]

    def test_unfactored_multi_dcl_with_parenthesized_attributes(self) -> None:
        src = (
            "MAIN: PROC OPTIONS(MAIN);\n"
            "  %DCL A CHAR(10), B FIXED(5,0), C CHAR;\n"
            "  %A = 'ONE';\n"
            "  %B = 7;\n"
            "  %C = 'TWO';\n"
            "  %IF B = 7 %THEN %DO;\n"
            "    CALL A;\n"
            "    CALL C;\n"
            "  %END;\n"
            "END MAIN;\n"
        )
        res = parse_pl1(src)
        assert res.success and res.ast is not None
        assert [c.target for c in res.ast.calls] == ["ONE", "TWO"]

    def test_double_quoted_string_in_assign_and_if_condition(self) -> None:
        src = (
            "MAIN: PROC OPTIONS(MAIN);\n"
            "  %DCL TGT CHAR, MODE CHAR;\n"
            '  %TGT = "REALTGT";\n'
            '  %MODE = "A""B";\n'
            '  %IF MODE = "A""B" %THEN CALL TGT;\n'
            "  %ELSE CALL DEAD;\n"
            "END MAIN;\n"
        )
        res = parse_pl1(src)
        assert res.success and res.ast is not None
        assert [c.target for c in res.ast.calls] == ["REALTGT"]


class TestDeclareAndCallResolutionFixes:
    def test_factored_external_aliases_preserved(self) -> None:
        src = (
            "MAIN: PROC OPTIONS(MAIN);\n"
            "  DCL (A EXT('REAL_A'), B EXT('REAL_B')) ENTRY;\n"
            "  CALL A;\n"
            "  CALL B;\n"
            "END MAIN;\n"
        )
        res = parse_pl1(src)
        assert res.success and res.ast is not None
        assert {"A", "REAL_A", "B", "REAL_B"} <= set(res.ast.dependencies)

    def test_structure_field_shadows_outer_entry_returns(self) -> None:
        src = (
            "OUTER: PROC;\n"
            "  DCL FOO ENTRY RETURNS(FIXED);\n"
            "  DCL BAR ENTRY RETURNS(FIXED);\n"
            "  INNER: PROC;\n"
            "    DCL 1 REC, 2 FOO FIXED BIN(31), 2 (BAR, BAZ) CHAR(4);\n"
            "    X = FOO;\n"
            "    Y = BAR;\n"
            "  END INNER;\n"
            "END OUTER;\n"
        )
        res = parse_pl1(src)
        assert res.success and res.ast is not None
        assert res.ast.dependencies == []

    def test_entry_variable_candidate_resolves_external_alias(self) -> None:
        src = (
            "MAIN: PROC OPTIONS(MAIN);\n"
            "  DCL ALIAS_FN ENTRY EXTERNAL('REAL_FN');\n"
            "  DCL ASSIGN_FN ENTRY EXT('REAL_ASSIGN');\n"
            "  DCL FP ENTRY VARIABLE INIT(ALIAS_FN);\n"
            "  FP = ASSIGN_FN;\n"
            "  CALL FP(X);\n"
            "END MAIN;\n"
        )
        res = parse_pl1(src)
        assert res.success and res.ast is not None
        assert "REAL_FN" in res.ast.dependencies
        assert "REAL_ASSIGN" in res.ast.dependencies
        assert "FP" not in res.ast.dependencies

    def test_generic_function_reference_expanded(self) -> None:
        src = (
            "MAIN: PROC OPTIONS(MAIN);\n"
            "  DCL G GENERIC (G1 WHEN (FIXED), G2 OTHERWISE);\n"
            "  DCL G1 ENTRY RETURNS(FIXED);\n"
            "  DCL G2 ENTRY RETURNS(FIXED);\n"
            "  X = G(1);\n"
            "END MAIN;\n"
        )
        res = parse_pl1(src)
        assert res.success and res.ast is not None
        assert set(res.ast.dependencies) == {"G1", "G2"}
        assert all(c.statement_type == "FUNCTION" for c in res.ast.calls)
        assert all(c.generic_name == "G" for c in res.ast.calls)

    def test_generic_shadowed_by_inner_array_not_expanded(self) -> None:
        src = (
            "OUTER: PROC;\n"
            "  DCL G GENERIC (G1 WHEN (FIXED), G2 OTHERWISE);\n"
            "  INNER: PROC;\n"
            "    DCL G(10) FIXED;\n"
            "    X = G(1);\n"
            "  END INNER;\n"
            "END OUTER;\n"
        )
        res = parse_pl1(src)
        assert res.success and res.ast is not None
        assert res.ast.dependencies == []

    def test_secondary_entry_returns_clause_does_not_trigger_phantom_call(self) -> None:
        src = (
            "MAIN: PROC OPTIONS(MAIN);\n"
            "  DCL FIXED ENTRY RETURNS(CHAR(1));\n"
            "  ALT: ENTRY(X) RETURNS(FIXED) OPTIONS(REENTRANT);\n"
            "  CALL SUB1;\n"
            "END MAIN;\n"
        )
        res = parse_pl1(src)
        assert res.success and res.ast is not None
        assert res.ast.dependencies == ["SUB1"]
        assert [e.name for e in res.ast.entry_points] == ["ALT"]

    def test_subscripted_qualified_entry_variable_is_dynamic(self) -> None:
        src = (
            "MAIN: PROC OPTIONS(MAIN);\n"
            "  DCL 1 ARR(5), 2 FN ENTRY VARIABLE;\n"
            "  CALL ARR(1).FN(X);\n"
            "  CALL PTRS(2)->TBL(3).HANDLER(Y, Z);\n"
            "END MAIN;\n"
        )
        res = parse_pl1(src)
        assert res.success and res.ast is not None
        assert res.ast.dependencies == []
        assert len(res.ast.calls) == 2
        assert all(c.is_entry_variable and c.is_dynamic for c in res.ast.calls)
        assert res.ast.calls[0].target == "ARR.FN"
        assert res.ast.calls[0].arguments == ["X"]
        assert res.ast.calls[1].target == "PTRS->TBL.HANDLER"
        assert res.ast.calls[1].arguments == ["Y", "Z"]
