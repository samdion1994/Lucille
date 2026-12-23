"""
Field-widening impact: what breaks when one field's PICTURE changes.

"Widen ``CUST-ID`` from ``PIC 9(6)`` to ``PIC 9(9)``" is two questions, and
:class:`FieldWideningAnalyzer` answers both from the cross-program
:class:`~.lineage_graph.LineageGraph`:

- **Where is the wider value cut?** Every field the value flows into, in
  any program (through MOVEs, arithmetic, files and datasets, CALL
  arguments, DB2 columns), is checked against the new size: a receiver that
  holds fewer integer digits, decimal places or characters than the new
  PICTURE truncates it (``truncation``). The check follows the path, so a
  narrow field halfway along is reported once, where the cut happens, and
  not again for every field after it. A receiver that already could not
  hold the *old* value is reported as pre-existing (``info``), so the
  findings say what the change itself breaks. A narrowing runs the other
  way: every field feeding the start that holds more than the new PICTURE.
- **What moves?** When the field's byte length changes, its record grows or
  shrinks, and every layout that meets that record byte for byte has to
  change with it (``layout``): a group MOVE / READ INTO / WRITE FROM
  against another record, a REDEFINES over it, the file it is written to
  (and every program bound to the same dataset), the CALL argument it is
  passed in (and the callee's LINKAGE record), or the LINKAGE parameter it
  is (and every caller's argument). Every other program that declares a
  field of the same qualified name and PICTURE -- the same copybook, or a
  copy of it -- is listed too (``same-layout``), and a DB2 column the value
  reaches is a ``column`` finding: its type is not in the source, so it is
  named for review rather than judged.

Nothing is guessed. A receiver with no PICTURE in its report (a report
stored before ``picture`` was recorded, a floating-point or pointer item)
is listed in :attr:`WideningReport.unchecked`; the graph's own caveats are
passed through.

Example:
    ```python
    graph = LineageGraph(reports, bindings)
    report = FieldWideningAnalyzer(graph).analyze("CUST-ID", "9(9)", program="CUSTUPD")
    for finding in report.findings:
        print(finding.severity, finding.program, finding.field, finding.message)
    ```
"""

from __future__ import annotations

import dataclasses
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from lucille.core.severity import SEVERITIES as _SEVERITY_SCALE

from .._storage import storage_size
from ..models.ast_base import SourceLocation
from ..models.data_items import PictureClause
from .caveats import caveats_text
from .field_lineage import (
    ITEM,
    PORT_CALL,
    PORT_FILE,
    PORT_LINKAGE,
    window_from_dict,
)
from .lineage_graph import (
    _DUP_SUFFIX_RE,
    DatasetBinding,
    Hop,
    ImpactHit,
    LineageGraph,
    normalize_dataset,
)

WIDENING_VERSION = "1"

SEVERITIES: tuple[str, ...] = tuple(severity.value for severity in _SEVERITY_SCALE)

_PIC_PREFIX_RE = re.compile(r"^\s*(PIC(TURE)?\s+(IS\s+)?)", re.IGNORECASE)
_SUBSCRIPT_RE = re.compile(r"\(.*\)$")
_FLOAT_OR_POINTER = frozenset(
    {
        "COMP-1",
        "COMP-2",
        "COMPUTATIONAL-1",
        "COMPUTATIONAL-2",
        "FLOAT-SHORT",
        "FLOAT-LONG",
        "FLOAT-EXTENDED",
        "POINTER",
        "POINTER-32",
        "POINTER-64",
        "PROCEDURE-POINTER",
        "FUNCTION-POINTER",
        "INDEX",
        "OBJECT REFERENCE",
    }
)


def normalize_picture(text: str) -> str:
    """``"PIC S9(7)V99."`` -> ``"S9(7)V99"``."""
    return _PIC_PREFIX_RE.sub("", text.strip()).rstrip(".").strip().upper()


#: A PICTURE character-string: its symbols, each optionally repeated with
#: ``(n)`` (``CR`` and ``DB`` are two-letter symbols, ``E`` the floating
#: exponent, ``G`` and ``U`` DBCS and UTF-8 positions).
_PICTURE_STRING_RE = re.compile(
    r"(?:(?:CR|DB|[ABEGNPSUVXZ90/,.+*$-])(?:\(0*[1-9]\d*\))?)+"
)


def _overlay_words(statement: str, src: str, tgt: str) -> str:
    """How the code spells a byte-for-byte copy from *src* to *tgt*:
    ``READ INTO`` names the INTO item, the file's record is implied
    (``READ f INTO ACCOUNT-RECORD``, from FD-ACCTFILE-REC)."""
    verb, _, word = statement.partition(" ")
    if word in ("INTO", "GIVING"):
        return f"{verb} ... {word} {tgt} (from the record {src})"
    if word in ("FROM", "USING"):
        return f"{verb} {tgt} {word} {src}"
    return f"{statement} {src} -> {tgt}"


def picture_problem(picture: str) -> str | None:
    """Why *picture* (normalized) is not a PICTURE character-string, or
    None: ``GARBAGE`` or ``9()`` would otherwise be sized as some field."""
    if not picture:
        return "the PICTURE is empty"
    if not _PICTURE_STRING_RE.fullmatch(picture):
        return f"{picture!r} is not a PICTURE character-string"
    if not re.search(r"[AXNGU9Z*]", picture):
        return (
            f"{picture!r} holds no character or digit position (A, X, N, G, U, 9, Z, *)"
        )
    return None


# --------------------------------------------------------------------------
# Capacity: what a value of an item can hold
# --------------------------------------------------------------------------


#: The loss reported when a noninteger numeric value reaches an elementary
#: alphanumeric item: the MOVE no longer compiles.
INVALID_MOVE = "decimal places (a noninteger MOVE to an alphanumeric item is invalid)"


