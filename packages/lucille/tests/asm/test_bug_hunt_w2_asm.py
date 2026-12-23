"""Regression tests for Wave 2 HLASM bug fixes."""

from __future__ import annotations

from lucille.asm import DictMacroLibrary, parse_hlasm
from lucille.asm.models.dependencies import DependencyType


class TestDsectAndDcResolutionFixes:
    def test_dsect_and_com_dc_ignored_and_do_not_overwrite_csect_dc(self) -> None:
        src = (
            "MYPGM    CSECT\n"
            "         LINK  EPLOC=PNAME\n"
            "         LINK  EPLOC=DONLY\n"
            "         LINK  EPLOC=CONLY\n"
            "         LINK  EPLOC=AFTER\n"
            "PNAME    DC    CL8'REALPGM'\n"
            "MYDSECT  DSECT\n"
            "PNAME    DC    CL8'FAKEPGM'\n"
            "DONLY    DC    CL8'DSECTPGM'\n"
            "MYCOM    COM\n"
            "CONLY    DC    CL8'COMPGM'\n"
            "MYPGM    CSECT\n"
            "AFTER    DC    CL8'RESUMED'\n"
            "         END   MYPGM\n"
        )
        res = parse_hlasm(src)
        assert res.success and res.ast is not None
        assert [d.target for d in res.ast.get_dependencies()] == ["REALPGM", "RESUMED"]

    def test_dsect_inside_macro_definition_does_not_suppress_open_code_dc(self) -> None:
        src = (
            "         MACRO\n"
            "         DEFDSECT\n"
            "TEMP     DSECT\n"
            "         MEND\n"
            "MYPGM    CSECT\n"
            "         LINK  EPLOC=PNAME\n"
            "PNAME    DC    CL8'REALPGM'\n"
            "         END   MYPGM\n"
        )
        res = parse_hlasm(src)
        assert res.success and res.ast is not None
        assert [d.target for d in res.ast.get_dependencies()] == ["REALPGM"]

    def test_dc_length_gt_8_truncated_to_8_byte_program_name(self) -> None:
        src = (
            "MYPGM    CSECT\n"
            "         LINK  EPLOC=PNAME\n"
            "         EXEC  CICS LINK PROGRAM(PNAME)\n"
            "         LINK  EPLOC=PLONG\n"
            "         LINK  EPLOC==CL16'LIT1    TRAILING'\n"
            "PNAME    DC    CL16'SUB1    TRAILING'\n"
            "PLONG    DC    C'ABCDEFGH1234'\n"
            "         END   MYPGM\n"
        )
        res = parse_hlasm(src)
        assert res.success and res.ast is not None
        sub_calls = [
            d.target
            for d in res.ast.get_dependencies()
            if d.dep_type == DependencyType.SUBPROGRAM_CALL
        ]
        assert sub_calls == ["SUB1", "SUB1", "ABCDEFGH", "LIT1"]

    def test_dc_paren_dup_and_multi_operand_char_constants(self) -> None:
        src = (
            "MYPGM    CSECT\n"
            "         LINK  EPLOC=P1\n"
            "         LINK  EPLOC=P2\n"
            "         LINK  EPLOC=P3\n"
            "         LINK  EPLOC=P4\n"
            "         LINK  EPLOC=P5\n"
            "         LINK  EPLOC=PZERO\n"
            "         LINK  EPLOC==(2)CL4'WXYZ'\n"
            "P1       DC    (2)CL4'ABCD'\n"
            "P2       DC    CL4'PAYR',CL4'OLL1'\n"
            "P3       DC    CL4'PAYR',CL4'OLL1',CL4'MORE'\n"
            "P4       DC    0CL8' ',CL4'PART',CL4'TWO '\n"
            "P5       DC    CL4'SUB1',F'0'\n"
            "PZERO    DC    (0)CL8'NOPE'\n"
            "         END   MYPGM\n"
        )
        res = parse_hlasm(src)
        assert res.success and res.ast is not None
        assert [d.target for d in res.ast.get_dependencies()] == [
            "ABCDABCD",
            "PAYROLL1",
            "PAYROLL1",
            "PARTTWO",
            "SUB1",
            "WXYZWXYZ",
        ]


