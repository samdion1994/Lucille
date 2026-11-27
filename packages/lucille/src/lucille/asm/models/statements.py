"""HLASM statement AST nodes."""

from typing import Any

from .ast_base import ASTNode, SourceLocation


class HlasmStatement(ASTNode):
    """Base class for all HLASM statement AST nodes."""

    def __init__(
        self,
        node_type: str,
        location: SourceLocation,
        label: str | None = None,
        opcode: str = "",
        operands: str = "",
        comment: str = "",
    ):
        super().__init__(node_type=node_type, location=location)
        self.label = label
        self.opcode = opcode
        self.operands = operands
        self.comment = comment
        #: True for a statement inside a ``MACRO`` ... ``MEND`` definition:
        #: a template, not open code, so it yields no dependency.
        self.in_macro_definition = False
        #: Where a statement that is not open code came from: the macro call
        #: that generated it or the ``COPY`` member it was included from
        #: (a :class:`~lucille.asm.macros.MacroOrigin`); None for open code.
        self.macro_origin: Any = None

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {
            "node_type": self.node_type,
            "label": self.label,
            "opcode": self.opcode,
            "operands": self.operands,
            "comment": self.comment,
            "location": self.location.to_dict(),
        }
        if self.macro_origin is not None:
            d["expanded_from"] = self.macro_origin.to_dict()
        return d


class MacroStatement(HlasmStatement):
    """AST node for HLASM macro invocation statements.

    ``EXEC`` blocks and calls of macros whose definition was found (in the
    source or the macro library) are macro statements. ``invocation`` records
    what became of the call (a :class:`~lucille.asm.macros.MacroInvocation`):
    where the definition came from and whether it was expanded.
    """

    def __init__(
        self,
        macro_name: str,
        location: SourceLocation,
        label: str | None = None,
        operands: str = "",
        parameters: list[str] | None = None,
    ):
        super().__init__(
            node_type="MACRO_STATEMENT",
            location=location,
            label=label,
            opcode=macro_name,
            operands=operands,
        )
        self.macro_name = macro_name
        self.parameters: list[str] = parameters or []
        self.invocation: Any = None

    def to_dict(self) -> dict[str, Any]:
        d = super().to_dict()
        d["macro_name"] = self.macro_name
        d["parameters"] = self.parameters
        if self.invocation is not None:
            d["invocation"] = self.invocation.to_dict()
        return d


class MachineInstruction(HlasmStatement):
    """AST node for HLASM machine instruction statements."""

    def __init__(
        self,
        mnemonic: str,
        location: SourceLocation,
        label: str | None = None,
        operands: str = "",
    ):
        super().__init__(
            node_type="MACHINE_INSTRUCTION",
            location=location,
            label=label,
            opcode=mnemonic,
            operands=operands,
        )
        self.mnemonic = mnemonic

    def to_dict(self) -> dict[str, Any]:
        d = super().to_dict()
        d["mnemonic"] = self.mnemonic
        return d


class AssemblerDirective(HlasmStatement):
    """AST node for HLASM assembler directive statements (CSECT, DSECT, USING, etc.)."""

    def __init__(
        self,
        directive: str,
        location: SourceLocation,
        label: str | None = None,
        operands: str = "",
    ):
        super().__init__(
            node_type="ASSEMBLER_DIRECTIVE",
            location=location,
            label=label,
            opcode=directive,
            operands=operands,
        )
        self.directive = directive

    def to_dict(self) -> dict[str, Any]:
        d = super().to_dict()
        d["directive"] = self.directive
        return d


__all__ = [
    "HlasmStatement",
    "MacroStatement",
    "MachineInstruction",
    "AssemblerDirective",
]
