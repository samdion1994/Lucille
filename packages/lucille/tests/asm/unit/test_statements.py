"""Tests for HLASM statement AST nodes and their JSON serialization."""

from lucille.asm.models.ast_base import SourceLocation
from lucille.asm.models.statements import (
    AssemblerDirective,
    HlasmStatement,
    MachineInstruction,
    MacroStatement,
)


def _loc() -> SourceLocation:
    return SourceLocation(line=3, column=10)


class TestHlasmStatement:
    def test_to_dict(self):
        stmt = HlasmStatement(
            node_type="HLASM_STATEMENT",
            location=_loc(),
            label="LBL",
            opcode="LR",
            operands="R1,R2",
            comment="move",
        )
        d = stmt.to_dict()
        assert d["node_type"] == "HLASM_STATEMENT"
        assert d["label"] == "LBL"
        assert d["opcode"] == "LR"
        assert d["operands"] == "R1,R2"
        assert d["comment"] == "move"
        assert d["location"]["line"] == 3


class TestMacroStatement:
    def test_fields(self):
        stmt = MacroStatement(
            macro_name="EXEC",
            location=_loc(),
            label="L1",
            operands="CICS SEND",
            parameters=["CICS", "SEND"],
        )
        assert stmt.macro_name == "EXEC"
        assert stmt.opcode == "EXEC"
        assert stmt.parameters == ["CICS", "SEND"]

    def test_parameters_default_empty(self):
        stmt = MacroStatement(macro_name="EXEC", location=_loc())
        assert stmt.parameters == []

    def test_to_dict(self):
        stmt = MacroStatement(macro_name="EXEC", location=_loc(), operands="SQL SELECT")
        d = stmt.to_dict()
        assert d["node_type"] == "MACRO_STATEMENT"
        assert d["macro_name"] == "EXEC"
        assert d["parameters"] == []


class TestMachineInstruction:
    def test_to_dict(self):
        stmt = MachineInstruction(mnemonic="CALL", location=_loc(), operands="'MQPUT'")
        d = stmt.to_dict()
        assert d["node_type"] == "MACHINE_INSTRUCTION"
        assert d["mnemonic"] == "CALL"
        assert d["opcode"] == "CALL"


class TestAssemblerDirective:
    def test_to_dict(self):
        stmt = AssemblerDirective(directive="CSECT", location=_loc(), label="MYPGM")
        d = stmt.to_dict()
        assert d["node_type"] == "ASSEMBLER_DIRECTIVE"
        assert d["directive"] == "CSECT"
        assert d["label"] == "MYPGM"
