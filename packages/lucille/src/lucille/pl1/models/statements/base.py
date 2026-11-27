"""Base statement AST node classes for PL/1 parser."""

from dataclasses import dataclass
from typing import Any

from ..ast_base import ASTNode, SourceLocation


@dataclass
class NestingContext:
    """Describes the control-flow block that encloses a statement."""

    type: str  # "IF", "ELSE", "SELECT/WHEN", "DO"
    keyword_line: int  # line where the control-flow keyword appears
    condition: str = ""  # condition expression (for IF/WHEN/DO WHILE)


class PL1Statement(ASTNode):
    """Base class for all PL/1 statement AST nodes."""

    def __init__(
        self,
        statement_type: str,
        location: SourceLocation,
        *,
        raw_statement: str = "",
        nesting: list[NestingContext] | None = None,
    ):
        super().__init__("Statement", location)
        self.statement_type = statement_type
        self.raw_statement = raw_statement
        self.nesting: list[NestingContext] = nesting or []

    def to_dict(self) -> dict[str, Any]:
        result: dict[str, Any] = {
            "node_type": self.node_type,
            "statement_type": self.statement_type,
            "location": self.location.to_dict(),
        }
        result["raw_statement"] = self.raw_statement
        result["nesting"] = [
            {"type": n.type, "keyword_line": n.keyword_line, "condition": n.condition}
            for n in self.nesting
        ]
        return result
