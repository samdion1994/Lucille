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
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from lucille.cobol.api import DataGeneratorOptions, flatten_record, parse_cobol
from lucille.defs.api import parse_ddl
from lucille.mock.analysis.refusal._gates import directive_matches_site
from lucille.mock.model import MockCategory, MockDirective, MockTestSuite

_FROM_TABLE_RE = re.compile(
    r"\b(?:FROM|JOIN|INTO|UPDATE)\s+([A-Za-z][A-Za-z0-9_@#$]*(?:\.[A-Za-z][A-Za-z0-9_@#$]*)?)",
    re.IGNORECASE,
)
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
    r"^(?:[A-Za-z0-9_@#$]+\.)?(?P<col>[A-Za-z][A-Za-z0-9_@#$]*)$"
)
_SQL_KEYWORDS = frozenset(
    {
        "CURRENT",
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
        cat = "alphanumeric" if re.search(r"[XA]", pattern) else "numeric"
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
    pat = re.compile(rf"\b{re.escape(upper)}\b", re.IGNORECASE)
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


def _ddl_table_columns(ddl_source: str | Path) -> dict[str, set[str]]:
    text = (
        ddl_source.read_text(encoding="utf-8", errors="replace")
        if isinstance(ddl_source, Path)
        else ddl_source
    )
    parsed = parse_ddl(text)
    mapping: dict[str, set[str]] = {}
    for tbl in parsed.tables:
        cols = {c.name.upper() for c in tbl.columns}
        full = tbl.name.upper()
        short = full.rpartition(".")[2]
        mapping[full] = cols
        mapping.setdefault(short, cols)
    return mapping


def _extract_sql_tables(sql_text: str) -> list[str]:
    tables: list[str] = []
    for match in _FROM_TABLE_RE.finditer(sql_text):
        token = match.group(1).strip().upper()
        if token.startswith(":") or token in _SQL_KEYWORDS:
            continue
        if token not in tables:
            tables.append(token)
    return tables


def _extract_sql_columns(sql_text: str) -> list[str]:
    cols: list[str] = []
    if (m := _INSERT_COLS_RE.search(sql_text)) is not None:
        raw_list = m.group("cols").split(",")
    elif (m := _UPDATE_SET_RE.search(sql_text)) is not None:
        raw_list = [part.split("=", 1)[0] for part in m.group("sets").split(",")]
    elif (m := _SELECT_COLS_RE.search(sql_text)) is not None:
        raw_list = m.group("cols").split(",")
    else:
        return []
    for raw in raw_list:
        item = raw.strip()
        if not item or item == "*" or "(" in item or item.startswith((":", "'")):
            continue
        if (cm := _SIMPLE_COL_RE.fullmatch(item)) is not None:
            col = cm.group("col").upper()
            if col not in _SQL_KEYWORDS:
                cols.append(col)
    return cols


def check_sql_contracts(
    surface: Any,
    suite: MockTestSuite,
    ddl_source: str | Path,
) -> list[ContractIssue]:
    """Cross-check mocked/real SQL sites against DB2 DDL tables and columns."""
    ddl_tables = _ddl_table_columns(ddl_source)
    if not ddl_tables:
        return []
    sql_sites = [s for s in surface.boundary_sites if s.category is MockCategory.SQL]
    issues: list[ContractIssue] = []
    seen: set[tuple[str, str]] = set()
    active_sites = [
        site
        for site in sql_sites
        if any(
            directive_matches_site(d, site)
            for case in suite.test_cases
            for d in case.mocks
        )
    ]
    for site in active_sites:
        sql_text = (site.match_text or "").strip()
        tables = _extract_sql_tables(sql_text)
        known_cols: set[str] = set()
        missing_table = False
        for tbl in tables:
            cols = ddl_tables.get(tbl) or ddl_tables.get(tbl.rpartition(".")[2])
            if cols is None:
                missing_table = True
                msg = f"EXEC SQL at line {site.line} references unknown DDL table {tbl}"
                key = ("MOCK_CONTRACT_UNKNOWN_TABLE", msg)
                if key not in seen:
                    seen.add(key)
                    issues.append(
                        ContractIssue(
                            code="MOCK_CONTRACT_UNKNOWN_TABLE",
                            severity="error",
                            message=msg,
                            line=site.line,
                        )
                    )
            else:
                known_cols |= cols
        if missing_table or not known_cols:
            continue
        for col in _extract_sql_columns(sql_text):
            if col not in known_cols:
                msg = (
                    f"EXEC SQL at line {site.line} references unknown column "
                    f"{col} not declared in DDL table(s) {', '.join(tables)}"
                )
                key = ("MOCK_CONTRACT_UNKNOWN_COLUMN", msg)
                if key not in seen:
                    seen.add(key)
                    issues.append(
                        ContractIssue(
                            code="MOCK_CONTRACT_UNKNOWN_COLUMN",
                            severity="error",
                            message=msg,
                            line=site.line,
                        )
                    )
    return issues
