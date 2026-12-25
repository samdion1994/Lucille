"""Regression tests for HLASM bug hunt fixes (2026-12-23)."""

from __future__ import annotations

from lucille.asm import parse_hlasm
from lucille.asm.models.dependencies import DependencyType


class TestDependencyExtractorFixes:
    def test_exec_cics_program_skips_quoted_string_literals(self) -> None:
        src = (
            "MYPGM    CSECT\n"
            "         EXEC  CICS LINK                                               X\n"
            "               COMMAREA('PROGRAM(''FAKEPGM'')') PROGRAM('REALPGM')\n"
            "         END   MYPGM\n"
        )
        res = parse_hlasm(src)
        assert res.success and res.ast is not None
        sub_calls = [
            d.target
            for d in res.ast.get_dependencies()
            if d.dep_type == DependencyType.SUBPROGRAM_CALL
        ]
        assert sub_calls == ["REALPGM"]

    def test_exec_cics_program_skips_double_quoted_and_nested_paren_fake(self) -> None:
        src = (
            "MYPGM    CSECT\n"
            "         EXEC  CICS XCTL A(\"PROGRAM('FAKE')\") PROGRAM('REAL2')\n"
            "         END   MYPGM\n"
        )
        res = parse_hlasm(src)
        assert res.success and res.ast is not None
        sub_calls = [
            d.target
            for d in res.ast.get_dependencies()
            if d.dep_type == DependencyType.SUBPROGRAM_CALL
        ]
        assert sub_calls == ["REAL2"]

    def test_dc_ascii_and_unicode_not_resolved_by_eploc(self) -> None:
        src = (
            "MYPGM    CSECT\n"
            "         LINK  EPLOC=ASCPGM\n"
            "         LINK  EPLOC=UNIPGM\n"
            "         LINK  EPLOC=EBCPGM\n"
            "ASCPGM   DC    CAL8'DCASC'\n"
            "UNIPGM   DC    CUL8'DCUNI'\n"
            "EBCPGM   DC    CEL8'DCEBC'\n"
            "         END   MYPGM\n"
        )
        res = parse_hlasm(src)
        assert res.success and res.ast is not None
        assert [d.target for d in res.ast.get_dependencies()] == ["DCEBC"]

    def test_dc_duplication_factor_gt_1_honored_up_to_8_bytes(self) -> None:
        src = (
            "MYPGM    CSECT\n"
            "         LINK  EPLOC=P4\n"
            "         LINK  EPLOC=P8\n"
            "         LINK  EPLOC=P2\n"
            "         LINK  EPLOC=HUGE\n"
            "P4       DC    2CL4'ABCD'\n"
            "P8       DC    2CL8'DUPPGM'\n"
            "P2       DC    3CL2'XY'\n"
            "HUGE     DC    999999CL1'Z'\n"
            "         END   MYPGM\n"
        )
        res = parse_hlasm(src)
        assert res.success and res.ast is not None
        assert [d.target for d in res.ast.get_dependencies()] == [
            "ABCDABCD",
            "DUPPGM",
            "XYXYXY",
            "ZZZZZZZZ",
        ]


class TestMacroSysmacSubscriptFixes:
    def test_sysmac_subscript_0_and_caller_stack(self) -> None:
        src = (
            "         MACRO\n"
            "         INNER\n"
            "         CALL  &SYSMAC(0)\n"
            "         CALL  &SYSMAC(1)\n"
            "         AIF   ('&SYSMAC(2)' EQ '').OOB\n"
            "         CALL  BAD_OOB\n"
            ".OOB     ANOP\n"
            "         MEND\n"
            "         MACRO\n"
            "         OUTER\n"
            "         INNER\n"
            "         MEND\n"
            "MYPGM    CSECT\n"
            "         OUTER\n"
            "         END   MYPGM\n"
        )
        res = parse_hlasm(src)
        assert res.success and res.ast is not None
        assert res.warnings == []
        assert [d.target for d in res.ast.get_dependencies()] == ["INNER", "OUTER"]

    def test_sysmac_subscript_count_and_top_level(self) -> None:
        src = (
            "         MACRO\n"
            "         M1\n"
            "         AIF   (N'&SYSMAC EQ 1).OK\n"
            "         CALL  WRONG\n"
            "         MEXIT\n"
            ".OK      ANOP\n"
            "         CALL  &SYSMAC(0)\n"
            "         MEND\n"
            "MYPGM    CSECT\n"
            "         M1\n"
            "         END   MYPGM\n"
        )
        res = parse_hlasm(src)
        assert res.success and res.ast is not None
        assert res.warnings == []
        assert [d.target for d in res.ast.get_dependencies()] == ["M1"]
