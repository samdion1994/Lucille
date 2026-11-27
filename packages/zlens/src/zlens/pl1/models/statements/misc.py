"""Miscellaneous statement AST nodes for PL/1 parser."""

from typing import Any

from ..ast_base import SourceLocation
from .base import PL1Statement


class IncludeDirective(PL1Statement):
    """Represents a %INCLUDE directive in PL/1 source."""

    def __init__(
        self,
        location: SourceLocation,
        *,
        member_name: str,
        library: str | None = None,
        raw_statement: str = "",
        kind: str = "preprocessor",
    ):
        super().__init__("INCLUDE", location, raw_statement=raw_statement)
        self.member_name = member_name
        self.library = library
        #: ``"preprocessor"`` (``%INCLUDE`` / ``%XINCLUDE`` / ``%COPY``),
        #: ``"librarian"`` (CA Librarian ``++INCLUDE``) or ``"panvalet"``
        #: (CA Panvalet ``-INC``), expanded by the source manager.
        self.kind = kind

    def to_dict(self) -> dict[str, Any]:
        result = super().to_dict()
        result["member_name"] = self.member_name
        if self.library:
            result["library"] = self.library
        if self.kind != "preprocessor":
            result["kind"] = self.kind
        return result


class ProcedureDecl(PL1Statement):
    """Represents a PROCEDURE declaration in PL/1 source."""

    def __init__(
        self,
        location: SourceLocation,
        *,
        name: str,
        parameters: list[str] | None = None,
        options: list[str] | None = None,
        is_entry: bool = False,
        raw_statement: str = "",
        options_detail: dict[str, str | None] | None = None,
        entry_names: list[str] | None = None,
    ):
        super().__init__("PROCEDURE", location, raw_statement=raw_statement)
        self.name = name
        self.parameters: list[str] = parameters or []
        self.options: list[str] = options or []
        #: Each option keyword with the text of its parenthesised argument
        #: (``{"OPTIONS": "MAIN, LINKAGE(SYSTEM)", "RECURSIVE": None}``).
        self.options_detail: dict[str, str | None] = options_detail or {}
        #: Further entry names from extra label prefixes (``A: B: PROC;``
        #: gives name ``B`` and entry_names ``["A"]``).
        self.entry_names: list[str] = entry_names or []
        self.is_entry = is_entry

    def to_dict(self) -> dict[str, Any]:
        result = super().to_dict()
        result.update(
            {
                "name": self.name,
                "parameters": self.parameters,
                "options": self.options,
                "options_detail": self.options_detail,
                "is_entry": self.is_entry,
            }
        )
        if self.entry_names:
            result["entry_names"] = self.entry_names
        return result


class EntryStatement(PL1Statement):
    """Represents an ENTRY statement (alternate entry point) in PL/1 source."""

    def __init__(
        self,
        location: SourceLocation,
        *,
        name: str,
        parameters: list[str] | None = None,
        raw_statement: str = "",
    ):
        super().__init__("ENTRY", location, raw_statement=raw_statement)
        self.name = name
        self.parameters: list[str] = parameters or []

    def to_dict(self) -> dict[str, Any]:
        result = super().to_dict()
        result.update(
            {
                "name": self.name,
                "parameters": self.parameters,
            }
        )
        return result
