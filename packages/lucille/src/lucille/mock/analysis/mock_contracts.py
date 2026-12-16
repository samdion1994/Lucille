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

from lucille.cobol.api import (
    DataGeneratorOptions,
    expand_copybooks,
    flatten_record,
    parse_cobol,
)
from lucille.defs.api import parse_ddl
from lucille.mock._lines import strip_inline_comment
from lucille.mock._qualified import _words as _qualified_words
from lucille.mock.analysis.refusal._gates import directive_matches_site
from lucille.mock.model import MockCategory, MockDirective, MockTestSuite

_SELECT_COLS_RE = re.compile(
    r"\bSELECT\s+(?:DISTINCT\s+|ALL\s+)?(?P<cols>.+?)\s+(?:INTO|FROM)\b",
    re.IGNORECASE | re.DOTALL,
)
_INSERT_COLS_RE = re.compile(
    r"\bINSERT\s+INTO\s+(?P<table>[A-Za-z0-9_@#$.]+)\s*\((?P<cols>[^)]+)\)",
    re.IGNORECASE | re.DOTALL,
)
_UPDATE_SET_RE = re.compile(
    r"\bUPDATE\s+(?P<table>[A-Za-z0-9_@#$.]+)\s+SET\s+(?P<sets>.+?)"
    r"(?:\bWHERE\b|\bEND-EXEC\b|$)",
    re.IGNORECASE | re.DOTALL,
)
_WHERE_CLAUSE_RE = re.compile(
    r"\bWHERE\b(?P<expr>.+?)(?=\b(?:GROUP\s+BY|ORDER\s+BY|HAVING|UNION|"
    r"INTERSECT|EXCEPT|FETCH\s+FIRST|FOR\s+(?:FETCH|READ|UPDATE)|"
    r"OPTIMIZE\s+FOR|WITH\s+(?:UR|CS|RS|RR)|LIMIT|SELECT|FROM|WHERE|"
    r"END-EXEC)\b|$)",
    re.IGNORECASE | re.DOTALL,
)
_WHERE_CURRENT_OF_RE = re.compile(r"\bCURRENT\s+OF\s+[A-Za-z0-9_@#$]+", re.IGNORECASE)
_ON_CLAUSE_RE = re.compile(
    r"\bON\b(?P<expr>.+?)(?=\b(?:WHERE|JOIN|INNER|LEFT|RIGHT|FULL|CROSS|"
    r"OUTER|GROUP\s+BY|ORDER\s+BY|HAVING|UNION|INTERSECT|EXCEPT|FETCH|"
    r"FOR|WITH|LIMIT|SELECT|FROM|SET|END-EXEC)\b|$)",
    re.IGNORECASE | re.DOTALL,
)
_HAVING_CLAUSE_RE = re.compile(
    r"\bHAVING\b(?P<expr>.+?)(?=\b(?:ORDER\s+BY|UNION|INTERSECT|EXCEPT|"
    r"FETCH|FOR|WITH|LIMIT|SELECT|FROM|END-EXEC)\b|$)",
    re.IGNORECASE | re.DOTALL,
)
_GROUP_ORDER_RE = re.compile(
    r"\b(?:GROUP|ORDER)\s+BY\b(?P<expr>.+?)(?=\b(?:HAVING|ORDER\s+BY|"
    r"UNION|INTERSECT|EXCEPT|FETCH|FOR|WITH|LIMIT|SELECT|FROM|"
    r"END-EXEC)\b|$)",
    re.IGNORECASE | re.DOTALL,
)
_SELECT_ALIAS_RE = re.compile(r"\bAS\s+([A-Za-z][A-Za-z0-9_@#$]*)", re.IGNORECASE)
_TRAILING_ALIAS_RE = re.compile(
    r"\s+\bAS\s+[A-Za-z][A-Za-z0-9_@#$]*\s*$", re.IGNORECASE
)
_HOST_VAR_RE = re.compile(r":[A-Za-z][A-Za-z0-9_@#$-]*(?:\.[A-Za-z][A-Za-z0-9_@#$-]*)*")
_EXPR_COL_RE = re.compile(
    r"(?<![A-Za-z0-9_@#$:.])"
    r"(?P<qual>(?:[A-Za-z][A-Za-z0-9_@#$]*\.)*)"
    r"(?P<col>[A-Za-z][A-Za-z0-9_@#$]*)"
    # The whole name, then not a function call: without the first
    # lookahead `COUNT(*)` backtracked to a column `COUN`.
    r"(?![A-Za-z0-9_@#$]|\s*\()"
)
_SIMPLE_COL_RE = re.compile(
    r"^(?P<qual>(?:[A-Za-z0-9_@#$]+\.)*)(?P<col>[A-Za-z][A-Za-z0-9_@#$]*)$"
)
_QUOTED_LITERAL_RE = re.compile(r'"(?:[^"]|"")*"|\'(?:[^\']|\'\')*\'')
_FALLBACK_WRITE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"\b(?:TO|GIVING|INTO)\s+([A-Z][A-Z0-9-]*(?:\s+(?:OF|IN)\s+[A-Z][A-Z0-9-]*)*)",
        re.IGNORECASE,
    ),
    re.compile(
        r"\bCOMPUTE\s+([A-Z][A-Z0-9-]*(?:\s+(?:OF|IN)\s+[A-Z][A-Z0-9-]*)*)\s*=",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:SET|INITIALIZE|ACCEPT)\s+"
        r"([A-Z][A-Z0-9-]*(?:\s+(?:OF|IN)\s+[A-Z][A-Z0-9-]*)*)",
        re.IGNORECASE,
    ),
)
_SQL_KEYWORDS = frozenset(
    {
        # CHAR(date, ISO) and its kin: a datetime format, not a column.
        "ISO",
        "USA",
        "EUR",
        "JIS",
        "LOCAL",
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
        "AND",
        "OR",
        "NOT",
        "IS",
        "IN",
        "BETWEEN",
        "LIKE",
        "ESCAPE",
        "EXISTS",
        "ANY",
        "SOME",
        "CASE",
        "WHEN",
        "THEN",
        "ELSE",
        "END",
        "CAST",
        "AS",
        "ASC",
        "DESC",
        "NULLS",
        "FIRST",
        "LAST",
        "DEFAULT",
        "VALUES",
        "ONLY",
        "ROWS",
        "ROW",
        "FETCH",
        "FOR",
        "READ",
        "UPDATE",
        "OF",
        "WITH",
        "UR",
        "CS",
        "RS",
        "RR",
        "OPTIMIZE",
        "ORDER",
        "GROUP",
        "BY",
        "HAVING",
        "UNION",
        "INTERSECT",
        "EXCEPT",
        "SELECT",
        "FROM",
        "WHERE",
        "INTO",
        "JOIN",
        "INNER",
        "LEFT",
        "RIGHT",
        "FULL",
        "CROSS",
        "OUTER",
        "ON",
        "SET",
        "LIMIT",
        "EXEC",
        "SQL",
        "END-EXEC",
        "YEAR",
        "YEARS",
        "MONTH",
        "MONTHS",
        "DAY",
        "DAYS",
        "HOUR",
        "HOURS",
        "MINUTE",
        "MINUTES",
        "SECOND",
        "SECONDS",
        "MICROSECOND",
        "MICROSECONDS",
        "CHAR",
        "VARCHAR",
        "INT",
        "INTEGER",
        "SMALLINT",
        "BIGINT",
        "DECIMAL",
        "DEC",
        "NUMERIC",
        "FLOAT",
        "DOUBLE",
        "REAL",
        "CLOB",
        "BLOB",
        "GRAPHIC",
        "VARGRAPHIC",
        "DBCLOB",
        "BINARY",
        "VARBINARY",
        "BIT",
        "DATA",
        "CCSID",
        "SBCS",
        "MIXED",
        "OCTETS",
        "CODEUNITS16",
        "CODEUNITS32",
        "ISOLATION",
        "QUERYNO",
        "SKIP",
        "LOCKED",
        "USE",
        "KEEP",
        "LOCKS",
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


def _node_matches_qualifiers(node: Any, qualifiers: list[str]) -> bool:
    """Whether *node*'s enclosing DATA DIVISION items match *qualifiers*
    (innermost first, as written after OF/IN), allowing skipped levels."""
    if not qualifiers:
        return True
    ancestors: list[str] = []
    cur = getattr(node, "parent", None)
    while cur is not None:
        anc_name = str(getattr(cur, "name", "") or "").upper()
        if anc_name:
            ancestors.append(anc_name)
        cur = getattr(cur, "parent", None)
    idx = 0
    for qual in qualifiers:
        try:
            idx = ancestors.index(qual, idx) + 1
        except ValueError:
            return False
    return True


def _find_data_item(
    ast: Any, item_name: str, *, prefer_linkage: bool = False
) -> Any | None:
    words = _qualified_words(item_name)
    if not words:
        return None
    leaf, qualifiers = words[0], words[1:]
    scopes: list[Any] = []
    if prefer_linkage and hasattr(ast, "get_division"):
        data_div = ast.get_division("DATA")
        linkage = (
            data_div.get_section_by_name("LINKAGE")
            if data_div is not None and hasattr(data_div, "get_section_by_name")
            else None
        )
        if linkage is not None:
            scopes.append(linkage.find_all_by_type("CobolDataItem"))
    scopes.append(ast.find_all_by_type("CobolDataItem"))
    for nodes in scopes:
        for node in nodes:
            name = str(getattr(node, "name", "") or "").upper()
            if name == leaf and _node_matches_qualifiers(node, qualifiers):
                return node
    return None


def _item_info(ast: Any, item_name: str, *, prefer_linkage: bool = False) -> _ParamInfo:
    wanted = item_name.upper()
    node = _find_data_item(ast, item_name, prefer_linkage=prefer_linkage)
    if node is None:
        return _ParamInfo(wanted, "unknown", None)
    options = DataGeneratorOptions().for_record_image()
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


def _arithmetic_written_targets(data: Mapping[str, Any]) -> list[str]:
    written: list[str] = []
    givings = [x for x in (data.get("givings") or ()) if isinstance(x, str)]
    if not givings and isinstance(data.get("giving"), str):
        givings = [data["giving"]]
    if givings:
        written.extend(givings)
    else:
        written.extend(x for x in (data.get("targets") or ()) if isinstance(x, str))
        if isinstance(data.get("target"), str):
            written.append(data["target"])
    if isinstance(data.get("remainder"), str):
        written.append(data["remainder"])
    return written


def _inspect_written_targets(data: Mapping[str, Any]) -> list[str]:
    written: list[str] = []
    if str(data.get("inspect_type") or "").upper() != "TALLYING" and isinstance(
        data.get("target"), str
    ):
        written.append(data["target"])
    for clause in data.get("tallying_clauses") or ():
        if isinstance(clause, Mapping) and isinstance(clause.get("counter"), str):
            written.append(clause["counter"])
    return written


def _unstring_written_targets(data: Mapping[str, Any]) -> list[str]:
    written: list[str] = []
    for entry in data.get("into_targets") or ():
        if isinstance(entry, Mapping):
            for key in (
                "target",
                "delimiter_var",
                "count_var",
                "delimiter_in",
                "count_in",
            ):
                val = entry.get(key)
                if isinstance(val, str):
                    written.append(val)
        elif isinstance(entry, str):
            written.append(entry)
    for key in ("tallying_variable", "pointer_variable", "tallying_in", "pointer"):
        val = data.get(key)
        if isinstance(val, str):
            written.append(val)
    return written


def _statement_written_targets(data: Mapping[str, Any]) -> list[str]:
    stmt_type = str(data.get("statement_type") or "").upper()
    if stmt_type in {"ADD", "SUBTRACT", "MULTIPLY", "DIVIDE"}:
        return _arithmetic_written_targets(data)
    if stmt_type == "INSPECT":
        return _inspect_written_targets(data)
    if stmt_type == "UNSTRING":
        return _unstring_written_targets(data)
    written: list[str] = []
    for key in ("targets", "givings", "receiving_fields"):
        written.extend(x for x in (data.get(key) or ()) if isinstance(x, str))
    if stmt_type == "SET":
        for group in data.get("groups") or ():
            if isinstance(group, Mapping):
                written.extend(
                    x for x in (group.get("targets") or ()) if isinstance(x, str)
                )
    for key in ("target", "into_target", "pointer_variable"):
        val = data.get(key)
        if isinstance(val, str):
            written.append(val)
    return written


def _callee_modified_names(callee_ast: Any) -> set[str]:
    modified: set[str] = set()
    for stmt in callee_ast.get_all_statements():
        for target in _statement_written_targets(stmt.to_dict()):
            words = _qualified_words(target)
            if words:
                modified.add(words[0])
    return modified


def _clean_body_lines(body_lines: Sequence[str]) -> list[str]:
    cleaned: list[str] = []
    for line in body_lines:
        code = strip_inline_comment(line).strip()
        if not code or code == "*" or code.startswith("* "):
            continue
        cleaned.append(code)
    return cleaned


def _fallback_body_targets(cleaned: Sequence[str]) -> list[str]:
    masked = _QUOTED_LITERAL_RE.sub(" ", " ".join(cleaned))
    targets: list[str] = []
    for pattern in _FALLBACK_WRITE_PATTERNS:
        for match in pattern.finditer(masked):
            targets.append(match.group(1))
    return targets


def _body_written_targets(body_lines: Sequence[str]) -> list[str]:
    cleaned = _clean_body_lines(body_lines)
    if not cleaned:
        return []
    src = (
        "IDENTIFICATION DIVISION.\n"
        "PROGRAM-ID. MOCK-BODY.\n"
        "PROCEDURE DIVISION.\n"
        "P.\n" + "\n".join(f"    {ln}" for ln in cleaned) + "\n    CONTINUE.\n"
    )
    parsed = parse_cobol(src, free_form=True)
    if parsed.success and parsed.ast is not None:
        targets: list[str] = []
        for stmt in parsed.ast.get_all_statements():
            targets.extend(_statement_written_targets(stmt.to_dict()))
        return targets
    return _fallback_body_targets(cleaned)


def _is_subsequence(needle: list[str], haystack: list[str]) -> bool:
    idx = 0
    for item in needle:
        try:
            idx = haystack.index(item, idx) + 1
        except ValueError:
            return False
    return True


def _target_matches_field(target: str, field_name: str) -> bool:
    t_words = _qualified_words(target)
    f_words = _qualified_words(field_name)
    if not t_words or not f_words:
        return False
    if t_words == f_words:
        return True
    if t_words[0] == f_words[0]:
        if len(t_words) == 1 or len(f_words) == 1:
            return True
        return _is_subsequence(f_words[1:], t_words[1:]) or _is_subsequence(
            t_words[1:], f_words[1:]
        )
    return len(f_words) == 1 and f_words[0] in t_words[1:]


def _directive_writes_field(directive: MockDirective, field_name: str) -> bool:
    if any(
        _target_matches_field(target, field_name)
        for target in _body_written_targets(directive.body_lines)
    ):
        return True
    for row in directive.rows or ():
        if any(_target_matches_field(k, field_name) for k, _ in row):
            return True
    if directive.terminal_row and any(
        _target_matches_field(k, field_name) for k, _ in directive.terminal_row
    ):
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
        l_info = _item_info(callee_ast, l_param, prefer_linkage=True)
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


def _parse_callee(
    prog: str,
    src_val: str | Path,
    copybook_paths: Sequence[str | Path] | None,
) -> Any:
    text = (
        src_val.read_text(encoding="utf-8", errors="replace")
        if isinstance(src_val, Path)
        else src_val
    )
    if copybook_paths:
        try:
            text = expand_copybooks(
                text,
                copybook_paths=[str(p) for p in copybook_paths],
                skip_missing_copybooks=True,
            ).expanded_source
        except (OSError, ValueError):
            pass
    parsed = parse_cobol(text, filename=f"{prog}.cbl")
    return parsed.ast if parsed.success else None


def check_call_contracts(
    caller_ast: Any,
    surface: Any,
    suite: MockTestSuite,
    callee_sources: Mapping[str, str | Path],
    copybook_paths: Sequence[str | Path] | None = None,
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
                parsed_callees[prog] = _parse_callee(
                    prog, upper_sources[prog], copybook_paths
                )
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


def _expr_column_refs(
    expr: str, skip_names: frozenset[str] = frozenset()
) -> list[tuple[str, str]]:
    """Extract `(qualifier, column)` references from a SQL expression fragment."""
    cleaned = _HOST_VAR_RE.sub(" ", expr)
    refs: list[tuple[str, str]] = []
    for match in _EXPR_COL_RE.finditer(cleaned):
        qual = (match.group("qual") or "").rstrip(".").upper()
        col = match.group("col").upper()
        if col in _SQL_KEYWORDS or (not qual and col in skip_names):
            continue
        refs.append((qual, col))
    return refs


def _insert_column_refs(cols_text: str) -> list[tuple[str, str]]:
    refs: list[tuple[str, str]] = []
    for raw in cols_text.split(","):
        item = raw.strip()
        if not item or item == "*" or "(" in item or item.startswith(":"):
            continue
        if (cm := _SIMPLE_COL_RE.fullmatch(item)) is not None:
            col = cm.group("col").upper()
            if col not in _SQL_KEYWORDS:
                refs.append(((cm.group("qual") or "").rstrip(".").upper(), col))
    return refs


def _select_column_refs(
    cols_text: str, skip_names: frozenset[str]
) -> list[tuple[str, str]]:
    refs: list[tuple[str, str]] = []
    for raw in cols_text.split(","):
        item = _TRAILING_ALIAS_RE.sub("", raw.strip()).strip()
        if not item or item == "*" or item.startswith(":"):
            continue
        refs.extend(_expr_column_refs(item, skip_names))
    return refs


def _sql_column_refs(
    structure: str, skip_names: frozenset[str] = frozenset()
) -> list[tuple[str, str]]:
    """`(qualifier, column)` across all SQL clauses (INSERT, UPDATE SET,
    SELECT, WHERE, ON, HAVING, GROUP BY, ORDER BY) in *structure*."""
    select_aliases = frozenset(
        m.group(1).upper() for m in _SELECT_ALIAS_RE.finditer(structure)
    )
    refs: list[tuple[str, str]] = []
    for m in _INSERT_COLS_RE.finditer(structure):
        refs.extend(_insert_column_refs(m.group("cols")))
    for m in _UPDATE_SET_RE.finditer(structure):
        refs.extend(_expr_column_refs(m.group("sets"), skip_names))
    for m in _SELECT_COLS_RE.finditer(structure):
        refs.extend(_select_column_refs(m.group("cols"), skip_names))
    for m in _WHERE_CLAUSE_RE.finditer(structure):
        where_expr = _WHERE_CURRENT_OF_RE.sub(" ", m.group("expr"))
        refs.extend(_expr_column_refs(where_expr, skip_names))
    for m in _ON_CLAUSE_RE.finditer(structure):
        refs.extend(_expr_column_refs(m.group("expr"), skip_names))
    alias_skip = skip_names | select_aliases
    for m in _HAVING_CLAUSE_RE.finditer(structure):
        refs.extend(_expr_column_refs(m.group("expr"), alias_skip))
    for m in _GROUP_ORDER_RE.finditer(structure):
        refs.extend(_expr_column_refs(m.group("expr"), alias_skip))
    return list(dict.fromkeys(refs))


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
    table_names = frozenset(owners.keys())
    for qualifier, col in _sql_column_refs(structure, skip_names=table_names):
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
