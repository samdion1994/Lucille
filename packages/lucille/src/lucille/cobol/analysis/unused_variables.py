"""
Unused variable detection for COBOL programs.

Analyzes the DATA DIVISION (WORKING-STORAGE, LINKAGE, FILE, and
LOCAL-STORAGE sections) to find declared data items that are never
referenced anywhere in the PROCEDURE DIVISION, and never structurally
depended on by another DATA DIVISION item (REDEFINES, OCCURS DEPENDING ON,
RENAMES). FILLER items are always excluded -- they are never nameable, so
"unused" is meaningless for them.

Single-program scope: like DeadCodeAnalyzer and ProgramFlowAnalyzer, this
analyzer only looks at *ast* itself, not ``ast.contained_programs``. Call
``analyze()`` separately on each contained program if needed.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from .._literals import QUOTED_LITERAL_RE
from ..models.ast_base import SourceLocation
from ..models.data_items import CobolDataItem, ConditionNameItem
from ..models.program import CobolProgram, CobolSection
from ..models.statements.base import (
    ArithmeticExpression,
    CobolExpression,
    ConditionalExpression,
    FunctionCall,
    LogicalExpression,
)
from ..models.statements.call import CallStatement
from ..models.statements.control import (
    EvaluateStatement,
    IfStatement,
    PerformStatement,
    SearchStatement,
)
from ..models.statements.data import (
    InitializeStatement,
    InspectStatement,
    MoveStatement,
    StringStatement,
    UnstringStatement,
)
from ..models.statements.misc import (
    ContinueStatement,
    MergeStatement,
    SelectStatement,
    SortStatement,
    XmlJsonStatement,
)
from ..models.walk import own_statements
from ._cics import cics_identifier_options
from ._names import (
    QUALIFIER_SEPARATOR,
    qualified_references,
    strip_translator_arguments,
)
from .caveats import input_caveats, merge_caveats

# DATA DIVISION section names whose data items are in scope for this
# analysis. Matches the exact names the DATA DIVISION parser assigns (see
# parsers/divisions/data.py) -- the same convention LinkageChecker and
# CRUDMatrixGenerator rely on.
# REPORT SECTION is deliberately absent: its report groups are not
# candidates for "unused" (nothing outside the report names them), but the
# data items they READ are -- see `_report_section_references`, which mines
# SOURCE/SUM/CONTROL out of the report-group metadata so a Report Writer
# program's fields are not all reported unused.
# TODO(known limitation): SCREEN SECTION / COMMUNICATION SECTION items
# (screen fields, CD entries) are still entirely invisible to this analyzer.
# Adding those names to this frozenset alone would be a no-op: the DATA
# DIVISION parser's _skip_section (parsers/divisions/data.py) discards those
# sections' content into always-empty section nodes, so the parser must
# first retain their data items before this set could expose them.
_DATA_SECTION_NAMES = frozenset({"FILE", "WORKING-STORAGE", "LOCAL-STORAGE", "LINKAGE"})

# OO units whose DATA DIVISION every contained METHOD sees, GLOBAL or not.
_OO_DATA_OWNERS = frozenset({"FACTORY", "OBJECT"})

# Words that can appear as, or inside, an operand's text but are never
# themselves a data-name reference: figurative constants, connective/
# qualification keywords the parser leaves joined into an operand string
# instead of splitting out (``WS-A OF WS-GRP``, ``FUNCTION UPPER-CASE(X)``,
# ``LENGTH OF X`` -- confirmed empirically, none of these reach
# ``.operands`` pre-split), and common raw condition-text keywords (SEARCH
# WHEN / EVALUATE TRUE Condition selectors, which carry only joined text --
# see ``_extract_identifiers``).
_NON_IDENTIFIER_WORDS = frozenset(
    {
        # Figurative constants / reserved literals
        "SPACE",
        "SPACES",
        "ZERO",
        "ZEROS",
        "ZEROES",
        "HIGH-VALUE",
        "HIGH-VALUES",
        "LOW-VALUE",
        "LOW-VALUES",
        "QUOTE",
        "QUOTES",
        "NULL",
        "NULLS",
        "ALL",
        # Qualification / special-register / intrinsic-function keywords
        # that stay joined into an operand's raw text
        "OF",
        "IN",
        "FUNCTION",
        "LENGTH",
        "ADDRESS",
        # Condition-text keywords (raw, un-decomposed SEARCH/EVALUATE text)
        "AND",
        "OR",
        "NOT",
        "IS",
        "ARE",
        "NUMERIC",
        "ALPHABETIC",
        "ALPHABETIC-LOWER",
        "ALPHABETIC-UPPER",
        "POSITIVE",
        "NEGATIVE",
        "THRU",
        "THROUGH",
        "TRUE",
        "FALSE",
        "EQUAL",
        "GREATER",
        "LESS",
        "THAN",
        "TO",
    }
)

_QUOTED_TEXT_RE = QUOTED_LITERAL_RE

# Statement attributes holding a single identifier string that isn't
# already folded into `.operands` by the statement's own setters -- found
# by auditing each statement model's setters for missing
# `_add_unique_operand`/`add_operand` calls.
_STR_ATTR_EXTRAS: dict[type, tuple[str, ...]] = {
    UnstringStatement: ("source_operand", "pointer_variable", "tallying_variable"),
    StringStatement: ("into_target", "pointer_variable"),
    InspectStatement: (
        "converting_from",
        "converting_to",
        "converting_before",
        "converting_after",
    ),
    SearchStatement: ("table_name", "varying_variable"),
    # ``CONTINUE AFTER expr SECONDS`` reads every operand of its delay (#578).
    ContinueStatement: ("delay_expression",),
}

# Statement attributes holding a plain list of operand strings that never
# reach `.operands`. `DELIMITED BY <identifier>` is a real reference -- it
# is the *value* the runtime splits or joins on -- and both STRING and
# UNSTRING keep it here rather than in the operand bag, so a delimiter held
# in a variable used to be reported unused. (UNSTRING's per-target
# `delimiter_var` is a different clause, already covered by
# `_DICT_LIST_EXTRAS` below.) A literal delimiter is quoted text and
# `_extract_identifiers` drops it.
_STR_LIST_EXTRAS: dict[type, tuple[str, ...]] = {
    UnstringStatement: ("delimiters",),
    StringStatement: ("delimiters",),
}

# Statement attributes holding a list of dicts with identifier-bearing
# keys, none of which reach `.operands`.
_DICT_LIST_EXTRAS: dict[type, tuple[tuple[str, tuple[str, ...]], ...]] = {
    UnstringStatement: (("into_targets", ("target", "delimiter_var", "count_var")),),
    # ``INITIALIZE X REPLACING NUMERIC DATA BY WS-ZERO``: the BY value is
    # read. A literal arrives quoted, and its quoted text is never taken
    # for a name.
    InitializeStatement: (("replacing_clauses", ("by_value",)),),
    InspectStatement: (
        ("tallying_clauses", ("counter", "value", "before", "after")),
        ("replacing_clauses", ("from_value", "to_value", "before", "after")),
    ),
    SortStatement: (("keys", ("field",)),),
    MergeStatement: (("keys", ("field",)),),
}


@dataclass
class UnusedVariableItem:
    """A DATA DIVISION item identified as unused (never referenced)."""

    name: str
    level: int
    section: str
    location: SourceLocation
    from_copybook: bool = False
    #: ``"AMT OF OUT-REC"`` (every enclosing item, innermost first) when
    #: another declared item shares this one's name, else ``None``.
    qualified_name: str | None = None
    #: The nearest enclosing group the PROCEDURE DIVISION names directly
    #: (``IF ACCTFILE-STATUS = '00'`` for ``ACCTFILE-STAT1``), else ``None``.
    #: The item's storage is then read or written through that group; only
    #: its own name goes unused, so lint grades it info rather than warning.
    used_group: str | None = None
    #: A LINKAGE item the PROCEDURE DIVISION (or an ENTRY) receives in its
    #: ``USING`` list: named there, and holding its place in the caller's
    #: argument list, so removing it would shift every later parameter.
    in_using: bool = False

    def to_dict(self) -> dict[str, Any]:
        result: dict[str, Any] = {
            "name": self.name,
            "level": self.level,
            "section": self.section,
            "location": self.location.to_dict(),
            "from_copybook": self.from_copybook,
        }
        if self.qualified_name:
            result["qualified_name"] = self.qualified_name
        if self.used_group:
            result["used_group"] = self.used_group
        if self.in_using:
            result["in_using"] = True
        return result


@dataclass
class UnusedVariableReport:
    """Result of an unused-variable analysis."""

    unused_items: list[UnusedVariableItem] = field(default_factory=list)
    total_variables: int = 0
    referenced_variables: int = 0
    skipped_copybook_count: int = 0
    #: What the analysis could not see (see :mod:`.caveats`).
    caveats: list[str] = field(default_factory=list)
    #: Expanded line numbers of items marked used only by whole-group
    #: propagation (e.g. ``CALL ... USING <group>``), never named directly.
    via_group_lines: frozenset[int] = field(default_factory=frozenset, repr=False)

    @property
    def unused_count(self) -> int:
        return len(self.unused_items)

    @property
    def has_unused_variables(self) -> bool:
        return len(self.unused_items) > 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "unused_variables": [item.to_dict() for item in self.unused_items],
            "summary": {
                "total_variables": self.total_variables,
                "referenced_variables": self.referenced_variables,
                "unused_variables": self.unused_count,
                "skipped_copybook_variables": self.skipped_copybook_count,
            },
            "caveats": list(self.caveats),
        }


def copybook_item_names(
    ast: CobolProgram,
    source_map: dict[int, tuple[str, int]] | None,
    main_file: str,
) -> set[str]:
    """Upper-cased names of the data items that reached *ast* through an
    expanded COPY, for ``copybook_item_names=`` of this analyzer and of
    ``LintAnalyzer``.

    Read off the expansion's source map: an item whose declaration line maps
    to a file other than *main_file* came from a copybook. A name the program
    also declares itself is left out, so its own copy keeps its warning.
    Every program unit counts (``collect_declared_items`` is program-scoped,
    so the outermost unit alone would leave a contained program's copybook
    fields out). An empty or missing map gives an empty set.
    """
    main = os.path.normcase(os.path.abspath(main_file))
    source_map = source_map or {}
    from_copybook: set[str] = set()
    local: set[str] = set()
    for unit in ast.program_units():
        for item in collect_declared_items(unit):
            line = item.location.line if item.location is not None else None
            origin = source_map.get(line) if line is not None else None
            name = item.name.upper()
            if origin is not None and (
                os.path.normcase(os.path.abspath(origin[0])) != main
            ):
                from_copybook.add(name)
            else:
                local.add(name)
    return from_copybook - local


def collect_declared_items(ast: CobolProgram) -> list[CobolDataItem]:
    """Collect every non-FILLER, non-synthetic data item across the
    in-scope DATA DIVISION sections (FILE, WORKING-STORAGE, LOCAL-STORAGE,
    LINKAGE), including nested group children.

    Exposed as a standalone helper so callers (e.g. the CLI) can reuse the
    same declared-name walk to diff an unexpanded parse against an
    expanded one for copybook-provenance detection -- see
    ``UnusedVariableAnalyzer``'s docstring.

    Items named ``ANONYMOUS-<level>-<line>`` are excluded alongside FILLER:
    the DATA DIVISION parser (``data_clauses.py``) generates that name for
    any level-number entry with no real IDENTIFIER token, so it is never a
    name a program could reference -- same rationale as FILLER, and it
    also filters out the clause fragments SCREEN SECTION/REPORT SECTION
    entries get mis-parsed as (see module docstring's "known limitations").
    """
    data_div = ast.data_division
    if data_div is None:
        return []

    items: list[CobolDataItem] = []
    for section in data_div.sections:
        if not isinstance(section, CobolSection):
            continue
        if (section.section_name or "").upper() not in _DATA_SECTION_NAMES:
            continue
        for top_item in section.data_items:
            items.append(top_item)
            items.extend(top_item.get_all_children())

    return [
        item
        for item in items
        if not item.is_filler and not item.name.upper().startswith("ANONYMOUS-")
    ]


#: Statement attributes that hold a procedure (paragraph / section) name:
#: PERFORM's target and THRU, SORT / MERGE input / output procedures.
_PROCEDURE_NAME_ATTRS: tuple[str, ...] = (
    "target_paragraph",
    "thru_paragraph",
    "processing_procedure",
    "processing_procedure_thru",
    "input_procedure",
    "input_procedure_thru",
    "output_procedure",
    "output_procedure_thru",
)


def _procedure_operands(stmt: Any) -> set[str]:
    """Upper-cased procedure names *stmt* names (PERFORM / GO TO / ALTER /
    SORT-MERGE procedures): operands that are never data references."""
    names: set[str] = set()
    for attr in _PROCEDURE_NAME_ATTRS:
        value = getattr(stmt, attr, None)
        if isinstance(value, str) and value:
            names.add(value.strip().upper())
    for value in getattr(stmt, "target_paragraphs", None) or []:
        if isinstance(value, str) and value:
            names.add(value.strip().upper())
    for alteration in getattr(stmt, "alterations", None) or []:
        if isinstance(alteration, dict):
            for key in ("from_paragraph", "to_paragraph"):
                value = alteration.get(key)
                if isinstance(value, str) and value:
                    names.add(value.strip().upper())
    return names


def _is_global_record(record: CobolDataItem) -> bool:
    """Whether *record* carries GLOBAL directly or via ``FD ... IS GLOBAL``."""
    if getattr(record, "is_global", False):
        return True
    fd_clauses = record.get_metadata("fd_clauses")
    return isinstance(fd_clauses, dict) and bool(fd_clauses.get("global"))


def inherited_data_records(
    ast: CobolProgram,
) -> list[tuple[CobolProgram, str, CobolDataItem]]:
    """``(owner, section name, record)`` for every 01/77 record of a program
    enclosing *ast* that *ast*'s own statements can name (#504).

    A contained program sees each enclosing program's ``GLOBAL`` records
    (and everything under them); a METHOD sees *all* of its FACTORY /
    OBJECT paragraph's data, GLOBAL or not. Innermost container first. A
    name *ast* declares itself, or a nearer container already supplied,
    hides the farther one, as COBOL name resolution does. ``EXTERNAL``
    needs no case of its own: an EXTERNAL record is declared in each
    program that uses it. The records are *not* part of
    ``collect_declared_items`` -- *ast* does not declare them, so they are
    never *ast*'s unused items -- but every analyzer that resolves *ast*'s
    references to declarations (xref, lineage, move-type-check) must see
    them.
    """
    hidden = {item.name.upper() for item in collect_declared_items(ast)}
    result: list[tuple[CobolProgram, str, CobolDataItem]] = []
    owner: CobolProgram | None = ast.enclosing_program
    while owner is not None:
        if owner.data_division is not None:
            shares_all = getattr(owner, "unit_kind", "PROGRAM") in _OO_DATA_OWNERS
            for section in owner.data_division.sections:
                if not isinstance(section, CobolSection):
                    continue
                section_name = section.section_name or ""
                if section_name.upper() not in _DATA_SECTION_NAMES:
                    continue
                for record in section.data_items:
                    if not isinstance(record, CobolDataItem) or record.is_filler:
                        continue
                    name = (record.name or "").upper()
                    if name in hidden:
                        continue
                    if shares_all or _is_global_record(record):
                        result.append((owner, section_name, record))
                        hidden.add(name)
        owner = owner.enclosing_program
    return result


def _extract_identifiers(operand: Any) -> set[str]:
    """Extract every candidate data-name reference out of an operand's raw
    text.

    Statement parsers frequently join a whole qualified reference,
    subscript, reference-modification, special register, or intrinsic
    function call into a *single* operand string instead of splitting out
    the underlying data-name(s) -- confirmed empirically:
    ``MoveStatement.source`` for ``MOVE WS-A OF WS-GRP TO ...`` is the
    literal string ``"WS-A OF WS-GRP"``; ``"FUNCTION UPPER-CASE(WS-X)"``
    and ``"LENGTH OF WS-X"`` shapes are the same. Treating an operand as
    one opaque token (the previous approach) meant ``WS-A``/``WS-GRP``/
    ``WS-X`` never matched a declared item's bare name and were falsely
    reported unused -- caught by Copilot review on the PR that introduced
    this analyzer.

    Quoted substrings are stripped first so literal text is never mistaken
    for an identifier (also handles the plain-literal-operand case, e.g.
    ``"'HELLO'"`` reduces to nothing); every remaining letter-led token is
    a candidate, filtered against ``_NON_IDENTIFIER_WORDS`` (figurative
    constants, qualification/special-register/intrinsic-function keywords,
    raw condition-text keywords). A bare numeric literal (``"12345"``)
    never matches at all, since a token must start with a letter.

    A qualified reference keeps its qualifiers (see
    ``_names.qualified_references``): ``"WS-A OF WS-GRP"`` yields
    ``"WS-A OF WS-GRP"`` and ``"WS-GRP"``, so two same-named fields in
    different records can be told apart (issue #258).

    Deliberately over-inclusive: a token that isn't really a data-name
    (e.g. an intrinsic function name like ``UPPER-CASE``) only risks
    coincidentally matching an unrelated declared item and marking it
    used -- the analyzer's stated bias throughout is that a missed
    truly-unused variable is safe, a falsely-flagged used one is not.
    """
    if not isinstance(operand, str) or not operand:
        return set()

    stripped = strip_translator_arguments(_QUOTED_TEXT_RE.sub(" ", operand))
    return qualified_references(stripped, _NON_IDENTIFIER_WORDS)


def screen_section_references(data_div: Any) -> list[dict[str, Any]]:
    """The data items a SCREEN SECTION's fields bind (#501).

    The DATA DIVISION parser skips the SCREEN SECTION's grammar but keeps
    each ``USING`` / ``FROM`` / ``TO`` operand as ``{"clause", "text",
    "line"}`` in the section's ``screen_references`` metadata: a field
    ``USING WS-NAME`` displays and accepts WS-NAME whenever the screen is
    DISPLAYed or ACCEPTed, without the PROCEDURE DIVISION naming it.
    """
    found: list[dict[str, Any]] = []
    for section in getattr(data_div, "sections", None) or []:
        if not isinstance(section, CobolSection):
            continue
        if (section.section_name or "").upper() != "SCREEN":
            continue
        for reference in section.get_metadata("screen_references") or []:
            if isinstance(reference, dict) and reference.get("text"):
                found.append(reference)
    return found


def _mark_subtree_used(
    item: CobolDataItem,
    group_used: dict[int, bool],
    via_group: set[int] | None = None,
) -> None:
    """Mark *item* and everything beneath it used, structurally.

    When *via_group* is provided, every descendant not already marked used
    before this propagation is recorded as reached only through its enclosing
    group (e.g. ``CALL ... USING <group>``).
    """
    group_used[id(item)] = True
    for child in item.children:
        if isinstance(child, CobolDataItem):
            if via_group is not None and not group_used.get(id(child)):
                via_group.add(id(child))
            _mark_subtree_used(child, group_used, via_group)


def _mark_whole_group_subtrees(
    refs: set[str],
    own_refs: _NameMatcher,
    group_used: dict[int, bool],
) -> set[int]:
    """Mark every subtree of a whole-group reference used; return the ids of
    descendants reached only by this propagation."""
    via_group: set[int] = set()
    for ref in refs:
        for item in own_refs.resolve(ref):
            if isinstance(item, CobolDataItem):
                _mark_subtree_used(item, group_used, via_group)
    return via_group


def _is_elementary_data_item(item: CobolDataItem) -> bool:
    """Whether *item* has no subordinate data items (level-88/66 excluded)."""
    return not any(
        isinstance(child, CobolDataItem) and child.level not in (66, 88)
        for child in item.children
    )


def _mark_ancestors_used(item: CobolDataItem, group_used: dict[int, bool]) -> None:
    """Mark every enclosing group item of *item* used."""
    node = getattr(item, "parent", None)
    while isinstance(node, CobolDataItem):
        group_used[id(node)] = True
        node = getattr(node, "parent", None)


def _corresponding_paths(
    group: CobolDataItem, prefix: tuple[str, ...] = ()
) -> dict[tuple[str, ...], list[CobolDataItem]]:
    """Map relative qualification paths below *group* to eligible subordinate
    items for CORRESPONDING (excluding FILLER, REDEFINES, OCCURS, 66/88, and
    anything beneath them)."""
    out: dict[tuple[str, ...], list[CobolDataItem]] = {}
    for child in group.children:
        if not isinstance(child, CobolDataItem) or child.level in (66, 88):
            continue
        if child.is_filler or child.redefines or child.occurs_clause is not None:
            continue
        path = (*prefix, child.name.upper())
        out.setdefault(path, []).append(child)
        for sub_path, sub_items in _corresponding_paths(child, path).items():
            out.setdefault(sub_path, []).extend(sub_items)
    return out


def _corresponding_pair_eligible(
    source: CobolDataItem, target: CobolDataItem, require_both_elementary: bool
) -> bool:
    s_elem = _is_elementary_data_item(source)
    t_elem = _is_elementary_data_item(target)
    return (s_elem and t_elem) if require_both_elementary else (s_elem or t_elem)


def _mark_corresponding_used(
    source: CobolDataItem,
    target: CobolDataItem,
    group_used: dict[int, bool],
    *,
    require_both_elementary: bool = False,
) -> None:
    """Mark matching subordinate pairs of a CORRESPONDING statement (same
    relative qualification path; at least one side elementary for MOVE, both
    sides elementary for ADD/SUBTRACT) and their enclosing groups used;
    unmatched siblings keep their own standing."""
    group_used[id(source)] = True
    group_used[id(target)] = True
    src_paths = _corresponding_paths(source)
    tgt_paths = _corresponding_paths(target)
    for path in src_paths.keys() & tgt_paths.keys():
        for s_item in src_paths[path]:
            for t_item in tgt_paths[path]:
                if not _corresponding_pair_eligible(
                    s_item, t_item, require_both_elementary
                ):
                    continue
                _mark_subtree_used(s_item, group_used)
                _mark_ancestors_used(s_item, group_used)
                _mark_subtree_used(t_item, group_used)
                _mark_ancestors_used(t_item, group_used)


def _renames_is_referenced(
    renames: Any, record: CobolDataItem | None, refs: _NameMatcher
) -> bool:
    """Whether level-66 *renames* is referenced (bare or qualified by its
    record or enclosing FD file name)."""
    name = str(getattr(renames, "name", "") or "").upper()
    if not name:
        return False
    if name in refs._bare:
        return True
    chains = refs._qualified.get(name)
    if not chains:
        return False
    if record is None:
        return True
    allowed = {record.name.upper()}
    fd_name = record.get_metadata("fd_file_name")
    if fd_name:
        allowed.add(str(fd_name).upper())
    return any(allowed.issuperset(qualifiers) for qualifiers in chains)


def _find_renames_endpoint(
    ordered: list[CobolDataItem], name: str, qualifiers: list[str]
) -> int | None:
    """Locate a RENAMES FROM/THRU operand inside *ordered* subordinate items."""
    wanted_name = name.upper()
    wanted_quals = [q.upper() for q in qualifiers]
    matches = [
        idx
        for idx, item in enumerate(ordered)
        if item.name.upper() == wanted_name
        and (not wanted_quals or _qualifiers_match(item, wanted_quals))
    ]
    return matches[0] if len(matches) == 1 else None


def _mark_renames_span(
    renames: Any, record: CobolDataItem, group_used: dict[int, bool]
) -> None:
    """Mark all items spanned by *renames* (FROM through THRU, inclusive, plus
    enclosing groups and the THRU endpoint's subtree) used."""
    from_name = getattr(renames, "renames_from", None)
    if not from_name:
        return
    ordered = [c for c in record.get_all_children() if isinstance(c, CobolDataItem)]
    start_idx = _find_renames_endpoint(
        ordered, str(from_name), list(getattr(renames, "renames_from_qualifiers", ()))
    )
    if start_idx is None:
        return
    through_name = getattr(renames, "renames_through", None)
    if through_name:
        end_idx = _find_renames_endpoint(
            ordered,
            str(through_name),
            list(getattr(renames, "renames_through_qualifiers", ())),
        )
        if end_idx is None:
            end_idx = start_idx
    else:
        end_idx = start_idx
    if end_idx < start_idx:
        return
    for item in ordered[start_idx : end_idx + 1]:
        group_used[id(item)] = True
    _mark_subtree_used(ordered[end_idx], group_used)
    _mark_ancestors_used(ordered[start_idx], group_used)
    _mark_ancestors_used(ordered[end_idx], group_used)


def _propagate_renames(
    ast: CobolProgram,
    own_refs: _NameMatcher,
    global_refs: _NameMatcher,
    global_ids: set[int],
    group_used: dict[int, bool],
) -> None:
    """Mark items spanned by a level-66 RENAMES used only when the 66-level
    item itself is referenced."""
    data_div = ast.data_division
    if data_div is None:
        return
    for section in data_div.sections:
        if not isinstance(section, CobolSection):
            continue
        if (section.section_name or "").upper() not in _DATA_SECTION_NAMES:
            continue
        last_record: CobolDataItem | None = None
        for child in section.children:
            if isinstance(child, CobolDataItem):
                last_record = child
            elif getattr(child, "node_type", None) == "RenamesItem":
                refs = (
                    global_refs
                    if last_record is not None and id(last_record) in global_ids
                    else own_refs
                )
                if last_record is not None and _renames_is_referenced(
                    child, last_record, refs
                ):
                    _mark_renames_span(child, last_record, group_used)


def _names_from_value(value: object) -> set[str]:
    """Identifiers referenced by one operand-position value, dispatching on
    shape: a ``CobolExpression`` is walked structurally, anything else is
    treated as operand text. The one shared form of a dispatch previously
    hand-rolled at three sites (``FunctionCall`` arguments,
    ``ConditionalExpression``/``ArithmeticExpression`` operands, and the
    ``EvaluateStatement`` subjects walk).
    """
    if isinstance(value, CobolExpression):
        return _walk_expression_operands(value)
    return _extract_identifiers(value)


def _walk_binary_operands(
    expr: ConditionalExpression | ArithmeticExpression,
) -> set[str]:
    """Collect operands from a conditional or arithmetic expression."""
    if expr.left_operand is None and expr.right_operand is None:
        # A condition the builder could not decompose (``X EXCEEDS Y``,
        # a class test without IS) keeps only its raw text. Now that a
        # PERFORM UNTIL guard is walked through its tree (#539), this
        # is the only place its names can come from.
        raw = expr.get_metadata("raw_condition")
        if raw:
            return _extract_identifiers(str(raw))
    names: set[str] = set()
    for operand in (expr.left_operand, expr.right_operand):
        names |= _names_from_value(operand)
    return names


def _walk_fallback_operands(expr: CobolExpression) -> set[str]:
    """Fallback identifier extraction for opaque expression shapes."""
    # Unrecognized/opaque expression shape: fall back to the raw text this
    # codebase always keeps around for exactly this situation. Scan every
    # operand, not just the first -- a programmatically built expression may
    # carry several, and dropping operands[1:] falsely reported those names
    # unused.
    names: set[str] = set()
    if expr.operands:
        for operand in expr.operands:
            names |= _extract_identifiers(str(operand))
        return names
    raw = expr.get_metadata("raw_condition")
    if raw:
        names |= _extract_identifiers(str(raw))
    return names


def _walk_expression_operands(expr: CobolExpression | None) -> set[str]:
    """Collect every leaf identifier referenced by a condition/arithmetic
    expression tree (IF conditions, PERFORM UNTIL guards, COMPUTE
    expressions). Falls back to best-effort raw-text extraction for a node
    shape that couldn't be structurally decomposed, mirroring
    ``program_flow/condition_text.py``'s ``render_condition_text`` fallback
    chain.
    """
    if expr is None:
        return set()

    if isinstance(expr, LogicalExpression):
        return _walk_expression_operands(
            expr.left_condition
        ) | _walk_expression_operands(expr.right_condition)

    if isinstance(expr, FunctionCall):
        names: set[str] = set()
        for arg in expr.arguments:
            names |= _names_from_value(arg)
        return names

    if isinstance(expr, (ConditionalExpression, ArithmeticExpression)):
        return _walk_binary_operands(expr)

    tree = getattr(expr, "condition_tree", None)
    if isinstance(tree, CobolExpression):
        # A PERFORM UNTIL guard: the raw joined text sits in `operands`, the
        # structural tree next to it. Walk the tree -- the text would also
        # yield a SPECIAL-NAMES class-name (``UNTIL X IS NOT VALID-CODE``)
        # as if it were a data item (#539).
        return _walk_expression_operands(tree)

    return _walk_fallback_operands(expr)


def _ancestor_names(item: Any) -> list[str]:
    """Upper-cased names of *item*'s enclosing data items, innermost first."""
    names: list[str] = []
    node = getattr(item, "parent", None)
    while isinstance(node, CobolDataItem):
        names.append(node.name.upper())
        node = getattr(node, "parent", None)
    return names


def qualified_data_name(item: Any, by_name: dict[str, list[Any]]) -> str | None:
    """``"AMT OF OUT-REC"`` for an item whose name another declared item
    shares, else ``None``."""
    name = item.name.upper()
    if len(by_name.get(name, [])) <= 1:
        return None
    return QUALIFIER_SEPARATOR.join([name, *_ancestor_names(item)])


def _qualifiers_match(item: Any, qualifiers: list[str]) -> bool:
    """Whether *qualifiers* (as written, innermost first) name enclosing
    items of *item* in ascending order -- the COBOL rule: each qualifier
    must be a containing item, but intermediate levels may be skipped."""
    ancestors = iter(_ancestor_names(item))
    return all(q in ancestors for q in qualifiers)


def _redefines_targets(item: CobolDataItem, by_name: dict[str, list[Any]]) -> list[Any]:
    """The item(s) *item* REDEFINES: its same-named sibling when it has one,
    else every item of that name."""
    name = (item.redefines or "").upper()
    candidates = [c for c in by_name.get(name, []) if isinstance(c, CobolDataItem)]
    parent = getattr(item, "parent", None)
    siblings = [c for c in candidates if getattr(c, "parent", None) is parent]
    return siblings or candidates


def _collect_redefining_items(ast: CobolProgram) -> list[CobolDataItem]:
    """Every data item in the in-scope DATA DIVISION sections that carries a
    ``REDEFINES`` clause, including ``FILLER`` / anonymous items."""
    data_div = ast.data_division
    if data_div is None:
        return []
    redefining: list[CobolDataItem] = []
    for section in data_div.sections:
        if not isinstance(section, CobolSection):
            continue
        if (section.section_name or "").upper() not in _DATA_SECTION_NAMES:
            continue
        for top_item in section.data_items:
            if top_item.redefines:
                redefining.append(top_item)
            for child in top_item.get_all_children():
                if child.redefines:
                    redefining.append(child)
    return redefining


def _is_redefiner_used(item: CobolDataItem, group_used: dict[int, bool]) -> bool:
    """True when *item* or any of its subordinate data items is marked used."""
    if group_used.get(id(item)):
        return True
    if any(group_used.get(id(child)) for child in item.get_all_children()):
        group_used[id(item)] = True
        return True
    return False


def _propagate_redefines(
    ast: CobolProgram,
    by_name: dict[str, list[Any]],
    is_used: Callable[[CobolDataItem], bool],
    group_used: dict[int, bool],
) -> None:
    """Propagate usage across REDEFINES chains (including FILLER REDEFINES)."""
    redefining_items = _collect_redefining_items(ast)
    for item in redefining_items:
        is_used(item)
    redefines_edges = [
        (item, _redefines_targets(item, by_name)) for item in redefining_items
    ]
    changed = True
    while changed:
        changed = False
        for redefining_item, targets in redefines_edges:
            if not _is_redefiner_used(redefining_item, group_used):
                continue
            for target in targets:
                if not group_used.get(id(target)):
                    group_used[id(target)] = True
                    changed = True


class _NameMatcher:
    """Resolves references (as ``_extract_identifiers`` spells them, with
    ``" OF "`` qualifiers) to the declared items they can mean.

    The standard COBOL rule (issue #258): a qualified reference means the
    item of that name whose enclosing items match the qualifiers; an
    unqualified one means the item of that name, which the compiler requires
    to be unique. Where that cannot pick one item -- an unqualified
    reference to a shared name, or qualifiers that match no candidate (a
    file-name qualifier, say) -- every candidate counts, so a reference can
    only ever keep an item alive, never hide one.
    """

    def __init__(self, refs: set[str], by_name: dict[str, list[Any]]) -> None:
        self._by_name = by_name
        self._bare: set[str] = set()
        self._qualified: dict[str, list[list[str]]] = {}
        for ref in refs:
            name, *qualifiers = ref.split(QUALIFIER_SEPARATOR)
            if qualifiers:
                self._qualified.setdefault(name, []).append(qualifiers)
            else:
                self._bare.add(name)

    def names(self, item: Any) -> bool:
        """Whether any reference resolves to *item*."""
        name = item.name.upper()
        if name in self._bare:
            return True
        chains = self._qualified.get(name)
        if not chains:
            return False
        candidates = self._by_name.get(name, [])
        if len(candidates) <= 1:
            return True
        return any(
            _qualifiers_match(item, qualifiers)
            or not any(_qualifiers_match(c, qualifiers) for c in candidates)
            for qualifiers in chains
        )

    def resolve(self, ref: str) -> list[Any]:
        """The declared items one reference means."""
        name, *qualifiers = ref.split(QUALIFIER_SEPARATOR)
        candidates = self._by_name.get(name, [])
        if not qualifiers or len(candidates) <= 1:
            return list(candidates)
        matched = [c for c in candidates if _qualifiers_match(c, qualifiers)]
        return matched or list(candidates)


def _all_contained_units(ast: CobolProgram) -> list[CobolProgram]:
    """Every program unit contained in *ast*, at any depth."""
    units: list[CobolProgram] = []
    for contained in ast.contained_programs:
        units.append(contained)
        units += _all_contained_units(contained)
    return units


def _using_names(unit: Any) -> list[str]:
    """The operands of *unit*'s ``PROCEDURE DIVISION USING`` and of its
    ``ENTRY ... USING`` statements (a contained program's are its own)."""
    names: list[str] = []
    division = unit.get_division("PROCEDURE")
    if division is not None:
        names += [str(p) for p in division.get_metadata("using_parameters") or []]
    # find_all_by_type also walks the contained programs: leave theirs out
    inner = {
        id(stmt)
        for contained in getattr(unit, "contained_programs", None) or []
        for stmt in contained.find_all_by_type("EntryStatement")
    }
    for stmt in unit.find_all_by_type("EntryStatement"):
        if id(stmt) not in inner:
            names += [str(p) for p in getattr(stmt, "using_parameters", None) or []]
    return names


def _mark_using_parameters(ast: Any, items: list[UnusedVariableItem]) -> None:
    """Set :attr:`UnusedVariableItem.in_using` on the LINKAGE items of
    *items* that a ``PROCEDURE DIVISION USING`` / ``ENTRY USING`` names."""
    if not any(item.section == "LINKAGE" for item in items):
        return
    # the analysed unit's own USING lists: another program of the file
    # receiving an item of the same name says nothing about this one
    using = {name.upper() for name in _using_names(ast)}
    for item in items:
        if item.section == "LINKAGE" and item.name.upper() in using:
            item.in_using = True


class UnusedVariableAnalyzer:
    """Analyzer for detecting unused (never-referenced) DATA DIVISION items.

    A data item is considered "used" if any of the following holds:

    - Its own name is referenced anywhere in the PROCEDURE DIVISION (as a
      MOVE/DISPLAY/arithmetic/CALL/SET/... operand, an IF/EVALUATE/SEARCH/
      PERFORM UNTIL condition operand, or similar).
    - It is a group item and any of its descendant fields is used.
    - It has a level-88 condition-name child that is itself referenced
      (e.g. ``IF ORDER-VALID`` where ``ORDER-VALID`` is a condition name
      on this item).
    - It is named by another item's REDEFINES or spanned by a level-66
      RENAMES (including intermediate items in ``RENAMES A THRU C``), *and*
      that aliasing item is itself used, or it is named by OCCURS ...
      DEPENDING ON (which is an unconditional structural dependency).

    FILLER items and level-88/level-66 items themselves are never reported
    (see module docstring and ``collect_declared_items``).

    Known limitations (documented rather than silently guessed, matching
    this package's convention -- see ``.okf/analysis.md``):

    - EXEC CICS and EXEC DLI statement arguments are not scanned for
      identifiers (no fixed argument-role shape to key off, same gap
      ``BoundaryInventoryAnalyzer`` documents for these two statement
      types). A field referenced *only* inside one of these may be
      falsely reported unused.
    - SEARCH WHEN and EVALUATE TRUE Condition-type selectors carry only
      raw joined text (never a structural tree -- confirmed against
      ``search_parser.py``/``evaluate_parser.py``); identifier extraction
      there is a best-effort regex, not exact.
    - Same-named items in different records (the input/output record
      pair ``MOVE CORRESPONDING`` relies on) are told apart by the
      qualifiers of each reference (``AMT OF OUT-REC``) and by REDEFINES
      siblinghood. An unqualified reference to a shared name, and the
      OCCURS DEPENDING ON / RENAMES name lookups, still count for every
      item of that name.
    - SCREEN SECTION, REPORT SECTION, and COMMUNICATION SECTION headers
      are now recognized by the DATA DIVISION parser and their content
      discarded into distinctly-named, always-empty ``SCREEN``/``REPORT``/
      ``COMMUNICATION`` sections (a separate parser fix, landed after this
      analyzer was first written -- see ``parsers/divisions/data.py``'s
      ``_skip_section``). ``collect_declared_items`` only recognizes
      FILE/WORKING-STORAGE/LOCAL-STORAGE/LINKAGE, so these three sections
      contribute nothing to the declared-item set either way -- no
      analyzer-side change was needed once the parser stopped corrupting
      WORKING-STORAGE with their clause keywords. Their content (screen
      fields, report groups, CD entries) is simply invisible to this
      analyzer, same as any other construct outside its documented scope.

    Example:
        ```python
        from lucille.cobol import parse_cobol
        from lucille.cobol.analysis.unused_variables import UnusedVariableAnalyzer

        result = parse_cobol(source)
        report = UnusedVariableAnalyzer().analyze(result.ast)
        for item in report.unused_items:
            print(f"Unused: {item.name} at line {item.location.line}")
        ```
    """

    def analyze(
        self,
        ast: CobolProgram,
        *,
        include_copybook_variables: bool = True,
        copybook_item_names: set[str] | None = None,
    ) -> UnusedVariableReport:
        """Analyze *ast* for unused DATA DIVISION items.

        Args:
            ast: The parsed COBOL program AST.
            include_copybook_variables: When False, unused items whose
                name is in *copybook_item_names* are excluded from
                ``report.unused_items`` (counted instead in
                ``report.skipped_copybook_count``). Has no effect when
                *copybook_item_names* is None -- this analyzer has no way
                to know a data item's originating file on its own.
            copybook_item_names: Uppercased names of data items that came
                from an expanded COPY, as determined by the caller (e.g.
                by diffing ``collect_declared_items()`` on an unexpanded
                parse against the expanded one -- see the ``unused-variables``
                CLI subcommand for a worked example). None (default) means
                "no copybook-provenance information available".

        Returns:
            An UnusedVariableReport.
        """
        report = self._analyze(
            ast,
            include_copybook_variables=include_copybook_variables,
            copybook_item_names=copybook_item_names,
        )
        _mark_using_parameters(ast, report.unused_items)
        provenance = (
            [
                "copybook variables could not be told apart (no copybook "
                "provenance was given), so none were excluded"
            ]
            if not include_copybook_variables and copybook_item_names is None
            else []
        )
        report.caveats = merge_caveats(input_caveats(ast), provenance, report.caveats)
        return report

    @staticmethod
    def _index_declared_items(
        declared_items: list[CobolDataItem], shares_all_data: bool
    ) -> tuple[set[int], dict[str, list[Any]]]:
        """Build the GLOBAL/OO-visible id set and upper-case name index."""
        global_ids: set[int] = set()
        for item in declared_items:
            if shares_all_data or _is_global_record(item):
                global_ids.add(id(item))
                global_ids.update(id(child) for child in item.get_all_children())

        by_name: dict[str, list[Any]] = {}
        for item in declared_items:
            by_name.setdefault(item.name.upper(), []).append(item)
            for child in item.children:
                if isinstance(child, ConditionNameItem):
                    by_name.setdefault(child.name.upper(), []).append(child)
        return global_ids, by_name

    @classmethod
    def _mark_item_usage(
        cls,
        item: CobolDataItem,
        group_used: dict[int, bool],
        global_ids: set[int],
        own_refs: _NameMatcher,
        global_refs: _NameMatcher,
    ) -> bool:
        """Recursively compute and memoize whether *item* or any child is used."""
        key = id(item)
        if key in group_used:
            return group_used[key]
        group_used[key] = False  # cycle guard
        refs = global_refs if key in global_ids else own_refs
        result = refs.names(item)
        if not result:
            result = any(
                isinstance(child, ConditionNameItem) and refs.names(child)
                for child in item.children
            )
        if not result:
            result = any(
                isinstance(child, CobolDataItem)
                and cls._mark_item_usage(
                    child, group_used, global_ids, own_refs, global_refs
                )
                for child in item.children
            )
        group_used[key] = result
        return result

    def _mark_structural_usage(
        self,
        ast: CobolProgram,
        shares_all_data: bool,
        own_refs: _NameMatcher,
        by_name: dict[str, list[Any]],
        group_used: dict[int, bool],
    ) -> set[int]:
        """Mark CORRESPONDING pairs, whole-group subtrees, and CICS translator items."""
        # ``MOVE CORRESPONDING A TO B``: the operands are the subordinates
        # of A and B that share a name (IBM: "items in identifier-1 and
        # identifier-2 with the same data-name"), so those -- and only
        # those -- are referenced by the statement. A field with no
        # same-named twin stays assessed.
        # An OO FACTORY/OBJECT unit has no statements of its own: its METHODs
        # do the CALL USING / CORRESPONDING work on its data, so read theirs.
        statement_units = [ast]
        if shares_all_data:
            statement_units += _all_contained_units(ast)
        for unit in statement_units:
            for source_ref, target_ref, require_both in self._corresponding_pairs(unit):
                sources = [
                    i
                    for i in own_refs.resolve(source_ref)
                    if isinstance(i, CobolDataItem)
                ]
                targets = [
                    i
                    for i in own_refs.resolve(target_ref)
                    if isinstance(i, CobolDataItem)
                ]
                for source in sources:
                    for target in targets:
                        _mark_corresponding_used(
                            source,
                            target,
                            group_used,
                            require_both_elementary=require_both,
                        )

        # A group passed whole to another program is consumed field by field
        # by code this analyzer cannot see, so every item beneath it is used.
        # Propagation elsewhere runs child -> parent only, which is right for
        # `MOVE 'X' TO WS-CHILD` (the group is touched because a field was)
        # but leaves `CALL 'SUB' USING WS-GRP` reporting every field of
        # WS-GRP unused. Deliberately limited to CALL arguments rather than
        # any group reference: `MOVE SPACES TO WS-GRP` really does leave its
        # fields never individually referenced, which is a finding worth
        # keeping. Descendants marked only here are kept in ``via_group_lines``
        # so downstream copybook-field metrics classify them under ``via_group``
        # rather than direct references.
        whole_group_refs = {
            ref
            for unit in statement_units
            for ref in self._whole_group_references(unit)
        }
        via_group_ids = _mark_whole_group_subtrees(
            whole_group_refs, own_refs, group_used
        )

        # The CICS translator's own LINKAGE items. DFHEIBLK is the EXEC
        # interface block: the translator declares every EIB field and the
        # runtime fills them, so an untouched EIBRESP2 is not an unused
        # variable in any sense a reviewer cares about -- and the 30-odd
        # fields would bury the real findings of every CICS program.
        # DFHCOMMAREA itself is passed by the translator-generated USING;
        # its *fields* are the program's own and stay assessed.
        for item in by_name.get("DFHEIBLK", []):
            _mark_subtree_used(item, group_used)
        for item in by_name.get("DFHCOMMAREA", []):
            group_used[id(item)] = True
        return via_group_ids

    @staticmethod
    def _named_ancestor_group(
        item: CobolDataItem,
        global_ids: set[int],
        own_refs: _NameMatcher,
        global_refs: _NameMatcher,
    ) -> str | None:
        """The nearest ancestor of *item* referenced by its own name."""
        node = getattr(item, "parent", None)
        while isinstance(node, CobolDataItem):
            refs = global_refs if id(node) in global_ids else own_refs
            if refs.names(node):
                return str(node.name)
            node = getattr(node, "parent", None)
        return None

    def _build_unused_report(
        self,
        declared_items: list[CobolDataItem],
        group_used: dict[int, bool],
        via_group_ids: set[int],
        by_name: dict[str, list[Any]],
        global_ids: set[int],
        own_refs: _NameMatcher,
        global_refs: _NameMatcher,
        include_copybook_variables: bool,
        copybook_item_names: set[str] | None,
    ) -> UnusedVariableReport:
        report = UnusedVariableReport()
        report.total_variables = len(declared_items)
        report.referenced_variables = sum(
            1 for item in declared_items if group_used.get(id(item))
        )
        report.via_group_lines = frozenset(
            line
            for item in declared_items
            if id(item) in via_group_ids
            and (line := int(getattr(item.location, "line", 0) or 0))
        )
        for item in declared_items:
            if group_used.get(id(item)):
                continue
            from_copybook = bool(
                copybook_item_names and item.name.upper() in copybook_item_names
            )
            if from_copybook and not include_copybook_variables:
                report.skipped_copybook_count += 1
                continue
            report.unused_items.append(
                UnusedVariableItem(
                    name=item.name,
                    level=item.level,
                    section=self._section_of(item),
                    location=item.location,
                    from_copybook=from_copybook,
                    qualified_name=qualified_data_name(item, by_name),
                    used_group=self._named_ancestor_group(
                        item, global_ids, own_refs, global_refs
                    ),
                )
            )
        return report

    def _analyze(
        self,
        ast: CobolProgram,
        *,
        include_copybook_variables: bool,
        copybook_item_names: set[str] | None,
    ) -> UnusedVariableReport:
        declared_items = collect_declared_items(ast)
        if not declared_items:
            return UnusedVariableReport()

        referenced = self._collect_referenced_names(ast)
        referenced |= self._collect_data_division_references(ast)
        # A contained program sees only the container's GLOBAL items, so its
        # references count for those alone (``get_all_statements()`` walks
        # into contained programs, and crediting every one of their
        # references here hid the container's genuinely unused items).
        # The exception is IBM OO COBOL: data declared in a FACTORY or OBJECT
        # paragraph is visible to every METHOD of that paragraph without a
        # GLOBAL clause, so there the methods' references count for all of it.
        nested_referenced = self._nested_referenced_names(ast)
        shares_all_data = getattr(ast, "unit_kind", "PROGRAM") in _OO_DATA_OWNERS
        global_ids, by_name = self._index_declared_items(
            declared_items, shares_all_data
        )

        own_refs = _NameMatcher(referenced, by_name)
        global_refs = _NameMatcher(referenced | nested_referenced, by_name)
        group_used: dict[int, bool] = {}

        def is_used(item: CobolDataItem) -> bool:
            return self._mark_item_usage(
                item, group_used, global_ids, own_refs, global_refs
            )

        for item in declared_items:
            is_used(item)

        via_group_ids = self._mark_structural_usage(
            ast, shares_all_data, own_refs, by_name, group_used
        )

        # Level-66 RENAMES: mark the spanned range (FROM through THRU,
        # including intermediate items and enclosing groups) used only when
        # the level-66 item itself is referenced.
        _propagate_renames(ast, own_refs, global_refs, global_ids, group_used)

        # REDEFINES: when the redefining item is used, its target shares
        # the same physical storage and counts as used too. Iterated to a
        # fixpoint for REDEFINES chains (A REDEFINES B REDEFINES C). The
        # target is a sibling of the redefining item (COBOL requires it to
        # be the preceding entry at the same level), which tells two
        # same-named targets in different records apart; a name with no
        # such sibling falls back to every item of that name.
        _propagate_redefines(ast, by_name, is_used, group_used)

        return self._build_unused_report(
            declared_items,
            group_used,
            via_group_ids,
            by_name,
            global_ids,
            own_refs,
            global_refs,
            include_copybook_variables,
            copybook_item_names,
        )

    # ------------------------------------------------------------------
    # PROCEDURE DIVISION reference collection
    # ------------------------------------------------------------------

    def _nested_referenced_names(self, ast: CobolProgram) -> set[str]:
        """Every name referenced by a program contained in *ast*, at any
        depth -- the references that may reach *ast*'s GLOBAL items."""
        names: set[str] = set()
        for contained in ast.contained_programs:
            names |= self._collect_referenced_names(contained)
            names |= self._call_argument_names(contained)
            names |= self._nested_referenced_names(contained)
        return names

    @staticmethod
    def _call_argument_names(ast: CobolProgram) -> set[str]:
        """Every data name handed to a ``CALL ... USING``, upper-cased.

        Every passing mode counts: BY REFERENCE hands over the storage, and
        BY CONTENT / BY VALUE both read it to make the copy.
        """
        names: set[str] = set()
        for stmt in own_statements(ast):
            if not isinstance(stmt, CallStatement):
                continue
            for parameter in stmt.using_parameters:
                if not parameter.name:
                    continue
                # The argument itself, qualifiers kept, not its subscripts.
                head = parameter.name.split()[0].split("(")[0].upper()
                names |= {
                    ref
                    for ref in _extract_identifiers(parameter.name)
                    if ref.split(QUALIFIER_SEPARATOR, 1)[0] == head
                }
        return names

    @staticmethod
    def _whole_group_references(ast: CobolProgram) -> set[str]:
        """Group references whose subordinates are consumed *by name* by the
        statement itself, so every item beneath counts as used (2026-10-08):

        * ``CALL ... USING`` arguments (:meth:`_call_argument_names`);
        * ``MOVE / ADD / SUBTRACT CORRESPONDING A TO B``: the same-named
          subordinates of both groups are the operands (IBM: "items in
          identifier-1 and identifier-2 with the same data-name");
        * ``XML GENERATE doc FROM group`` / ``JSON GENERATE doc FROM group``
          emit one element per subordinate, by name; ``XML PARSE`` /
          ``JSON PARSE doc INTO group`` store into each subordinate by name;
        * EXEC SQL host variables and null indicators (#531): DB2 reads or
          writes a host structure one column per elementary field, and a
          VARCHAR group through both 49-level parts -- removing one breaks
          the precompile or shifts the column mapping. Includes the EXEC
          SQL of the program's own DATA DIVISION (a DECLARE CURSOR in
          WORKING-STORAGE), which no PROCEDURE DIVISION walk reaches.

        ``MOVE SPACES TO group`` deliberately stays a plain group reference:
        its fields really are never individually referenced.
        """
        names = UnusedVariableAnalyzer._call_argument_names(ast)
        for stmt in own_statements(ast):
            if isinstance(stmt, XmlJsonStatement):
                for operand in (stmt.from_item, stmt.into_item):
                    names |= _extract_identifiers(operand)
        names |= UnusedVariableAnalyzer._sql_host_variable_names(ast)
        return names

    @staticmethod
    def _sql_host_variable_names(ast: CobolProgram) -> set[str]:
        """Every EXEC SQL host variable and null indicator of *ast*'s own
        PROCEDURE and DATA DIVISION statements."""
        statements: list[Any] = list(own_statements(ast))
        data_div = ast.get_division("DATA")
        if data_div is not None:
            statements += [
                node
                for node in data_div.traverse_depth_first()
                if hasattr(node, "host_variables")
            ]
        names: set[str] = set()
        for stmt in statements:
            for attr in ("host_variables", "null_indicators"):
                for value in getattr(stmt, attr, None) or []:
                    names |= _extract_identifiers(value)
        return names

    @staticmethod
    def _corresponding_pairs(ast: CobolProgram) -> list[tuple[str, str, bool]]:
        """``(source, target, require_both_elementary)`` group references of
        every ``MOVE / ADD / SUBTRACT CORRESPONDING`` statement, as raw operand
        text."""
        pairs: list[tuple[str, str, bool]] = []
        for stmt in own_statements(ast):
            if not getattr(stmt, "is_corresponding", False):
                continue
            operands = [op for op in stmt.operands if isinstance(op, str) and op]
            if len(operands) >= 2:
                pairs.append(
                    (operands[0], operands[-1], not isinstance(stmt, MoveStatement))
                )
        return pairs

    def _collect_referenced_names(self, ast: CobolProgram) -> set[str]:
        """Collect every identifier referenced anywhere in the PROCEDURE
        DIVISION: each statement's own ``.operands`` bag plus the
        statement-type-specific fields that don't reach ``.operands`` (see
        module-level ``_STR_ATTR_EXTRAS``/``_DICT_LIST_EXTRAS`` and the
        condition/expression-tree handling below).
        """
        names: set[str] = set()
        for stmt in own_statements(ast):
            names |= _operand_names(stmt)
            names |= _extra_attribute_names(stmt)
            names |= _advancing_names(stmt)
            names |= self._statement_type_names(stmt)
            names |= _expression_and_host_names(stmt)
        names |= _exec_cics_ims_names(ast)
        return names

    def _statement_type_names(self, stmt: Any) -> set[str]:
        """Names held in the fields only one statement type has."""
        if isinstance(stmt, IfStatement):
            return _walk_expression_operands(stmt.condition)
        if isinstance(stmt, PerformStatement):
            return _perform_names(stmt)
        if isinstance(stmt, EvaluateStatement):
            return self._evaluate_names(stmt)
        if isinstance(stmt, SearchStatement):
            # TODO(known limitation): SEARCH WHEN condition text is raw
            # joined text, not a structural tree -- best-effort regex
            # extraction only, not exact (same gap as EVALUATE TRUE
            # Condition-type selectors in `_selector_identifiers` below).
            names: set[str] = set()
            for search_clause in stmt.when_clauses:
                condition_text = search_clause.get("condition")
                if condition_text:
                    names |= _extract_identifiers(str(condition_text))
            return names
        return set()

    def _evaluate_names(self, stmt: EvaluateStatement) -> set[str]:
        """EVALUATE subjects and WHEN selectors.

        EVALUATE subject-1 [ALSO subject-2]...: string subjects now reach
        `.operands` too (evaluate_parser routes them through
        `add_subject()`), so the base-case operand scan already covers them
        -- the double-count here is a harmless set union. This walk must
        stay regardless: a `CobolExpression` subject goes to `add_child()`,
        never `add_operand()` (see EvaluateStatement.add_subject), so this
        is the ONLY coverage for expression-shaped subjects.
        """
        names: set[str] = set()
        for subject in stmt.subjects:
            names |= _names_from_value(subject)
        clauses = list(stmt.when_clauses)
        if stmt.default_when is not None:
            clauses.append(stmt.default_when)
        for clause in clauses:
            for selector in clause.selectors:
                names |= self._selector_identifiers(selector)
        return names

    @staticmethod
    def _selector_identifiers(selector: dict[str, Any]) -> set[str]:
        """Extract identifiers from a single EVALUATE WHEN selector dict
        (see ``WhenClause`` docstring for the selector shape vocabulary).

        ``Literal`` selectors are scanned too: ``_build_selector`` in
        evaluate_parser.py classifies a bare data-name (or level-88
        condition-name) selector as ``{"type": "Literal"}`` -- it never
        emits ``"Identifier"``, a fact constraints.py's EVALUATE handling
        also relies on -- so skipping ``Literal`` values falsely reported
        a variable referenced only as a WHEN selector unused. The
        ``Identifier`` arm is kept defensively for programmatically built
        selector dicts.

        TODO(known limitation): unlike subject/IF text (re-quoted via
        ``condition_token_text``), selector values arrive with string-
        literal quotes already stripped by the lexer (the unquoted shape
        is pinned by tests/regression/test_evaluate_space_literal_when.py
        and consumed by constraints.py), so ``_extract_identifiers``'
        quote-stripping cannot distinguish literal contents from
        identifiers here. Literal contents that coincidentally match a
        declared name mark it used -- the module's accepted over-inclusive
        direction -- and a truly-unused variable sharing its name with a
        WHEN literal's contents goes unreported.
        """
        names: set[str] = set()
        selector_type = selector.get("type")
        if selector_type in ("Identifier", "Literal"):
            names |= _extract_identifiers(selector.get("value"))
        elif selector_type == "Range":
            for key in ("start", "end"):
                names |= _extract_identifiers(selector.get(key))
        elif selector_type == "Condition":
            # TODO(known limitation): EVALUATE TRUE Condition-type
            # selectors carry only raw joined text, never a structural
            # tree (confirmed against evaluate_parser.py) -- best-effort
            # regex extraction only, not exact (same gap as SEARCH WHEN
            # condition text above), and quote-stripped like every other
            # selector value (see the docstring's TODO).
            text = selector.get("text")
            if text:
                names |= _extract_identifiers(str(text))
        return names

    # ------------------------------------------------------------------
    # DATA DIVISION-internal reference collection
    # ------------------------------------------------------------------

    def _collect_data_division_references(self, ast: CobolProgram) -> set[str]:
        """Collect references that live outside the PROCEDURE DIVISION:
        OCCURS ... DEPENDING ON variables, the REPORT SECTION clauses that name
        a data item, the data items an FD names (``RECORD VARYING ... DEPENDING
        ON``, ``LINAGE``), and the ones a ``SELECT`` names (``FILE STATUS``,
        ``RECORD KEY``, ``ALTERNATE RECORD KEY``, ``RELATIVE KEY``,
        ``PASSWORD``).  REDEFINES and level-66 RENAMES are handled separately
        in ``_analyze()`` since both propagate usage only when the aliasing
        item itself is referenced.
        """
        names: set[str] = set()
        names |= self._file_control_references(ast)

        data_div = ast.data_division
        if data_div is None:
            return names

        names |= self._report_section_references(data_div)
        for reference in screen_section_references(data_div):
            names |= _extract_identifiers(reference.get("text"))

        for section in data_div.sections:
            if not isinstance(section, CobolSection):
                continue
            if (section.section_name or "").upper() not in _DATA_SECTION_NAMES:
                continue

            for item in section.data_items:
                names |= self._fd_clause_references(item)
                for descendant in [item, *item.get_all_children()]:
                    occurs = descendant.occurs_clause
                    if occurs and occurs.depending_on:
                        names |= _extract_identifiers(occurs.depending_on)

        return names

    @staticmethod
    def _file_control_references(ast: CobolProgram) -> set[str]:
        """Data names the FILE-CONTROL paragraph's SELECT clauses read or
        write at run time.

        The runtime stores into a ``FILE STATUS`` item after every I/O
        operation and reads the ``RECORD KEY`` / ``ALTERNATE RECORD KEY`` /
        ``RELATIVE KEY`` / ``PASSWORD`` items to position the file (and the
        ``ASSIGN USING`` item to name it, and the ``PADDING CHARACTER``
        item on every WRITE, #556), whether
        or not the PROCEDURE DIVISION ever names them -- a program that
        only tests its status through a level-88 on the same item, or never
        tests it at all, still uses it. Scanning only the PROCEDURE
        DIVISION reported every one of them unused.
        """
        names: set[str] = set()
        env_div = ast.get_division("ENVIRONMENT")
        if env_div is None:
            return names
        for node in env_div.find_all_by_type("Statement"):
            if not isinstance(node, SelectStatement):
                continue
            for value in (
                node.file_status,
                node.file_status_vsam,
                node.record_key,
                node.record_key_source,
                node.relative_key,
                node.password,
                node.assign_using,
                node.padding_character,
            ):
                names |= _extract_identifiers(value)
            for alt in node.alternate_keys:
                names |= _extract_identifiers(alt.get("key"))
                names |= _extract_identifiers(alt.get("password"))
        return names

    @staticmethod
    def _fd_clause_references(item: Any) -> set[str]:
        """Data names an FD/SD's own clauses depend on, from the
        ``fd_clauses`` metadata the DATA DIVISION parser leaves on the
        01-level record: ``RECORD VARYING ... DEPENDING ON`` (the runtime
        reads/sets the length item on every WRITE/READ) and ``LINAGE``
        (its LINES / FOOTING / TOP / BOTTOM operands may be data names)."""
        names: set[str] = set()
        get_metadata = getattr(item, "get_metadata", None)
        clauses = get_metadata("fd_clauses") if get_metadata else None
        if not isinstance(clauses, dict):
            return names
        record = clauses.get("record")
        if isinstance(record, dict):
            names |= _extract_identifiers(record.get("depending_on"))
        linage = clauses.get("linage")
        if linage:
            names |= _extract_identifiers(str(linage))
        return names

    @staticmethod
    def _report_section_references(data_div: Any) -> set[str]:
        """Data names a REPORT SECTION reads, from its report-group clauses.

        A Report Writer program never mentions these fields in its PROCEDURE
        DIVISION at all -- ``INITIATE``/``GENERATE``/``TERMINATE`` drive the
        report, and the report groups themselves say which data items to
        print, total and break on.  Scanning only the PROCEDURE DIVISION
        therefore reported every one of them unused, which is every field of
        every Report Writer program.

        The clauses that name a data item, per ``data_report_description.py``
        and ``data_clauses.py``, which park them on the item's metadata:
        ``SOURCE`` (print this field), ``SUM`` (total these fields), and the
        RD's own ``CONTROL``/``CONTROLS`` (break on this field).
        """
        names: set[str] = set()
        for _node, values in UnusedVariableAnalyzer.report_entry_operands(data_div):
            for value in values:
                names |= _extract_identifiers(value)
        return names

    @staticmethod
    def report_entry_operands(data_div: Any) -> list[tuple[Any, list[str]]]:
        """Each REPORT SECTION entry (RD or report-group item) with the raw
        ``SOURCE`` / ``SUM`` / ``CONTROL(S)`` operand texts it carries, in
        source order; entries carrying none are left out. Shared with
        ``XrefAnalyzer``, which records each operand at its entry (#571).

        The RD is no node of its own: the parser copies its clauses onto
        every 01 report group it owns, so its ``CONTROL(S)`` operands are
        taken once per report, from the first of those groups.
        """
        found: list[tuple[Any, list[str]]] = []
        rd_seen: set[str] = set()
        for section in data_div.sections:
            if not isinstance(section, CobolSection):
                continue
            if (section.section_name or "").upper() != "REPORT":
                continue
            for item in section.data_items:
                for node in [item, *item.get_all_children()]:
                    metadata = getattr(node, "metadata", None) or {}
                    values: list[str] = []
                    clauses = metadata.get("report_clauses") or {}
                    if clauses.get("source"):
                        values.append(clauses["source"])
                    for entry in clauses.get("sum") or []:
                        values.extend(
                            operand
                            for operand in (entry or {}).get("operands") or []
                            if operand
                        )
                    rd_clauses = metadata.get("rd_clauses") or {}
                    report = str(metadata.get("rd_report_name") or id(rd_clauses))
                    if rd_clauses and report not in rd_seen:
                        rd_seen.add(report)
                        values.extend(
                            control
                            for control in rd_clauses.get("controls") or []
                            # ``CONTROLS ARE FINAL x``: FINAL is the report-
                            # level break, not a data name.
                            if control and str(control).upper() != "FINAL"
                        )
                    if values:
                        found.append((node, values))
        return found

    @staticmethod
    def _section_of(item: CobolDataItem) -> str:
        """Walk up an item's parents to find its owning DATA DIVISION
        section name.
        """
        node = item.parent
        while node is not None:
            if isinstance(node, CobolSection):
                return node.section_name or "UNKNOWN"
            node = node.parent
        return "UNKNOWN"


def _operand_names(stmt: Any) -> set[str]:
    """Names in a statement's ``.operands`` bag, minus the procedures it names."""
    names: set[str] = set()
    procedures = _procedure_operands(stmt)
    for operand in stmt.operands:
        if isinstance(operand, str) and operand.strip().upper() in procedures:
            # ``PERFORM INIT`` names paragraph INIT, never a data
            # item of that name (#487).
            continue
        names |= _extract_identifiers(operand)
    return names


def _extra_attribute_names(stmt: Any) -> set[str]:
    """Names in the per-type fields listed in the ``_*_EXTRAS`` tables.

    Walked by MRO, not exact type, so a (currently hypothetical)
    subclass of a keyed statement type still gets its extras
    collected instead of silently losing coverage.
    """
    names: set[str] = set()
    for klass in type(stmt).__mro__:
        for attr in _STR_ATTR_EXTRAS.get(klass, ()):
            names |= _extract_identifiers(getattr(stmt, attr, None))
        for attr in _STR_LIST_EXTRAS.get(klass, ()):
            for value in getattr(stmt, attr, None) or []:
                names |= _extract_identifiers(value)
        for attr, keys in _DICT_LIST_EXTRAS.get(klass, ()):
            for entry in getattr(stmt, attr, None) or []:
                for key in keys:
                    names |= _extract_identifiers(entry.get(key))
    return names


def _advancing_names(stmt: Any) -> set[str]:
    """``WRITE REC AFTER ADVANCING WS-N LINES``: the line count is
    read on every WRITE and lives in ``advancing_clause`` only
    (a str for an identifier, an int for a literal count).
    """
    advancing = getattr(stmt, "advancing_clause", None)
    if isinstance(advancing, dict):
        value = advancing.get("value")
        if isinstance(value, str):
            return _extract_identifiers(value)
    return set()


def _perform_names(stmt: PerformStatement) -> set[str]:
    """PERFORM's UNTIL conditions, TIMES count and VARYING/AFTER fields."""
    names = _walk_expression_operands(stmt.until_condition)
    # ``PERFORM P WS-N TIMES``: the count is an identifier held
    # in ``times_count`` only (an int for a literal count).
    if isinstance(stmt.times_count, str):
        names |= _extract_identifiers(stmt.times_count)
    if stmt.varying_clause:
        for key in ("variable", "from_value", "by_value"):
            names |= _extract_identifiers(stmt.varying_clause.get(key))
    for after in stmt.after_clauses:
        names |= _walk_expression_operands(after.get("until_condition"))
        for key in ("variable", "from_value", "by_value"):
            names |= _extract_identifiers(after.get(key))
    return names


def _expression_and_host_names(stmt: Any) -> set[str]:
    """Names in an expression tree, and EXEC SQL host variables/indicators."""
    names: set[str] = set()
    expression_tree = getattr(stmt, "expression_tree", None)
    if expression_tree is not None:
        names |= _walk_expression_operands(expression_tree)
    for attr in ("host_variables", "null_indicators"):
        for v in getattr(stmt, attr, None) or []:
            names |= _extract_identifiers(v)
    return names


def _exec_cics_ims_names(ast: CobolProgram) -> set[str]:
    """Names in EXEC CICS options and EXEC IMS/DLI arguments.

    EXEC CICS (`ExecCicsStatement.options`: option keyword ->
    parenthesized argument text, e.g. INTO(WS-BUFFER)) and EXEC
    IMS/DLI (`ExecImsStatement.arguments`: a positional list, e.g.
    ["PCB(1)", "SEGMENT(EMPLOYEE)"]) carry their operands as raw
    joined text rather than a structural tree, the same shape as EXEC
    SQL's host_variables, so the operand loop cannot decompose
    them and they are swept here by duck typing (importing the classes
    would add an analysis -> parsers layering dependency for no real
    type-safety benefit, since these fields are untyped raw text
    either way). Previously a field referenced only inside one of
    these was falsely reported unused.

    This sweep once existed because neither class extended
    CobolStatement, so neither reached ``get_all_statements()`` at all.
    Both do now (see ibm_exec_statements.py, whose docstring records
    why that changed), so the statement loop already visits them and this
    pass is a harmless set union rather than the only coverage. Do not
    read it as evidence that these nodes are still invisible to
    ``get_all_statements()`` -- a new analyzer does not need to
    reproduce this workaround.
    One shared traversal for both node types (find_all_by_type would
    walk the whole AST once per type -- two extra full walks on every
    analysis run, for nodes most programs don't contain at all).
    """
    names: set[str] = set()
    inner = {
        id(node)
        for contained in ast.contained_programs
        for node in contained.traverse_depth_first()
    }
    for node in ast.traverse_depth_first():
        if id(node) in inner:
            continue
        type_name = type(node).__name__
        if type_name == "ExecCicsStatement":
            for v in cics_identifier_options(node).values():
                names |= _extract_identifiers(v)
        elif type_name == "ExecImsStatement":
            for v in getattr(node, "arguments", None) or []:
                names |= _extract_identifiers(v)
    return names