@dataclass(frozen=True)
class Capacity:
    """What a field can hold: digits on each side of the decimal point for a
    numeric (or numeric-edited) item, characters for anything else."""

    numeric: bool
    integer_digits: int = 0
    decimal_digits: int = 0
    chars: int = 0
    signed: bool = False
    #: A group item: a MOVE to it copies the sender's bytes, sign included.
    group: bool = False

    def describe(self) -> str:
        if self.numeric:
            sign = "signed " if self.signed else ""
            if self.decimal_digits:
                return (
                    f"{sign}{self.integer_digits} integer + "
                    f"{self.decimal_digits} decimal digits"
                )
            return f"{sign}{self.integer_digits} digits"
        return f"{self.chars} characters"

    @property
    def digits(self) -> int:
        return self.integer_digits + self.decimal_digits

    def _numeric_to_numeric_losses(self, receiver: Capacity) -> list[str]:
        lost: list[str] = []
        if receiver.integer_digits < self.integer_digits:
            lost.append("high-order digits")
        if receiver.decimal_digits < self.decimal_digits:
            lost.append("decimal places")
        if self.signed and not receiver.signed:
            lost.append("sign")
        return lost

    def _numeric_to_char_losses(self, receiver: Capacity) -> list[str]:
        # A numeric value moved to an alphanumeric item is its digits.
        lost: list[str] = []
        if receiver.chars < self.digits:
            lost.append("characters")
        if not receiver.group:
            # An elementary receiver gets the digits only: the sign is
            # lost (#765), and a noninteger sender makes the MOVE itself
            # invalid (IBM, GnuCOBOL: "invalid MOVE statement", #822).
            # A group receiver copies the bytes as they are.
            if self.signed:
                lost.append("sign")
            if self.decimal_digits:
                lost.append(INVALID_MOVE)
        return lost

    def losses(self, receiver: Capacity) -> list[str]:
        """What part of a value this capacity holds *receiver* cannot keep
        (MOVE rules: numeric aligns on the decimal point, alphanumeric on
        the left)."""
        if self.numeric and receiver.numeric:
            return self._numeric_to_numeric_losses(receiver)
        if self.numeric:
            return self._numeric_to_char_losses(receiver)
        if receiver.numeric:
            return ["high-order digits"] if receiver.integer_digits < self.chars else []
        return ["characters"] if receiver.chars < self.chars else []

    def through(self, receiver: Capacity) -> Capacity:
        """What of a value this capacity holds is left once it has passed
        through *receiver*."""
        if self.numeric and receiver.numeric:
            return Capacity(
                True,
                min(self.integer_digits, receiver.integer_digits),
                min(self.decimal_digits, receiver.decimal_digits),
                signed=self.signed and receiver.signed,
            )
        if self.numeric:
            return Capacity(False, chars=min(self.digits, receiver.chars))
        if receiver.numeric:
            return Capacity(True, min(self.chars, receiver.integer_digits))
        return Capacity(False, chars=min(self.chars, receiver.chars))


def capacity_of(
    picture: str | None,
    usage: str | None,
    length: int | None,
    is_group: bool,
    *,
    decimal_point_is_comma: bool = False,
) -> Capacity | None:
    """The capacity of an item from its PICTURE / USAGE (a group holds its
    bytes as characters); None when it cannot be known."""
    if is_group:
        return Capacity(False, chars=int(length or 0), group=True) if length else None
    if str(usage or "").upper() in _FLOAT_OR_POINTER or not picture:
        return None
    clause = PictureClause(
        normalize_picture(picture),
        SourceLocation(0, 0),
        decimal_point_is_comma=decimal_point_is_comma,
    )
    if not clause.is_valid and clause.size is None:
        return None
    if clause.is_alphanumeric_edited or clause.integer_digits is None:
        chars = clause.size or 0
        if clause.is_national:
            chars //= 2
        if clause.utf8_characters is not None:
            chars = clause.utf8_characters
        return Capacity(False, chars=chars) if chars else None
    return Capacity(
        True,
        max(0, clause.integer_digits),
        max(0, clause.decimal_digits or 0),
        signed=clause.is_signed
        or (clause.is_numeric_edited and _edited_sign(clause.pattern or "")),
    )


def _edited_sign(pattern: str) -> bool:
    """True when a numeric-edited PICTURE shows a sign (``+``, ``-``, ``CR``,
    ``DB``); ``ZZ,ZZ9`` drops it (#757)."""
    upper = pattern.upper()
    return "+" in upper or "-" in upper or "CR" in upper or "DB" in upper


def _byte_size(
    picture: str, usage: str | None, *, decimal_point_is_comma: bool = False
) -> int | None:
    clause = PictureClause(
        normalize_picture(picture),
        SourceLocation(0, 0),
        decimal_point_is_comma=decimal_point_is_comma,
    )
    if clause.size is None:
        return None
    return storage_size(
        usage,
        picture_size=clause.size,
        total_digits=clause.total_digits,
        is_signed=clause.is_signed,
        national_picture=clause.is_national,
    )


def _aliased(hit: ImpactHit) -> bool:
    """True when the path passes a REDEFINES: the field shares storage rather
    than receiving a value, which is a layout question (see
    ``FieldWideningAnalyzer._layout``). An ``occurrence`` hop (``T.A`` ->
    ``T.A(2)``) is no alias: it is the same field at one subscript, and what
    that reference feeds receives the value (#759)."""
    return any(hop.kind == "redefines" for hop in hit.path)


def _under(qname: str, group: str) -> bool:
    """True when item *qname* is *group* or lies under it."""
    return qname == group or qname.startswith(group + ".")


def _common_group(qnames: list[str]) -> str:
    """The longest qualified name every one of *qnames* is or lies under."""
    parts = [_base(q).split(".") for q in qnames]
    common: list[str] = []
    for level in zip(*parts, strict=False):
        if len(set(level)) != 1:
            break
        common.append(level[0])
    return ".".join(common)


def _base(node: str) -> str:
    """An item key without its literal subscripts: ``T.A(2)`` -> ``T.A``."""
    return _SUBSCRIPT_RE.sub("", node)


# --------------------------------------------------------------------------
# Report shapes
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class WideningFinding:
    """One place the change breaks, or has to be repeated."""

    kind: str
    severity: str
    program: str | None
    field: str
    message: str
    line: int = 0
    statement: str = ""
    #: The receiver could not hold the *old* value either: the change does
    #: not make it worse in kind, only in size.
    pre_existing: bool = False
    #: How sure the value path is (``exact`` / ``overlap`` / ``candidate``
    #: / ``opaque``, the lineage graph's own grading).
    confidence: str = "exact"
    path: tuple[Hop, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "kind": self.kind,
            "severity": self.severity,
            "program": self.program,
            "field": self.field,
            "message": self.message,
            "line": self.line,
            "statement": self.statement,
            "pre_existing": self.pre_existing,
            "confidence": self.confidence,
        }
        if self.path:
            data["path"] = [hop.to_dict() for hop in self.path]
        return data


