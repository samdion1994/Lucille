"""``EXEC CICS`` rows read from the text of a PL/I or assembler program.

Their parsers do not read EXEC CICS options, so the commands are read from
the statement text, as COBOL's are from its AST (``cobol_screens.py``):

- ``LINK / XCTL / LOAD PROGRAM(p)``: a ``calls`` row (when asked for);
- a file command (``READ``, ``WRITE``, ``STARTBR`` ...) on ``FILE(f)`` /
  ``DATASET(f)``: a ``reads_file`` / ``writes_file`` row on ``cics_file`` *f*;
- ``SEND MAP(m) [MAPSET(s)]`` / ``RECEIVE MAP(m) [MAPSET(s)]``: a
  ``sends_map`` / ``receives_map`` row on mapset *s* (the map's name when
  MAPSET is left out), the map in ``maps``;
- ``RETURN TRANSID(t)`` / ``START TRANSID(t)``: a ``starts_transaction`` row.

A literal option is 0.85 (calls 0.9, files 0.8); a variable is traced
through *values* (``DCL X CHAR(8) INIT('NAME')``, ``X DC CL8'NAME'``) to
0.7 rows marked ``is_dynamic``, or one ``unresolved`` row on it at 0.3.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

from lucille.scan.model import (
    CALLS,
    READS_FILE,
    RECEIVES_MAP,
    SENDS_MAP,
    STARTS_TRANSACTION,
    UNRESOLVED,
    WRITES_FILE,
    Connection,
)

#: A variable name -> the values it can hold (empty when unknown).
Values = Callable[[str], list[str]]

COMMAND = re.compile(r"\bEXEC\s+CICS\s+([A-Z]+)\b", re.IGNORECASE)
_OPTION = r"\b{name}\s*\(\s*([^)]*?)\s*\)"
_CALLS = frozenset({"LINK", "XCTL", "LOAD"})
_READS = frozenset({"READ", "READNEXT", "READPREV", "STARTBR", "RESETBR"})
_WRITES = frozenset({"WRITE", "REWRITE", "DELETE"})
_MAPS = {"SEND": SENDS_MAP, "RECEIVE": RECEIVES_MAP}
_TRANSIDS = frozenset({"RETURN", "START"})


def option(operands: str, name: str) -> tuple[str, bool] | None:
    """``(value, is literal)`` of option *name* in *operands*, or None."""
    found = re.search(_OPTION.format(name=name), operands, re.IGNORECASE)
    if found is None or not found.group(1):
        return None
    raw = found.group(1)
    literal = raw[:1] in ("'", '"')
    clean = raw.strip().strip("'\"").strip().upper()
    return (clean, literal) if clean else None


def _targets(
    value: tuple[str, bool],
    values: Values,
) -> tuple[list[str], bool]:
    """The names *value* stands for, and whether it was a variable."""
    name, literal = value
    if literal:
        return [name], False
    return values(name), True


def _row(
    source: str,
    conn_type: str,
    value: tuple[str, bool],
    kind: str,
    confidence: float,
    line: int,
    base: dict[str, Any],
    values: Values,
) -> list[Connection]:
    names, dynamic = _targets(value, values)
    if not dynamic:
        detail = {**base, "is_dynamic": False}
        return [
            Connection(
                source, "program", conn_type, names[0], kind, confidence, line, detail
            )
        ]
    variable = value[0]
    if not names and conn_type != CALLS:
        return []  # a file, map or transaction held in an unknown variable
    if not names:
        detail = {**base, "is_dynamic": True, "variable_name": variable}
        detail["resolution_status"] = "unresolved_dynamic"
        return [
            Connection(
                source,
                "program",
                conn_type,
                variable,
                "variable",
                0.3,
                line,
                detail,
                resolution=UNRESOLVED,
            )
        ]
    detail = {**base, "is_dynamic": True, "variable_name": variable}
    return [
        Connection(source, "program", conn_type, name, kind, 0.7, line, dict(detail))
        for name in names
    ]


def command_rows(
    verb: str,
    operands: str,
    source: str,
    line: int,
    values: Values,
    *,
    calls: bool = True,
) -> list[Connection]:
    """The rows of one ``EXEC CICS verb operands`` (module doc)."""
    verb = verb.upper()
    base: dict[str, Any] = {"cics_command": verb, "interface": "CICS"}
    if verb in _CALLS:
        named = option(operands, "PROGRAM")
        if not calls or named is None:
            return []
        detail = {**base, "call_type": "EXEC CICS", "dep_type": "program_call"}
        return _row(source, CALLS, named, "program", 0.9, line, detail, values)
    if verb in _READS or verb in _WRITES:
        named = option(operands, "FILE") or option(operands, "DATASET")
        if named is None:
            return []
        kind = READS_FILE if verb in _READS else WRITES_FILE
        detail = {**base, "access_method": "CICS", "system_type": "CICS"}
        rows = _row(source, kind, named, "cics_file", 0.8, line, detail, values)
        for row in rows:
            if row.target_kind == "cics_file":
                row.detail["cics_file"] = row.target_name
        return rows
    if verb in _MAPS:
        mapped = option(operands, "MAP")
        if mapped is None:
            return []
        maps, _ = _targets(mapped, values)
        detail = {**base, "maps": maps or [mapped[0]]}
        target = option(operands, "MAPSET") or mapped
        return _row(source, _MAPS[verb], target, "mapset", 0.85, line, detail, values)
    if verb in _TRANSIDS:
        named = option(operands, "TRANSID")
        if named is None:
            return []
        return _row(
            source, STARTS_TRANSACTION, named, "transaction", 0.85, line, base, values
        )
    return []
