"""ConstantFolder: forward constant folding over a straight-line statement
chain, seeded by a scenario's own mock-supplied IN values.

Phase 7 tier 2 of the `gen-fixtures` program-scoped test-data initiative (see
`design/cobol/plans/2026-08-02-program-data-generation-design.md`). A single forward
walk of the entry paragraph's statement chain -- following non-looping
PERFORMs inline, exactly like a subroutine call executed once -- tracking
which data items hold a knowable literal value after a MOVE or a simple
arithmetic/COMPUTE statement. The walk falls through from the entry
paragraph into each following paragraph until it stops. Any field the walked
chain DISPLAYs or WRITEs with the same known value at every such site becomes a
``kind="field_equals"`` :class:`~lucille.cobol.generators.data.bundle.Expectation`
(built by ``program_fixtures.py``, not this module -- this module only
answers "what is knowable").

**No generated value may be wrong: exact by construction, or absent.** Every
choice below resolves ambiguity by leaving a field unknown (poisoned) rather
than guessing:

* A ``PERFORM ... UNTIL``/``VARYING``/``TIMES`` loop may run zero or many
  times, so nothing inside it is knowable at fold time -- every field its
  body could write is poisoned, and the walk continues *after* the loop (it
  still executes; the walk just cannot see inside it).
* An ``IF``/``EVALUATE`` whose condition the walk can decide from values it
  already knows (see ``_decide``) runs only the arm it selects: that arm is
  walked like the main line and the others never run. Anything it cannot
  decide -- an operand the walk does not know, an ordering comparison
  between alphanumeric values (its answer depends on the collating
  sequence, EBCDIC on the mainframe and ASCII under GnuCOBOL), a THRU range
  on text, a subscripted operand -- leaves the statement undecided, and
  every field either arm could write is poisoned the same way a loop body
  is.
* A conditional handler body (``AT END``/``INVALID KEY``/``ON SIZE ERROR``/
  ``ON OVERFLOW``/``ON EXCEPTION``/``AT EOP`` and their ``NOT`` variants) may
  or may not fire, so every field it could write is poisoned the same way an
  ``IF`` arm is.
* ``DIVIDE`` folds only the forms whose semantics are unambiguous now that
  ``DivideStatement.division_mode`` records BY vs INTO (the two invert
  dividend/divisor order): mode-less nodes, ROUNDED, the nonstandard
  ``DIVIDE a BY b`` without GIVING, non-exact quotients, and every
  REMAINDER target are all still poisoned -- see ``_fold_divide``. A ``/``
  inside a COMPUTE expression tree goes through the same ``_exact_divide``
  gate, so both spellings of a division hold the same contract.
* ROUNDED, CORRESPONDING, and any target this module cannot resolve to an
  elementary numeric/text field are all poisoned rather than approximated.
* A numeric MOVE/arithmetic result is only ever recorded when it fits its
  target field's PICTURE *exactly* -- no rounding, no truncation, no sign
  coercion. Real COBOL truncation rules for an overflowing MOVE are
  well-defined, but replicating them exactly is out of scope for v1; an
  overflowing result is poisoned instead of guessed.
* Every DISPLAY/WRITE in the program is a site: one inside an arm, loop or
  handler records "unknown", and one the walk never reached (past a GO TO,
  DECLARATIVES, dead code) vetoes the field at the end. A GO TO / EXIT
  PARAGRAPH / NEXT SENTENCE the walk cannot follow puts it in "uncertain"
  mode, where every later write poisons instead of folding. An EXEC CICS
  RETURN / XCTL / ABEND ends the walk like GOBACK; a RETURN or XCTL with
  RESP or NOHANDLE, which goes on when it fails, makes it uncertain.
* A ``DISPLAY`` operand is an observation point when it resolves directly
  to an elementary field; a ``WRITE`` of a group record observes every
  elementary field under it.
* A reported field must also still hold its value when the entry paragraph
  returns: a test harness PERFORMs the entry paragraph and checks fields
  there (lucille mock's ``EXPECT`` runs after the PERFORM, wherever it is
  written). A field the entry paragraph changes after showing it is not
  reported, and neither is anything when a main-line GO TO leaves the entry
  paragraph for code the walk does not follow.
"""

from __future__ import annotations

import re
import weakref
from collections.abc import Iterator
from contextvars import ContextVar
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from fractions import Fraction
from typing import TYPE_CHECKING, Any

from .._literals import unquote_literal
from .._vocabulary import FIGURATIVE_CONSTANTS, SPACE_WORDS, ZERO_WORDS
from ..models.data_items import CobolDataItem, RenamesItem
from ..models.program import CobolParagraph, CobolProgram
from ..models.statements.arithmetic import (
    AddStatement,
    ArithmeticStatement,
    ComputeStatement,
    DivideStatement,
    MultiplyStatement,
    SubtractStatement,
)
from ..models.statements.base import (
    ArithmeticExpression,
    CobolExpression,
    ConditionalExpression,
    FunctionCall,
    LogicalExpression,
    iter_clause_bodies,
)
from ..models.statements.call import CallStatement
from ..models.statements.control import (
    EvaluateStatement,
    GoStatement,
    IfStatement,
    PerformStatement,
    StopStatement,
)
from ..models.statements.data import DisplayStatement, MoveStatement
from ..models.statements.io import IOAcceptStatement, IOReadStatement, IOWriteStatement
from ..models.statements.misc import (
    ExitStatement,
    GobackStatement,
    InvokeStatement,
    MergeStatement,
    NextSentenceStatement,
    SortStatement,
)
from ._cics import cics_exit_kind, cics_terminator_kind
from ._files import same_record_area_groups
from ._names import strip_subscripts
from ._procedures import ProcedureIndex, enclosing_section, statement_qualifier

if TYPE_CHECKING:
    # Same shape as constraints.py's own guard: lucille.cobol.generators
    # (reached via generators/__init__.py's import chain) constructs
    # ConstantFolder, so a top-level import of the program-layout index here
    # would be circular. Every use below is a type annotation only.
    from ..layout.fields import FieldSpec
    from ..layout.program import ProgramLayoutIndex

# FieldCategory has no such cycle (generators/data/layout.py has zero
# dependency back into lucille.cobol.analysis) -- domains.py already imports it
# the same way, unguarded.
from ..layout.fields import FieldCategory, all_literal_operand
from ..layout.program import split_qualified_name

_NUMERIC_LITERAL_RE = re.compile(r"^[+-]?\d+(\.\d+)?$")
_QUOTED_LITERAL_RE = re.compile(r'^(["\'])(.*)\1$', re.DOTALL)
#: The figurative constant ZERO in all three spellings: numeric zero moved
#: into a numeric field, a run of "0" characters into an alphanumeric one.
_ZERO_FIGURATIVES = ZERO_WORDS
#: A subscript or reference-modification suffix: ``WS-T ( 1 )``, ``WS-B(1:1)``.

#: Statement visits the main walk may make before giving up. Fall-through
#: makes the walk follow real control flow, which re-walks a PERFORMed
#: paragraph each time control reaches it -- quadratic for a chain of
#: paragraphs that each PERFORM the next and never STOP RUN. Past this
#: budget the fold reports nothing rather than a partial (possibly wrong)
#: answer.
_MAX_WALK_STEPS = 50_000

#: `_Procedures.ordered` key prefix for a SECTION header (a marker, never a
#: paragraph) and for a paragraph with no name (statements written straight
#: under a SECTION header, or straight under PROCEDURE DIVISION). Neither
#: can collide with a COBOL name.
_SECTION_KEY = "\x00SECTION:"
_UNNAMED_KEY = "\x00UNNAMED:"

_TEXT_CATEGORIES = frozenset(
    {FieldCategory.ALPHANUMERIC, FieldCategory.ALPHABETIC, FieldCategory.NATIONAL}
)


def _safe_resolve(index: ProgramLayoutIndex, name: str) -> Any:
    """`ProgramLayoutIndex.resolve()`, guarded against garbage tokens.

    This module's fallback for an unmodeled statement type poisons every
    name in its raw `.operands` list (see `_walk_one`), which is not always
    a clean data-name -- a stray `"."` token has been observed leaking into
    an operand list for at least one real-world program (a parser artifact,
    not something this module can prevent at the source). A punctuation-only
    token can never be a real COBOL data-name, so it is filtered out before
    ever reaching `resolve()`, rather than relying solely on that method's
    own defenses against malformed input."""
    if not name or not name.strip(" ."):
        return None
    return index.resolve(name)


def _base_name(name: str) -> tuple[str, bool]:
    """*name* without any subscript / reference-modification suffix, and
    whether one was there. ``WS-T ( 1 )`` and ``WS-B(1:1)`` both name storage
    inside ``WS-T``/``WS-B`` that this walk does not model position by
    position, so a write through either poisons the base item as a whole."""
    text = (name or "").strip()
    return strip_subscripts(text), "(" in text


class _LayoutFacts:
    """What the walk needs to know about a program's storage *beyond* what
    `ProgramLayoutIndex.resolve()` answers (which only ever finds elementary
    fields): which qualified leaves sit under each group item, which leaves
    share bytes through a REDEFINES chain, and which are JUSTIFIED. Built
    once per index from the raw `CobolDataItem` trees and cached weakly."""

    __slots__ = (
        "groups",
        "leaves",
        "aliases",
        "justified",
        "renames",
        "shared",
        "_drop_under_cache",
    )

    def __init__(self) -> None:
        #: UPPERCASED bare group/record name -> qualified paths of every
        #: group item carrying that name (a name may repeat across records).
        self.groups: dict[str, list[str]] = {}
        #: Every elementary leaf, as its qualified name (the env key shape).
        self.leaves: list[str] = []
        #: Leaf -> the shared alias equivalence class of leaves whose bytes
        #: it shares via REDEFINES / same-record-area (includes the leaf
        #: itself). All leaves in one class reference the same set object so
        #: building and invalidating a large BMS-map REDEFINES stays O(N)
        #: instead of O(N^2).
        self.aliases: dict[str, set[str]] = {}
        #: Leaves declared JUSTIFIED (RIGHT).
        self.justified: set[str] = set()
        #: UPPERCASED level-66 RENAMES name -> every leaf whose bytes it
        #: covers. A 66 is not a `CobolDataItem` (the index never resolves
        #: it), so without this a write through the alias poisoned nothing.
        self.renames: dict[str, list[str]] = {}
        #: Leaves under a GLOBAL or EXTERNAL item: storage another program
        #: (a contained program, or any program declaring the same EXTERNAL
        #: name) can write, so every CALL / INVOKE may change them.
        self.shared: set[str] = set()
        self._drop_under_cache: dict[str, frozenset[str]] = {}

    def link_alias_group(self, members: set[str]) -> None:
        """Merge *members* and any existing alias classes touching them into
        one shared equivalence class."""
        if len(members) < 2:
            return
        merged = set(members)
        seen_ids: set[int] = set()
        for leaf in members:
            existing = self.aliases.get(leaf)
            if existing is not None and id(existing) not in seen_ids:
                seen_ids.add(id(existing))
                merged.update(existing)
        for leaf in merged:
            self.aliases[leaf] = merged

    def leaves_under(self, qpath: str) -> list[str]:
        prefix = qpath + "."
        return [
            leaf for leaf in self.leaves if leaf == qpath or leaf.startswith(prefix)
        ]

    def drop_under_targets(self, qpath: str) -> frozenset[str]:
        """Every leaf under *qpath* plus every REDEFINES/file-record alias of
        those leaves, deduplicated and cached per *qpath*."""
        cached = self._drop_under_cache.get(qpath)
        if cached is not None:
            return cached
        targets: set[str] = set()
        seen_ids: set[int] = set()
        for leaf in self.leaves_under(qpath):
            targets.add(leaf)
            group = self.aliases.get(leaf)
            if group is not None and id(group) not in seen_ids:
                seen_ids.add(id(group))
                targets.update(group)
        frozen = frozenset(targets)
        self._drop_under_cache[qpath] = frozen
        return frozen


_FACTS_CACHE: weakref.WeakKeyDictionary[Any, _LayoutFacts] = weakref.WeakKeyDictionary()


class _ProgramWalk:
    """What a fold reads off the program's statement tree and nothing else,
    computed once per program instead of once per fold (#374).

    ``gen-fixtures --scenarios all`` folds the same program twice per
    scenario, and every fold re-walked the whole PROCEDURE DIVISION for its
    READ and DISPLAY/WRITE sites and recomputed every statement's nested
    lists: quadratic in program size.  The statement tree does not change
    between folds (the same assumption ``_FACTS_CACHE`` makes of the index).

    Kept per *index*, not per AST: everything here leads back to the AST
    (a statement's ``parent`` chain, ``index.ast``), so a weak-keyed entry
    on the AST would hold its own key alive and no folded program would ever
    be freed.  Nothing in the AST leads to the index, so an entry keyed on
    the index goes when the index does.  :attr:`program` is a weak
    reference, checked on every lookup, so an index folded with a different
    AST does not reuse this one's walk.
    """

    __slots__ = ("nested", "program", "statements", "unseeded")

    def __init__(self, ast: CobolProgram) -> None:
        self.program: weakref.ref[CobolProgram] = weakref.ref(ast)
        #: The fold with no seed values, by the ``success_skipped`` set it
        #: was folded under (#591 makes the result depend on it): the same
        #: for every scenario of one program, and ``gen-fixtures`` asks for
        #: it once per scenario.
        self.unseeded: dict[frozenset[int], ConstantFoldResult] = {}
        #: ``_procedure_statements`` results, by the *types* asked for.
        self.statements: dict[Any, list[Any]] = {}
        #: ``_nested_statement_lists`` results, by ``id(stmt)``; the
        #: statement is kept beside its lists so a reused id cannot match.
        self.nested: dict[int, tuple[Any, list[list[Any]]]] = {}


_WALK_CACHE: weakref.WeakKeyDictionary[Any, _ProgramWalk] = weakref.WeakKeyDictionary()
#: The program walk of the fold running now; ``None`` outside one.
_CURRENT_WALK: ContextVar[_ProgramWalk | None] = ContextVar(
    "_CURRENT_WALK", default=None
)


def _program_walk(ast: CobolProgram, index: ProgramLayoutIndex) -> _ProgramWalk:
    try:
        cached = _WALK_CACHE.get(index)
    except TypeError:  # an index that cannot be weakly referenced
        cached = None
    if cached is None or cached.program() is not ast:
        cached = _ProgramWalk(ast)
        try:
            _WALK_CACHE[index] = cached
        except TypeError:
            pass
    return cached


