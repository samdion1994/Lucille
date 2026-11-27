"""CALL and FETCH statement AST nodes for PL/1 parser."""

from typing import Any

from ..ast_base import SourceLocation
from .base import NestingContext, PL1Statement


class CallStatement(PL1Statement):
    """Represents a CALL statement in PL/1 source."""

    def __init__(
        self,
        location: SourceLocation,
        *,
        target: str,
        arguments: list[str] | None = None,
        is_dynamic: bool = False,
        raw_statement: str = "",
        nesting: list[NestingContext] | None = None,
        external_name: str | None = None,
        local_name: str | None = None,
        literal_arguments: list[bool] | None = None,
        is_entry_variable: bool = False,
        generic_name: str | None = None,
        statement_type: str = "CALL",
        is_builtin: bool = False,
        entry_variable: str | None = None,
    ):
        super().__init__(
            statement_type, location, raw_statement=raw_statement, nesting=nesting
        )
        #: True for a CALL of a PL/I built-in subroutine (``PLIRETC``,
        #: ``PLIDUMP``, a name declared ``BUILTIN``): it comes with the
        #: compiler, so it is not a dependency.
        self.is_builtin = is_builtin
        #: Set on a candidate the entry variable named here may hold
        #: (``DCL F ENTRY VARIABLE INIT(REALF)``, ``F = REALF;``): the
        #: program the CALL of that variable may run.
        self.entry_variable = entry_variable
        self.target = target
        self.arguments: list[str] = arguments or []
        #: Parallel to ``arguments``: True where the argument is a single
        #: string literal (``'ABC'``), whose quotes the text does not carry.
        self.literal_arguments: list[bool] = (
            literal_arguments
            if literal_arguments is not None
            else [False] * len(self.arguments)
        )
        self.is_dynamic = is_dynamic
        #: True for a CALL of a locator- or structure-qualified entry variable
        #: (``CALL P->FN``, ``CALL X.Y``): ``target`` is the whole reference,
        #: the entry is only known at run time, and it is not a dependency.
        self.is_entry_variable = is_entry_variable
        #: Set when this CALL names a GENERIC: ``target`` is one candidate
        #: member and this is the generic name the source used. Which member
        #: is chosen depends on the argument types, which are not evaluated.
        self.generic_name = generic_name
        #: Set on a CALL of a local alias: the external program it resolves to
        #: (``DCL LOCALN ENTRY EXTERNAL('REALPGM')`` or ``FETCH ... TITLE``).
        self.external_name = external_name
        #: Set on the resolved twin of an aliased CALL: the name the source used.
        self.local_name = local_name

    def to_dict(self) -> dict[str, Any]:
        result = super().to_dict()
        result.update(
            {
                "target": self.target,
                "arguments": self.arguments,
                "literal_arguments": self.literal_arguments,
                "is_dynamic": self.is_dynamic,
            }
        )
        if self.is_entry_variable:
            result["is_entry_variable"] = True
        if self.is_builtin:
            result["is_builtin"] = True
        if self.entry_variable is not None:
            result["entry_variable"] = self.entry_variable
        if self.generic_name is not None:
            result["generic_name"] = self.generic_name
        _add_alias_keys(result, self.external_name, self.local_name)
        return result


class FetchStatement(PL1Statement):
    """Represents a FETCH statement (dynamic program load) in PL/1 source."""

    def __init__(
        self,
        location: SourceLocation,
        *,
        target: str,
        raw_statement: str = "",
        nesting: list[NestingContext] | None = None,
        title: str | None = None,
        external_name: str | None = None,
        local_name: str | None = None,
    ):
        super().__init__(
            "FETCH", location, raw_statement=raw_statement, nesting=nesting
        )
        self.target = target
        #: The ``TITLE('name')`` option: the load module actually fetched.
        self.title = title
        #: Set on a FETCH of a local alias: the external program it loads.
        self.external_name = external_name
        #: Set on the resolved twin of an aliased FETCH: the name the source used.
        self.local_name = local_name

    def to_dict(self) -> dict[str, Any]:
        result = super().to_dict()
        result["target"] = self.target
        if self.title is not None:
            result["title"] = self.title
        _add_alias_keys(result, self.external_name, self.local_name)
        return result


def _add_alias_keys(
    result: dict[str, Any], external_name: str | None, local_name: str | None
) -> None:
    """Add alias keys only when set, so unaliased output is unchanged."""
    if external_name is not None:
        result["external_name"] = external_name
    if local_name is not None:
        result["local_name"] = local_name