@dataclass
class WideningReport:
    field: str
    new_picture: str
    new_usage: str | None
    #: One entry per field the name matched: program, qualified name, old
    #: and new PICTURE / USAGE, bytes before and after.
    starts: list[dict[str, Any]] = dataclasses.field(default_factory=list)
    findings: list[WideningFinding] = dataclasses.field(default_factory=list)
    #: Fields the value reaches whose capacity could not be judged.
    unchecked: list[str] = dataclasses.field(default_factory=list)
    caveats: list[str] = dataclasses.field(default_factory=list)
    start_found: bool = True
    #: The short answer (:func:`impact_summary`): programs to change and to
    #: recompile, records and files that resize, jobs to rerun.
    impact: dict[str, Any] = dataclasses.field(default_factory=dict)

    def worst_severity(self) -> str | None:
        for severity in SEVERITIES:
            if any(f.severity == severity for f in self.findings):
                return severity
        return None

    @property
    def programs(self) -> list[str]:
        return sorted({f.program for f in self.findings if f.program})

    def to_dict(self) -> dict[str, Any]:
        counts = {s: sum(f.severity == s for f in self.findings) for s in SEVERITIES}
        return {
            "widening_version": WIDENING_VERSION,
            "field": self.field,
            "new_picture": self.new_picture,
            "new_usage": self.new_usage,
            "start_found": self.start_found,
            "starts": self.starts,
            "programs": self.programs,
            "summary": {"findings": len(self.findings), **counts},
            "impact": dict(self.impact),
            "findings": [f.to_dict() for f in self.findings],
            "unchecked": list(self.unchecked),
            "caveats": list(self.caveats),
        }

    def to_text(self) -> str:
        return widening_text(self.to_dict())


def _named(names: Sequence[str], limit: int = 20) -> str:
    """`` (n): A, B, ...`` for a list a summary line names."""
    shown = ", ".join(names[:limit])
    more = f", and {len(names) - limit} more" if len(names) > limit else ""
    return f" ({len(names)}): {shown}{more}" if names else ": none"


def _summary_lines(impact: dict[str, Any]) -> list[str]:
    """The ``Summary:`` block of :func:`widening_text`."""
    lines = [
        "Summary:",
        f"  programs to change{_named(impact.get('change') or [])}",
        f"  programs to recompile{_named(impact.get('recompile') or [])}",
    ]
    for record in impact.get("records") or []:
        lines.append(
            f"  record {record['record']}: {record['old_bytes']} -> "
            f"{record['new_bytes']} bytes in {len(record['programs'])} program(s)"
        )
    for file in impact.get("files") or []:
        datasets = ", ".join(file["datasets"])
        lines.append(
            f"  file {file['program']} DD {file['ddname']}: record length changes"
            + (f" ({datasets})" if datasets else "")
        )
    jobs = impact.get("jobs")
    if jobs is None:
        lines.append("  jobs to rerun: not checked (no JCL was given: --jcl)")
    else:
        lines.append(f"  jobs to rerun{_named(jobs)}")
    if "tests" in impact:
        lines.append(f"  tests to rerun{_named(impact['tests'])}")
    return lines


def _start_lines(starts: Sequence[dict[str, Any]]) -> list[str]:
    """One line per changed declaration; the programs that share one (the
    same copybook) are named on it."""
    groups: dict[tuple[Any, ...], list[str]] = {}
    for start in starts:
        key = (
            start["qualified_name"],
            start["old_picture"],
            start["old_bytes"],
            start["new_picture"],
            start["new_bytes"],
        )
        groups.setdefault(key, []).append(str(start["program"]))
    lines = []
    for (qname, old, old_bytes, new, new_bytes), programs in groups.items():
        change = f"PIC {old} ({old_bytes} bytes) -> PIC {new} ({new_bytes} bytes)"
        if len(programs) == 1:
            lines.append(f"  {programs[0]}:{qname}  {change}")
        else:
            lines.append(f"  {qname}  {change} in {len(programs)} programs")
    return lines


def _finding_lines(findings: Sequence[dict[str, Any]]) -> list[str]:
    """Two lines per finding; findings that differ only in the program are
    told once, with the programs named."""
    groups: dict[tuple[Any, ...], list[str]] = {}
    for finding in findings:
        key = (
            finding["severity"],
            finding["kind"],
            finding["field"],
            finding.get("line") or 0,
            bool(finding.get("pre_existing")),
            finding["message"],
        )
        groups.setdefault(key, []).append(str(finding.get("program") or ""))
    lines = []
    for (severity, kind, name, line, pre_existing, message), programs in groups.items():
        at = f" (line {line})" if line else ""
        tag = " [pre-existing]" if pre_existing else ""
        if len(programs) > 1:
            where = f"  in {len(programs)} programs: {', '.join(programs)}"
            lines.append(f"{severity.upper():7} {kind:12} {name}{at}{tag}{where}")
        else:
            where = f"{programs[0]}:" if programs[0] else ""
            lines.append(f"{severity.upper():7} {kind:12} {where}{name}{at}{tag}")
        lines.append(f"        {message}")
    return lines


def widening_text(data: dict[str, Any]) -> str:
    """The text form of a :meth:`WideningReport.to_dict`: the summary first,
    then each finding once."""
    lines = [f"{data['field']} -> PIC {data['new_picture']}"]
    lines += _start_lines(data.get("starts") or [])
    if not data.get("start_found", True):
        lines.append("  no such field in any report")
    if data.get("impact"):
        lines += _summary_lines(data["impact"])
    findings = data.get("findings") or []
    if not findings:
        lines.append("No findings.")
    lines += _finding_lines(findings)
    if data.get("unchecked"):
        lines.append("Unchecked:")
        lines += [f"  - {u}" for u in data["unchecked"]]
    lines.extend(caveats_text(data.get("caveats") or []))
    return "\n".join(lines) + "\n"