def _facts(index: ProgramLayoutIndex) -> _LayoutFacts:
    try:
        cached = _FACTS_CACHE.get(index)
    except TypeError:  # an index that cannot be weakly referenced
        cached = None
    if cached is not None:
        return cached
    facts = _LayoutFacts()
    records_method = getattr(index, "records", None)
    top_level: list[CobolDataItem] = (
        list(records_method()) if callable(records_method) else []
    )
    for record in top_level:
        _collect_facts(record, (), facts)
    # A top-level ``01 B REDEFINES A`` has the section's records as its
    # sibling list; every section is pooled here, which can only widen the
    # alias set (an over-approximation that poisons more, never less).
    _link_redefines(top_level, (), facts)
    _link_file_records(index, facts)
    _collect_renames(index, facts)
    try:
        _FACTS_CACHE[index] = facts
    except TypeError:
        pass
    return facts


def _collect_renames(index: ProgramLayoutIndex, facts: _LayoutFacts) -> None:
    """Map every level-66 ``RENAMES a [THRU b]`` to the leaves it covers:
    the declaration-order run from *a*'s first leaf to *b*'s last. When the
    run cannot be pinned down exactly (an ambiguous or cross-record span),
    every leaf of the record(s) involved is taken instead -- poisoning more,
    never less."""
    ast = getattr(index, "ast", None)
    get_division = getattr(ast, "get_division", None)
    data_div = get_division("DATA") if callable(get_division) else None
    if data_div is None:
        return
    for section in getattr(data_div, "children", None) or []:
        for node in getattr(section, "children", None) or []:
            if isinstance(node, RenamesItem) and node.name:
                covered = _renames_leaves(node, index, facts)
                if covered:
                    facts.renames.setdefault(node.name.upper(), []).extend(covered)


def _renames_leaves(
    item: RenamesItem, index: ProgramLayoutIndex, facts: _LayoutFacts
) -> list[str]:
    first, first_exact = _span_leaves(item.renames_from, index, facts)
    last, last_exact = _span_leaves(
        item.renames_through or item.renames_from, index, facts
    )
    if first and last and first_exact and last_exact:
        start, end = first[0], last[-1]
        if (
            start in facts.leaves
            and end in facts.leaves
            and start.split(".")[0] == end.split(".")[0]
        ):
            i, j = facts.leaves.index(start), facts.leaves.index(end)
            if i <= j:
                return facts.leaves[i : j + 1]
    records = {leaf.split(".")[0] for leaf in [*first, *last]}
    return [leaf for record in sorted(records) for leaf in facts.leaves_under(record)]


def _span_leaves(
    name: str | None, index: ProgramLayoutIndex, facts: _LayoutFacts
) -> tuple[list[str], bool]:
    """Leaves a RENAMES operand names, in declaration order -- the
    elementary field itself, or every leaf under the group item -- and
    whether that answer is unambiguous (a group name declared more than
    once returns every candidate's leaves, flagged inexact, so the caller
    widens to the whole record)."""
    if not name or not name.strip(" ."):
        return [], False
    resolved = _safe_resolve(index, name)
    if resolved is not None:
        return [resolved.spec.qualified_name], True
    wanted = name.strip().upper()
    paths = facts.groups.get(wanted, [])
    if not paths:
        # An ambiguous elementary name (`resolve()` refuses to pick one):
        # every leaf of that name, flagged inexact.
        return [
            leaf for leaf in facts.leaves if leaf.rsplit(".", 1)[-1].upper() == wanted
        ], False
    leaves = [leaf for qpath in paths for leaf in facts.leaves_under(qpath)]
    return leaves, len(paths) == 1


def _renames_paths(index: ProgramLayoutIndex, name: str) -> list[str]:
    """Leaves covered by *name* when it is a level-66 RENAMES alias."""
    return list(_facts(index).renames.get(name.strip().upper(), []))


def _data_children(item: CobolDataItem) -> list[CobolDataItem]:
    # Same filter as CobolDataItem._direct_data_children: level-88/66 nodes
    # are not CobolDataItems, and a level-77 misfiled under a preceding item
    # by level-number nesting is a standalone record, not a child.
    return [
        child
        for child in item.children
        if isinstance(child, CobolDataItem) and child.level != 77
    ]


def _collect_facts(
    item: CobolDataItem,
    path: tuple[str, ...],
    facts: _LayoutFacts,
    shared: bool = False,
) -> None:
    qpath = (*path, item.name)
    qname = ".".join(qpath)
    shared = (
        shared
        or bool(getattr(item, "is_global", False))
        or bool(getattr(item, "is_external", False))
    )
    children = _data_children(item)
    if children:
        facts.groups.setdefault(item.name.upper(), []).append(qname)
        for child in children:
            _collect_facts(child, qpath, facts, shared)
        _link_redefines(children, qpath, facts)
        return
    facts.leaves.append(qname)
    if shared:
        facts.shared.add(qname)
    if getattr(item, "justified", False):
        facts.justified.add(qname)


def _link_redefines(
    siblings: list[CobolDataItem], path: tuple[str, ...], facts: _LayoutFacts
) -> None:
    """Union every leaf under a REDEFINES slot (``[base, redefiner, ...]``,
    chains included) into one alias class: a write to any of them may
    change the bytes every other one reads.

    Deliberately not built on ``layout_offsets._walk_redefines_chain``,
    despite both starting from the same ``item.redefines`` pointers: that
    function walks *one* item's own chain outward (for reporting its
    ``redefines_chain``, ordered, one-directional) and has no way to answer
    "which other siblings also redefine the same base" -- exactly what a
    write-invalidation alias class needs when more than one sibling
    redefines the same base item (``C REDEFINES B``, ``D REDEFINES B``: C
    and D share B's bytes with each other, not just with B, which a
    per-item chain walk never surfaces). The union-find below groups
    transitively-linked siblings into one set regardless of how many
    redefine the same base; a chain walk answers a different question and
    was checked before writing this rather than assumed different."""
    if len(siblings) < 2:
        return
    first_by_name: dict[str, int] = {}
    for position, sibling in enumerate(siblings):
        first_by_name.setdefault(sibling.name.upper(), position)
    parent = list(range(len(siblings)))

    def find(position: int) -> int:
        while parent[position] != position:
            parent[position] = parent[parent[position]]
            position = parent[position]
        return position

    linked = False
    for position, sibling in enumerate(siblings):
        target = (sibling.redefines or "").strip().upper()
        if not target or target not in first_by_name:
            continue
        other = first_by_name[target]
        if other == position:
            continue
        root_a, root_b = find(position), find(other)
        if root_a != root_b:
            parent[root_a] = root_b
            linked = True
    if not linked:
        return

    classes: dict[int, set[str]] = {}
    for position, sibling in enumerate(siblings):
        qname = ".".join((*path, sibling.name))
        classes.setdefault(find(position), set()).update(facts.leaves_under(qname))
    for members in classes.values():
        facts.link_alias_group(members)


def _link_file_records(index: ProgramLayoutIndex, facts: _LayoutFacts) -> None:
    """Union every leaf of every 01 record under one FD/SD into one alias
    class: the records of a file all implicitly redefine the same record
    area, so writing a field of one changes the bytes the others read --
    with no ``REDEFINES`` clause for `_link_redefines` to see.

    ``I-O-CONTROL. SAME RECORD AREA FOR f1 f2`` widens the class to every
    record of every file in the group: those records share one area too,
    across FDs, so a MOVE to an ``f1`` field changes what an ``f2`` field
    reads. (Plain ``SAME AREA`` shares no records and widens nothing.)"""
    file_names = getattr(index, "file_names", None)
    if not callable(file_names):
        return
    group_of: dict[str, int] = {}
    for position, group in enumerate(
        same_record_area_groups(getattr(index, "ast", None))
    ):
        for member in group:
            group_of[member] = position
    areas: dict[Any, list[CobolDataItem]] = {}
    for file_name in file_names():
        upper = file_name.upper()
        key: Any = ("same", group_of[upper]) if upper in group_of else upper
        areas.setdefault(key, []).extend(index.records_for_file(file_name))
    for records in areas.values():
        if len(records) < 2:
            continue
        members: set[str] = set()
        for record in records:
            members.update(facts.leaves_under(record.name))
        facts.link_alias_group(members)


def _group_paths(index: ProgramLayoutIndex, name: str) -> list[str]:
    """Qualified paths of the group item(s) *name* denotes -- bare, ``A OF
    B``, or dotted ``B.A``. Every match is returned: when a bare name is
    declared in more than one record the walk poisons all of them rather
    than guess which one the program meant."""
    # Local import: same circular-import guard as the TYPE_CHECKING-only
    # `ProgramLayoutIndex` import above -- a top-level import of
    # program_layout here would be circular (lucille.cobol.generators
    # constructs ConstantFolder).

    split = split_qualified_name(name)
    if split is None:
        return []
    base, qualifiers = split
    candidates = _facts(index).groups.get(base, [])
    if not qualifiers:
        return list(candidates)
    wanted = set(qualifiers)
    return [
        qpath
        for qpath in candidates
        if wanted <= {segment.upper() for segment in qpath.split(".")}
    ]


def _file_record_paths(index: ProgramLayoutIndex, file_name: str | None) -> list[str]:
    if not file_name:
        return []
    return [record.name for record in index.records_for_file(file_name)]


def _drop(qname: str, index: ProgramLayoutIndex, env: dict[str, Decimal | str]) -> None:
    """Forget *qname* -- and every leaf sharing its bytes through REDEFINES."""
    if not env:
        return
    env.pop(qname, None)
    aliases = _facts(index).aliases.get(qname)
    if not aliases:
        return
    if len(env) < len(aliases):
        for key in [k for k in env if k in aliases]:
            del env[key]
    else:
        for alias in aliases:
            env.pop(alias, None)


def _drop_under(
    qpath: str, index: ProgramLayoutIndex, env: dict[str, Decimal | str]
) -> None:
    """Forget every leaf under the group/record *qpath* (aliases included)."""
    if not env:
        return
    targets = _facts(index).drop_under_targets(qpath)
    prefix = qpath + "."
    if len(env) < len(targets):
        for key in [
            k for k in env if k in targets or k == qpath or k.startswith(prefix)
        ]:
            del env[key]
    else:
        for target in targets:
            env.pop(target, None)
        for key in [k for k in env if k == qpath or k.startswith(prefix)]:
            del env[key]


@dataclass
class ConstantFoldResult:
    """Fields whose value at every DISPLAY/WRITE site that observed them was
    the same known value -- what the program emitted there -- and still is
    when the entry paragraph returns."""

    known: dict[str, str] = field(default_factory=dict)
    #: Every keyed READ of an INDEXED file (see :func:`keyed_read_key`),
    #: keyed by ``(FILE-NAME, line)``: the value of each elementary leaf of
    #: the key it reads by, the same at every pass of the walk over it, or
    #: ``None`` when that is not knowable (a READ inside a branch or loop,
    #: one the walk never reached, a key the program never set). A
    #: successful keyed READ returns a record carrying exactly this key.
    #: Not part of :meth:`to_dict` -- it feeds fixture generation, not the
    #: bundle.
    read_keys: dict[tuple[str, int | None], dict[str, str] | None] = field(
        default_factory=dict
    )

    def to_dict(self) -> dict[str, Any]:
        return {"known": dict(self.known)}


class ConstantFolder:
    """Forward-walks a program's entry paragraph chain, folding what it can."""

    def fold(
        self,
        ast: CobolProgram,
        index: ProgramLayoutIndex,
        *,
        seed_values: dict[str, str] | None = None,
        success_skipped: frozenset[int] | set[int] = frozenset(),
    ) -> ConstantFoldResult:
        walk = _program_walk(ast, index)
        skipped = frozenset(success_skipped)
        if not seed_values:
            cached = walk.unseeded.get(skipped)
            if cached is not None:
                return _copy_result(cached)
        token = _CURRENT_WALK.set(walk)
        try:
            result = self._fold(ast, index, seed_values, skipped)
        finally:
            _CURRENT_WALK.reset(token)
        if not seed_values:
            walk.unseeded[skipped] = _copy_result(result)
        return result

    @staticmethod
    def _build_seed_env(
        index: ProgramLayoutIndex, seed_values: dict[str, str] | None
    ) -> dict[str, Decimal | str]:
        env: dict[str, Decimal | str] = {}
        seeds: dict[str, str] = seed_values if seed_values is not None else {}
        for name, raw in seeds.items():
            resolved = _safe_resolve(index, name)
            if resolved is None:
                continue
            seeded = _seed_value(raw, resolved.spec)
            if seeded is not None:
                env[resolved.spec.qualified_name] = seeded
        return env

    @staticmethod
    def _veto_unreached_sites(
        ast: CobolProgram, index: ProgramLayoutIndex, state: _WalkState
    ) -> None:
        # A DISPLAY/WRITE site the walk never reached (code after a GO TO,
        # code only a GO TO reaches, a DECLARATIVES procedure, ...) may emit
        # any value at all, so a field shown there is not knowable either --
        # "every site that observed it" must be every site, not just the
        # walked ones.
        for site in _observation_sites(ast):
            if id(site) in state.visited_sites or id(site) in state.dismissed_sites:
                continue
            for qname in _site_fields(site, index):
                state.observed.setdefault(qname, []).append(None)

    @staticmethod
    def _collect_known_values(
        index: ProgramLayoutIndex,
        state: _WalkState,
        entry_env: dict[str, Decimal | str] | None,
    ) -> dict[str, str]:
        # A field is reported only when every DISPLAY/WRITE site that
        # observed it saw the same known value -- the value the program
        # actually emitted there -- and the field still holds it when the
        # run ends, where a test harness checks it.
        known: dict[str, str] = {}
        for qname, values in state.observed.items():
            first = values[0]
            if first is None or any(value != first for value in values[1:]):
                continue
            if entry_env is None or entry_env.get(qname) != first:
                continue
            resolved = _safe_resolve(index, qname)
            if resolved is None:
                continue
            known[qname] = _render(first, resolved.spec)
        return known

    def _fold(
        self,
        ast: CobolProgram,
        index: ProgramLayoutIndex,
        seed_values: dict[str, str] | None,
        success_skipped: frozenset[int] = frozenset(),
    ) -> ConstantFoldResult:
        env = self._build_seed_env(index, seed_values)

        entry = _entry_paragraph(ast)
        if entry is None:
            return ConstantFoldResult(known={})

        procs = _ordered_paragraphs(ast)
        state = _WalkState(env=env, seed_env=dict(env))
        state.success_skipped = success_skipped
        # The entry paragraph, then -- unless the walk stopped (STOP RUN,
        # GOBACK, EXIT PROGRAM, GO TO) -- every following paragraph in
        # source order: control falls through a paragraph's end into the
        # next one, so a walk that stopped at the entry paragraph's last
        # statement missed every write and observation after it.
        entry_env: dict[str, Decimal | str] | None = None
        for paragraph in _fall_through_chain(entry, procs):
            if state.stopped:
                break
            if paragraph is not entry and entry_env is None:
                entry_env = dict(state.env)
            _walk_statements(
                paragraph.statements,
                index,
                procs,
                state,
                (
                    {procs.key_of[id(paragraph)]}
                    if paragraph.paragraph_name and id(paragraph) in procs.key_of
                    else set()
                ),
            )

        if state.exhausted:
            # The walk was cut short, so sites past the cut were never
            # observed: no reported value could be shown to be the only one.
            return ConstantFoldResult(
                known={}, read_keys=_read_key_values(ast, index, None)
            )

        self._veto_unreached_sites(ast, index, state)

        # A test harness PERFORMs the entry paragraph and checks fields when
        # it returns: at its end, or where a STOP RUN / GOBACK ended the
        # walk inside it. A main-line GO TO out of it went somewhere the
        # walk did not follow, so that point is unknown.
        if entry_env is None and not state.jumped:
            entry_env = dict(state.env)

        return ConstantFoldResult(
            known=self._collect_known_values(index, state, entry_env),
            read_keys=_read_key_values(ast, index, state),
        )


