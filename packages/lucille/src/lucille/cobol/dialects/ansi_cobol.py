"""ANSI COBOL (COBOL-85 / COBOL-2002) dialect specification.

Flags IBM Enterprise COBOL and vendor-only extensions during post-parse AST
validation: ``EXEC CICS``, ``EXEC SQL``, ``EXEC DLI`` / ``EXEC IMS``,
``COMP-3`` / ``COMP-5`` / ``DISPLAY-1`` usages, ``SCREEN SECTION``, and
IBM-only intrinsic functions.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType

from ..models.program import CobolProgram
from ..plugins.options import DialectType
from .base import (
    CobolDialect,
    DialectDiagnostic,
    extract_function_calls,
    iter_data_division_sql,
    node_position,
    register_dialect,
)
from .ibm_enterprise import IBMEnterpriseCobol

#: Standard ANSI COBOL-85 (Amendment 1) and ISO COBOL-2002 intrinsic functions.
#: Excludes IBM Enterprise COBOL extensions such as BIT-OF, BIT-TO-CHAR,
#: HEX-OF, HEX-TO-CHAR, DISPLAY-OF, NATIONAL-OF, ULENGTH, UPOS, USUBSTR,
#: USUPPLEMENTARY, UVALID, UWIDTH, UUID4, DATE-TO-YYYYMMDD, DAY-TO-YYYYDDD,
#: and YEAR-TO-YYYY.
ANSI_INTRINSIC_FUNCTIONS: frozenset[str] = frozenset(
    {
        # COBOL-85 Amendment 1 (1989)
        "ACOS",
        "ANNUITY",
        "ASIN",
        "ATAN",
        "CHAR",
        "COS",
        "CURRENT-DATE",
        "DATE-OF-INTEGER",
        "DAY-OF-INTEGER",
        "FACTORIAL",
        "INTEGER",
        "INTEGER-OF-DATE",
        "INTEGER-OF-DAY",
        "INTEGER-PART",
        "LENGTH",
        "LOG",
        "LOG10",
        "LOWER-CASE",
        "MAX",
        "MEAN",
        "MEDIAN",
        "MIDRANGE",
        "MIN",
        "MOD",
        "NUMVAL",
        "NUMVAL-C",
        "ORD",
        "ORD-MAX",
        "ORD-MIN",
        "PRESENT-VALUE",
        "RANDOM",
        "RANGE",
        "REM",
        "REVERSE",
        "SIN",
        "SQRT",
        "STANDARD-DEVIATION",
        "SUM",
        "TAN",
        "UPPER-CASE",
        "VARIANCE",
        "WHEN-COMPILED",
        # ISO COBOL-2002 standard math / string / date-time intrinsics
        "ABS",
        "BYTE-LENGTH",
        "COMBINED-DATETIME",
        "E",
        "EXP",
        "EXP10",
        "FORMATTED-CURRENT-DATE",
        "FORMATTED-DATE",
        "FORMATTED-DATETIME",
        "FORMATTED-TIME",
        "INTEGER-OF-FORMATTED-DATE",
        "NUMVAL-F",
        "PI",
        "SECONDS-FROM-FORMATTED-TIME",
        "SECONDS-PAST-MIDNIGHT",
        "SIGN",
        "TEST-DATE-YYYYMMDD",
        "TEST-DAY-YYYYDDD",
        "TEST-FORMATTED-DATETIME",
        "TEST-NUMVAL",
        "TEST-NUMVAL-C",
        "TEST-NUMVAL-F",
        "TRIM",
    }
)

#: IBM-only intrinsic functions (in IBMEnterpriseCobol but not ANSI COBOL).
IBM_ONLY_INTRINSIC_FUNCTIONS: frozenset[str] = (
    frozenset(IBMEnterpriseCobol.IBM_INTRINSIC_FUNCTIONS) - ANSI_INTRINSIC_FUNCTIONS
)

#: IBM/vendor-only words in CobolLexer.KEYWORDS that are not reserved in ANSI COBOL.
ANSI_UNRESERVED_WORDS: frozenset[str] = frozenset(
    {
        "EJECT",
        "SKIP1",
        "SKIP2",
        "SKIP3",
        "SERVICE",
        "READY",
        "RESET",
        "CHAIN",
        "EXHIBIT",
        "EXAMINE",
        "TRANSFORM",
    }
)

_DISALLOWED_USAGES: dict[str, tuple[str, str]] = {
    "COMP-3": ("ANSI-COMP-3", "COMP-3 (use standard PACKED-DECIMAL)"),
    "COMPUTATIONAL-3": (
        "ANSI-COMP-3",
        "COMPUTATIONAL-3 (use standard PACKED-DECIMAL)",
    ),
    "COMP-5": ("ANSI-COMP-5", "COMP-5 (native binary IBM/vendor extension)"),
    "COMPUTATIONAL-5": (
        "ANSI-COMP-5",
        "COMPUTATIONAL-5 (native binary IBM/vendor extension)",
    ),
    "DISPLAY-1": ("ANSI-DISPLAY-1", "DISPLAY-1 (IBM DBCS extension)"),
    "COMP-X": ("ANSI-COMP-X", "COMP-X (vendor binary extension)"),
    "COMPUTATIONAL-X": ("ANSI-COMP-X", "COMPUTATIONAL-X (vendor binary extension)"),
}


def _check_exec_statements(ast: CobolProgram) -> list[DialectDiagnostic]:
    """Flag EXEC CICS, EXEC SQL, and EXEC DLI/IMS statements."""
    diagnostics: list[DialectDiagnostic] = []
    for stmt in ast.get_cics_statements():
        line, col = node_position(stmt)
        diagnostics.append(
            DialectDiagnostic(
                code="ANSI-EXEC-CICS",
                message="EXEC CICS is an IBM extension not allowed in ANSI COBOL",
                severity="error",
                line=line,
                column=col,
                construct="EXEC CICS",
            )
        )
    for stmt in ast.get_sql_statements():
        line, col = node_position(stmt)
        diagnostics.append(
            DialectDiagnostic(
                code="ANSI-EXEC-SQL",
                message="EXEC SQL is not part of standard ANSI COBOL",
                severity="error",
                line=line,
                column=col,
                construct="EXEC SQL",
            )
        )
    for unit in ast.program_units():
        for sql_node in iter_data_division_sql(unit):
            line, col = node_position(sql_node)
            diagnostics.append(
                DialectDiagnostic(
                    code="ANSI-EXEC-SQL",
                    message="EXEC SQL in DATA DIVISION is not part of standard ANSI COBOL",
                    severity="error",
                    line=line,
                    column=col,
                    construct="EXEC SQL",
                )
            )
    for stmt in ast.get_ims_statements():
        line, col = node_position(stmt)
        diagnostics.append(
            DialectDiagnostic(
                code="ANSI-EXEC-DLI",
                message="EXEC DLI/IMS is an IBM extension not allowed in ANSI COBOL",
                severity="error",
                line=line,
                column=col,
                construct="EXEC DLI",
            )
        )
    return diagnostics


def _check_data_division(ast: CobolProgram) -> list[DialectDiagnostic]:
    """Flag disallowed usages (COMP-3, COMP-5, DISPLAY-1) and SCREEN SECTION."""
    diagnostics: list[DialectDiagnostic] = []
    for unit in ast.program_units():
        data_div = unit.data_division
        if data_div is not None and data_div.has_section("SCREEN"):
            section = data_div.get_section_by_name("SCREEN")
            line, col = node_position(section)
            diagnostics.append(
                DialectDiagnostic(
                    code="ANSI-SCREEN-SECTION",
                    message="SCREEN SECTION is not part of standard ANSI COBOL",
                    severity="error",
                    line=line,
                    column=col,
                    construct="SCREEN SECTION",
                )
            )
        for item in unit.get_data_items():
            usage = (item.usage or "").upper()
            info = _DISALLOWED_USAGES.get(usage)
            if info is None:
                continue
            code, label = info
            line, col = node_position(item)
            diagnostics.append(
                DialectDiagnostic(
                    code=code,
                    message=(
                        f"Data item '{item.name}' uses {label}, "
                        "which is not allowed in ANSI COBOL"
                    ),
                    severity="error",
                    line=line,
                    column=col,
                    construct=usage,
                )
            )
    return diagnostics


def _check_intrinsics(
    ast: CobolProgram, allowed: frozenset[str]
) -> list[DialectDiagnostic]:
    """Flag IBM-only or non-ANSI intrinsic function invocations."""
    diagnostics: list[DialectDiagnostic] = []
    for name, has_parens, line, col in extract_function_calls(ast):
        if name in allowed:
            continue
        if name in IBM_ONLY_INTRINSIC_FUNCTIONS:
            diagnostics.append(
                DialectDiagnostic(
                    code="ANSI-IBM-INTRINSIC",
                    message=(
                        f"FUNCTION {name} is an IBM Enterprise COBOL intrinsic "
                        "not defined in ANSI COBOL"
                    ),
                    severity="error",
                    line=line,
                    column=col,
                    construct=f"FUNCTION {name}",
                )
            )
        elif has_parens:
            diagnostics.append(
                DialectDiagnostic(
                    code="ANSI-NONSTANDARD-INTRINSIC",
                    message=(f"FUNCTION {name} is not a standard ANSI COBOL intrinsic"),
                    severity="error",
                    line=line,
                    column=col,
                    construct=f"FUNCTION {name}",
                )
            )
    return diagnostics


@dataclass(frozen=True)
class AnsiCobolDialect(CobolDialect):
    """Strict ANSI COBOL (COBOL-85 / COBOL-2002) dialect specification."""

    dialect_type: DialectType = DialectType.ANSI_COBOL
    name: str = "ANSI COBOL"
    intrinsic_functions: frozenset[str] = ANSI_INTRINSIC_FUNCTIONS
    extra_reserved_words: Mapping[str, str] = field(
        default_factory=lambda: MappingProxyType({})
    )
    unreserved_words: frozenset[str] = ANSI_UNRESERVED_WORDS
    allows_exec_sql: bool = False
    allows_exec_cics: bool = False
    allows_exec_ims: bool = False
    allows_screen_section: bool = False
    allows_comp_3: bool = False
    allows_comp_5: bool = False
    allows_display_1: bool = False
    allows_free_directives: bool = False
    allows_dollar_set: bool = False

    def validate_ast(self, ast: CobolProgram) -> list[DialectDiagnostic]:
        """Flag IBM-only and non-ANSI constructs in *ast*."""
        diagnostics: list[DialectDiagnostic] = []
        diagnostics.extend(_check_exec_statements(ast))
        diagnostics.extend(_check_data_division(ast))
        diagnostics.extend(_check_intrinsics(ast, self.intrinsic_functions))
        return diagnostics


ANSI_COBOL_DIALECT = register_dialect(AnsiCobolDialect())

__all__ = [
    "ANSI_COBOL_DIALECT",
    "ANSI_INTRINSIC_FUNCTIONS",
    "ANSI_UNRESERVED_WORDS",
    "AnsiCobolDialect",
    "IBM_ONLY_INTRINSIC_FUNCTIONS",
]