def _changes(start: dict[str, Any]) -> bool:
    """Whether a start's new PICTURE or USAGE differs from its old one."""
    old_pic = normalize_picture(str(start.get("old_picture") or ""))
    old_usage = str(start.get("old_usage") or "").upper()
    new_usage = str(start.get("new_usage") or "").upper()
    return old_pic != str(start.get("new_picture") or "") or old_usage != new_usage


def impact_summary(
    report: WideningReport,
    records: dict[tuple[str, int, int], set[str]],
    bindings: Sequence[DatasetBinding],
) -> dict[str, Any]:
    """The short answer to "what does this change touch": the programs whose
    code must change (a finding the change causes, above info), those to
    recompile (they declare the field, or must change), each record that
    changes size, each file whose record length changes, and the jobs
    running a program to recompile (``None`` when no JCL bound any)."""
    change = sorted(
        {
            f.program
            for f in report.findings
            if f.program and not f.pre_existing and f.severity != "info"
        }
    )
    # a start whose PICTURE and USAGE stay as they are changes nothing:
    # `--to` its own PICTURE recompiles nothing
    recompile = sorted(
        {str(s["program"]) for s in report.starts if _changes(s)} | set(change)
    )
    files = []
    for finding in report.findings:
        if not finding.field.startswith("file:") or not finding.program:
            continue
        ddname = finding.field[len("file:") :]
        files.append(
            {
                "program": finding.program,
                "ddname": ddname,
                "datasets": sorted(
                    {
                        normalize_dataset(b.dataset, b.job)
                        for b in bindings
                        if b.program.upper() == finding.program
                        and b.ddname.upper() == ddname
                    }
                ),
            }
        )
    jobs = sorted(
        {b.job.upper() for b in bindings if b.job and b.program.upper() in recompile}
    )
    return {
        "change": change,
        "recompile": recompile,
        "records": [
            {
                "record": record,
                "old_bytes": old,
                "new_bytes": new,
                "programs": sorted(programs),
            }
            for (record, old, new), programs in sorted(records.items())
        ],
        "files": files,
        "jobs": jobs if bindings else None,
    }


# --------------------------------------------------------------------------
# Analyzer
# --------------------------------------------------------------------------


@dataclass
class _Start:
    program: str
    qname: str
    item: dict[str, Any]
    old: Capacity
    new: Capacity
    old_bytes: int
    new_bytes: int

    @property
    def delta(self) -> int:
        return self.new_bytes - self.old_bytes


def _window_problem(
    start: _Start, offset: int, length: int | None, shown: str
) -> tuple[str, str] | None:
    """(severity, message) for a literal window on the start field the change
    breaks, or None."""
    old, new = start.old_bytes, start.new_bytes
    if offset >= new or (length is not None and offset + length > new):
        return (
            "error",
            f"{shown} reaches past the end of the new {new}-byte field: a "
            "literal reference modifier out of range does not compile",
        )
    if start.delta == 0:
        return None
    old_len = length if length is not None else old - offset
    new_len = length if length is not None else new - offset
    whole_old = offset == 0 and old_len == old
    if whole_old and new_len == new:
        return None
    if whole_old:
        return (
            "warning",
            f"{shown} covered the whole old value; it now covers {new_len} of "
            f"{new} bytes",
        )
    if start.old.numeric:
        return (
            "warning",
            f"{shown} selects different digits: a number's digits are "
            f"right-aligned, so a {start.delta:+d}-byte change moves every position",
        )
    if length is None:
        return ("warning", f"{shown} now selects {new_len} bytes instead of {old_len}")
    return None


def _window_capacities(
    start: _Start, window: tuple[int | None, int | None] | None
) -> tuple[Capacity, Capacity] | None | str:
    """The (old, new) capacity a reference-modified use of the start moves:
    its window's bytes. None for a use of the whole field; ``"skip"`` for a
    window :meth:`FieldWideningAnalyzer._refmods` reports instead (a
    non-literal start, or a window past the new end)."""
    if window is None:
        return None
    offset, length = window
    if offset is None or offset >= start.new_bytes:
        return "skip"
    if length is not None and offset + length > start.new_bytes:
        return "skip"
    old_len = length if length is not None else start.old_bytes - offset
    new_len = length if length is not None else start.new_bytes - offset
    return Capacity(False, chars=old_len), Capacity(False, chars=new_len)