def _copy_result(result: ConstantFoldResult) -> ConstantFoldResult:
    """*result* with its own dicts, so a caller changing one cannot change
    the cached fold."""
    return ConstantFoldResult(
        known=dict(result.known),
        read_keys={
            site: dict(values) if values is not None else None
            for site, values in result.read_keys.items()
        },
    )


def keyed_read_key(stmt: IOReadStatement, index: ProgramLayoutIndex) -> str | None:
    """The data-name a READ looks its record up by, when it is a keyed read
    of an INDEXED file (RANDOM access, or DYNAMIC access without NEXT /
    PREVIOUS / FIRST / LAST): the ``KEY IS`` name, else the RECORD KEY.
    ``None`` for every other READ -- a sequential one returns whatever
    record comes next, and a RELATIVE file's key is not in its record."""
    facts = index.file_facts(stmt.file_name) if stmt.file_name else None
    if facts is None or (facts.organization or "").upper() != "INDEXED":
        return None
    if (facts.access_mode or "").upper() not in ("RANDOM", "DYNAMIC"):
        return None
    if stmt.access_mode:
        return None
    return stmt.key_name or facts.record_key


def _key_leaves(key_name: str, index: ProgramLayoutIndex) -> list[str]:
    leaves: list[str] = []
    for qpath, exact in _target_paths(key_name, index):
        if not exact:
            return []
        leaves.extend(_facts(index).leaves_under(qpath))
    return list(dict.fromkeys(leaves))


def _note_read_key(
    stmt: IOReadStatement,
    index: ProgramLayoutIndex,
    state: _WalkState,
    *,
    unknown: bool = False,
) -> None:
    """Record, at a keyed READ, the value its key holds (``None`` if any
    leaf of it is not known, or the caller cannot vouch for the env here)."""
    key_name = keyed_read_key(stmt, index)
    if key_name is None:
        return
    values: dict[str, Decimal | str] | None = None
    leaves = _key_leaves(key_name, index)
    if leaves and not unknown:
        found = {leaf: state.env[leaf] for leaf in leaves if leaf in state.env}
        values = found if len(found) == len(leaves) else None
    state.read_keys.setdefault(id(stmt), []).append(values)


def _read_key_values(
    ast: CobolProgram, index: ProgramLayoutIndex, state: _WalkState | None
) -> dict[tuple[str, int | None], dict[str, str] | None]:
    """`ConstantFoldResult.read_keys`: one entry per keyed READ in the
    PROCEDURE DIVISION, known only when every pass of the walk over it
    recorded the same fully-known key (and a READ sharing its file and line
    agrees)."""
    result: dict[tuple[str, int | None], dict[str, str] | None] = {}
    for stmt in _procedure_statements(ast, IOReadStatement):
        if keyed_read_key(stmt, index) is None:
            continue
        site = (
            (stmt.file_name or "").strip().upper(),
            stmt.location.line if stmt.location else None,
        )
        seen = state.read_keys.get(id(stmt), []) if state is not None else []
        rendered: dict[str, str] | None = None
        if seen and all(v is not None and v == seen[0] for v in seen):
            first = seen[0]
            assert first is not None
            rendered = {}
            for leaf, value in first.items():
                resolved = _safe_resolve(index, leaf)
                if resolved is None:
                    rendered = None
                    break
                rendered[leaf] = _render(value, resolved.spec)
        if site in result and result[site] != rendered:
            rendered = None
        result[site] = rendered
    return result


def _fall_through_chain(
    entry: CobolParagraph, procs: _Procedures
) -> list[CobolParagraph]:
    """*entry* followed by every paragraph after it in source order (across
    SECTION boundaries: control falls into the next section too)."""
    key = procs.key_of.get(id(entry))
    if key is None:
        return [entry]
    start = procs.ordered.index(key)
    return [procs.by_key[k] for k in procs.ordered[start:] if k in procs.by_key]


def _observation_sites(ast: CobolProgram) -> list[Any]:
    """Every DISPLAY and WRITE statement of the PROCEDURE DIVISION, nested
    ones (IF/EVALUATE/SEARCH arms, inline PERFORM bodies, handlers)
    included."""
    return _procedure_statements(ast, (DisplayStatement, IOWriteStatement))


def _procedure_statements(ast: CobolProgram, types: Any) -> list[Any]:
    """Every PROCEDURE DIVISION statement of *types*, nested ones included."""
    walk = _CURRENT_WALK.get()
    if walk is not None:
        cached = walk.statements.get(types)
        if cached is None:
            cached = walk.statements[types] = _collect_statements(ast, types)
        return cached
    return _collect_statements(ast, types)


def _collect_statements(ast: CobolProgram, types: Any) -> list[Any]:
    procedure = ast.get_division("PROCEDURE")
    if procedure is None:
        return []
    pending: list[list[Any]] = [list(p.statements) for p in procedure.paragraphs]
    for section in procedure._sections.values():
        pending.extend(list(p.statements) for p in section.paragraphs)
    sites: list[Any] = []
    seen: set[int] = set()
    while pending:
        for stmt in pending.pop():
            if id(stmt) in seen:
                continue
            seen.add(id(stmt))
            if isinstance(stmt, types):
                sites.append(stmt)
            pending.extend(_nested_statement_lists(stmt))
    return sites


def _site_operands(stmt: Any) -> list[str]:
    """The operands `_dispatch_one` marks observed for a DISPLAY/WRITE."""
    if isinstance(stmt, DisplayStatement):
        return list(stmt.display_items)
    if isinstance(stmt, IOWriteStatement) and stmt.record_name:
        return [stmt.record_name]
    return []


def _site_fields(stmt: Any, index: ProgramLayoutIndex) -> list[str]:
    """Qualified names of the elementary fields a DISPLAY/WRITE shows: each
    operand that resolves to one, and for a WRITE of a group record every
    named elementary field under it (a FILLER has no name a test could
    check)."""
    fields: list[str] = []
    for operand in _site_operands(stmt):
        resolved = _safe_resolve(index, operand)
        if resolved is not None:
            fields.append(resolved.spec.qualified_name)
        elif isinstance(stmt, IOWriteStatement):
            base, has_suffix = _base_name(operand)
            if not has_suffix:
                for qpath in _group_paths(index, base):
                    fields.extend(
                        leaf
                        for leaf in _facts(index).leaves_under(qpath)
                        if leaf.rsplit(".", 1)[-1].upper() != "FILLER"
                    )
    return fields


def _transfer_kind(stmt: Any) -> str | None:
    """``"jump"`` for a GO TO (control goes to code this walk does not
    follow), ``"skip"`` for a transfer that only skips forward inside the
    current paragraph / section / inline PERFORM / sentence, else None."""
    if isinstance(stmt, GoStatement):
        return "jump"
    if isinstance(stmt, NextSentenceStatement):
        return "skip"
    if isinstance(stmt, ExitStatement) and (stmt.exit_type or "") in {
        "PARAGRAPH",
        "SECTION",
        "PERFORM",
    }:
        return "skip"
    return None


def _ends_run(stmt: Any) -> bool:
    """STOP RUN, GOBACK, EXIT PROGRAM, or an EXEC CICS RETURN / XCTL / ABEND:
    the main line's `_walk_one` stops on these, but inside a branch arm /
    loop body / handler they mean the statements after the block may never
    run (#591). A RETURN or XCTL carrying RESP or NOHANDLE counts too: it
    leaves whenever it succeeds."""
    if cics_exit_kind(stmt) is not None:
        return True
    if isinstance(stmt, StopStatement):
        return (stmt.stop_type or "RUN").upper() == "RUN"
    if isinstance(stmt, GobackStatement):
        return True
    return isinstance(stmt, ExitStatement) and (stmt.exit_type or "") == "PROGRAM"


# -- walk state ---------------------------------------------------------------


class _WalkState:
    __slots__ = (
        "env",
        "seed_env",
        "observed",
        "stopped",
        "read_files",
        "accepted",
        "steps",
        "exhausted",
        "visited_sites",
        "uncertain",
        "read_keys",
        "success_skipped",
        "dismissed_sites",
        "jumped",
    )

    def __init__(
        self,
        env: dict[str, Decimal | str],
        seed_env: dict[str, Decimal | str] | None = None,
    ) -> None:
        self.env = env
        #: The scenario's own mock-supplied values, as typed at fold start:
        #: what the FIRST READ of a file / ACCEPT of a target puts back into
        #: `env`, whatever the chain MOVEd there beforehand.
        self.seed_env: dict[str, Decimal | str] = seed_env if seed_env else {}
        #: Qualified name -> the env value at each DISPLAY/WRITE site that
        #: observed it, in walk order (``None`` where it was unknown).
        self.observed: dict[str, list[Decimal | str | None]] = {}
        self.stopped = False
        #: UPPERCASED file names already READ on the walked path (loop and
        #: branch bodies included), so a later READ is known to be past the
        #: single mocked record and poisons rather than re-seeds.
        self.read_files: set[str] = set()
        #: UPPERCASED ACCEPT targets already ACCEPTed, same idea.
        self.accepted: set[str] = set()
        #: Statements visited by the main walk, against `_MAX_WALK_STEPS`.
        self.steps = 0
        #: Set when the budget ran out; `fold()` then reports nothing.
        self.exhausted = False
        #: ``id()`` of every DISPLAY/WRITE the walk reached (main line or
        #: nested), so `fold()` can tell which sites it never saw.
        self.visited_sites: set[int] = set()
        #: Set once a branch arm / loop body / handler could GO TO, EXIT
        #: PARAGRAPH/SECTION/PERFORM or NEXT SENTENCE (or the main line does
        #: an EXIT PARAGRAPH/... itself): from then on the walk cannot tell
        #: whether a later statement really ran, so every write it meets
        #: poisons instead of folding.
        self.uncertain = False
        #: ``id()`` of each keyed READ -> its key's leaf values at every pass
        #: of the walk over it (``None`` where not knowable); see
        #: `ConstantFoldResult.read_keys`.
        self.read_keys: dict[int, list[dict[str, Decimal | str] | None]] = {}
        #: ``id()`` of the statements of bodies a success status never runs
        #: (`InvocationCounts.success_skipped`): a run ender in one does not
        #: make the walk uncertain for a scenario supplying success (#591).
        self.success_skipped: frozenset[int] | set[int] = frozenset()
        #: ``id()`` of every DISPLAY/WRITE in an IF/EVALUATE arm the walk
        #: decided does not run: such a site never shows anything, so it
        #: does not veto the fields it names the way an unreached one does.
        self.dismissed_sites: set[int] = set()
        #: Set when a main-line GO TO stopped the walk: control went on
        #: somewhere the walk did not follow, so where the entry paragraph
        #: returns is unseen.
        self.jumped = False


# -- entry point / paragraph ordering -----------------------------------------


def _entry_paragraph(ast: CobolProgram) -> CobolParagraph | None:
    """Mirrors `ProgramFixtureGenerator._entry_paragraph`'s own convention
    (top-level paragraphs take precedence over section-nested ones) --
    duplicated rather than imported, since importing from `generators` here
    would recreate the exact circular-import shape Phase 6 fixed at the
    package-init level."""
    procedure = ast.get_division("PROCEDURE")
    if procedure is None:
        return None
    if procedure.paragraphs:
        return procedure.paragraphs[0]
    for section in procedure.sections:
        if getattr(section, "is_declarative", False):
            # A USE procedure the runtime invokes on an I/O error; control
            # enters at the first section after END DECLARATIVES.
            continue
        section_paragraphs: list[CobolParagraph] | None = getattr(
            section, "paragraphs", None
        )
        if section_paragraphs:
            return section_paragraphs[0]
    return None


@dataclass
class _Procedures:
    """The paragraphs of one PROCEDURE DIVISION in source order, for walking
    PERFORM targets and ``THRU`` ranges.

    ``ordered`` interleaves sections and top-level paragraphs by source line
    (COBOL allows paragraphs before the first SECTION header; appending all
    section-owned paragraphs first would scramble every ``THRU`` range). A
    named paragraph is keyed by its :class:`ProcedureIndex` key (``"X1 OF
    S2"`` when two sections share ``X1``), a SECTION header is a marker absent
    from ``by_key``, and a paragraph with no name (statements straight under a
    SECTION header) still runs when control falls into it, so it gets a key no
    PERFORM can name. References resolve through ``index``.
    """

    ordered: list[str]
    by_key: dict[str, CobolParagraph]
    index: ProcedureIndex
    #: ``id(paragraph)`` -> its key in ``ordered``.
    key_of: dict[int, str]

    def target(
        self, stmt: Any, name: str | None, qualifier_key: str | None = None
    ) -> str | None:
        """The key *name*, referenced from *stmt*, means (its ``OF``
        qualifier, else the paragraph of that name in *stmt*'s own section;
        the first candidate of an ambiguous reference)."""
        if not name:
            return None
        qualifier = statement_qualifier(stmt, qualifier_key) if qualifier_key else None
        return self.index.resolve_one(name, qualifier, enclosing_section(stmt))

    def span(self, key: str, *, last: bool) -> int | None:
        """Index in ``ordered`` where the paragraph or SECTION *key* starts
        (or, with *last*, ends). A paragraph wins over a section."""
        if key in self.by_key:
            return self.ordered.index(key)
        marker = f"{_SECTION_KEY}{key}"
        if marker not in self.ordered:
            return None
        start = self.ordered.index(marker)
        if not last:
            return start
        end = start
        for idx in range(start + 1, len(self.ordered)):
            if self.ordered[idx].startswith(_SECTION_KEY):
                break
            end = idx
        return end

    def range_keys(self, start: str, end: str) -> list[str] | None:
        """The ``ordered`` slice (paragraph keys and section markers) a
        ``start THRU end`` range runs, or None for an unknown end or a
        malformed THRU order."""
        start_idx = self.span(start, last=False)
        end_idx = self.span(end, last=True)
        if start_idx is None or end_idx is None or end_idx < start_idx:
            return None
        return self.ordered[start_idx : end_idx + 1]


