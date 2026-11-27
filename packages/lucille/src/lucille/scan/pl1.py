"""Connections out of PL/I programs.

As the LandParty backend's PL/I extractor derives them: each CALL and FETCH
is a ``calls`` row (0.9 a static target, 0.3 an entry variable nothing
resolves), each ``%INCLUDE`` an ``includes`` row (0.95), and the segments a
literal SSA names in a ``CALL PLITDLI`` are ``uses_ims_segment`` rows (0.8).
The PL/I parser does not read EXEC SQL, so its statements are cut from the
text (up to the ``;`` outside strings and comments) and read by the COBOL SQL
parser. Each ENTRY name is a ``subroutine`` row.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from lucille.pl1 import api as pl1_api
from lucille.scan.cobol_sql import text_sql_connections
from lucille.scan.model import (
    CALLS,
    FAILED,
    INCLUDES,
    INTERNAL,
    PARSED,
    PARTIAL,
    SUBROUTINE,
    UNRESOLVED,
    USES_IMS_SEGMENT,
    Connection,
)
from lucille.scan.systems import STANDARD_ENTRIES, SYSTEM_CALLS

_EXEC_SQL = re.compile(r"\bEXEC\s+SQL\b", re.IGNORECASE)
_DLI_ROUTINES = frozenset({"PLITDLI", "CBLTDLI", "AIBTDLI", "CEETDLI"})
_SEGMENT = re.compile(r"^([A-Z@#$][A-Z0-9@#$]{0,7})(?=[\s(*]|$)")


@dataclass
class Pl1Extract:
    """What a PL/I program says about itself and its connections."""

    name: str
    names: list[str]
    status: str = PARSED
    error: str | None = None
    connections: list[Connection] = field(default_factory=list)


def _line(node: Any) -> int | None:
    line = getattr(getattr(node, "location", None), "line", None)
    return line if isinstance(line, int) else None


def _upper(value: object) -> str:
    return str(value or "").strip().strip("'\"").strip().upper()


def _segments(call: Any) -> list[str]:
    out = []
    arguments = list(getattr(call, "arguments", None) or ())
    literal = list(getattr(call, "literal_arguments", None) or ())
    for value, is_literal in list(zip(arguments, literal, strict=False))[1:]:
        if not is_literal:
            continue
        match = _SEGMENT.match(_upper(value))
        if match and match.group(1) not in out:
            out.append(match.group(1))
    return out


def _call_rows(call: Any, source: str, call_type: str) -> list[Connection]:
    line = _line(call)
    target = _upper(getattr(call, "external_name", None) or call.target)
    detail: dict[str, Any] = {"call_type": call_type, "dep_type": "program_call"}
    if getattr(call, "is_dynamic", False) or getattr(call, "is_entry_variable", False):
        detail.update(is_dynamic=True, variable_name=target)
        detail["resolution_status"] = "unresolved_dynamic"
        return [
            Connection(
                source,
                "program",
                CALLS,
                target,
                "variable",
                0.3,
                line,
                detail,
                resolution=UNRESOLVED,
            )
        ]
    if target in SYSTEM_CALLS:
        detail.update(is_system_interface=True, system_type=SYSTEM_CALLS[target])
    rows = [Connection(source, "program", CALLS, target, "program", 0.9, line, detail)]
    if target in _DLI_ROUTINES:
        for segment in _segments(call):
            rows.append(
                Connection(
                    source,
                    "program",
                    USES_IMS_SEGMENT,
                    segment,
                    "ims_segment",
                    0.8,
                    line,
                    {"via_routine": target},
                )
            )
    return rows


def _skip_quoted(text: str, i: int) -> int:
    quote = text[i]
    j = text.find(quote, i + 1)
    return len(text) if j < 0 else j + 1


def _statement_end(text: str, start: int) -> int:
    """The index of the ``;`` ending the statement at *start*."""
    i = start
    while i < len(text):
        char = text[i]
        if char in "'\"":
            i = _skip_quoted(text, i)
        elif text.startswith("/*", i):
            end = text.find("*/", i + 2)
            i = len(text) if end < 0 else end + 2
        elif char == ";":
            return i
        else:
            i += 1
    return len(text)


def sql_statements(text: str) -> list[tuple[str, int]]:
    """``(statement text, line)`` for each EXEC SQL in PL/I *text*."""
    out = []
    for match in _EXEC_SQL.finditer(text):
        line_start = text.rfind("\n", 0, match.start()) + 1
        prefix = text[line_start : match.start()]
        if "/*" in prefix and "*/" not in prefix:
            continue
        end = _statement_end(text, match.end())
        out.append(
            (text[match.end() : end].strip(), text.count("\n", 0, match.start()) + 1)
        )
    return out


def _ast_rows(ast: Any, name: str, names: list[str]) -> list[Connection]:
    rows: list[Connection] = []
    for call in getattr(ast, "calls", None) or ():
        if not getattr(call, "is_builtin", False) and call.target:
            rows.extend(_call_rows(call, name, "CALL"))
    for fetch in getattr(ast, "fetches", None) or ():
        if fetch.target:
            rows.extend(_call_rows(fetch, name, "FETCH"))
    for inc in getattr(ast, "includes", None) or ():
        member = _upper(inc.member_name)
        if member:
            detail: dict[str, Any] = {"copybook_name": member, "kind": inc.kind}
            if inc.library:
                detail["library"] = _upper(inc.library)
            rows.append(
                Connection(
                    name,
                    "program",
                    INCLUDES,
                    member,
                    "copybook",
                    0.95,
                    _line(inc),
                    detail,
                )
            )
    for entry in getattr(ast, "entry_points", None) or ():
        entry_name = _upper(getattr(entry, "name", ""))
        if entry_name and entry_name != name:
            if entry_name not in names and entry_name not in STANDARD_ENTRIES:
                names.append(entry_name)
            rows.append(
                Connection(
                    name,
                    "program",
                    SUBROUTINE,
                    entry_name,
                    "entry",
                    0.95,
                    _line(entry),
                    {"entry_point": entry_name},
                    resolution=INTERNAL,
                )
            )
    return rows


def extract_program(text: str, rel: str, stem: str) -> Pl1Extract:
    """Parse the PL/I program in *text* and list its names and connections."""
    result = pl1_api.parse_pl1(
        text, filename=rel, error_recovery=pl1_api.ErrorRecoveryMode.COLLECT_ALL
    )
    ast = getattr(result, "ast", None)
    name = _upper(getattr(ast, "program_name", None)) or stem
    out = Pl1Extract(name, [name] if name == stem else [name, stem])
    errors = list(getattr(result, "errors", None) or ())
    if ast is None:
        out.status, out.error = FAILED, str(errors[0])[:1000] if errors else "no AST"
    else:
        if errors:
            out.status, out.error = PARTIAL, str(errors[0])[:1000]
        out.connections.extend(_ast_rows(ast, name, out.names))
    out.connections.extend(text_sql_connections(sql_statements(text), name))
    return out
