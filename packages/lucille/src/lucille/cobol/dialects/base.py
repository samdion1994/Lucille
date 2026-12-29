"""Base COBOL dialect specification, diagnostics, and registry.

Each dialect provides a frozen :class:`CobolDialect` specification describing
its reserved-word adjustments, intrinsic functions, allowed language
extensions, and post-parse AST validation (:meth:`CobolDialect.validate_ast`).
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any

from ..models.program import CobolProgram
from ..models.sql_statements import ExecSQLStatement
from ..plugins.options import DialectType

_EMPTY_RESERVED: Mapping[str, str] = MappingProxyType({})
_QUOTED_LITERAL_RE = re.compile(r"'[^']*'|\"[^\"]*\"")
_FUNCTION_CALL_RE = re.compile(
    r"(?<![A-Z0-9-])FUNCTION\s+([A-Z][A-Z0-9-]*)(?![A-Z0-9-])(\s*\()?"
)


@dataclass(frozen=True)
class DialectDiagnostic:
    """A dialect conformance diagnostic produced by :meth:`CobolDialect.validate_ast`."""

    code: str
    message: str
    severity: str = "error"
    line: int = 1
    column: int = 1
    construct: str = ""

    def to_dict(self) -> dict[str, Any]:
        """Serialize diagnostic fields to a JSON-friendly dictionary."""
        return {
            "code": self.code,
            "message": self.message,
            "severity": self.severity,
            "line": self.line,
            "column": self.column,
            "construct": self.construct,
        }


@dataclass(frozen=True)
class CobolDialect:
    """Frozen specification for a COBOL compiler dialect.

    Attributes:
        dialect_type: Corresponding :class:`DialectType` enum member.
        name: Human-readable dialect name.
        intrinsic_functions: Uppercase intrinsic function names recognized by
            this dialect.
        extra_reserved_words: Mapping from uppercase word to ``TokenType``
            member name (e.g. ``{"BINARY-LONG": "COMP"}``) added to
            ``CobolLexer`` keyword lookup for this dialect.
        unreserved_words: Uppercase words removed from ``CobolLexer.KEYWORDS``
            for this dialect so they lex as ``IDENTIFIER``.
        allows_exec_sql: Whether embedded ``EXEC SQL`` is permitted.
        allows_exec_cics: Whether embedded ``EXEC CICS`` is permitted.
        allows_exec_ims: Whether embedded ``EXEC IMS`` / ``EXEC DLI`` is
            permitted.
        allows_screen_section: Whether ``SCREEN SECTION`` is part of the
            dialect.
        allows_comp_3: Whether ``COMP-3`` / ``COMPUTATIONAL-3`` is permitted.
        allows_comp_5: Whether ``COMP-5`` / ``COMPUTATIONAL-5`` is permitted.
        allows_display_1: Whether ``DISPLAY-1`` (DBCS) is permitted.
        allows_free_directives: Whether ``>>`` compiler directives
            (``>>DEFINE``, ``>>IF``, ``>>SOURCE``, ...) are permitted.
        allows_dollar_set: Whether Micro Focus ``$SET`` compiler directives are
            permitted.
    """

    dialect_type: DialectType
    name: str
    intrinsic_functions: frozenset[str] = frozenset()
    extra_reserved_words: Mapping[str, str] = field(
        default_factory=lambda: _EMPTY_RESERVED
    )
    unreserved_words: frozenset[str] = frozenset()
    allows_exec_sql: bool = True
    allows_exec_cics: bool = True
    allows_exec_ims: bool = True
    allows_screen_section: bool = False
    allows_comp_3: bool = True
    allows_comp_5: bool = True
    allows_display_1: bool = True
    allows_free_directives: bool = True
    allows_dollar_set: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.extra_reserved_words, MappingProxyType):
            normalized = {k.upper(): v for k, v in self.extra_reserved_words.items()}
            object.__setattr__(
                self, "extra_reserved_words", MappingProxyType(normalized)
            )

    def is_intrinsic_function(self, name: str) -> bool:
        """Return True if *name* is an intrinsic function in this dialect."""
        return name.strip().upper() in self.intrinsic_functions

    def validate_ast(self, ast: CobolProgram) -> list[DialectDiagnostic]:
        """Validate a parsed :class:`CobolProgram` against this dialect's rules.

        Subclasses override this method to report dialect violations. The base
        implementation returns no diagnostics.
        """
        return []


# -- Shared AST inspection helpers for dialect validators ---------------------


def node_position(node: Any) -> tuple[int, int]:
    """Return ``(line, column)`` for an AST node, defaulting to ``(1, 1)``."""
    loc = getattr(node, "location", None)
    if loc is None:
        return 1, 1
    line = getattr(loc, "line", 1)
    column = getattr(loc, "column", 1)
    return (line if isinstance(line, int) and line > 0 else 1), (
        column if isinstance(column, int) and column > 0 else 1
    )


def iter_data_division_sql(unit: CobolProgram) -> list[ExecSQLStatement]:
    """Return all ``ExecSQLStatement`` nodes attached to *unit*'s DATA DIVISION."""
    data_div = unit.data_division
    if data_div is None:
        return []
    found: list[ExecSQLStatement] = []
    for section in data_div.sections:
        for child in getattr(section, "children", ()):
            if isinstance(child, ExecSQLStatement):
                found.append(child)
    return found


