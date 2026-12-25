"""GnuCOBOL dialect specification.

Supports GnuCOBOL fixed-size binary and vendor usages (``BINARY-CHAR``,
``BINARY-SHORT``, ``BINARY-LONG``, ``BINARY-DOUBLE``, ``BINARY-C-LONG``,
``SIGNED-*``, ``UNSIGNED-*``, ``COMP-X``, ``COMP-6``, ``FLOAT-*``,
``PROGRAM-POINTER``), ``SCREEN SECTION``, free-format compiler directives
(``>>DEFINE`` / ``>>IF`` / ``>>ELSE`` / ``>>END-IF`` / ``>>SOURCE``), and
GnuCOBOL intrinsic functions.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType

from ..models.program import CobolProgram
from ..plugins.options import DialectType
from .ansi_cobol import ANSI_INTRINSIC_FUNCTIONS
from .base import CobolDialect, DialectDiagnostic, node_position, register_dialect

#: GnuCOBOL intrinsic functions (standard COBOL-85/2002/2014 + GnuCOBOL extensions).
GNU_COBOL_INTRINSIC_FUNCTIONS: frozenset[str] = ANSI_INTRINSIC_FUNCTIONS | frozenset(
    {
        # COBOL 2002/2014 & GnuCOBOL extensions
        "ADD-DURATION",
        "BASECONVERT",
        "BIT-OF",
        "BIT-TO-CHAR",
        "BOOLEAN-OF-INTEGER",
        "CHAR-NATIONAL",
        "CONCATENATE",
        "CONTENT-LENGTH",
        "CONTENT-OF",
        "CONVERT",
        "CURRENCY-SYMBOL",
        "DATE-TO-YYYYMMDD",
        "DAY-TO-YYYYDDD",
        "DISPLAY-OF",
        "EXCEPTION-FILE",
        "EXCEPTION-FILE-N",
        "EXCEPTION-LOCATION",
        "EXCEPTION-LOCATION-N",
        "EXCEPTION-STATEMENT",
        "EXCEPTION-STATUS",
        "EXTRACT-DATE-TIME",
        "FIND-DURATION",
        "FRACTION-PART",
        "HEX-OF",
        "HEX-TO-CHAR",
        "HIGHEST-ALGEBRAIC",
        "INTEGER-OF-BOOLEAN",
        "LENGTH-AN",
        "LOCALE-COMPARE",
        "LOCALE-DATE",
        "LOCALE-TIME",
        "LOCALE-TIME-FROM-SECONDS",
        "LOWEST-ALGEBRAIC",
        "MODULE-CALLER-ID",
        "MODULE-DATE",
        "MODULE-FORMATTED-DATE",
        "MODULE-ID",
        "MODULE-PATH",
        "MODULE-SOURCE",
        "MODULE-TIME",
        "MONETARY-DECIMAL-POINT",
        "MONETARY-THOUSANDS-SEPARATOR",
        "NATIONAL-OF",
        "NUMERIC-DECIMAL-POINT",
        "NUMERIC-THOUSANDS-SEPARATOR",
        "STANDARD-COMPARE",
        "STORED-CHAR-LENGTH",
        "SUBSTITUTE",
        "SUBSTITUTE-CASE",
        "SUBTRACT-DURATION",
        "TEST-DATE-TIME",
        "YEAR-TO-YYYY",
    }
)

#: GnuCOBOL extra reserved type/usage words mapped to TokenType member names.
GNU_COBOL_EXTRA_RESERVED_WORDS: Mapping[str, str] = MappingProxyType(
    {
        "BINARY-CHAR": "COMP",
        "BINARY-SHORT": "COMP",
        "BINARY-LONG": "COMP",
        "BINARY-DOUBLE": "COMP",
        "BINARY-C-LONG": "COMP_5",
        "SIGNED-SHORT": "COMP_5",
        "SIGNED-INT": "COMP_5",
        "SIGNED-LONG": "COMP_5",
        "UNSIGNED-SHORT": "COMP_5",
        "UNSIGNED-INT": "COMP_5",
        "UNSIGNED-LONG": "COMP_5",
        "COMP-X": "COMP_5",
        "COMPUTATIONAL-X": "COMP_5",
        "COMP-6": "COMP_3",
        "COMPUTATIONAL-6": "COMP_3",
        "FLOAT-SHORT": "COMP_1",
        "FLOAT-LONG": "COMP_2",
        "FLOAT-EXTENDED": "COMP_2",
        "FLOAT-BINARY-32": "COMP_1",
        "FLOAT-BINARY-64": "COMP_2",
        "FLOAT-BINARY-128": "COMP_2",
        "FLOAT-DECIMAL-16": "COMP_2",
        "FLOAT-DECIMAL-34": "COMP_2",
        "PROGRAM-POINTER": "COMP_5",
    }
)

#: IBM z/OS-only listing/service keywords not reserved in GnuCOBOL.
GNU_COBOL_UNRESERVED_WORDS: frozenset[str] = frozenset(
    {"EJECT", "SKIP1", "SKIP2", "SKIP3", "SERVICE"}
)


@dataclass(frozen=True)
class GnuCobolDialect(CobolDialect):
    """GnuCOBOL dialect specification."""

    dialect_type: DialectType = DialectType.GNU_COBOL
    name: str = "GnuCOBOL"
    intrinsic_functions: frozenset[str] = GNU_COBOL_INTRINSIC_FUNCTIONS
    extra_reserved_words: Mapping[str, str] = field(
        default_factory=lambda: GNU_COBOL_EXTRA_RESERVED_WORDS
    )
    unreserved_words: frozenset[str] = GNU_COBOL_UNRESERVED_WORDS
    allows_exec_sql: bool = True
    allows_exec_cics: bool = False
    allows_exec_ims: bool = False
    allows_screen_section: bool = True
    allows_comp_3: bool = True
    allows_comp_5: bool = True
    allows_display_1: bool = True
    allows_free_directives: bool = True
    allows_dollar_set: bool = True

    def validate_ast(self, ast: CobolProgram) -> list[DialectDiagnostic]:
        """Warn on z/OS-only middleware blocks (EXEC CICS, EXEC DLI/IMS)."""
        diagnostics: list[DialectDiagnostic] = []
        for stmt in ast.get_cics_statements():
            line, col = node_position(stmt)
            diagnostics.append(
                DialectDiagnostic(
                    code="GNU-EXEC-CICS",
                    message=(
                        "EXEC CICS is a mainframe CICS extension not natively "
                        "supported by GnuCOBOL"
                    ),
                    severity="warning",
                    line=line,
                    column=col,
                    construct="EXEC CICS",
                )
            )
        for stmt in ast.get_ims_statements():
            line, col = node_position(stmt)
            diagnostics.append(
                DialectDiagnostic(
                    code="GNU-EXEC-IMS",
                    message=(
                        "EXEC DLI/IMS is a mainframe IMS extension not natively "
                        "supported by GnuCOBOL"
                    ),
                    severity="warning",
                    line=line,
                    column=col,
                    construct="EXEC DLI",
                )
            )
        return diagnostics


GNU_COBOL_DIALECT = register_dialect(GnuCobolDialect())

__all__ = [
    "GNU_COBOL_DIALECT",
    "GNU_COBOL_EXTRA_RESERVED_WORDS",
    "GNU_COBOL_INTRINSIC_FUNCTIONS",
    "GNU_COBOL_UNRESERVED_WORDS",
    "GnuCobolDialect",
]
