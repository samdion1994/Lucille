"""IMS database descriptions: DBDGEN source (DBD, DATASET, AREA, SEGM, FIELD, LCHILD, XDFLD).

``parse_dbd(source)`` returns one :class:`ImsDatabase` per ``DBD`` statement:
physical databases (HDAM, HIDAM, HISAM, PHDAM, PHIDAM, DEDB, MSDB, GSAM, ...),
logical databases (``ACCESS=LOGICAL``, segments built from ``SOURCE=``) and
secondary indexes (``ACCESS=INDEX`` / ``PSINDEX``, an ``LCHILD ... INDEX=``
pointing at the indexed segment's ``XDFLD``).

Every statement keeps all its keyword operands as written (``keywords``), so
an operand no field models is still in the report; the fields below are the
ones other code reads. Problems inside one member (a parent never defined, a
segment defined twice, two sequence fields) are ``warnings``; problems across
members (a SOURCE= naming a DBD that is not there) are
:func:`lucille.defs.link_ims`'s.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from ._asm import (
    AsmStatement,
    OperandValue,
    as_int,
    as_list,
    first_name,
    flatten,
    keyword_texts,
    read_statements,
)

#: Statements a DBDGEN member holds that describe nothing to model.
_DBD_NOISE = frozenset(
    {"DBDGEN", "FINISH", "END", "PRINT", "TITLE", "EJECT", "SPACE", "PUNCH"}
)
#: DBD organisations that are a secondary (or primary HIDAM) index.
INDEX_ACCESS = frozenset({"INDEX", "PSINDEX"})


@dataclass
class ImsField:
    name: str
    bytes: int | None
    start: int | None
    type: str | None
    sequence: bool = False
    unique: bool = True
    line: int = 0
    #: ``CK`` for a ``/CK`` (concatenated key) field, ``SX`` for a ``/SX``
    #: (system related) field of a secondary index source segment.
    system: str | None = None
    keywords: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "bytes": self.bytes,
            "start": self.start,
            "type": self.type,
            "is_key": self.sequence,
            "unique": self.unique,
            "system": self.system,
            "line": self.line,
            "keywords": self.keywords,
        }


@dataclass
class ImsSegment:
    name: str
    parent: str | None
    bytes: int | None
    line: int
    pointer: str | None = None
    #: Every name of ``SOURCE=``, flattened (``SEG``, ``DATA``, ``DB``, ...);
    #: :attr:`sources` has them paired.
    source: list[str] = field(default_factory=list)
    fields: list[ImsField] = field(default_factory=list)
    lchildren: list[dict[str, Any]] = field(default_factory=list)
    xdfields: list[dict[str, Any]] = field(default_factory=list)
    #: ``SNGL`` / ``DBLE`` from ``PARENT=((parent,SNGL))``.
    parent_pointer: str | None = None
    #: ``PARENT=(...,(lparent,PHYSICAL|VIRTUAL,dbname))``: ``{"segment",
    #: "pointer", "database"}`` -- this segment is a logical child.
    logical_parent: dict[str, Any] | None = None
    #: ``SOURCE=((seg,DATA|KEY,dbname),...)`` as ``{"segment", "mode",
    #: "database"}``: where a logical DBD's segment (two for a concatenated
    #: segment) or an index DBD's pointer segment comes from.
    sources: list[dict[str, Any]] = field(default_factory=list)
    #: ``BYTES=(max,min)``'s minimum (variable-length segments).
    min_bytes: int | None = None
    #: 1 for the root, 2 for its children, ...
    level: int = 1
    #: ``RULES=``, ``FREQ=``, ``TYPE=`` (DEDB DIR / SEQ), ``COMPRTN=``'s routine.
    rules: str | None = None
    frequency: str | None = None
    segment_type: str | None = None
    compression: str | None = None
    keywords: dict[str, str] = field(default_factory=dict)

    @property
    def key(self) -> str | None:
        """The segment's sequence (key) field, if it has one."""
        for item in self.fields:
            if item.sequence:
                return item.name
        return None

    @property
    def key_field(self) -> ImsField | None:
        """The segment's sequence field object, if it has one."""
        for item in self.fields:
            if item.sequence:
                return item
        return None

    def find_field(self, name: str) -> ImsField | None:
        """The FIELD called *name* (any case), or None."""
        wanted = name.upper()
        for item in self.fields:
            if item.name == wanted:
                return item
        return None

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "parent": self.parent,
            "parent_pointer": self.parent_pointer,
            "logical_parent": self.logical_parent,
            "level": self.level,
            "bytes": self.bytes,
            "min_bytes": self.min_bytes,
            "key": self.key,
            "pointer": self.pointer,
            "rules": self.rules,
            "frequency": self.frequency,
            "segment_type": self.segment_type,
            "compression": self.compression,
            "source": self.source,
            "sources": self.sources,
            "line": self.line,
            "fields": [f.to_dict() for f in self.fields],
            "lchildren": self.lchildren,
            "xdfields": self.xdfields,
            "keywords": self.keywords,
        }


