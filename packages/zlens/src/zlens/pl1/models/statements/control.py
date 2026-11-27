"""Control flow statement AST nodes for PL/1 parser."""

from typing import Any

from ..ast_base import SourceLocation
from .base import NestingContext, PL1Statement


class IfStatement(PL1Statement):
    """Represents an IF/THEN/ELSE statement in PL/1 source."""

    def __init__(
        self,
        location: SourceLocation,
        *,
        condition: str = "",
        raw_statement: str = "",
        nesting: list[NestingContext] | None = None,
    ):
        super().__init__("IF", location, raw_statement=raw_statement, nesting=nesting)
        self.condition = condition

    def to_dict(self) -> dict[str, Any]:
        result = super().to_dict()
        result["condition"] = self.condition
        return result


class DoStatement(PL1Statement):
    """Represents a DO block statement in PL/1 source."""

    def __init__(
        self,
        location: SourceLocation,
        *,
        condition: str = "",
        raw_statement: str = "",
        nesting: list[NestingContext] | None = None,
    ):
        super().__init__("DO", location, raw_statement=raw_statement, nesting=nesting)
        self.condition = condition

    def to_dict(self) -> dict[str, Any]:
        result = super().to_dict()
        result["condition"] = self.condition
        return result


class SelectStatement(PL1Statement):
    """Represents a SELECT/WHEN statement in PL/1 source."""

    def __init__(
        self,
        location: SourceLocation,
        *,
        condition: str = "",
        raw_statement: str = "",
        nesting: list[NestingContext] | None = None,
    ):
        super().__init__(
            "SELECT", location, raw_statement=raw_statement, nesting=nesting
        )
        self.condition = condition

    def to_dict(self) -> dict[str, Any]:
        result = super().to_dict()
        result["condition"] = self.condition
        return result
