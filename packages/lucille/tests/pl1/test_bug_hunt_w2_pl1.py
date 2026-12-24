"""Regression tests for Wave-2 bug-hunt fixes in lucille.pl1."""

from __future__ import annotations

import pytest

from lucille.pl1 import parse_pl1, tokenize_pl1
from lucille.pl1.parsers.statements.declare_scanner import scan_entry_declarations


class TestPreprocessorFixes:
    """Preprocessor fixes (bugs 2-7)."""

    def test_pp_proc_select_when_do_and_otherwise_do(self) -> None:
        src = (
            "MAIN: PROC OPTIONS(MAIN);\n"
            "  %MYMAC: PROC(X) RETURNS(CHAR);\n"
            "    SELECT (X);\n"
            "      WHEN ('A') DO;\n"
            "        CALL PHANTOM1;\n"
            "      END;\n"
            "      WHEN (SUBSTR(X, 1, 1) = 'B') DO;\n"
            "        CALL PHANTOM_NESTED;\n"
            "      END;\n"
            "      OTHERWISE DO;\n"
            "        CALL PHANTOM2;\n"
            "      END;\n"
            "    END;\n"
            "    CALL PHANTOM3;\n"
            "    RETURN('OK');\n"
            "  %END MYMAC;\n"
            "  CALL REALSUB;\n"
            "END MAIN;\n"
        )
        res = parse_pl1(src)
        assert res.success and res.ast is not None
        assert [c.target for c in res.ast.calls] == ["REALSUB"]

    def test_pp_comment_between_percent_and_if_then_else(self) -> None:
        src = (
            "MAIN: PROC OPTIONS(MAIN);\n"
            "  %DCL FLAG CHAR;\n"
            "  %FLAG = 'NO';\n"
            "  % /* c1 */ IF FLAG = 'YES' % /* c2 */ THEN CALL DEAD1;\n"
            "  %IF FLAG = 'YES' % /* c3 */ THEN CALL DEAD2;\n"
            "  %IF FLAG = 'NO' %THEN CALL ALIVE1;\n"
            "  % /* c4 */ ELSE CALL DEAD3;\n"
            "  % /* c5 */ IF FLAG = 'YES' % /* c6 */ THEN CALL DEAD4;\n"
            "  % /* c7 */ ELSE % /* c8 */ IF FLAG = 'NO' % /* c9 */ THEN CALL ALIVE2;\n"
            "  % /* c10 */ ELSE CALL DEAD5;\n"
            "END MAIN;\n"
        )
        res = parse_pl1(src)
        assert res.success and res.ast is not None
        assert [c.target for c in res.ast.calls] == ["ALIVE1", "ALIVE2"]

    @pytest.mark.parametrize(
        ("a", "b", "expected"),
        [
            (1, 1, ["S1"]),
            (1, 0, ["S2"]),
            (0, 1, ["S3"]),
            (0, 0, ["S3"]),
        ],
    )
    def test_pp_nested_if_else_else_all_combinations(
        self, a: int, b: int, expected: list[str]
    ) -> None:
        src = (
            "MAIN: PROC OPTIONS(MAIN);\n"
            "  %DCL A FIXED, B FIXED;\n"
            f"  %A = {a};\n"
            f"  %B = {b};\n"
            "  %IF A = 1 %THEN\n"
            "    %IF B = 1 %THEN CALL S1;\n"
            "    %ELSE CALL S2;\n"
            "  %ELSE CALL S3;\n"
            "END MAIN;\n"
        )
        res = parse_pl1(src)
        assert res.success and res.ast is not None
        assert [c.target for c in res.ast.calls] == expected

    @pytest.mark.parametrize(
        ("a", "b", "expected"),
        [
            (1, 1, ["S1"]),
            (1, 0, ["S2"]),
            (0, 1, ["S3"]),
        ],
    )
    def test_pp_nested_if_with_inner_do_and_outer_else(
        self, a: int, b: int, expected: list[str]
    ) -> None:
        src = (
            "MAIN: PROC OPTIONS(MAIN);\n"
            "  %DCL A FIXED, B FIXED;\n"
            f"  %A = {a};\n"
            f"  %B = {b};\n"
            "  %IF A = 1 %THEN\n"
            "    %IF B = 1 %THEN %DO;\n"
            "      CALL S1;\n"
            "    %END;\n"
            "    %ELSE CALL S2;\n"
            "  %ELSE CALL S3;\n"
            "END MAIN;\n"
        )
        res = parse_pl1(src)
        assert res.success and res.ast is not None
        assert [c.target for c in res.ast.calls] == expected

    def test_pp_unknown_if_single_stmt_substitutes_variables(self) -> None:
        src = (
            "MAIN: PROC OPTIONS(MAIN);\n"
            "  %DCL TGT CHAR;\n"
            "  %TGT = 'REALSUB';\n"
            "  %IF UNKNOWN = 'Y' %THEN CALL TGT;\n"
            "  %ELSE CALL TGT;\n"
            "END MAIN;\n"
        )
        res = parse_pl1(src)
        assert res.success and res.ast is not None
        assert [c.target for c in res.ast.calls] == ["REALSUB", "REALSUB"]

    def test_pp_end_label_multiple_closure_and_following_else(self) -> None:
        src = (
            "MAIN: PROC OPTIONS(MAIN);\n"
            "  %DCL FLAG CHAR;\n"
            "  %FLAG = 'YES';\n"
            "  %IF FLAG = 'NO' %THEN %OUTER: DO;\n"
            "    %INNER: DO;\n"
            "      CALL DEAD;\n"
            "    %END OUTER;\n"
            "  %ELSE CALL FROM_ELSE;\n"
            "  CALL ALIVE;\n"
            "END MAIN;\n"
        )
        res = parse_pl1(src)
        assert res.success and res.ast is not None
        assert [c.target for c in res.ast.calls] == ["FROM_ELSE", "ALIVE"]

    def test_tilde_not_operators_in_preprocessor_and_conditions(self) -> None:
        src = (
            "MAIN: PROC OPTIONS(MAIN);\n"
            "  %DCL FLAG CHAR;\n"
            "  %FLAG = 'NO';\n"
            "  %IF FLAG ~= 'NO' %THEN CALL DEAD;\n"
            "  %ELSE IF A ~= B THEN CALL ALIVE1;\n"
            "  IF X ~< Y & Z ~> W THEN CALL ALIVE2;\n"
            "END MAIN;\n"
        )
        res = parse_pl1(src)
        assert res.success and res.ast is not None
        assert [c.target for c in res.ast.calls] == ["ALIVE1", "ALIVE2"]
        assert res.ast.calls[0].nesting[0].condition == "A ~= B"
        assert res.ast.calls[1].nesting[0].condition == "X ~< Y & Z ~> W"


