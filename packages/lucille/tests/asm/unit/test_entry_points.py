"""Tests covering every external-service entry point detected in HLASM code.

The HLASM parser's primary purpose is dependency identification. The set of
recognized "entry points" lives in ``lucille.asm.dialects.ibm_hlasm``:

- ``IBM_MQI_CALLS``       — the 25 MQI message-queue entry points
- ``IBM_IMS_ENTRY_POINTS`` — IMS DL/I language-interface entry points
- ``CICS_KEYWORD`` / ``DB2_KEYWORD`` — EXEC CICS / EXEC SQL block prefixes

These tests exercise *every* entry point so a missed or mis-classified entry
point is caught immediately.
"""

import pytest

from lucille.asm import parse_hlasm
from lucille.asm.analysis.dependency_extractor import DependencyExtractor
from lucille.asm.dialects.ibm_hlasm import (
    IBM_IMS_ENTRY_POINTS,
    IBM_MQI_CALLS,
)
from lucille.asm.models.ast_base import SourceLocation
from lucille.asm.models.dependencies import DependencyType
from lucille.asm.models.program import HlasmProgram
from lucille.asm.models.statements import MachineInstruction, MacroStatement


def _program_with(stmt) -> HlasmProgram:
    """Wrap a single statement node in a minimal program AST."""
    program = HlasmProgram(program_name="TESTPGM")
    program.add_child(stmt)
    return program


def _call(operands: str) -> HlasmProgram:
    """Build a program containing a single CALL machine instruction."""
    stmt = MachineInstruction(
        mnemonic="CALL",
        location=SourceLocation(line=1, column=10),
        operands=operands,
    )
    return _program_with(stmt)


def _exec(operands: str) -> HlasmProgram:
    """Build a program containing a single EXEC macro statement."""
    stmt = MacroStatement(
        macro_name="EXEC",
        location=SourceLocation(line=1, column=10),
        operands=operands,
    )
    return _program_with(stmt)


def _single_dep(program: HlasmProgram):
    deps = DependencyExtractor().extract(program)
    assert len(deps) == 1, f"expected exactly one dependency, got {deps}"
    return deps[0]


class TestMqiEntryPoints:
    """Every MQI entry point must be detected and classified as MQ."""

    def test_dialect_set_is_complete(self):
        # Guard against accidental shrinkage of the recognized entry-point set.
        assert len(IBM_MQI_CALLS) == 25

    @pytest.mark.parametrize(
        "entry_point",
        [
            "MQSTAT",
            "MQCRTMH",
            "MQDLTMH",
            "MQSETMP",
            "MQINQMP",
            "MQDLTMP",
            "MQBUFMH",
            "MQMHBUF",
        ],
    )
    def test_status_and_message_handle_verbs_are_mq(self, entry_point):
        # MQSTAT and the message-handle / message-property verbs are MQI calls
        # like MQPUT; reported as subprogram calls they became phantom programs.
        dep = _single_dep(_call(f"{entry_point},(HCONN,HMSG,CC,RC),VL"))
        assert dep.dep_type == DependencyType.MQ
        assert dep.target == entry_point

    @pytest.mark.parametrize("entry_point", sorted(IBM_MQI_CALLS))
    def test_each_mqi_entry_point_detected(self, entry_point):
        dep = _single_dep(_call(f"'{entry_point}',(PARM1,PARM2)"))
        assert dep.dep_type == DependencyType.MQ
        assert dep.target == entry_point

    @pytest.mark.parametrize("entry_point", sorted(IBM_MQI_CALLS))
    def test_each_mqi_entry_point_case_insensitive(self, entry_point):
        # HLASM opcodes/operands are case-insensitive; lowercase must still match.
        dep = _single_dep(_call(f"'{entry_point.lower()}',(PARM1)"))
        assert dep.dep_type == DependencyType.MQ
        assert dep.target == entry_point


class TestImsEntryPoints:
    """Every IMS DL/I entry point must be detected and classified as IMS."""

    def test_dialect_set_is_complete(self):
        assert IBM_IMS_ENTRY_POINTS == frozenset(
            {"CBLTDLI", "ASMTDLI", "PLITDLI", "CEETDLI", "CTDLI", "AIBTDLI", "AERTDLI"}
        )

    @pytest.mark.parametrize("entry_point", ["AIBTDLI", "AERTDLI"])
    def test_aib_and_odba_interfaces_are_ims(self, entry_point):
        # AIBTDLI (AIB interface) and AERTDLI (ODBA) take a DL/I function
        # and an AIB, exactly like ASMTDLI takes one and a PCB.
        dep = _single_dep(_call(f"{entry_point},(GU,AIB,IOAREA),VL"))
        assert dep.dep_type == DependencyType.IMS
        assert dep.target == entry_point

    @pytest.mark.parametrize("entry_point", sorted(IBM_IMS_ENTRY_POINTS))
    def test_each_ims_entry_point_detected(self, entry_point):
        dep = _single_dep(_call(f"'{entry_point}',(GU,PCB1,SEGMENT),VL"))
        assert dep.dep_type == DependencyType.IMS
        assert dep.target == entry_point

    @pytest.mark.parametrize("entry_point", sorted(IBM_IMS_ENTRY_POINTS))
    def test_each_ims_entry_point_case_insensitive(self, entry_point):
        dep = _single_dep(_call(f"'{entry_point.lower()}',(GU,PCB1)"))
        assert dep.dep_type == DependencyType.IMS
        assert dep.target == entry_point


