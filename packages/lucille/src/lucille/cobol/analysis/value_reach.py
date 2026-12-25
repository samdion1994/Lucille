"""Which bytes a changed field can reach, in statement order (value reach).

``field_lineage`` and ``LineageGraph.impact`` answer "where can this field's
value go" without regard to order: a ``MOVE A TO B`` counts even when a
later ``MOVE ZERO TO B`` overwrites it before B is written, and a paragraph
that is never performed still moves values. That over-approximation is safe,
but on a program that shuffles a record through work fields it can list
twice the fields a run would change.

This module follows the program the way it runs: along the PERFORM-aware
control-flow graph of ``input_dependence`` (a PERFORM returns to its own
site), it keeps, per storage record, the set of *bytes* whose value depends
on the start field, and asks at every ``WRITE``/``REWRITE`` which output
bytes do. The question it answers: if the start field held another value,
which bytes of which written record could differ?

Transfer, per statement:

- ``MOVE`` between alphanumeric or group items copies byte for byte
  (padding with spaces is a constant); any other ``MOVE`` makes the whole
  target depend on the source when any source byte does, and otherwise
  clears it. A literal or figurative constant clears the target.
- ``COMPUTE`` and the ``GIVING`` forms replace their targets; ``ADD ...
  TO``, ``SUBTRACT ... FROM``, ``MULTIPLY ... BY`` and ``DIVIDE ... INTO``
  keep the target's own dependence and add their operands'. ``ON SIZE
  ERROR`` can leave the target unchanged, so the old dependence is kept.
- ``INITIALIZE`` clears the named elementary items (not FILLER, as the
  standard says); ``SET cond-name TO TRUE`` and ``ACCEPT`` clear their
  targets. ``STRING ... DELIMITED BY SIZE INTO`` an exactly placed text
  item fills it byte by byte; other ``STRING``, ``UNSTRING`` and
  ``INSPECT`` add to their targets without clearing what they leave
  untouched.
- ``EXEC SQL SELECT ... INTO``: the INTO host variables come from the
  database, so they depend on the start through the statement's other host
  variables (its WHERE keys); a SELECT that finds no row leaves them as they
  were, so their old dependence is kept.
- ``READ`` refills the file's record area: the start field's bytes when it
  is a field of that file's record, nothing otherwise (``INTO`` then moves
  the record). With ``AT END`` / ``INVALID KEY`` the old area may survive,
  so it is kept too. ``WRITE``/``REWRITE ... FROM`` move first, then the
  record's bytes are observed.
- A decision (``IF``, ``EVALUATE``, ``PERFORM UNTIL``, ``SEARCH``, ``GO TO
  DEPENDING``, ``ON SIZE ERROR``, ``ON OVERFLOW``) that reads a dependent
  byte makes every write up to its immediate post-dominator dependent
  (implicit flow); such decisions are listed, and the pass is repeated until
  no new decision turns dependent.
- Small WORKING-/LOCAL-STORAGE items with a known VALUE (flags, counters,
  subscripts) are followed as constants: a MOVE of a literal or a ``SET
  cond-name TO TRUE`` gives one a known value, any other write or paths
  meeting with different values make it unknown. An ``IF`` / ``EVALUATE``
  outcome the known values rule out is not followed, and an inline
  ``PERFORM VARYING`` the known values drive from start to end over plain
  data statements is followed one pass at a time.
- A subscript or reference modifier that is a literal, ``name +/- n`` or a
  known constant places its item exactly (one occurrence, those bytes).
  Any other one means every occurrence (or the whole item), read together
  and written by adding to them, never by clearing; so is a name that
  cannot be placed (ambiguous, or in a record whose layout is not exact),
  over its whole storage record. ``CALL`` and statements not listed above
  add to everything they write when they read a dependent byte, and say so
  in ``caveats``.

The analysis is exact by construction for what it follows (MOVE, arithmetic,
READ/WRITE, PERFORM order) and over-approximates everything else; the
caveats name what was over-approximated, so a short answer is never a
silent guess.

Example:
    ```python
    from lucille.cobol import parse_cobol
    from lucille.cobol.analysis.value_reach import ValueReachAnalyzer

    report = ValueReachAnalyzer().analyze(parse_cobol(source).ast, "IN-BAL")
    for write in report.writes:
        print(write.line, write.dd, [f.name for f in write.fields])
    ```
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Any

from .._literals import unquote_literal
from ..models.data_items import CobolDataItem
from ..models.program import CobolProgram, CobolSection
from ..models.sql_statements import ExecSQLStatement
from ..models.statements.arithmetic import ArithmeticStatement, ComputeStatement
from ..models.statements.call import CallStatement
from ..models.statements.control import (
    EvaluateStatement,
    GoStatement,
    IfStatement,
    PerformStatement,
    SearchStatement,
)
from ..models.statements.data import (
    InitializeStatement,
    InspectStatement,
    MoveStatement,
    SetStatement,
    StringStatement,
    UnstringStatement,
)
from ..models.statements.io import (
    IOAcceptStatement,
    IOReadStatement,
    IORewriteStatement,
    IOWriteStatement,
)
from ..models.statements.misc import SelectStatement
from ._files import record_to_file_map, same_record_area_groups
from ._values import (
    _FIGURATIVE_FILL,
    _NUM,
    _QUALIFIER_RE,
    _TEXT,
    MAX_DEPTH,
    UNKNOWN,
    ConditionDecider,
    _compare,
    _Field,
    _Layout,
    _longer_literal,
)
from .caveats import input_caveats, merge_caveats
from .input_dependence import (
    _READ_ONLY_TYPES,
    CLAUSE_OUTCOME_BASE,
    _alterations,
    _Builder,
    _Graph,
    _post_dominators,
    _Records,
    _region,
    _statement_tokens,
    _tokens,
    _when_groups,
)
from .move_type_checker import DataCategory, _classify_picture

#: Sections whose records are laid out byte by byte.
_SECTIONS = frozenset({"WORKING-STORAGE", "LOCAL-STORAGE", "FILE", "LINKAGE"})
#: Give up past this many worklist steps (per pass).
MAX_STEPS = 2_000_000
#: Rounds of "a decision turned dependent: run again" before giving up.
MAX_ROUNDS = 12

_QUOTED_RE = re.compile(r"\"(?:[^\"]|\"\")*\"|'(?:[^']|'')*'")
_WORD_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*")
_QUALIFIERS = frozenset({"OF", "IN"})

State = dict[str, int]  # storage root -> bit i set when byte i depends
#: Maps a line of the parsed (copybook-expanded) text to the file and line on
#: disk it came from, or None when it cannot tell.
Origin = Callable[[int], "tuple[str, int] | None"]
#: State keys starting with this hold a constant: "=NAME" -> the bytes of a
#: small item known to hold one value (see `_Pass.consts`), as an int.
_CONST = "="
#: Items up to this many bytes are tracked as constants (flags, subscripts).
_CONST_MAX = 8
#: Most iterations an inline PERFORM VARYING is unrolled for.
_MAX_UNROLL = 256
_REF_WORD_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*")
_SUB_TOKEN_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*|[+-]")

_DATA_CATEGORY_TO_INITIALIZE: dict[DataCategory, str] = {
    DataCategory.ALPHABETIC: "ALPHABETIC",
    DataCategory.ALPHANUMERIC: "ALPHANUMERIC",
    DataCategory.ALPHANUMERIC_EDITED: "ALPHANUMERIC-EDITED",
    DataCategory.NUMERIC: "NUMERIC",
    DataCategory.NUMERIC_EDITED: "NUMERIC-EDITED",
}


def _initialize_category(item: CobolDataItem) -> str | None:
    """COBOL ``INITIALIZE ... REPLACING`` category of elementary *item*, or
    ``None`` when its description cannot be classified."""
    usage = (item.usage or "").upper().replace("COMPUTATIONAL", "COMP")
    if usage in ("COMP-1", "COMP-2"):
        return "NUMERIC"
    if usage == "DISPLAY-1":
        return "DBCS"
    pic = item.picture_clause
    if pic is None:
        return None
    if pic.is_national_edited:
        return "NATIONAL-EDITED"
    if pic.is_national:
        return "NATIONAL"
    if pic.is_numeric_edited:
        return "NUMERIC-EDITED"
    if pic.is_alphanumeric_edited:
        return "ALPHANUMERIC-EDITED"
    if "G" in (pic.pattern or "").upper():
        return "DBCS"
    return _DATA_CATEGORY_TO_INITIALIZE.get(_classify_picture(pic))


def _normalize_init_category(cat: str) -> str:
    upper = cat.upper()
    return "DBCS" if upper == "EGCS" else upper


def _initialize_filter(
    stmt: InitializeStatement,
) -> tuple[frozenset[str], str | None] | None:
    """Category filter for a selective ``INITIALIZE``, or ``None`` when every
    eligible category is cleared (plain ``INITIALIZE`` or ``... TO DEFAULT``)."""
    if stmt.to_default or (not stmt.replacing_clauses and not stmt.to_value_category):
        return None
    replacing = frozenset(
        _normalize_init_category(cat)
        for clause in stmt.replacing_clauses
        for cat in [str(clause.get("category") or "")]
        if cat
    )
    to_value = (
        _normalize_init_category(stmt.to_value_category)
        if stmt.to_value_category
        else None
    )
    return replacing, to_value


def _leaf_initialized(
    item: CobolDataItem,
    replacing: frozenset[str],
    to_value: str | None,
) -> bool | None:
    """Whether *item* is cleared by a selective ``INITIALIZE``, or ``None``
    when its category cannot be classified."""
    has_value = item.value_clause is not None
    if to_value == "ALL" and has_value:
        return True
    need_cat = bool(replacing) or (to_value is not None and has_value)
    if not need_cat:
        return False
    cat = _initialize_category(item)
    if cat is None:
        return None
    return cat in replacing or (to_value is not None and has_value and cat == to_value)


# ---------------------------------------------------------------------------
# Report
# ---------------------------------------------------------------------------


@dataclass
class ReachedField:
    """One elementary item (or a whole record, when not laid out) that holds
    bytes depending on the start."""

    name: str
    qualified_name: str
    offset: int | None
    length: int | None
    #: True when only some of the item's bytes depend on the start.
    partial: bool = False

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "name": self.name,
            "qualified_name": self.qualified_name,
            "offset": self.offset,
            "length": self.length,
        }
        if self.partial:
            out["partial"] = True
        return out


@dataclass
class EvidenceStep:
    """One statement on a path from the start to a WRITE: it read a byte
    depending on the start (or loaded the start itself) and stored a
    dependent value into ``writes``."""

    line: int | None
    statement: str
    #: Names it read that depend on the start (the start's own name for the
    #: READ that loads it).
    reads: list[str]
    #: Items it stored a dependent value into.
    writes: list[str]
    #: The file on disk ``line`` counts in, when the caller gave an origin
    #: map (``analyze(origin=...)``); ``line`` is then that file's line.
    file: str | None = None

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"line": self.line}
        if self.file is not None:
            out["file"] = self.file
        out.update(statement=self.statement, reads=self.reads, writes=self.writes)
        return out

    def to_text(self) -> str:
        reads = ", ".join(self.reads) or "?"
        writes = ", ".join(self.writes) or "?"
        return f"{_where(self.file, self.line)}: {self.statement} {reads} -> {writes}"


def _where(file: str | None, line: int | None) -> str:
    return f"{file}:{line}" if file else f"line {line}"


@dataclass
class ReachedWrite:
    """A WRITE / REWRITE whose record can hold bytes depending on the start."""

    line: int | None
    verb: str
    record: str
    file: str | None
    dd: str | None
    fields: list[ReachedField]
    #: Byte ranges ``[start, end)`` of the record that depend on the start.
    ranges: list[tuple[int, int]]
    #: True when whether this statement runs at all depends on the start.
    controlled: bool = False
    #: One chain of statements, start first, that carries a dependent value
    #: into this record: the proof a reader can check line by line. Empty
    #: when no chain was found (the write is reached only through a
    #: decision, see ``controlled``, or through a statement not followed
    #: exactly).
    evidence: list[EvidenceStep] = field(default_factory=list)
    #: ``(file, line)`` on disk of the statement, when an origin map was given.
    origin: tuple[str, int] | None = None

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "line": self.line,
            "verb": self.verb,
            "record": self.record,
            "file": self.file,
            "dd": self.dd,
            "fields": [f.to_dict() for f in self.fields],
            "ranges": [list(r) for r in self.ranges],
        }
        if self.controlled:
            out["controlled"] = True
        if self.evidence:
            out["evidence"] = [e.to_dict() for e in self.evidence]
        if self.origin is not None:
            out["origin"] = {"file": self.origin[0], "line": self.origin[1]}
        return out


@dataclass
class DependentDecision:
    """A decision that reads a byte depending on the start (implicit flow)."""

    line: int | None
    kind: str
    reads: list[str]
    #: ``(file, line)`` on disk of the statement, when an origin map was given.
    origin: tuple[str, int] | None = None

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "line": self.line,
            "kind": self.kind,
            "reads": self.reads,
        }
        if self.origin is not None:
            out["origin"] = {"file": self.origin[0], "line": self.origin[1]}
        return out

    def where(self) -> str:
        """``file:line`` on disk when known, else ``line N`` of the parsed text."""
        if self.origin is not None:
            return f"{self.origin[0]}:{self.origin[1]}"
        return f"line {self.line}"


@dataclass
class ValueReachReport:
    """What :meth:`ValueReachAnalyzer.analyze` found."""

    start: str
    #: Where the start sits: ``{"record", "file", "dd", "offset", "length"}``.
    start_found: bool
    start_place: dict[str, Any] = field(default_factory=dict)
    writes: list[ReachedWrite] = field(default_factory=list)
    decisions: list[DependentDecision] = field(default_factory=list)
    #: Items of LINKAGE / EXTERNAL records that depend on the start when the
    #: program ends (what a caller sees).
    at_exit: list[ReachedField] = field(default_factory=list)
    caveats: list[str] = field(default_factory=list)
    incomplete: str | None = None
    #: When the start reaches no WRITE: why, as checkable statements (where
    #: the value went and where it was overwritten). Empty otherwise.
    explanation: list[str] = field(default_factory=list)

    def outputs(self) -> dict[str, list[ReachedField]]:
        """Per DD name (or file name), every field any WRITE of it reaches."""
        out: dict[str, dict[str, ReachedField]] = {}
        for write in self.writes:
            key = write.dd or write.file or write.record
            bucket = out.setdefault(key, {})
            for f in write.fields:
                bucket.setdefault(f.qualified_name, f)
        return {k: sorted(v.values(), key=_field_order) for k, v in out.items()}

    def output_ranges(self) -> dict[str, list[tuple[int, int]]]:
        """Per DD name (or file name), the union of the dependent byte ranges
        of every WRITE of it: what a program reading the dataset sees."""
        masks: dict[str, int] = {}
        for write in self.writes:
            key = write.dd or write.file or write.record
            for lo, hi in write.ranges:
                masks[key] = masks.get(key, 0) | (((1 << (hi - lo)) - 1) << lo)
        return {k: _ranges(m) for k, m in masks.items()}

    def to_dict(self) -> dict[str, Any]:
        return {
            "start": self.start,
            "start_found": self.start_found,
            "start_place": self.start_place,
            "writes": [w.to_dict() for w in self.writes],
            "outputs": {k: [f.to_dict() for f in v] for k, v in self.outputs().items()},
            "decisions": [d.to_dict() for d in self.decisions],
            "at_exit": [f.to_dict() for f in self.at_exit],
            "caveats": self.caveats,
            "incomplete": self.incomplete,
            **({"explanation": self.explanation} if self.explanation else {}),
        }


def _field_order(f: ReachedField) -> tuple[int, str]:
    return (f.offset if f.offset is not None else -1, f.qualified_name)


# ---------------------------------------------------------------------------
# Storage
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _Span:
    root: str
    mask: int
    field: _Field | None  # set when the name means exactly this item


class _Storage:
    """Byte layout of every record, with the records of one FD (or of one
    SAME RECORD AREA) folded onto one storage root."""

    def __init__(self, ast: CobolProgram, records: _Records) -> None:
        self.records = records
        self.layout = _Layout(ast, records, _SECTIONS)
        self.alias: dict[str, str] = {}
        self.file_of_root: dict[str, str] = {}
        self.root_of_file: dict[str, str] = {}
        self.dd_of_file: dict[str, str] = {}
        self.section_of: dict[str, str] = {}
        self.record_items: dict[str, list[CobolDataItem]] = {}
        self._index_files(ast)
        self.length: dict[str, int] = {}
        for root, size in self.layout.length.items():
            canon = self.canon(root)
            self.length[canon] = max(self.length.get(canon, 0), size)
        self.untracked = {self.canon(r) for r in self.layout.untracked}
        for r in self.untracked:
            self.length.pop(r, None)
        #: storage root -> [(field, qualified name)] of elementary items.
        self.leaves: dict[str, list[tuple[_Field, str]]] = {}
        self._leaf_masks: dict[int, int] = {}
        for f in self.layout.fields.values():
            root = self.canon(f.root)
            if root in self.untracked:
                continue
            if any(
                isinstance(c, CobolDataItem) and c.level != 77 for c in f.item.children
            ):
                continue
            self.leaves.setdefault(root, []).append((f, self.qualified(f.item)))
        for leaves in self.leaves.values():
            leaves.sort(key=lambda p: (p[0].offset, p[1]))

    def _index_files(self, ast: CobolProgram) -> None:
        self._index_section_records(ast)
        self._merge_same_record_areas(ast)
        self._index_select_dds(ast)

    def _index_section_records(self, ast: CobolProgram) -> None:
        data = ast.data_division
        if data is None:
            return
        record_file = record_to_file_map(ast)
        for section in data.sections:
            if not isinstance(section, CobolSection):
                continue
            kind = (section.section_name or "").upper()
            for item in section.data_items:
                root = self.records.root_of_item.get(id(item))
                if root is None:
                    continue
                self.section_of[root] = kind
                name = (item.name or "").upper()
                file_name = record_file.get(name) if kind == "FILE" else None
                if file_name:
                    canon = f"FD:{file_name}"
                    self.alias[root] = canon
                    self.section_of[canon] = kind
                    self.file_of_root[canon] = file_name
                    self.root_of_file.setdefault(file_name, canon)
                self.record_items.setdefault(self.canon(root), []).append(item)

    def _merge_same_record_areas(self, ast: CobolProgram) -> None:
        for group in same_record_area_groups(ast):
            members = [str(g).upper() for g in group]
            first = self.root_of_file.get(members[0])
            if first is None:
                continue
            for other in members[1:]:
                old = self.root_of_file.get(other)
                if old is None or old == first:
                    continue
                for root, canon in list(self.alias.items()):
                    if canon == old:
                        self.alias[root] = first
                self.record_items.setdefault(first, []).extend(
                    self.record_items.pop(old, [])
                )
                self.root_of_file[other] = first

    def _index_select_dds(self, ast: CobolProgram) -> None:
        for node in ast.traverse_depth_first():
            if isinstance(node, SelectStatement) and node.file_name:
                raw = (
                    node.assign_external_name
                    or node.assign_to
                    or node.assign_using
                    or node.file_name
                )
                self.dd_of_file[node.file_name.upper()] = _ddname(str(raw))

    def canon(self, root: str) -> str:
        return self.alias.get(root, root)

    def full(self, root: str) -> int:
        size = self.length.get(root)
        return (1 << size) - 1 if size else 1

    def qualified(self, item: CobolDataItem) -> str:
        names: list[str] = []
        node: CobolDataItem | None = item
        while node is not None:
            names.append((node.name or "FILLER").upper())
            node = self.layout.parent.get(id(node))
        return ".".join(reversed(names))

    def spans(self, name: str, value_of: Any = None) -> tuple[list[_Span], bool]:
        """The storage *name* means, and whether it is exactly one item
        (so a write to it replaces what was there). Subscripts and
        reference modifiers that are literals -- or names *value_of*
        (name -> int or None) knows the value of -- place the reference
        exactly; others widen it to every occurrence / the whole item."""
        text = name.strip()
        base, groups = _ref_parts(text)
        found = self.layout.resolve(base, allow_table=True) if base else None
        if found is None and base:
            found = self._conditional_variable(base)
        if found is not None and self.canon(found.root) not in self.untracked:
            root = self.canon(found.root)
            placed = self._place(found, groups, value_of)
            if placed is not None:
                offsets, length, kind, exact = placed
                mask = 0
                for off in offsets:
                    mask |= ((1 << length) - 1) << off
                if exact and len(offsets) == 1:
                    one = _Field(
                        found.root,
                        offsets[0],
                        length,
                        kind,
                        found.scale,
                        False,
                        found.item,
                    )
                    return [_Span(root, mask, one)], True
                return [_Span(root, mask, None)], False
        roots = sorted(
            {self.canon(r) for r in self.records.roots_of_name(base or text)}
        )
        return [_Span(r, self.full(r), None) for r in roots], False

    def _resolve_condition(self, name: str) -> tuple[Any, CobolDataItem] | None:
        """The ``(condition, parent_item)`` pair for a level-88 condition name
        (qualified or unqualified) when unambiguous, else None."""
        parts = [p.strip().upper() for p in _QUALIFIER_RE.split(name.strip())]
        if not parts:
            return None
        matches: list[tuple[Any, CobolDataItem]] = []
        for cond, item in self.layout.conditions.get(parts[0], []):
            quals = parts[1:]
            if quals and quals[0] == (item.name or "").upper():
                quals = quals[1:]  # ``COND OF VARIABLE``
            if self.layout._qualified_by(item, quals):
                matches.append((cond, item))
        return matches[0] if len(matches) == 1 else None

    def _conditional_variable(self, name: str) -> _Field | None:
        """The item a level-88 condition name *name* tests, when exactly one
        tracked item owns that condition name. Testing or setting a
        condition name reads or writes its conditional variable only."""
        match = self._resolve_condition(name)
        if match is None:
            return None
        field_ = self.layout.fields.get(id(match[1]))
        if field_ is None or self.canon(field_.root) in self.untracked:
            return None
        return field_

    def _occurs_chain(self, found: _Field) -> list[tuple[int, int]] | None:
        """(stride, times) of every OCCURS at or above *found*, outermost
        first; None when one cannot be measured."""
        chain: list[tuple[int, int]] = []
        node: CobolDataItem | None = found.item
        while node is not None:
            occurs = node.occurs_clause
            if occurs is not None:
                laid = self.layout.fields.get(id(node))
                if laid is None or not occurs.max_times:
                    return None
                chain.append((laid.length, int(occurs.max_times)))
            node = self.layout.parent.get(id(node))
        return list(reversed(chain))

    @staticmethod
    def _apply_subscripts(
        found: _Field,
        chain: list[tuple[int, int]],
        subs: list[str],
        value_of: Any,
    ) -> tuple[list[int], bool]:
        offsets = [found.offset]
        exact = True
        if not chain:
            return offsets, exact
        values = _subscripts(subs[0], value_of) if subs else []
        if not subs or len(values) != len(chain):
            values = [None] * len(chain)
        for (stride, times), value in zip(chain, values, strict=True):
            if value is not None and 1 <= value <= times:
                offsets = [o + (value - 1) * stride for o in offsets]
            else:
                exact = False
                offsets = [o + k * stride for o in offsets for k in range(times)]
        return offsets, exact

    @staticmethod
    def _apply_refmod(
        offsets: list[int],
        length: int,
        kind: str,
        exact: bool,
        mod_text: str,
        value_of: Any,
    ) -> tuple[list[int], int, str, bool]:
        start_text, _, len_text = mod_text.partition(":")
        start = _sub_value(start_text, value_of)
        size = _sub_value(len_text, value_of) if len_text.strip() else None
        if start is None or (len_text.strip() and size is None):
            return offsets, length, kind, False
        if size is None:
            size = length - start + 1
        if start < 1 or size < 1 or start - 1 + size > length:
            return offsets, length, kind, False
        return [o + start - 1 for o in offsets], size, _TEXT, exact

    def _place(
        self, found: _Field, groups: list[str], value_of: Any
    ) -> tuple[list[int], int, str, bool] | None:
        """Byte offsets (one per occurrence the reference may mean), length,
        kind and exactness of a reference to *found* with *groups*."""
        subs = [g for g in groups if ":" not in g]
        mods = [g for g in groups if ":" in g]
        if len(subs) > 1 or len(mods) > 1:
            return None
        chain = self._occurs_chain(found) if found.in_table else []
        if chain is None:
            return None
        if subs and not chain:
            return None  # a subscript on an item outside any table
        offsets, exact = self._apply_subscripts(found, chain, subs, value_of)
        length, kind = found.length, found.kind
        if mods:
            return self._apply_refmod(offsets, length, kind, exact, mods[0], value_of)
        return offsets, length, kind, exact

    def leaf_mask(self, f: _Field) -> int:
        """Byte mask of *f* across all its OCCURS occurrences."""
        cached = self._leaf_masks.get(id(f))
        if cached is not None:
            return cached
        mask = ((1 << f.length) - 1) << f.offset
        if f.in_table:
            chain = self._occurs_chain(f)
            if chain:
                for stride, times in chain:
                    mask = _repeat_mask(mask, stride, times)
        self._leaf_masks[id(f)] = mask
        return mask

    def initialize_leaves(self, target: _Field) -> list[_Field]:
        """Elementary fields in *target*'s declaration subtree that
        ``INITIALIZE`` reaches (excluding subordinate REDEFINES items)."""
        out: list[_Field] = []
        stack: list[CobolDataItem] = [target.item]
        while stack:
            item = stack.pop()
            children = [
                c
                for c in item.children
                if isinstance(c, CobolDataItem) and c.level != 77
            ]
            if not children:
                field = self.layout.fields.get(id(item))
                if field is not None:
                    out.append(field)
                continue
            for child in children:
                if not child.redefines:
                    stack.append(child)
        return out

    def fields_of(self, root: str, bits: int, within: int) -> list[ReachedField]:
        """The items of *root* inside *within* whose bytes meet *bits*."""
        bits &= within
        if not bits:
            return []
        if root not in self.leaves:
            label = self.records.label(root)
            return [ReachedField(label, label, None, None)]
        out: list[ReachedField] = []
        for f, qname in self.leaves[root]:
            mask = self.leaf_mask(f)
            if not mask & within:
                continue
            hit = bits & mask
            if hit:
                out.append(
                    ReachedField(
                        (f.item.name or "FILLER").upper(),
                        qname,
                        f.offset,
                        f.length,
                        partial=hit != mask,
                    )
                )
        return out


def _repeat_mask(mask: int, stride: int, times: int) -> int:
    """Repeat bitmask *mask* *times* times at step *stride* bits."""
    acc = 0
    cur = mask
    step = stride
    n = times
    while n > 0:
        if n & 1:
            acc = (acc << step) | cur if acc else cur
        n >>= 1
        if n:
            cur |= cur << step
            step <<= 1
    return acc


def _selector_text(sel: dict[str, Any], key: str) -> str:
    """A WHEN selector's operand as source text. The parser strips the quotes
    off an alphanumeric literal and flags it (``quoted``, or ``start_quoted``
    and ``end_quoted`` on a THRU range); put them back, or
    ``'M'`` would be read as a data name called M."""
    text = str(sel.get(key) or "")
    flag = "quoted" if key == "value" else f"{key}_quoted"
    if sel.get(flag) and text:
        return "'" + text.replace("'", "''") + "'"
    return text


def _ddname(value: str) -> str:
    """``UT-S-INFILE`` / ``'INFILE'`` / ``S-INFILE`` -> ``INFILE``."""
    text = value.strip().strip("'\"").upper()
    return text.rsplit("-", 1)[-1] if "-" in text else text


def _ranges(mask: int) -> list[tuple[int, int]]:
    out: list[tuple[int, int]] = []
    i = 0
    while mask:
        if mask & 1:
            start = i
            while mask & 1:
                mask >>= 1
                i += 1
            out.append((start, i))
        else:
            low = (mask & -mask).bit_length() - 1
            mask >>= low
            i += low
    return out


def operand_names(text: str | None) -> list[str]:
    """Data-name operands of an expression or operand string, with ``OF`` /
    ``IN`` qualifiers kept on their name; literals dropped. Subscripts and
    reference modifiers come out as names of their own (their values feed
    the result too)."""
    if not text:
        return []
    words = _WORD_RE.findall(_QUOTED_RE.sub(" ", text))
    out: list[str] = []
    i = 0
    while i < len(words):
        word = words[i].upper()
        i += 1
        if word.replace("-", "").replace("_", "").isdigit():
            continue
        while i + 1 < len(words) and words[i].upper() in _QUALIFIERS:
            word = f"{word} OF {words[i + 1].upper()}"
            i += 2
        out.append(word)
    return out


def _sub_value(text: str, value_of: Any) -> int | None:
    """The value of one subscript or reference-modifier expression: an
    integer, a name *value_of* knows, or ``name +/- integer``."""
    tokens = _SUB_TOKEN_RE.findall(text.upper())
    if not tokens:
        return None
    total = 0
    sign = 1
    expect_value = True
    for tok in tokens:
        if tok in "+-":
            if expect_value:
                return None
            sign = 1 if tok == "+" else -1
            expect_value = True
            continue
        if not expect_value:
            return None
        if tok.isdigit():
            value: int | None = int(tok)
        else:
            value = value_of(tok) if value_of is not None else None
        if value is None:
            return None
        total += sign * value
        expect_value = False
    return None if expect_value else total


def _subscripts(text: str, value_of: Any) -> list[int | None]:
    """The values of a subscript list (``I, J`` or ``I J`` or ``I + 1``)."""
    parts = text.split(",")
    if len(parts) == 1:  # no commas: split on blanks, keeping +/- terms
        words = text.split()
        parts = []
        cur: list[str] = []
        for w in words:
            if cur and w not in "+-" and cur[-1] not in "+-":
                parts.append(" ".join(cur))
                cur = []
            cur.append(w)
        if cur:
            parts.append(" ".join(cur))
    return [_sub_value(p, value_of) for p in parts]


def operand_refs(text: str | None) -> list[tuple[str, bool]]:
    """Data references of an expression or operand string, each with its
    subscripts and reference modifiers kept on it (``TAB(IX)(1:3)``), and
    -- flagged True -- the names those subscripts and modifiers read (their
    values feed the result too). Function arguments are references of
    their own; literals are dropped."""
    if not text:
        return []
    out: list[tuple[str, bool]] = []
    _scan_refs(_QUOTED_RE.sub(" ", text), out, False)
    return out


def _skip_spaces(text: str, pos: int) -> int:
    n = len(text)
    while pos < n and text[pos] == " ":
        pos += 1
    return pos


def _consume_qualifiers(text: str, word: str, pos: int) -> tuple[str, int, int]:
    """Consume ``OF``/``IN`` qualifier chains; return ``(word, end_i, next_j)``."""
    i = pos
    j = _skip_spaces(text, i)
    while True:  # qualifiers
        q = _REF_WORD_RE.match(text, j)
        if q is None or q.group(0).upper() not in _QUALIFIERS:
            break
        k = _skip_spaces(text, q.end())
        r = _REF_WORD_RE.match(text, k)
        if r is None:
            break
        word = f"{word} OF {r.group(0).upper()}"
        i = r.end()
        j = _skip_spaces(text, i)
    return word, i, j


def _consume_paren_groups(text: str, pos: int, i: int) -> tuple[list[str], int]:
    """Consume balanced ``(...)`` groups starting at *pos*; return ``(groups, next_i)``."""
    n = len(text)
    j = pos
    groups: list[str] = []
    while j < n and text[j] == "(":
        depth, k = 0, j
        while k < n:
            if text[k] == "(":
                depth += 1
            elif text[k] == ")":
                depth -= 1
                if depth == 0:
                    break
            k += 1
        groups.append(text[j + 1 : k])
        i = k + 1
        j = _skip_spaces(text, i)
    return groups, i


def _scan_refs(text: str, out: list[tuple[str, bool]], inner: bool) -> None:
    i, n = 0, len(text)
    function = False
    while i < n:
        m = _REF_WORD_RE.match(text, i)
        if m is None:
            i += 1
            continue
        word = m.group(0).upper()
        i = m.end()
        if word.replace("-", "").replace("_", "").isdigit():
            continue
        if word == "FUNCTION":
            function = True
            continue
        word, i, j = _consume_qualifiers(text, word, i)
        groups, i = _consume_paren_groups(text, j, i)
        if function:
            function = False
            for g in groups:  # a function's arguments are values
                _scan_refs(g, out, inner)
            continue
        out.append((word + "".join(f"({' '.join(g.split())})" for g in groups), inner))
        for g in groups:
            _scan_refs(g, out, True)


def _ref_parts(text: str) -> tuple[str, list[str]]:
    """``"TAB ( IX ) (1 : 3)"`` -> ``("TAB", ["IX", "1 : 3"])``."""
    base, _, rest = text.partition("(")
    groups: list[str] = []
    if rest:
        depth, cur = 1, ""
        for ch in rest:
            if ch == "(":
                depth += 1
                if depth == 1:
                    cur = ""
                    continue
            elif ch == ")":
                depth -= 1
                if depth == 0:
                    groups.append(cur.strip())
                    cur = ""
                    continue
            if depth >= 1:
                cur += ch
    return base.strip(), groups


def start_names(ast: CobolProgram) -> frozenset[str]:
    """Every name :meth:`ValueReachAnalyzer.analyze` can start from in
    *ast*: the data names, condition names and file names it looks a start
    up in. With :func:`may_start`, a caller that keeps the set (it is plain
    strings) knows which programs a start cannot be found in without
    parsing them."""
    records = _Records(ast)
    layout = _Storage(ast, records).layout
    return (
        frozenset(layout.by_name)
        | frozenset(layout.conditions)
        | frozenset(records.roots_of)
    )


def may_start(names: Iterable[str], start: str) -> bool:
    """False only when a program whose :func:`start_names` are *names* has
    no item *start* can mean: ``analyze(ast, start)`` then reports
    ``start_found`` False. The words tested are the ones the lookups of
    :meth:`_Storage.spans` use."""
    base = _ref_parts(start.strip())[0]
    words = set(_tokens(base or start))
    words.add(_QUALIFIER_RE.split(base.strip())[0].strip().upper())
    return not words.isdisjoint(names)


# ---------------------------------------------------------------------------
# Analyzer
# ---------------------------------------------------------------------------


def reads_dd(ast: CobolProgram, dd: str) -> bool:
    """True when *ast* READs the file it binds to DD name (or file name)
    *dd*: whether a job step binding a dataset to that DD reads it."""
    storage = _Storage(ast, _Records(ast))
    key = dd.upper()
    name = next((f for f, d in storage.dd_of_file.items() if d == key), None) or (
        key if key in storage.root_of_file else None
    )
    root = storage.root_of_file.get(name) if name else None
    if root is None:
        return False
    return any(
        isinstance(n, IOReadStatement)
        and storage.root_of_file.get((n.file_name or "").upper()) == root
        for n in ast.traverse_depth_first()
    )


class ValueReachAnalyzer:
    """See the module docstring."""

    #: Give up (claim nothing) on graphs larger than this many nodes.
    max_nodes = 400_000

    def analyze(
        self,
        ast: CobolProgram,
        start: str | None = None,
        *,
        file: str | None = None,
        ranges: Iterable[tuple[int, int]] = (),
        origin: Origin | None = None,
    ) -> ValueReachReport:
        """Follow *start* (a data name, qualified if need be) through *ast*.

        Instead of a name, ``file`` (a DD name or an FD's file name) with
        byte ``ranges`` ``[start, end)`` of its record starts the flow at
        every READ of that file: how a program further down a job sees the
        bytes an earlier step wrote.

        ``origin`` maps a line of the parsed text to its file and line on
        disk (a copybook-expanded parse counts lines of the expanded text);
        the evidence and explanations then cite those.
        """
        label = start or f"{file}{list(ranges)}"
        records = _Records(ast)
        storage = _Storage(ast, records)
        pass_ = _Pass(ast, records, storage)
        pass_.origin = origin
        if not pass_.seed(start, file, list(ranges)):
            return ValueReachReport(label, False, caveats=pass_.caveats)
        report = pass_.run(label, self.max_nodes)
        report.caveats = merge_caveats(input_caveats(ast), report.caveats)
        return report


class _Pass:
    def __init__(self, ast: CobolProgram, records: _Records, storage: _Storage) -> None:
        self.ast = ast
        self.records = records
        self.storage = storage
        self.caveats: list[str] = []
        #: storage root -> bytes a READ of its file loads from the start.
        self.read_seed: dict[str, int] = {}
        self.entry_seed: State = {}
        self.place: dict[str, Any] = {}
        self._coarse: dict[str, set[int]] = {}
        #: Small items tracked as constants (name -> item), and per storage
        #: root the state keys and byte masks of those items.
        self.consts: dict[str, _Field] = {}
        self._consts_of: dict[str, list[tuple[str, int]]] = {}
        self.entry_consts: State = {}
        self.decider = ConditionDecider(storage.layout, set(storage.layout.untracked))
        self.origin: Origin | None = None
        self.start_label = ""

    # -- seeding ------------------------------------------------------------

    def seed(
        self, start: str | None, file: str | None, ranges: list[tuple[int, int]]
    ) -> bool:
        st = self.storage
        self.start_label = (start or "").upper() or (
            f"{(file or '').upper()} bytes "
            + ", ".join(f"{lo}-{hi - 1}" for lo, hi in ranges)
        )
        if file is not None:
            key = file.upper()
            name = next((f for f, dd in st.dd_of_file.items() if dd == key), None) or (
                key if key in st.root_of_file else None
            )
            root = st.root_of_file.get(name) if name else None
            if root is None:
                self.caveats.append(f"no file of this program is bound to {file}")
                return False
            mask = 0
            for lo, hi in ranges:
                mask |= ((1 << (hi - lo)) - 1) << lo
            if not any(
                isinstance(n, IOReadStatement)
                and st.root_of_file.get((n.file_name or "").upper()) == root
                for n in self.ast.traverse_depth_first()
            ):
                self.caveats.append(f"this program never READs {file}")
                return False
            if root in st.untracked:
                mask = 1 if mask else 0
            self.read_seed[root] = mask
            self.place = {"file": name, "dd": st.dd_of_file.get(name or "")}
            return True
        if not start:
            return False
        spans, exact = st.spans(start)
        known = [
            s for s in spans if s.root in st.section_of or s.root.startswith("FD:")
        ]
        if not known:
            self.caveats.append(f"{start} is not a data item of this program")
            return False
        if not exact:
            self.caveats.append(
                f"{start} could not be placed exactly; its whole record is followed"
            )
        for span in known:
            file_name = st.file_of_root.get(span.root)
            if file_name is not None:
                self.read_seed[span.root] = self.read_seed.get(span.root, 0) | span.mask
            else:
                self.entry_seed[span.root] = (
                    self.entry_seed.get(span.root, 0) | span.mask
                )
                self._seed_read_into(span)
            if span.field is not None:
                self.place = {
                    "record": self.records.label(span.field.root),
                    "file": file_name,
                    "dd": st.dd_of_file.get(file_name or ""),
                    "offset": span.field.offset,
                    "length": span.field.length,
                }
        return True

    def _seed_read_into(self, span: _Span) -> None:
        """A start in working storage that a file is ``READ ... INTO``: the
        value it holds after the READ is the file's bytes at the same place
        of the record, so the flow starts at those bytes of each READ too.
        Without this the READ only overwrites the start, and a field of an
        input record named as the program names it reaches nothing."""
        st = self.storage
        for node in self.ast.traverse_depth_first():
            if not isinstance(node, IOReadStatement) or not node.into_target:
                continue
            root = st.root_of_file.get((node.file_name or "").upper())
            if root is None:
                continue
            targets, exact = st.spans(node.into_target)
            target = targets[0].field if exact and len(targets) == 1 else None
            if target is None or targets[0].root != span.root:
                continue
            inside = span.mask & targets[0].mask
            if not inside:
                continue
            bits = 1 if root in st.untracked else (inside >> target.offset)
            self.read_seed[root] = self.read_seed.get(root, 0) | (bits & st.full(root))

    # -- driver -------------------------------------------------------------

    def run(self, label: str, max_nodes: int) -> ValueReachReport:
        report = ValueReachReport(label, True, self.place)
        division = self.ast.procedure_division
        if division is None:
            return report
        alters = _alterations(self.ast)
        builder = _Builder(division, alters)
        try:
            graph = builder.expand(alters)
        except RecursionError:  # pragma: no cover - pathological nesting
            report.incomplete = "nesting too deep"
            return report
        if len(graph.succ) > max_nodes:
            report.incomplete = "program too large"
            return report
        self.graph: _Graph = graph
        self._init_consts()
        ipdom: list[int] | None = None
        controlled: set[int] = set()
        dependent: set[int] = set()
        for _round in range(MAX_ROUNDS):
            result = self._fixpoint(controlled)
            if result is None:
                report.incomplete = "too many paths to follow"
                return report
            found = self._dependent_decisions(result)
            if found <= dependent:
                break
            dependent |= found
            if ipdom is None:
                ipdom = _post_dominators(graph)
            for n in dependent:
                controlled |= _region(graph, n, ipdom)
        else:
            report.incomplete = "decisions kept turning dependent"
            return report
        self._report(report, result, controlled, dependent)
        return report

    def _fixpoint(self, controlled: set[int]) -> dict[int, State] | None:
        """State on entry to every node (contexts merged), or None past the
        step limit."""
        graph = self.graph
        self._controlled_nodes = controlled
        self._coarse = {}
        states: dict[tuple[int, tuple[int, ...]], State] = {}
        work: list[tuple[int, tuple[int, ...]]] = []
        for i, first in enumerate(graph.roots):
            states[(first, ())] = (
                {**self.entry_seed, **self.entry_consts} if i == 0 else {}
            )
            work.append((first, ()))
        steps = 0
        while work:
            node, stack = work.pop()
            steps += 1
            if steps > MAX_STEPS:
                return None
            state = states[(node, stack)]
            nxt = self._step(node, stack, state)
            if nxt is None:
                return None
            for target, tstack, out in nxt:
                key = (target, tstack)
                old = states.get(key)
                if old is None:
                    states[key] = dict(out)
                    work.append(key)
                    continue
                grew = _join(old, out)
                if grew:
                    work.append(key)
        merged: dict[int, State] = {}
        for (node, _stack), state in states.items():
            into = merged.get(node)
            if into is None:
                merged[node] = dict(state)
            else:
                _join(into, state)
        return merged

    def _step(
        self, node: int, stack: tuple[int, ...], state: State
    ) -> list[tuple[int, tuple[int, ...], State]] | None:
        graph = self.graph
        if node in graph.ret_of:
            if not stack:
                return []
            return [(stack[-1], stack[:-1], state)]
        stmt = graph.node_stmt.get(node)
        unrolled: State | None = None
        allowed: set[int] | None = None
        if stmt is not None:
            self._ctl = node in self._controlled_nodes
            if isinstance(stmt, PerformStatement):
                unrolled = self._unroll(stmt, state, node)
            if unrolled is not None:
                state = unrolled
                allowed = {CLAUSE_OUTCOME_BASE + 1}  # straight to after the loop
            else:
                state = self._transfer(stmt, dict(state), node)
            if isinstance(stmt, (IfStatement, EvaluateStatement)):
                allowed = self._feasible(stmt, state)
        out: list[tuple[int, tuple[int, ...], State]] = []
        entries = dict(graph.call_entries.get(node, []))
        for target, outcome in graph.succ[node]:
            if (
                allowed is not None
                and outcome is not None
                and outcome not in allowed
                and (outcome < CLAUSE_OUTCOME_BASE or unrolled is not None)
            ):
                continue  # an outcome the known constants rule out
            after = entries.get(target)
            if after is not None:
                if len(stack) >= MAX_DEPTH:
                    return None
                out.append((target, (*stack, after), state))
            else:
                out.append((target, stack, state))
        return out

    # -- reading and writing -----------------------------------------------

    def _depends(self, state: State, names: Iterable[str]) -> bool:
        for name in names:
            spans, _ = self._spans(state, name)
            for span in spans:
                if state.get(span.root, 0) & span.mask:
                    return True
        return False

    def _put(self, state: State, name: str, depends: bool, *, keep: bool) -> None:
        """Store a value into *name*: dependent or not; ``keep`` when the old
        value may survive (a partial or conditional store)."""
        spans, exact = self._spans(state, name)
        depends = depends or self._ctl
        for span in spans:
            self._kill(state, span.root, span.mask)
            have = state.get(span.root, 0)
            if exact and not keep and len(spans) == 1:
                new = (have & ~span.mask) | (span.mask if depends else 0)
            elif depends:
                new = have | span.mask
            else:
                continue
            self._set(state, span.root, new)

    @staticmethod
    def _set(state: State, root: str, bits: int) -> None:
        if bits:
            state[root] = bits
        else:
            state.pop(root, None)

    def _note_coarse(self, stmt: Any, node: int) -> None:
        kind = getattr(stmt, "statement_type", type(stmt).__name__)
        self._coarse.setdefault(str(kind), set()).add(node)

    # -- transfer -------------------------------------------------------------

    def _transfer_move(self, stmt: MoveStatement, state: State, _node: int) -> bool:
        if stmt.is_corresponding:
            return False
        for target in stmt.targets:
            self._move(state, stmt.source, target)
        return True

    def _transfer_compute(
        self, stmt: ComputeStatement, state: State, _node: int
    ) -> bool:
        expr = [n for n, _ in operand_refs(str(stmt.expression or ""))]
        expr += [n for t in stmt.targets for n, i in operand_refs(t) if i]
        depends = self._depends(state, expr)
        for target in stmt.targets:
            self._put(state, target, depends, keep=bool(stmt.on_size_error))
        return True

    def _transfer_arithmetic(
        self, stmt: ArithmeticStatement, state: State, _node: int
    ) -> bool:
        if stmt.is_corresponding:
            return False
        self._arithmetic(stmt, state)
        return True

    def _transfer_write(
        self, stmt: IOWriteStatement | IORewriteStatement, state: State, _node: int
    ) -> bool:
        source = getattr(stmt, "from_clause", None)
        if source and stmt.record_name:
            self._move(state, str(source), stmt.record_name)
        return True

    def _transfer_accept(
        self, stmt: IOAcceptStatement, state: State, _node: int
    ) -> bool:
        if stmt.target:
            self._put(state, stmt.target, False, keep=False)
        return True

    def _transfer_string(self, stmt: StringStatement, state: State, _node: int) -> bool:
        if self._string(stmt, state):
            return True
        sources = [s for g in stmt.groups for s in g.get("sources", [])]
        sources += [d for d in stmt.delimiters if d.upper() != "SIZE"]
        depends = self._depends(state, [n for s in sources for n, _ in operand_refs(s)])
        if stmt.into_target:
            self._put(state, stmt.into_target, depends, keep=True)
        if stmt.pointer_variable:
            self._put(state, stmt.pointer_variable, depends, keep=True)
        return True

    def _transfer_unstring(
        self, stmt: UnstringStatement, state: State, _node: int
    ) -> bool:
        sources = [stmt.source_operand or "", *stmt.delimiters]
        depends = self._depends(state, [n for s in sources for n, _ in operand_refs(s)])
        for piece in stmt.into_targets:
            for part in ("target", "delimiter_var", "count_var"):
                if piece.get(part):
                    self._put(state, piece[part], depends, keep=True)
        for extra in (stmt.pointer_variable, stmt.tallying_variable):
            if extra:
                self._put(state, extra, depends, keep=True)
        return True

    def _transfer_call(self, stmt: CallStatement, state: State, node: int) -> bool:
        names = [p.name for p in stmt.using_parameters]
        depends = self._depends(state, [n for p in names for n, _ in operand_refs(p)])
        if depends or self._ctl:
            self._note_coarse(stmt, node)
            for p in stmt.using_parameters:
                if p.passing_mode.upper() == "REFERENCE":
                    self._put(state, p.name, True, keep=True)
            for extra in (stmt.returning_parameter, stmt.giving_parameter):
                if extra:
                    self._put(state, extra, True, keep=True)
        return True

    def _transfer_read(self, stmt: IOReadStatement, state: State, _node: int) -> bool:
        self._read(stmt, state)
        return True

    def _transfer_initialize(
        self, stmt: InitializeStatement, state: State, node: int
    ) -> bool:
        self._initialize(stmt, state, node)
        return True

    def _transfer_set(self, stmt: SetStatement, state: State, node: int) -> bool:
        self._set_statement(stmt, state, node)
        return True

    def _transfer_inspect(
        self, stmt: InspectStatement, state: State, _node: int
    ) -> bool:
        self._inspect(stmt, state)
        return True

    def _transfer_read_only(self, stmt: Any, state: State, node: int) -> bool:
        if isinstance(stmt, PerformStatement):
            self._default(stmt, state, node, quiet=True)
        return True

    def _transfer(self, stmt: Any, state: State, node: int) -> State:
        for stmt_type, handler in _TRANSFER_HANDLERS:
            if isinstance(stmt, stmt_type) and handler(self, stmt, state, node):
                return state
        self._default(stmt, state, node)
        return state

    def _default(self, stmt: Any, state: State, node: int, quiet: bool = False) -> None:
        written = self.records.roots_written(stmt)
        if not written:
            return
        for root in {self.storage.canon(r) for r in written}:
            self._kill(state, root, -1)  # whatever it stores is not known
        if not (self._ctl or self._depends(state, _statement_tokens(stmt))):
            return
        if not quiet:
            self._note_coarse(stmt, node)
        for root in {self.storage.canon(r) for r in written}:
            self._kill(state, root, -1)
            self._set(state, root, state.get(root, 0) | self.storage.full(root))

    def _move(self, state: State, source: str | None, target: str) -> None:
        if source is None:
            self._put(state, target, True, keep=True)
            return
        refs = operand_refs(source)
        if not refs or source.strip().upper() in _FIGURATIVE_FILL:
            index = [r for r, inner in operand_refs(target) if inner]
            self._put(state, target, self._depends(state, index), keep=False)
            self._remember(state, target, source)
            return
        names = [r for r, _ in refs]
        main = [r for r, inner in refs if not inner]
        index = [r for r, inner in refs if inner]
        # the target's own subscripts are read too
        index += [r for r, inner in operand_refs(target) if inner]
        tspans, texact = self._spans(state, target)
        if len(main) == 1 and not source.strip().upper().startswith("FUNCTION"):
            sspans, sexact = self._spans(state, main[0])
            tf = tspans[0].field if texact and len(tspans) == 1 else None
            sf = sspans[0].field if sexact and len(sspans) == 1 else None
            if (
                tf is not None
                and sf is not None
                and tf.kind == _TEXT
                and sf.kind == _TEXT
                and not tf.item.justified
                and not self._ctl
                and not self._depends(state, index)
            ):
                src_bits = (state.get(sspans[0].root, 0) & sspans[0].mask) >> sf.offset
                size = min(sf.length, tf.length)
                moved = (src_bits & ((1 << size) - 1)) << tf.offset
                root = tspans[0].root
                self._kill(state, root, tspans[0].mask)
                have = state.get(root, 0)
                self._set(state, root, (have & ~tspans[0].mask) | moved)
                return
        self._put(state, target, self._depends(state, names + index), keep=False)

    def _string_source_piece(self, source: Any, state: State) -> tuple[int, int] | None:
        """Return ``(length, dependent_bits_from_0)`` for one STRING source, or None."""
        literal = _text_of_literal(str(source))
        if literal is not None:
            return (len(literal), 0)
        refs = operand_refs(str(source))
        main = [r for r, inner in refs if not inner]
        if len(main) != 1:
            return None
        sspans, sexact = self._spans(state, main[0])
        sf = sspans[0].field if sexact and len(sspans) == 1 else None
        if sf is None or sf.kind not in (_TEXT, _NUM):
            return None
        full = (1 << sf.length) - 1
        bits = (state.get(sspans[0].root, 0) & sspans[0].mask) >> sf.offset
        if sf.kind != _TEXT and bits:
            bits = full
        if self._depends(state, [r for r, inner in refs if inner]):
            bits = full
        return (sf.length, bits & full)

    def _write_string_pieces(
        self,
        state: State,
        root: str,
        mask: int,
        tf: _Field,
        pieces: list[tuple[int, int]],
    ) -> None:
        self._kill(state, root, mask)
        have = state.get(root, 0)
        at = 0
        for length, bits in pieces:
            room = min(length, tf.length - at)
            if room <= 0:
                break
            span = ((1 << room) - 1) << (tf.offset + at)
            have = (have & ~span) | ((bits & ((1 << room) - 1)) << (tf.offset + at))
            at += room
        self._set(state, root, have)

    def _string(self, stmt: StringStatement, state: State) -> bool:
        """``STRING ... DELIMITED BY SIZE ... INTO`` an exactly placed text
        item, without POINTER: each source fills the next bytes, the bytes
        past the last stay as they were. False when not that shape."""
        if stmt.pointer_variable or not stmt.into_target:
            return False
        groups = list(stmt.groups or [])
        if not groups or any(
            str(g.get("delimiter") or "").upper() != "SIZE" for g in groups
        ):
            return False
        tspans, texact = self._spans(state, stmt.into_target)
        tf = tspans[0].field if texact and len(tspans) == 1 else None
        if tf is None or tf.kind != _TEXT or self._ctl:
            return False
        index = [n for n, i in operand_refs(stmt.into_target) if i]
        pieces: list[tuple[int, int]] = []  # (length, dependent bits from 0)
        for group in groups:
            for source in group.get("sources", []):
                piece = self._string_source_piece(source, state)
                if piece is None:
                    return False
                pieces.append(piece)
        if self._depends(state, index):
            return False
        self._write_string_pieces(state, tspans[0].root, tspans[0].mask, tf, pieces)
        return True

    def _unroll_iteration(
        self,
        body: list[Any],
        cond: Any,
        var: str,
        f: _Field,
        value: int,
        after: bool,
        state: State,
        node: int,
    ) -> tuple[State, bool] | None:
        """Execute one unrolled PERFORM VARYING iteration.

        Returns ``(next_state, finished)`` or ``None`` if the loop cannot be unrolled.
        """
        text = str(value).zfill(f.length)
        if value < 0 or len(text) > f.length:
            return None
        self._kill(state, self.storage.canon(f.root), -1 & self._mask_of(f))
        state[_CONST + var] = _encode(text)
        if not after:
            done = self.decider._decide(cond, self._env(state))
            if done is None:
                return None
            if done:
                return state, True
        for b in body:
            state = self._transfer(b, state, node)
        if _CONST + var not in state:
            return None  # the body changes the counter
        if after:
            done = self.decider._decide(cond, self._env(state))
            if done is None:
                return None
            if done:
                return state, True
        return state, False

    def _unroll(self, stmt: PerformStatement, state: State, node: int) -> State | None:
        """An inline ``PERFORM VARYING`` whose counter the known constants
        drive from start to end, over a body of plain data statements: run
        the body once per value, so a loop over every occurrence of a table
        replaces each one. None when the loop is not of that shape."""
        clause = stmt.varying_clause or {}
        var = str(clause.get("variable") or "").strip().upper()
        f = self.consts.get(var)
        body = list(stmt.inline_statements or [])
        cond = getattr(stmt.until_condition, "condition_tree", None)
        if (
            stmt.perform_type != "VARYING"
            or stmt.target_paragraph
            or stmt.after_clauses
            or f is None
            or f.kind != _NUM
            or cond is None
            or not body
            or not all(_plain(b) for b in body)
        ):
            return None
        value_of = self._value_of(state)
        start = _sub_value(str(clause.get("from_value") or ""), value_of)
        step = _sub_value(str(clause.get("by_value") or "1"), value_of)
        if start is None or step is None or step <= 0:
            return None
        state = dict(state)
        after = (stmt.test_timing or "BEFORE").upper() == "AFTER"
        value = start
        for _ in range(_MAX_UNROLL):
            stepped = self._unroll_iteration(
                body, cond, var, f, value, after, state, node
            )
            if stepped is None:
                return None
            state, done = stepped
            if done:
                return state
            value += step
        return None

    @staticmethod
    def _mask_of(f: _Field) -> int:
        return ((1 << f.length) - 1) << f.offset

    def _select_into(self, stmt: ExecSQLStatement, state: State, node: int) -> bool:
        """``EXEC SQL SELECT ... INTO :a ... WHERE ... :b``: the INTO host
        variables come from the database, so they depend on the start only
        through the host variables the statement reads; a SELECT that finds
        no row leaves them as they were, so their old dependence is kept."""
        into = [str(v).lstrip(":").upper() for v in stmt.into_variables or []]
        if not into or str(stmt.sql_type).upper() != "SELECT":
            return False
        inputs = [
            str(v).lstrip(":").upper()
            for v in stmt.host_variables or []
            if str(v).lstrip(":").upper() not in into
        ]
        depends = self._depends(state, inputs)
        if depends or self._ctl:
            self._note_coarse(stmt, node)
        for name in into:
            self._put(state, name, depends, keep=True)
        return True

    # -- constants ----------------------------------------------------------

    def _init_consts(self) -> None:
        """Track small WORKING-/LOCAL-STORAGE items (flags, subscripts) that
        start with a known VALUE: a MOVE of a literal or a SET ... TO TRUE
        gives them a known value, any other write makes it unknown, and
        paths meeting with different values make it unknown."""
        st = self.storage
        layout = st.layout
        for f in layout.fields.values():
            item = f.item
            name = (item.name or "").upper()
            if not name or item.is_filler or f.in_table or f.length > _CONST_MAX:
                continue
            if f.kind not in (_TEXT, _NUM) or (f.kind == _NUM and f.scale):
                continue
            if any(
                isinstance(c, CobolDataItem) and c.level != 77 for c in item.children
            ):
                continue
            root = st.canon(f.root)
            if st.section_of.get(root) not in ("WORKING-STORAGE", "LOCAL-STORAGE"):
                continue
            if root in st.untracked or layout.resolve(name) is not f:
                continue
            mask = ((1 << f.length) - 1) << f.offset
            if self.entry_seed.get(root, 0) & mask:
                continue  # the start itself
            self.consts[name] = f
            self._consts_of.setdefault(root, []).append((_CONST + name, mask))
            data = layout.initial.get(f.root, "")[f.offset : f.offset + f.length]
            if len(data) == f.length and UNKNOWN not in data:
                self.entry_consts[_CONST + name] = _encode(data)

    def _kill(self, state: State, root: str, mask: int) -> None:
        for key, cmask in self._consts_of.get(root, ()):
            if cmask & mask:
                state.pop(key, None)

    def _remember(self, state: State, target: str, literal: str) -> None:
        """After ``MOVE literal TO target``: its value, when it is tracked."""
        f = self.consts.get(target.strip().upper())
        if f is None:
            return
        data = _literal_bytes(literal, f)
        if data is not None:
            state[_CONST + target.strip().upper()] = _encode(data)

    def _remember_condition(self, state: State, name: str, cond: Any) -> None:
        f = self.consts.get(name.upper())
        values = list(getattr(cond, "values", []) or [])
        kinds = list(getattr(cond, "value_kinds", []) or [])
        if f is None or not values or str(values[0]).upper().startswith("THROUGH:"):
            return
        raw = str(values[0])
        kind = kinds[0] if kinds else None
        literal = f"'{raw}'" if kind == "string" else raw
        data = _literal_bytes(literal, f)
        if data is not None:
            state[_CONST + name.upper()] = _encode(data)

    def _value_of(self, state: State) -> Any:
        def value(name: str) -> int | None:
            f = self.consts.get(name.upper())
            code = state.get(_CONST + name.upper())
            if f is None or code is None or f.kind != _NUM:
                return None
            text = _decode(code, f.length)
            return int(text) if text.isdigit() and text.isascii() else None

        return value

    def _spans(self, state: State, name: str) -> tuple[list[_Span], bool]:
        return self.storage.spans(name, self._value_of(state))

    def _env(self, state: State) -> dict[str, str]:
        """The known constants as the byte images ``ConditionDecider`` reads."""
        images: dict[str, list[str]] = {}
        for name, f in self.consts.items():
            code = state.get(_CONST + name)
            if code is None:
                continue
            size = self.storage.layout.length.get(f.root, f.offset + f.length)
            image = images.setdefault(f.root, [UNKNOWN] * size)
            image[f.offset : f.offset + f.length] = list(_decode(code, f.length))
        return {root: "".join(chars) for root, chars in images.items()}

    def _feasible(self, stmt: Any, state: State) -> set[int] | None:
        """Outcomes of an IF / EVALUATE the known constants allow; None when
        they do not settle any."""
        env = self._env(state)
        if not env:
            return None
        if isinstance(stmt, IfStatement):
            verdict = self.decider._decide(stmt.condition, env)
            return None if verdict is None else {0 if verdict else 1}
        subjects = [str(x).strip().upper() for x in stmt.subjects or []]
        if len(subjects) != 1:
            return None
        groups = _when_groups(stmt)
        allowed: set[int] = set()
        for k, group in enumerate(groups):
            verdict_g: bool | None = False
            for clause in group:
                v = self._when_matches(subjects[0], clause, env)
                if v is True:
                    verdict_g = True
                    break
                if v is None:
                    verdict_g = None
            if verdict_g is True:
                allowed.add(k)
                return allowed
            if verdict_g is None:
                allowed.add(k)
        allowed.add(len(groups))
        return allowed

    def _when_matches(
        self, subject: str, clause: Any, env: dict[str, str]
    ) -> bool | None:
        selectors = list(getattr(clause, "selectors", []) or [])
        if len(selectors) != 1 or not isinstance(selectors[0], dict):
            return None
        sel = selectors[0]
        trees = list(getattr(clause, "condition_trees", []) or [])
        kind = str(sel.get("type") or "")
        if subject in ("TRUE", "FALSE"):
            verdict: bool | None
            if kind == "Condition" and trees and trees[0] is not None:
                verdict = self.decider._decide(trees[0], env)
            elif kind in ("Literal", "Identifier") and sel.get("value"):
                verdict = self.decider._condition_name(str(sel["value"]), env)
            else:
                return None
            return None if verdict is None else verdict == (subject == "TRUE")
        if kind == "Any":
            return True
        current = self.decider._operand(subject, env)
        if current is None:
            return None
        if kind in ("Literal", "Identifier") and not sel.get("identifier"):
            other = self.decider._operand(_selector_text(sel, "value"), env)
            if other is None or _longer_literal(current, other):
                # As in ConditionDecider: text equal only past the item's end
                # is left open.
                return None
            return _compare("EQUAL", current, other)
        if kind == "Range":
            low = self.decider._operand(_selector_text(sel, "start"), env)
            high = self.decider._operand(_selector_text(sel, "end"), env)
            if low is None or high is None:
                return None
            a = _compare("GREATER_OR_EQUAL", current, low)
            b = _compare("LESS_OR_EQUAL", current, high)
            return None if a is None or b is None else a and b
        return None

    def _arithmetic(self, stmt: ArithmeticStatement, state: State) -> None:
        givings = list(stmt.givings)
        remainder = getattr(stmt, "remainder", None)
        if remainder:
            givings.append(remainder)
        written = {*stmt.targets, *givings}
        sources = getattr(stmt, "source_operands", None)
        if sources is None:
            sources = [o for o in stmt.operands if o not in written]
        names = [n for s in sources for n, _ in operand_refs(s)]
        names += [n for t in [*stmt.targets, *givings] for n, i in operand_refs(t) if i]
        depends = self._depends(state, names)
        keep = bool(stmt.on_size_error)
        if givings:
            # TO / FROM / BY / INTO operands before GIVING are sources.
            names += [n for t in stmt.targets for n, _ in operand_refs(t)]
            depends = self._depends(state, names)
            for target in givings:
                self._put(state, target, depends, keep=keep)
            return
        for target in stmt.targets:
            own = self._depends(state, [n for n, _ in operand_refs(target)])
            self._put(state, target, depends or own, keep=keep)

    def _read(self, stmt: IOReadStatement, state: State) -> None:
        st = self.storage
        file_name = (stmt.file_name or "").upper()
        root = st.root_of_file.get(file_name)
        if root is None:
            return
        self._kill(state, root, -1)
        new = self.read_seed.get(root, 0)
        if self._ctl:
            new = st.full(root)
        if stmt.at_end_clause or stmt.invalid_key_clause:
            new |= state.get(root, 0)
        self._set(state, root, new)
        if stmt.into_target:
            record = st.record_items.get(root, [])
            if len(record) == 1 and record[0].name:
                self._move(state, record[0].name, stmt.into_target)
            else:
                self._put(state, stmt.into_target, bool(new), keep=False)

    def _initialize(self, stmt: InitializeStatement, state: State, node: int) -> None:
        by_names = [
            n
            for clause in stmt.replacing_clauses or []
            for n, _ in operand_refs(str(clause.get("by_value") or ""))
        ]
        depends = self._depends(state, by_names) or self._ctl
        filt = _initialize_filter(stmt)
        for target in stmt.targets:
            spans, exact = self._spans(state, target)
            for span in spans:
                self._kill(state, span.root, span.mask)
            if depends:
                if by_names:
                    self._note_coarse(stmt, node)
                self._put(state, target, True, keep=True)
                continue
            if not exact or len(spans) != 1 or spans[0].field is None:
                continue
            self._clear_initialized(stmt, state, node, spans[0], filt)

    def _clear_initialized(
        self,
        stmt: InitializeStatement,
        state: State,
        node: int,
        span: _Span,
        filt: tuple[frozenset[str], str | None] | None,
    ) -> None:
        st = self.storage
        if span.root not in st.leaves or span.field is None:
            return
        clear = 0
        for leaf in st.initialize_leaves(span.field):
            if not stmt.with_filler and leaf.item.is_filler:
                continue
            if filt is not None:
                cleared = _leaf_initialized(leaf.item, filt[0], filt[1])
                if cleared is None:
                    self._note_coarse(stmt, node)
                    continue
                if not cleared:
                    continue
            clear |= st.leaf_mask(leaf) & span.mask
        self._set(state, span.root, state.get(span.root, 0) & ~clear)

    def _set_statement(self, stmt: SetStatement, state: State, node: int) -> None:
        value = (stmt.value or "").strip()
        kind = (stmt.set_type or "TO").upper()
        if kind in ("TRUE", "FALSE") or value.upper() in ("TRUE", "FALSE"):
            for target in stmt.targets:
                base, groups = _ref_parts(target.strip())
                match = self.storage._resolve_condition(base) if base else None
                if match is None:
                    continue
                cond, parent = match
                if self.storage._conditional_variable(base) is not None:
                    self._put(state, target, self._ctl, keep=False)
                elif parent.name:
                    self._put(state, parent.name, self._ctl, keep=False)
                if (
                    (kind == "TRUE" or value.upper() == "TRUE")
                    and not groups
                    and parent.name
                ):
                    self._remember_condition(state, parent.name, cond)
            return
        names = [n for n, _ in operand_refs(value)]
        depends = self._depends(state, names)
        keep = kind != "TO"
        for target in stmt.targets:
            if keep:
                depends_t = depends or self._depends(
                    state, [n for n, _ in operand_refs(target)]
                )
                self._put(state, target, depends_t, keep=True)
            else:
                self._put(state, target, depends, keep=False)

    def _inspect(self, stmt: InspectStatement, state: State) -> None:
        values: list[str] = []
        for clause in [*(stmt.replacing_clauses or []), *(stmt.tallying_clauses or [])]:
            for key in ("from_value", "to_value", "value", "before", "after"):
                if clause.get(key):
                    values.append(str(clause[key]))
        values += [
            str(v)
            for v in (
                stmt.converting_from,
                stmt.converting_to,
                stmt.converting_before,
                stmt.converting_after,
            )
            if v
        ]
        depends = self._depends(state, [n for v in values for n, _ in operand_refs(v)])
        target = stmt.target or ""
        own = self._depends(state, [n for n, _ in operand_refs(target)])
        if (stmt.replacing_clauses or stmt.converting_from) and target:
            self._put(state, target, depends, keep=True)
        for clause in stmt.tallying_clauses or []:
            counter = clause.get("counter")
            if counter:
                self._put(state, str(counter), depends or own, keep=True)

    # -- results ------------------------------------------------------------

    def _dependent_decisions(self, states: dict[int, State]) -> set[int]:
        found: set[int] = set()
        for node, stmt in self.graph.node_stmt.items():
            if len(self.graph.succ[node]) < 2 or node not in states:
                continue
            if not _is_value_decision(stmt):
                continue
            if self._depends(states[node], _statement_tokens(stmt)):
                found.add(node)
        return found

    def _collect_reached_writes(
        self, states: dict[int, State], controlled: set[int]
    ) -> tuple[dict[int, ReachedWrite], dict[int, int]]:
        st = self.storage
        writes: dict[int, ReachedWrite] = {}
        masks: dict[int, int] = {}
        for node, stmt in self.graph.node_stmt.items():
            if not isinstance(stmt, (IOWriteStatement, IORewriteStatement)):
                continue
            state = states.get(node)
            if state is None or not stmt.record_name:
                continue
            self._ctl = node in controlled
            after = self._transfer(stmt, dict(state), node)
            spans, _ = st.spans(stmt.record_name)
            if not spans:
                continue
            span = spans[0]
            bits = after.get(span.root, 0) & span.mask
            is_controlled = node in controlled
            if not bits and not is_controlled:
                continue
            key = id(stmt)
            masks[key] = masks.get(key, 0) | bits
            write = writes.get(key)
            if write is None:
                file_name = st.file_of_root.get(span.root)
                write = ReachedWrite(
                    line=stmt.location.line if stmt.location else None,
                    verb="REWRITE" if isinstance(stmt, IORewriteStatement) else "WRITE",
                    record=stmt.record_name.upper(),
                    file=file_name,
                    dd=st.dd_of_file.get(file_name or ""),
                    fields=[],
                    ranges=[],
                )
                writes[key] = write
            write.controlled = write.controlled or is_controlled
            file, line = self._locate(stmt)
            if file is not None and line is not None:
                write.origin = (file, line)
            write.fields = st.fields_of(span.root, masks[key], span.mask)
            write.ranges = _ranges(masks[key])
        return writes, masks

    def _attach_write_evidence(
        self,
        writes: dict[int, ReachedWrite],
        masks: dict[int, int],
        states: dict[int, State],
        dependent: set[int],
    ) -> dict[int, _Hop]:
        st = self.storage
        graph = self.graph
        ipdom = _post_dominators(graph) if dependent else None
        controlled_by: dict[int, list[int]] = {}
        for d in sorted(dependent):
            for n in _region(graph, d, ipdom or []):
                controlled_by.setdefault(n, []).append(d)
        hops = self._hops(states, controlled_by)
        preds = _preds(graph)
        for node, stmt in graph.node_stmt.items():
            write = writes.get(id(stmt))
            if write is None or write.evidence or not stmt.record_name:
                continue
            spans, _ = st.spans(stmt.record_name)
            chain = _chain(preds, hops, node, spans[0].root, masks[id(stmt)])
            write.evidence = [self._hop_step(h) for h in chain]
            if not write.evidence and write.controlled:
                write.evidence = self._decision_evidence(
                    preds, hops, states, controlled_by.get(node, [])
                )
        return hops

    def _collect_dependent_decisions(
        self, states: dict[int, State], dependent: set[int]
    ) -> list[DependentDecision]:
        decisions: dict[int, DependentDecision] = {}
        for node in dependent:
            stmt = self.graph.node_stmt[node]
            if id(stmt) in decisions:
                continue
            state = states.get(node, {})
            reads = sorted(
                {
                    name
                    for name in operand_names(" ".join(_statement_tokens(stmt)))
                    if self._depends(state, [name])
                }
            )
            file, line = self._locate(stmt)
            decisions[id(stmt)] = DependentDecision(
                line=stmt.location.line if stmt.location else None,
                kind=str(getattr(stmt, "statement_type", type(stmt).__name__)),
                reads=reads,
                origin=(file, line) if file is not None and line is not None else None,
            )
        return sorted(decisions.values(), key=lambda d: d.line or 0)

    def _populate_report_tail(
        self,
        report: ValueReachReport,
        states: dict[int, State],
        hops: dict[int, _Hop],
    ) -> None:
        st = self.storage
        exit_state = states.get(self.graph.exit, {})
        for root, bits in sorted(exit_state.items()):
            if st.section_of.get(root) != "LINKAGE":
                continue
            report.at_exit += st.fields_of(root, bits, st.full(root))
        if not report.writes:
            report.explanation = self._explain(report, hops, states)
        if self._coarse:
            kinds = ", ".join(sorted(self._coarse))
            report.caveats.append(
                f"not followed exactly ({kinds}): every item these statements "
                "write is counted as reached when they read a reached byte"
            )
        if report.decisions:
            report.caveats.append(
                f"{len(report.decisions)} decision(s) read a reached byte; what "
                "they control is counted as reached (see decisions)"
            )

    def _report(
        self,
        report: ValueReachReport,
        states: dict[int, State],
        controlled: set[int],
        dependent: set[int],
    ) -> None:
        writes, masks = self._collect_reached_writes(states, controlled)
        report.writes = sorted(writes.values(), key=lambda w: (w.line or 0, w.record))
        hops = self._attach_write_evidence(writes, masks, states, dependent)
        report.decisions = self._collect_dependent_decisions(states, dependent)
        self._populate_report_tail(report, states, hops)

    # -- evidence -------------------------------------------------------------

    def _hops(
        self, states: dict[int, State], controlled_by: dict[int, list[int]]
    ) -> dict[int, _Hop]:
        """Per statement node: the dependent values it stores and the
        dependent names it read to make them (implicit flow left out)."""
        saved_coarse, saved_ctl = self._coarse, getattr(self, "_ctl", False)
        self._coarse = {}
        self._ctl = False
        hops: dict[int, _Hop] = {}
        try:
            for node, stmt in self.graph.node_stmt.items():
                before = states.get(node)
                if before is None:
                    continue
                hop = self._hop(node, stmt, before)
                if (hop is None or not hop.produced) and node in controlled_by:
                    hop = (
                        self._controlled_hop(
                            node, stmt, before, states, controlled_by[node]
                        )
                        or hop
                    )
                if hop is not None:
                    hops[node] = hop
        finally:
            self._coarse, self._ctl = saved_coarse, saved_ctl
        return hops

    def _apply(self, stmt: Any, state: State, node: int) -> State:
        if isinstance(stmt, PerformStatement):
            unrolled = self._unroll(stmt, dict(state), node)
            if unrolled is not None:
                return unrolled
        return self._transfer(stmt, dict(state), node)

    def _written(self, stmt: Any) -> set[str]:
        st = self.storage
        nested = [stmt]
        if isinstance(stmt, PerformStatement) and stmt.inline_statements:
            nested += [n for n in stmt.traverse_depth_first() if n is not stmt]
        roots: set[str] = set()
        for one in nested:
            roots |= {st.canon(r) for r in self.records.roots_written(one)}
            if isinstance(one, IOReadStatement):
                root = st.root_of_file.get((one.file_name or "").upper())
                if root is not None:
                    roots.add(root)
        return roots

    def _build_hop_probe(
        self,
        stmt: Any,
        before: State,
        written: set[str],
        source_spans: dict[str, list[_Span]],
    ) -> State:
        # Probe: the written records emptied (but for the bytes the statement
        # reads), so the bytes that turn dependent are the ones it stores.
        targets = _target_names(stmt)
        probe = dict(before)
        for r in written:
            keep = 0
            for name, spans_of in source_spans.items():
                if name in targets:
                    continue
                for span in spans_of:
                    if span.root == r:
                        keep |= span.mask
            self._set(probe, r, probe.get(r, 0) & keep)
        return probe

    def _hop_sources(
        self,
        stmt: Any,
        node: int,
        names: list[str],
        source_spans: dict[str, list[_Span]],
        probe: State,
        produced: dict[str, int],
    ) -> tuple[list[str], list[_Span]]:
        sources: list[str] = []
        spans: list[_Span] = []
        for name in names:
            alone = dict(probe)
            for span in source_spans[name]:
                self._set(alone, span.root, alone.get(span.root, 0) & ~span.mask)
            again = self._apply(stmt, alone, node)
            if any(again.get(r, 0) & bits != bits for r, bits in produced.items()):
                sources.append(name)
                spans += source_spans[name]
        return sources, spans

    def _hop(self, node: int, stmt: Any, before: State) -> _Hop | None:
        written = self._written(stmt)
        if not written:
            return None
        after = self._apply(stmt, before, node)
        lost = {
            r: before.get(r, 0) & ~after.get(r, 0)
            for r in written
            if before.get(r, 0) & ~after.get(r, 0)
        }
        if not any(after.get(r, 0) for r in written):
            return _Hop(node, stmt, {}, [], [], False, lost) if lost else None
        names = [
            n
            for n in dict.fromkeys(_statement_tokens(stmt))
            if self._depends(before, [n])
        ]
        source_spans = {n: self._spans(before, n)[0] for n in names}
        probe = self._build_hop_probe(stmt, before, written, source_spans)
        stored = self._apply(stmt, probe, node)
        produced = {
            r: bits
            for r in written
            if (bits := stored.get(r, 0) & ~probe.get(r, 0) & after.get(r, 0))
        }
        if not produced:
            return _Hop(node, stmt, {}, [], [], False, lost) if lost else None
        sources, spans = self._hop_sources(
            stmt, node, names, source_spans, probe, produced
        )
        seed, self.read_seed = self.read_seed, {}
        try:
            no_seed = self._apply(stmt, probe, node) if seed else stored
        finally:
            self.read_seed = seed
        starts = any(
            no_seed.get(r, 0) & bits != bits for r, bits in produced.items()
        ) or self._from_start(spans, before)
        if starts and not sources:
            sources = [self.start_label]
        return _Hop(node, stmt, produced, sources, spans, starts, lost)

    def _controlled_hop(
        self,
        node: int,
        stmt: Any,
        before: State,
        states: dict[int, State],
        deciders: list[int],
    ) -> _Hop | None:
        """A statement that stores a value only because a dependent decision
        let it run (implicit flow): the decision's reads are its sources."""
        written = self._written(stmt)
        probe = dict(before)
        for r in written:
            probe.pop(r, None)
        self._ctl = True
        try:
            stored = self._apply(stmt, probe, node)
        finally:
            self._ctl = False
        produced = {
            r: bits for r in written if (bits := stored.get(r, 0) & ~probe.get(r, 0))
        }
        if not produced:
            return None
        for d in deciders:
            decision = self.graph.node_stmt[d]
            state = states.get(d, {})
            reads = [
                n
                for n in dict.fromkeys(_statement_tokens(decision))
                if self._depends(state, [n])
            ]
            if not reads:
                continue
            spans = [sp for n in reads for sp in self._spans(state, n)[0]]
            starts = self._from_start(spans, state)
            kind = str(getattr(decision, "statement_type", type(decision).__name__))
            where = _where(*self._locate(decision))
            return _Hop(
                node, stmt, produced, reads, spans, starts, under=f"{kind} at {where}"
            )
        return None

    def _decision_evidence(
        self,
        preds: list[list[int]],
        hops: dict[int, _Hop],
        states: dict[int, State],
        deciders: list[int],
    ) -> list[EvidenceStep]:
        """A chain to the first decision that controls a WRITE, then the
        decision itself: why the WRITE runs (or what it writes) only for
        some values of the start."""
        for d in deciders:
            stmt = self.graph.node_stmt[d]
            state = states.get(d, {})
            reads = [
                n
                for n in dict.fromkeys(_statement_tokens(stmt))
                if self._depends(state, [n])
            ]
            spans = [s for n in reads for s in self._spans(state, n)[0]]
            probe = _Hop(d, stmt, {}, reads, spans, False)
            if self._from_start(spans, state):
                chain: list[_Hop] = []
            else:
                chain = _chain_from(preds, hops, probe)
                if not chain:
                    continue
            file, line = self._locate(stmt)
            step = EvidenceStep(
                line=line,
                statement=str(getattr(stmt, "statement_type", type(stmt).__name__)),
                reads=reads,
                writes=["(decides what this WRITE holds, or whether it runs)"],
                file=file,
            )
            return [self._hop_step(h) for h in chain] + [step]
        return []

    def _from_start(self, spans: Iterable[_Span], state: State) -> bool:
        """True when a span reads the start's own bytes (where it was seeded,
        and still dependent there)."""
        for span in spans:
            seeded = self.entry_seed.get(span.root, 0) | self.read_seed.get(
                span.root, 0
            )
            if seeded & span.mask & state.get(span.root, 0):
                return True
        return False

    def _locate(self, stmt: Any) -> tuple[str | None, int | None]:
        loc = getattr(stmt, "location", None)
        line = loc.line if loc is not None else None
        if line is None or self.origin is None:
            return None, line
        found = self.origin(line)
        return (found[0], found[1]) if found else (None, line)

    def _hop_step(self, hop: _Hop) -> EvidenceStep:
        st = self.storage
        writes: list[str] = []
        for root, bits in sorted(hop.produced.items()):
            names = [f.name for f in st.fields_of(root, bits, st.full(root))]
            writes += names[:4] + (["..."] if len(names) > 4 else [])
        stmt = hop.stmt
        kind = str(getattr(stmt, "statement_type", type(stmt).__name__))
        if hop.under:
            kind += f" (runs only on some values: {hop.under} reads)"
        file, line = self._locate(stmt)
        return EvidenceStep(
            line=line, statement=kind, reads=list(hop.sources), writes=writes, file=file
        )

    def _explain(
        self, report: ValueReachReport, hops: dict[int, _Hop], states: dict[int, State]
    ) -> list[str]:
        if report.incomplete:
            return []
        start = self.start_label or report.start
        out: list[str] = []
        first = sorted(
            (
                h
                for h in hops.values()
                if h.starts
                and h.produced
                and not (isinstance(h.stmt, IOReadStatement) and not h.stmt.into_target)
            ),
            key=lambda h: h.line,
        )
        if first:
            shown = "; ".join(self._hop_step(h).to_text() for h in first[:5])
            more = f" (and {len(first) - 5} more)" if len(first) > 5 else ""
            out.append(f"{start}'s value goes to: {shown}{more}")
        elif not report.decisions:
            out.append(
                f"no statement on a path the program runs reads {start}'s bytes "
                "into anything else"
            )
        lost = sorted((h for h in hops.values() if h.lost), key=lambda h: h.line)
        shown_lost = []
        for hop in lost[:5]:
            st = self.storage
            names = [
                f.name
                for r, bits in sorted(hop.lost.items())
                for f in st.fields_of(r, bits, st.full(r))
            ]
            kind = str(getattr(hop.stmt, "statement_type", type(hop.stmt).__name__))
            where = _where(*self._locate(hop.stmt))
            shown_lost.append(f"{where}: {kind} overwrites {', '.join(names[:4])}")
        if shown_lost:
            out.append(
                f"values that depend on {start} are overwritten with values that "
                "do not: " + "; ".join(shown_lost)
            )
        has_write = any(
            isinstance(s, (IOWriteStatement, IORewriteStatement)) and n in states
            for n, s in self.graph.node_stmt.items()
        )
        if has_write:
            out.append(
                "no WRITE or REWRITE runs while its record holds a byte that "
                f"depends on {start}"
            )
        else:
            out.append("no WRITE or REWRITE on a path the program runs")
        if report.at_exit:
            shown_exit = ", ".join(f.name for f in report.at_exit[:6])
            out.append(
                f"at the program's end, LINKAGE items still depend on it: {shown_exit}"
            )
        return out


_TRANSFER_HANDLERS: tuple[
    tuple[type | tuple[type, ...], Callable[[_Pass, Any, State, int], bool]], ...
] = (
    (MoveStatement, _Pass._transfer_move),
    (ComputeStatement, _Pass._transfer_compute),
    (ArithmeticStatement, _Pass._transfer_arithmetic),
    (IOReadStatement, _Pass._transfer_read),
    ((IOWriteStatement, IORewriteStatement), _Pass._transfer_write),
    (InitializeStatement, _Pass._transfer_initialize),
    (SetStatement, _Pass._transfer_set),
    (IOAcceptStatement, _Pass._transfer_accept),
    (StringStatement, _Pass._transfer_string),
    (ExecSQLStatement, _Pass._select_into),
    (UnstringStatement, _Pass._transfer_unstring),
    (InspectStatement, _Pass._transfer_inspect),
    (CallStatement, _Pass._transfer_call),
    ((*_READ_ONLY_TYPES, PerformStatement, SearchStatement), _Pass._transfer_read_only),
)


@dataclass
class _Hop:
    node: int
    stmt: Any
    #: storage root -> bytes this statement stored a dependent value into.
    produced: dict[str, int]
    sources: list[str]
    spans: list[_Span]
    #: True when what it stores comes from the start itself.
    starts: bool
    #: storage root -> dependent bytes it overwrote with independent ones.
    lost: dict[str, int] = field(default_factory=dict)
    #: The decision that makes it store a dependent value (implicit flow).
    under: str | None = None

    @property
    def line(self) -> int:
        loc = getattr(self.stmt, "location", None)
        return loc.line if loc is not None and loc.line is not None else 0


#: Most statements in one evidence chain, and most chains tried per write.
_MAX_CHAIN = 40
_MAX_SEARCH = 5_000


def _preds(graph: _Graph) -> list[list[int]]:
    """Predecessors of every node, PERFORM returns included (a range's end
    leads back to the node after each PERFORM of it)."""
    preds: list[list[int]] = [[] for _ in graph.succ]
    for node, outs in enumerate(graph.succ):
        for target, _outcome in outs:
            preds[target].append(node)
    rets: dict[int, list[int]] = {}
    for node, ctx in graph.ret_of.items():
        rets.setdefault(ctx, []).append(node)
    for _site, returns in graph.calls.items():
        for ctx, after in returns:
            preds[after].extend(rets.get(ctx, []))
    return preds


def _reaching(
    preds: list[list[int]], hops: dict[int, _Hop], node: int, root: str, mask: int
) -> list[_Hop]:
    """Hops that store into *root*'s ``mask`` bytes on some path to *node*
    with no statement in between overwriting them: the definitions that
    reach it, nearest first."""
    found: list[_Hop] = []
    seen = {node}
    queue = [(p, mask) for p in preds[node]]
    steps = 0
    while queue and steps < _MAX_SEARCH * 10:
        steps += 1
        n, want = queue.pop(0)
        if n in seen:
            continue
        seen.add(n)
        hop = hops.get(n)
        if hop is not None:
            stored = hop.produced.get(root, 0) & want
            if stored:
                found.append(hop)
            # Bytes stored or overwritten here: nothing earlier reaches them.
            want &= ~(stored | hop.lost.get(root, 0))
            if not want:
                continue
        queue.extend((p, want) for p in preds[n])
    return found


def _chain(
    preds: list[list[int]],
    hops: dict[int, _Hop],
    write_node: int,
    root: str,
    bits: int,
) -> list[_Hop]:
    """A chain of hops, start first, that stores dependent bytes into
    *root* (``bits``) for the WRITE at *write_node*."""
    first = hops.get(write_node)
    if first is not None and first.produced.get(root, 0) & bits:
        if first.starts:
            return [first]
        found = _chain_from(preds, hops, first)
        return [*found, first] if found else []
    wanted = _Hop(write_node, None, {}, [], [_Span(root, bits, None)], False)
    return _chain_from(preds, hops, wanted)


def _target_names(stmt: Any) -> set[str]:
    """The names a statement stores into (subscripts and qualifiers left
    out): what a probe of its effect must not keep."""
    names: list[str] = []
    if isinstance(stmt, (MoveStatement, ComputeStatement)):
        names += list(stmt.targets)
    elif isinstance(stmt, ArithmeticStatement):
        names += [*getattr(stmt, "targets", []), *getattr(stmt, "givings", [])]
        remainder = getattr(stmt, "remainder", None)
        if remainder:
            names.append(str(remainder))
    elif isinstance(stmt, IOReadStatement) and stmt.into_target:
        names.append(stmt.into_target)
    elif isinstance(stmt, (IOWriteStatement, IORewriteStatement)) and stmt.record_name:
        names.append(stmt.record_name)
    elif isinstance(stmt, StringStatement) and stmt.into_target:
        names.append(stmt.into_target)
    elif isinstance(stmt, UnstringStatement):
        names += [p["target"] for p in stmt.into_targets if p.get("target")]
    out: set[str] = set()
    for name in names:
        refs = operand_refs(str(name))
        if refs:
            out.add(refs[0][0].split("(")[0].split()[0].upper())
    return out


def _chain_from(
    preds: list[list[int]], hops: dict[int, _Hop], last: _Hop
) -> list[_Hop]:
    """A chain of hops, start first, feeding what *last* reads, each one a
    definition that reaches the next."""
    queue: list[tuple[_Hop, ...]] = [(last,)]
    seen: set[int] = set()
    steps = 0
    while queue and steps < _MAX_SEARCH:
        path = queue.pop(0)
        if len(path) > 1 and path[-1].starts:
            return list(reversed(path[1:]))
        if len(path) >= _MAX_CHAIN:
            continue
        tail = path[-1]
        candidates: list[_Hop] = []
        for span in tail.spans:
            candidates += _reaching(preds, hops, tail.node, span.root, span.mask)
        candidates.sort(key=lambda h: not h.starts)
        for hop in candidates:
            steps += 1
            if hop.node in seen:
                continue
            seen.add(hop.node)
            queue.append((*path, hop))
    return []


def _is_value_decision(stmt: Any) -> bool:
    if isinstance(stmt, (IfStatement, EvaluateStatement, SearchStatement)):
        return True
    if isinstance(stmt, PerformStatement):
        return stmt.perform_type in ("UNTIL", "VARYING", "TIMES")
    if isinstance(stmt, GoStatement):
        return bool(stmt.depending_on_variable)
    if isinstance(stmt, (ArithmeticStatement, ComputeStatement)):
        return bool(stmt.on_size_error or stmt.not_on_size_error)
    if isinstance(stmt, (StringStatement, UnstringStatement)):
        return bool(stmt.on_overflow or stmt.not_on_overflow)
    return False


def _join(into: State, other: State) -> bool:
    """Merge *other* into *into*: dependent bytes add up, a constant stays
    only where both agree. True when *into* changed."""
    grew = False
    for root, bits in other.items():
        if root.startswith(_CONST):
            continue
        have = into.get(root, 0)
        if bits & ~have:
            into[root] = have | bits
            grew = True
    for key in [k for k in into if k.startswith(_CONST)]:
        if other.get(key) != into[key]:
            del into[key]
            grew = True
    return grew


def _encode(data: str) -> int:
    return int.from_bytes(data.encode("latin-1"), "big") + 1


def _decode(code: int, length: int) -> str:
    return (code - 1).to_bytes(length, "big").decode("latin-1")


def _text_of_literal(text: str) -> str | None:
    t = text.strip()
    if len(t) >= 2 and t[0] == t[-1] and t[0] in "\"'":
        return unquote_literal(t)
    return None


def _literal_bytes(literal: str, f: _Field) -> str | None:
    """The bytes ``MOVE literal TO f`` stores, when it can be told exactly."""
    text = literal.strip()
    upper = text.upper()
    fill = _FIGURATIVE_FILL.get(upper)
    if fill is not None:
        if f.kind == _NUM and not fill.isdigit():
            return None
        return fill * f.length
    quoted = _text_of_literal(text)
    if quoted is not None:
        if f.kind != _TEXT:
            return None
        return quoted[: f.length].ljust(f.length)
    if not text.isdigit():
        return None
    if f.kind == _NUM:
        return text.zfill(f.length) if len(text) <= f.length else None
    return text[: f.length].ljust(f.length) if f.kind == _TEXT else None


def _plain(stmt: Any) -> bool:
    """A data statement with no control flow of its own."""
    if isinstance(stmt, (ComputeStatement, ArithmeticStatement)):
        return not (stmt.on_size_error or stmt.not_on_size_error)
    if isinstance(stmt, StringStatement):
        return not (stmt.on_overflow or stmt.not_on_overflow)
    return isinstance(stmt, (MoveStatement, InitializeStatement, SetStatement))