def _ordered_paragraphs(ast: CobolProgram) -> _Procedures:
    """The :class:`_Procedures` of *ast*'s PROCEDURE DIVISION. Mirrors
    `program_flow/scanner.py`'s / `dead_code.py`'s traversal."""
    procedure = ast.get_division("PROCEDURE")
    if procedure is None:
        return _Procedures([], {}, ProcedureIndex([]), {})
    index = ProcedureIndex.build(procedure)
    keys = {id(entry.node): entry.key for entry in index.entries}
    procs = _Procedures([], {}, index, {})

    def register(para: CobolParagraph) -> None:
        # A paragraph the index leaves out (a synthetic "." paragraph, or a
        # duplicate the compiler rejects) keeps its bare name unless taken.
        key = keys.get(id(para)) or (para.paragraph_name or "").upper()
        if not key:
            key = f"{_UNNAMED_KEY}{len(procs.ordered)}"
        if key not in procs.by_key:
            procs.ordered.append(key)
            procs.by_key[key] = para
            procs.key_of[id(para)] = key

    top_level_items: list[Any] = sorted(
        [*procedure._sections.values(), *procedure.paragraphs],
        key=lambda item: item.location.line,
    )
    for item in top_level_items:
        if isinstance(item, CobolParagraph):
            register(item)
        else:
            # A marker (absent from `by_key`) so `PERFORM SEC-A` / `THRU
            # SEC-B` can find where a section's paragraphs start and end.
            section_name = (getattr(item, "section_name", "") or "").upper()
            procs.ordered.append(f"{_SECTION_KEY}{section_name}")
            for para in item.paragraphs:
                register(para)
    return procs


# -- the walk itself -----------------------------------------------------------


def _walk_statements(
    statements: list[Any],
    index: ProgramLayoutIndex,
    procs: _Procedures,
    state: _WalkState,
    visiting: set[str],
) -> None:
    """Iterative driver over a statement list, including every SIMPLE
    PERFORM it transitively reaches (inline or out-of-line).

    A non-looping PERFORM to another paragraph is a subroutine jump that
    must eventually return to the calling list -- naively recursing through
    Python's own call stack for that (one frame per paragraph in the chain)
    blows the interpreter's recursion limit on an ordinary large program (a
    few hundred chained paragraphs is enough). An explicit frame stack is
    walked instead, the same fix `program_flow/cycles.py` already applies to
    its own paragraph-graph traversal for the identical reason. Each frame
    is (iterator over a statement list, the paragraph name entered to reach
    it or None) so `visiting` can be added/discarded with the same lifetime
    the recursive version gave it.
    """
    frames: list[tuple[Iterator[Any], str | None]] = [(iter(statements), None)]
    while frames:
        if state.stopped:
            return
        iterator, entered = frames[-1]
        stmt = next(iterator, None)
        if stmt is None:
            frames.pop()
            if entered is not None:
                visiting.discard(entered)
            continue
        state.steps += 1
        if state.steps > _MAX_WALK_STEPS:
            state.exhausted = state.stopped = True
            return
        jump = _walk_one(stmt, index, procs, state)
        if jump is not None:
            target, body = jump
            if target is not None:
                if target in visiting:
                    continue  # non-looping PERFORM cycle: stop rather than recurse forever
                visiting.add(target)
            frames.append((iter(body), target))


def _walk_one(
    stmt: Any,
    index: ProgramLayoutIndex,
    procs: _Procedures,
    state: _WalkState,
) -> tuple[str | None, list[Any]] | None:
    """Fold one statement in place; return a (paragraph-name-or-None, body)
    pair when `_walk_statements` must push a new frame to keep walking (a
    SIMPLE PERFORM, inline or to another paragraph), else None."""
    result = _dispatch_one(stmt, index, procs, state)
    # Conditional handler bodies (AT END / INVALID KEY / ON SIZE ERROR /
    # ON OVERFLOW / ON EXCEPTION / AT EOP, and their NOT variants) may or may
    # not fire -- this walk cannot tell -- so every field they could write is
    # poisoned, the same treatment an IF arm gets. Runs *after* the dispatch
    # above so a handler write always trumps the statement's own folded
    # result (`ADD 1 TO X ON SIZE ERROR MOVE 0 TO X` must leave X unknown).
    for body in iter_clause_bodies(stmt):
        if body.kind == "handler":
            _poison_written_names(body.statements, index, state.env, procs, state=state)
    return result


def _fold_data_statement(
    stmt: Any, index: ProgramLayoutIndex, env: dict[str, Decimal | str]
) -> bool:
    if isinstance(stmt, MoveStatement):
        _fold_move(stmt, index, env)
    elif isinstance(stmt, AddStatement):
        _fold_add(stmt, index, env)
    elif isinstance(stmt, SubtractStatement):
        _fold_subtract(stmt, index, env)
    elif isinstance(stmt, MultiplyStatement):
        _fold_multiply(stmt, index, env)
    elif isinstance(stmt, DivideStatement):
        _fold_divide(stmt, index, env)
    elif isinstance(stmt, ComputeStatement):
        _fold_compute(stmt, index, env)
    else:
        return False
    return True


def _fold_write(
    stmt: IOWriteStatement, index: ProgramLayoutIndex, state: _WalkState
) -> None:
    state.visited_sites.add(id(stmt))
    if stmt.record_name and stmt.from_clause and state.uncertain:
        _poison_names([stmt.record_name], index, state.env)
    elif stmt.record_name and stmt.from_clause:
        # `WRITE rec FROM id` is `MOVE id TO rec` and then the WRITE. A
        # group record target is poisoned whole by `_apply_move_target`.
        source = _resolve_move_source(stmt.from_clause, index, state.env)
        _apply_move_target(
            stmt.record_name,
            source,
            index,
            state.env,
            source_width=_text_width(stmt.from_clause, index),
        )
    for qname in _site_fields(stmt, index):
        state.observed.setdefault(qname, []).append(state.env.get(qname))


def _fold_io_statement(stmt: Any, index: ProgramLayoutIndex, state: _WalkState) -> bool:
    if isinstance(stmt, DisplayStatement):
        state.visited_sites.add(id(stmt))
        for item in stmt.display_items:
            _mark_observed(item, index, state)
    elif isinstance(stmt, IOWriteStatement):
        _fold_write(stmt, index, state)
    elif isinstance(stmt, IOReadStatement):
        _fold_read(stmt, index, state)
    elif isinstance(stmt, IOAcceptStatement):
        _fold_accept(stmt, index, state)
    else:
        return False
    return True


def _fold_if(
    stmt: IfStatement,
    index: ProgramLayoutIndex,
    procs: _Procedures,
    state: _WalkState,
) -> tuple[str | None, list[Any]] | None:
    arm = _decided_if_arm(stmt, index, state)
    if arm is not None:
        return (None, arm)
    _poison_written_names(stmt.then_statements, index, state.env, procs, state=state)
    _poison_written_names(stmt.else_statements, index, state.env, procs, state=state)
    return None


def _fold_evaluate(
    stmt: EvaluateStatement,
    index: ProgramLayoutIndex,
    procs: _Procedures,
    state: _WalkState,
) -> tuple[str | None, list[Any]] | None:
    arm = _decided_evaluate_arm(stmt, index, state)
    if arm is not None:
        return (None, arm)
    for wc in stmt.when_clauses:
        _poison_written_names(wc.statements, index, state.env, procs, state=state)
    if stmt.default_when:
        _poison_written_names(
            stmt.default_when.statements,
            index,
            state.env,
            procs,
            state=state,
        )
    return None


def _dispatch_one(
    stmt: Any,
    index: ProgramLayoutIndex,
    procs: _Procedures,
    state: _WalkState,
) -> tuple[str | None, list[Any]] | None:
    """Per-statement-type fold dispatch for `_walk_one` (which additionally
    poisons conditional handler bodies around whatever happens here)."""
    if isinstance(stmt, IOReadStatement):
        _note_read_key(stmt, index, state)
    if state.uncertain and isinstance(
        stmt,
        (
            MoveStatement,
            ArithmeticStatement,
            ComputeStatement,
            IOReadStatement,
            IOAcceptStatement,
        ),
    ):
        # Past a possible skip/jump: this write may or may not have run.
        _poison_written_names([stmt], index, state.env, procs, state=state)
        return None
    if _transfer_kind(stmt) == "skip":
        # EXIT PARAGRAPH / SECTION / PERFORM, NEXT SENTENCE on the main
        # line: the statements after it are skipped, which this straight-line
        # walk does not model.
        state.uncertain = True
        return None
    if _fold_data_statement(stmt, index, state.env):
        return None
    if _fold_io_statement(stmt, index, state):
        return None
    if isinstance(stmt, PerformStatement):
        return _walk_perform(stmt, index, procs, state)
    if isinstance(stmt, IfStatement):
        return _fold_if(stmt, index, procs, state)
    if isinstance(stmt, EvaluateStatement):
        return _fold_evaluate(stmt, index, procs, state)
    if not _note_run_end(stmt, state):
        # Unmodeled statement type: conservatively poison every name it
        # could write -- its operands plus every write-shaped attribute
        # (`_write_targets`) -- rather than risk a stale, now-incorrect env
        # entry surviving an unrecognized write (INITIALIZE, SET, STRING,
        # UNSTRING, INSPECT, CALL, SQL/CICS/DLI host variables, ...).
        # CALL/EXEC SQL/CICS/DLI are not seed-aware the way READ/ACCEPT
        # are: their operand lists mix genuinely-unknowable OUT-direction
        # values with seedable IN ones, and the raw AST does not carry
        # resolved direction to tell them apart (only
        # `BoundaryInventoryAnalyzer`'s own richer analysis does).
        # Nested bodies (SEARCH WHEN, ...) and out-of-line procedures
        # (SORT/MERGE INPUT/OUTPUT PROCEDURE) are poisoned the same way.
        _poison_written_names([stmt], index, state.env, procs, state=state)
    return None


def _note_run_end(stmt: Any, state: _WalkState) -> bool:
    """Mark *state* for a main-line GO TO, STOP, GOBACK, EXIT PROGRAM or EXEC
    CICS RETURN / XCTL / ABEND; False, changing nothing, for anything else."""
    if isinstance(stmt, GoStatement):
        state.jumped = True
    elif cics_exit_kind(stmt) is not None and cics_terminator_kind(stmt) is None:
        # RETURN / XCTL with RESP or NOHANDLE: it leaves when it succeeds and
        # goes on to the next statement when it fails.
        state.uncertain = True
        return True
    elif not (
        isinstance(stmt, (StopStatement, GobackStatement))
        or (isinstance(stmt, ExitStatement) and stmt.exit_type == "PROGRAM")
        or cics_exit_kind(stmt) is not None
    ):
        return False
    state.stopped = True
    return True


def _fold_read(
    stmt: IOReadStatement, index: ProgramLayoutIndex, state: _WalkState
) -> None:
    """A READ overwrites the file's record area and its INTO target.

    The FIRST READ of a file on the walked path is the one the scenario's
    mocked record answers, so every seeded field under the record (and the
    INTO target) is reset to its seed -- whatever the chain MOVEd there
    beforehand -- and every unseeded one is forgotten. A later READ of the
    same file is past the single mocked record (or hit AT END), and
    poisons. Before this, READ was a no-op that left `MOVE 'ABC' TO
    IN-CODE. READ IN-FILE. DISPLAY IN-CODE.` claiming ``'ABC'``.
    """
    file_name = (stmt.file_name or "").strip().upper()
    first = bool(file_name) and file_name not in state.read_files
    if file_name:
        state.read_files.add(file_name)
    for qpath in _file_record_paths(index, stmt.file_name):
        _reset_under(qpath, index, state, restore=first)
    if stmt.into_target:
        for qpath, exact in _target_paths(stmt.into_target, index):
            _reset_under(qpath, index, state, restore=first and exact)


def _fold_accept(
    stmt: IOAcceptStatement, index: ProgramLayoutIndex, state: _WalkState
) -> None:
    """An ACCEPT overwrites its target -- same first-time-reseeds,
    otherwise-poisons rule as `_fold_read`."""
    if not stmt.target:
        return
    base, _ = _base_name(stmt.target)
    key = base.upper()
    first = bool(key) and key not in state.accepted
    if key:
        state.accepted.add(key)
    for qpath, exact in _target_paths(stmt.target, index):
        _reset_under(qpath, index, state, restore=first and exact)


def _target_paths(name: str, index: ProgramLayoutIndex) -> list[tuple[str, bool]]:
    """Qualified path(s) a write target denotes, paired with whether *name*
    names each one exactly (``True``) or only through a subscript /
    reference-modification suffix (``False``).

    A plain name resolves to the leaf (or the group/record item(s) of that
    name) exactly. A subscripted or reference-modified name (``WS-T(1)``,
    ``WS-B(1:1)``) denotes only *part* of its base item -- this walk does
    not model position by position (see ``_base_name``) -- so a caller must
    never restore it to a known value on the strength of this call alone,
    only poison it; that is exactly how ``_apply_move_target``/
    ``_write_numeric`` already treat ``has_suffix`` elsewhere in this
    module. Before this, a first READ/ACCEPT into a subscripted target
    restored the *entire* base item to its seed value even though only the
    subscripted slice was actually written.
    """
    base, has_suffix = _base_name(name)
    if not base or not base.strip(" ."):
        return []
    resolved = _safe_resolve(index, base)
    if resolved is not None:
        return [(resolved.spec.qualified_name, not has_suffix)]
    paths = [(qpath, not has_suffix) for qpath in _group_paths(index, base)]
    # A level-66 RENAMES alias: its leaves are written, never restored to a
    # seed (the scenario's mocked value is for the alias, not the leaves).
    paths.extend((leaf, False) for leaf in _renames_paths(index, base))
    return paths