class TestMacroExpansionAndExpressionFixes:
    def test_type_attribute_of_negative_seta_and_setb_returns_n(self) -> None:
        src = (
            "         MACRO\n"
            "         M1\n"
            "         LCLA  &ARR(2)\n"
            "&N       SETA  -5\n"
            "&MIN     SETA  -2147483647-1\n"
            "&ARR(1)  SETA  -7\n"
            "&B       SETB  (1 EQ 1)\n"
            "&C       SETC  '-5'\n"
            "         AIF   (T'&N EQ 'N' AND T'&MIN EQ 'N' AND T'&ARR(1) EQ 'N').OK1\n"
            "         CALL  WRONG1\n"
            "         MEXIT\n"
            ".OK1     AIF   (T'&B EQ 'N' AND T'&C EQ 'U').OK2\n"
            "         CALL  WRONG2\n"
            "         MEXIT\n"
            ".OK2     CALL  RIGHTTYPE\n"
            "         MEND\n"
            "MYPGM    CSECT\n"
            "         M1\n"
            "         END   MYPGM\n"
        )
        res = parse_hlasm(src)
        assert res.success and res.ast is not None
        assert res.warnings == []
        assert [d.target for d in res.ast.get_dependencies()] == ["RIGHTTYPE"]

    def test_setc_duplication_factor_allows_shift_and_bitwise_arithmetic(self) -> None:
        src = (
            "         MACRO\n"
            "         M1\n"
            "&S       SETC  (1 SLL 1)'AB'\n"
            "&T       SETC  (6 AND 3)'CD'\n"
            "&U       SETC  ((1 SLL 1)+1)'X'\n"
            "&V       SETC  (NOT 0 AND 2)'Y'\n"
            "&Z       SETC  (0)'NO'.(-1)'NO'\n"
            "         AIF   (('&Z' EQ '') AND ((1 SLL 1)'Q' EQ 'QQ')).OK\n"
            "         CALL  WRONG\n"
            "         MEXIT\n"
            ".OK      CALL  &S\n"
            "         CALL  &T\n"
            "         CALL  &U\n"
            "         CALL  &V\n"
            "         MEND\n"
            "MYPGM    CSECT\n"
            "         M1\n"
            "         END   MYPGM\n"
        )
        res = parse_hlasm(src)
        assert res.success and res.ast is not None
        assert res.warnings == []
        assert [d.target for d in res.ast.get_dependencies()] == [
            "ABAB",
            "CDCD",
            "XXX",
            "YY",
        ]

    def test_copy_inside_inline_and_library_macro_def_runs_cond_asm(self) -> None:
        lib = DictMacroLibrary(
            {
                "MACBODY": (
                    "         AIF   ('&P' EQ 'REALSUB').OK\n"
                    "         CALL  WRONG\n"
                    "         MEXIT\n"
                    ".OK      COPY  LEAFBODY\n"
                ),
                "LEAFBODY": "         CALL  &P\n",
                "LIBWRAP": (
                    "         MACRO\n"
                    "         LIBWRAP &P\n"
                    "         COPY  MACBODY\n"
                    "         MEND\n"
                ),
            }
        )
        src = (
            "         MACRO\n"
            "         WRAP  &P\n"
            "         COPY  MACBODY\n"
            "         MEND\n"
            "MYPGM    CSECT\n"
            "         WRAP  REALSUB\n"
            "         LIBWRAP REALSUB\n"
            "         END   MYPGM\n"
        )
        res = parse_hlasm(src, macro_library=lib)
        assert res.success and res.ast is not None
        sub_calls = [
            (d.target, d.expanded_from)
            for d in res.ast.get_dependencies()
            if d.dep_type == DependencyType.SUBPROGRAM_CALL
        ]
        assert sub_calls == [("REALSUB", "LEAFBODY"), ("REALSUB", "LEAFBODY")]

    def test_copy_inside_macro_handles_dynamic_missing_and_recursive(self) -> None:
        lib = DictMacroLibrary(
            {
                "DYNMEM": "         CALL  FROMDYN\n",
                "LOOP": "         COPY  LOOP\n",
            }
        )
        src = (
            "         MACRO\n"
            "         RUNCPY &M\n"
            "         COPY  &M\n"
            "         COPY  MISSING\n"
            "         COPY  LOOP\n"
            "         MEND\n"
            "MYPGM    CSECT\n"
            "         RUNCPY DYNMEM\n"
            "         END   MYPGM\n"
        )
        res = parse_hlasm(src, macro_library=lib)
        assert res.success and res.ast is not None
        sub_calls = [
            d.target
            for d in res.ast.get_dependencies()
            if d.dep_type == DependencyType.SUBPROGRAM_CALL
        ]
        assert sub_calls == ["FROMDYN"]
        assert any("COPY MISSING" in w for w in res.warnings)
        assert any("recursive COPY" in w for w in res.warnings)

    def test_sysect_updates_on_com_and_unnamed_sections_not_macro_defs(self) -> None:
        src = (
            "         MACRO\n"
            "         EMITSEC\n"
            "         AIF   ('&SYSECT' EQ '').EMPTY\n"
            "         CALL  &SYSECT\n"
            "         MEXIT\n"
            ".EMPTY   CALL  NOSEC\n"
            "         MEND\n"
            "         MACRO\n"
            "         UNUSED\n"
            "BOGUS    DSECT\n"
            "         MEND\n"
            "FIRST    CSECT\n"
            "         EMITSEC\n"
            "MYCOM    COM\n"
            "         EMITSEC\n"
            "         CSECT\n"
            "         EMITSEC\n"
            "SECOND   RSECT\n"
            "         EMITSEC\n"
            "         DSECT\n"
            "         EMITSEC\n"
            "         END   FIRST\n"
        )
        res = parse_hlasm(src)
        assert res.success and res.ast is not None
        assert res.warnings == []
        assert [d.target for d in res.ast.get_dependencies()] == [
            "FIRST",
            "MYCOM",
            "NOSEC",
            "SECOND",
            "NOSEC",
        ]

    def test_end_from_macro_or_copy_terminates_assembly(self) -> None:
        src_macro = (
            "         MACRO\n"
            "         FINISH\n"
            "         END   MYPGM\n"
            "         CALL  INSIDE_AFTER_END\n"
            "         MEND\n"
            "         MACRO\n"
            "         LATE\n"
            "         CALL  FROM_LATE\n"
            "         MEND\n"
            "MYPGM    CSECT\n"
            "         CALL  BEFORE\n"
            "         FINISH\n"
            "         LATE\n"
            "         CALL  AFTER_MACRO_END\n"
        )
        res_macro = parse_hlasm(src_macro)
        assert res_macro.success and res_macro.ast is not None
        assert [d.target for d in res_macro.ast.get_dependencies()] == ["BEFORE"]
        assert any(
            "2 statement(s) after END were ignored" in w for w in res_macro.warnings
        )

        src_copy = (
            "MYPGM    CSECT\n"
            "         CALL  BEFORE\n"
            "         COPY  TRAILER\n"
            "         CALL  AFTER_COPY_END\n"
        )
        res_copy = parse_hlasm(
            src_copy,
            macro_library=DictMacroLibrary(
                {"TRAILER": "         END   MYPGM\n         CALL  IN_COPY_AFTER_END\n"}
            ),
        )
        assert res_copy.success and res_copy.ast is not None
        sub_calls = [
            d.target
            for d in res_copy.ast.get_dependencies()
            if d.dep_type == DependencyType.SUBPROGRAM_CALL
        ]
        assert sub_calls == ["BEFORE"]
        assert any(
            "1 statement(s) after END were ignored" in w for w in res_copy.warnings
        )

    def test_end_inside_generated_nested_macro_def_does_not_end_assembly(self) -> None:
        src = (
            "         MACRO\n"
            "         DEFINER\n"
            "         MACRO\n"
            "         INNER\n"
            "         END\n"
            "         MEND\n"
            "         MEND\n"
            "MYPGM    CSECT\n"
            "         DEFINER\n"
            "         CALL  STILL_ALIVE\n"
            "         END   MYPGM\n"
        )
        res = parse_hlasm(src)
        assert res.success and res.ast is not None
        assert [d.target for d in res.ast.get_dependencies()] == ["STILL_ALIVE"]


