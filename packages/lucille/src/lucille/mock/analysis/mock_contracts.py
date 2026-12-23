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
        "RECURSIVE",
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


_WITH_CLAUSE_RE = re.compile(r"\bWITH\b(?:\s+RECURSIVE\b)?", re.IGNORECASE)
_CTE_HEAD_RE = re.compile(
    rf"\s*(?P<name>{_NAME})\s*(?:\((?P<cols>[^)]*)\)\s*)?AS\s*\(",
    re.IGNORECASE,
)
_DERIVED_OPEN_RE = re.compile(r"\s*(?:(?:LATERAL|TABLE)\s+)?\(", re.IGNORECASE)
_DERIVED_ALIAS_RE = re.compile(
    rf"\s*(?:AS\s+)?(?P<alias>{_NAME})(?:\s*\((?P<cols>[^)]*)\))?",
    re.IGNORECASE,
)
_EXPLICIT_ALIAS_END_RE = re.compile(rf"\bAS\s+(?P<alias>{_NAME})\s*$", re.IGNORECASE)
_IMPLICIT_ALIAS_END_RE = re.compile(
    rf"(?:\)|\S)\s+(?P<alias>{_NAME})\s*$", re.IGNORECASE
)
_SELECT_END_WORDS = frozenset({"INTO", "FROM", "UNION", "EXCEPT", "INTERSECT", "WHERE"})
_WORD_SCAN_RE = re.compile(rf"[()]|{_NAME}")


@dataclass(frozen=True)
class _VirtualTable:
    """A CTE or derived table whose projected columns are validated locally."""

    name: str
    aliased: frozenset[str]
    passthrough: frozenset[str]
    wildcard: bool


def _matching_paren(text: str, open_pos: int) -> int:
    """Index of the `)` closing `text[open_pos]` (`(`), or -1 if unbalanced."""
    depth = 0
    for idx in range(open_pos, len(text)):
        ch = text[idx]
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return idx
    return -1


def _split_top_level_commas(text: str) -> list[str]:
    """Split *text* on commas at parenthesis depth 0."""
    parts: list[str] = []
    depth = 0
    start = 0
    for idx, ch in enumerate(text):
        if ch == "(":
            depth += 1
        elif ch == ")" and depth > 0:
            depth -= 1
        elif ch == "," and depth == 0:
            parts.append(text[start:idx])
            start = idx + 1
    parts.append(text[start:])
    return parts


def _first_select_cols(subquery: str) -> str | None:
    """Return the first top-level SELECT item list inside *subquery*, or None."""
    depth = 0
    cols_start: int | None = None
    for m in _WORD_SCAN_RE.finditer(subquery):
        tok = m.group(0)
        if tok == "(":
            depth += 1
            continue
        if tok == ")":
            depth = max(0, depth - 1)
            continue
        if depth != 0:
            continue
        word = tok.upper()
        if cols_start is None:
            if word == "SELECT":
                cols_start = m.end()
        elif (
            word in ("DISTINCT", "ALL") and not subquery[cols_start : m.start()].strip()
        ):
            cols_start = m.end()
        elif word in _SELECT_END_WORDS:
            return subquery[cols_start : m.start()]
    return subquery[cols_start:] if cols_start is not None else None


def _projected_item(raw: str) -> tuple[str | None, str | None, bool]:
    """Classify one SELECT item as `(aliased_name, passthrough_name, wildcard)`."""
    item = raw.strip()
    if not item:
        return None, None, False
    if item == "*" or item.endswith(".*"):
        return None, None, True
    if (explicit := _EXPLICIT_ALIAS_END_RE.search(item)) is not None:
        return explicit.group("alias").upper(), None, False
    if (simple := _SIMPLE_COL_RE.fullmatch(item)) is not None:
        col = simple.group("col").upper()
        return (None, col, False) if col not in _SQL_KEYWORDS else (None, None, False)
    if (implicit := _IMPLICIT_ALIAS_END_RE.search(item)) is not None:
        alias = implicit.group("alias").upper()
        if alias not in _SQL_KEYWORDS:
            return alias, None, False
    return None, None, False