def _reset_under(
    qpath: str, index: ProgramLayoutIndex, state: _WalkState, *, restore: bool
) -> None:
    _drop_under(qpath, index, state.env)
    if not restore:
        return
    for leaf in _facts(index).leaves_under(qpath):
        if leaf in state.seed_env:
            state.env[leaf] = state.seed_env[leaf]


def _poison_statement_writes(
    stmt: Any,
    index: ProgramLayoutIndex,
    env: dict[str, Decimal | str],
    *,
    state: _WalkState | None = None,
) -> None:
    """Poison everything *stmt* could write, with no attempt to fold it.

    A READ inside a branch/loop body poisons the file's whole record area
    (plus its INTO target) and is remembered on *state* so a READ of the
    same file further down the walk knows it is not the first. Every other
    statement poisons `_write_targets`.
    """
    if isinstance(stmt, IOReadStatement):
        file_name = (stmt.file_name or "").strip().upper()
        if state is not None:
            # Not walked as straight-line code here (a branch / loop body):
            # the key it reads by is not known.
            _note_read_key(stmt, index, state, unknown=True)
        if state is not None and file_name:
            state.read_files.add(file_name)
        for qpath in _file_record_paths(index, stmt.file_name):
            _drop_under(qpath, index, env)
        if stmt.into_target:
            _poison_names([stmt.into_target], index, env)
        return
    if isinstance(stmt, IOAcceptStatement) and stmt.target and state is not None:
        base, _ = _base_name(stmt.target)
        state.accepted.add(base.upper())
    _poison_names(_write_targets(stmt), index, env)
    if isinstance(stmt, (CallStatement, InvokeStatement)):
        # The called program may write any GLOBAL item (a contained program
        # sees them by name) and any EXTERNAL one, USING list or not.
        for leaf in _facts(index).shared:
            _drop(leaf, index, env)


def _mark_observed(operand: str, index: ProgramLayoutIndex, state: _WalkState) -> None:
    resolved = _safe_resolve(index, operand)
    if resolved is not None:
        qname = resolved.spec.qualified_name
        state.observed.setdefault(qname, []).append(state.env.get(qname))


def _walk_perform(
    stmt: PerformStatement,
    index: ProgramLayoutIndex,
    procs: _Procedures,
    state: _WalkState,
) -> tuple[str | None, list[Any]] | None:
    """Return the (paragraph-name-or-None, body) frame `_walk_statements`
    should push to keep walking a SIMPLE PERFORM's body, or None when there
    is nothing further for the caller to walk. The cycle guard on an
    out-of-line target lives in `_walk_statements` (it owns `visiting`'s
    add/discard lifetime); this function only resolves *what* to walk."""
    if stmt.perform_type != "SIMPLE":
        # UNTIL / VARYING / TIMES: zero-or-many iterations, nothing inside is
        # knowable -- poison what the body could write, then keep walking
        # *after* the loop (it still runs; the walk just can't see inside).
        # The body is either inline (`PERFORM ... UNTIL ... <stmts> END-
        # PERFORM`) or an out-of-line paragraph/THRU-range target -- never
        # both.
        # The VARYING / AFTER variables are left at whatever value ended the
        # loop (one BY step past the UNTIL), never at their pre-loop value.
        _poison_names(_write_targets(stmt), index, state.env)
        body = stmt.inline_statements or _perform_body_statements(stmt, procs)
        if body is None:
            state.env.clear()  # an unknown target could have written anything
            return None
        _poison_written_names(body, index, state.env, procs, state=state)
        return None

    if stmt.inline_statements:
        return (None, stmt.inline_statements)

    target = _perform_target(stmt, procs)
    if target is None:
        return None
    body = _perform_body_statements(stmt, procs)
    if body is None:
        state.env.clear()  # an unknown target could have written anything
        return None
    return (target, body)


def _perform_target(stmt: PerformStatement, procs: _Procedures) -> str | None:
    """The key of an out-of-line PERFORM's (first) target."""
    return procs.target(stmt, stmt.target_paragraph, "target_qualifier")


def _perform_range_keys(stmt: PerformStatement, procs: _Procedures) -> list[str] | None:
    """The ``ordered`` slice an out-of-line PERFORM runs, else None."""
    start = _perform_target(stmt, procs)
    if start is None:
        return None
    end = (
        procs.target(stmt, stmt.thru_paragraph, "thru_qualifier")
        if stmt.thru_paragraph
        else start
    )
    return procs.range_keys(start, end or start)


def _perform_body_statements(
    stmt: PerformStatement,
    procs: _Procedures,
) -> list[Any] | None:
    """The statements a PERFORM of a paragraph, a SECTION or a THRU range
    executes, or None when the target cannot be found -- the caller must
    then assume the PERFORM could have written anything."""
    return _statements_of(procs, _perform_range_keys(stmt, procs))


def _range_statements(
    stmt: Any,
    first: str,
    thru: str | None,
    procs: _Procedures,
) -> list[Any] | None:
    """The statements of procedure *first* (THRU *thru*), referenced from
    *stmt*, or None when it cannot be found."""
    start = procs.target(stmt, first)
    end = procs.target(stmt, thru) if thru else start
    if start is None or end is None:
        return None
    return _statements_of(procs, procs.range_keys(start, end))


def _statements_of(procs: _Procedures, keys: list[str] | None) -> list[Any] | None:
    """The statements of the paragraphs *keys* name, in order; None passes
    through (unknown target / malformed THRU order: not a guess)."""
    if keys is None:
        return None
    statements: list[Any] = []
    for key in keys:
        para = procs.by_key.get(key)
        if para:
            statements.extend(para.statements)
    return statements


# -- "what does this block write" (IF/EVALUATE arms, loop bodies) -------------


_ADDRESS_OF_RE = re.compile(r"^\s*ADDRESS\s+OF\s+", re.IGNORECASE)
_KEYWORD_ARGUMENT_RE = re.compile(r"^[A-Z0-9-]+\s*\((.+)\)$", re.IGNORECASE)


def _known_write_targets(stmt: Any) -> list[str] | None:
    if isinstance(stmt, MoveStatement):
        return list(stmt.targets)
    if isinstance(stmt, DivideStatement):
        # REMAINDER is a written target too -- leaving it out would let a
        # stale env entry survive a DIVIDE inside an IF arm / handler body.
        remainder = [stmt.remainder] if stmt.remainder else []
        return [*stmt.targets, *stmt.givings, *remainder]
    if isinstance(stmt, (AddStatement, SubtractStatement, MultiplyStatement)):
        return [*stmt.targets, *stmt.givings]
    if isinstance(stmt, ComputeStatement):
        return list(stmt.targets)
    if isinstance(stmt, IOReadStatement) and stmt.into_target:
        return [stmt.into_target]
    if isinstance(stmt, PerformStatement):
        # Only the PERFORM's own writes -- its VARYING / AFTER loop
        # variables -- not its body's (callers walk the body separately).
        clauses = [stmt.varying_clause, *stmt.after_clauses]
        return [
            clause["variable"]
            for clause in clauses
            if isinstance(clause, dict) and isinstance(clause.get("variable"), str)
        ]
    if isinstance(stmt, CallStatement):
        names = [p.name for p in stmt.using_parameters]
        if stmt.returning_parameter:
            names.append(stmt.returning_parameter)
        if stmt.giving_parameter:
            names.append(stmt.giving_parameter)
        return names
    return None


def _extract_clause_dict_targets(stmt: Any) -> list[str]:
    names: list[str] = []
    for entry in getattr(stmt, "into_targets", None) or []:
        if not isinstance(entry, dict):
            continue
        for key in ("target", "name", "delimiter_var", "count_var"):
            value = entry.get(key)
            if isinstance(value, str) and value:
                names.append(value)
    # INSPECT ... TALLYING: each counter is incremented in place.
    for clause in getattr(stmt, "tallying_clauses", None) or []:
        if isinstance(clause, dict):
            counter = clause.get("counter")
            if isinstance(counter, str) and counter:
                names.append(counter)
    return names


def _extract_exec_targets(stmt: Any) -> list[str]:
    names: list[str] = []
    # EXEC CICS keeps its data names in `.options` (INTO/SET/LENGTH/RESP/
    # RESP2/ITEM/...), never in `.operands`. Which options a command writes
    # depends on the command, so every option value is taken as written; a
    # literal or a FROM source that does not change only costs an
    # expectation, never a wrong one.
    # `SET(ADDRESS OF LS-REC)` re-points LS-REC at new storage, so the
    # record itself is what changes.
    options = getattr(stmt, "options", None)
    if isinstance(options, dict):
        for v in options.values():
            if isinstance(v, str) and v:
                names.append(_ADDRESS_OF_RE.sub("", v))
    # EXEC DLI keeps `KEYWORD(arg)` strings in `.arguments` (INTO(...),
    # KEYFEEDBACK(...), FEEDBACK(...)); same rule as the CICS options.
    for argument in getattr(stmt, "arguments", None) or []:
        if isinstance(argument, str):
            match = _KEYWORD_ARGUMENT_RE.match(argument)
            if match:
                names.append(match.group(1))
    return names


def _write_targets(stmt: Any) -> list[str]:
    known = _known_write_targets(stmt)
    if known is not None:
        return known
    # Everything else: its operand bag plus every write-shaped attribute a
    # statement model can carry. `.operands` alone missed real writes --
    # EXEC SQL's host variables live in `.host_variables`, UNSTRING's
    # receivers in `.into_targets[*]["target"]`, STRING's in `.into_target`
    # (absent from its operands entirely), INSPECT/ACCEPT's in `.target`,
    # and the WITH POINTER / TALLYING counters in their own attributes.
    names = list(getattr(stmt, "operands", None) or [])
    for attr in ("targets", "givings", "host_variables"):
        names.extend(getattr(stmt, attr, None) or [])
    for attr in (
        "target",
        "into_target",
        "pointer_variable",
        "tallying_variable",
        "varying_variable",  # SEARCH ... VARYING: stepped with the index
    ):
        value = getattr(stmt, attr, None)
        if isinstance(value, str) and value:
            names.append(value)
    names.extend(_extract_clause_dict_targets(stmt))
    names.extend(_extract_exec_targets(stmt))
    return names


def _nested_statement_lists(stmt: Any) -> list[list[Any]]:
    walk = _CURRENT_WALK.get()
    if walk is None:
        return _collect_nested_lists(stmt)
    found = walk.nested.get(id(stmt))
    if found is not None and found[0] is stmt:
        return found[1]
    lists = _collect_nested_lists(stmt)
    walk.nested[id(stmt)] = (stmt, lists)
    return lists


def _collect_nested_lists(stmt: Any) -> list[list[Any]]:
    """Every nested statement body of *stmt*: IF arms, inline PERFORM, every
    handler clause, EVALUATE / SEARCH WHEN arms (``iter_clause_bodies``)."""
    return [body.statements for body in iter_clause_bodies(stmt)]


def _procedure_ranges(stmt: Any) -> list[tuple[str, str | None]]:
    """Out-of-line procedures a non-PERFORM statement runs: a SORT/MERGE
    INPUT / OUTPUT PROCEDURE (optionally THRU)."""
    ranges: list[tuple[str, str | None]] = []
    if isinstance(stmt, (SortStatement, MergeStatement)):
        for first_attr, thru_attr in (
            ("input_procedure", "input_procedure_thru"),
            ("output_procedure", "output_procedure_thru"),
        ):
            first = getattr(stmt, first_attr, None)
            if isinstance(first, str) and first:
                thru = getattr(stmt, thru_attr, None)
                ranges.append((first, thru if isinstance(thru, str) else None))
    return ranges


def _poison_perform_frame(
    stmt: PerformStatement,
    index: ProgramLayoutIndex,
    env: dict[str, Decimal | str],
    procs: _Procedures,
    visiting: set[str],
    frames: list[tuple[Iterator[Any], str | None]],
) -> None:
    _poison_names(_write_targets(stmt), index, env)
    if stmt.inline_statements:
        frames.append((iter(stmt.inline_statements), None))
        return
    target = _perform_target(stmt, procs)
    if target is None or target in visiting:
        return  # non-looping PERFORM cycle: stop rather than recurse forever
    body = _perform_body_statements(stmt, procs)
    if body is None:
        env.clear()  # an unknown target could have written anything
        return
    visiting.add(target)
    frames.append((iter(body), target))


def _poison_state_effects(
    stmt: Any,
    index: ProgramLayoutIndex,
    env: dict[str, Decimal | str],
    state: _WalkState,
    success_skipped: bool,
) -> None:
    if isinstance(stmt, (DisplayStatement, IOWriteStatement)):
        # A site inside a block that may run zero, one or many times:
        # what it shows is not knowable, so it vetoes the field.
        state.visited_sites.add(id(stmt))
        for qname in _site_fields(stmt, index):
            state.observed.setdefault(qname, []).append(None)
    transfer = _transfer_kind(stmt)
    if transfer is not None or (_ends_run(stmt) and not success_skipped):
        # The block may leave the straight line: later statements may
        # not run (a STOP RUN / GOBACK / EXIT PROGRAM in an arm ends
        # the run there, #591), and a GO TO runs code this walk never
        # sees.
        state.uncertain = True
        if transfer == "jump":
            env.clear()


def _enqueue_procedure_ranges(
    stmt: Any,
    env: dict[str, Decimal | str],
    procs: _Procedures,
    visiting: set[str],
    frames: list[tuple[Iterator[Any], str | None]],
) -> None:
    for first, thru in _procedure_ranges(stmt):
        # A SORT/MERGE INPUT/OUTPUT PROCEDURE runs once per record: a
        # loop body, poisoned like one.
        key = procs.target(stmt, first)
        if key is None or key in visiting:
            continue
        body = _range_statements(stmt, first, thru, procs)
        if body is None:
            env.clear()
            continue
        visiting.add(key)
        frames.append((iter(body), key))


