"""File, CICS file-control, IMS and MQ connections out of a COBOL program.

As the LandParty backend's COBOL adapter derives them:

- each SELECT is one ``reads_file`` or ``writes_file`` row (0.85) per access,
  from the modes the program OPENs it in (a SORT or MERGE USING file is read,
  a GIVING file written; INPUT and OUTPUT together, or I-O, are both). The
  target is the SELECT's file name; ``ddname`` is its ASSIGN name without the
  device prefix, which the COBOL-to-dataset pass joins to JCL;
- a SORT or MERGE is a ``sorts_file`` row for its sort file (lucille only);
- EXEC CICS READ / STARTBR / READNEXT / READPREV / RESETBR read a CICS file,
  WRITE / REWRITE / DELETE write one (0.8; one row per file and direction,
  whose ``lines`` detail lists every statement's line when there are several);
- each segment a DL/I call names is a ``uses_ims_segment`` row (0.8);
- a CALL to an MQ verb carries the MQ details on its ``calls`` row.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Hashable, Iterable, Mapping
from typing import Any

from lucille.cobol import api as cobol_api
from lucille.cobol import ast as cobol_ast
from lucille.scan.model import (
    CALLS,
    FILE_IO_MANIFEST,
    INTERNAL,
    READS_FILE,
    SORTS_FILE,
    UNRESOLVED,
    USES_IMS_SEGMENT,
    WRITES_FILE,
    Connection,
)

#: A data item's owner: (unit name, line) for a node.
UnitAt = Callable[[Any], tuple[str, int | None]]
#: Resolves a data item in a unit: (values, incomplete).
Resolver = Callable[[str, str], tuple[list[str], bool]]

CICS_READS = frozenset({"READ", "STARTBR", "READNEXT", "READPREV", "RESETBR"})
CICS_WRITES = frozenset({"WRITE", "REWRITE", "DELETE"})
_MQ_CATEGORIES = {
    "MQCONN": "connection",
    "MQCONNX": "connection",
    "MQDISC": "connection",
    "MQOPEN": "object",
    "MQCLOSE": "object",
    "MQPUT": "message",
    "MQPUT1": "message",
    "MQGET": "message",
    "MQINQ": "inquiry",
    "MQSET": "inquiry",
    "MQBEGIN": "transaction",
    "MQCMIT": "transaction",
    "MQBACK": "transaction",
    "MQSUB": "publish_subscribe",
    "MQSUBRQ": "publish_subscribe",
    "MQCB": "callback",
    "MQCTL": "callback",
    "MQSTAT": "inquiry",
}
#: DL/I function codes by the backend's categories.
_DLI_CATEGORIES = {
    "GU": "read",
    "GHU": "read",
    "GN": "read",
    "GHN": "read",
    "GNP": "read",
    "GHNP": "read",
    "ISRT": "write",
    "REPL": "update",
    "DLET": "delete",
}
#: Device / organization prefixes of an ASSIGN name (``UT-S-INDD``).
_DEVICE_PARTS = frozenset(
    {"UT", "UR", "DA", "S", "AS", "DISK", "TAPE", "SYSDA", "VIO", "VS", "GS"}
    | {"SD", "SQ", "I", "R", "D", "W"}
)


def _name(value: object) -> str:
    return str(value or "").strip().strip("'\"").strip().upper()


def ddname(assign: object) -> str:
    """The DD name an ASSIGN clause names: the last blank-separated word,
    without the device prefixes of ``UT-S-INDD`` or ``S-INDD``."""
    words = _name(assign).rstrip(".").split()
    if not words:
        return ""
    parts = words[-1].split("-")
    while len(parts) > 1 and parts[0] in _DEVICE_PARTS:
        parts = parts[1:]
    return "-".join(parts)


class _FileUses:
    """The SELECTs of a program and the modes each is opened in: an OPEN's
    own mode, INPUT for a SORT/MERGE ``USING`` file, OUTPUT for ``GIVING``."""

    def __init__(self, nodes: list[Any]) -> None:
        self.selects: dict[str, Any] = {}
        self.modes: dict[str, list[str]] = {}
        self.sorts: list[Any] = []
        for node in nodes:
            if isinstance(node, cobol_ast.SelectStatement):
                self.selects.setdefault(_name(node.file_name), node)
            elif isinstance(node, (cobol_ast.SortStatement, cobol_ast.MergeStatement)):
                self.sorts.append(node)
        for fact in cobol_api.file_io_facts(nodes):
            if fact.verb == "OPEN" and fact.mode:
                self.mode(fact.file, fact.mode)
            elif fact.role:
                self.mode(fact.file, "INPUT" if fact.role == "using" else "OUTPUT")

    def mode(self, name: str, mode: str) -> None:
        if name:
            modes = self.modes.setdefault(name, [])
            if mode not in modes:
                modes.append(mode)


def _directions(modes: list[str]) -> list[str]:
    reads = any(m in ("INPUT", "I-O") for m in modes)
    writes = any(m in ("OUTPUT", "EXTEND", "I-O") for m in modes)
    if not (reads or writes):
        return [READS_FILE]
    return [k for k, on in ((READS_FILE, reads), (WRITES_FILE, writes)) if on]


def _select_rows(uses: _FileUses, unit_at: UnitAt) -> list[Connection]:
    rows = []
    for name, node in uses.selects.items():
        source, line = unit_at(node)
        assign = getattr(node, "assign_external_name", None) or node.assign_to
        modes = uses.modes.get(name, [])
        detail = {
            "operations": modes,
            "cobol_file_name": name,
            "assign_target": _name(assign),
            "ddname": ddname(assign),
            "optional": bool(getattr(node, "is_optional", False)),
        }
        if getattr(node, "assign_using", None):
            # the DD name is the run-time value of this data item
            detail["assign_using"] = True
        for kind in _directions(modes):
            rows.append(
                Connection(
                    source,
                    "program",
                    kind,
                    name,
                    "file",
                    0.85,
                    line,
                    dict(detail),
                    resolution=INTERNAL,
                )
            )
    return rows


def _sort_rows(uses: _FileUses, unit_at: UnitAt) -> list[Connection]:
    rows = []
    for node in uses.sorts:
        source, line = unit_at(node)
        detail = {
            "statement": "MERGE"
            if isinstance(node, cobol_ast.MergeStatement)
            else "SORT",
            "using_files": [_name(f) for f in node.using_files or ()],
            "giving_files": [_name(f) for f in node.giving_files or ()],
        }
        rows.append(
            Connection(
                source,
                "program",
                SORTS_FILE,
                _name(node.file_name),
                "file",
                0.85,
                line,
                detail,
                resolution=INTERNAL,
            )
        )
    return rows


def file_connections(statements: Iterable[Any], unit_at: UnitAt) -> list[Connection]:
    """``reads_file`` / ``writes_file`` per SELECT, ``sorts_file`` per SORT."""
    uses = _FileUses(list(statements))
    return _select_rows(uses, unit_at) + _sort_rows(uses, unit_at)


#: The file verbs a manifest lists.
_MANIFEST_VERBS = frozenset(
    {"OPEN", "CLOSE", "READ", "WRITE", "REWRITE", "DELETE", "START"}
)


def _definition(name: str, node: Any) -> dict[str, Any]:
    assign = getattr(node, "assign_external_name", None) or node.assign_to
    return {
        "logic_name": name,
        "physical_name": _name(assign),
        "assignment_type": node.assign_device_type,
        "organization": node.organization,
        "access_mode": node.access_mode,
        "ddname": ddname(assign),
        "optional": bool(getattr(node, "is_optional", False)),
    }


def _keys(node: Any) -> dict[str, Any]:
    return {
        "record_key": node.record_key,
        "alternate_keys": [dict(k) for k in node.alternate_keys or ()],
        "relative_key": node.relative_key,
        "file_status": node.file_status,
    }


def _operations(
    statements: Iterable[Any], unit_at: UnitAt, record_files: Mapping[str, str]
) -> list[dict[str, Any]]:
    """Each file I/O verb with its unit and file; a WRITE or REWRITE's file
    is the FD owning its record."""
    ops: list[dict[str, Any]] = []
    for fact in cobol_api.file_io_facts(statements, record_files):
        if fact.verb not in _MANIFEST_VERBS:
            continue
        unit, line = unit_at(fact.node)
        op: dict[str, Any] = {
            "unit": unit,
            "file": fact.file,
            "verb": fact.verb,
            "line_number": line,
        }
        if fact.mode:
            op["mode"] = fact.mode
        if fact.record:
            op["record_name"] = fact.record
        ops.append(op)
    return ops


def file_io_manifests(
    statements: Iterable[Any],
    unit_at: UnitAt,
    record_files: Mapping[str, str] | None = None,
) -> list[Connection]:
    """The backend's ``file_io_manifest`` (``RelationshipService.
    create_file_io_manifest``): one row per program unit with a SELECT,
    holding every file's definition, keys and I/O operations. *record_files*
    maps FILE SECTION records to their FD, for WRITE and REWRITE; an
    operation whose file is not a SELECT of the unit is listed under
    ``record_operations``."""
    nodes = list(statements)
    selects: dict[str, dict[str, Any]] = {}
    first_line: dict[str, int | None] = {}
    for node in nodes:
        if isinstance(node, cobol_ast.SelectStatement):
            unit, line = unit_at(node)
            name = _name(node.file_name)
            files = selects.setdefault(unit, {})
            first_line.setdefault(unit, line)
            files.setdefault(
                name,
                {
                    "definition": _definition(name, node),
                    "keys": _keys(node),
                    "operations": [],
                },
            )
    records: dict[str, list[dict[str, Any]]] = {}
    for op in _operations(nodes, unit_at, record_files or {}):
        unit, file_name = op.pop("unit"), op.pop("file")
        files = selects.get(unit, {})
        if file_name in files:
            files[file_name]["operations"].append(op)
        elif unit in selects:
            records.setdefault(unit, []).append(op)
    rows = []
    for unit, files in selects.items():
        detail: dict[str, Any] = {
            "manifest_version": "1.0",
            "meta": {"parser": "lucille.scan"},
            "files": files,
            "file_count": len(files),
            "file_names": list(files),
        }
        if records.get(unit):
            detail["record_operations"] = records[unit]
        rows.append(
            Connection(
                unit,
                "program",
                FILE_IO_MANIFEST,
                unit,
                "manifest",
                1.0,
                first_line[unit],
                detail,
                resolution=INTERNAL,
            )
        )
    return rows


def _cics_file_rows(
    fact: cobol_api.CicsFileFact, unit_at: UnitAt, resolve: Resolver
) -> list[Connection]:
    command = fact.command
    kind = READS_FILE if command in CICS_READS else None
    kind = WRITES_FILE if command in CICS_WRITES else kind
    if kind is None or not fact.value:
        return []
    source, line = unit_at(fact.node)
    base = {
        "cics_command": command,
        "access_method": "CICS",
        "system_type": "CICS",
        "interface": "CICS",
        **_cics_operands(fact.node),
    }
    if fact.literal:
        name = fact.file
        detail = {**base, "cics_file": name, "is_dynamic": False}
        return [
            Connection(source, "program", kind, name, "cics_file", 0.8, line, detail)
        ]
    variable = _name(fact.value)
    values, incomplete = resolve(source, variable)
    if not values:
        detail = {
            **base,
            "is_dynamic": True,
            "is_unresolved_dynamic": True,
            "resolution_status": "unresolved_dynamic",
            "variable_name": variable,
        }
        return [
            Connection(
                source,
                "program",
                kind,
                variable,
                "variable",
                0.3,
                line,
                detail,
                resolution=UNRESOLVED,
            )
        ]
    return [
        Connection(
            source,
            "program",
            kind,
            v,
            "cics_file",
            0.7,
            line,
            {
                **base,
                "cics_file": v,
                "is_dynamic": True,
                "variable_name": variable,
                "possible_values_incomplete": incomplete,
            },
        )
        for v in values
    ]


#: The options of a CICS file command naming the data item that holds the
#: record (``INTO`` / ``FROM``) and the one that holds its key (``RIDFLD``),
#: under the detail key each is listed in.
_CICS_OPERANDS = {"INTO": "records", "FROM": "records", "RIDFLD": "keys"}


def _cics_operands(node: Any) -> dict[str, list[str]]:
    """The data items an EXEC CICS file command reads its record into (or
    writes it from) and holds its key in: ``records`` and ``keys``, as the
    program spells them (``lu testdata`` links keys across files with them)."""
    options = getattr(node, "options", None) or {}
    out: dict[str, list[str]] = {}
    for option, listed in _CICS_OPERANDS.items():
        value = _name(options.get(option))
        if value and value not in out.get(listed, []):
            out.setdefault(listed, []).append(value)
    return out


def cics_file_connections(
    statements: Iterable[Any], unit_at: UnitAt, resolve: Resolver
) -> list[Connection]:
    """One row per program unit, CICS file and direction, at the first line;
    its ``lines`` detail lists the line of every statement it stands for,
    and its ``records`` / ``keys`` every statement's (``_cics_operands``)."""
    rows = [
        row
        for fact in cobol_api.cics_file_facts(statements)
        for row in _cics_file_rows(fact, unit_at, resolve)
    ]
    return merge_lines(
        rows,
        lambda row: (row.source_name, row.type, row.target_kind, row.target_name),
        lists=("records", "keys"),
    )


