"""The screens and transactions of a CICS program, as connection rows.

- ``EXEC CICS SEND MAP(m) MAPSET(s)`` / ``RECEIVE MAP(m) MAPSET(s)``: a
  ``sends_map`` / ``receives_map`` row from the program unit to mapset *s*
  (``mapset``; MAPSET left out names the mapset after the map, as CICS
  does), the maps in ``maps``. ``SEND TEXT``, ``SEND CONTROL`` and a
  ``RECEIVE`` with no MAP name no map and make no row.
- ``EXEC CICS RETURN TRANSID(t)`` / ``START TRANSID(t)``: a
  ``starts_transaction`` row to transaction *t* (``transaction``).

A literal option is 0.85; a data name is traced to the values it can hold
(``VALUE`` clauses, MOVEs), each a row at 0.7 with ``is_dynamic``,
``variable_name`` and ``possible_values_incomplete``; a data name nothing
answers to is one ``unresolved`` row at 0.3 on the ``variable``. One row
per unit, type, command and target; ``lines`` lists every statement's line.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from lucille.scan.cobol_data import merge_lines
from lucille.scan.model import (
    RECEIVES_MAP,
    SENDS_MAP,
    STARTS_TRANSACTION,
    UNRESOLVED,
    Connection,
)

#: ``(unit name, data name) -> (values, incomplete)``.
Resolver = Callable[[str, str], tuple[list[str], bool]]
#: ``node -> (unit name, line)``.
UnitAt = Callable[[Any], tuple[str, int | None]]

_MAP_COMMANDS = {"SEND": SENDS_MAP, "RECEIVE": RECEIVES_MAP}
_TRANSID_COMMANDS = frozenset({"RETURN", "START"})


def _clean(value: object) -> str:
    return str(value or "").strip().strip("'\"").strip().upper()


def _values(
    node: Any, option: str, unit: str, resolve: Resolver
) -> tuple[list[str], bool, bool]:
    """The names *option* can hold: ``(names, dynamic, incomplete)``. A
    literal is one name; a data name its traced values."""
    written = _clean(node.options.get(option))
    if not written:
        return [], False, False
    if option in (getattr(node, "literal_options", None) or ()):
        return [written], False, False
    values, incomplete = resolve(unit, written)
    return values, True, incomplete


def _rows(
    node: Any,
    kind: str,
    option: str,
    unit_at: UnitAt,
    resolve: Resolver,
    extra: dict[str, Any],
) -> list[Connection]:
    command = str(node.cics_command).upper()
    conn_type = _MAP_COMMANDS.get(command, STARTS_TRANSACTION)
    unit, line = unit_at(node)
    base = {"cics_command": command, "interface": "CICS", **extra}
    names, dynamic, incomplete = _values(node, option, unit, resolve)
    if not dynamic:
        if not names:
            return []
        detail = {**base, "is_dynamic": False}
        return [
            Connection(unit, "program", conn_type, names[0], kind, 0.85, line, detail)
        ]
    variable = _clean(node.options.get(option))
    if not variable:
        return []
    if not names:
        detail = {**base, "is_dynamic": True, "variable_name": variable}
        return [
            Connection(
                unit,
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
    detail = {
        **base,
        "is_dynamic": True,
        "variable_name": variable,
        "possible_values_incomplete": incomplete,
    }
    return [
        Connection(unit, "program", conn_type, name, kind, 0.7, line, dict(detail))
        for name in names
    ]


def _map_rows(node: Any, unit_at: UnitAt, resolve: Resolver) -> list[Connection]:
    options = node.options
    if not options.get("MAP"):
        return []
    unit, _ = unit_at(node)
    maps, _dynamic, _incomplete = _values(node, "MAP", unit, resolve)
    extra = {"maps": maps or [_clean(options["MAP"])]}
    option = "MAPSET" if options.get("MAPSET") else "MAP"
    return _rows(node, "mapset", option, unit_at, resolve, extra)


def screen_connections(
    nodes: list[Any], unit_at: UnitAt, resolve: Resolver
) -> list[Connection]:
    """The ``sends_map``, ``receives_map`` and ``starts_transaction`` rows of
    the ``ExecCicsStatement`` *nodes*."""
    rows: list[Connection] = []
    for node in nodes:
        command = str(getattr(node, "cics_command", "") or "").upper()
        if not isinstance(getattr(node, "options", None), dict):
            continue
        if command in _MAP_COMMANDS:
            rows.extend(_map_rows(node, unit_at, resolve))
        elif command in _TRANSID_COMMANDS and node.options.get("TRANSID"):
            rows.extend(_rows(node, "transaction", "TRANSID", unit_at, resolve, {}))
    return merge_lines(
        rows,
        lambda row: (
            row.source_name,
            row.type,
            str(row.detail.get("cics_command")),
            row.target_kind,
            row.target_name,
        ),
        lists=("maps",),
    )
