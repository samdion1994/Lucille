"""Integration tests — full parse of realistic HLASM snippets."""

import pytest

from lucille.asm import parse_hlasm
from lucille.asm.models.dependencies import DependencyType

MQPUT_HLASM = """\
MQTEST   CSECT
         USING *,R12
         CALL  'MQCONN',HCONN
         CALL  'MQOPEN',HCONN,OBJDESC,OPTIONS,HOBJ
         CALL  'MQPUT',HCONN,HOBJ,MSGDESC,PUTMSGOPT,BUFLEN,BUFFER,CPMS
         CALL  'MQCLOSE',HCONN,HOBJ,OPTIONS
         CALL  'MQDISC',HCONN
         BR    R14
HCONN    DS    F
HOBJ     DS    F
         END   MQTEST
"""

IMS_HLASM = """\
IMSPGM   CSECT
         USING *,R12
         CALL  'CBLTDLI',(GU,PCB1,SEGMENT),VL
         CALL  'ASMTDLI',(ISRT,PCB2,SEGMENT),VL
         BR    R14
         END   IMSPGM
"""

SUBPGM_HLASM = """\
MAINPGM  CSECT
         USING *,R12
         CALL  SUBPGM1
         CALL  SUBPGM2,(R1),(R2)
         BR    R14
         END   MAINPGM
"""


@pytest.mark.integration
class TestFullParse:
    def test_mq_dependencies_detected(self):
        result = parse_hlasm(MQPUT_HLASM, filename="MQTEST.ASM")
        assert result.success
        deps = result.ast.get_dependencies()
        mq_deps = [d for d in deps if d.dep_type == DependencyType.MQ]
        assert len(mq_deps) >= 3

    def test_ims_dependencies_detected(self):
        result = parse_hlasm(IMS_HLASM, filename="IMSPGM.ASM")
        assert result.success
        deps = result.ast.get_dependencies()
        ims_deps = [d for d in deps if d.dep_type == DependencyType.IMS]
        assert len(ims_deps) >= 2

    def test_subprogram_dependencies_detected(self):
        result = parse_hlasm(SUBPGM_HLASM, filename="MAINPGM.ASM")
        assert result.success
        deps = result.ast.get_dependencies()
        sub_deps = [d for d in deps if d.dep_type == DependencyType.SUBPROGRAM_CALL]
        assert len(sub_deps) >= 2

    def test_csect_name_detected(self):
        result = parse_hlasm(MQPUT_HLASM)
        assert result.ast is not None


CONTINUED_CALL_HLASM = "\n".join(
    [
        "CONTPGM  CSECT",
        ("         CALL  'MQPUT',(HCONN,HOBJ,MSGDESC,PUTOPTS,").ljust(71) + "X",
        "               BUFLEN,BUFFER,CMPCODE,REASON),VL",
        "         GETMAIN R,LV=256",
        "         END   CONTPGM",
    ]
)


@pytest.mark.integration
class TestContinuedStatements:
    """A statement split over column 72 stays one statement end to end."""

    def test_continued_call_keeps_all_its_operands(self):
        result = parse_hlasm(CONTINUED_CALL_HLASM, filename="CONTPGM.asm")
        assert result.success

        deps = result.ast.get_dependencies()
        mq = [d for d in deps if d.dep_type is DependencyType.MQ]
        assert len(mq) == 1
        assert mq[0].target == "MQPUT"
        assert "REASON" in mq[0].raw_operands
        assert mq[0].location.line == 2

    def test_continuation_record_is_not_a_statement_of_its_own(self):
        result = parse_hlasm(CONTINUED_CALL_HLASM, filename="CONTPGM.asm")
        opcodes = [getattr(child, "opcode", None) for child in result.ast.children]
        assert opcodes == ["CSECT", "CALL", "GETMAIN", "END"]

    def test_long_macro_name_does_not_eat_its_own_operands(self):
        result = parse_hlasm(CONTINUED_CALL_HLASM, filename="CONTPGM.asm")
        getmain = [
            child
            for child in result.ast.children
            if getattr(child, "opcode", None) == "GETMAIN"
        ]
        assert len(getmain) == 1
        assert getmain[0].operands == "R,LV=256"


class TestContinuedCommentDependency:
    def test_call_with_continued_comment_keeps_its_target(self):
        source = "\n".join(
            [
                "MAINPGM  CSECT",
                "         CALL  PGMA        CALL THE A PROGRAM, THEN CONTINUE".ljust(71)
                + "X",
                "               WITH THE REST OF THE COMMENT",
                "         END",
            ]
        )
        result = parse_hlasm(source)
        assert [d.target for d in result.ast.get_dependencies()] == ["PGMA"]


# Regressions for the hourly/nightly bug-hunt issues #12-#35.
#
# Each test names the issue it pins.


def _deps(src: str) -> list[tuple[str, str]]:
    result = parse_hlasm(src)
    assert result.success, result.errors
    return [(d.dep_type.value, d.target) for d in result.ast.get_dependencies()]


def _cont(record: str) -> str:
    return record.ljust(71) + "X"


@pytest.mark.integration
class TestExecuteFormMacros:
    """#12: SF=(E,..) / MF=(E,..) name no module."""

    @pytest.mark.parametrize(
        "stmt",
        [
            "LINK  SF=(E,LINKLST)",
            "XCTL  MF=(E,L)",
            "ATTACH MF=(E,AL),SF=(E,X)",
            "LINKX SF=(E,LINKLST)",
        ],
    )
    def test_execute_form_yields_no_dependency(self, stmt):
        assert _deps(f"MAIN     CSECT\n         {stmt}\n") == []

    def test_ep_beside_a_list_form_is_still_found(self):
        assert _deps("         LINK  EP=REAL,SF=(E,LST)\n") == [
            ("subprogram_call", "REAL")
        ]