@dataclass
class ImsDataset:
    """One ``DATASET`` (a data set group) or DEDB ``AREA`` statement."""

    statement: str
    line: int
    label: str | None = None
    dd1: str | None = None
    dd2: str | None = None
    overflow: str | None = None
    device: str | None = None
    size: str | None = None
    #: ``DATASET LOGICAL``: a logical DBD's (only) data set statement.
    logical: bool = False
    keywords: dict[str, str] = field(default_factory=dict)

    @property
    def dd_names(self) -> list[str]:
        return [n for n in (self.dd1, self.dd2, self.overflow) if n]

    def to_dict(self) -> dict[str, Any]:
        return {
            "statement": self.statement,
            "label": self.label,
            "dd1": self.dd1,
            "dd2": self.dd2,
            "overflow": self.overflow,
            "device": self.device,
            "size": self.size,
            "logical": self.logical,
            "line": self.line,
            "keywords": self.keywords,
        }


@dataclass
class ImsDatabase:
    name: str
    access: list[str]
    line: int
    #: The DD names of every DATASET / AREA statement (``DD1``, ``DD2``, ``OVFLW``).
    datasets: list[str] = field(default_factory=list)
    segments: list[ImsSegment] = field(default_factory=list)
    dataset_groups: list[ImsDataset] = field(default_factory=list)
    #: ``RMNAME=(module,anchors,rbn,bytes)`` of an HDAM / PHDAM / DEDB database.
    randomizer: dict[str, Any] | None = None
    keywords: dict[str, str] = field(default_factory=dict)

    @property
    def organization(self) -> str | None:
        """The first ``ACCESS=`` word: ``HIDAM``, ``LOGICAL``, ``INDEX``, ..."""
        return self.access[0] if self.access else None

    @property
    def is_logical(self) -> bool:
        return self.organization == "LOGICAL"

    @property
    def is_index(self) -> bool:
        return self.organization in INDEX_ACCESS

    def segment(self, name: str) -> ImsSegment | None:
        """The segment called *name* (any case), or None."""
        wanted = name.upper()
        for seg in self.segments:
            if seg.name == wanted:
                return seg
        return None

    def path(self, name: str) -> list[ImsSegment]:
        """The segments from the root down to *name* (empty when it is unknown)."""
        out: list[ImsSegment] = []
        seg = self.segment(name)
        seen: set[str] = set()
        while seg is not None and seg.name not in seen:
            seen.add(seg.name)
            out.append(seg)
            seg = self.segment(seg.parent) if seg.parent else None
        return out[::-1]

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "access": self.access,
            "organization": self.organization,
            "datasets": self.datasets,
            "dataset_groups": [d.to_dict() for d in self.dataset_groups],
            "randomizer": self.randomizer,
            "line": self.line,
            "root": self.segments[0].name if self.segments else None,
            "segments": [s.to_dict() for s in self.segments],
            "keywords": self.keywords,
        }


