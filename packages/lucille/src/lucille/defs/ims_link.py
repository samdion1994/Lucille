"""Cross-check IMS members: PSBs against their DBDs, DBDs against each other, ACBGEN against both.

``link_ims(members)`` takes parsed DBD, PSB and ACBGEN reports (each alone or
as ``(source_file, report)``) and answers what one member cannot:

- every PCB's DBD is there, every SENSEG is a segment of it with the parent
  the DBD gives, SENSEGs follow the DBD's hierarchic order, every SENFLD is a
  FIELD of its segment, ``KEYLEN=`` holds the longest concatenated key of the
  sensitive segments, and ``PROCSEQ=`` names a secondary index of that DBD;
- a logical DBD's ``SOURCE=`` segments, a segment's logical parent, an
  ``LCHILD``'s target and an index DBD's ``INDEX=`` XDFLD all exist;
- every database a PSB needs, directly or through logical relationships and
  secondary indexes (what ACBGEN pulls into its ACB);
- for each ACBGEN statement, the PSBs and DBDs it builds or deletes, and the
  PSBs a ``BUILD DBD=`` rebuilds.

A DBD that is not among the members is a ``warning`` (the set may be
partial); a DBD that is there but disagrees with a PSB or another DBD is an
``error``.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from .ims_acb import AcbDefinitions, AcbStatement
from .ims_dbd import DbdDefinitions, ImsDatabase, ImsSegment
from .ims_psb import (
    ProgramCommunicationBlock,
    ProgramSpecificationBlock,
    PsbDefinitions,
    SensitiveSegment,
)

ImsReport = DbdDefinitions | PsbDefinitions | AcbDefinitions
ImsMember = ImsReport | tuple[str | None, ImsReport]


@dataclass
class ImsFinding:
    severity: str
    code: str
    message: str
    line: int | None = None
    source_file: str | None = None
    psb: str | None = None
    dbd: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "severity": self.severity,
            "code": self.code,
            "message": self.message,
            "source_file": self.source_file,
            "line": self.line,
            "psb": self.psb,
            "dbd": self.dbd,
        }


@dataclass
class ImsLinks:
    """What :func:`link_ims` found: the members by name, the closures and findings."""

    databases: dict[str, ImsDatabase] = field(default_factory=dict)
    psbs: dict[str, ProgramSpecificationBlock] = field(default_factory=dict)
    acb: list[dict[str, Any]] = field(default_factory=list)
    findings: list[ImsFinding] = field(default_factory=list)
    #: Each member's source file, by ``("DBD"|"PSB", name)``.
    origins: dict[tuple[str, str], str | None] = field(default_factory=dict)
    #: Memo of :meth:`databases_of` / :meth:`psbs_using`, built on first use
    #: (after linking, when the members no longer change).
    _needs: dict[str, list[str]] | None = field(
        default=None, init=False, repr=False, compare=False
    )
    _users: dict[str, list[str]] | None = field(
        default=None, init=False, repr=False, compare=False
    )

    def refresh(self) -> None:
        """Forget the memo; call after changing :attr:`databases` or :attr:`psbs`."""
        self._needs = self._users = None

    def _index(self) -> tuple[dict[str, list[str]], dict[str, list[str]]]:
        if self._needs is None or self._users is None:
            needs: dict[str, list[str]] = {}
            users: dict[str, list[str]] = {}
            for name, psb in sorted(self.psbs.items()):
                start = [
                    n
                    for pcb in psb.pcbs
                    for n in (
                        pcb.dbdname,
                        pcb.procseq,
                        pcb.procseqd,
                        *(idx for sen in pcb.sensitive_segments for idx in sen.indices),
                    )
                    if n
                ]
                needs[name] = _closure(start, self.databases)
                for dbd in needs[name]:
                    users.setdefault(dbd, []).append(name)
            self._needs, self._users = needs, users
        return self._needs, self._users

    def databases_of(self, psb_name: str) -> list[str]:
        """Every DBD the PSB needs: its PCBs' DBDs, their PROCSEQ indexes, and
        the DBDs those reach through logical relationships and indexes."""
        return list(self._index()[0].get(psb_name.upper(), []))

    def psbs_using(self, dbd_name: str) -> list[str]:
        """The PSBs whose :meth:`databases_of` includes *dbd_name*, sorted."""
        return list(self._index()[1].get(dbd_name.upper(), []))

    def to_dict(self) -> dict[str, Any]:
        counts = {"error": 0, "warning": 0, "info": 0}
        for finding in self.findings:
            counts[finding.severity] = counts.get(finding.severity, 0) + 1
        return {
            "kind": "IMS",
            "databases": [
                {
                    "name": name,
                    "organization": db.organization,
                    "source_file": self.origins.get(("DBD", name)),
                    "references": _references(db),
                    "used_by_psbs": self.psbs_using(name),
                }
                for name, db in sorted(self.databases.items())
            ],
            "psbs": [
                {
                    "name": name,
                    "source_file": self.origins.get(("PSB", name)),
                    "pcb_databases": psb.database_names,
                    "databases": self.databases_of(name),
                }
                for name, psb in sorted(self.psbs.items())
            ],
            "acb": self.acb,
            "findings": [f.to_dict() for f in self.findings],
            "summary": counts,
        }


def _references(db: ImsDatabase) -> list[str]:
    """The other DBDs *db* names: SOURCE=, logical parents, LCHILD targets."""
    names: list[str] = []
    for seg in db.segments:
        candidates = [s.get("database") for s in seg.sources]
        if seg.logical_parent:
            candidates.append(seg.logical_parent.get("database"))
        candidates.extend(lc.get("database") for lc in seg.lchildren)
        for name in candidates:
            if name and name != db.name and name not in names:
                names.append(name)
    return names


def _index_targets(index: ImsDatabase) -> set[str]:
    """Target DBD names referenced by *index*'s LCHILD statements."""
    return {
        str(lc["database"])
        for seg in index.segments
        for lc in seg.lchildren
        if lc.get("database")
    }