def _projected_columns(subquery: str) -> tuple[frozenset[str], frozenset[str], bool]:
    """Projected `(aliased, passthrough, wildcard)` columns of *subquery*."""
    cols_text = _first_select_cols(subquery)
    if cols_text is None:
        return frozenset(), frozenset(), False
    aliased: set[str] = set()
    passthrough: set[str] = set()
    wildcard = False
    for raw in _split_top_level_commas(cols_text):
        al, pt, wc = _projected_item(raw)
        if al:
            aliased.add(al)
        if pt:
            passthrough.add(pt)
        wildcard = wildcard or wc
    return frozenset(aliased), frozenset(passthrough), wildcard


def _parse_col_list(cols_text: str | None) -> frozenset[str]:
    if not cols_text:
        return frozenset()
    return frozenset(
        part.strip().upper()
        for part in cols_text.split(",")
        if part.strip() and part.strip().upper() not in _SQL_KEYWORDS
    )


def _virtual_from_subquery(
    name: str, body: str, explicit_cols: str | None
) -> _VirtualTable:
    if explicit_cols is not None:
        return _VirtualTable(name, _parse_col_list(explicit_cols), frozenset(), False)
    aliased, passthrough, wildcard = _projected_columns(body)
    return _VirtualTable(name, aliased, passthrough, wildcard)


def _cte_definitions(structure: str) -> list[_VirtualTable]:
    """CTEs declared by `WITH [RECURSIVE] name [(cols)] AS (...) [, ...]`."""
    ctes: list[_VirtualTable] = []
    for with_match in _WITH_CLAUSE_RE.finditer(structure):
        pos = with_match.end()
        while (m := _CTE_HEAD_RE.match(structure, pos)) is not None:
            close_pos = _matching_paren(structure, m.end() - 1)
            if close_pos < 0:
                break
            body = structure[m.end() : close_pos]
            ctes.append(
                _virtual_from_subquery(m.group("name").upper(), body, m.group("cols"))
            )
            rest = structure[close_pos + 1 :].lstrip()
            if not rest.startswith(","):
                break
            pos = len(structure) - len(rest) + 1
    return ctes


def _consume_derived_table(
    structure: str, pos: int
) -> tuple[_VirtualTable | None, int] | None:
    """Parse `(SELECT ...) [AS] alias [(cols)]` starting at *pos*, or None."""
    open_match = _DERIVED_OPEN_RE.match(structure, pos)
    if open_match is None:
        return None
    close_pos = _matching_paren(structure, open_match.end() - 1)
    if close_pos < 0:
        return None
    body = structure[open_match.end() : close_pos]
    alias_match = _DERIVED_ALIAS_RE.match(structure, close_pos + 1)
    if alias_match is not None:
        alias = alias_match.group("alias").upper()
        if alias not in _NOT_AN_ALIAS and alias not in _SQL_KEYWORDS:
            vt = _virtual_from_subquery(alias, body, alias_match.group("cols"))
            return vt, alias_match.end()
    return None, close_pos + 1


def _next_from_item(structure: str, end: int, listed: bool) -> int | None:
    if not listed:
        return None
    rest = structure[end:].lstrip()
    if not rest.startswith(","):
        return None
    return len(structure) - len(rest) + 1


def _consume_table_ref(structure: str, pos: int) -> tuple[_TableRef, int] | None:
    m = _TABLE_REF_RE.match(structure, pos)
    if m is None:
        return None
    name = m.group("table").upper()
    if name in _NOT_A_TABLE:
        return None
    alias = (m.group("alias") or "").upper()
    end = m.end()
    if alias in _NOT_AN_ALIAS:
        alias, end = "", m.end("table")
    return _TableRef(name, alias), end


def _table_and_derived_refs(
    structure: str,
) -> tuple[list[_TableRef], list[_VirtualTable]]:
    """Extract table references and derived-table aliases from *structure*."""
    refs: list[_TableRef] = []
    derived: list[_VirtualTable] = []
    for keyword in _TABLE_KEYWORD_RE.finditer(structure):
        pos: int | None = keyword.end()
        kw = keyword.group(0).upper()
        listed = kw == "FROM"
        while pos is not None:
            sub = (
                _consume_derived_table(structure, pos)
                if kw in ("FROM", "JOIN")
                else None
            )
            if sub is not None:
                vt, end = sub
                if vt is not None:
                    derived.append(vt)
                pos = _next_from_item(structure, end, listed)
                continue
            parsed = _consume_table_ref(structure, pos)
            if parsed is None:
                break
            ref, end = parsed
            if ref not in refs:
                refs.append(ref)
            pos = _next_from_item(structure, end, listed)
    return refs, derived