def _merge_lists(first: Connection, row: Connection, lists: Iterable[str]) -> None:
    """Add *row*'s values of the *lists* detail keys to *first*'s, once each."""
    for name in lists:
        added = [
            v for v in row.detail.get(name, ()) if v not in first.detail.get(name, ())
        ]
        if added:
            first.detail = {**first.detail, name: [*first.detail.get(name, ()), *added]}


def merge_lines(
    rows: Iterable[Connection],
    key: Callable[[Connection], Hashable],
    lists: Iterable[str] = (),
) -> list[Connection]:
    """The first row per *key*; when a key repeats, the kept row's ``lines``
    detail lists every row's line (in source order, once each), and each
    detail key named in *lists* every row's values."""
    kept: dict[Hashable, Connection] = {}
    for row in rows:
        first = kept.setdefault(key(row), row)
        if first is not row:
            _merge_lists(first, row, lists)
        if first is row or row.line is None:
            continue
        if "lines" not in first.detail:
            start = [first.line] if first.line is not None else []
            first.detail = {**first.detail, "lines": start}
        lines = first.detail["lines"]
        if row.line not in lines:
            lines.append(row.line)
    return list(kept.values())


def _dli_category(code: str) -> str | None:
    """The category of a function code (or of the codes a variable can hold,
    ``GU/GN``): ``mixed`` when they differ."""
    if not code:
        return None
    found = {_DLI_CATEGORIES.get(part, "unknown") for part in code.split("/")}
    return found.pop() if len(found) == 1 else "mixed"


