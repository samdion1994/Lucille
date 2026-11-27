"""Where something is in a source file."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

__all__ = ["LOCATION_JSON_SCHEMA", "SourceLocation"]


@dataclass(slots=True)
class SourceLocation:
    """A 1-based line and column, and optionally a length in characters."""

    line: int
    column: int
    length: int | None = None

    def to_dict(self) -> dict[str, Any]:
        """``{"line", "column"}``, plus ``"length"`` when it is known."""
        result: dict[str, Any] = {"line": self.line, "column": self.column}
        if self.length is not None:
            result["length"] = self.length
        return result

    def __str__(self) -> str:
        if self.length is not None:
            return f"Line {self.line}, Column {self.column} (length {self.length})"
        return f"Line {self.line}, Column {self.column}"


#: JSON Schema of :meth:`SourceLocation.to_dict`, shared by every
#: language's AST schema (#63).
LOCATION_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["line", "column"],
    "properties": {
        "line": {"type": "integer"},
        "column": {"type": "integer"},
        "length": {"type": "integer"},
    },
    "additionalProperties": False,
}
