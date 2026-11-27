"""HLASM program AST node."""

from typing import Any

from .ast_base import ASTNode, SourceLocation
from .dependencies import DependencyNode
from .schema import AST_SCHEMA_VERSION


class HlasmProgram(ASTNode):
    """Root AST node representing a parsed HLASM program."""

    def __init__(
        self,
        program_name: str,
        location: SourceLocation | None = None,
    ):
        if location is None:
            location = SourceLocation(line=1, column=1)
        super().__init__(node_type="HLASM_PROGRAM", location=location)
        self.program_name = program_name
        self.csects: list[str] = []
        self.dsects: list[str] = []
        self.dependencies: list[DependencyNode] = []
        #: Every macro call and included member, and what became of it
        #: (:class:`~lucille.asm.macros.MacroInvocation`).
        self.macro_invocations: list[Any] = []

    def get_dependencies(self) -> list[DependencyNode]:
        """Return all dependency nodes collected during parsing."""
        return list(self.dependencies)

    def add_dependency(self, dep: DependencyNode) -> None:
        """Add a dependency node."""
        self.dependencies.append(dep)

    def to_dict(self) -> dict[str, Any]:
        """Convert to dictionary representation."""
        return {
            "schema_version": AST_SCHEMA_VERSION,
            "node_type": self.node_type,
            "program_name": self.program_name,
            "location": self.location.to_dict(),
            "csects": self.csects,
            "dsects": self.dsects,
            "dependencies": [dep.to_dict() for dep in self.dependencies],
            "macro_invocations": [inv.to_dict() for inv in self.macro_invocations],
            "children_count": len(self.children),
        }


__all__ = ["HlasmProgram"]