class TestDeclarationAndScopingFixes:
    """DECLARE scanning, GENERIC, shadowing, and entry-variable fixes (bugs 1, 8-14)."""

    def test_colon_in_exec_sql_host_vars_and_dcl_bounds(self) -> None:
        src = (
            "MAIN: PROC OPTIONS(MAIN);\n"
            "  DCL A(1:DO) FIXED;\n"
            "  DCL B(LOW:DO) FIXED;\n"
            "  DCL DO ENTRY;\n"
            "  IF X = 1 THEN DO;\n"
            "    EXEC SQL SELECT COL INTO :END FROM TBL;\n"
            "    EXEC SQL SELECT COL INTO :CALL FROM TBL;\n"
            "    (NOFIXEDOVERFLOW): CALL INSIDE_DO;\n"
            "  END;\n"
            "  L1: L2: CALL AFTER_IF;\n"
            "END MAIN;\n"
        )
        res = parse_pl1(src)
        assert res.success and res.ast is not None
        got = {c.target: [n.type for n in c.nesting] for c in res.ast.calls}
        assert got == {
            "INSIDE_DO": ["IF", "DO"],
            "AFTER_IF": [],
        }

    def test_generic_with_preceding_attribute(self) -> None:
        src = (
            "MAIN: PROC OPTIONS(MAIN);\n"
            "  DCL G INTERNAL GENERIC (G1 WHEN (FIXED), G2 OTHERWISE);\n"
            "  DCL G1 ENTRY, G2 ENTRY;\n"
            "  DCL NOTGEN CHAR(10) INIT(GENERIC(1));\n"
            "  CALL G(1);\n"
            "END MAIN;\n"
        )
        res = parse_pl1(src)
        assert res.success and res.ast is not None
        assert res.ast.dependencies == ["G1", "G2"]

    def test_expand_generics_honors_inner_entry_and_proc_shadowing(self) -> None:
        src = (
            "OUTER: PROC OPTIONS(MAIN);\n"
            "  DCL G GENERIC (G1 WHEN (FIXED), G2 OTHERWISE);\n"
            "  INNER1: PROC;\n"
            "    DCL G ENTRY EXTERNAL('REAL_G');\n"
            "    CALL G(1);\n"
            "  END INNER1;\n"
            "  INNER2: PROC;\n"
            "    G: PROC;\n"
            "      CALL LEAF;\n"
            "    END G;\n"
            "    CALL G(1);\n"
            "  END INNER2;\n"
            "END OUTER;\n"
        )
        res = parse_pl1(src)
        assert res.success and res.ast is not None
        assert res.ast.dependencies == ["G", "LEAF", "REAL_G"]

    def test_inner_entry_variable_shadowing_outer_proc_not_deleted(self) -> None:
        src = (
            "OUTER: PROC OPTIONS(MAIN);\n"
            "  HELPER: PROC;\n"
            "    CALL LEAF;\n"
            "  END HELPER;\n"
            "  INNER: PROC;\n"
            "    DCL HELPER ENTRY VARIABLE INIT(REALEXT);\n"
            "    CALL HELPER;\n"
            "  END INNER;\n"
            "END OUTER;\n"
        )
        res = parse_pl1(src)
        assert res.success and res.ast is not None
        assert res.ast.dependencies == ["LEAF", "REALEXT"]

    def test_define_structure_and_exec_sql_do_not_emit_phantom_function_refs(
        self,
    ) -> None:
        src = (
            "OUTER: PROC OPTIONS(MAIN);\n"
            "  DCL FOO ENTRY RETURNS(FIXED);\n"
            "  DCL CUST ENTRY RETURNS(FIXED);\n"
            "  DEFINE STRUCTURE\n"
            "    1 MYTYPE,\n"
            "      2 FOO FIXED BIN(31);\n"
            "  IF COND THEN EXEC SQL SELECT NAME INTO :V FROM CUST;\n"
            "  EXEC CICS LINK PROGRAM('FOO') RESP(CUST);\n"
            "  CALL REALSUB;\n"
            "END OUTER;\n"
        )
        res = parse_pl1(src)
        assert res.success and res.ast is not None
        assert res.ast.dependencies == ["REALSUB"]
        assert res.ast.calls[0].nesting == []

    def test_multiline_process_with_sequence_numbers_keeps_margins(self) -> None:
        src = (
            "*PROCESS RENT,                                                          00000100\n"
            "         MARGINS(2,60);                                                 00000200\n"
            " MAINPGM: PROC OPTIONS(MAIN);                                           00000300\n"
            "   CALL SUB1;                                               CALL BAD;   00000400\n"
            " END MAINPGM;                                                           00000500\n"
        )
        res = parse_pl1(src)
        assert res.success and res.ast is not None
        assert res.ast.dependencies == ["SUB1"]

    def test_implicit_entry_variables_and_struct_member_entry_var(self) -> None:
        src = (
            "MAIN: PROC OPTIONS(MAIN);\n"
            "  DCL ARR(5) ENTRY INIT(SUB1, SUB2);\n"
            "  DCL FP ENTRY AUTOMATIC;\n"
            "  DCL FP2 ENTRY STATIC INIT(SUB5);\n"
            "  DCL 1 S, 2 FN ENTRY VARIABLE INIT(SUB4);\n"
            "  FP = SUB3;\n"
            "  CALL ARR(1);\n"
            "  CALL FP;\n"
            "  CALL FP2;\n"
            "  CALL FN;\n"
            "END MAIN;\n"
        )
        res = parse_pl1(src)
        assert res.success and res.ast is not None
        assert res.ast.dependencies == ["SUB1", "SUB2", "SUB3", "SUB4", "SUB5"]

        tokens = tokenize_pl1("DCL ARR2(5) FIXED;")
        decls = scan_entry_declarations(tokens, 0, include_data=True)
        assert decls["ARR2"].entry is False
        assert decls["ARR2"].variable is False

        # Level-1 scalar EXTERNAL ENTRY is an entry constant, not a structure member.
        level1_src = (
            "SHOWDT: PROC OPTIONS(MAIN);\n"
            "  DCL 1 DATES EXTERNAL ENTRY OPTIONS(FETCHABLE,COBOL);\n"
            "  CALL DATES;\n"
            "END SHOWDT;\n"
        )
        level1_res = parse_pl1(level1_src)
        assert level1_res.success and level1_res.ast is not None
        assert level1_res.ast.dependencies == ["DATES"]
        assert level1_res.ast.calls[0].is_entry_variable is False

    def test_entry_variable_function_reference_resolves_candidates(self) -> None:
        src = (
            "MAIN: PROC OPTIONS(MAIN);\n"
            "  DCL FP ENTRY VARIABLE RETURNS(FIXED) INIT(REALFN);\n"
            "  DCL FP2 ENTRY VARIABLE RETURNS(FIXED);\n"
            "  DCL ARR(2) ENTRY VARIABLE INIT(ARR_FN);\n"
            "  FP2 = ASSIGNED_FN;\n"
            "  ARR(1) = SUB3;\n"
            "  X = FP(1);\n"
            "  Y = FP2();\n"
            "  CALL PASS_CB(FP);\n"
            "END MAIN;\n"
        )
        res = parse_pl1(src)
        assert res.success and res.ast is not None
        assert res.ast.dependencies == ["ASSIGNED_FN", "PASS_CB", "REALFN"]

    def test_subscripted_labels_start_statements_and_preserve_scope(self) -> None:
        src = (
            "MAIN: PROC OPTIONS(MAIN);\n"
            "  DCL A(1:DO) FIXED;\n"
            "  DCL B(F(1):DO) FIXED;\n"
            "  L(1): CALL SUB1;\n"
            "  L(2): DO;\n"
            "    CALL INSIDE;\n"
            "  END;\n"
            "  (SIZE, NOFIXEDOVERFLOW): L(1, 2): CALL SUB2;\n"
            "  A: L(-1): CALL SUB3;\n"
            "  IF X = 1 THEN L(3): CALL SUB4;\n"
            "  SELECT (X);\n"
            "    WHEN (1) L(4): CALL SUB5;\n"
            "  END;\n"
            "  EXEC SQL SELECT COL INTO :END FROM TBL;\n"
            "  CALL HELPER;\n"
            "  HELPER: PROC;\n"
            "    CALL LEAF;\n"
            "  END HELPER;\n"
            "END MAIN;\n"
        )
        res = parse_pl1(src)
        assert res.success and res.ast is not None
        assert res.ast.dependencies == [
            "INSIDE",
            "LEAF",
            "SUB1",
            "SUB2",
            "SUB3",
            "SUB4",
            "SUB5",
        ]
        got = {c.target: [n.type for n in c.nesting] for c in res.ast.calls}
        assert got["INSIDE"] == ["DO"]
        assert got["SUB4"] == ["IF"]
        assert got["SUB5"] == ["SELECT", "WHEN"]
        assert got["SUB1"] == []

    def test_define_structure_with_inline_include_preserves_include_and_excludes_items(
        self,
    ) -> None:
        src = (
            "MAIN: PROC OPTIONS(MAIN);\n"
            "  DCL FOO ENTRY RETURNS(FIXED);\n"
            "  DCL BAR ENTRY RETURNS(FIXED);\n"
            "  DEFINE STRUCTURE\n"
            "    1 REC,\n"
            "      %INCLUDE RECFLDS;\n"
            "      2 FOO FIXED BIN(31),\n"
            "      %COPY MOREFLDS;\n"
            "      2 BAR(5) CHAR(10);\n"
            "  DEFINE STRUCTURE\n"
            "    1 TRAILING_INC,\n"
            "      %INCLUDE TAILFLDS;\n"
            "  DEFINE ORDINAL COLOR (RED, %INCLUDE EXTCOL; FOO);\n"
            "  CALL REALSUB;\n"
            "  X = FOO(1);\n"
            "END MAIN;\n"
        )
        res = parse_pl1(src)
        assert res.success and res.ast is not None
        assert [inc.member_name for inc in res.ast.includes] == [
            "RECFLDS",
            "MOREFLDS",
            "TAILFLDS",
            "EXTCOL",
        ]
        assert res.ast.dependencies == [
            "EXTCOL",
            "FOO",
            "MOREFLDS",
            "REALSUB",
            "RECFLDS",
            "TAILFLDS",
        ]
        assert [(c.target, c.statement_type, c.arguments) for c in res.ast.calls] == [
            ("REALSUB", "CALL", []),
            ("FOO", "FUNCTION", ["1"]),
        ]

    def test_entry_init_null_sysnull_and_repeated_init_marked_variable(self) -> None:
        src = (
            "MAIN: PROC OPTIONS(MAIN);\n"
            "  DCL F1 ENTRY INIT(NULL());\n"
            "  DCL F2 ENTRY INITIAL(SYSNULL());\n"
            "  DCL F3 ENTRY INIT((1)SUB1);\n"
            "  DCL F4 ENTRY INIT(S.FN);\n"
            "  CALL F1;\n"
            "  CALL F2;\n"
            "  CALL F3;\n"
            "  CALL F4;\n"
            "END MAIN;\n"
        )
        res = parse_pl1(src)
        assert res.success and res.ast is not None
        assert res.ast.dependencies == []
        assert all(c.is_entry_variable for c in res.ast.calls)

        tokens = tokenize_pl1("DCL X FIXED INIT(0);")
        decls = scan_entry_declarations(tokens, 0, include_data=True)
        assert decls["X"].entry is False
        assert decls["X"].variable is False

    def test_pp_proc_labeled_when_and_otherwise_do_end_label_closure(self) -> None:
        src = (
            "MAIN: PROC OPTIONS(MAIN);\n"
            "  %MYMAC: PROC(X) RETURNS(CHAR);\n"
            "    SELECT (X);\n"
            "      WHEN ('A') L1: DO;\n"
            "        DO;\n"
            "          CALL PHANTOM1;\n"
            "      END L1;\n"
            "      OTHERWISE L2: DO;\n"
            "        DO;\n"
            "          CALL PHANTOM2;\n"
            "      END L2;\n"
            "    END;\n"
            "    IF X = 'C' THEN L3: DO;\n"
            "      DO;\n"
            "        CALL PHANTOM3;\n"
            "    END L3;\n"
            "    RETURN('OK');\n"
            "  %END MYMAC;\n"
            "  CALL REALSUB;\n"
            "END MAIN;\n"
        )
        res = parse_pl1(src)
        assert res.success and res.ast is not None
        assert [c.target for c in res.ast.calls] == ["REALSUB"]

    def test_entry_variable_array_element_read_not_phantom_call(self) -> None:
        src = (
            "MAIN: PROC OPTIONS(MAIN);\n"
            "  DCL ARR(2) ENTRY VARIABLE RETURNS(FIXED) INIT(ARR_FN);\n"
            "  DCL ARR2 ENTRY DIMENSION(3) RETURNS(FIXED) INIT(ARR2_FN);\n"
            "  DCL ARR3 ENTRY DIM(2) INIT(ARR3_FN);\n"
            "  DCL FP ENTRY VARIABLE RETURNS(FIXED);\n"
            "  FP = ARR(1);\n"
            "  CALL CB(ARR(1), ARR2(2), ARR3(1));\n"
            "  IF ARR(1) = ARR(2) THEN CALL EQ_BRANCH;\n"
            "END MAIN;\n"
        )
        res = parse_pl1(src)
        assert res.success and res.ast is not None
        assert res.ast.dependencies == ["CB", "EQ_BRANCH"]
        assert [c.target for c in res.ast.calls] == ["CB", "EQ_BRANCH"]

    def test_entry_variable_array_element_invocation_with_second_arg_list(
        self,
    ) -> None:
        src = (
            "MAIN: PROC OPTIONS(MAIN);\n"
            "  DCL ARR(2) ENTRY VARIABLE RETURNS(FIXED) INIT(ARR_FN);\n"
            "  DCL ARR2 ENTRY DIMENSION(3) RETURNS(FIXED) INIT(ARR2_FN);\n"
            "  DCL ARR3 ENTRY DIM(2) INIT(ARR3_FN);\n"
            "  X = ARR(1)(42);\n"
            "  Y = ARR2(2)();\n"
            "  CALL ARR3(1);\n"
            "END MAIN;\n"
        )
        res = parse_pl1(src)
        assert res.success and res.ast is not None
        assert res.ast.dependencies == ["ARR2_FN", "ARR3_FN", "ARR_FN"]
        fn_calls = [
            (c.target, c.arguments, c.entry_variable)
            for c in res.ast.calls
            if c.statement_type == "FUNCTION"
        ]
        assert ("ARR_FN", ["42"], "ARR") in fn_calls
        assert ("ARR2_FN", [], "ARR2") in fn_calls