@pytest.mark.integration
class TestControlSections:
    """#16: START / RSECT begin sections; a resumed CSECT is listed once."""

    @pytest.mark.parametrize("directive", ["START 0", "RSECT"])
    def test_start_and_rsect_name_the_program(self, directive):
        ast = parse_hlasm(f"MYPGM    {directive}\n         CALL  SUBA\n").ast
        assert ast.program_name == "MYPGM"
        assert ast.csects == ["MYPGM"]

    def test_resumed_csect_listed_once(self):
        ast = parse_hlasm(
            "MAIN     CSECT\nWORK     DSECT\nMAIN     CSECT\nWORK     DSECT\n"
        ).ast
        assert ast.csects == ["MAIN"]
        assert ast.dsects == ["WORK"]


@pytest.mark.integration
class TestEndStatement:
    """#19: END ends the source module."""

    def test_records_after_end_are_ignored_with_a_warning(self):
        src = "MAIN     CSECT\n         CALL  SUBA\n         END   MAIN\n         CALL  NOTCODE\n"
        result = parse_hlasm(src)
        assert [d.target for d in result.ast.get_dependencies()] == ["SUBA"]
        assert result.warnings == ["1 statement(s) after END were ignored"]

    def test_comments_after_end_give_no_warning(self):
        result = parse_hlasm("MAIN     CSECT\n         END\n* trailer\n\n")
        assert result.warnings == []

    def test_end_inside_a_macro_definition_does_not_end_the_module(self):
        src = "         MACRO\n         M\n         END\n         MEND\n         CALL  AFTER\n"
        assert _deps(src) == [("subprogram_call", "AFTER")]


@pytest.mark.integration
class TestSmallBundle:
    """#21: comment field, DC constants, EXEC word boundary, AIF operands."""

    def test_statement_comment_is_filled(self):
        ast = parse_hlasm("         CALL  SUBX,(A,B),VL  CALL THE X\n").ast
        assert ast.children[0].comment == "CALL THE X"
        assert ast.children[0].to_dict()["comment"] == "CALL THE X"

    def test_continued_statement_joins_every_comment(self):
        src = (
            _cont("         CALL  SUBX,(A,B),VL  first part")
            + "\n"
            + "               second part\n"
            + "         CALL  NEXT\n"
        )
        ast = parse_hlasm(src).ast
        assert [s.comment for s in ast.children] == ["first part second part", ""]
        assert [d.target for d in ast.get_dependencies()] == ["SUBX", "NEXT"]

    @pytest.mark.parametrize(
        ("dc", "expected"),
        [
            ("CL4'PAYROLL1'", "PAYR"),
            ("CE'EBCPGM'", "EBCPGM"),
            ("CL(8)'PARPGM'", "PARPGM"),
            ("2CL8'DUPPGM'", "DUPPGM"),
            ("2CL4'ABCD'", "ABCDABCD"),
        ],
    )
    def test_dc_constant_forms(self, dc, expected):
        src = f"         LINK  EPLOC=TGT\nTGT      DC    {dc}\n"
        assert _deps(src) == [("subprogram_call", expected)]

    @pytest.mark.parametrize("dc", ["CAL8'ASCPGM'", "CUL8'UNIPGM'"])
    def test_non_ebcdic_dc_constant_not_resolved(self, dc):
        src = f"         LINK  EPLOC=TGT\nTGT      DC    {dc}\n"
        assert _deps(src) == []

    def test_zero_duplication_reserves_no_name(self):
        assert _deps("         LINK  EPLOC=TGT\nTGT      DC    0CL8'X'\n") == []

    def test_aif_operands_keep_blanks_inside_parentheses(self):
        ast = parse_hlasm("         AIF   ('&X' EQ 'Y').SKIP   comment\n").ast
        assert ast.children[0].operands == "('&X' EQ 'Y').SKIP"
        assert ast.children[0].comment == "comment"


@pytest.mark.integration
class TestCallSymbol:
    """#26 / #33: CALL SYMBOL links to the external symbol, not a DC value."""

    def test_call_symbol_not_resolved_through_dc(self):
        src = "MAIN     CSECT\n         CALL  PAYCALC,(PARMS),VL\nPAYCALC  DC    CL8'PAYRPT'\n         END\n"
        deps = parse_hlasm(src).ast.get_dependencies()
        assert [(d.target, d.resolved_from) for d in deps] == [("PAYCALC", None)]


@pytest.mark.integration
class TestExecDli:
    """#34: EXEC DLI is an IMS dependency."""

    def test_exec_dli(self):
        src = "         EXEC  DLI GU USING PCB(1) SEGMENT(ROOT) INTO(IOAREA)\n"
        deps = parse_hlasm(src).ast.get_dependencies()
        assert [(d.dep_type.value, d.target, d.command) for d in deps] == [
            ("ims", "DLI", "EXEC DLI GU")
        ]


@pytest.mark.integration
class TestExtendedLinkageMacros:
    """#35: LINKX / XCTLX / ATTACHX take EP= like their base forms."""

    @pytest.mark.parametrize("op", ["LINKX", "XCTLX", "ATTACHX"])
    def test_extended_forms(self, op):
        assert _deps(f"         {op:<5} EP=TARGET\n") == [("subprogram_call", "TARGET")]
