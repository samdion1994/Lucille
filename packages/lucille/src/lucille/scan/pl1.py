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
from lucille.scan import cics_text, ims_args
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
    WRITES_FILE,
    Connection,
)
from lucille.scan.systems import PRECOMPILER_COPYBOOKS, STANDARD_ENTRIES, SYSTEM_CALLS

_EXEC_SQL = re.compile(r"\bEXEC\s+SQL\b", re.IGNORECASE)
_DLI_ROUTINES = frozenset({"PLITDLI", "CBLTDLI", "AIBTDLI", "CEETDLI"})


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


def _argument_values(call: Any, initial: dict[str, list[str]]) -> list[str | None]:
    """Each argument's value: a literal's text, the one INIT/VALUE of the
    variable it names, else None."""
    arguments = list(getattr(call, "arguments", None) or ())
    literal = list(getattr(call, "literal_arguments", None) or ())
    values: list[str | None] = []
    for index, value in enumerate(arguments):
        if index < len(literal) and literal[index]:
            values.append(str(value or "").strip().strip("'\""))
            continue
        known = initial.get(_upper(value), [])
        one = known[0] if len(set(known)) == 1 else None
        values.append(None if one == _OVERWRITTEN else one)
    return values


def _call_rows(
    call: Any,
    source: str,
    call_type: str,
    initial: dict[str, list[str]] | None = None,
) -> list[Connection]:
    line = _line(call)
    target = _upper(getattr(call, "external_name", None) or call.target)
    detail: dict[str, Any] = {"call_type": call_type, "dep_type": "program_call"}
    via = _upper(getattr(call, "entry_variable", None))
    if via and target != via and not getattr(call, "is_entry_variable", False):
        # ``EV = SUBA; CALL EV;``: the parser traced the entry variable to
        # the static entry assigned to it, a program like any CALL's.
        detail.update(is_dynamic=True, variable_name=via, resolved_from=via)
        return [
            Connection(source, "program", CALLS, target, "program", 0.7, line, detail)
        ]
    traced = [v for v in (initial or {}).get(target, []) if v != _OVERWRITTEN]
    if traced and getattr(call, "is_dynamic", False) and not via:
        # ``DCL NEXTP CHAR(8) VALUE('ONLSUB')`` / ``PGM2 = 'ONLSUB2';``
        detail.update(is_dynamic=True, variable_name=target)
        detail["is_multi_target"] = len(traced) > 1
        return [
            Connection(source, "program", CALLS, value, "program", 0.7, line, detail)
            for value in traced
        ]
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
        values = _argument_values(call, initial or {})
        rows.extend(ims_args.segment_rows(source, target, values, line))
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
_ITEM_INIT = re.compile(
    r"\b(?:INIT(?:IAL)?|VALUE)\s*\(\s*'([^']*)'\s*\)", re.IGNORECASE
)
#: A value no literal gives: a variable assigned it has no one known value.
_OVERWRITTEN = "\x00"
_ASSIGN_ANY = re.compile(
    r"(?:^|;)\s*(?:[A-Z@#$_][A-Z0-9@#$_]*\s*:\s*)*([A-Z@#$_][A-Z0-9@#$_]*)"
    r"\s*=\s*([^;=][^;]*)(?=;)",
    re.IGNORECASE,
)
#: ``NAME = 'text';``: an assignment of a literal (a CICS PROGRAM name).
_ASSIGN_LITERAL = re.compile(
    r"(?:^|;)\s*(?:[A-Z@#$_][A-Z0-9@#$_]*\s*:\s*)*([A-Z@#$_][A-Z0-9@#$_]*)"
    r"\s*=\s*'([^']*)'\s*(?=;)",
    re.IGNORECASE,
)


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
    for assign in _ASSIGN_LITERAL.finditer(code):
        value = assign.group(2).strip().upper()
        values = found.setdefault(assign.group(1).upper(), [])
        if value and value not in values:
            values.append(value)
    for assign in _ASSIGN_ANY.finditer(code):
        if not assign.group(2).lstrip().startswith("'"):
            # `FC = NEXTFC;`: the value is no longer known from the source
            found.setdefault(assign.group(1).upper(), []).append(_OVERWRITTEN)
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
                lambda name: [v for v in initial.get(name, []) if v != _OVERWRITTEN],
            )
        )
    return rows


_OPEN_STATEMENT = re.compile(r"\bOPEN\b([^;]*)", re.IGNORECASE)
_GROUP_FILE = re.compile(r"\bFILE\s*\(\s*([A-Z@#$_][A-Z0-9@#$_]*)\s*\)", re.I)
_GROUP_TITLE = re.compile(r"\bTITLE\s*\(\s*'([^']*)'\s*\)", re.IGNORECASE)


def _top_level_groups(text: str) -> list[str]:
    """*text* split at the commas outside parentheses: one OPEN statement's
    ``FILE(A) INPUT, FILE(B) OUTPUT TITLE('BDD')`` file groups."""
    groups, depth, start = [], 0, 0
    for index, char in enumerate(text):
        if char == "(":
            depth += 1
        elif char == ")":
            depth = max(depth - 1, 0)
        elif char == "," and depth == 0:
            groups.append(text[start:index])
            start = index + 1
    groups.append(text[start:])
    return groups


