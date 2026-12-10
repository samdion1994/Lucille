"""IMS program specification blocks: PSBGEN source (PCB, SENSEG, SENFLD, VIRFLD, PSBGEN).

``parse_psb(source)`` returns one :class:`ProgramSpecificationBlock` per
``PSBGEN`` statement, with its PCBs (``TYPE=TP`` alternate PCBs, ``TYPE=DB``
and ``TYPE=GSAM`` database PCBs), the segments each PCB is sensitive to
(``SENSEG``), and within them field-level sensitivity (``SENFLD``) and
virtual fields (``VIRFLD``).

Every statement keeps all its keyword operands as written (``keywords``).
Problems inside the member (a SENSEG whose parent is not an earlier SENSEG
of the PCB, a SENFLD outside a SENSEG) are ``warnings``; whether the DBD
agrees is :func:`lucille.defs.link_ims`'s question.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from ._asm import (
    AsmStatement,
    as_int,
    first_name,
    flatten,
    keyword_texts,
    read_statements,
)

#: Statements a PSBGEN member holds that describe nothing to model.
_PSB_NOISE = frozenset({"END", "PRINT", "TITLE", "EJECT", "SPACE", "PUNCH"})


def _yes(text: str | None, default: bool) -> bool:
    """YES / Y -> True, NO / N -> False, anything else (or nothing) -> *default*."""
    word = (text or "").strip().upper()
    if word in ("YES", "Y"):
        return True
    if word in ("NO", "N"):
        return False
    return default


@dataclass
class SensitiveField:
    """``SENFLD NAME=,START=,REPL=``: a field the program sees, and where."""

    name: str
    start: int | None
    replace: bool
    line: int
    keywords: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "start": self.start,
            "replace": self.replace,
            "line": self.line,
            "keywords": self.keywords,
        }


@dataclass
class VirtualField:
    """``VIRFLD NAME=,START=,BYTES=,TYPE=,VALUE=``: a field only the program's view has."""

    name: str
    start: int | None
    bytes: int | None
    type: str | None
    value: str | None
    line: int
    keywords: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "start": self.start,
            "bytes": self.bytes,
            "type": self.type,
            "value": self.value,
            "line": self.line,
            "keywords": self.keywords,
        }


@dataclass
class SensitiveSegment:
    name: str
    parent: str | None
    procopt: str | None
    line: int
    #: SENFLD statements: with any, the program sees only these fields.
    fields: list[SensitiveField] = field(default_factory=list)
    virtual_fields: list[VirtualField] = field(default_factory=list)
    #: ``INDICES=``: secondary index DBDs whose search fields SSAs may name.
    indices: list[str] = field(default_factory=list)
    keywords: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "parent": self.parent,
            "procopt": self.procopt,
            "indices": self.indices,
            "line": self.line,
            "fields": [f.to_dict() for f in self.fields],
            "virtual_fields": [f.to_dict() for f in self.virtual_fields],
            "keywords": self.keywords,
        }


@dataclass
class ProgramCommunicationBlock:
    type: str
    line: int
    label: str | None = None
    dbdname: str | None = None
    procopt: str | None = None
    keylen: int | None = None
    lterm: str | None = None
    #: ``PROCSEQ=``: the secondary-index database the program reads through.
    procseq: str | None = None
    sensitive_segments: list[SensitiveSegment] = field(default_factory=list)
    #: ``LIST=NO`` clears it: IMS leaves the PCB out of the PCB list passed to
    #: the program, which reaches it only by name (AIB ``PCBNAME=``).
    listed: bool = True
    #: ``POS=S|M`` (single or multiple positioning).
    pos: str | None = None
    #: ``PROCSEQD=``: the DEDB secondary index the program reads through.
    procseqd: str | None = None
    keywords: dict[str, str] = field(default_factory=dict)

    def senseg(self, name: str) -> SensitiveSegment | None:
        """The SENSEG called *name* (any case), or None."""
        wanted = name.upper()
        for seg in self.sensitive_segments:
            if seg.name == wanted:
                return seg
        return None

    def to_dict(self) -> dict[str, Any]:
        return {
            "type": self.type,
            "name": self.label,
            "dbdname": self.dbdname,
            "procopt": self.procopt,
            "keylen": self.keylen,
            "lterm": self.lterm,
            "procseq": self.procseq,
            "procseqd": self.procseqd,
            "pos": self.pos,
            "listed": self.listed,
            "line": self.line,
            "sensitive_segments": [s.to_dict() for s in self.sensitive_segments],
            "keywords": self.keywords,
        }


