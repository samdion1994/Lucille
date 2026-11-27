"""PL/1 program structure nodes.

This module implements the high-level structural elements of PL/1 programs
including the program node, procedure nodes, and block nodes with full
JSON serialization support.
"""

import json
from typing import Any

from ..plugins import SerializationConfig
from .ast_base import ASTNode, SourceLocation, ValidationResult
from .schema import AST_SCHEMA_VERSION
from .statements import (
    CallStatement,
    EntryStatement,
    FetchStatement,
    IncludeDirective,
    PL1Statement,
    ProcedureDecl,
)


class PL1Block(ASTNode):
    """AST node for a PL/1 BEGIN/END block."""

    def __init__(self, block_name: str, location: SourceLocation):
        super().__init__("Block", location)
        self.block_name = block_name
        self.statements: list[PL1Statement] = []

    def add_statement(self, statement: PL1Statement) -> None:
        """Add a statement to this block."""
        self.add_child(statement)
        self.statements.append(statement)

    def to_dict(self) -> dict[str, Any]:
        return {
            "node_type": self.node_type,
            "block_name": self.block_name,
            "location": self.location.to_dict(),
            "statements": [s.to_dict() for s in self.statements],
        }


class PL1Procedure(ASTNode):
    """AST node for a PL/1 procedure declaration."""

    def __init__(self, procedure_name: str, location: SourceLocation):
        super().__init__("Procedure", location)
        self.procedure_name = procedure_name
        self.parameters: list[str] = []
        self.options: list[str] = []
        self.statements: list[PL1Statement] = []
        self.entry_points: list[EntryStatement] = []

    def add_statement(self, statement: PL1Statement) -> None:
        """Add a statement to this procedure."""
        self.add_child(statement)
        self.statements.append(statement)

    def add_entry_point(self, entry: EntryStatement) -> None:
        """Add an entry point to this procedure."""
        self.add_child(entry)
        self.entry_points.append(entry)

    def to_dict(self) -> dict[str, Any]:
        return {
            "node_type": self.node_type,
            "procedure_name": self.procedure_name,
            "location": self.location.to_dict(),
            "parameters": self.parameters,
            "options": self.options,
            "statements": [s.to_dict() for s in self.statements],
            "entry_points": [e.to_dict() for e in self.entry_points],
        }


class PL1Program(ASTNode):
    """AST node representing a complete PL/1 program."""

    def __init__(self, file_name: str, location: SourceLocation | None = None):
        super().__init__("Program", location or SourceLocation(1, 1))
        self.file_name = file_name
        self.program_name: str | None = None
        self.calls: list[CallStatement] = []
        self.includes: list[IncludeDirective] = []
        self.fetches: list[FetchStatement] = []
        self.procedures: list[ProcedureDecl] = []
        self.entry_points: list[EntryStatement] = []

    @property
    def dependencies(self) -> list[str]:
        """Return a deduplicated list of all external dependencies."""
        deps: set[str] = set()
        for call in self.calls:
            if not call.is_entry_variable and not call.is_builtin:
                deps.add(call.target.upper())
        for fetch in self.fetches:
            deps.add(fetch.target.upper())
        for inc in self.includes:
            deps.add(inc.member_name.upper())
        return sorted(deps)

    @property
    def call_targets(self) -> list[str]:
        """Return a deduplicated list of CALL targets only."""
        return sorted(
            {
                c.target.upper()
                for c in self.calls
                if not c.is_entry_variable and not c.is_builtin
            }
        )

    def get_all_statements(self) -> list[PL1Statement]:
        """Get all statements in the program via AST traversal."""
        return [
            node
            for node in self.traverse_depth_first()
            if isinstance(node, PL1Statement)
        ]

    def find_statements(self, stmt_type: str | None = None) -> list[PL1Statement]:
        """Find statements by type."""
        all_statements = self.get_all_statements()
        if stmt_type is None:
            return all_statements
        return [s for s in all_statements if s.statement_type == stmt_type]

    def get_statistics(self) -> dict[str, int]:
        """Calculate and return program statistics."""
        return {
            "total_calls": len(self.calls),
            "total_includes": len(self.includes),
            "total_fetches": len(self.fetches),
            "total_procedures": len(self.procedures),
            "total_entry_points": len(self.entry_points),
            "total_dependencies": len(self.dependencies),
        }

    def validate(self) -> ValidationResult:
        """Validate the PL/1 program structure."""
        result = ValidationResult()
        if not self.file_name:
            result.add_error("Missing file name")
        return result

    def to_dict(self, config: SerializationConfig | None = None) -> dict[str, Any]:
        """Convert to a JSON-serializable dictionary."""
        if config is None:
            config = SerializationConfig()

        result: dict[str, Any] = {
            "schema_version": AST_SCHEMA_VERSION,
            "node_type": self.node_type,
            "file_name": self.file_name,
            "program_name": self.program_name,
            "location": self.location.to_dict(),
            "calls": [c.to_dict() for c in self.calls],
            "includes": [i.to_dict() for i in self.includes],
            "fetches": [f.to_dict() for f in self.fetches],
            "procedures": [p.to_dict() for p in self.procedures],
            "entry_points": [e.to_dict() for e in self.entry_points],
            "dependencies": self.dependencies,
            "call_targets": self.call_targets,
            "statistics": self.get_statistics(),
        }

        if config.include_metadata and self._metadata:
            result["metadata"] = self._metadata

        return result

    def to_json(self, indent: int | None = 2) -> str:
        """Serialize to a JSON string."""
        return json.dumps(self.to_dict(), indent=indent)


__all__ = [
    "PL1Program",
    "PL1Procedure",
    "PL1Block",
]