@dataclass
class DbdDefinitions:
    databases: list[ImsDatabase] = field(default_factory=list)
    warnings: list[dict[str, Any]] = field(default_factory=list)
    #: Statements not modelled (``DFSMARSH``, a macro of the shop's ...), by name.
    ignored_statements: dict[str, int] = field(default_factory=dict)

    def database(self, name: str) -> ImsDatabase | None:
        wanted = name.upper()
        for db in self.databases:
            if db.name == wanted:
                return db
        return None

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": "DBD",
            "databases": [d.to_dict() for d in self.databases],
            "ignored_statements": self.ignored_statements,
            "warnings": self.warnings,
        }


def _names(value: OperandValue | None) -> list[str]:
    return [n.strip().upper() for n in flatten(value) if n.strip()] if value else []


def _bytes(value: OperandValue | None) -> tuple[int | None, int | None]:
    """BYTES=n -> (n, None); BYTES=(max,min) -> (max, min)."""
    items = as_list(value)
    if not items:
        return None, None
    return as_int(items[0]), as_int(items[1]) if len(items) > 1 else None


def _parent(
    value: OperandValue | None,
) -> tuple[str | None, str | None, dict[str, Any] | None]:
    """``(parent, SNGL|DBLE, logical parent)`` of a SEGM ``PARENT=``.

    ``0`` / ``SEG`` / ``(SEG,SNGL)`` / ``((SEG,SNGL))`` /
    ``((SEG,DBLE),(LPARENT,PHYSICAL|VIRTUAL,DBNAME))``.
    """
    items = as_list(value)
    if not items:
        return None, None, None
    if all(isinstance(item, str) for item in items):
        physical: list[Any] = items
        logical: list[Any] = []
    else:
        physical = as_list(items[0])
        logical = as_list(items[1]) if len(items) > 1 else []
    phys_names = _names(physical)
    parent = phys_names[0] if phys_names else None
    pointer = phys_names[1] if len(phys_names) > 1 else None
    lparent = None
    # By position, empty slots kept: (LPARENT,,DBNAME) leaves PHYSICAL implied.
    slots = [str(item).strip().upper() for item in flatten(logical)] if logical else []
    if slots and slots[0]:
        slots += ["", ""]
        lparent = {
            "segment": slots[0],
            "pointer": slots[1] or None,
            "database": slots[2] or None,
        }
    return (None if parent == "0" else parent), pointer, lparent


def _sources(value: OperandValue | None) -> list[dict[str, Any]]:
    """``SOURCE=((seg,DATA|KEY,db),...)`` (or one unparenthesised triple)."""
    items = as_list(value)
    if not items:
        return []
    groups = [items] if all(isinstance(i, str) for i in items) else items
    out: list[dict[str, Any]] = []
    for group in groups:
        names = _names(group)
        if not names:
            continue
        mode = names[1] if len(names) > 1 and names[1] in ("DATA", "KEY") else None
        database = names[2] if len(names) > 2 else None
        if mode is None and len(names) == 2:
            database = names[1]
        out.append({"segment": names[0], "mode": mode or "DATA", "database": database})
    return out


def _randomizer(value: OperandValue | None) -> dict[str, Any] | None:
    """``RMNAME=(module,anchors,rbn,bytes)``; DEDB writes ``RMNAME=module``."""
    items = [str(i).strip().upper() for i in flatten(value)] if value else []
    if not items:
        return None
    rest = items[1:] + [""] * 3
    return {
        "module": items[0],
        "anchors": as_int(rest[0]),
        "rbn": as_int(rest[1]),
        "bytes": as_int(rest[2]),
    }


