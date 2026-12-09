"""Connections out of PL/I programs.

As the LandParty backend's PL/I extractor derives them: each CALL and FETCH
is a ``calls`` row (0.9 a static target, 0.3 an entry variable nothing
resolves), each ``%INCLUDE`` an ``includes`` row (0.95), and the segments a
literal SSA names in a ``CALL PLITDLI`` are ``uses_ims_segment`` rows (0.8).
The PL/I parser does not read EXEC SQL, so its statements are cut from the
text (up to the ``;`` outside strings and comments) and read by the COBOL SQL
parser. Each ENTRY name is a ``subroutine`` row.

The parser reads no EXEC CICS and no file I/O either, so both are read from
the text the same way (:func:`text_rows`): ``EXEC CICS LINK / XCTL / LOAD
PROGRAM(...)`` is a ``calls`` row, an ``EXEC CICS`` file command naming its
file in a literal a ``reads_file`` / ``writes_file`` row on a ``cics_file``,
and ``READ / GET`` and ``WRITE / REWRITE / DELETE / LOCATE / PUT`` with
``FILE(name)`` a row on the program's own file (``ddname``: the file name,
which is the DD unless an OPEN gives a TITLE).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from lucille.pl1 import api as pl1_api
from lucille.scan import cics_text
from lucille.scan.cobol_sql import text_sql_connections
from lucille.scan.model import (
    CALLS,
    FAILED,
    INCLUDES,
    INTERNAL,
    PARSED,
    PARTIAL,
    READS_FILE,
    SUBROUTINE,
    UNRESOLVED,
    USES_IMS_SEGMENT,
    WRITES_FILE,
    Connection,
)
from lucille.scan.systems import PRECOMPILER_COPYBOOKS, STANDARD_ENTRIES, SYSTEM_CALLS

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
    cleaned = _blank(text, strings=True)
    out = []
    for match in _EXEC_SQL.finditer(cleaned):
        end = _statement_end(text, match.end())
        out.append(
            (text[match.end() : end].strip(), text.count("\n", 0, match.start()) + 1)
        )
    return out


def _blank(text: str, strings: bool) -> str:
    """*text* with its comments (and, with *strings*, what its quotes hold)
    turned to spaces, every character staying where it was."""
    out = list(text)
    i = 0
    while i < len(text):
        if text[i] in "'\"":
            end = _skip_quoted(text, i)
            if strings:
                out[i + 1 : end - 1] = [
                    c if c == "\n" else " " for c in text[i + 1 : end - 1]
                ]
            i = end
        elif text.startswith("/*", i):
            close = text.find("*/", i + 2)
            end = len(text) if close < 0 else close + 2
            out[i:end] = [c if c == "\n" else " " for c in text[i:end]]
            i = end
        else:
            i += 1
    return "".join(out)


_EXEC_CICS = re.compile(r"\bEXEC\s+CICS\s+([A-Z]+)\b([^;]*)", re.IGNORECASE)
_FILE_IO = re.compile(
    r"(?:^|[;:]|\b(?:THEN|ELSE|DO|OTHERWISE|OTHER)\b"
    # a SELECT group's unit: WHEN (1) READ FILE(IN) ...;
    r"|\bWHEN\s*\([^)]*\)"
    # an ON-unit of one statement: ON ENDFILE(IN) PUT FILE(OUT) ...;
    r"|\bON\s+[A-Z]+\s*(?:\([^)]*\))?(?:\s+SNAP\b)?)\s*"
    r"(READ|GET|WRITE|REWRITE|DELETE|LOCATE|PUT)\b[^;]*?"
    r"\bFILE\s*\(\s*([A-Z@#$_][A-Z0-9@#$_]*)\s*\)",
    re.IGNORECASE,
)
_FILE_READS = frozenset({"READ", "GET"})
#: The standard print and input files: no data of the application.
_STANDARD_FILES = frozenset({"SYSPRINT", "SYSIN"})


_DECLARE = re.compile(r"\b(?:DCL|DECLARE)\b([^;]*);", re.IGNORECASE)
_ITEM_NAME = re.compile(r"^\s*(?:\d+\s+)?([A-Z@#$_][A-Z0-9@#$_]*)\b", re.IGNORECASE)
_ITEM_INIT = re.compile(r"\bINIT(?:IAL)?\s*\(\s*'([^']*)'\s*\)", re.IGNORECASE)


def _declaration_items(body: str) -> list[str]:
    """The items of one ``DCL`` statement's *body*, split at the commas
    outside parentheses and quotes (``A CHAR(3), B CHAR(4) INIT('X')``)."""
    items: list[str] = []
    depth, start, quote = 0, 0, ""
    for i, char in enumerate(body):
        if quote:
            quote = "" if char == quote else quote
        elif char in "'\"":
            quote = char
        elif char == "(":
            depth += 1
        elif char == ")":
            depth = max(depth - 1, 0)
        elif char == "," and depth == 0:
            items.append(body[start:i])
            start = i + 1
    items.append(body[start:])
    return items


def _initial_values(code: str) -> dict[str, list[str]]:
    """``DCL name ... INIT('value')`` -> the value, by name: each item of a
    declaration keeps its own initial value (a later item's is never the
    first's); an item whose name cannot be read gives none."""
    found: dict[str, list[str]] = {}
    for statement in _DECLARE.finditer(code):
        for item in _declaration_items(statement.group(1)):
            name, init = _ITEM_NAME.match(item), _ITEM_INIT.search(item)
            if name is None or init is None:
                continue
            value = init.group(1).strip().upper()
            if value:
                found.setdefault(name.group(1).upper(), []).append(value)
    return found


def _cics_rows(code: str, bare: str, source: str) -> list[Connection]:
    initial = _initial_values(code)
    rows: list[Connection] = []
    for match in _EXEC_CICS.finditer(bare):
        operands = code[match.start(2) : match.end(2)]
        line = code.count("\n", 0, match.start()) + 1
        rows.extend(
            cics_text.command_rows(
                match.group(1),
                operands,
                source,
                line,
                lambda name: list(initial.get(name, [])),
            )
        )
    return rows


_OPEN_TITLE = re.compile(
    r"\bOPEN\b[^;]*?\bFILE\s*\(\s*([A-Z@#$_][A-Z0-9@#$_]*)\s*\)[^;]*?"
    r"\bTITLE\s*\(\s*'([^']*)'\s*\)",
    re.IGNORECASE,
)


def _titles(code: str) -> dict[str, str]:
    """File name -> the DD an ``OPEN FILE(f) TITLE('dd')`` names."""
    return {
        m.group(1).upper(): m.group(2).strip().upper()[:8]
        for m in _OPEN_TITLE.finditer(code)
        if m.group(2).strip()
    }


def _file_rows(bare: str, source: str, code: str | None = None) -> list[Connection]:
    """One row per file and direction, at its first statement. The DD is
    the TITLE an OPEN gives the file, else its name cut to eight."""
    titles = _titles(code if code is not None else bare)
    found: dict[tuple[str, str], tuple[int, list[str]]] = {}
    for match in _FILE_IO.finditer(bare):
        verb, name = match.group(1).upper(), match.group(2).upper()
        if name in _STANDARD_FILES:
            continue
        kind = READS_FILE if verb in _FILE_READS else WRITES_FILE
        line = bare.count("\n", 0, match.start(1)) + 1
        verbs = found.setdefault((name, kind), (line, []))[1]
        if verb not in verbs:
            verbs.append(verb)
    return [
        Connection(
            source,
            "program",
            kind,
            name,
            "file",
            0.85,
            line,
            {
                "ddname": titles.get(name, name[:8]),
                "pl1_file_name": name,
                "operations": sorted(verbs),
            },
            resolution=INTERNAL,
        )
        for (name, kind), (line, verbs) in found.items()
    ]


def text_rows(text: str, source: str) -> list[Connection]:
    """The EXEC CICS and file I/O rows of PL/I *text* (module doc)."""
    code, bare = _blank(text, strings=False), _blank(text, strings=True)
    return [*_cics_rows(code, bare, source), *_file_rows(bare, source, code)]


def _ast_rows(ast: Any, name: str, names: list[str]) -> list[Connection]:
    rows: list[Connection] = []
    seen: set[tuple[str, int | None]] = set()
    for call in getattr(ast, "calls", None) or ():
        if not getattr(call, "is_builtin", False) and call.target:
            for row in _call_rows(call, name, "CALL"):
                # ENTRY EXTERNAL('x'): the parser gives the local and the
                # external name; both map to x, one row is kept.
                key = (row.type + ":" + row.target_name, row.line)
                if row.type == CALLS and key in seen:
                    continue
                seen.add(key)
                rows.append(row)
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
    rows.extend(_entry_rows(ast, name, names))
    return rows


def _entry_rows(ast: Any, name: str, names: list[str]) -> list[Connection]:
    """A SUBROUTINE row per ENTRY of the program; each ENTRY name (not a
    standard one) is also one of its *names*."""
    rows: list[Connection] = []
    for entry in getattr(ast, "entry_points", None) or ():
        entry_name = _upper(getattr(entry, "name", ""))
        if not entry_name or entry_name == name:
            continue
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


_PACKAGE = re.compile(
    r"^\s*([A-Z@#$_][A-Z0-9@#$_]*)\s*:\s*PACKAGE\b([^;]*);",
    re.IGNORECASE | re.MULTILINE,
)
_EXPORTS = re.compile(r"\bEXPORTS\s*\(([^)]*)\)", re.IGNORECASE)


def _package_exports(code: str, ast: Any) -> list[str]:
    """The procedures a ``PACKAGE`` exports: those its EXPORTS lists, or
    every procedure for ``EXPORTS(*)`` or none (the default exports all)."""
    # a commented-out PACKAGE statement exports nothing
    match = _PACKAGE.search(_blank(code, strings=False))
    if match is None:
        return []
    procedures = [
        _upper(getattr(p, "name", "")) for p in getattr(ast, "procedures", None) or ()
    ]
    exports = _EXPORTS.search(match.group(2))
    if exports is not None and exports.group(1).strip() != "*":
        return [_upper(n) for n in exports.group(1).split(",") if _upper(n)]
    return [p for p in procedures if p]


def extract_program(text: str, rel: str, stem: str) -> Pl1Extract:
    """Parse the PL/I program in *text* and list its names and connections.
    The text-read rows (EXEC SQL, EXEC CICS, file I/O) read the source
    within its margins: sequence numbers in columns 73-80 broke them."""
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
    code = pl1_api.apply_margins(text, "auto")
    for exported in _package_exports(code, ast):
        if exported not in out.names:
            out.names.append(exported)
    statements = sql_statements(code)
    out.connections.extend(text_sql_connections(statements, name))
    out.connections.extend(_sql_include_rows(statements, name, out.connections))
    out.connections.extend(text_rows(code, name))
    return out


_SQL_INCLUDE = re.compile(r"INCLUDE\s+['\"]?([A-Z0-9@#$_]+)['\"]?\s*;?\s*$", re.I)


def _sql_include_rows(
    statements: list[tuple[str, int]], name: str, rows: list[Connection]
) -> list[Connection]:
    """``includes`` rows for ``EXEC SQL INCLUDE member;`` (a DCLGEN, most
    often), as for COBOL; SQLCA and SQLDA are the precompiler's."""
    have = {(r.target_name, r.line) for r in rows if r.type == INCLUDES}
    out = []
    for text, line in statements:
        found = _SQL_INCLUDE.match(text)
        if found is None:
            continue
        member = found.group(1).upper()
        if (member, line) in have:
            continue
        detail: dict[str, Any] = {"copybook_name": member, "sql_include": True}
        if member in PRECOMPILER_COPYBOOKS:
            detail["precompiler_supplied"] = True
        out.append(
            Connection(
                name, "program", INCLUDES, member, "copybook", 0.95, line, detail
            )
        )
    return out