def ims_connections(calls: Iterable[Any], unit_at: UnitAt) -> list[Connection]:
    """``uses_ims_segment`` per segment each DL/I call names."""
    rows = []
    for call in calls:
        source, line = unit_at(call)
        code = _name(getattr(call, "function_code", None))
        detail = {
            "dli_function_code": code or None,
            "dli_function_category": _dli_category(code),
            "via_routine": getattr(call, "interface", None),
            "pcb_name": getattr(call, "pcb_name", None),
        }
        if not code and getattr(call, "function_code_var", None):
            detail["function_code_var"] = call.function_code_var
        for segment in getattr(call, "segment_names", None) or ():
            name = _name(segment)
            if name and re.fullmatch(r"[A-Z0-9@#$_-]{1,8}", name):
                rows.append(
                    Connection(
                        source,
                        "program",
                        USES_IMS_SEGMENT,
                        name,
                        "ims_segment",
                        0.8,
                        line,
                        dict(detail),
                    )
                )
    return rows


def add_mq_detail(rows: Iterable[Connection]) -> None:
    """Mark the ``calls`` rows to MQ verbs as MQ interface calls."""
    for row in rows:
        if row.type == CALLS and row.target_name in _MQ_CATEGORIES:
            row.detail.update(
                mq_api=row.target_name,
                operation_category=_MQ_CATEGORIES[row.target_name],
                is_system_interface=True,
                system_type="MQ",
                dep_type="mq",
                interface="MQ",
            )