class _DbdBuilder:
    def __init__(self) -> None:
        self.result = DbdDefinitions()
        self.database: ImsDatabase | None = None
        self.segment: ImsSegment | None = None
        self.unnamed_dbd = False

    def warn(self, stmt: AsmStatement, message: str) -> None:
        self.result.warnings.append({"line": stmt.line, "message": message})

    def _no_database(self) -> str:
        """Why a statement has no database to belong to."""
        if self.unnamed_dbd:
            return "after a DBD without NAME="
        return "before a DBD statement"

    def dbd(self, stmt: AsmStatement) -> None:
        name = first_name(stmt.keyword("NAME"))
        if not name:
            # What follows belongs to a database we cannot name: not the last.
            self.database = self.segment = None
            self.unnamed_dbd = True
            self.warn(stmt, "DBD without NAME=")
            return
        self.database = ImsDatabase(
            name=name,
            access=_names(stmt.keyword("ACCESS")),
            line=stmt.line,
            randomizer=_randomizer(stmt.keyword("RMNAME")),
            keywords=keyword_texts(stmt),
        )
        self.result.databases.append(self.database)
        self.segment = None

    def dataset(self, stmt: AsmStatement) -> None:
        if self.database is None:
            self.warn(stmt, f"{stmt.operation} {self._no_database()}")
            return
        group = ImsDataset(
            statement=stmt.operation,
            line=stmt.line,
            label=stmt.name.upper() if stmt.name else None,
            dd1=first_name(stmt.keyword("DD1")),
            dd2=first_name(stmt.keyword("DD2")),
            overflow=first_name(stmt.keyword("OVFLW")),
            device=first_name(stmt.keyword("DEVICE")),
            size=stmt.text("SIZE"),
            logical=any(
                isinstance(p, str) and p.strip().upper() == "LOGICAL"
                for p in stmt.positional
            ),
            keywords=keyword_texts(stmt),
        )
        self.database.dataset_groups.append(group)
        self.database.datasets.extend(group.dd_names)

    def segm(self, stmt: AsmStatement) -> None:
        if self.database is None:
            self.warn(stmt, f"SEGM {self._no_database()}")
            return
        name = first_name(stmt.keyword("NAME"))
        if not name:
            self.segment = None
            self.warn(stmt, "SEGM without NAME=")
            return
        parent, parent_pointer, lparent = _parent(stmt.keyword("PARENT"))
        max_bytes, min_bytes = _bytes(stmt.keyword("BYTES"))
        level = 1
        if parent is not None:
            parent_seg = self.database.segment(parent)
            if parent_seg is None:
                self.warn(stmt, f"SEGM {name}: PARENT={parent} is not an earlier SEGM")
            else:
                level = parent_seg.level + 1
        if self.database.segment(name) is not None:
            self.warn(stmt, f"SEGM {name} is defined twice in DBD {self.database.name}")
        self.segment = ImsSegment(
            name=name,
            parent=parent,
            bytes=max_bytes,
            line=stmt.line,
            pointer=stmt.text("POINTER") or stmt.text("PTR"),
            source=_names(stmt.keyword("SOURCE")),
            parent_pointer=parent_pointer,
            logical_parent=lparent,
            sources=_sources(stmt.keyword("SOURCE")),
            min_bytes=min_bytes,
            level=level,
            rules=stmt.text("RULES"),
            frequency=stmt.text("FREQ"),
            segment_type=first_name(stmt.keyword("TYPE")),
            compression=first_name(stmt.keyword("COMPRTN")),
            keywords=keyword_texts(stmt),
        )
        self.database.segments.append(self.segment)

    def field_(self, stmt: AsmStatement) -> None:
        if self.segment is None:
            self.warn(stmt, "FIELD outside a SEGM")
            return
        names = _names(stmt.keyword("NAME"))
        if not names:
            self.warn(stmt, "FIELD without NAME=")
            return
        sequence = "SEQ" in names[1:]
        if sequence and self.segment.key is not None:
            self.warn(
                stmt,
                f"FIELD {names[0]}: segment {self.segment.name} already has the "
                f"sequence field {self.segment.key}",
            )
            sequence = False
        system = None
        if names[0].startswith("/CK"):
            system = "CK"
        elif names[0].startswith("/SX"):
            system = "SX"
        self.segment.fields.append(
            ImsField(
                name=names[0],
                bytes=as_int(stmt.keyword("BYTES")),
                start=as_int(stmt.keyword("START")),
                type=stmt.text("TYPE"),
                sequence=sequence,
                unique="M" not in names[1:],
                line=stmt.line,
                system=system,
                keywords=keyword_texts(stmt),
            )
        )

    def lchild(self, stmt: AsmStatement) -> None:
        if self.segment is None:
            self.warn(stmt, "LCHILD outside a SEGM")
            return
        names = _names(stmt.keyword("NAME"))
        self.segment.lchildren.append(
            {
                "segment": names[0] if names else None,
                "database": names[1] if len(names) > 1 else None,
                "pointer": stmt.text("POINTER") or stmt.text("PTR"),
                "pair": first_name(stmt.keyword("PAIR")),
                "index": first_name(stmt.keyword("INDEX")),
                "rules": stmt.text("RULES"),
                "line": stmt.line,
                "keywords": keyword_texts(stmt),
            }
        )

    def xdfld(self, stmt: AsmStatement) -> None:
        if self.segment is None:
            self.warn(stmt, "XDFLD outside a SEGM")
            return
        name = first_name(stmt.keyword("NAME"))
        source_name = first_name(stmt.keyword("SEGMENT"))
        search = _names(stmt.keyword("SRCH"))
        self.segment.xdfields.append(
            {
                "name": name,
                "segment": source_name,
                "search_fields": search,
                "subsequence_fields": _names(stmt.keyword("SUBSEQ")),
                "data_fields": _names(stmt.keyword("DDATA")),
                "constant": stmt.text("CONST"),
                "null_value": stmt.text("NULLVAL"),
                "exit_routine": first_name(stmt.keyword("EXTRTN")),
                "line": stmt.line,
                "keywords": keyword_texts(stmt),
            }
        )