@dataclass
class ProgramSpecificationBlock:
    name: str | None
    line: int
    language: str | None = None
    pcbs: list[ProgramCommunicationBlock] = field(default_factory=list)
    #: ``PSBGEN CMPAT=YES``: the I/O PCB is passed to the program first in
    #: every region type, DL/I batch included.
    cmpat: bool = False
    #: Every PSBGEN keyword as written (``MAXQ``, ``IOASIZE``, ``SSASIZE``,
    #: ``IOEROPN``, ``OLIC``, ``GSROLBOK``, ``LOCKMAX``, ...).
    keywords: dict[str, str] = field(default_factory=dict)

    @property
    def database_names(self) -> list[str]:
        """The DBDs the PCBs name (``DBDNAME=``), sorted, without duplicates."""
        return sorted({p.dbdname for p in self.pcbs if p.dbdname})

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "language": self.language,
            "cmpat": self.cmpat,
            "line": self.line,
            "databases": self.database_names,
            "pcbs": [p.to_dict() for p in self.pcbs],
            "keywords": self.keywords,
        }


@dataclass
class PsbDefinitions:
    psbs: list[ProgramSpecificationBlock] = field(default_factory=list)
    warnings: list[dict[str, Any]] = field(default_factory=list)
    #: Statements not modelled, by name.
    ignored_statements: dict[str, int] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": "PSB",
            "psbs": [p.to_dict() for p in self.psbs],
            "ignored_statements": self.ignored_statements,
            "warnings": self.warnings,
        }


