"""DCLGEN ``DECLARE TABLE`` vs. COBOL host variable type checking.

DB2's DCLGEN utility emits two things from one table: an ``EXEC SQL DECLARE
… TABLE`` block describing the columns, and a COBOL ``01`` structure whose
fields are the host variables a program binds them to.  They agree the day
they are generated.  They stop agreeing the moment somebody ALTERs the
column, hand-edits the copybook, or copies a structure from a table with a
similar-looking column -- and the precompiler will happily accept most of it,
because DB2 *converts* rather than refuses.  What comes out is a class of bug
that survives every unit test and shows up in production as a truncated key,
a silently rescaled amount, or a value that is off by a factor of a hundred.

This module is the check nobody runs, and it is nearly free here because
both halves are already parsed: :class:`~.host_var_resolver.HostVariableResolver`
pairs every ``:host-var`` with its DATA DIVISION item *and* with the DCLGEN
column of the same name.  All that is left is to say whether the pair agrees.

What it reports, and why each one is a real bug rather than a style note:

``category``
    A ``CHAR`` column bound to a numeric item, or a ``DECIMAL`` column bound
    to a ``PIC X``.  DB2 rejects some of these outright and converts others;
    either way the program does not mean what it says.
``scale``
    ``DECIMAL(9,2)`` into ``PIC S9(7)V9`` -- the cents are quietly rounded
    away on every fetch, and no status code says so.  The single most
    expensive mismatch in the list.
``precision``
    Not enough integer digits for the column's range: the value overflows,
    and DB2 signals SQLCODE -304 only when a row actually exceeds it, which
    is to say in production rather than in test.
``length``
    ``CHAR(30)`` into ``PIC X(20)``: every fetch truncates, and every insert
    pads.  Shorter-than-declared is an error; longer is reported as info,
    since it wastes space but loses nothing.
``usage``
    The column's natural COBOL storage (``COMP-3`` for ``DECIMAL``, ``COMP``
    for the integer types) against what the item actually declares.  A
    warning: DB2 converts, so it works, but every row pays for the
    conversion and DCLGEN would never have written it that way.
``sign``
    An unsigned host variable bound to a signed column.  A negative value
    arrives with its sign dropped -- an absolute value silently substituted
    for the real one.
``null-indicator``
    A nullable column fetched into a host variable with no indicator
    variable.  DB2 raises SQLCODE -305 at runtime the first time the column
    is actually null, which is typically long after the code ships.

Nothing here re-implements type mapping: the expected PICTURE and USAGE come
from :func:`~..models.sql_statements.db2_type_to_cobol_pic` and
:func:`~..models.sql_statements.db2_type_to_cobol_usage`, the same functions
DCLGEN's own mapping is modelled by elsewhere in this package, so a fix to
the mapping fixes the check too.

Typical usage::

    from lucille.cobol import parse_cobol
    from lucille.cobol.analysis import DclgenChecker

    report = DclgenChecker().check(parse_cobol(source).ast)
    for violation in report.violations:
        print(violation.severity, violation.message)
    report.unchecked   # host variables no DECLARE TABLE could speak for

With real DB2 DDL (``CREATE TABLE``, read by :mod:`lucille.defs`)
the check grades each host variable against the table as it exists rather
than as the program's DCLGEN copy last saw it, and reports where the two
have drifted apart (``dclgen-check --ddl``)::

    from lucille.defs import parse_ddl

    report = DclgenChecker(ddl=parse_ddl(ddl_text)).check(ast)
    report.ddl["drift"]        # DECLARE TABLE columns the DDL disagrees with
    report.ddl["not_in_ddl"]   # tables the program uses that the DDL lacks
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from lucille.defs.api import DdlDefinitions as _DdlDefinitions

from .._storage import (
    BINARY_FIXED_USAGES,
    BINARY_NATIVE_USAGES,
    DOUBLE_FLOAT_USAGES,
    PACKED_USAGES,
    SINGLE_FLOAT_USAGES,
)
from ..models.ast_base import SourceLocation
from ..models.data_items import CobolDataItem, PictureClause
from ..models.program import CobolProgram
from ..models.sql_statements import (
    _SQL_HOST_VAR_RE,
    DB2ColumnDefinition,
    DeclareTableStatement,
    ExecSQLStatement,
    SQLStatementType,
)
from .caveats import input_caveats, merge_caveats
from .host_var_resolver import HostVariableResolver, dclgen_name

if TYPE_CHECKING:
    from lucille.defs.api import DdlDefinitions, DdlTable

#: Severity ordering, shared with :mod:`.lint` so a DCLGEN finding grades on
#: the same scale as every other rule.
SEVERITY_ERROR = "error"
SEVERITY_WARNING = "warning"
SEVERITY_INFO = "info"

#: ``:HOST-VAR:INDICATOR`` and ``:HOST-VAR INDICATOR :IND`` -- the two ways
#: SQL attaches a null indicator to a host variable.  Matched against the
#: statement's own text because :class:`~..models.sql_statements.ExecSQLStatement`
#: keeps the indicator *names* but not which variable each belongs to.
_INDICATOR_RE = re.compile(
    # The separator has to carry the whole burden of telling the two forms
    # apart, so the whitespace between name and separator is matched once,
    # before the alternation -- putting it inside the INDICATOR branch would
    # leave that branch with no space left to match. A structure-qualified
    # variable (``:DCLEMP.SAL:IND``) binds its last component, as in the
    # SQL model's host-variable list.
    r":\s*(?:[A-Za-z_][\w-]*\.)*([A-Za-z_][\w-]*)\s*(?::|\bINDICATOR\b\s*:)"
    r"\s*[A-Za-z_][\w-]*",
    re.IGNORECASE,
)

#: DB2 types whose COBOL binding is a group item (a length halfword plus the
#: text), so a comparison against a single elementary PICTURE would be
#: comparing the wrong things.
_GROUP_BOUND_TYPES = frozenset({"VARCHAR", "CLOB", "VARGRAPHIC"})

#: DB2 types the resolver has no PICTURE for -- nothing to compare, and
#: saying so beats inventing a rule.
_OPAQUE_TYPES = frozenset({"BLOB", "BINARY", "VARBINARY", "ROWID", "XML"})


@dataclass
class DclgenViolation:
    """One disagreement between a DB2 column and its COBOL host variable.

    Attributes:
        kind: Which check failed -- ``category``, ``scale``, ``precision``,
            ``length``, ``usage``, ``sign`` or ``null-indicator``.
        severity: ``error``, ``warning`` or ``info``, graded by what the
            mismatch costs at runtime (see the module docstring).
        host_variable: Upper-cased host variable name, as it appears after
            the colon in SQL.
        column: The DB2 column it was matched to, by name.
        table: The ``DECLARE TABLE`` the column came from.
        message: One sentence naming both sides and the consequence.
        expected_picture: The PICTURE DCLGEN would have generated.
        expected_usage: The USAGE DCLGEN would have generated.
        actual_picture: What the DATA DIVISION item actually declares.
        actual_usage: Likewise for USAGE.
        location: Where the host variable is declared, when the item carries
            a source location.
    """

    kind: str
    severity: str
    host_variable: str
    column: str
    table: str | None
    message: str
    expected_picture: str | None = None
    expected_usage: str | None = None
    actual_picture: str | None = None
    actual_usage: str | None = None
    location: Any | None = None

    def to_dict(self) -> dict[str, Any]:
        """Serialise the violation."""
        return {
            "kind": self.kind,
            "severity": self.severity,
            "host_variable": self.host_variable,
            "column": self.column,
            "table": self.table,
            "message": self.message,
            "expected_picture": self.expected_picture,
            "expected_usage": self.expected_usage,
            "actual_picture": self.actual_picture,
            "actual_usage": self.actual_usage,
            "location": (
                {"line": self.location.line, "column": self.location.column}
                if self.location is not None
                else None
            ),
        }


@dataclass
class DclgenReport:
    """Everything one DCLGEN cross-check found, and everything it could not.

    Attributes:
        violations: The disagreements, in source order where a location is
            known and by name otherwise.
        checked: Host variables that had both a DATA DIVISION item and a
            DCLGEN column, and were therefore actually compared.
        unchecked: ``name: reason`` for every host variable that could not
            be compared -- no ``DECLARE TABLE`` names a column of that name,
            the column's type has no COBOL equivalent, or the binding is a
            group item.  Reported so a clean report is never mistaken for a
            checked one.  A checked variable may appear here too, for the one
            check it could not make: the null-indicator check of a variable
            whose direction is unknown (a stored-procedure ``CALL``
            argument) -- only an output needs an indicator (#530).
        tables: The ``DECLARE TABLE`` blocks found, with their column counts.
        ambiguous_columns: ``column: [tables]`` where the same column name is
            declared by more than one table.  The comparison uses the first
            table declaring it, which may be the wrong one -- said out loud
            rather than assumed away.
        ddl: ``None`` unless the checker was given DDL. Then
            ``{"tables": {program table: DDL table}, "not_in_ddl": {table:
            reason}, "drift": [...]}``: which DDL table each table the
            program declares or names in SQL was graded against, the ones
            the DDL could not supply (their host variables fall back to the
            program's own ``DECLARE TABLE``, if any), and every column where
            the program's ``DECLARE TABLE`` disagrees with the DDL.
    """

    violations: list[DclgenViolation] = field(default_factory=list)
    checked: list[str] = field(default_factory=list)
    unchecked: dict[str, str] = field(default_factory=dict)
    tables: dict[str, int] = field(default_factory=dict)
    ambiguous_columns: dict[str, list[str]] = field(default_factory=dict)
    ddl: dict[str, Any] | None = None
    #: What the check could not see (see :mod:`.caveats`). ``to_dict``
    #: adds one sentence for ``unchecked`` and one for
    #: ``ambiguous_columns``.
    caveats: list[str] = field(default_factory=list)

    @property
    def has_violations(self) -> bool:
        """True when anything at all disagreed."""
        return bool(self.violations)

    def worst_severity(self) -> str | None:
        """The highest severity present, or ``None`` for a clean report."""
        for severity in (SEVERITY_ERROR, SEVERITY_WARNING, SEVERITY_INFO):
            if any(v.severity == severity for v in self.violations):
                return severity
        return None

    def to_dict(self) -> dict[str, Any]:
        """Serialise the report (backs ``dclgen-check``'s JSON output)."""
        return {
            "violation_count": len(self.violations),
            "checked_count": len(self.checked),
            "unchecked_count": len(self.unchecked),
            "worst_severity": self.worst_severity(),
            "tables": dict(self.tables),
            "violations": [v.to_dict() for v in self.violations],
            "checked": list(self.checked),
            "unchecked": dict(self.unchecked),
            "ambiguous_columns": {
                k: list(v) for k, v in self.ambiguous_columns.items()
            },
            "ddl": self.ddl,
            "caveats": merge_caveats(self.caveats, self._field_caveats()),
        }

    def _field_caveats(self) -> list[str]:
        caveats: list[str] = []
        if self.unchecked:
            caveats.append(
                f"{len(self.unchecked)} host variable(s) not compared "
                f"(see unchecked): {', '.join(sorted(self.unchecked))}"
            )
        not_in_ddl = (self.ddl or {}).get("not_in_ddl") or {}
        if not_in_ddl:
            caveats.append(
                f"{len(not_in_ddl)} table(s) the program uses are not in the DDL "
                f"given (see ddl.not_in_ddl): {', '.join(sorted(not_in_ddl))}"
            )
        if self.ambiguous_columns:
            caveats.append(
                f"{len(self.ambiguous_columns)} column name(s) declared by more "
                "than one table were compared against the first: "
                f"{', '.join(sorted(self.ambiguous_columns))}"
            )
        return caveats


class DclgenChecker:
    """Compares every host variable against the DCLGEN column of its name.

    Runs :class:`~.host_var_resolver.HostVariableResolver` once and grades
    the pairs it produced; it resolves nothing itself, so a change to how
    host variables are matched to columns changes both at once.

    *ddl* (one :class:`~lucille.defs.DdlDefinitions` or
    several) replaces each ``DECLARE TABLE`` the DDL also defines, and adds
    the tables the program names in SQL without declaring them; see
    :attr:`DclgenReport.ddl`.
    """

    def __init__(
        self, ddl: DdlDefinitions | Iterable[DdlDefinitions] | None = None
    ) -> None:

        if ddl is None:
            self._ddl: list[DdlDefinitions] | None = None
        elif isinstance(ddl, _DdlDefinitions):
            self._ddl = [ddl]
        else:
            self._ddl = list(ddl)

    def analyze(self, ast: CobolProgram) -> DclgenReport:
        """The same as :meth:`check`, under the name every program analyzer
        shares (:class:`~.protocol.ProgramAnalyzer`)."""
        return self.check(ast)

    def check(self, ast: CobolProgram) -> DclgenReport:
        """Cross-check *ast*'s host variables against its DECLARE TABLEs."""
        overrides: dict[str, DeclareTableStatement] = {}
        ddl_info: dict[str, Any] | None = None
        if self._ddl is not None:
            overrides, ddl_info = _ddl_overrides(ast, self._ddl)
        resolution = HostVariableResolver(overrides).resolve(ast)
        report = DclgenReport(
            tables={
                name: len(table.columns)
                for name, table in resolution.declare_tables.items()
            },
            ddl=ddl_info,
            caveats=input_caveats(ast),
        )
        columns = _column_index(resolution)
        report.ambiguous_columns = {
            name: sorted({table for table, _ in bindings})
            for name, bindings in columns.items()
            if len({table for table, _ in bindings}) > 1
        }
        # A null-indicator variable (`:BAL:IND-BAL`, `:BAL INDICATOR
        # :IND-BAL`) is picked up as a `:name` like any host variable, but it
        # binds to no column -- reporting it as "unchecked" was a false
        # caveat on every program that uses indicators.
        indicator_names = _indicator_variables(ast)
        ambiguous = dict(getattr(resolution, "ambiguous", {}) or {})
        names = sorted(
            name
            for name in set(resolution.resolved)
            | set(resolution.unresolved)
            | set(ambiguous)
            if not (
                _base(name).upper() in indicator_names
                and _normalize(name) not in columns
            )
        )
        if not resolution.declare_tables:
            # Nothing to check against. Said as a caveat rather than as a
            # clean bill of health: a program with no DECLARE TABLE has not
            # been checked, it has merely not been checkable.
            nothing = (
                "no DECLARE TABLE in this program"
                if self._ddl is None
                else "no DECLARE TABLE in this program, and no DDL table it names"
            )
            for name in names:
                report.unchecked[name] = nothing
            return report

        indicators = _indicator_bindings(ast)
        # SQLCODE -305 needs DB2 to *return* a NULL into the host variable:
        # only an output (SELECT/FETCH/VALUES INTO, SET :hv =) needs an
        # indicator. An input (INSERT VALUES, UPDATE SET, WHERE) without one
        # merely cannot write NULL (#530).
        outputs, undetermined = _host_variable_directions(ast)
        for name in names:
            if name in ambiguous:
                # Used unqualified while declared more than once: the
                # precompiler rejects it, so no item is graded (#863).
                report.unchecked[name] = (
                    f"declared {ambiguous[name]} times in the DATA DIVISION "
                    "and used unqualified, so which item binds is ambiguous"
                )
                continue
            info = resolution.resolved.get(name)
            item = info.data_item if info is not None else None
            binding = columns.get(_normalize(name))
            if binding is None:
                report.unchecked[name] = (
                    "no DECLARE TABLE declares a column of this name"
                )
                continue
            table, column = _pick_binding(binding, info)
            if item is None:
                report.unchecked[name] = (
                    "no DATA DIVISION item declares this host variable"
                )
                continue
            reason = _unsupported(column)
            if reason is not None:
                report.unchecked[name] = reason
                continue
            report.checked.append(name)
            upper = _base(name).upper()
            needs_indicator = upper in outputs
            if (
                column.nullable
                and upper not in indicators
                and not needs_indicator
                and upper in undetermined
            ):
                report.unchecked[name] = (
                    "null indicator not checked: passed to an SQL statement "
                    "(a stored-procedure CALL, ...) whose parameter direction "
                    "is not declared in this program"
                )
            report.violations.extend(
                _compare(
                    name,
                    item,
                    column,
                    table,
                    has_indicator=upper in indicators or not needs_indicator,
                )
            )
        report.violations.sort(key=_violation_order)
        return report


# ---------------------------------------------------------------------------
# The comparisons
# ---------------------------------------------------------------------------


def _compare(
    name: str,
    item: CobolDataItem,
    column: DB2ColumnDefinition,
    table: str | None,
    *,
    has_indicator: bool,
) -> list[DclgenViolation]:
    """Grade one host variable against one column."""
    picture = item.picture_clause
    actual_usage = (item.usage or "DISPLAY").upper()
    expected_usage = (column.cobol_usage or "DISPLAY").upper()
    common: dict[str, Any] = {
        "host_variable": name,
        "column": column.name,
        "table": table,
        "expected_picture": column.cobol_picture,
        "expected_usage": column.cobol_usage,
        "actual_picture": picture.pattern if picture else None,
        "actual_usage": actual_usage,
        "location": item.location,
    }
    out: list[DclgenViolation] = []

    column_numeric = expected_usage in ("COMP", "COMP-3", "COMP-1", "COMP-2") or (
        column.precision is not None
    )

    if picture is None:
        return _compare_without_picture(
            name,
            item,
            column,
            actual_usage=actual_usage,
            expected_usage=expected_usage,
            column_numeric=column_numeric,
            has_indicator=has_indicator,
            common=common,
        )

    item_numeric = _is_numeric(picture)

    if column_numeric != item_numeric:
        kinds = (
            ("numeric", "alphanumeric") if column_numeric else ("character", "numeric")
        )
        out.append(
            DclgenViolation(
                kind="category",
                severity=SEVERITY_ERROR,
                message=(
                    f":{name} is {kinds[1]} (PIC {picture.pattern}) but column "
                    f"{column.name} is {kinds[0]} ({column.db2_type}); the "
                    "binding does not mean what it says"
                ),
                **common,
            )
        )
        # Every later check compares digits against characters or vice
        # versa, so it would only restate this one in a more confusing way.
        return out

    if column_numeric:
        out.extend(_compare_numeric(name, picture, column, common))
    else:
        out.extend(_compare_character(name, picture, column, common))

    if _canonical_usage(actual_usage) != _canonical_usage(expected_usage):
        out.append(
            DclgenViolation(
                kind="usage",
                severity=SEVERITY_WARNING,
                message=(
                    f":{name} is USAGE {actual_usage} but DCLGEN generates "
                    f"{expected_usage} for {column.db2_type}; DB2 converts "
                    "every row rather than moving it"
                ),
                **common,
            )
        )

    out.extend(_null_indicator_violation(name, column, has_indicator, common))
    return out


def _null_indicator_violation(
    name: str,
    column: DB2ColumnDefinition,
    has_indicator: bool,
    common: dict[str, Any],
) -> list[DclgenViolation]:
    if not (column.nullable and not has_indicator):
        return []
    return [
        DclgenViolation(
            kind="null-indicator",
            severity=SEVERITY_WARNING,
            message=(
                f"column {column.name} is nullable but :{name} is used "
                "with no indicator variable; DB2 raises SQLCODE -305 the "
                "first time the column is actually null"
            ),
            **common,
        )
    ]


def _is_group_item(item: CobolDataItem) -> bool:
    return any(
        isinstance(child, CobolDataItem) and child.level not in (66, 77)
        for child in item.children
    )


def _compare_without_picture(
    name: str,
    item: CobolDataItem,
    column: DB2ColumnDefinition,
    *,
    actual_usage: str,
    expected_usage: str,
    column_numeric: bool,
    has_indicator: bool,
    common: dict[str, Any],
) -> list[DclgenViolation]:
    """Compare a host variable without a PICTURE clause (a group item or a
    USAGE-only item such as COMP-1 / COMP-2)."""
    out: list[DclgenViolation] = []
    canon_actual = _canonical_usage(actual_usage)
    canon_expected = _canonical_usage(expected_usage)
    is_group = _is_group_item(item)

    if is_group and column_numeric:
        return [
            DclgenViolation(
                kind="category",
                severity=SEVERITY_ERROR,
                message=(
                    f":{name} is a group item (alphanumeric) but column "
                    f"{column.name} is numeric ({column.db2_type}); the "
                    "binding does not mean what it says"
                ),
                **common,
            )
        ]
    if not is_group and canon_actual in ("COMP-1", "COMP-2") and not column_numeric:
        return [
            DclgenViolation(
                kind="category",
                severity=SEVERITY_ERROR,
                message=(
                    f":{name} is numeric ({actual_usage}) but column "
                    f"{column.name} is character ({column.db2_type}); the "
                    "binding does not mean what it says"
                ),
                **common,
            )
        ]
    if is_group:
        group_size = item.calculate_size()
        if group_size > 0:
            out.extend(_compare_length(name, group_size, column, item.location, common))
    if canon_actual != canon_expected:
        out.append(
            DclgenViolation(
                kind="usage",
                severity=SEVERITY_WARNING,
                message=(
                    f":{name} is USAGE {actual_usage} but column "
                    f"{column.name} ({column.db2_type}) binds to "
                    f"{expected_usage}; DB2 converts every row"
                ),
                **common,
            )
        )
    out.extend(_null_indicator_violation(name, column, has_indicator, common))
    return out


def _compare_numeric(
    name: str,
    picture: PictureClause,
    column: DB2ColumnDefinition,
    common: dict[str, Any],
) -> list[DclgenViolation]:
    """Scale, precision and sign, for a numeric column."""
    out: list[DclgenViolation] = []
    expected = PictureClause(column.cobol_picture or "", picture.location)
    expected_scale = (
        column.scale if column.scale is not None else (expected.decimal_digits or 0)
    )
    actual_scale = picture.decimal_digits or 0
    if expected_scale != actual_scale:
        out.append(
            DclgenViolation(
                kind="scale",
                severity=SEVERITY_ERROR,
                message=(
                    f":{name} has {actual_scale} decimal place(s) but column "
                    f"{column.name} has {expected_scale}; every value is "
                    "silently rescaled"
                ),
                **common,
            )
        )

    expected_integer = _integer_digits(expected, column, expected_scale)
    actual_integer = _integer_digits(picture, None, actual_scale)
    if expected_integer > actual_integer:
        out.append(
            DclgenViolation(
                kind="precision",
                severity=SEVERITY_ERROR,
                message=(
                    f":{name} holds {actual_integer} integer digit(s) but "
                    f"column {column.name} holds {expected_integer}; a large "
                    "value overflows (SQLCODE -304)"
                ),
                **common,
            )
        )

    if not picture.is_signed:
        out.append(
            DclgenViolation(
                kind="sign",
                severity=SEVERITY_WARNING,
                message=(
                    f":{name} is unsigned (PIC {picture.pattern}) but every "
                    f"DB2 numeric column is signed; a negative "
                    f"{column.name} arrives as its absolute value"
                ),
                **common,
            )
        )
    return out


def _compare_character(
    name: str,
    picture: PictureClause,
    column: DB2ColumnDefinition,
    common: dict[str, Any],
) -> list[DclgenViolation]:
    """Length, for a character column."""
    return _compare_length(name, picture.size, column, picture.location, common)


def _compare_length(
    name: str,
    actual: int | None,
    column: DB2ColumnDefinition,
    location: SourceLocation,
    common: dict[str, Any],
) -> list[DclgenViolation]:
    declared = column.length
    if declared is None:
        expected = PictureClause(column.cobol_picture or "", location)
        declared = expected.size
    if declared is None or actual is None or declared == actual:
        return []
    if actual < declared:
        return [
            DclgenViolation(
                kind="length",
                severity=SEVERITY_ERROR,
                message=(
                    f":{name} is {actual} characters but column "
                    f"{column.name} is {declared}; every fetch truncates"
                ),
                **common,
            )
        ]
    return [
        DclgenViolation(
            kind="length",
            severity=SEVERITY_INFO,
            message=(
                f":{name} is {actual} characters where column "
                f"{column.name} is {declared}; the extra positions are "
                "always blank"
            ),
            **common,
        )
    ]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _canonical_usage(usage: str) -> str:
    """One spelling per storage format: ``BINARY`` / ``COMP-4`` /
    ``COMPUTATIONAL`` are all ``COMP``, ``PACKED-DECIMAL`` is ``COMP-3``, and
    so on -- IBM synonyms, so a host variable spelled differently from what
    DCLGEN writes is stored identically and DB2 converts nothing.

    ``COMP-5`` folds to ``COMP`` too: on z/OS (big-endian) it is byte for byte
    the storage of ``COMP``, the Db2 precompiler treats both as the same
    integer host variable, and IBM recommends ``COMP-5`` for one (no
    ``TRUNC(STD)`` truncation of a value Db2 returns)."""
    upper = usage.upper()
    for spellings, canonical in (
        (BINARY_FIXED_USAGES, "COMP"),
        (BINARY_NATIVE_USAGES, "COMP"),
        (PACKED_USAGES, "COMP-3"),
        (SINGLE_FLOAT_USAGES, "COMP-1"),
        (DOUBLE_FLOAT_USAGES, "COMP-2"),
    ):
        if upper in spellings:
            return canonical
    return upper.replace("COMPUTATIONAL", "COMP")


def _is_numeric(picture: PictureClause) -> bool:
    """Whether a PICTURE holds a number rather than characters."""
    if picture.is_numeric_edited:
        return True
    if picture.is_alphanumeric_edited:
        return False
    pattern = re.sub(r"\(\d+\)", "", (picture.pattern or "").upper())
    symbols = set(pattern)
    return "9" in symbols and not symbols & {"X", "A", "N"}


def _integer_digits(
    picture: PictureClause, column: DB2ColumnDefinition | None, scale: int
) -> int:
    """Digit positions left of the (implied) decimal point.

    A column's own ``precision`` wins where it has one: ``DECIMAL(9,2)`` is
    nine digits total whatever PICTURE the mapping chose to express it with.
    """
    if (
        column is not None
        and column.precision is not None
        # FLOAT(n)'s precision counts binary digits, not decimal ones.
        and column.db2_type.upper() != "FLOAT"
    ):
        return max(0, column.precision - scale)
    if picture.integer_digits is not None:
        return max(0, picture.integer_digits)
    total = picture.total_digits or 0
    return max(0, total - scale)


def _unsupported(column: DB2ColumnDefinition) -> str | None:
    """Why this column cannot be compared, or ``None`` when it can."""
    upper = column.db2_type.upper()
    if upper in _OPAQUE_TYPES:
        return f"{column.db2_type} has no COBOL PICTURE to compare against"
    if upper in _GROUP_BOUND_TYPES:
        return (
            f"{column.db2_type} binds to a group item (a length halfword plus "
            "the text), which this check does not compare field by field"
        )
    if column.cobol_picture is None:
        return f"no COBOL PICTURE is known for DB2 type {column.db2_type}"
    return None


def _base(name: str) -> str:
    """The variable of a structure-qualified key (``DCLEMP.CUST-NAME``)."""
    return name.rsplit(".", 1)[-1]


def _pick_binding(
    binding: list[tuple[str, DB2ColumnDefinition]], info: Any
) -> tuple[str, DB2ColumnDefinition]:
    """The column a host variable binds to when several tables declare it.

    The table its statements name decides (``SELECT ... INTO
    :DCLCUST.CUST-NAME FROM CUST`` binds CUST's column, #863); with no single
    such table the first declaration wins, as before.
    """
    if len(binding) > 1 and info is not None:
        used = {
            str(table).upper()
            for stmt in getattr(info, "sql_statements", []) or []
            for table in getattr(stmt, "tables", []) or []
        }
        matching = [pair for pair in binding if pair[0].upper() in used]
        if len({table for table, _ in matching}) == 1:
            return matching[0]
    return binding[0]


def _normalize(name: str) -> str:
    """A name in the form both sides can be compared in.

    DB2 column names are underscored (``CUST_ID``); the COBOL host variables
    DCLGEN generates for them are hyphenated (``CUST-ID``). The resolver's
    :func:`~.host_var_resolver.dclgen_name` owns that rule, so the column a
    host variable resolves to there and here is always the same one (#572).
    """
    return dclgen_name(_base(name))


def _column_index(resolution: Any) -> dict[str, list[tuple[str, DB2ColumnDefinition]]]:
    """Every DCLGEN column, keyed the way a host variable names it.

    The value is a list because two tables may declare the same column name;
    the first declaration wins the comparison (matching
    :class:`~.host_var_resolver.HostVariableResolver`'s own rule) and the
    rest are reported as :attr:`DclgenReport.ambiguous_columns`.
    """
    index: dict[str, list[tuple[str, DB2ColumnDefinition]]] = {}
    for table_name, table in resolution.declare_tables.items():
        for column in table.columns:
            index.setdefault(_normalize(column.name), []).append(
                (str(table_name), column)
            )
    return index


def _indicator_bindings(node: Any) -> set[str]:
    """Host variables that carry a null indicator somewhere in the program.

    Program-wide rather than per-statement: a variable given an indicator on
    its ``FETCH`` and not on its ``SELECT INTO`` is a different (and much
    rarer) bug than never having one at all, and flagging the second
    statement would bury the finding that matters under a false one.
    """
    found: set[str] = set()
    if isinstance(node, ExecSQLStatement):
        for match in _INDICATOR_RE.finditer(node.sql_text or ""):
            found.add(match.group(1).upper())
    for child in getattr(node, "children", []):
        found |= _indicator_bindings(child)
    return found


#: Statement types whose host variables, other than an ``INTO`` list, are
#: all values the program hands to DB2.
_INPUT_SQL_TYPES = frozenset(
    {
        SQLStatementType.SELECT,
        SQLStatementType.INSERT,
        SQLStatementType.UPDATE,
        SQLStatementType.DELETE,
        SQLStatementType.TRUNCATE,
        SQLStatementType.MERGE,
        SQLStatementType.DECLARE_CURSOR,
        SQLStatementType.OPEN_CURSOR,
        SQLStatementType.FETCH,
        SQLStatementType.PREPARE,
        SQLStatementType.EXECUTE,
    }
)
_SQL_SET_RE = re.compile(r"^\s*SET\b", re.IGNORECASE)


def _host_variable_directions(node: Any) -> tuple[set[str], set[str]]:
    """``(outputs, undetermined)``: upper-cased host variables DB2 writes
    (an ``INTO`` list, the target of ``SET :hv =``), and those used where
    this check cannot tell which way the value goes (a stored-procedure
    ``CALL``, any statement type it does not model)."""
    outputs: set[str] = set()
    undetermined: set[str] = set()
    for stmt in _sql_statements(node):
        into = {str(v).upper() for v in stmt.into_variables or []}
        outputs |= into
        if stmt.sql_type in _INPUT_SQL_TYPES:
            continue
        text = stmt.sql_text or ""
        if _SQL_SET_RE.match(text) and "=" in text:
            # ``SET :hv = expr``: the target is written; everything right
            # of ``=`` is an input expression.
            left = text.partition("=")[0]
            outputs |= {m.upper() for m in _SQL_HOST_VAR_RE.findall(left)}
            continue
        undetermined |= {m.upper() for m in _SQL_HOST_VAR_RE.findall(text)} - into
    return outputs, undetermined


def _sql_statements(node: Any) -> list[ExecSQLStatement]:
    """Every ExecSQLStatement under *node*, depth first."""
    found: list[ExecSQLStatement] = []
    if isinstance(node, ExecSQLStatement):
        found.append(node)
    for child in getattr(node, "children", []):
        found.extend(_sql_statements(child))
    return found


def _indicator_variables(node: Any) -> set[str]:
    """Upper-cased names used as a null indicator anywhere in the program."""
    found: set[str] = set()
    if isinstance(node, ExecSQLStatement):
        found.update(str(name).upper() for name in node.null_indicators or [])
    for child in getattr(node, "children", []):
        found |= _indicator_variables(child)
    return found


def _violation_order(violation: DclgenViolation) -> tuple[int, int, str, str]:
    """Source order where known, then by variable, so output is stable."""
    location = violation.location
    line = getattr(location, "line", 0) or 0
    column = getattr(location, "column", 0) or 0
    return (line, column, violation.host_variable, violation.kind)


# ---------------------------------------------------------------------------
# Real DDL in place of the DCLGEN copy
# ---------------------------------------------------------------------------


def _collect_program_sql_tables(
    ast: CobolProgram,
) -> tuple[dict[str, DeclareTableStatement], list[str]]:
    declared: dict[str, DeclareTableStatement] = {}
    used: list[str] = []
    for stmt in _sql_statements(ast):
        if isinstance(stmt, DeclareTableStatement):
            if stmt.table_name:
                declared.setdefault(stmt.table_name.upper(), stmt)
            continue
        for used_table in stmt.tables or []:
            name = str(used_table).upper()
            if name not in used:
                used.append(name)
    return declared, used


class _DdlIndex:
    """Indexed DDL tables, views, aliases, and unqualified short names."""

    def __init__(self, ddl: list[DdlDefinitions]) -> None:
        self.tables: dict[str, DdlTable] = {}
        self.views: set[str] = set()
        self.aliases: dict[str, str] = {}
        for definitions in ddl:
            for ddl_table in definitions.tables:
                self.tables.setdefault(ddl_table.name.upper(), ddl_table)
            for view in definitions.views:
                self.views.add(str(view.get("name", "")).upper())
            for alias in definitions.aliases:
                target = alias.get("target")
                if alias.get("name") and target:
                    self.aliases.setdefault(
                        str(alias["name"]).upper(), str(target).upper()
                    )
        self.by_short: dict[str, list[str]] = {}
        for full in self.tables:
            self.by_short.setdefault(full.rpartition(".")[2], []).append(full)

    def lookup(self, name: str) -> tuple[str | None, str | None]:
        """``(DDL table, None)`` or ``(None, reason it has none)``."""
        if name in self.tables:
            return name, None
        if name in self.aliases and self.aliases[name] in self.tables:
            return self.aliases[name], None
        short = name.rpartition(".")[2]
        if short in self.aliases and self.aliases[short] in self.tables:
            return self.aliases[short], None
        if short in self.views or name in self.views:
            return None, "a view: the DDL gives its columns no types"
        candidates = self.by_short.get(short, [])
        if len(candidates) == 1:
            return candidates[0], None
        if len(candidates) > 1:
            return None, (
                f"unqualified name matches {len(candidates)} DDL tables "
                f"({', '.join(sorted(candidates))})"
            )
        return None, "no CREATE TABLE in the DDL"

    def resolve_source(
        self, name: str
    ) -> tuple[DdlTable | None, DdlTable | None, str | None]:
        """Resolve *name* to ``(table, column_source, failure_reason)``."""
        found, reason = self.lookup(name)
        table = self.tables.get(found) if found else None
        source = table
        if table is not None and not table.columns and table.like:
            # ``CREATE TABLE H LIKE T``: T's columns, when the DDL has T.
            liked, _ = self.lookup(table.like.upper())
            source = self.tables.get(liked) if liked else None
            if source is None or not source.columns:
                return None, None, f"LIKE {table.like}, which the DDL does not define"
        return table, source, reason


def _ddl_overrides(
    ast: CobolProgram, ddl: list[DdlDefinitions]
) -> tuple[dict[str, DeclareTableStatement], dict[str, Any]]:
    """The DDL tables the program declares or uses, as DECLARE TABLE nodes.

    Keyed by the name the *program* uses (``ACCOUNT`` when the DDL says
    ``BANK.ACCOUNT``), so a statement's table list still picks the binding.
    A program name matches a DDL table by full name, then through a ``CREATE
    ALIAS|SYNONYM``, then by its unqualified name when exactly one DDL table
    has it -- never by guessing between two.
    """
    declared, used = _collect_program_sql_tables(ast)
    index = _DdlIndex(ddl)

    overrides: dict[str, DeclareTableStatement] = {}
    info: dict[str, Any] = {"tables": {}, "not_in_ddl": {}, "drift": []}
    for name in [*declared, *(n for n in used if n not in declared)]:
        table, source, reason = index.resolve_source(name)
        if table is None or source is None:
            info["not_in_ddl"][name] = reason or "no columns in the DDL"
            continue
        if name not in declared and table.name in info["tables"].values():
            # ``DECLARE BANK.ACCOUNT`` used as ``FROM ACCOUNT``: one table,
            # already in place under its declared name. A second copy would
            # make every one of its columns ambiguous.
            continue
        node = _declare_from_ddl(name, source)
        if node is None:
            info["not_in_ddl"][name] = "the DDL's column types could not be read"
            continue
        overrides[name] = node
        info["tables"][name] = table.name
        if name in declared:
            info["drift"].extend(_drift(name, declared[name], node))
    return overrides, info


def _declare_from_ddl(name: str, table: DdlTable) -> DeclareTableStatement | None:
    """A DECLARE TABLE node holding *table*'s columns, typed the DCLGEN way.

    The column text goes through the same parser as a DCLGEN block, so a
    DDL column and a DECLARE TABLE column of the same type come out equal.
    Placeholder names keep every column (a quoted DDL name the DCLGEN
    pattern would not read is not dropped); the real names go back after.
    """
    columns = ", ".join(
        f"C{index} {column.data_type}{'' if column.nullable else ' NOT NULL'}"
        for index, column in enumerate(table.columns)
    )
    node = DeclareTableStatement(SourceLocation(table.line, 1))
    node.set_sql_text(f"DECLARE {name} TABLE ({columns})")
    if len(node.columns) != len(table.columns):
        return None
    for parsed, column in zip(node.columns, table.columns, strict=True):
        parsed.name = column.name
    return node


def _drift(
    table: str, declared: DeclareTableStatement, ddl: DeclareTableStatement
) -> list[dict[str, Any]]:
    """Where the program's DECLARE TABLE disagrees with the DDL, by column."""
    found: list[dict[str, Any]] = []
    theirs = {dclgen_name(c.name): c for c in ddl.columns}
    ours = {dclgen_name(c.name): c for c in declared.columns}

    def entry(kind: str, column: str, message: str, **sides: Any) -> None:
        found.append(
            {
                "table": table,
                "column": column,
                "kind": kind,
                "message": message,
                **sides,
            }
        )

    for key, column in ours.items():
        real = theirs.get(key)
        if real is None:
            entry(
                "missing-in-ddl",
                column.name,
                f"{table}.{column.name} is declared in the program but the DDL "
                "has no such column",
                declare=_column_type(column),
                ddl=None,
            )
            continue
        if _column_type(column) != _column_type(real):
            entry(
                "type",
                column.name,
                f"{table}.{column.name} is {_column_type(column)} in the "
                f"program's DECLARE TABLE but {_column_type(real)} in the DDL",
                declare=_column_type(column),
                ddl=_column_type(real),
            )
        if column.nullable != real.nullable:
            entry(
                "nullable",
                column.name,
                f"{table}.{column.name} is "
                f"{'nullable' if column.nullable else 'NOT NULL'} in the program's "
                f"DECLARE TABLE but {'nullable' if real.nullable else 'NOT NULL'} "
                "in the DDL",
                declare=column.nullable,
                ddl=real.nullable,
            )
    for key, real in theirs.items():
        if key not in ours:
            entry(
                "missing-in-declare",
                real.name,
                f"{table}.{real.name} is in the DDL but not in the program's "
                "DECLARE TABLE",
                declare=None,
                ddl=_column_type(real),
            )
    return found


#: Spellings DB2 takes for one type, to the one DCLGEN writes.
_TYPE_SYNONYMS = {
    "INT": "INTEGER",
    "DEC": "DECIMAL",
    "NUM": "DECIMAL",
    "NUMERIC": "DECIMAL",
    "CHARACTER": "CHAR",
}


def _column_type(column: DB2ColumnDefinition) -> str:
    """``DECIMAL(9,2)``, ``CHAR(8)``, ``INTEGER``: the type as compared.

    Synonyms and DB2's defaults are spelled out (``DEC`` is ``DECIMAL(5,0)``,
    ``CHAR`` is ``CHAR(1)``), so two ways of writing one type are no drift.
    """
    db2_type = _TYPE_SYNONYMS.get(column.db2_type, column.db2_type)
    if db2_type == "DECIMAL":
        precision = column.precision if column.precision is not None else 5
        return f"DECIMAL({precision},{column.scale or 0})"
    if column.precision is not None:
        return f"{db2_type}({column.precision})"
    if column.length is not None:
        return f"{db2_type}({column.length})"
    if db2_type in ("CHAR", "GRAPHIC"):
        return f"{db2_type}(1)"
    return db2_type
