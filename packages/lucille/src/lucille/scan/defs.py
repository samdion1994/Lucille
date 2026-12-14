"""Connections out of definition members: CICS CSD, BMS, DB2 DDL, IMS DBD/PSB.

The LandParty backend derives these links when it is asked (a transaction's
program, a CICS file's dataset, a view's base tables, a PSB's databases);
lucille stores them as rows:

- CSD ``TRANSACTION(t) PROGRAM(p)``: ``executes`` from the transaction to
  the program (0.95); ``FILE(f) DSNAME(d)``: ``depends_on_dataset`` from the
  CICS file to the dataset (0.9);
- DDL ``CREATE VIEW``: ``reads_table`` from the view to each base table;
  ``CREATE ALIAS`` / ``SYNONYM``: ``reads_table`` from the alias to its table
  (0.9);
- PSB: ``accesses_database`` from the PSB to each PCB's DBD (and to its
  ``PROCSEQ=`` / ``PROCSEQD=`` secondary index, ``via`` in the detail) and
  ``uses_ims_segment`` to each sensitive segment (0.9);
- DBD: ``accesses_database`` from the DBD to each other DBD it names: a
  logical DBD's or index pointer segment's ``SOURCE=``, a logical parent,
  an ``LCHILD`` target (0.9, ``relationship`` in the detail);
- IMS system definition (``APPLCTN`` / ``TRANSACT`` macros, file kind
  ``imsgen``): ``executes`` from each transaction code to the program its
  ``APPLCTN`` names (0.95, source kind ``ims_transaction``), and from an
  ``APPLCTN`` with no transaction code to its program (0.9, source kind
  ``ims_application``); ``region`` in the detail is the IMS region type
  ``PGMTYPE`` / ``FPATH`` give (``MPP``, ``IFP``, ``BMP``).

Each member also records what it defines (tables, views, segments, DBDs,
PSBs, CICS files, transactions, mapsets), so the connections that name those
resolve to it. BMS mapsets connect to nothing; they are only defined.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from lucille.defs import api as defs_api
from lucille.scan.cobol_sql import table_name
from lucille.scan.model import (
    ACCESSES_DATABASE,
    DEPENDS_ON_DATASET,
    EXECUTES,
    EXTERNAL,
    READS_TABLE,
    USES_IMS_SEGMENT,
    Connection,
)

#: File kinds of definition members, by ``detect_definition_kind``.
KINDS = {"CSD": "csd", "BMS": "bms", "DDL": "ddl", "DBD": "dbd", "PSB": "psb"}
#: The file kind of an IMS system definition (``APPLCTN`` macros).
IMSGEN = "imsgen"


@dataclass
class DefsExtract:
    """What a definition member defines and connects."""

    kind: str
    name: str
    names: list[str]
    defines: dict[str, list[str]] = field(default_factory=dict)
    connections: list[Connection] = field(default_factory=list)
    warning: str | None = None

    def define(self, kind: str, name: object) -> None:
        clean = str(name or "").strip().upper()
        if clean:
            names = self.defines.setdefault(kind, [])
            if clean not in names:
                names.append(clean)


def detect(text: str) -> str | None:
    """The file kind of a definition member, or None."""
    found = defs_api.detect_definition_kind(text)
    if found:
        return KINDS.get(found)
    return IMSGEN if defs_api.looks_like_ims_system_definition(text) else None


def _csd(report: Any, out: DefsExtract) -> None:
    for res in report.resources:
        kind, name = str(res.type).upper(), str(res.name).upper()
        attributes = res.attributes or {}
        base = {"group": res.group, "definition": "CSD"}
        if kind == "TRANSACTION":
            out.define("transaction", name)
            program = str(attributes.get("PROGRAM") or "").upper()
            if program:
                out.connections.append(
                    Connection(
                        name,
                        "transaction",
                        EXECUTES,
                        program,
                        "program",
                        0.95,
                        res.line,
                        base,
                    )
                )
        elif kind == "FILE":
            out.define("cics_file", name)
            dsn = str(attributes.get("DSNAME") or "").upper()
            if dsn:
                out.connections.append(
                    Connection(
                        name,
                        "cics_file",
                        DEPENDS_ON_DATASET,
                        dsn,
                        "dataset",
                        0.9,
                        res.line,
                        base,
                        resolution=EXTERNAL,
                    )
                )
        elif kind == "MAPSET":
            out.define("mapset", name)


def _ddl(report: Any, out: DefsExtract) -> None:
    for table in report.tables:
        out.define("table", table_name(table.name))
    for view in report.views:
        raw_name = view.get("name")
        if not raw_name:
            continue
        name = table_name(raw_name)
        out.define("view", name)
        for base in view.get("base_tables") or ():
            out.connections.append(
                Connection(
                    name,
                    "view",
                    READS_TABLE,
                    table_name(base),
                    "table",
                    0.9,
                    view.get("line"),
                    {"definition": "DDL", "view": True},
                )
            )
    for alias in report.aliases:
        raw_name = alias.get("name")
        if not raw_name:
            continue
        name = table_name(raw_name)
        out.define("table", name)
        target = table_name(alias.get("target") or "")
        if target:
            out.connections.append(
                Connection(
                    name,
                    "alias",
                    READS_TABLE,
                    target,
                    "table",
                    0.9,
                    alias.get("line"),
                    {"definition": "DDL", "alias_kind": alias.get("kind")},
                )
            )


def _psb_rows(psb: Any, out: DefsExtract) -> None:
    name = str(psb.name).upper()
    for pcb in psb.pcbs:
        dbd = str(pcb.dbdname or "").upper()
        if not dbd:
            continue
        base = {"definition": "PSB", "pcb_type": pcb.type, "procopt": pcb.procopt}
        if pcb.label:
            base["pcb"] = pcb.label
        out.connections.append(
            Connection(name, "psb", ACCESSES_DATABASE, dbd, "dbd", 0.9, pcb.line, base)
        )
        for via in ("procseq", "procseqd"):
            index = str(getattr(pcb, via, None) or "").upper()
            if index:
                detail = {**base, "via": via.upper(), "dbd": dbd}
                out.connections.append(
                    Connection(
                        name,
                        "psb",
                        ACCESSES_DATABASE,
                        index,
                        "dbd",
                        0.9,
                        pcb.line,
                        detail,
                    )
                )
        for seg in pcb.sensitive_segments:
            detail = {**base, "dbd": dbd, "procopt": seg.procopt or pcb.procopt}
            if seg.parent:
                detail["parent"] = seg.parent
            out.connections.append(
                Connection(
                    name,
                    "psb",
                    USES_IMS_SEGMENT,
                    str(seg.name).upper(),
                    "ims_segment",
                    0.9,
                    seg.line,
                    detail,
                )
            )


def _psb(report: Any, out: DefsExtract) -> None:
    for psb in report.psbs:
        if psb.name:
            out.define("psb", psb.name)
            if psb.name.upper() not in out.names:
                out.names.insert(0, psb.name.upper())
            _psb_rows(psb, out)


def _dbd(report: Any, out: DefsExtract) -> None:
    for db in report.databases:
        if db.name:
            out.define("dbd", db.name)
            if db.name.upper() not in out.names:
                out.names.insert(0, db.name.upper())
        for seg in db.segments:
            out.define("ims_segment", seg.name)
        _dbd_rows(db, out)


def _dbd_references(seg: Any) -> list[tuple[str, str, int]]:
    """``(relationship, dbd, line)`` for each other DBD *seg* names."""
    refs = [("source", str(s.get("database") or ""), seg.line) for s in seg.sources]
    if seg.logical_parent:
        lp_db = str(seg.logical_parent.get("database") or "")
        refs.append(("logical_parent", lp_db, seg.line))
    refs.extend(
        ("lchild", str(lc.get("database") or ""), lc.get("line") or seg.line)
        for lc in seg.lchildren
    )
    return refs


def _dbd_rows(db: Any, out: DefsExtract) -> None:
    name = str(db.name or "").upper()
    if not name:
        return
    seen: set[tuple[str, str]] = set()
    for seg in db.segments:
        for relationship, target, line in _dbd_references(seg):
            target = target.upper()
            if not target or target == name or (relationship, target) in seen:
                continue
            seen.add((relationship, target))
            detail = {
                "definition": "DBD",
                "relationship": relationship,
                "segment": seg.name,
                "access": db.organization,
            }
            out.connections.append(
                Connection(
                    name, "dbd", ACCESSES_DATABASE, target, "dbd", 0.9, line, detail
                )
            )


def _bms(report: Any, out: DefsExtract) -> None:
    for mapset in report.mapsets:
        out.define("mapset", mapset.name)
        for bms_map in mapset.maps:
            out.define("map", bms_map.name)


def _imsgen(report: Any, out: DefsExtract) -> None:
    for app in report:
        base = {"definition": "IMSGEN", "region": app.region}
        out.define("ims_application", app.program)
        for code in app.transactions:
            out.define("ims_transaction", code)
            out.connections.append(
                Connection(
                    code,
                    "ims_transaction",
                    EXECUTES,
                    app.program,
                    "program",
                    0.95,
                    app.line,
                    dict(base),
                )
            )
        if not app.transactions:
            out.connections.append(
                Connection(
                    app.program,
                    "ims_application",
                    EXECUTES,
                    app.program,
                    "program",
                    0.9,
                    app.line,
                    dict(base),
                )
            )


_READERS: dict[str, tuple[Any, Any]] = {
    "csd": (defs_api.parse_csd, _csd),
    "ddl": (defs_api.parse_ddl, _ddl),
    "psb": (defs_api.parse_psb, _psb),
    "dbd": (defs_api.parse_dbd, _dbd),
    "bms": (defs_api.parse_bms, _bms),
    IMSGEN: (defs_api.parse_ims_applications, _imsgen),
}


def extract_definitions(text: str, kind: str, stem: str) -> DefsExtract:
    """Parse the *kind* member in *text* (``csd``, ``ddl``, ``psb``, ``dbd``,
    ``bms``, ``imsgen``) and list what it defines and connects."""
    out = DefsExtract(kind, stem, [stem])
    parse, read = _READERS[kind]
    report = parse(text)
    read(report, out)
    out.name = out.names[0]
    warnings = list(getattr(report, "warnings", None) or ())
    if warnings:
        out.warning = str(warnings[0])[:1000]
    return out