class _PsbBuilder:
    def __init__(self) -> None:
        self.result = PsbDefinitions()
        self.pending: list[ProgramCommunicationBlock] = []
        self.pcb: ProgramCommunicationBlock | None = None
        self.senseg_: SensitiveSegment | None = None

    def warn(self, stmt: AsmStatement, message: str) -> None:
        self.result.warnings.append({"line": stmt.line, "message": message})

    def pcb_statement(self, stmt: AsmStatement) -> None:
        pcb_type = (first_name(stmt.keyword("TYPE")) or "DB").upper()
        name = stmt.text("PCBNAME") or stmt.name
        dbdname = first_name(stmt.keyword("DBDNAME"))
        if dbdname is None and pcb_type in ("DB", "GSAM"):
            # PSBGEN takes the DBD name as NAME= too (older PSBs), or positionally.
            dbdname = first_name(stmt.keyword("NAME")) or (
                first_name(stmt.positional[0]) if stmt.positional else None
            )
            if dbdname is None:
                self.warn(stmt, f"TYPE={pcb_type} PCB without a DBD name")
        lterm = stmt.text("LTERM")
        if lterm is None and pcb_type == "TP":
            # An alternate PCB names its destination with NAME= too (#217).
            lterm = first_name(stmt.keyword("NAME"))
        self.pcb = ProgramCommunicationBlock(
            type=pcb_type,
            line=stmt.line,
            label=name.upper() if name else None,
            dbdname=dbdname,
            procopt=stmt.text("PROCOPT"),
            keylen=as_int(stmt.keyword("KEYLEN")),
            lterm=lterm,
            procseq=first_name(stmt.keyword("PROCSEQ")),
            listed=_yes(stmt.text("LIST"), default=True),
            pos=first_name(stmt.keyword("POS")),
            procseqd=first_name(stmt.keyword("PROCSEQD")),
            keywords=keyword_texts(stmt),
        )
        self.senseg_ = None
        self.pending.append(self.pcb)

    def senseg(self, stmt: AsmStatement) -> None:
        name = first_name(stmt.keyword("NAME"))
        if self.pcb is None or not name:
            # Its SENFLD / VIRFLD statements belong to no segment we know.
            self.senseg_ = None
            message = (
                "SENSEG outside a PCB" if self.pcb is None else "SENSEG without NAME="
            )
            self.warn(stmt, message)
            return
        pcb = self.pcb
        parent = first_name(stmt.keyword("PARENT"))
        parent = None if parent in (None, "0") else parent
        if pcb.type == "TP":
            self.warn(stmt, f"SENSEG {name} under a TYPE=TP PCB")
        if parent is not None and pcb.senseg(parent) is None:
            self.warn(
                stmt,
                f"SENSEG {name}: PARENT={parent} is not an earlier SENSEG of the PCB",
            )
        elif parent is None and pcb.sensitive_segments:
            self.warn(stmt, f"SENSEG {name}: a second root SENSEG in the PCB")
        if pcb.senseg(name) is not None:
            self.warn(stmt, f"SENSEG {name} appears twice in the PCB")
        self.senseg_ = SensitiveSegment(
            name=name,
            parent=parent,
            procopt=stmt.text("PROCOPT") or pcb.procopt,
            line=stmt.line,
            indices=[n.strip().upper() for n in flatten(stmt.keyword("INDICES") or [])],
            keywords=keyword_texts(stmt),
        )
        pcb.sensitive_segments.append(self.senseg_)

    def senfld(self, stmt: AsmStatement) -> None:
        name = first_name(stmt.keyword("NAME"))
        if self.senseg_ is None or not name:
            message = (
                f"{stmt.operation} outside a SENSEG"
                if self.senseg_ is None
                else f"{stmt.operation} without NAME="
            )
            self.warn(stmt, message)
            return
        repl = stmt.text("REPL") or stmt.text("REPLACE")
        self.senseg_.fields.append(
            SensitiveField(
                name=name,
                start=as_int(stmt.keyword("START")),
                replace=_yes(repl, default=True),
                line=stmt.line,
                keywords=keyword_texts(stmt),
            )
        )

    def virfld(self, stmt: AsmStatement) -> None:
        name = first_name(stmt.keyword("NAME"))
        if self.senseg_ is None or not name:
            message = (
                f"{stmt.operation} outside a SENSEG"
                if self.senseg_ is None
                else f"{stmt.operation} without NAME="
            )
            self.warn(stmt, message)
            return
        self.senseg_.virtual_fields.append(
            VirtualField(
                name=name,
                start=as_int(stmt.keyword("START")),
                bytes=as_int(stmt.keyword("BYTES")),
                type=first_name(stmt.keyword("TYPE")),
                value=stmt.text("VALUE"),
                line=stmt.line,
                keywords=keyword_texts(stmt),
            )
        )

    def psbgen(self, stmt: AsmStatement) -> None:
        name = stmt.text("PSBNAME")
        self.result.psbs.append(
            ProgramSpecificationBlock(
                name=name.upper() if name else None,
                line=stmt.line,
                language=stmt.text("LANG"),
                pcbs=self.pending,
                cmpat=_yes(stmt.text("CMPAT"), default=False),
                keywords=keyword_texts(stmt),
            )
        )
        self.pending = []
        self.pcb = None
        self.senseg_ = None

    def finish(self) -> None:
        if self.pending:
            self.result.warnings.append(
                {
                    "line": self.pending[0].line,
                    "message": "PCBs without a PSBGEN statement",
                }
            )
            self.result.psbs.append(
                ProgramSpecificationBlock(
                    name=None, line=self.pending[0].line, pcbs=self.pending
                )
            )


def parse_psb(source: str) -> PsbDefinitions:
    """The PSBs (one per PSBGEN statement) of a PSBGEN member."""
    builder = _PsbBuilder()
    handlers = {
        "PCB": builder.pcb_statement,
        "SENSEG": builder.senseg,
        "SENFLD": builder.senfld,
        "VIRFLD": builder.virfld,
        "PSBGEN": builder.psbgen,
    }
    ignored = builder.result.ignored_statements
    for stmt in read_statements(source):
        handler = handlers.get(stmt.operation)
        if handler is not None:
            handler(stmt)
        elif stmt.operation not in _PSB_NOISE:
            ignored[stmt.operation] = ignored.get(stmt.operation, 0) + 1
    builder.finish()
    return builder.result
