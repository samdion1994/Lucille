"""Static mock-vs-callee and mock-vs-DDL contract checks (`lucille.mock.analysis`).

Cross-checks ``MOCK CALL`` and ``MOCK SQL`` directives against real callee
``LINKAGE SECTION`` declarations and DB2 DDL schemas parsed by
:func:`lucille.defs.api.parse_ddl`:

* **Hard contract breaks (errors / refusals):**
  * ``MOCK_CONTRACT_ARG_COUNT``: caller ``CALL ... USING`` argument count does
    not match callee ``PROCEDURE DIVISION USING`` parameter count.
  * ``MOCK_CONTRACT_TYPE_MISMATCH``: incompatible numeric vs. alphanumeric
    type category between caller argument and callee ``LINKAGE`` parameter.
  * ``MOCK_CONTRACT_UNKNOWN_TABLE``: SQL statement references a table absent
    from the DB2 DDL.
  * ``MOCK_CONTRACT_UNKNOWN_COLUMN``: SQL statement references a column absent
    from that table's DB2 DDL.
* **Softer drift (warnings):**
  * ``MOCK_CONTRACT_LENGTH_DRIFT``: caller argument byte length differs from
    callee ``LINKAGE`` parameter byte length.
  * ``MOCK_CONTRACT_UNEXERCISED_OUTPUT``: callee modifies a ``LINKAGE``
    parameter in its ``PROCEDURE DIVISION``, but the ``MOCK CALL`` body never
    assigns to the corresponding caller argument.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from lucille.cobol.api import DataGeneratorOptions, flatten_record, parse_cobol
from lucille.defs.api import parse_ddl
from lucille.mock.analysis.refusal._gates import directive_matches_site
from lucille.mock.model import MockCategory, MockDirective, MockTestSuite

_SELECT_COLS_RE = re.compile(
    r"\bSELECT\s+(?:DISTINCT\s+)?(?P<cols>.+?)\s+(?:INTO|FROM)\b",
    re.IGNORECASE | re.DOTALL,
)
_INSERT_COLS_RE = re.compile(
    r"\bINSERT\s+INTO\s+(?P<table>[A-Za-z0-9_@#$.]+)\s*\((?P<cols>[^)]+)\)",
    re.IGNORECASE | re.DOTALL,
)
_UPDATE_SET_RE = re.compile(
    r"\bUPDATE\s+(?P<table>[A-Za-z0-9_@#$.]+)\s+SET\s+(?P<sets>.+?)(?:\bWHERE\b|$)",
    re.IGNORECASE | re.DOTALL,
)
_SIMPLE_COL_RE = re.compile(
    r"^(?P<qual>(?:[A-Za-z0-9_@#$]+\.)*)(?P<col>[A-Za-z][A-Za-z0-9_@#$]*)$"
)
_SQL_KEYWORDS = frozenset(
    {
        "CURRENT",
        "CURRENT_DATE",
        "CURRENT_TIME",
        "CURRENT_TIMESTAMP",
        "CURRENT_USER",
        "SESSION_USER",
        "DATE",
        "TIME",
        "TIMESTAMP",
        "NULL",
        "TRUE",
        "FALSE",
        "SQLCODE",
        "USER",
        "DISTINCT",
        "ALL",
    }
)


@dataclass(frozen=True)
class ContractIssue:
    """One static mock contract error or drift warning."""

    code: str
    severity: str  # "error" | "warning"
    message: str
    line: int = 0

    def format(self) -> str:
        prefix = "refused" if self.severity == "error" else "warning"
        return f"{prefix} ({self.code}): {self.message}"


@dataclass(frozen=True)
class _ParamInfo:
    name: str
    category: str  # "numeric" | "alphanumeric" | "group" | "unknown"
    length: int | None


def _item_info(ast: Any, item_name: str) -> _ParamInfo:
    wanted = item_name.upper()
    options = DataGeneratorOptions().for_record_image()
    for node in ast.find_all_by_type("CobolDataItem"):
        name = str(getattr(node, "name", "") or "").upper()
        if name != wanted:
            continue
        pc = getattr(node, "picture_clause", None)
        is_group = bool(getattr(node, "is_group_item", False)) and pc is None
        length: int | None = None
        try:
            flat = flatten_record(node, options)
            if flat:
                length = sum(f.storage_size for f in flat)
        except (ValueError, TypeError, AttributeError):
            length = None
        if is_group:
            return _ParamInfo(wanted, "group", length)
        pattern = str(getattr(pc, "pattern", "") or "").upper() if pc else ""
        if not pattern:
            return _ParamInfo(wanted, "unknown", length)
        cat = "alphanumeric" if re.search(r"[XANG]", pattern) else "numeric"
        return _ParamInfo(wanted, cat, length)
    return _ParamInfo(wanted, "unknown", None)


def _param_name(item: Any) -> str:
    if isinstance(item, str):
        return item.strip().upper()
    if isinstance(item, Mapping):
        return str(item.get("name") or "").strip().upper()
    if hasattr(item, "name"):
        return str(item.name).strip().upper()
    return ""


def _callee_using_names(callee_ast: Any) -> list[str]:
    proc = getattr(callee_ast, "procedure_division", None)
    if proc is None:
        return []
    meta = getattr(proc, "metadata", None) or {}
    params = (
        meta.get("using_parameters")
        or getattr(proc, "using_parameters", None)
        or getattr(proc, "using", None)
        or []
    )
    return [name for item in params if (name := _param_name(item))]


def _callee_modified_names(callee_ast: Any) -> set[str]:
    modified: set[str] = set()
    for stmt in callee_ast.get_all_statements():
        data = stmt.to_dict()
        for key in ("targets", "givings", "receiving_fields"):
            for item in data.get(key) or ():
                if isinstance(item, str):
                    modified.add(item.split()[0].split("(")[0].upper())
        target = data.get("target")
        if isinstance(target, str):
            modified.add(target.split()[0].split("(")[0].upper())
    return modified


def _directive_writes_field(directive: MockDirective, field_name: str) -> bool:
    upper = field_name.upper()
    pat = re.compile(rf"(?<![A-Z0-9-]){re.escape(upper)}(?![A-Z0-9-])", re.IGNORECASE)
    if any(pat.search(line) for line in directive.body_lines):
        return True
    for row in directive.rows or ():
        if any(k.upper() == upper for k, _ in row):
            return True
    return False


def _types_incompatible(caller_cat: str, callee_cat: str) -> bool:
    return {caller_cat, callee_cat} == {"numeric", "alphanumeric"}


def _check_one_call_pair(
    program_name: str,
    site: Any,
    directive: MockDirective,
    caller_ast: Any,
    callee_ast: Any,
) -> list[ContractIssue]:
    issues: list[ContractIssue] = []
    raw_args = (
        getattr(site.statement, "using_parameters", None)
        or site.statement.to_dict().get("using_parameters")
        or ()
    )
    caller_args = [name for a in raw_args if (name := _param_name(a))]
    callee_params = _callee_using_names(callee_ast)
    if not callee_params and not caller_args:
        return issues
    if len(caller_args) != len(callee_params):
        issues.append(
            ContractIssue(
                code="MOCK_CONTRACT_ARG_COUNT",
                severity="error",
                message=(
                    f'MOCK CALL "{program_name}" at line {site.line}: caller passes '
                    f"{len(caller_args)} USING argument(s), but {program_name} "
                    f"declares {len(callee_params)} LINKAGE parameter(s)"
                ),
                line=site.line,
            )
        )
        return issues
    modified = _callee_modified_names(callee_ast)
    for idx, (c_arg, l_param) in enumerate(
        zip(caller_args, callee_params, strict=True), start=1
    ):
        c_info = _item_info(caller_ast, c_arg)
        l_info = _item_info(callee_ast, l_param)
        if _types_incompatible(c_info.category, l_info.category):
            issues.append(
                ContractIssue(
                    code="MOCK_CONTRACT_TYPE_MISMATCH",
                    severity="error",
                    message=(
                        f'MOCK CALL "{program_name}" arg {idx} ({c_arg} is '
                        f"{c_info.category}, callee {l_param} is {l_info.category})"
                    ),
                    line=site.line,
                )
            )
        elif (
            c_info.length is not None
            and l_info.length is not None
            and c_info.length != l_info.length
        ):
            issues.append(
                ContractIssue(
                    "MOCK_CONTRACT_LENGTH_DRIFT",
                    "warning",
                    f'MOCK CALL "{program_name}" arg {idx} ({c_arg} is '
                    f"{c_info.length} byte(s), callee {l_param} is "
                    f"{l_info.length} byte(s))",
                    line=site.line,
                )
            )
        if l_param in modified and not _directive_writes_field(directive, c_arg):
            issues.append(
                ContractIssue(
                    "MOCK_CONTRACT_UNEXERCISED_OUTPUT",
                    "warning",
                    f'MOCK CALL "{program_name}" never assigns output arg '
                    f"{idx} ({c_arg}), which callee {program_name} modifies "
                    f"via {l_param}",
                    line=site.line,
                )
            )
    return issues


def check_call_contracts(
    caller_ast: Any,
    surface: Any,
    suite: MockTestSuite,
    callee_sources: Mapping[str, str | Path],
) -> list[ContractIssue]:
    """Cross-check ``MOCK CALL`` directives against available callee sources."""
    parsed_callees: dict[str, Any] = {}
    upper_sources = {k.upper(): v for k, v in callee_sources.items()}
    call_sites = [s for s in surface.boundary_sites if s.category is MockCategory.CALL]
    issues: list[ContractIssue] = []
    seen: set[tuple[str, str]] = set()
    for case in suite.test_cases:
        for directive in case.mocks:
            if directive.category is not MockCategory.CALL or directive.is_real:
                continue
            prog = directive.key.upper()
            if prog not in upper_sources:
                continue
            if prog not in parsed_callees:
                src_val = upper_sources[prog]
                text = (
                    src_val.read_text(encoding="utf-8", errors="replace")
                    if isinstance(src_val, Path)
                    else src_val
                )
                parsed = parse_cobol(text, filename=f"{prog}.cbl")
                parsed_callees[prog] = parsed.ast if parsed.success else None
            callee_ast = parsed_callees[prog]
            if callee_ast is None:
                continue
            for site in call_sites:
                if not directive_matches_site(directive, site):
                    continue
                for issue in _check_one_call_pair(
                    prog, site, directive, caller_ast, callee_ast
                ):
                    dedup = (issue.code, issue.message)
                    if dedup not in seen:
                        seen.add(dedup)
                        issues.append(issue)
    return issues


# ---------------------------------------------------------------------------
# SQL mock-vs-DDL contract checking
# ---------------------------------------------------------------------------

_NAME = r"[A-Za-z][A-Za-z0-9_@#$]*"
_TABLE_KEYWORD_RE = re.compile(r"\b(?:FROM|JOIN|INTO|UPDATE)\b", re.IGNORECASE)
_TABLE_REF_RE = re.compile(
    rf"\s*(?P<table>{_NAME}(?:\.{_NAME})?)"
    rf"(?:\s+(?:AS\s+)?(?P<alias>{_NAME}))?",
    re.IGNORECASE,
)
#: Text that is not SQL structure: string literals, quoted identifiers and
#: comments. Blanked (same length) before any table or column is read, so
#: `WHERE NOTE = 'FROM GHOST'` names no table.
_NOT_STRUCTURE_RE = re.compile(
    r"'(?:[^']|'')*'|\"(?:[^\"]|\"\")*\"|--[^\n]*|/\*.*?\*/", re.DOTALL
)
#: Words that follow a table name and are not its correlation name.
_NOT_AN_ALIAS = frozenset(
    {
        "WHERE", "SET", "ON", "JOIN", "INNER", "LEFT", "RIGHT", "FULL", "CROSS",
        "OUTER", "ORDER", "GROUP", "HAVING", "VALUES", "FOR", "FETCH", "UNION",
        "WITH", "USING", "NATURAL", "EXCEPT", "INTERSECT", "LIMIT", "SELECT",
        "DEFAULT", "INTO", "FROM",
    }
)  # fmt: skip
#: Words after FROM/INTO/UPDATE that are not a table (`FOR UPDATE OF col`).
_NOT_A_TABLE = _SQL_KEYWORDS | {"OF", "SELECT", "TABLE", "FINAL", "LATERAL"}


@dataclass(frozen=True)
class _TableRef:
    name: str  # as written, upper-cased, with its schema when it has one
    alias: str  # correlation name, or ""


@dataclass(frozen=True)
class _DdlTables:
    """DDL tables by full name, and the full names sharing each short name."""

    columns: dict[str, set[str]]
    by_short: dict[str, list[str]]

    def resolve(self, ref: str) -> set[str] | None:
        """Columns of the table *ref* names, or None when the DDL has none.

        A schema-qualified reference matches that schema only, or a table
        the DDL declares without a schema (it takes the current one). An
        unqualified reference matches its short name in any schema; when
        several schemas define it, a column of any of them is accepted.
        """
        if ref in self.columns:
            return self.columns[ref]
        schema, _, short = ref.rpartition(".")
        if schema:
            return self.columns.get(short)
        names = self.by_short.get(short, ())
        if not names:
            return None
        merged: set[str] = set()
        for name in names:
            merged |= self.columns[name]
        return merged


def _ddl_tables(ddl_source: str | Path) -> _DdlTables:
    text = (
        ddl_source.read_text(encoding="utf-8", errors="replace")
        if isinstance(ddl_source, Path)
        else ddl_source
    )
    parsed = parse_ddl(text)
    columns: dict[str, set[str]] = {}
    by_short: dict[str, list[str]] = {}
    for tbl in parsed.tables:
        full = tbl.name.upper()
        columns[full] = {c.name.upper() for c in tbl.columns}
        by_short.setdefault(full.rpartition(".")[2], []).append(full)
    return _DdlTables(columns, by_short)


def _sql_structure(sql_text: str) -> str:
    """*sql_text* with literals, quoted identifiers and comments blanked."""
    return _NOT_STRUCTURE_RE.sub(lambda m: " " * len(m.group(0)), sql_text)


def _table_refs(structure: str) -> list[_TableRef]:
    refs: list[_TableRef] = []
    for keyword in _TABLE_KEYWORD_RE.finditer(structure):
        pos = keyword.end()
        listed = keyword.group(0).upper() == "FROM"
        while (m := _TABLE_REF_RE.match(structure, pos)) is not None:
            name = m.group("table").upper()
            if name in _NOT_A_TABLE:
                break
            alias = (m.group("alias") or "").upper()
            end = m.end()
            if alias in _NOT_AN_ALIAS:
                alias, end = "", m.end("table")
            ref = _TableRef(name, alias)
            if ref not in refs:
                refs.append(ref)
            rest = structure[end:].lstrip()
            if not (listed and rest.startswith(",")):
                break
            pos = len(structure) - len(rest) + 1
    return refs


def _sql_column_refs(structure: str) -> list[tuple[str, str]]:
    """`(qualifier, column)` per simple column the statement names."""
    if (m := _INSERT_COLS_RE.search(structure)) is not None:
        raw_list = m.group("cols").split(",")
    elif (m := _UPDATE_SET_RE.search(structure)) is not None:
        raw_list = [part.split("=", 1)[0] for part in m.group("sets").split(",")]
    elif (m := _SELECT_COLS_RE.search(structure)) is not None:
        raw_list = m.group("cols").split(",")
    else:
        return []
    refs: list[tuple[str, str]] = []
    for raw in raw_list:
        item = raw.strip()
        if not item or item == "*" or "(" in item or item.startswith(":"):
            continue
        if (cm := _SIMPLE_COL_RE.fullmatch(item)) is not None:
            col = cm.group("col").upper()
            if col not in _SQL_KEYWORDS:
                refs.append(((cm.group("qual") or "").rstrip(".").upper(), col))
    return refs


def _qualifier_tables(refs: list[_TableRef]) -> dict[str, str]:
    """What a column qualifier may be: a correlation name, a table's full
    name, or its short name when the statement gives it no correlation."""
    owners: dict[str, str] = {}
    for ref in refs:
        owners.setdefault(ref.name, ref.name)
        if ref.alias:
            owners[ref.alias] = ref.name
        else:
            owners.setdefault(ref.name.rpartition(".")[2], ref.name)
    return owners


#: The one-row table every Db2 has, under the names a program uses.
_DUMMY_TABLES = frozenset({"SYSIBM.SYSDUMMY1", "SYSDUMMY1"})


def _site_sql_issues(site: Any, ddl: _DdlTables) -> list[ContractIssue]:
    text = (site.match_text or "").strip()
    if re.match(r"(?:EXEC\s+SQL\s+)?FETCH\b", text, re.IGNORECASE):
        return []  # FETCH ... FROM names a cursor, not a table
    structure = _sql_structure(text)
    refs = _table_refs(structure)
    known: dict[str, set[str]] = {}
    issues: list[ContractIssue] = []
    for ref in refs:
        cols = ddl.resolve(ref.name)
        if cols is None and ref.name in _DUMMY_TABLES:
            cols = {"IBMREQD"}  # Db2 always has it; USE REAL SQL makes it
        if cols is None:
            issues.append(
                ContractIssue(
                    code="MOCK_CONTRACT_UNKNOWN_TABLE",
                    severity="error",
                    message=(
                        f"EXEC SQL at line {site.line} references unknown DDL "
                        f"table {ref.name}"
                    ),
                    line=site.line,
                )
            )
        else:
            known[ref.name] = cols
    if issues or not known:
        return issues
    owners = _qualifier_tables(refs)
    every: set[str] = set().union(*known.values())
    listed = ", ".join(dict.fromkeys(ref.name for ref in refs))
    for qualifier, col in _sql_column_refs(structure):
        owner = owners.get(qualifier) if qualifier else None
        if owner is not None:
            missing, where = col not in known[owner], owner
        else:
            missing, where = col not in every, listed
        if missing:
            shown = f"{qualifier}.{col}" if qualifier else col
            issues.append(
                ContractIssue(
                    code="MOCK_CONTRACT_UNKNOWN_COLUMN",
                    severity="error",
                    message=(
                        f"EXEC SQL at line {site.line} references unknown "
                        f"column {shown} not declared in DDL table(s) {where}"
                    ),
                    line=site.line,
                )
            )
    return issues


def check_sql_contracts(
    surface: Any,
    suite: MockTestSuite,
    ddl_source: str | Path,
    cases: Sequence[Any] | None = None,
) -> list[ContractIssue]:
    """Cross-check mocked/real SQL sites against DB2 DDL tables and columns.

    *cases* limits the check to the sites those cases' directives match
    (the cases that use this DDL); every case of *suite* otherwise.
    """
    ddl = _ddl_tables(ddl_source)
    if not ddl.columns:
        return []
    checked = suite.test_cases if cases is None else cases
    directives = [d for case in checked for d in case.mocks]
    issues: list[ContractIssue] = []
    seen: set[tuple[str, str]] = set()
    for site in surface.boundary_sites:
        if site.category is not MockCategory.SQL:
            continue
        if not any(directive_matches_site(d, site) for d in directives):
            continue
        for issue in _site_sql_issues(site, ddl):
            key = (issue.code, issue.message)
            if key not in seen:
                seen.add(key)
                issues.append(issue)
    return issues
