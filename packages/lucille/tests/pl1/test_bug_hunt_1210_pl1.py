"""Regression tests for PL/I bugs found in the 2026-12-10 bug hunt."""

from __future__ import annotations

from lucille.pl1 import parse_pl1


class TestPreprocessorCleanAndBranches:
    """Bugs in lucille.pl1._preprocess: comments in strings, %ELSE %IF, nested blocks."""

    def test_preprocessor_assignment_with_comment_opener_in_string(self) -> None:
        source = (
            "%DCL P CHAR;\n"
            "%P = '/*A*/';\n"
            "MAIN: PROC;\n"
            "%IF P = '/*B*/' %THEN CALL BAD;\n"
            "%ELSE CALL GOOD;\n"
            "END MAIN;\n"
        )
        res = parse_pl1(source)
        assert res.ast is not None
        assert res.ast.call_targets == ["GOOD"]

    def test_preprocessor_assignment_with_unclosed_comment_opener_in_string(
        self,
    ) -> None:
        source = (
            "%DCL S CHAR;\n"
            "%S = 'A/*B';\n"
            "MAIN: PROC;\n"
            "%IF S = 'A/*B' %THEN CALL GOOD;\n"
            "%ELSE CALL BAD;\n"
            "END MAIN;\n"
        )
        res = parse_pl1(source)
        assert res.ast is not None
        assert res.ast.call_targets == ["GOOD"]

    def test_preprocessor_else_if_chain_selects_middle_branch(self) -> None:
        source = (
            "%DCL ENV CHAR;\n"
            "%ENV = 'TEST';\n"
            "MAIN: PROC;\n"
            "%IF ENV = 'PROD' %THEN CALL PROD_PGM;\n"
            "%ELSE %IF ENV = 'TEST' %THEN CALL TEST_PGM;\n"
            "%ELSE CALL DEV_PGM;\n"
            "END MAIN;\n"
        )
        res = parse_pl1(source)
        assert res.ast is not None
        assert res.ast.call_targets == ["TEST_PGM"]

    def test_preprocessor_else_if_chain_selects_final_else(self) -> None:
        source = (
            "%DCL ENV CHAR;\n"
            "%ENV = 'DEV';\n"
            "MAIN: PROC;\n"
            "%IF ENV = 'PROD' %THEN CALL PROD_PGM;\n"
            "%ELSE %IF ENV = 'TEST' %THEN CALL TEST_PGM;\n"
            "%ELSE CALL DEV_PGM;\n"
            "END MAIN;\n"
        )
        res = parse_pl1(source)
        assert res.ast is not None
        assert res.ast.call_targets == ["DEV_PGM"]

    def test_preprocessor_untaken_else_if_do_block_is_blanked(self) -> None:
        source = (
            "%DCL ENV CHAR;\n"
            "%ENV = 'PROD';\n"
            "MAIN: PROC;\n"
            "%IF ENV = 'PROD' %THEN CALL PROD_PGM;\n"
            "%ELSE %IF ENV = 'TEST' %THEN %DO;\n"
            "  CALL TEST_PGM;\n"
            "%END;\n"
            "CALL ALWAYS;\n"
            "END MAIN;\n"
        )
        res = parse_pl1(source)
        assert res.ast is not None
        assert res.ast.call_targets == ["ALWAYS", "PROD_PGM"]

    def test_preprocessor_nested_one_statement_if_then_if(self) -> None:
        source = (
            "%DCL A CHAR;\n"
            "%DCL B CHAR;\n"
            "%A = '1';\n"
            "%B = '1';\n"
            "MAIN: PROC;\n"
            "%IF A = '1' %THEN %IF B = '1' %THEN CALL BOTH;\n"
            "END MAIN;\n"
        )
        res = parse_pl1(source)
        assert res.ast is not None
        assert res.ast.call_targets == ["BOTH"]

        source_false = source.replace("%B = '1';", "%B = '0';")
        res_false = parse_pl1(source_false)
        assert res_false.ast is not None
        assert res_false.ast.call_targets == []

    def test_preprocessor_if_then_keyword_in_string_or_comment(self) -> None:
        source = (
            "%DCL A CHAR;\n"
            "%A = '%THEN';\n"
            "MAIN: PROC;\n"
            "%IF /* %THEN */ A = '%THEN' %THEN CALL REAL_PGM;\n"
            "%ELSE CALL BAD_PGM;\n"
            "END MAIN;\n"
        )
        res = parse_pl1(source)
        assert res.ast is not None
        assert res.ast.call_targets == ["REAL_PGM"]

    def test_preprocessor_do_loop_inside_untaken_if_does_not_close_outer_if(
        self,
    ) -> None:
        source = (
            "%DCL ENV CHAR;\n"
            "%ENV = 'PROD';\n"
            "MAIN: PROC;\n"
            "%IF ENV = 'DEV' %THEN %DO;\n"
            "  %DO I = 1 %TO 3;\n"
            "    CALL DEV1;\n"
            "  %END;\n"
            "  CALL DEV2;\n"
            "%END;\n"
            "CALL AFTER;\n"
            "END MAIN;\n"
        )
        res = parse_pl1(source)
        assert res.ast is not None
        assert res.ast.call_targets == ["AFTER"]

    def test_preprocessor_proc_inside_untaken_if_does_not_close_outer_if(self) -> None:
        source = (
            "%DCL ENV CHAR;\n"
            "%ENV = 'PROD';\n"
            "MAIN: PROC;\n"
            "%IF ENV = 'DEV' %THEN %DO;\n"
            "  %HELPER: PROC;\n"
            "    RETURN('1');\n"
            "  %END HELPER;\n"
            "  CALL DEV_ONLY;\n"
            "%END;\n"
            "CALL AFTER;\n"
            "END MAIN;\n"
        )
        res = parse_pl1(source)
        assert res.ast is not None
        assert res.ast.call_targets == ["AFTER"]

    def test_preprocessor_select_inside_untaken_if_does_not_close_outer_if(
        self,
    ) -> None:
        source = (
            "%DCL ENV CHAR;\n"
            "%ENV = 'PROD';\n"
            "MAIN: PROC;\n"
            "%IF ENV = 'DEV' %THEN %DO;\n"
            "  %SELECT;\n"
            "    %OTHERWISE CALL DEV1;\n"
            "  %END;\n"
            "  CALL DEV2;\n"
            "%END;\n"
            "CALL AFTER;\n"
            "END MAIN;\n"
        )
        res = parse_pl1(source)
        assert res.ast is not None
        assert res.ast.call_targets == ["AFTER"]

    def test_preprocessor_factored_dcl(self) -> None:
        source = (
            "%DCL (A, B) CHAR;\n"
            "%A = '1';\n"
            "%B = 'REALSUB';\n"
            "MAIN: PROC;\n"
            "%IF A = '1' %THEN CALL B;\n"
            "END MAIN;\n"
        )
        res = parse_pl1(source)
        assert res.ast is not None
        assert res.ast.call_targets == ["REALSUB"]

    def test_preprocessor_if_then_end_does_not_crash(self) -> None:
        source = (
            "%DCL A CHAR;\n"
            "%A = '1';\n"
            "MAIN: PROC;\n"
            "%IF A = '1' %THEN %END;\n"
            "%IF A = '0' %THEN %END;\n"
            "CALL AFTER;\n"
            "END MAIN;\n"
        )
        res = parse_pl1(source)
        assert res.success
        assert res.ast is not None
        assert res.ast.call_targets == ["AFTER"]

    def test_preprocessor_many_leading_comments_do_not_recurse(self) -> None:
        comments = "/* c */" * 1500
        source = (
            "%DCL A CHAR;\n"
            "%A = '1';\n"
            "MAIN: PROC;\n"
            f"{comments} %IF A = '1' %THEN CALL AFTER;\n"
            "END MAIN;\n"
        )
        res = parse_pl1(source)
        assert res.success
        assert res.ast is not None
        assert res.ast.call_targets == ["AFTER"]

    def test_preprocessor_labelled_group_preserves_owning_if_for_else(self) -> None:
        source_empty = (
            "%DCL A CHAR;\n"
            "%A = '1';\n"
            "MAIN: PROC;\n"
            "%IF A='1' %THEN %L: DO; %END; %ELSE CALL BAD;\n"
            "END MAIN;\n"
        )
        res_empty = parse_pl1(source_empty)
        assert res_empty.ast is not None
        assert res_empty.ast.call_targets == []

        source_taken = (
            "%DCL A CHAR;\n"
            "%A = '1';\n"
            "MAIN: PROC;\n"
            "%IF A='1' %THEN %L: DO; CALL GOOD; %END; %ELSE CALL BAD;\n"
            "END MAIN;\n"
        )
        res_taken = parse_pl1(source_taken)
        assert res_taken.ast is not None
        assert res_taken.ast.call_targets == ["GOOD"]

        source_else = (
            "%DCL A CHAR;\n"
            "%A = '0';\n"
            "MAIN: PROC;\n"
            "%IF A='1' %THEN %L: DO; CALL SKIP; %END; %ELSE CALL GOOD;\n"
            "END MAIN;\n"
        )
        res_else = parse_pl1(source_else)
        assert res_else.ast is not None
        assert res_else.ast.call_targets == ["GOOD"]

        source_select = (
            "%DCL A CHAR;\n"
            "%A = '1';\n"
            "MAIN: PROC;\n"
            "%IF A='1' %THEN %SELECT; %END; %ELSE CALL BAD;\n"
            "END MAIN;\n"
        )
        res_select = parse_pl1(source_select)
        assert res_select.ast is not None
        assert res_select.ast.call_targets == []