def _titles(code: str) -> dict[str, str]:
    """File name -> the DD an ``OPEN FILE(f) TITLE('dd')`` names; each file
    of a multi-file OPEN keeps its own TITLE."""
    found: dict[str, str] = {}
    for statement in _OPEN_STATEMENT.finditer(code):
        for group in _top_level_groups(statement.group(1)):
            name, title = _GROUP_FILE.search(group), _GROUP_TITLE.search(group)
            if name and title and title.group(1).strip():
                found[name.group(1).upper()] = title.group(1).strip().upper()[:8]
    return found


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


def _ast_rows(
    ast: Any, name: str, names: list[str], initial: dict[str, list[str]] | None = None
) -> list[Connection]:
    rows: list[Connection] = []
    seen: set[tuple[str, int | None]] = set()
    for call in getattr(ast, "calls", None) or ():
        if not getattr(call, "is_builtin", False) and call.target:
            for row in _call_rows(call, name, "CALL", initial):
                # ENTRY EXTERNAL('x'): the parser gives the local and the
                # external name; both map to x, one row is kept.
                key = (row.type + ":" + row.target_name, row.line)
                if row.type == CALLS and key in seen:
                    continue
                seen.add(key)
                rows.append(row)
    for fetch in getattr(ast, "fetches", None) or ():
        if fetch.target:
            for row in _call_rows(fetch, name, "FETCH"):
                # ``FETCH x TITLE('mod')`` gave the same row twice.
                key = ("FETCH:" + row.target_name, row.line)
                if key not in seen:
                    seen.add(key)
                    rows.append(row)
    resolved = {
        (str(r.detail.get("resolved_from")), r.line)
        for r in rows
        if r.detail.get("resolved_from")
    }
    # The entry variable traced to its static entry needs no unresolved row.
    rows = [
        r
        for r in rows
        if not (
            r.resolution == UNRESOLVED
            and (str(r.detail.get("variable_name")), r.line) in resolved
        )
    ]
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
_EXPORTS = re.compile(r"\bEXPORTS\s*\(", re.IGNORECASE)
_LABELS = re.compile(r"^\s*(?:[A-Z@#$_][A-Z0-9@#$_]*\s*:\s*)+", re.IGNORECASE)
_OPENS_GROUP = re.compile(r"\b(?:DO|BEGIN|SELECT)\b", re.IGNORECASE)
_PROC_STATEMENT = re.compile(r"^\s*PROC(?:EDURE)?\b", re.IGNORECASE)


def _balanced(text: str, start: int) -> str:
    """The text inside the parenthesis opening at *start* - 1."""
    depth = 1
    for index in range(start, len(text)):
        if text[index] == "(":
            depth += 1
        elif text[index] == ")":
            depth -= 1
            if depth == 0:
                return text[start:index]
    return text[start:]


def _top_level_procedures(code: str) -> list[str]:
    """The procedures directly inside the PACKAGE (nested ones are internal:
    the package never exports them)."""
    names: list[str] = []
    depth = 0
    for statement in code.split(";"):
        labels = _LABELS.match(statement)
        body = statement[labels.end() :] if labels else statement
        word = body.split(None, 1)[0].upper() if body.split() else ""
        if word == "END":
            depth = max(depth - 1, 0)
        elif word == "PACKAGE":
            depth = 0
        elif _PROC_STATEMENT.match(body):
            if depth == 0 and labels:
                names.append(_upper(labels.group(0).split(":")[-2]))
            depth += 1
        elif _OPENS_GROUP.search(body) and word not in (
            "CALL",
            "DCL",
            "DECLARE",
            "EXEC",
        ):
            depth += 1
    return [n for n in names if n]


def _package_exports(code: str, ast: Any) -> list[str]:
    """The procedures a ``PACKAGE`` exports: those its EXPORTS lists (each
    by its own name; ``EXT('x')`` is the external name), or every top-level
    procedure for ``EXPORTS(*)`` or none (the default exports all)."""
    # a commented-out PACKAGE statement exports nothing
    blanked = _blank(code, strings=False)
    match = _PACKAGE.search(blanked)
    if match is None:
        return []
    exports = _EXPORTS.search(match.group(2))
    if exports is not None:
        listed = _balanced(match.group(2), exports.end())
        if listed.strip() != "*":
            return [
                _upper(group.split("(")[0].split()[0])
                for group in _top_level_groups(listed)
                if group.split("(")[0].split()
            ]
    # strings blanked too: a quoted 'DO' or 'END' opens and closes nothing
    body = _blank(code, strings=True)[match.end() :]
    names = _top_level_procedures(body)
    if names:
        return names
    procedures = [
        _upper(getattr(p, "name", "")) for p in getattr(ast, "procedures", None) or ()
    ]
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
        code = pl1_api.apply_preprocessor(pl1_api.apply_margins(text, "auto"))
        initial = _initial_values(_blank(code, strings=False))
        out.connections.extend(_ast_rows(ast, name, out.names, initial))
    code = pl1_api.apply_preprocessor(pl1_api.apply_margins(text, "auto"))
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