def _closure(start: Iterable[str], databases: dict[str, ImsDatabase]) -> list[str]:
    """*start* and every DBD reachable from it through :func:`_references`, sorted."""
    seen: set[str] = set()
    todo = deque(n.upper() for n in start)
    while todo:
        name = todo.popleft()
        if name in seen:
            continue
        seen.add(name)
        db = databases.get(name)
        if db is not None:
            todo.extend(_references(db))
    return sorted(seen)


class _Linker:
    def __init__(self) -> None:
        self.links = ImsLinks()
        self.acb_members: list[tuple[str | None, AcbDefinitions]] = []
        #: PSBs without a PSBGEN (no name): checked, but not linkable by name.
        self.unnamed: list[tuple[str | None, ProgramSpecificationBlock]] = []

    # -- findings -----------------------------------------------------------

    def find(
        self, severity: str, code: str, message: str, line: int | None, **where: Any
    ) -> None:
        self.links.findings.append(
            ImsFinding(severity, code, message, line=line, **where)
        )

    # -- collecting ---------------------------------------------------------

    def add(self, origin: str | None, report: ImsReport) -> None:
        if isinstance(report, DbdDefinitions):
            for db in report.databases:
                self._add_named("DBD", db.name, db, db.line, origin)
        elif isinstance(report, PsbDefinitions):
            for psb in report.psbs:
                if psb.name:
                    self._add_named("PSB", psb.name, psb, psb.line, origin)
                else:
                    self.unnamed.append((origin, psb))
        elif isinstance(report, AcbDefinitions):
            self.acb_members.append((origin, report))
        else:
            raise TypeError(f"link_ims: not an IMS report: {type(report).__name__}")

    def _add_named(
        self, kind: str, name: str, item: Any, line: int, origin: str | None
    ) -> None:
        table: dict[str, Any] = (
            self.links.databases if kind == "DBD" else self.links.psbs
        )
        if name in table:
            first = self.links.origins.get((kind, name))
            self.find(
                "warning",
                f"duplicate-{kind.lower()}",
                f"{kind} {name} is defined again (first in {first or 'an earlier member'});"
                " the first one is used",
                line,
                source_file=origin,
                **{kind.lower(): name},
            )
            return
        table[name] = item
        self.links.origins[(kind, name)] = origin

    # -- DBD to DBD ---------------------------------------------------------

    def check_databases(self) -> None:
        for name, db in sorted(self.links.databases.items()):
            origin = self.links.origins.get(("DBD", name))
            for seg in db.segments:
                self._check_sources(db, seg, origin)
                self._check_logical_parent(db, seg, origin)
                for lchild in seg.lchildren:
                    self._check_lchild(db, seg, lchild, origin)

    def _segment_ref(
        self,
        db: ImsDatabase,
        what: str,
        target_db: str | None,
        target_seg: str | None,
        line: int,
        origin: str | None,
    ) -> ImsSegment | None:
        """The segment *target_seg* of DBD *target_db* (this DBD when None)."""
        if not target_seg:
            return None
        target = self.links.databases.get(target_db) if target_db else db
        if target is None:
            self.find(
                "warning",
                "dbd-not-found",
                f"DBD {db.name}: {what} names DBD {target_db}, which is not among "
                "the members",
                line,
                source_file=origin,
                dbd=db.name,
            )
            return None
        seg = target.segment(target_seg)
        if seg is None:
            self.find(
                "error",
                "segment-not-in-dbd",
                f"DBD {db.name}: {what} names segment {target_seg}, which DBD "
                f"{target.name} does not define",
                line,
                source_file=origin,
                dbd=db.name,
            )
        return seg

    def _check_sources(
        self, db: ImsDatabase, seg: ImsSegment, origin: str | None
    ) -> None:
        for src in seg.sources:
            self._segment_ref(
                db,
                f"SEGM {seg.name} SOURCE=",
                src.get("database"),
                src.get("segment"),
                seg.line,
                origin,
            )

    def _check_logical_parent(
        self, db: ImsDatabase, seg: ImsSegment, origin: str | None
    ) -> None:
        lparent = seg.logical_parent
        if lparent:
            self._segment_ref(
                db,
                f"SEGM {seg.name}'s logical parent",
                lparent.get("database"),
                lparent.get("segment"),
                seg.line,
                origin,
            )

    def _check_lchild(
        self,
        db: ImsDatabase,
        seg: ImsSegment,
        lchild: dict[str, Any],
        origin: str | None,
    ) -> None:
        target = self._segment_ref(
            db,
            f"LCHILD under {seg.name}",
            lchild.get("database"),
            lchild.get("segment"),
            lchild["line"],
            origin,
        )
        xdfld = lchild.get("index")
        if target is None or not xdfld or not db.is_index:
            return
        # A secondary index names the target's XDFLD; a HIDAM primary index
        # names its root's sequence field. Any other FIELD is no key.
        known = any(x.get("name") == xdfld for x in target.xdfields)
        if not known and not self._primary_key(lchild, db, target, str(xdfld)):
            self.find(
                "error",
                "xdfld-not-found",
                f"DBD {db.name}: LCHILD INDEX={xdfld}, but segment {target.name} of "
                f"DBD {lchild.get('database') or db.name} has no XDFLD {xdfld}, "
                f"and {xdfld} is not the root sequence field of a HIDAM database "
                "this INDEX DBD can be the primary index of",
                lchild["line"],
                source_file=origin,
                dbd=db.name,
            )

    def _primary_key(
        self, lchild: dict[str, Any], db: ImsDatabase, target: ImsSegment, name: str
    ) -> bool:
        """True when *name* is the root sequence field of a HIDAM database and
        *db* is an INDEX DBD (a PHIDAM primary index is never coded, and a
        PSINDEX is always secondary)."""
        target_db = self.links.databases.get(str(lchild.get("database") or db.name))
        key = target.key_field
        return (
            target_db is not None
            and target_db.organization == "HIDAM"
            and db.organization == "INDEX"
            and target.parent is None
            and key is not None
            and key.name == name.upper()
        )

    # -- PSB to DBD ---------------------------------------------------------

    def check_psbs(self) -> None:
        todo = [
            (name, psb, self.links.origins.get(("PSB", name)))
            for name, psb in sorted(self.links.psbs.items())
        ]
        todo.extend(("(no PSBGEN)", psb, origin) for origin, psb in self.unnamed)
        for name, psb, origin in todo:
            for pcb in psb.pcbs:
                if pcb.type in ("DB", "GSAM") and pcb.dbdname:
                    self._check_pcb(name, pcb, origin)

    def _check_pcb(
        self, psb: str, pcb: ProgramCommunicationBlock, origin: str | None
    ) -> None:
        where = {"source_file": origin, "psb": psb, "dbd": pcb.dbdname}
        db = self.links.databases.get(str(pcb.dbdname))
        label = f" {pcb.label}" if pcb.label else ""
        if db is None:
            self.find(
                "warning",
                "dbd-not-found",
                f"PSB {psb}: PCB{label} names DBD {pcb.dbdname}, which is not "
                "among the members",
                pcb.line,
                **where,
            )
            return
        is_gsam = db.organization == "GSAM"
        if db.organization is not None and (pcb.type == "GSAM") != is_gsam:
            self.find(
                "error",
                "pcb-type-mismatch",
                f"PSB {psb}: TYPE={pcb.type} PCB on DBD {db.name}, whose ACCESS is "
                f"{db.organization}",
                pcb.line,
                **where,
            )
        if pcb.procseq:
            self._check_procseq(psb, pcb, db, where)
        if pcb.procseqd and pcb.procseqd not in self.links.databases:
            # A DEDB secondary index is an ordinary (HISAM / SHISAM) DBD, so
            # only its presence is checked.
            self.find(
                "warning",
                "dbd-not-found",
                f"PSB {psb}: PROCSEQD={pcb.procseqd} is not among the members",
                pcb.line,
                **where,
            )
        self._check_sensegs(psb, pcb, db, where)
        if not _reordered(pcb) and not db.is_logical and pcb.type == "DB":
            self._check_keylen(psb, pcb, db, where)

    def _check_procseq(
        self,
        psb: str,
        pcb: ProgramCommunicationBlock,
        db: ImsDatabase,
        where: dict[str, Any],
    ) -> None:
        index = self.links.databases.get(str(pcb.procseq))
        if index is None:
            self.find(
                "warning",
                "dbd-not-found",
                f"PSB {psb}: PROCSEQ={pcb.procseq} is not among the members",
                pcb.line,
                **where,
            )
            return
        if not index.is_index:
            self.find(
                "error",
                "procseq-not-an-index",
                f"PSB {psb}: PROCSEQ={index.name} is an {index.organization} DBD, not "
                "a secondary index",
                pcb.line,
                **where,
            )
            return
        if self._is_primary_index(index):
            self.find(
                "error",
                "procseq-not-an-index",
                f"PSB {psb}: PROCSEQ={index.name} is a primary (HIDAM) index, not "
                "a secondary index",
                pcb.line,
                **where,
            )
            return
        targets = _index_targets(index)
        allowed = {db.name, *_references(db)} if db.is_logical else {db.name}
        if targets and not targets & allowed:
            self.find(
                "error",
                "procseq-index-mismatch",
                f"PSB {psb}: PROCSEQ={index.name} indexes "
                f"{', '.join(sorted(targets))}, not DBD {db.name}",
                pcb.line,
                **where,
            )

    def _is_primary_index(self, index: ImsDatabase) -> bool:
        """True when *index*'s LCHILD ``INDEX=`` names the target's sequence
        FIELD (a HIDAM primary index) rather than an XDFLD (a secondary one)."""
        for seg in index.segments:
            for lchild in seg.lchildren:
                target_db = self.links.databases.get(str(lchild.get("database")))
                name = lchild.get("index")
                target = (
                    target_db.segment(str(lchild.get("segment"))) if target_db else None
                )
                if target is None or not name:
                    continue
                if any(x.get("name") == name for x in target.xdfields):
                    return False
                key = target.key_field
                if key is not None and key.name == name:
                    return True
        return False

    def _check_sensegs(
        self,
        psb: str,
        pcb: ProgramCommunicationBlock,
        db: ImsDatabase,
        where: dict[str, Any],
    ) -> None:
        last_position = -1
        last_name = ""
        positions: dict[str, int] = {}
        for i, dbd_seg in enumerate(db.segments):
            positions.setdefault(dbd_seg.name, i)  # db.segment() finds the first
        for sen in pcb.sensitive_segments:
            if sen.indices:
                self._check_senseg_indices(psb, sen, db, where)
            seg = db.segment(sen.name)
            if seg is None:
                self.find(
                    "error",
                    "segment-not-in-dbd",
                    f"PSB {psb}: SENSEG {sen.name} is not a segment of DBD {db.name}",
                    sen.line,
                    **where,
                )
                continue
            if not _reordered(pcb) and sen.parent != seg.parent:
                self.find(
                    "error",
                    "senseg-parent-mismatch",
                    f"PSB {psb}: SENSEG {sen.name} PARENT={sen.parent or 0}, but its "
                    f"parent in DBD {db.name} is {seg.parent or 0}",
                    sen.line,
                    **where,
                )
            position = positions[seg.name]
            if not _reordered(pcb) and position < last_position:
                self.find(
                    "error",
                    "senseg-order",
                    f"PSB {psb}: SENSEG {sen.name} comes after SENSEG {last_name}, "
                    f"but precedes it in DBD {db.name}; SENSEGs follow the DBD's "
                    "hierarchic order",
                    sen.line,
                    **where,
                )
            if position > last_position:
                last_position, last_name = position, seg.name
            if not db.is_logical:
                self._check_senflds(psb, sen.fields, seg, where)

    def _check_senseg_indices(
        self,
        psb: str,
        sen: SensitiveSegment,
        db: ImsDatabase,
        where: dict[str, Any],
    ) -> None:
        allowed = {db.name, *_references(db)} if db.is_logical else {db.name}
        for idx_name in sen.indices:
            index = self.links.databases.get(idx_name)
            if index is None:
                self.find(
                    "warning",
                    "dbd-not-found",
                    f"PSB {psb}: SENSEG {sen.name} INDICES={idx_name} is not among "
                    "the members",
                    sen.line,
                    **where,
                )
                continue
            if db.organization == "DEDB":
                continue
            if not index.is_index or self._is_primary_index(index):
                self.find(
                    "error",
                    "senseg-index-not-an-index",
                    f"PSB {psb}: SENSEG {sen.name} INDICES={idx_name} is not a "
                    "secondary index DBD",
                    sen.line,
                    **where,
                )
                continue
            targets = _index_targets(index)
            if targets and not targets & allowed:
                self.find(
                    "error",
                    "senseg-index-mismatch",
                    f"PSB {psb}: SENSEG {sen.name} INDICES={idx_name} indexes "
                    f"{', '.join(sorted(targets))}, not DBD {db.name}",
                    sen.line,
                    **where,
                )

    def _check_senflds(
        self, psb: str, fields: Iterable[Any], seg: ImsSegment, where: dict[str, Any]
    ) -> None:
        for senfld in fields:
            if seg.find_field(senfld.name) is None:
                self.find(
                    "error",
                    "field-not-in-segment",
                    f"PSB {psb}: SENFLD {senfld.name} is not a FIELD of segment "
                    f"{seg.name}",
                    senfld.line,
                    **where,
                )

    def _check_keylen(
        self,
        psb: str,
        pcb: ProgramCommunicationBlock,
        db: ImsDatabase,
        where: dict[str, Any],
    ) -> None:
        if not pcb.sensitive_segments:
            return  # nothing to measure (and no SENSEG: PSBGEN's own problem)
        if pcb.keylen is None and "KEYLEN" in pcb.keywords:
            return  # coded, but not a number (a macro variable): no claim
        needed = 0
        for sen in pcb.sensitive_segments:
            length = _concatenated_key(db, sen.name)
            if length is None:
                return  # a key of unknown length on the path: no claim
            needed = max(needed, length)
        if needed == 0:
            return
        if pcb.keylen is None:
            self.find(
                "warning",
                "keylen-missing",
                f"PSB {psb}: DB PCB on {db.name} without KEYLEN= (the sensitive "
                f"segments need {needed})",
                pcb.line,
                **where,
            )
        elif pcb.keylen < needed:
            self.find(
                "error",
                "keylen-too-short",
                f"PSB {psb}: KEYLEN={pcb.keylen}, but the longest concatenated key "
                f"of the sensitive segments of {db.name} is {needed} bytes",
                pcb.line,
                **where,
            )

    # -- ACBGEN -------------------------------------------------------------

    def check_acb(self) -> None:
        for origin, report in self.acb_members:
            for stmt in report.statements:
                self.links.acb.append(self._acb_entry(origin, stmt))

    def _acb_entry(self, origin: str | None, stmt: AcbStatement) -> dict[str, Any]:
        psbs = sorted(self.links.psbs) if stmt.all_psbs else list(stmt.psbs)
        entry: dict[str, Any] = {
            "action": stmt.action,
            "source_file": origin,
            "line": stmt.line,
            "psbs": psbs,
            "dbds": list(stmt.dbds),
        }
        if stmt.action != "BUILD":
            return entry
        for name in psbs:
            if name not in self.links.psbs:
                self.find(
                    "warning",
                    "psb-not-found",
                    f"ACBGEN BUILD PSB={name}: no such PSB among the members",
                    stmt.line,
                    source_file=origin,
                    psb=name,
                )
        rebuilt: list[str] = []
        for name in stmt.dbds:
            self._check_acb_dbd(origin, stmt, name)
            if stmt.bldpsb:
                rebuilt.extend(
                    p for p in self.links.psbs_using(name) if p not in rebuilt
                )
        entry["rebuilds_psbs"] = sorted(rebuilt)
        entry["needs_dbds"] = _closure(
            [d for p in psbs for d in self.links.databases_of(p)] + list(stmt.dbds),
            self.links.databases,
        )
        return entry

    def _check_acb_dbd(self, origin: str | None, stmt: AcbStatement, name: str) -> None:
        db = self.links.databases.get(name)
        if db is None:
            self.find(
                "warning",
                "dbd-not-found",
                f"ACBGEN BUILD DBD={name}: no such DBD among the members",
                stmt.line,
                source_file=origin,
                dbd=name,
            )
        elif db.organization == "GSAM":
            self.find(
                "warning",
                "acb-gsam",
                f"ACBGEN BUILD DBD={name}: ACBs cannot be prebuilt for a GSAM DBD",
                stmt.line,
                source_file=origin,
                dbd=name,
            )


def _reordered(pcb: ProgramCommunicationBlock) -> bool:
    """True when the PCB reads through a secondary index (PROCSEQ= / PROCSEQD=):
    the index target is then the root, so DBD parents, order and keys differ."""
    return bool(pcb.procseq or pcb.procseqd)


def _concatenated_key(db: ImsDatabase, segment: str) -> int | None:
    """The bytes of the keys from the root down to *segment*; None when one is unknown."""
    total = 0
    for seg in db.path(segment):
        key = seg.key_field
        if key is None:
            continue
        if key.bytes is None:
            return None
        total += key.bytes
    return total


def link_ims(members: Iterable[ImsMember]) -> ImsLinks:
    """Cross-check parsed DBD, PSB and ACBGEN reports; see the module docstring.

    Each member is a report (:class:`DbdDefinitions`, :class:`PsbDefinitions`,
    :class:`AcbDefinitions`) or a ``(source_file, report)`` pair, so findings
    can say which file they are about.
    """
    linker = _Linker()
    for member in members:
        if isinstance(member, tuple):
            linker.add(member[0], member[1])
        else:
            linker.add(None, member)
    linker.check_databases()
    linker.check_psbs()
    linker.check_acb()
    return linker.links