class TestExecContinuationLiteralFixes:
    def test_exec_cics_continuation_preserves_spaces_in_open_quoted_literal(
        self,
    ) -> None:
        line1 = (
            "         EXEC  CICS LINK COMMAREA('AB                                  "
        )
        assert len(line1) == 71
        src = (
            "MYPGM    CSECT\n"
            + line1
            + "X\n"
            + "               CD') PROGRAM('REALPGM')\n"
            + "         END   MYPGM\n"
        )
        res = parse_hlasm(src)
        assert res.success and res.ast is not None
        exec_stmt = next(
            s for s in res.ast.children if getattr(s, "opcode", "") == "EXEC"
        )
        assert "COMMAREA('AB" + (" " * 34) + "CD')" in exec_stmt.operands
        sub_calls = [
            d.target
            for d in res.ast.get_dependencies()
            if d.dep_type == DependencyType.SUBPROGRAM_CALL
        ]
        assert sub_calls == ["REALPGM"]

    def test_exec_continuation_preserves_col16_leading_spaces_and_blank_mid_line(
        self,
    ) -> None:
        line1 = "         EXEC  CICS LINK COMMAREA('A" + (" " * 35)
        assert len(line1) == 71
        line2 = " " * 71
        line3 = "                  B') PROGRAM('PGM2')\n"
        src = (
            "MYPGM    CSECT\n"
            + line1
            + "X\n"
            + line2
            + "X\n"
            + line3
            + "         END   MYPGM\n"
        )
        res = parse_hlasm(src)
        assert res.success and res.ast is not None
        exec_stmt = next(
            s for s in res.ast.children if getattr(s, "opcode", "") == "EXEC"
        )
        # 35 spaces on line1 + 56 spaces (cols 16-71) on line2 + 3 leading spaces on line3
        expected_literal = "COMMAREA('A" + (" " * (35 + 56 + 3)) + "B')"
        assert expected_literal in exec_stmt.operands