class TestFunctionReferenceNestingAndFiltering:
    """Bugs in lucille.pl1.parser: checkpointing and phantom function references."""

    def test_function_ref_in_else_gets_else_nesting(self) -> None:
        source = (
            "MAIN: PROC;\n"
            "  DCL F ENTRY RETURNS(FIXED);\n"
            "  IF A THEN\n"
            "    X = 1;\n"
            "  ELSE\n"
            "    Y = F(1);\n"
            "END MAIN;\n"
        )
        res = parse_pl1(source)
        assert res.ast is not None
        assert len(res.ast.calls) == 1
        call = res.ast.calls[0]
        assert call.target == "F"
        assert call.statement_type == "FUNCTION"
        assert [(n.type, n.condition) for n in call.nesting] == [("ELSE", "NOT (A)")]

    def test_function_ref_in_second_when_and_otherwise_gets_correct_nesting(
        self,
    ) -> None:
        source = (
            "MAIN: PROC;\n"
            "  DCL F ENTRY RETURNS(FIXED);\n"
            "  SELECT (X);\n"
            "    WHEN (1) Y = 1;\n"
            "    WHEN (2) Y = F(2);\n"
            "    OTHERWISE Y = F(3);\n"
            "  END;\n"
            "END MAIN;\n"
        )
        res = parse_pl1(source)
        assert res.ast is not None
        assert len(res.ast.calls) == 2
        assert [(n.type, n.condition) for n in res.ast.calls[0].nesting] == [
            ("SELECT", "( X )"),
            ("WHEN", "( 2 )"),
        ]
        assert [(n.type, n.condition) for n in res.ast.calls[1].nesting] == [
            ("SELECT", "( X )"),
            ("OTHERWISE", ""),
        ]

    def test_include_member_and_library_not_reported_as_function_call(self) -> None:
        source = (
            "MAIN: PROC;\n"
            "  DCL SYSLIB ENTRY;\n"
            "  DCL MYINC ENTRY RETURNS(FIXED);\n"
            "  %INCLUDE SYSLIB(MEM);\n"
            "  %INCLUDE MYINC;\n"
            "END MAIN;\n"
        )
        res = parse_pl1(source)
        assert res.ast is not None
        assert res.ast.calls == []
        assert [inc.member_name for inc in res.ast.includes] == ["MEM", "MYINC"]

    def test_multi_entry_fetch_not_reported_as_function_call(self) -> None:
        source = (
            "MAIN: PROC;\n  DCL B ENTRY RETURNS(FIXED);\n  FETCH A, B;\nEND MAIN;\n"
        )
        res = parse_pl1(source)
        assert res.ast is not None
        assert res.ast.calls == []
        assert [f.target for f in res.ast.fetches] == ["A", "B"]

    def test_end_label_not_reported_as_function_call(self) -> None:
        source = (
            "MAIN: PROC;\n"
            "  DCL LBL ENTRY RETURNS(FIXED);\n"
            "  LBL: DO;\n"
            "    X = 1;\n"
            "  END LBL;\n"
            "END MAIN;\n"
        )
        res = parse_pl1(source)
        assert res.ast is not None
        assert res.ast.calls == []

    def test_qualified_rhs_name_not_reported_as_function_call(self) -> None:
        source = (
            "MAIN: PROC;\n"
            "  DCL FOO ENTRY RETURNS(FIXED);\n"
            "  X = FOO.BAR;\n"
            "  Y = FOO->BAZ;\n"
            "END MAIN;\n"
        )
        res = parse_pl1(source)
        assert res.ast is not None
        assert res.ast.calls == []

    def test_package_exports_not_reported_as_function_call(self) -> None:
        source = (
            "DCL FOO ENTRY RETURNS(FIXED);\n"
            "MYPKG: PACKAGE EXPORTS(FOO);\n"
            "  M: PROC;\n"
            "    X = 1;\n"
            "  END M;\n"
            "END MYPKG;\n"
        )
        res = parse_pl1(source)
        assert res.ast is not None
        assert res.ast.calls == []

    def test_entry_variable_assignment_not_reported_as_function_call(self) -> None:
        source = (
            "MAIN: PROC;\n"
            "  DCL FOO ENTRY RETURNS(FIXED);\n"
            "  DCL FN ENTRY VARIABLE;\n"
            "  FN = FOO;\n"
            "  CALL FN;\n"
            "END MAIN;\n"
        )
        res = parse_pl1(source)
        assert res.ast is not None
        assert [c for c in res.ast.calls if c.statement_type == "FUNCTION"] == []
        assert res.ast.call_targets == ["FOO"]

    def test_undeclared_param_and_based_data_lhs_keep_function_reference(self) -> None:
        source_param = (
            "MAIN: PROC(X);\n  DCL F ENTRY RETURNS(FIXED);\n  X = F;\nEND MAIN;\n"
        )
        res_param = parse_pl1(source_param)
        assert res_param.ast is not None
        assert [(c.target, c.statement_type) for c in res_param.ast.calls] == [
            ("F", "FUNCTION")
        ]

        source_based = (
            "MAIN: PROC;\n"
            "  DCL X FIXED BIN(31) BASED(P);\n"
            "  DCL F ENTRY RETURNS(FIXED);\n"
            "  X = F;\n"
            "END MAIN;\n"
        )
        res_based = parse_pl1(source_based)
        assert res_based.ast is not None
        assert [(c.target, c.statement_type) for c in res_based.ast.calls] == [
            ("F", "FUNCTION")
        ]

        source_entry_param = (
            "MAIN: PROC(FN);\n"
            "  DCL FN ENTRY;\n"
            "  DCL F ENTRY RETURNS(FIXED);\n"
            "  FN = F;\n"
            "END MAIN;\n"
        )
        res_entry = parse_pl1(source_entry_param)
        assert res_entry.ast is not None
        assert [c for c in res_entry.ast.calls if c.statement_type == "FUNCTION"] == []

    def test_qualified_destination_lhs_keeps_function_reference(self) -> None:
        source = (
            "MAIN: PROC;\n"
            "  DCL FN ENTRY VARIABLE;\n"
            "  DCL 1 S, 2 FN FIXED;\n"
            "  DCL F ENTRY RETURNS(FIXED);\n"
            "  S.FN = F;\n"
            "  P->FN = F;\n"
            "END MAIN;\n"
        )
        res = parse_pl1(source)
        assert res.ast is not None
        assert [(c.target, c.statement_type) for c in res.ast.calls] == [
            ("F", "FUNCTION"),
            ("F", "FUNCTION"),
        ]

    def test_multi_entry_release_not_reported_as_function_call(self) -> None:
        source = (
            "MAIN: PROC;\n  DCL B ENTRY RETURNS(FIXED);\n  RELEASE A, B;\nEND MAIN;\n"
        )
        res = parse_pl1(source)
        assert res.ast is not None
        assert res.ast.calls == []

    def test_preprocessor_proc_with_select_is_skipped_completely(self) -> None:
        source = (
            "%MYFN: PROC;\n"
            "  %SELECT;\n"
            "    %OTHERWISE;\n"
            "  %END;\n"
            "  CALL FAKE_IN_PP;\n"
            "%END MYFN;\n"
            "MAIN: PROC;\n"
            "  CALL REAL_PGM;\n"
            "END MAIN;\n"
        )
        res = parse_pl1(source)
        assert res.ast is not None
        assert res.ast.call_targets == ["REAL_PGM"]


class TestStringLiteralSuffixRendering:
    """Bugs in lucille.pl1.lexer / _utils._literal_suffix."""

    def test_space_after_string_containing_double_quote_not_glued_as_suffix(
        self,
    ) -> None:
        source = "MAIN: PROC;\n  CALL SUB('a\"b' X);\nEND MAIN;\n"
        res = parse_pl1(source)
        assert res.ast is not None
        assert res.ast.calls[0].arguments == ["'a\"b' X"]

    def test_multiline_bit_string_keeps_suffix(self) -> None:
        source = "MAIN: PROC;\n  CALL SUB('0101\n1010'B);\nEND MAIN;\n"
        res = parse_pl1(source)
        assert res.ast is not None
        assert res.ast.calls[0].arguments == ["'0101\n1010'B"]
