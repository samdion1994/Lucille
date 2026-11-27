"""Dependency node types for HLASM parser."""

from dataclasses import dataclass
from enum import Enum
from typing import Any

from .ast_base import ASTNode, SourceLocation


class DependencyType(Enum):
    """Types of external dependencies detectable in HLASM source."""

    SUBPROGRAM_CALL = "subprogram_call"
    CICS = "cics"
    IMS = "ims"
    MQ = "mq"
    DB2_SQL = "db2_sql"
    ZOS_SERVICE = "zos_service"
    COPYBOOK = "copybook"
    #: A macro whose definition came from the macro library (SYSLIB).
    MACRO = "macro"


@dataclass
class DependencyNode(ASTNode):
    """AST node representing an external dependency detected in HLASM code."""

    dep_type: DependencyType
    target: str  # e.g. 'CBLTDLI', 'MQPUT', 'MYMODULE'
    command: str  # e.g. 'EXEC CICS SEND', 'CALL', 'BALR'
    raw_operands: str  # raw operand text from source
    resolved_from: str | None  # symbol whose value resolved to ``target``
    expanded_from: str | None  # macro / COPY member that generated it

    def __init__(
        self,
        dep_type: DependencyType,
        target: str,
        command: str,
        raw_operands: str,
        source_location: SourceLocation,
        resolved_from: str | None = None,
        expanded_from: str | None = None,
    ):
        super().__init__(node_type="DEPENDENCY", location=source_location)
        self.dep_type = dep_type
        self.target = target
        self.command = command
        self.raw_operands = raw_operands
        # When the call target was given as a storage field (a "variable")
        # rather than a literal, ``resolved_from`` records the original symbol
        # name while ``target`` holds the resolved program name.
        self.resolved_from = resolved_from
        # A dependency found in code a macro call generated (or a COPY member
        # included) names that macro/member; None for open code.
        self.expanded_from = expanded_from

    def to_dict(self) -> dict[str, Any]:
        """Convert to dictionary representation."""
        result: dict[str, Any] = {
            "node_type": self.node_type,
            "dep_type": self.dep_type.value,
            "target": self.target,
            "command": self.command,
            "raw_operands": self.raw_operands,
            "location": self.location.to_dict(),
        }
        if self.resolved_from is not None:
            result["resolved_from"] = self.resolved_from
        if self.expanded_from is not None:
            result["expanded_from"] = self.expanded_from
        return result


__all__ = ["DependencyType", "DependencyNode"]
