"""Micro Focus COBOL dialect specification.

Supports Micro Focus extensions including ``SCREEN SECTION``, ``COMP-5`` and
``COMP-X`` / ``COMP-6`` binary/packed usages, ``$SET`` compiler directives,
``>>`` free-format conditional directives, and IBM-compatible middleware
(``EXEC SQL``, ``EXEC CICS``, ``EXEC DLI``).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType

from ..models.program import CobolProgram
from ..plugins.options import DialectType
from .base import CobolDialect, DialectDiagnostic, register_dialect
from .ibm_enterprise import IBMEnterpriseCobol

#: Micro Focus COBOL intrinsic functions (IBM/ISO standard + Micro Focus extensions).
MICRO_FOCUS_INTRINSIC_FUNCTIONS: frozenset[str] = frozenset(
    IBMEnterpriseCobol.IBM_INTRINSIC_FUNCTIONS
) | frozenset(
    {
        "CHAR-NATIONAL",
        "CONCATENATE",
        "EXCEPTION-FILE",
        "EXCEPTION-LOCATION",
        "EXCEPTION-STATEMENT",
        "EXCEPTION-STATUS",
        "FRACTION-PART",
        "HIGHEST-ALGEBRAIC",
        "LENGTH-AN",
        "LOCALE-DATE",
        "LOCALE-TIME",
        "LOCALE-TIME-FROM-SECONDS",
        "LOWEST-ALGEBRAIC",
        "STORED-CHAR-LENGTH",
        "SUBSTITUTE",
        "SUBSTITUTE-CASE",
    }
)

#: Micro Focus extra reserved type/usage words mapped to TokenType member names.
MICRO_FOCUS_EXTRA_RESERVED_WORDS: Mapping[str, str] = MappingProxyType(
    {
        "COMP-X": "COMP_5",
        "COMPUTATIONAL-X": "COMP_5",
        "COMP-6": "COMP_3",
        "COMPUTATIONAL-6": "COMP_3",
        "BINARY-CHAR": "COMP",
        "BINARY-SHORT": "COMP",
        "BINARY-LONG": "COMP",
        "BINARY-DOUBLE": "COMP",
        "FLOAT-SHORT": "COMP_1",
        "FLOAT-LONG": "COMP_2",
        "FLOAT-EXTENDED": "COMP_2",
        "PROGRAM-POINTER": "COMP_5",
    }
)


@dataclass(frozen=True)
class MicroFocusDialect(CobolDialect):
    """Micro Focus COBOL dialect specification."""

    dialect_type: DialectType = DialectType.MICRO_FOCUS
    name: str = "Micro Focus COBOL"
    intrinsic_functions: frozenset[str] = MICRO_FOCUS_INTRINSIC_FUNCTIONS
    extra_reserved_words: Mapping[str, str] = field(
        default_factory=lambda: MICRO_FOCUS_EXTRA_RESERVED_WORDS
    )
    unreserved_words: frozenset[str] = frozenset()
    allows_exec_sql: bool = True
    allows_exec_cics: bool = True
    allows_exec_ims: bool = True
    allows_screen_section: bool = True
    allows_comp_3: bool = True
    allows_comp_5: bool = True
    allows_display_1: bool = True
    allows_free_directives: bool = True
    allows_dollar_set: bool = True

    def validate_ast(self, ast: CobolProgram) -> list[DialectDiagnostic]:
        """Micro Focus accepts both Micro Focus and IBM-compatible extensions."""
        return []


MICRO_FOCUS_DIALECT = register_dialect(MicroFocusDialect())

__all__ = [
    "MICRO_FOCUS_DIALECT",
    "MICRO_FOCUS_EXTRA_RESERVED_WORDS",
    "MICRO_FOCUS_INTRINSIC_FUNCTIONS",
    "MicroFocusDialect",
]