class TestCicsEntryPoints:
    """EXEC CICS command blocks are detected as CICS dependencies."""

    @pytest.mark.parametrize(
        "command",
        ["SEND", "RECEIVE", "LINK", "XCTL", "READ", "WRITE", "RETURN", "ABEND"],
    )
    def test_cics_command_detected(self, command):
        dep = _single_dep(_exec(f"CICS {command} MAP('MENU')"))
        assert dep.dep_type == DependencyType.CICS
        assert dep.command == f"EXEC CICS {command}"

    def test_cics_lowercase_operands(self):
        dep = _single_dep(_exec("cics send map('menu')"))
        assert dep.dep_type == DependencyType.CICS

    def test_cics_without_command_verb(self):
        # EXEC CICS with no trailing verb still classifies as CICS.
        dep = _single_dep(_exec("CICS"))
        assert dep.dep_type == DependencyType.CICS
        assert dep.command == "EXEC CICS"


class TestDb2EntryPoints:
    """EXEC SQL statement blocks are detected as DB2 dependencies."""

    @pytest.mark.parametrize(
        "stmt_type",
        ["SELECT", "INSERT", "UPDATE", "DELETE", "OPEN", "FETCH", "CLOSE", "COMMIT"],
    )
    def test_sql_statement_detected(self, stmt_type):
        dep = _single_dep(_exec(f"SQL {stmt_type} INTO :HV FROM TABLE"))
        assert dep.dep_type == DependencyType.DB2_SQL
        assert dep.command == f"EXEC SQL {stmt_type}"

    def test_sql_without_statement_type(self):
        dep = _single_dep(_exec("SQL"))
        assert dep.dep_type == DependencyType.DB2_SQL
        assert dep.command == "EXEC SQL"


class TestSubprogramEntryPoints:
    """A CALL to anything outside the known service sets is a subprogram call."""

    def test_quoted_literal_subprogram(self):
        dep = _single_dep(_call("'MYMODULE'"))
        assert dep.dep_type == DependencyType.SUBPROGRAM_CALL
        assert dep.target == "MYMODULE"

    def test_unquoted_symbol_subprogram(self):
        dep = _single_dep(_call("SUBPGM1,(R1),(R2)"))
        assert dep.dep_type == DependencyType.SUBPROGRAM_CALL
        assert dep.target == "SUBPGM1"

    def test_double_quoted_subprogram(self):
        dep = _single_dep(_call('"SUBPGM2",(R1)'))
        assert dep.dep_type == DependencyType.SUBPROGRAM_CALL
        assert dep.target == "SUBPGM2"


class TestEntryPointNonDetection:
    """Inputs that should not produce a dependency."""

    def test_empty_call_operand(self):
        assert DependencyExtractor().extract(_call("")) == []

    def test_call_with_only_quotes(self):
        # CALL '' — quotes strip to an empty target, no dependency emitted.
        assert DependencyExtractor().extract(_call("''")) == []

    def test_exec_unknown_keyword(self):
        # A keyword other than CICS / SQL / DLI is not classified.
        assert DependencyExtractor().extract(_exec("XYZ GU PCB")) == []

    @pytest.mark.parametrize("operands", ["CICSX LINK", "SQLITE SELECT", "DLIX GU"])
    def test_exec_keyword_must_be_a_whole_word(self, operands):
        assert DependencyExtractor().extract(_exec(operands)) == []

    def test_branch_instruction_not_detected(self):
        stmt = MachineInstruction(
            mnemonic="BALR",
            location=SourceLocation(line=1, column=10),
            operands="R14,R15",
        )
        assert DependencyExtractor().extract(_program_with(stmt)) == []


class TestEntryPointsEndToEnd:
    """Full source-to-dependency runs covering all entry-point families."""

    def test_all_mqi_entry_points_in_one_program(self):
        lines = ["MQALL    CSECT"]
        for ep in sorted(IBM_MQI_CALLS):
            lines.append(f"         CALL  '{ep}',(PARM)")
        lines.append("         END   MQALL")
        result = parse_hlasm("\n".join(lines) + "\n", filename="MQALL.ASM")
        assert result.success
        mq = [
            d for d in result.ast.get_dependencies() if d.dep_type == DependencyType.MQ
        ]
        assert {d.target for d in mq} == IBM_MQI_CALLS

    def test_all_ims_entry_points_in_one_program(self):
        lines = ["IMSALL   CSECT"]
        for ep in sorted(IBM_IMS_ENTRY_POINTS):
            lines.append(f"         CALL  '{ep}',(GU,PCB)")
        lines.append("         END   IMSALL")
        result = parse_hlasm("\n".join(lines) + "\n", filename="IMSALL.ASM")
        assert result.success
        ims = [
            d for d in result.ast.get_dependencies() if d.dep_type == DependencyType.IMS
        ]
        assert {d.target for d in ims} == IBM_IMS_ENTRY_POINTS

    def test_mixed_program_classifies_each_family(self):
        source = (
            "MIXED    CSECT\n"
            "         CALL  'MQPUT',(HCONN)\n"
            "         CALL  'CBLTDLI',(GU,PCB)\n"
            "         CALL  'MYRTN',(R1)\n"
            "         EXEC  CICS SEND MAP('M')\n"
            "         EXEC  SQL SELECT * FROM T\n"
            "         END   MIXED\n"
        )
        result = parse_hlasm(source)
        assert result.success
        by_type = {}
        for d in result.ast.get_dependencies():
            by_type.setdefault(d.dep_type, []).append(d.target)
        assert by_type[DependencyType.MQ] == ["MQPUT"]
        assert by_type[DependencyType.IMS] == ["CBLTDLI"]
        assert by_type[DependencyType.SUBPROGRAM_CALL] == ["MYRTN"]
        assert DependencyType.CICS in by_type
        assert DependencyType.DB2_SQL in by_type