def _table_refs(structure: str) -> list[_TableRef]:
    return _table_and_derived_refs(structure)[0]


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


def _qualifier_tables(
    refs: list[_TableRef], derived: Sequence[_VirtualTable] = ()
) -> dict[str, str]:
    """What a column qualifier may be: a correlation name, a table's full
    name, its short name when the statement gives it no correlation, or a
    derived-table alias."""
    owners: dict[str, str] = {}
    for ref in refs:
        owners.setdefault(ref.name, ref.name)
        if ref.alias:
            owners[ref.alias] = ref.name
        else:
            owners.setdefault(ref.name.rpartition(".")[2], ref.name)
    for vt in derived:
        owners.setdefault(vt.name, vt.name)
    return owners


#: The one-row table every Db2 has, under the names a program uses.
_DUMMY_TABLES = frozenset({"SYSIBM.SYSDUMMY1", "SYSDUMMY1"})


def _resolve_virtual_columns(
    virtuals: Sequence[_VirtualTable], base_cols: set[str]
) -> dict[str, set[str]]:
    """Resolve projected column sets for CTEs and derived tables against real
    DDL columns so valid projections pass while unknown base columns still fail."""
    available = set(base_cols)
    for vt in virtuals:
        available |= vt.aliased
    resolved: dict[str, set[str]] = {}
    changed = True
    while changed:
        changed = False
        for vt in virtuals:
            cols = (
                set(available)
                if vt.wildcard
                else set(vt.aliased) | (set(vt.passthrough) & available)
            )
            prev = resolved.get(vt.name, set())
            merged = prev | cols
            if merged != prev or vt.name not in resolved:
                resolved[vt.name] = merged
                available |= merged
                changed = True
    return resolved


def _resolve_ddl_tables(
    refs: list[_TableRef],
    cte_names: frozenset[str],
    ddl: _DdlTables,
    line: int,
) -> tuple[dict[str, set[str]], list[ContractIssue]]:
    known: dict[str, set[str]] = {}
    issues: list[ContractIssue] = []
    for ref in refs:
        if ref.name in cte_names:
            continue
        cols = ddl.resolve(ref.name)
        if cols is None and ref.name in _DUMMY_TABLES:
            cols = {"IBMREQD"}  # Db2 always has it; USE REAL SQL makes it
        if cols is None:
            issues.append(
                ContractIssue(
                    code="MOCK_CONTRACT_UNKNOWN_TABLE",
                    severity="error",
                    message=(
                        f"EXEC SQL at line {line} references unknown DDL "
                        f"table {ref.name}"
                    ),
                    line=line,
                )
            )
        else:
            known[ref.name] = cols
    return known, issues


def _site_sql_issues(site: Any, ddl: _DdlTables) -> list[ContractIssue]:
    text = (site.match_text or "").strip()
    if re.match(r"(?:EXEC\s+SQL\s+)?FETCH\b", text, re.IGNORECASE):
        return []  # FETCH ... FROM names a cursor, not a table
    structure = _sql_structure(text)
    ctes = _cte_definitions(structure)
    cte_names = frozenset(vt.name for vt in ctes)
    refs, derived = _table_and_derived_refs(structure)
    known, issues = _resolve_ddl_tables(refs, cte_names, ddl, site.line)
    if issues:
        return issues
    base_cols: set[str] = set().union(*known.values()) if known else set()
    virtual_cols = _resolve_virtual_columns([*ctes, *derived], base_cols)
    for name, cols in virtual_cols.items():
        known[name] = known.get(name, set()) | cols
    if not known:
        return issues
    owners = _qualifier_tables(refs, derived)
    every: set[str] = set().union(*known.values())
    listed = ", ".join(
        dict.fromkeys([*(ref.name for ref in refs), *(v.name for v in derived)])
    )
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