class FieldWideningAnalyzer:
    """Checks one PICTURE change against a :class:`LineageGraph`."""

    def __init__(self, graph: LineageGraph) -> None:
        self.graph = graph
        self._items: dict[str, dict[str, dict[str, Any]]] = {
            program: {
                str(item["qualified_name"]).upper(): item
                for item in data.get("items") or []
            }
            for program, data in graph.reports.items()
        }

    # -- entry point -------------------------------------------------------

    def analyze(
        self,
        field_name: str,
        new_picture: str,
        program: str | Sequence[str] | None = None,
        new_usage: str | None = None,
        depth: int | None = None,
    ) -> WideningReport:
        """Check changing *field_name* (in *program*, or every program
        declaring it) to ``PIC new_picture`` (and ``USAGE new_usage``, when
        given; otherwise its own usage is kept)."""
        picture = normalize_picture(new_picture)
        report = WideningReport(field_name.upper(), picture, new_usage)
        programs = [program] if isinstance(program, str) else program
        _groups, matched = self.graph._start_groups(field_name, programs)
        if not matched:
            report.start_found = False
            report.caveats.append(f"{field_name.upper()}: no such field in any report")
            return report
        seen: set[tuple[str | None, str, str, int]] = set()
        records: dict[tuple[str, int, int], set[str]] = {}
        for prog in sorted(matched):
            for qname in sorted(set(matched[prog])):
                start = self._start(prog, qname, picture, new_usage, report)
                if start is None:
                    continue
                report.starts.append(
                    {
                        "program": prog,
                        "qualified_name": qname,
                        "old_picture": start.item.get("picture"),
                        "old_usage": start.item.get("usage"),
                        "new_picture": picture,
                        "new_usage": new_usage or start.item.get("usage"),
                        "old_capacity": start.old.describe(),
                        "new_capacity": start.new.describe(),
                        "old_bytes": start.old_bytes,
                        "new_bytes": start.new_bytes,
                    }
                )
                if start.delta:
                    records.setdefault(self._record_size(start), set()).add(prog)
                for finding in self._check(start, depth, report):
                    key = (
                        finding.program,
                        finding.field,
                        finding.kind,
                        finding.line if finding.kind == "refmod" else 0,
                    )
                    if key not in seen:
                        seen.add(key)
                        report.findings.append(finding)
        if len(report.starts) > 1:
            report.caveats.append(
                f"{field_name.upper()} matches {len(report.starts)} fields; each is "
                "checked as if it were changed the same way (qualify with OF, or "
                "name --program, to check one)"
            )
        report.findings.sort(
            key=lambda f: (
                SEVERITIES.index(f.severity),
                f.kind,
                f.program or "",
                f.field,
                f.line,
            )
        )
        report.unchecked = sorted(set(report.unchecked))
        report.impact = impact_summary(report, records, self.graph.bindings)
        return report

    def _record_size(self, start: _Start) -> tuple[str, int, int]:
        """The start's record, its length today and after the change."""
        items = self._items[start.program]
        record = str(start.item.get("record") or start.qname).upper()
        old_len = int(items.get(record, {}).get("length") or 0)
        return record, old_len, old_len + start.delta * self._occurrences(start, items)

    def _decimal_point_is_comma(
        self, program: str, item: dict[str, Any] | None = None
    ) -> bool:
        """Whether *program* (or *item* specifically) declared ``DECIMAL-POINT IS COMMA``."""
        if item and item.get("decimal_point_is_comma"):
            return True
        return bool(
            (self.graph.reports.get(program) or {}).get("decimal_point_is_comma")
        )

    def _start(
        self,
        program: str,
        qname: str,
        picture: str,
        new_usage: str | None,
        report: WideningReport,
    ) -> _Start | None:
        item = self._items.get(program, {}).get(qname)
        if item is None:
            return None
        if item.get("is_group"):
            report.caveats.append(
                f"{program}:{qname} is a group item: only an elementary item's "
                "PICTURE can change; name one of its fields"
            )
            return None
        old_picture = item.get("picture")
        usage = new_usage or item.get("usage")
        comma = self._decimal_point_is_comma(program, item)
        old = capacity_of(
            old_picture,
            item.get("usage"),
            item.get("length"),
            False,
            decimal_point_is_comma=comma,
        )
        new = capacity_of(picture, usage, None, False, decimal_point_is_comma=comma)
        new_bytes = _byte_size(picture, usage, decimal_point_is_comma=comma)
        if new is None or new_bytes is None:
            report.caveats.append(f"PIC {picture}: not a PICTURE this check can size")
            return None
        if old is None or not old_picture:
            report.caveats.append(
                f"{program}:{qname} has no PICTURE in its lineage report (a report "
                "stored before PICTUREs were recorded, or a floating-point or "
                "pointer item): not checked"
            )
            return None
        old_bytes = _byte_size(
            str(old_picture), item.get("usage"), decimal_point_is_comma=comma
        )
        return _Start(
            program,
            qname,
            item,
            old,
            new,
            old_bytes if old_bytes is not None else int(item.get("length") or 0),
            new_bytes,
        )

    # -- checks ------------------------------------------------------------

    def _check(
        self, start: _Start, depth: int | None, report: WideningReport
    ) -> list[WideningFinding]:
        findings: list[WideningFinding] = []
        forward = self.graph.impact(start.qname, start.program, "forward", depth)
        for caveat in forward.caveats:
            if caveat not in report.caveats:
                report.caveats.append(caveat)
        findings += self._truncations(start, forward.hits, report)
        if start.old.losses(start.new):
            # Narrower in some way: what feeds the field may now be cut.
            backward = self.graph.impact(start.qname, start.program, "backward", depth)
            findings += self._narrowings(start, backward.hits, report)
        for hit in forward.hits:
            if hit.node_kind == "table":
                findings.append(
                    WideningFinding(
                        "column",
                        "warning",
                        None,
                        hit.field,
                        f"the value is stored in DB2 column {hit.field}: check its "
                        f"column type holds {start.new.describe()} and regenerate "
                        "the DCLGEN",
                        *self._at(hit.path),
                        confidence=hit.confidence,
                        path=hit.path,
                    )
                )
        if start.delta:
            findings += self._layout(start)
        findings += self._same_layout(start)
        findings += self._refmods(start, report)
        return findings

    def _refmods(self, start: _Start, report: WideningReport) -> list[WideningFinding]:
        """Each reference modifier on the start field itself, judged against
        the new length (#223): a literal window past the new end does not
        compile; one that covered the whole value, or a numeric field's
        right-aligned digits, now selects other bytes."""
        found: list[WideningFinding] = []
        seen: set[tuple[int, str]] = set()
        edges = (self.graph.reports.get(start.program) or {}).get("edges") or []
        for edge in edges:
            for side in ("source", "target"):
                node = edge.get(side) or {}
                if node.get("kind") != ITEM:
                    continue
                if str(node.get("name")).upper() != start.qname:
                    continue
                window = window_from_dict(edge.get(f"{side}_window"))
                if window is None:
                    continue
                origin = edge.get("origin") or {}
                line = int(origin.get("line") or edge.get("line") or 0)
                offset, length = window
                shown = (
                    f"{start.qname}({'' if offset is None else offset + 1}:"
                    f"{'' if length is None else length})"
                )
                if (line, shown) in seen:
                    continue
                seen.add((line, shown))
                if offset is None:
                    report.unchecked.append(
                        f"{start.program}:{shown} (line {line}): reference modifier "
                        "with a non-literal start; not checked against the new length"
                    )
                    continue
                problem = _window_problem(start, offset, length, shown)
                if problem is None:
                    continue
                found.append(
                    WideningFinding(
                        "refmod",
                        problem[0],
                        start.program,
                        start.qname,
                        problem[1],
                        line,
                        str(edge.get("statement") or ""),
                    )
                )
        return found

    @staticmethod
    def _at(path: Sequence[Hop]) -> tuple[int, str]:
        for hop in reversed(path):
            if hop.line:
                return hop.line, hop.statement
        return 0, ""

    def _capacity(self, program: str | None, node: str) -> Capacity | None | str:
        """The capacity of an item hop, ``None`` for a hop that is no item of a
        program in the graph (a port, a dataset, a table), or ``"?"`` when the
        item's capacity cannot be known."""
        if program is None:
            return None
        items = self._items.get(program)
        if items is None:
            return None
        item = items.get(node) or items.get(_SUBSCRIPT_RE.sub("", node))
        if item is None:
            return None
        cap = capacity_of(
            item.get("picture"),
            item.get("usage"),
            item.get("length"),
            bool(item.get("is_group")),
            decimal_point_is_comma=self._decimal_point_is_comma(program, item),
        )
        return "?" if cap is None else cap

    def _walk_truncation_path(
        self,
        start: _Start,
        hit: ImpactHit,
        carried_old: Capacity,
        carried_new: Capacity,
    ) -> tuple[Capacity, Capacity, Capacity | None | str]:
        previous: tuple[str | None, str] | None = None
        last: Capacity | None | str = None
        for hop in hit.path:
            here = (hop.program, _base(hop.node))
            if here == previous or here == (start.program, start.qname):
                continue
            previous = here
            cap = self._capacity(hop.program, hop.node)
            last = cap
            if hop is hit.path[-1] or here == (hit.program, _base(hit.field)):
                break
            if isinstance(cap, Capacity):
                carried_new = carried_new.through(cap)
                carried_old = carried_old.through(cap)
        return carried_old, carried_new, last

    def _truncation_finding(
        self,
        hit: ImpactHit,
        last: Capacity,
        carried_old: Capacity,
        carried_new: Capacity,
    ) -> WideningFinding | None:
        lost = carried_new.losses(last)
        if not lost:
            return None
        # Only what the old value kept is the change's doing.
        new_losses = [x for x in lost if x not in carried_old.losses(last)]
        pre_existing = not new_losses
        derived = hit.derived
        if pre_existing and _not_the_changes(hit):
            return None
        line, statement = self._at(hit.path)
        if pre_existing:
            severity = "info"
        elif new_losses == ["decimal places"] or derived or hit.confidence != "exact":
            severity = "warning"
        else:
            severity = "error"
        verb = "a value computed from it" if derived else "the value"
        message = (
            f"{verb} reaches a field holding {last.describe()}; the new "
            f"PICTURE carries {carried_new.describe()}: loses " + ", ".join(lost)
        )
        if pre_existing:
            message += " (it could not hold the old value either)"
        return WideningFinding(
            "truncation",
            severity,
            hit.program,
            hit.field,
            message,
            line,
            statement,
            pre_existing,
            hit.confidence,
            hit.path,
        )

    def _truncations(
        self, start: _Start, hits: list[ImpactHit], report: WideningReport
    ) -> list[WideningFinding]:
        found: list[WideningFinding] = []
        for hit in hits:
            if hit.node_kind != "item" or _aliased(hit):
                continue
            if (hit.program, _base(hit.field)) == (start.program, start.qname):
                continue  # the start itself, at one subscript
            # What of the new (and old) value survives up to the hit: a
            # reference-modified use moves its window, not the field (#223).
            windowed = _window_capacities(
                start, hit.path[0].source_window if hit.path else None
            )
            if windowed == "skip":
                continue
            carried_old, carried_new = (
                windowed if isinstance(windowed, tuple) else (start.old, start.new)
            )
            carried_old, carried_new, last = self._walk_truncation_path(
                start, hit, carried_old, carried_new
            )
            if last == "?":
                report.unchecked.append(
                    f"{hit.program}:{hit.field}: no PICTURE in its report"
                )
                continue
            if not isinstance(last, Capacity):
                continue
            if hit.path and hit.path[-1].confidence == "overlap" and not last.numeric:
                # Bytes laid over it by a MOVE to an enclosing group: a group
                # move, sign and decimal point included (#822).
                last = dataclasses.replace(last, group=True)
            finding = self._truncation_finding(hit, last, carried_old, carried_new)
            if finding is not None:
                found.append(finding)
        return found

    def _narrowings(
        self, start: _Start, hits: list[ImpactHit], report: WideningReport
    ) -> list[WideningFinding]:
        found: list[WideningFinding] = []
        flagged: set[tuple[str | None, str]] = set()
        # Nearest feeders first: one cut is reported where it happens.
        for hit in sorted(hits, key=lambda h: len(h.path)):
            if hit.node_kind != "item" or _aliased(hit):
                continue
            if (hit.program, _base(hit.field)) == (start.program, start.qname):
                continue
            cap = self._capacity(hit.program, hit.field)
            if cap == "?":
                report.unchecked.append(
                    f"{hit.program}:{hit.field}: no PICTURE in its report"
                )
                continue
            if not isinstance(cap, Capacity):
                continue
            if any((hop.program, hop.node) in flagged for hop in hit.path[:-1]):
                continue
            windowed = _window_capacities(
                start, hit.path[0].target_window if hit.path else None
            )
            if windowed == "skip":
                continue
            held_old, held_new = (
                windowed if isinstance(windowed, tuple) else (start.old, start.new)
            )
            carried = cap
            for hop in hit.path[:-1]:
                between = self._capacity(hop.program, hop.node)
                if isinstance(between, Capacity):
                    carried = carried.through(between)
            lost = carried.losses(held_new)
            if not lost:
                continue
            flagged.add((hit.program, hit.field))
            pre_existing = not [x for x in lost if x not in carried.losses(held_old)]
            if pre_existing and hit.derived:
                continue
            line, statement = self._at(hit.path)
            found.append(
                WideningFinding(
                    "truncation",
                    "info" if pre_existing else "warning" if hit.derived else "error",
                    hit.program,
                    hit.field,
                    f"feeds {start.qname} with {carried.describe()}; the new PICTURE "
                    f"holds {start.new.describe()}: loses " + ", ".join(lost),
                    line,
                    statement,
                    pre_existing,
                    hit.confidence,
                    hit.path,
                )
            )
        return found

    # -- layout ------------------------------------------------------------

    @staticmethod
    def _layout_shifted(
        start: _Start,
        items: dict[str, dict[str, Any]],
        record: str,
        size: str,
    ) -> list[WideningFinding]:
        offset = start.item.get("offset")
        end = (offset or 0) + start.old_bytes
        shifted = sorted(
            qname
            for qname, item in items.items()
            if item.get("record") == record
            and not item.get("is_group")
            and item.get("offset") is not None
            and offset is not None
            and item["offset"] >= end
        )
        if not shifted:
            return []
        return [
            WideningFinding(
                "layout",
                "info",
                start.program,
                record,
                f"{size}; {len(shifted)} field(s) after "
                f"{start.qname} move by {start.delta:+d} bytes: "
                + ", ".join(shifted[:8])
                + (" ..." if len(shifted) > 8 else ""),
            )
        ]

    def _layout_redefines(
        self,
        start: _Start,
        items: dict[str, dict[str, Any]],
        record: str,
        size: str,
    ) -> list[WideningFinding]:
        # REDEFINES over the record (or the record over another).
        found: list[WideningFinding] = []
        for qname, item in items.items():
            redefined = str(item.get("redefines") or "").upper()
            if not redefined:
                continue
            target = self._resolve_raw(items, redefined)
            if target is None:
                continue
            if target == record:
                other = qname  # another record over this one
            elif qname == record:
                other = target  # this record over another
            elif item.get("record") == record:
                # Inside the record: only a REDEFINES whose bytes hold the
                # changed field is out of step; one after it just shifts
                # with its target (#760).
                if _under(start.qname, qname):
                    other = target
                elif _under(start.qname, target):
                    other = qname
                else:
                    continue
            else:
                continue
            if other == record:
                continue
            found.append(
                WideningFinding(
                    "layout",
                    "warning",
                    start.program,
                    other,
                    f"{qname} REDEFINES {redefined}: {size}, and {other} still "
                    "describes the old layout of the same bytes",
                )
            )
        return found

    @staticmethod
    def _layout_overlays(
        program: str,
        items: dict[str, dict[str, Any]],
        data: dict[str, Any],
        record: str,
        size: str,
    ) -> list[WideningFinding]:
        # Group moves against another record.
        found: list[WideningFinding] = []
        for overlay in data.get("overlays") or []:
            src, tgt = str(overlay["source"]).upper(), str(overlay["target"]).upper()
            src_root = str(items.get(src, {}).get("record") or src)
            tgt_root = str(items.get(tgt, {}).get("record") or tgt)
            if record not in (src_root, tgt_root):
                continue
            other = tgt if src_root == record else src
            line = int((overlay.get("origin") or {}).get("line") or overlay["line"])
            found.append(
                WideningFinding(
                    "layout",
                    "warning",
                    program,
                    other,
                    f"{_overlay_words(str(overlay['statement']), src, tgt)} pairs "
                    "bytes by position: "
                    f"{size}, so the fields of {other} after the change no longer "
                    "line up unless it changes too",
                    line,
                    str(overlay["statement"]),
                )
            )
        return found

    def _layout(self, start: _Start) -> list[WideningFinding]:
        """Every layout that meets the start's record byte for byte."""
        program, items = start.program, self._items[start.program]
        data = self.graph.reports[program]
        record, old_len, new_len = self._record_size(start)
        grow = "grows" if start.delta > 0 else "shrinks"
        size = f"{record} {grow} from {old_len} to {new_len} bytes"
        found = self._layout_shifted(start, items, record, size)
        found += self._layout_redefines(start, items, record, size)
        found += self._layout_overlays(program, items, data, record, size)
        found += self._interfaces(start, record, size)
        return found

    @staticmethod
    def _occurrences(start: _Start, items: dict[str, dict[str, Any]]) -> int:
        """How many times the start's bytes repeat in its record (OCCURS on
        it or an enclosing group)."""
        count = 1
        name = start.qname
        while True:
            item = items.get(name)
            if item is None:
                break
            count *= int(item.get("occurs") or 1)
            if "." not in name:
                break
            name = name.rsplit(".", 1)[0]
        return count

    @staticmethod
    def _resolve_raw(items: dict[str, dict[str, Any]], raw: str) -> str | None:
        if raw in items:
            return raw
        for qname, item in items.items():
            if str(item.get("name") or "").upper() == raw:
                return qname
        return None

    def _record_ports(self, start: _Start, record: str) -> dict[tuple[str, str], str]:
        """(port kind, port key) -> the item passed, of every file / CALL /
        LINKAGE port a field of *record* meets in the start's program.

        A file port takes the whole record, so any field of it counts. A CALL
        or LINKAGE argument is passed by its own address and length: only one
        whose bytes hold the changed field changes for the other side. A field
        before or after it in the same record (``CALL X USING ORD-CUST-ID``
        when ``ORD-AMOUNT`` widens) keeps its own layout."""
        program = start.program
        items = self._items.get(program, {})
        met: dict[tuple[str, str], list[dict[str, Any]]] = {}
        for edge in self.graph.reports[program].get("edges") or []:
            for side, other in (("source", "target"), ("target", "source")):
                node, port = edge[side], edge[other]
                if node["kind"] != ITEM or port["kind"] not in (
                    PORT_FILE,
                    PORT_CALL,
                    PORT_LINKAGE,
                ):
                    continue
                item = items.get(str(node["name"]).upper()) or items.get(
                    _SUBSCRIPT_RE.sub("", str(node["name"]).upper())
                )
                if item is not None and item.get("record") == record:
                    met.setdefault((port["kind"], str(port["name"])), []).append(item)
        ports: dict[tuple[str, str], str] = {}
        for key, pieces in met.items():
            if key[0] != PORT_FILE and not any(
                self._holds(start, item) for item in pieces
            ):
                continue
            # The argument is the group around every piece that meets the
            # port (edges run per elementary item): REC when REC is passed.
            names = [str(i.get("qualified_name") or record).upper() for i in pieces]
            ports[key] = _common_group(names) or record
        return ports

    @staticmethod
    def _holds(start: _Start, item: dict[str, Any]) -> bool:
        """True when *item*'s bytes include the start's (old) bytes: the item
        is the start or a group around it, or (by offset) a REDEFINES over
        them. Without offsets, only the name decides."""
        qname = str(item.get("qualified_name") or "").upper()
        if qname and _under(start.qname, qname):
            return True
        offset, length = item.get("offset"), item.get("length")
        start_offset = start.item.get("offset")
        if offset is None or length is None or start_offset is None:
            return not qname
        return bool(
            int(offset) < int(start_offset) + start.old_bytes
            and int(start_offset) < int(offset) + int(length)
        )

    def _interfaces(
        self, start: _Start, record: str, size: str
    ) -> list[WideningFinding]:
        found: list[WideningFinding] = []
        program = start.program
        for (kind, key), argument in sorted(self._record_ports(start, record).items()):
            if kind == PORT_FILE:
                datasets = sorted(
                    {
                        normalize_dataset(b.dataset, b.job)
                        for b in self.graph.bindings
                        if b.program.upper() == program and b.ddname.upper() == key
                    }
                )
                found.append(
                    WideningFinding(
                        "layout",
                        "warning",
                        program,
                        f"file:{key}",
                        f"{record} is a record of DD {key}: {size}, so the file's "
                        "record length (LRECL) changes"
                        + (f"; dataset {', '.join(datasets)}" if datasets else ""),
                    )
                )
                for dataset in datasets:
                    for other in sorted(
                        {
                            b.program.upper()
                            for b in self.graph.bindings
                            if normalize_dataset(b.dataset, b.job) == dataset
                            and b.program.upper() != program
                        }
                    ):
                        found.append(
                            WideningFinding(
                                "layout",
                                "error",
                                other,
                                f"dataset:{dataset}",
                                f"also reads or writes {dataset}, whose records "
                                f"{program} now lays out differently ({size}): its "
                                "record layout must change in step",
                            )
                        )
            elif kind == PORT_CALL:
                callee, _, position = key.rpartition("#")
                found.append(
                    WideningFinding(
                        "layout",
                        "warning",
                        program,
                        f"call:{key}",
                        (
                            (
                                f"{record} is passed as argument {position} of CALL "
                                f"{callee}: {size}; the callee's LINKAGE record must "
                                "change too, or it reads the fields after the change "
                                "at their old offsets"
                            )
                            if argument == record
                            else (
                                f"{argument} is passed as argument {position} of CALL "
                                f"{callee} and "
                                + (
                                    ""
                                    if argument == start.qname
                                    else f"holds {start.qname}, which "
                                )
                                + f"{'grows' if start.delta > 0 else 'shrinks'} by "
                                f"{start.delta:+d} bytes; the callee's LINKAGE item "
                                "must change too"
                            )
                        ),
                    )
                )
                for owner, callee_record in self._linkage_records(key):
                    found.append(
                        WideningFinding(
                            "layout",
                            "warning",
                            owner,
                            callee_record,
                            f"LINKAGE parameter {position}, passed {record} by "
                            f"{program}: {size}, and {callee_record} still "
                            "describes the old layout",
                        )
                    )
            elif kind == PORT_LINKAGE:
                entry, _, position = key.rpartition("#")
                for caller, argument in self._callers(program, key):
                    found.append(
                        WideningFinding(
                            "layout",
                            "error",
                            caller,
                            argument,
                            f"passes argument {position} to {entry}, whose "
                            f"LINKAGE record {record} {size.split(' ', 1)[1]}: "
                            "the callee now addresses bytes past the argument "
                            "unless the caller's record changes too",
                        )
                    )
        return found

    def _linkage_records(self, port_key: str) -> list[tuple[str, str]]:
        """(program, LINKAGE record) of every program whose entry point
        *port_key* (``NAME#n``: a PROGRAM-ID or an ENTRY name) receives, so
        a CALL of an ENTRY finds the record the ENTRY's USING names (#761)."""
        out: set[tuple[str, str]] = set()
        wanted = port_key.upper()
        for program, data in self.graph.reports.items():
            items = self._items[program]
            for edge in data.get("edges") or []:
                port, node = edge["source"], edge["target"]
                if (
                    port["kind"] == PORT_LINKAGE
                    and str(port["name"]).upper() == wanted
                    and node["kind"] == ITEM
                ):
                    item = items.get(str(node["name"]).upper())
                    if item is not None:
                        out.add((program, str(item.get("record") or node["name"])))
        return sorted(out)

    def _callers(self, program: str, port_key: str) -> list[tuple[str, str]]:
        """(caller, argument record) of every CALL in the graph passing the
        argument the LINKAGE port *port_key* (``NAME#n``, the PROGRAM-ID or
        an ENTRY name) receives."""
        out: set[tuple[str, str]] = set()
        wanted = port_key.upper()
        for caller, data in self.graph.reports.items():
            if caller == program:
                continue
            items = self._items[caller]
            for edge in data.get("edges") or []:
                node, port = edge["source"], edge["target"]
                if (
                    port["kind"] == PORT_CALL
                    and str(port["name"]).upper() == wanted
                    and node["kind"] == ITEM
                ):
                    name = str(node["name"]).upper()
                    item = items.get(name) or items.get(_base(name)) or {}
                    out.add((caller, str(item.get("record") or name)))
        return sorted(out)

    def _same_layout(self, start: _Start) -> list[WideningFinding]:
        """Other programs declaring the same field (the same qualified name
        and PICTURE): the same copybook, or a copy of it."""
        raw = _DUP_SUFFIX_RE.sub("", start.qname)
        found: list[WideningFinding] = []
        for program in sorted(self._items):
            if program == start.program:
                continue
            for qname, item in self._items[program].items():
                if _DUP_SUFFIX_RE.sub("", qname) != raw:
                    continue
                if normalize_picture(str(item.get("picture") or "")) != (
                    normalize_picture(str(start.item.get("picture") or ""))
                ):
                    continue
                found.append(
                    WideningFinding(
                        "same-layout",
                        "info",
                        program,
                        qname,
                        f"declares the same field with PIC {item.get('picture')} "
                        "(the same copybook, or a copy of it): change it there "
                        "too, or the programs disagree about the record",
                    )
                )
        return found


def _not_the_changes(hit: Any) -> bool:
    """Whether a pre-existing truncation at *hit* is left out: a computed
    value the old PICTURE already overflowed is the arithmetic's business (a
    rate, a running total), and a field reached through bytes a group MOVE /
    READ INTO / WRITE FROM lays over other fields is the record's layout
    (the ``layout`` finding), not a value the change now cuts."""
    return bool(hit.derived) or any(h.confidence == "overlap" for h in hit.path)