def parse_dbd(source: str) -> DbdDefinitions:
    """The databases (one per DBD statement) of a DBDGEN member."""
    builder = _DbdBuilder()
    handlers = {
        "DBD": builder.dbd,
        "DATASET": builder.dataset,
        "AREA": builder.dataset,
        "SEGM": builder.segm,
        "FIELD": builder.field_,
        "LCHILD": builder.lchild,
        "XDFLD": builder.xdfld,
    }
    ignored = builder.result.ignored_statements
    for stmt in read_statements(source):
        handler = handlers.get(stmt.operation)
        if handler is not None:
            handler(stmt)
        elif stmt.operation not in _DBD_NOISE:
            ignored[stmt.operation] = ignored.get(stmt.operation, 0) + 1
    for database in builder.result.databases:
        _check_xdfields(database, builder.result.warnings)
    return builder.result


def _check_xdfields(database: ImsDatabase, warnings: list[dict[str, Any]]) -> None:
    """Each XDFLD's search fields are FIELDs of its source segment.

    Run after the whole DBD is read: ``SEGMENT=`` usually names a dependent
    defined after the XDFLD's (target) segment.
    """
    for target in database.segments:
        for xd in target.xdfields:
            source = database.segment(xd["segment"]) if xd["segment"] else target
            if source is None:
                warnings.append(
                    {
                        "line": xd["line"],
                        "message": f"XDFLD {xd['name']}: SEGMENT={xd['segment']} "
                        f"is not a segment of DBD {database.name}",
                    }
                )
                continue
            for wanted in xd["search_fields"]:
                if source.find_field(wanted) is None:
                    warnings.append(
                        {
                            "line": xd["line"],
                            "message": f"XDFLD {xd['name']}: search field {wanted} "
                            f"is not a FIELD of segment {source.name}",
                        }
                    )