class TestLoctrCopyMendAndSplicedCounts:
    def test_loctr_resuming_csect_and_dsect_tracks_dummy_state_for_dc(self) -> None:
        src = (
            "MYPGM    CSECT\n"
            "DATA     LOCTR\n"
            "         LINK  EPLOC=PNAME\n"
            "         LINK  EPLOC=PDEF\n"
            "         LINK  EPLOC=FAKE\n"
            "         LINK  EPLOC=STILLD\n"
            "WORK     DSECT\n"
            "WLOC     LOCTR\n"
            "FAKE     DC    CL8'WRONG1'\n"
            "DATA     LOCTR\n"
            "PNAME    DC    CL8'REALPGM'\n"
            "WLOC     LOCTR\n"
            "STILLD   DC    CL8'WRONG2'\n"
            "MYPGM    LOCTR\n"
            "PDEF     DC    CL8'DEFPGM'\n"
            "         END   MYPGM\n"
        )
        res = parse_hlasm(src)
        assert res.success and res.ast is not None
        assert [d.target for d in res.ast.get_dependencies()] == ["REALPGM", "DEFPGM"]

    def test_loctr_restores_sysect_for_named_and_unnamed_sections(self) -> None:
        src = (
            "         MACRO\n"
            "         EMITSEC\n"
            "         AIF   ('&SYSECT' EQ '').EMPTY\n"
            "         CALL  &SYSECT\n"
            "         MEXIT\n"
            ".EMPTY   CALL  NOSEC\n"
            "         MEND\n"
            "MYPGM    CSECT\n"
            "DATA     LOCTR\n"
            "WORK     DSECT\n"
            "WLOC     LOCTR\n"
            "         EMITSEC\n"
            "DATA     LOCTR\n"
            "         EMITSEC\n"
            "WLOC     LOCTR\n"
            "         EMITSEC\n"
            "         CSECT\n"
            "ULOC     LOCTR\n"
            "WORK     DSECT\n"
            "ULOC     LOCTR\n"
            "         EMITSEC\n"
            "         END   MYPGM\n"
        )
        res = parse_hlasm(src)
        assert res.success and res.ast is not None
        assert res.warnings == []
        assert [d.target for d in res.ast.get_dependencies()] == [
            "WORK",
            "MYPGM",
            "WORK",
            "NOSEC",
        ]

    def test_mend_inside_copy_member_closes_inline_and_library_macros(self) -> None:
        lib = DictMacroLibrary(
            {
                "TAIL": ("         CALL  &P\n         MEND\n"),
                "WRAPTAIL": "         COPY  TAIL\n",
                "NESTMAC": (
                    "         MACRO\n"
                    "         INNER\n"
                    "         CALL  INNERSUB\n"
                    "         MEND\n"
                ),
                "LIBMAC": (
                    "         MACRO\n         LIBMAC &P\n         COPY  WRAPTAIL\n"
                ),
            }
        )
        src = (
            "         MACRO\n"
            "         INLINEM &P\n"
            "         COPY  NESTMAC\n"
            "         COPY  TAIL\n"
            "MYPGM    CSECT\n"
            "         INLINEM SUB1\n"
            "         INNER\n"
            "         LIBMAC  SUB2\n"
            "         END   MYPGM\n"
        )
        res = parse_hlasm(src, macro_library=lib)
        assert res.success and res.ast is not None
        assert res.warnings == []
        sub_calls = [
            (d.target, d.expanded_from)
            for d in res.ast.get_dependencies()
            if d.dep_type == DependencyType.SUBPROGRAM_CALL
        ]
        assert sub_calls == [
            ("SUB1", "TAIL"),
            ("INNERSUB", "INNER"),
            ("SUB2", "TAIL"),
        ]

    def test_spliced_copy_invocations_report_accurate_statements_generated(
        self,
    ) -> None:
        lib = DictMacroLibrary(
            {
                "LEAF": "         CALL  &P\n",
                "OUTER": ("         COPY  LEAF\n         CALL  EXTRA\n"),
                "EMPTY": "         AIF   (1 EQ 1).SKIP\n.SKIP    ANOP\n",
            }
        )
        src = (
            "         MACRO\n"
            "         RUNIT &P\n"
            "         COPY  OUTER\n"
            "         COPY  EMPTY\n"
            "         CALL  AFTER\n"
            "         MEND\n"
            "MYPGM    CSECT\n"
            "         RUNIT SUB1\n"
            "         END   MYPGM\n"
        )
        res = parse_hlasm(src, macro_library=lib)
        assert res.success and res.ast is not None
        copy_counts = {
            inv.name: inv.statements_generated
            for inv in res.ast.macro_invocations
            if inv.source == "copy"
        }
        assert copy_counts == {
            "OUTER": 3,  # COPY LEAF + CALL SUB1 + CALL EXTRA
            "LEAF": 1,  # CALL SUB1
            "EMPTY": 0,
        }