def _poison_written_names(
    statements: list[Any],
    index: ProgramLayoutIndex,
    env: dict[str, Decimal | str],
    procs: _Procedures,
    visiting: set[str] | None = None,
    *,
    state: _WalkState | None = None,
    success_skipped: bool = False,
) -> None:
    """Poison every field a nested block (an IF/EVALUATE arm, a loop body)
    could possibly write -- including through a PERFORM to another
    paragraph, which must be followed back to that paragraph's own
    statements (a PERFORM's own `.operands` is just the target paragraph
    name, not a field).

    A PERFORM-to-paragraph chain is followed via an explicit frame stack
    rather than recursing into this function -- same reasoning as
    `_walk_statements`: one Python stack frame per paragraph in the chain
    blows the recursion limit on an ordinary large program. Recursion is
    still used for genuinely nested statement lists (an IF/EVALUATE arm or
    loop body found *within* a block already being poisoned); that depth is
    bounded by real source nesting, not by paragraph-chain length."""
    if visiting is None:
        visiting = set()
    if state is not None and statements and id(statements[0]) in state.success_skipped:
        # A body a success status never runs (`IF WS-FS NOT = '00' ...
        # GOBACK`): its STOP RUN / GOBACK does not end a success scenario.
        success_skipped = True
    frames: list[tuple[Iterator[Any], str | None]] = [(iter(statements), None)]
    while frames:
        iterator, entered = frames[-1]
        stmt = next(iterator, None)
        if stmt is None:
            frames.pop()
            if entered is not None:
                visiting.discard(entered)
            continue
        if isinstance(stmt, PerformStatement):
            _poison_perform_frame(stmt, index, env, procs, visiting, frames)
            continue
        if state is not None:
            _poison_state_effects(stmt, index, env, state, success_skipped)
        _poison_statement_writes(stmt, index, env, state=state)
        _enqueue_procedure_ranges(stmt, env, procs, visiting, frames)
        for nested in _nested_statement_lists(stmt):
            _poison_written_names(
                nested,
                index,
                env,
                procs,
                visiting,
                state=state,
                success_skipped=success_skipped,
            )


# -- IF / EVALUATE decisions ---------------------------------------------------

#: The relational operators `_conditions.py` resolves a comparison to.
_RELATIONS = {
    "EQUAL": lambda a, b: a == b,
    "NOT_EQUAL": lambda a, b: a != b,
    "GREATER": lambda a, b: a > b,
    "LESS": lambda a, b: a < b,
    "GREATER_OR_EQUAL": lambda a, b: a >= b,
    "LESS_OR_EQUAL": lambda a, b: a <= b,
}
#: Sign conditions on a numeric value (``IS [NOT] POSITIVE`` and so on).
_SIGNS = {
    "POSITIVE": lambda v: v > 0,
    "NEGATIVE": lambda v: v < 0,
    "ZERO": lambda v: v == 0,
    "ZEROS": lambda v: v == 0,
    "ZEROES": lambda v: v == 0,
}
_SPACE_FIGURATIVES = SPACE_WORDS
#: Words a level-88 VALUE entry may hold as a figurative constant.
_FIGURATIVE_WORDS = FIGURATIVE_CONSTANTS

#: A condition operand the walk knows: ``("num", Decimal)`` for a numeric
#: value (a numeric literal, ZERO, or a numeric field the walk holds), or
#: ``("text", str)`` for an alphanumeric one (a quoted literal, SPACES as
#: ``""``, or a text field the walk holds, unpadded).
_Known = tuple[str, Decimal | str]


def _decided_if_arm(
    stmt: IfStatement, index: ProgramLayoutIndex, state: _WalkState
) -> list[Any] | None:
    """The arm an IF runs when the walk can decide its condition, else None.
    The other arm's DISPLAY/WRITE sites are recorded as never shown."""
    if state.uncertain or stmt.condition is None:
        return None
    verdict = _decide(stmt.condition, index, state.env)
    if verdict is None:
        return None
    taken, skipped = (
        (stmt.then_statements, stmt.else_statements)
        if verdict
        else (stmt.else_statements, stmt.then_statements)
    )
    _dismiss_sites(skipped, state)
    return list(taken)


def _decided_evaluate_arm(
    stmt: EvaluateStatement, index: ProgramLayoutIndex, state: _WalkState
) -> list[Any] | None:
    """The arm an EVALUATE runs when the walk can decide every WHEN up to the
    one that matches, else None. One subject only (no ALSO); a WHEN that
    holds a condition as text is never decided."""
    if state.uncertain or len(stmt.subjects or []) != 1:
        return None
    subject = str(stmt.subjects[0]).strip()
    arms: list[tuple[list[Any], list[Any]]] = []
    pending: list[Any] = []
    for clause in stmt.when_clauses:
        pending.extend(clause.selectors)
        if getattr(clause, "stacked", False) and not clause.statements:
            continue  # a stacked WHEN shares the next clause's statements
        arms.append((pending, clause.statements))
        pending = []
    if pending:
        return None
    chosen: list[Any] | None = None
    for selectors, statements in arms:
        verdicts = [
            _selector_matches(subject, sel, index, state.env) for sel in selectors
        ]
        if True in verdicts:
            chosen = statements
            break
        if None in verdicts or not verdicts:
            return None
    if chosen is None:
        chosen = stmt.default_when.statements if stmt.default_when else []
    for _, statements in arms:
        if statements is not chosen:
            _dismiss_sites(statements, state)
    if stmt.default_when and stmt.default_when.statements is not chosen:
        _dismiss_sites(stmt.default_when.statements, state)
    return list(chosen)


def _quoted_selector_text(raw: str) -> _Known:
    """Decode a ``quoted=True`` EVALUATE selector value to ``("text", str)``.

    ``EvaluateStatementParser`` strips quotes from non-blank string literals
    while preserving leading/trailing spaces (``WHEN 'A'`` -> ``"A"``,
    ``WHEN ' A'`` -> ``" A"``, ``WHEN "'"`` -> ``"'"``,
    ``WHEN '""'`` -> ``'""'``), and re-quotes blank literals in single quotes
    (``WHEN ' '`` -> ``"' '"``) so they survive empty-token filtering.
    """
    if len(raw) >= 2 and raw[0] == "'" and raw[-1] == "'" and not raw[1:-1].strip():
        return ("text", raw[1:-1])
    return ("text", raw)


def _selector_matches(
    subject: str,
    selector: Any,
    index: ProgramLayoutIndex,
    env: dict[str, Decimal | str],
) -> bool | None:
    if not isinstance(selector, dict):
        return None
    kind = selector.get("type")
    if subject.upper() == "TRUE":
        if (
            kind == "Literal"
            and selector.get("identifier")
            and set(selector)
            <= {
                "type",
                "value",
                "identifier",
            }
        ):
            return _decide_condition_name(str(selector["value"]), index, env)
        return None
    left = _condition_operand(subject, index, env)
    if left is None:
        return None
    if kind == "Literal" and set(selector) <= {
        "type",
        "value",
        "identifier",
        "quoted",
    }:
        right: _Known | None = (
            _quoted_selector_text(str(selector["value"]))
            if selector.get("quoted")
            else _condition_operand(str(selector["value"]), index, env)
        )
        return None if right is None else _compare_known("EQUAL", left, right)
    if kind == "Range" and set(selector) <= {
        "type",
        "start",
        "end",
        "start_quoted",
        "end_quoted",
    }:
        start: _Known | None = (
            _quoted_selector_text(str(selector["start"]))
            if selector.get("start_quoted")
            else _condition_operand(str(selector["start"]), index, env)
        )
        end: _Known | None = (
            _quoted_selector_text(str(selector["end"]))
            if selector.get("end_quoted")
            else _condition_operand(str(selector["end"]), index, env)
        )
        if left[0] != "num" or start is None or end is None:
            return None
        low = _compare_known("GREATER_OR_EQUAL", left, start)
        high = _compare_known("LESS_OR_EQUAL", left, end)
        if low is None or high is None:
            return None
        return low and high
    return None


def _dismiss_sites(statements: list[Any], state: _WalkState) -> None:
    """Record every DISPLAY/WRITE nested in an arm that does not run. Sites
    in paragraphs the arm PERFORMs are not included: those paragraphs may
    run from elsewhere."""
    pending = [statements]
    while pending:
        for stmt in pending.pop():
            if isinstance(stmt, (DisplayStatement, IOWriteStatement)):
                state.dismissed_sites.add(id(stmt))
            pending.extend(_nested_statement_lists(stmt))


def _decide_logical(
    expr: LogicalExpression, index: ProgramLayoutIndex, env: dict[str, Decimal | str]
) -> bool | None:
    operator = (expr.operator or "").upper()
    left = (
        _decide(expr.left_condition, index, env)
        if expr.left_condition is not None
        else None
    )
    if operator == "NOT":
        return None if left is None else not left
    right = (
        _decide(expr.right_condition, index, env)
        if expr.right_condition is not None
        else None
    )
    if operator == "AND":
        if left is False or right is False:
            return False
        return True if left and right else None
    if operator == "OR":
        if left is True or right is True:
            return True
        return False if left is False and right is False else None
    return None


def _decide_conditional(
    expr: ConditionalExpression,
    index: ProgramLayoutIndex,
    env: dict[str, Decimal | str],
) -> bool | None:
    operator = (expr.operator or "").upper()
    if not isinstance(expr.left_operand, str):
        return None
    if operator == "CONDITION_NAME":
        return _decide_condition_name(expr.left_operand, index, env)
    if operator in _RELATIONS:
        if not isinstance(expr.right_operand, str):
            return None
        left_value = _condition_operand(expr.left_operand, index, env)
        right_value = _condition_operand(expr.right_operand, index, env)
        if left_value is None or right_value is None:
            return None
        return _compare_known(operator, left_value, right_value)
    negated = operator.startswith("IS NOT ")
    word = operator.removeprefix("IS NOT ").removeprefix("IS ")
    if word in _SIGNS:
        known = _condition_operand(expr.left_operand, index, env)
        if known is None or known[0] != "num" or not isinstance(known[1], Decimal):
            return None
        verdict = bool(_SIGNS[word](known[1]))
        return not verdict if negated else verdict
    return None


def _decide(
    expr: Any, index: ProgramLayoutIndex, env: dict[str, Decimal | str]
) -> bool | None:
    """True or False when the condition's value follows from what the walk
    knows; None when it does not."""
    if isinstance(expr, LogicalExpression):
        return _decide_logical(expr, index, env)
    if isinstance(expr, ConditionalExpression):
        return _decide_conditional(expr, index, env)
    return None


def _decide_condition_name(
    name: str, index: ProgramLayoutIndex, env: dict[str, Decimal | str]
) -> bool | None:
    """A level-88 test, decided only when every VALUE is a plain literal (or
    a numeric THRU range) the parent field's known value can be compared
    with."""
    base, has_suffix = _base_name(name)
    if has_suffix:
        return None
    raw_values = index.condition_raw_values(base)
    resolved = _safe_resolve(index, base)
    if not raw_values or resolved is None:
        return None
    current = _condition_operand(resolved.spec.qualified_name, index, env)
    if current is None:
        return None
    verdicts: list[bool | None] = []
    position = 0
    while position < len(raw_values):
        start = _condition_value(raw_values[position], current[0])
        position += 1
        if start is None:
            return None
        if position < len(raw_values) and raw_values[position].upper().startswith(
            "THROUGH:"
        ):
            end = _condition_value(raw_values[position][len("THROUGH:") :], "num")
            position += 1
            if current[0] != "num" or end is None:
                return None
            low = _compare_known("GREATER_OR_EQUAL", current, start)
            high = _compare_known("LESS_OR_EQUAL", current, end)
            verdicts.append(None if low is None or high is None else low and high)
        else:
            verdicts.append(_compare_known("EQUAL", current, start))
    if True in verdicts:
        return True
    return None if None in verdicts else False


def _condition_value(raw: str, kind: str) -> _Known | None:
    """One VALUE entry of a level-88 item, as the index records it: a text
    literal without its quotes, a numeric literal, or a figurative word. A
    word that could be either a figurative constant or a quoted literal
    spelling it is not decided."""
    text = raw.strip()
    upper = text.upper()
    if upper.startswith("THROUGH:") or upper == "ALL" or all_literal_operand(text):
        return None
    if kind == "num":
        if upper in _ZERO_FIGURATIVES:
            return ("num", Decimal(0))
        if not _NUMERIC_LITERAL_RE.match(text):
            return None
        try:
            return ("num", Decimal(text))
        except InvalidOperation:
            return None
    if upper in _FIGURATIVE_WORDS:
        return None
    if _QUOTED_LITERAL_RE.match(text):
        return ("text", unquote_literal(text))
    return ("text", raw)


def _condition_operand(
    token: str, index: ProgramLayoutIndex, env: dict[str, Decimal | str]
) -> _Known | None:
    text = token.strip()
    if _NUMERIC_LITERAL_RE.match(text):
        try:
            return ("num", Decimal(text))
        except InvalidOperation:
            return None
    if _QUOTED_LITERAL_RE.match(text):
        return ("text", unquote_literal(text))
    upper = text.upper()
    if upper in _ZERO_FIGURATIVES:
        return ("num", Decimal(0))
    if upper in _SPACE_FIGURATIVES:
        return ("text", "")
    base, has_suffix = _base_name(text)
    if has_suffix:
        return None
    resolved = _safe_resolve(index, base)
    if resolved is None:
        return None
    value = env.get(resolved.spec.qualified_name)
    if resolved.spec.category is FieldCategory.NUMERIC and isinstance(value, Decimal):
        return ("num", value)
    if resolved.spec.category in _TEXT_CATEGORIES and isinstance(value, str):
        return ("text", value)
    return None


def _compare_known(operator: str, left: _Known, right: _Known) -> bool | None:
    """A relation between two known operands, when its answer does not
    depend on the collating sequence: any relation between numbers, and
    equality between alphanumeric values (the shorter padded with spaces).
    ZERO against an alphanumeric value, and a number against text, are not
    decided."""
    if left[0] == "num" and right[0] == "num":
        return bool(_RELATIONS[operator](left[1], right[1]))
    if left[0] == "text" and right[0] == "text" and operator in ("EQUAL", "NOT_EQUAL"):
        equal = str(left[1]).rstrip(" ") == str(right[1]).rstrip(" ")
        return equal if operator == "EQUAL" else not equal
    return None


# -- MOVE ----------------------------------------------------------------------