_NON_EXPR_DICT_KEYS: frozenset[str] = frozenset(
    {
        "location",
        "metadata",
        "called_program",
        "stop_type",
        "program_names",
        "entry_name",
        "assign_to",
        "cics_text",
        "ims_text",
        "sql_text",
    }
)
_SKIP_OPERANDS_STMT_TYPES: frozenset[str] = frozenset(
    {"CALL", "CANCEL", "ENTRY", "STOP", "EXEC CICS", "EXEC IMS", "EXEC SQL"}
)
_SKIP_EXEC_NODE_TYPES: frozenset[str] = frozenset({"EXEC_CICS", "EXEC_IMS", "EXEC_SQL"})


def _statement_expression_texts(node: Any, *, top: bool = True) -> list[str]:
    """Extract non-literal expression strings from a serialized statement dict."""
    if isinstance(node, dict):
        if (not top and node.get("node_type") == "Statement") or (
            node.get("node_type") in _SKIP_EXEC_NODE_TYPES
        ):
            return []
        if node.get("type") == "Literal" and node.get("quoted"):
            return []
        skip_operands = top and node.get("statement_type") in _SKIP_OPERANDS_STMT_TYPES
        return [
            text
            for key, value in node.items()
            if key not in _NON_EXPR_DICT_KEYS
            and not (skip_operands and key == "operands")
            for text in _statement_expression_texts(value, top=False)
        ]
    if isinstance(node, list):
        return [
            text
            for item in node
            for text in _statement_expression_texts(item, top=False)
        ]
    if isinstance(node, str):
        return [_QUOTED_LITERAL_RE.sub(" ", node)]
    return []


def extract_function_calls(
    ast: CobolProgram,
) -> list[tuple[str, bool, int, int]]:
    """Find ``FUNCTION <name>`` invocations across all statements in *ast*.

    Returns a list of ``(uppercase_name, has_parens, line, column)`` tuples,
    excluding user-defined functions declared in any unit's REPOSITORY.
    """
    user_functions: set[str] = set()
    for unit in ast.program_units():
        user_functions.update(unit.user_function_names())

    calls: list[tuple[str, bool, int, int]] = []
    for stmt in ast.get_all_statements():
        line, col = node_position(stmt)
        seen_in_stmt: set[str] = set()
        for raw_text in _statement_expression_texts(stmt.to_dict()):
            for match in _FUNCTION_CALL_RE.finditer(raw_text.upper()):
                name = match.group(1)
                if name in user_functions or name in seen_in_stmt:
                    continue
                seen_in_stmt.add(name)
                calls.append((name, bool(match.group(2)), line, col))
    return calls


# -- Dialect registry ---------------------------------------------------------

_DIALECT_REGISTRY: dict[DialectType, CobolDialect] = {}
_DIALECT_ALIASES: dict[str, DialectType] = {
    "ibm-enterprise": DialectType.IBM_ENTERPRISE,
    "ibm_enterprise": DialectType.IBM_ENTERPRISE,
    "ansi-cobol": DialectType.ANSI_COBOL,
    "ansi_cobol": DialectType.ANSI_COBOL,
    "micro-focus": DialectType.MICRO_FOCUS,
    "micro_focus": DialectType.MICRO_FOCUS,
    "gnu-cobol": DialectType.GNU_COBOL,
    "gnu_cobol": DialectType.GNU_COBOL,
}


def register_dialect(dialect: CobolDialect) -> CobolDialect:
    """Register *dialect* in the global registry and return it."""
    _DIALECT_REGISTRY[dialect.dialect_type] = dialect
    return dialect


def get_dialect(
    dialect: DialectType | str = DialectType.IBM_ENTERPRISE,
) -> CobolDialect:
    """Look up the :class:`CobolDialect` specification for *dialect*.

    Accepts a :class:`DialectType` member or a CLI/config dialect name such as
    ``"ibm-enterprise"``, ``"ansi-cobol"``, ``"micro-focus"``, or
    ``"gnu-cobol"``.
    """
    if isinstance(dialect, str):
        normalized = dialect.strip().lower()
        resolved = _DIALECT_ALIASES.get(normalized)
        if resolved is None:
            valid = ", ".join(sorted(k for k in _DIALECT_ALIASES if "-" in k))
            raise ValueError(f"Unknown COBOL dialect {dialect!r} (valid: {valid})")
        dialect_type = resolved
    elif isinstance(dialect, DialectType):
        dialect_type = dialect
    else:
        raise TypeError(
            f"dialect must be a DialectType or str, got {type(dialect).__name__}"
        )

    spec = _DIALECT_REGISTRY.get(dialect_type)
    if spec is None:
        raise KeyError(f"Dialect {dialect_type!r} is not registered")
    return spec


__all__ = [
    "CobolDialect",
    "DialectDiagnostic",
    "extract_function_calls",
    "get_dialect",
    "iter_data_division_sql",
    "node_position",
    "register_dialect",
]