def _fold_move(
    stmt: MoveStatement, index: ProgramLayoutIndex, env: dict[str, Decimal | str]
) -> None:
    if stmt.is_corresponding:
        _poison_names(stmt.targets, index, env)
        return
    source = _resolve_move_source(stmt.source, index, env) if stmt.source else None
    width = _text_width(stmt.source, index) if stmt.source else None
    for target in stmt.targets:
        _apply_move_target(target, source, index, env, source_width=width)


def _text_width(source: str, index: ProgramLayoutIndex) -> int | None:
    """Character width of *source* when it is an alphanumeric-class field,
    else ``None``. `env` stores a text value unpadded, but a MOVE sends the
    source's whole field -- trailing spaces included -- which is what a
    JUSTIFIED RIGHT receiver truncates on the left."""
    if _NUMERIC_LITERAL_RE.match(source) or _QUOTED_LITERAL_RE.match(source):
        return None
    resolved = _safe_resolve(index, source)
    if resolved is None or resolved.spec.category not in _TEXT_CATEGORIES:
        return None
    size = resolved.spec.size
    if resolved.spec.category is FieldCategory.NATIONAL:
        size //= 2
    return size if size > 0 else None


def _resolve_move_source(
    source: str, index: ProgramLayoutIndex, env: dict[str, Decimal | str]
) -> tuple[str, Decimal | str] | None:
    if _NUMERIC_LITERAL_RE.match(source):
        try:
            return ("numeric", Decimal(source))
        except InvalidOperation:
            return None
    if _QUOTED_LITERAL_RE.match(source):
        # Doubled delimiters collapsed: MOVE '"' arrives as `""""`.
        return ("text", unquote_literal(source))
    if source.strip().upper() in _ZERO_FIGURATIVES:
        return ("zero", Decimal(0))
    resolved = _safe_resolve(index, source)
    if resolved is None:
        return None
    value = env.get(resolved.spec.qualified_name)
    if value is None:
        return None
    return ("numeric", value) if isinstance(value, Decimal) else ("text", value)


def _apply_zero_move(
    qname: str, spec: FieldSpec, env: dict[str, Decimal | str]
) -> None:
    # MOVE ZERO fills the whole field: 0 in a numeric one, "0" in every
    # character position of an alphanumeric one.
    if spec.category is FieldCategory.NUMERIC:
        env[qname] = Decimal(0)
    elif spec.category is FieldCategory.ALPHANUMERIC and spec.size > 0:
        env[qname] = "0" * spec.size


def _apply_text_move(
    qname: str,
    value: str,
    spec: FieldSpec,
    index: ProgramLayoutIndex,
    env: dict[str, Decimal | str],
    source_width: int | None,
) -> None:
    if spec.category not in _TEXT_CATEGORIES:
        return
    size = spec.size if spec.size > 0 else len(value)
    if spec.category is FieldCategory.NATIONAL:
        # `size` is bytes; a national character is two of them, so
        # PIC N(3) (six bytes) holds three characters, not six.
        size //= 2
    if qname in _facts(index).justified:
        # JUSTIFIED RIGHT keeps the RIGHTMOST characters of an
        # oversized value; a shorter one is padded on the left,
        # a rendering this module's unpadded env does not model,
        # so only the exact/oversized case is knowable. A field
        # source sends its whole width, trailing spaces included.
        if source_width is not None:
            value = value.ljust(source_width)
        if len(value) >= size:
            env[qname] = value[-size:]
    else:
        env[qname] = value[:size]


def _apply_move_target(
    target_name: str,
    source: tuple[str, Decimal | str] | None,
    index: ProgramLayoutIndex,
    env: dict[str, Decimal | str],
    *,
    source_width: int | None = None,
) -> None:
    base, has_suffix = _base_name(target_name)
    resolved = _safe_resolve(index, base) if not has_suffix else None
    if resolved is None:
        # A group/record target (`MOVE SPACES TO WS-GRP`), or a subscripted
        # / reference-modified one (`WS-B(1:1)`): every leaf under the base
        # item is forgotten. `resolve()` never finds a group, which used to
        # leave stale child values standing after a whole-group write.
        _poison_names([base], index, env)
        return
    qname = resolved.spec.qualified_name
    # Any write drops the old value AND every REDEFINES alias sharing its
    # bytes, before the new value (if any) is recorded.
    _drop(qname, index, env)
    if source is None:
        return
    kind, value = source
    if kind == "zero":
        _apply_zero_move(qname, resolved.spec, env)
        return
    if kind == "numeric" and isinstance(value, Decimal):
        if resolved.spec.category is FieldCategory.NUMERIC and _fits_exactly(
            value, resolved.spec
        ):
            env[qname] = value
    elif kind == "text" and isinstance(value, str):
        _apply_text_move(qname, value, resolved.spec, index, env, source_width)


# -- arithmetic ------------------------------------------------------------


def _resolve_operand(
    token: str, index: ProgramLayoutIndex, env: dict[str, Decimal | str]
) -> Decimal | None:
    if _NUMERIC_LITERAL_RE.match(token):
        try:
            return Decimal(token)
        except InvalidOperation:
            return None
    if token.strip().upper() in _ZERO_FIGURATIVES:
        return Decimal(0)
    resolved = _safe_resolve(index, token)
    if resolved is None:
        return None
    value = env.get(resolved.spec.qualified_name)
    return value if isinstance(value, Decimal) else None


def _poison_names(
    names: list[str], index: ProgramLayoutIndex, env: dict[str, Decimal | str]
) -> None:
    """Forget every name: an elementary field (and its REDEFINES aliases),
    or -- when the name is a group/record, or carries a subscript /
    reference-modification -- every leaf under the item as a whole."""
    for name in names:
        base, _ = _base_name(name)
        if not base or not base.strip(" ."):
            continue
        resolved = _safe_resolve(index, base)
        if resolved is not None:
            _drop(resolved.spec.qualified_name, index, env)
            continue
        for qpath in _group_paths(index, base):
            _drop_under(qpath, index, env)
        for leaf in _renames_paths(index, base):
            _drop(leaf, index, env)


def _write_numeric(
    name: str, value: Decimal, index: ProgramLayoutIndex, env: dict[str, Decimal | str]
) -> None:
    base, has_suffix = _base_name(name)
    resolved = _safe_resolve(index, base) if not has_suffix else None
    if resolved is None:
        _poison_names([base], index, env)
        return
    qname = resolved.spec.qualified_name
    _drop(qname, index, env)
    if resolved.spec.category is FieldCategory.NUMERIC and _fits_exactly(
        value, resolved.spec
    ):
        env[qname] = value


def _fold_add(
    stmt: AddStatement, index: ProgramLayoutIndex, env: dict[str, Decimal | str]
) -> None:
    if stmt.rounded or stmt.is_corresponding:
        _poison_names([*stmt.targets, *stmt.givings], index, env)
        return
    if stmt.givings:
        _fold_add_subtract_giving(stmt, add=True, index=index, env=env)
        return
    _fold_add_subtract_accumulate(stmt, add=True, index=index, env=env)


def _fold_subtract(
    stmt: SubtractStatement, index: ProgramLayoutIndex, env: dict[str, Decimal | str]
) -> None:
    if stmt.rounded or stmt.is_corresponding:
        _poison_names([*stmt.targets, *stmt.givings], index, env)
        return
    if stmt.givings:
        _fold_add_subtract_giving(stmt, add=False, index=index, env=env)
        return
    _fold_add_subtract_accumulate(stmt, add=False, index=index, env=env)


def _fold_add_subtract_giving(
    stmt: ArithmeticStatement,
    *,
    add: bool,
    index: ProgramLayoutIndex,
    env: dict[str, Decimal | str],
) -> None:
    """The GIVING form always reads OLD values and never modifies an
    operand in place: ``result = base (+/-) sum(addends)``, where ``base`` is
    the (at most one, in standard grammar) TO/FROM operand, or zero.

    The addends are ``stmt.source_operands`` -- what was written before
    TO/FROM/GIVING, duplicates kept. ``.operands`` cannot stand in for it:
    a target or GIVING name is appended there only when not already
    present, so ``ADD A B GIVING B`` and ``ADD A GIVING B`` look identical,
    and filtering target/GIVING names out of it silently dropped a real
    addend (``ADD -6.05 N8 GIVING N8`` folded to -6.05). A node without
    ``source_operands`` is poisoned rather than guessed at."""
    addend_tokens = stmt.source_operands
    if not addend_tokens:
        _poison_names(stmt.givings, index, env)
        return
    addend_values = [_resolve_operand(op, index, env) for op in addend_tokens]
    if any(v is None for v in addend_values):
        _poison_names(stmt.givings, index, env)
        return
    known_addends = [Fraction(v) for v in addend_values if v is not None]
    total = sum(known_addends, Fraction(0))
    if len(stmt.targets) > 1:
        # `ADD/SUBTRACT ... TO/FROM b, c GIVING d` is a nonstandard
        # combination this module does not attempt to interpret.
        _poison_names(stmt.givings, index, env)
        return
    base = Fraction(0)
    if stmt.targets:
        resolved_base = _resolve_operand(stmt.targets[0], index, env)
        if resolved_base is None:
            _poison_names(stmt.givings, index, env)
            return
        base = Fraction(resolved_base)
    result = _fraction_to_exact_decimal(base + total if add else base - total)
    if result is None:
        _poison_names(stmt.givings, index, env)
        return
    for giving in stmt.givings:
        _write_numeric(giving, result, index, env)


def _fold_add_subtract_accumulate(
    stmt: ArithmeticStatement,
    *,
    add: bool,
    index: ProgramLayoutIndex,
    env: dict[str, Decimal | str],
) -> None:
    """Format 1 (no GIVING): each target accumulates `target := target (+/-)
    sum(addends)`, the addends being ``stmt.source_operands`` (see
    `_fold_add_subtract_giving` for why ``.operands`` cannot answer that:
    ``ADD X TO X`` doubles X, but its ``.operands`` is just ``[X]``). A node
    without ``source_operands`` is poisoned rather than guessed at."""
    addend_tokens = stmt.source_operands
    if not addend_tokens:
        _poison_names(stmt.targets, index, env)
        return
    operand_values = [_resolve_operand(op, index, env) for op in addend_tokens]
    if any(v is None for v in operand_values):
        _poison_names(stmt.targets, index, env)
        return
    known_operands = [Fraction(v) for v in operand_values if v is not None]
    total = sum(known_operands, Fraction(0))
    for target in stmt.targets:
        current = _resolve_operand(target, index, env)
        if current is None:
            _poison_names([target], index, env)
            continue
        updated = _fraction_to_exact_decimal(
            Fraction(current) + total if add else Fraction(current) - total
        )
        if updated is None:
            _poison_names([target], index, env)
            continue
        _write_numeric(target, updated, index, env)


def _fold_multiply(
    stmt: MultiplyStatement, index: ProgramLayoutIndex, env: dict[str, Decimal | str]
) -> None:
    if stmt.rounded:
        _poison_names([*stmt.targets, *stmt.givings], index, env)
        return
    # Format 1 (no GIVING) legitimately reuses the target's own name as the
    # second operand (`MULTIPLY A BY B` reads B's old value directly, no
    # hidden extra term -- unlike ADD/SUBTRACT's accumulate form) so only
    # GIVING names are filtered out here, never targets.
    # ``source_operands`` (GIVING form) keeps a BY operand that is also the
    # GIVING target, which the deduped ``operands`` loses (#495).
    true_operands = (
        list(stmt.source_operands)
        if stmt.givings and stmt.source_operands is not None
        else [op for op in stmt.operands if op not in stmt.givings]
    )
    if len(true_operands) != 2:
        _poison_names([*stmt.targets, *stmt.givings], index, env)
        return
    operand_values = [_resolve_operand(op, index, env) for op in true_operands]
    if any(v is None for v in operand_values):
        _poison_names([*stmt.targets, *stmt.givings], index, env)
        return
    # Multiplication is commutative, so unlike DIVIDE there is no BY/INTO
    # order ambiguity to worry about here.
    product = _fraction_to_exact_decimal(
        Fraction(operand_values[0]) * Fraction(operand_values[1])  # type: ignore[arg-type]
    )
    if product is None:
        _poison_names([*stmt.targets, *stmt.givings], index, env)
        return
    for target in stmt.givings or stmt.targets:
        _write_numeric(target, product, index, env)


_MAX_EXACT_DIGITS = 1000


def _fraction_to_exact_decimal(value: Fraction) -> Decimal | None:
    """Convert *value* to an exact :class:`Decimal` without ambient precision
    rounding, returning None if *value* is not a terminating decimal or exceeds
    ``_MAX_EXACT_DIGITS``."""
    num, den = value.numerator, value.denominator
    twos = 0
    while den % 2 == 0:
        den //= 2
        twos += 1
    fives = 0
    while den % 5 == 0:
        den //= 5
        fives += 1
    if den != 1:
        return None
    scale = max(twos, fives)
    if scale > _MAX_EXACT_DIGITS:
        return None
    unscaled = num * (2 ** (scale - twos)) * (5 ** (scale - fives))
    if len(str(abs(unscaled))) > _MAX_EXACT_DIGITS:
        return None
    return Decimal(f"{unscaled}E{-scale}") if scale else Decimal(unscaled)


def _exact_divide(dividend: Decimal, divisor: Decimal) -> Decimal | None:
    """``dividend / divisor`` only when the quotient is exactly
    representable. None means "poison", same contract as every other helper
    here.

    Computed over :class:`Fraction`, not :class:`Decimal`, so ambient decimal
    precision cannot silently round an inexact quotient into passing
    ``_fits_exactly``.
    """
    if divisor == 0 or not dividend.is_finite() or not divisor.is_finite():
        return None
    return _fraction_to_exact_decimal(Fraction(dividend) / Fraction(divisor))


def _fold_divide_giving(
    stmt: DivideStatement, index: ProgramLayoutIndex, env: dict[str, Decimal | str]
) -> None:
    reserved = set(stmt.givings)
    if stmt.remainder:
        reserved.add(stmt.remainder)
    true_operands = (
        list(stmt.source_operands)
        if stmt.source_operands is not None
        else [op for op in stmt.operands if op not in reserved]
    )
    if len(true_operands) != 2:
        _poison_names(stmt.givings, index, env)
        return
    values = [_resolve_operand(op, index, env) for op in true_operands]
    first, second = values[0], values[1]
    if first is None or second is None:
        _poison_names(stmt.givings, index, env)
        return
    # DIVIDE a BY b GIVING c -> c = a/b; DIVIDE a INTO b GIVING c -> c = b/a.
    quotient = (
        _exact_divide(first, second)
        if stmt.division_mode == "BY"
        else _exact_divide(second, first)
    )
    if quotient is None:
        _poison_names(stmt.givings, index, env)
        return
    for giving in stmt.givings:
        _write_numeric(giving, quotient, index, env)


def _fold_divide_into(
    stmt: DivideStatement, index: ProgramLayoutIndex, env: dict[str, Decimal | str]
) -> None:
    # Format 1: DIVIDE a INTO b [c ...] -- each target := target / a.
    if stmt.division_mode != "INTO":
        _poison_names(stmt.targets, index, env)
        return
    divisor_tokens = [op for op in stmt.operands if op not in stmt.targets]
    if len(divisor_tokens) != 1:
        _poison_names(stmt.targets, index, env)
        return
    divisor = _resolve_operand(divisor_tokens[0], index, env)
    if divisor is None:
        _poison_names(stmt.targets, index, env)
        return
    for target in stmt.targets:
        current = _resolve_operand(target, index, env)
        quotient = _exact_divide(current, divisor) if current is not None else None
        if quotient is None:
            _poison_names([target], index, env)
            continue
        _write_numeric(target, quotient, index, env)


def _fold_divide(
    stmt: DivideStatement, index: ProgramLayoutIndex, env: dict[str, Decimal | str]
) -> None:
    """Fold the DIVIDE forms whose semantics are now recoverable from the
    AST via ``division_mode`` (BY vs INTO invert dividend/divisor order).

    Kept "exact by construction, or absent" like everything else:

    * ``division_mode is None`` (older AST, unparsable separator) poisons --
      the pre-``division_mode`` behavior for every DIVIDE.
    * ROUNDED poisons (same gate as ADD/SUBTRACT/MULTIPLY).
    * A REMAINDER target is always poisoned: the remainder is defined via
      the quotient *as truncated to the GIVING target's PICTURE*, which
      this module deliberately does not model. The GIVING value itself is
      still safe to fold -- it is only recorded when the true quotient fits
      the target exactly, in which case truncation was a no-op.
    * ``DIVIDE a BY b`` without GIVING is a nonstandard shape the parser
      tolerates; its semantics are not defined by the standard, so it
      poisons rather than guesses.
    * `.operands` deduplication makes ``DIVIDE X INTO X`` indistinguishable
      from a missing operand -- poison when filtering leaves the wrong
      count, the same documented caveat as ADD/MULTIPLY.
    """
    if stmt.remainder:
        _poison_names([stmt.remainder], index, env)
    if stmt.rounded or stmt.division_mode not in ("BY", "INTO"):
        _poison_names([*stmt.targets, *stmt.givings], index, env)
        return

    if stmt.givings:
        _fold_divide_giving(stmt, index, env)
        return

    _fold_divide_into(stmt, index, env)


def _fold_compute(
    stmt: ComputeStatement, index: ProgramLayoutIndex, env: dict[str, Decimal | str]
) -> None:
    if stmt.rounded or stmt.expression_tree is None:
        _poison_names(stmt.targets, index, env)
        return
    dmax = _dmax_floor(stmt.expression_tree, stmt.targets, index)
    value = _eval_expr(stmt.expression_tree, index, env, dmax)
    if value is None:
        _poison_names(stmt.targets, index, env)
        return
    for target in stmt.targets:
        _write_numeric(target, value, index, env)


def _operand_decimals(token: str, index: ProgramLayoutIndex) -> int:
    """Decimal places an operand is *defined* with: a literal's written
    digits after the point, a numeric field's PICTURE ``V`` digits, else 0."""
    if _NUMERIC_LITERAL_RE.match(token):
        _, _, fraction = token.partition(".")
        return len(fraction)
    base, _ = _base_name(token)
    resolved = _safe_resolve(index, base)
    if resolved is not None and resolved.spec.category is FieldCategory.NUMERIC:
        return max(int(resolved.spec.decimal_digits), 0)
    return 0


def _dmax_floor(
    tree: CobolExpression, targets: list[str], index: ProgramLayoutIndex
) -> int:
    """A lower bound on IBM's ``dmax`` for one COMPUTE: the most decimal
    places of any result field or of any operand other than a divisor or an
    exponent.

    IBM Enterprise COBOL carries a fixed-point division's intermediate
    quotient to only ``max(d1 - d2, dmax)`` decimal places, *truncating*
    the rest ("Intermediate results and arithmetic precision"), so
    ``COMPUTE N = 7 / 2 * 2`` into ``PIC 99`` stores 6, not 7, and the
    classic ``COMPUTE PCT = A / B * 100`` stores 0 whenever A < B. Every
    leaf under the right-hand side of a ``/`` or ``**`` is left out, which
    can only make the bound smaller than the real ``dmax`` -- a smaller
    bound poisons more, never less, so a quotient with no more decimal
    places than it is one whose truncation was a no-op."""
    floor = 0
    for target in targets:
        base, _ = _base_name(target)
        resolved = _safe_resolve(index, base)
        if resolved is not None:
            floor = max(floor, resolved.spec.decimal_digits)

    stack: list[str | CobolExpression | None] = [tree]
    while stack:
        node = stack.pop()
        if node is None or isinstance(node, FunctionCall):
            continue
        if isinstance(node, str):
            floor = max(floor, _operand_decimals(node, index))
            continue
        if isinstance(node, ArithmeticExpression):
            stack.append(node.left_operand)
            if node.operator not in ("/", "**"):
                stack.append(node.right_operand)
            continue
        if node.expression_type == "OPERAND" and node.operands:
            stack.append(node.operands[0])
    return floor


def _decimal_places(value: Decimal) -> int:
    den = Fraction(value).denominator
    twos = 0
    while den % 2 == 0:
        den //= 2
        twos += 1
    fives = 0
    while den % 5 == 0:
        den //= 5
        fives += 1
    return max(twos, fives)


def _truncation_free_divide(
    dividend: Decimal, divisor: Decimal, dmax: int
) -> Decimal | None:
    """``_exact_divide``, further gated on IBM's intermediate-quotient
    precision: a quotient needing more than *dmax* decimal places would be
    truncated mid-expression, so it poisons (see ``_dmax_floor``)."""
    quotient = _exact_divide(dividend, divisor)
    if quotient is None or _decimal_places(quotient) > dmax:
        return None
    return quotient


_INTEGER_LITERAL_RE = re.compile(r"^[+-]?\d+$")


def _exponent_kind(
    node: str | CobolExpression | None, index: ProgramLayoutIndex
) -> str:
    """How IBM evaluates ``x ** node`` in fixed point: ``"literal"`` for an
    integer literal (optionally signed), ``"field"`` for a bare integral
    numeric data item, ``"other"`` for anything else (a literal or field with
    decimal places -- evaluated in *floating point* -- or a subexpression)."""
    if isinstance(node, ArithmeticExpression) and node.operator == "NEGATE":
        node = node.right_operand
    if isinstance(node, CobolExpression) and node.expression_type == "OPERAND":
        node = node.operands[0] if node.operands else None
    if isinstance(node, str) and _INTEGER_LITERAL_RE.match(node):
        return "literal"
    return "field" if _is_integral_expression(node, index) else "other"


def _is_integral_expression(
    node: str | CobolExpression | None, index: ProgramLayoutIndex
) -> bool:
    """True when *node* is an integer literal, an integral numeric data item,
    or a ``+ - *`` / non-negative-literal ``**`` combination of those -- an
    exponent IBM evaluates with zero decimal places, so in fixed point."""
    if isinstance(node, str):
        if _INTEGER_LITERAL_RE.match(node):
            return True
        base, _ = _base_name(node)
        resolved = _safe_resolve(index, base)
        return bool(
            resolved is not None
            and resolved.spec.category is FieldCategory.NUMERIC
            and resolved.spec.decimal_digits == 0
            and not resolved.spec.scaling_positions
        )
    if isinstance(node, ArithmeticExpression):
        if node.operator == "NEGATE":
            return _is_integral_expression(node.right_operand, index)
        if node.operator in ("+", "-", "*"):
            return _is_integral_expression(
                node.left_operand, index
            ) and _is_integral_expression(node.right_operand, index)
        if node.operator == "**":
            exponent = node.right_operand
            return (
                isinstance(exponent, str)
                and exponent.isdigit()
                and _is_integral_expression(node.left_operand, index)
            )
        return False
    if isinstance(node, CobolExpression) and node.expression_type == "OPERAND":
        return bool(node.operands) and _is_integral_expression(node.operands[0], index)
    return False


def _fold_power(
    base: Decimal,
    exponent_value: Decimal,
    exponent_node: str | CobolExpression | None,
    index: ProgramLayoutIndex,
    dmax: int,
) -> Decimal | None:
    """``base ** exponent`` under IBM's fixed-point exponentiation rules
    ("Fixed-point data and intermediate results"):

    * an integer-literal exponent n >= 0 carries ``d1 * n`` decimal places
      -- the exact power;
    * a negative one is ``1 / (base ** |n|)`` evaluated under the *division*
      rules, so the quotient is truncated to ``dmax`` places;
    * an integral data-name exponent carries only ``dmax`` decimal places;
    * an exponent with decimal places switches the whole evaluation to
      floating point, which this module does not model -- poisoned.

    Every truncating case poisons unless the exact value already fits in
    ``dmax`` places (the truncation was a no-op)."""
    if not base.is_finite() or not exponent_value.is_finite():
        return None
    exp_frac = Fraction(exponent_value)
    if exp_frac.denominator != 1:
        return None
    kind = _exponent_kind(exponent_node, index)
    if kind == "other":
        return None
    exponent = exp_frac.numerator
    base_frac = Fraction(base)
    if base_frac == 0 and exponent <= 0:
        return None
    if abs(exponent) > _MAX_EXACT_DIGITS and abs(base_frac) not in (0, 1):
        return None
    if exponent < 0:
        power = _fraction_to_exact_decimal(Fraction(1) / (base_frac**-exponent))
        if power is None or _decimal_places(power) > dmax:
            return None
        return power
    power = _fraction_to_exact_decimal(base_frac**exponent)
    if power is None:
        return None
    if kind == "field" and _decimal_places(power) > dmax:
        return None
    return power


def _eval_binary_op(
    operator: str | None,
    left: Decimal,
    right: Decimal,
    right_node: str | CobolExpression | None,
    index: ProgramLayoutIndex,
    dmax: int,
) -> Decimal | None:
    if not left.is_finite() or not right.is_finite():
        return None
    try:
        if operator == "+":
            return _fraction_to_exact_decimal(Fraction(left) + Fraction(right))
        if operator == "-":
            return _fraction_to_exact_decimal(Fraction(left) - Fraction(right))
        if operator == "*":
            return _fraction_to_exact_decimal(Fraction(left) * Fraction(right))
        if operator == "/":
            return _truncation_free_divide(left, right, dmax)
        if operator == "**":
            return _fold_power(left, right, right_node, index, dmax)
    except (ArithmeticError, ValueError):
        return None
    return None


def _eval_expr(
    node: str | CobolExpression | None,
    index: ProgramLayoutIndex,
    env: dict[str, Decimal | str],
    dmax: int = 0,
) -> Decimal | None:
    if node is None:
        return None
    if isinstance(node, str):
        return _resolve_operand(node, index, env)
    if isinstance(node, FunctionCall):
        return None  # intrinsic functions are not folded in v1
    if isinstance(node, ArithmeticExpression):
        if node.operator == "NEGATE":
            right = _eval_expr(node.right_operand, index, env, dmax)
            return right.copy_negate() if right is not None else None
        left = _eval_expr(node.left_operand, index, env, dmax)
        right = _eval_expr(node.right_operand, index, env, dmax)
        if left is None or right is None:
            return None
        return _eval_binary_op(
            node.operator, left, right, node.right_operand, index, dmax
        )
    # `CobolExpression("OPERAND", ...)` wrapper around a single bare operand
    # (e.g. `COMPUTE X = A`) -- see `_ExpressionTreeParser.parse`.
    if node.expression_type == "OPERAND" and node.operands:
        return _resolve_operand(node.operands[0], index, env)
    return None


# -- fit-checking and rendering ------------------------------------------------


def _fits_exactly(value: Decimal, spec: FieldSpec) -> bool:
    """True only when *value* needs no rounding, truncation, or sign
    coercion to be stored in *spec* -- the "exact by construction" gate
    every numeric write goes through."""
    if spec.category is not FieldCategory.NUMERIC:
        return False
    if spec.scaling_positions:
        # A P-scaled field stores only some of the digits its value shows
        # (``9(3)PPP`` keeps 123 of 123456); truncation rules not modeled.
        return False
    if not value.is_finite():
        return False
    if value < 0 and not spec.is_signed:
        return False
    # Decided over `Fraction`, not `Decimal`. This is the one gate between
    # this module and a fabricated answer, and decimal arithmetic runs in
    # the ambient context: a value carrying more precision than that context
    # (anything out of `_exact_divide`'s 80-digit block) was silently
    # rounded by the very `abs()` and `*` used to test it, so a quotient of
    # 8.999...9982 arrived here already rounded to 9 and passed as exact.
    # A rational has no precision to round to.
    magnitude = abs(Fraction(value))
    if (magnitude * 10**spec.decimal_digits).denominator != 1:
        return False
    # bool(): Fraction's rich comparisons are untyped, so mypy reads the
    # comparison as Any under `disallow_any_return`.
    return bool(magnitude < 10**spec.integer_digits)


def _render_numeric(value: Decimal, spec: FieldSpec) -> str:
    magnitude = value.copy_abs()
    text = (
        f"{magnitude:.{spec.decimal_digits}f}"
        if spec.decimal_digits
        else str(int(magnitude))
    )
    return f"-{text}" if value < 0 and magnitude != 0 else text


def _render(value: Decimal | str, spec: FieldSpec) -> str:
    if isinstance(value, Decimal):
        return _render_numeric(value, spec)
    return value


def _seed_value(raw: str, spec: FieldSpec) -> Decimal | str | None:
    """Type a mock-generated fixture cell for use as an initial env value.
    Fixture cells are already PICTURE-valid (via `ValueFactory`), so this is
    a straight parse, not a fit-check."""
    if spec.category is FieldCategory.NUMERIC:
        try:
            return Decimal(raw)
        except InvalidOperation:
            return None
    if spec.category in _TEXT_CATEGORIES:
        return raw
    return None  # NUMERIC_EDITED / ALPHANUMERIC_EDITED / FLOAT: not modeled


__all__ = ["ConstantFoldResult", "ConstantFolder"]
