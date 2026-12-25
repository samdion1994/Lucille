"""Which boundary sites run on every pass through a test case's entry
paragraph, so that a fixture bundle's per-site `call_count` for them can
be trusted as written (issue #160).

A site qualifies only when nothing between the entry and the site decides
whether it runs: the site sits at the top level of its paragraph (or in an
inline PERFORM body there), and the paragraph is reached from the entry
through a chain of top-level PERFORMs alone, each paragraph on it entered
by nothing but such PERFORMs -- no PERFORM inside an IF/EVALUATE/AT
END, no GO TO, no SORT/MERGE or XML PARSE procedure, no fall-through
from a GO TO target. A site behind `IF SQLCODE NOT = 0` (LOANPMT's ROLLBACK), or
in a paragraph PERFORMed only from inside `IF RECORD-OK` (DEPTMQP's
MQPUT), does not.

A site also has to run exactly ONCE per pass (issue #290): the bundle
gives every site `call_count` 1 however often it really runs. So a looping
PERFORM (UNTIL / VARYING / TIMES) is not a straight edge -- its target, and
everything an inline loop's body holds, is out of scope -- and neither is a
paragraph PERFORMed by more than one straight statement (`PERFORM CALL-B`
twice in a row). READ/RETURN are the exception: their counts come from the
bundle's row data (`analysis.loops` models how many times a read loop runs),
so a caller checking them asks for `loops_exact=True`, the older scope that
treats looping PERFORMs as straight edges.

A site after a statement that may end the run -- one holding a STOP RUN /
GOBACK / EXIT PROGRAM / CICS RETURN in an IF/EVALUATE/AT END body, or a
conditional or looping PERFORM of code that holds one -- is out of scope
too: the scenarios that take that branch (`gen-fixtures`' error-status
family is built to) never reach it. So is one after a branch holding a GO
TO (`READ F AT END GO TO P-END`): the empty-input scenario jumps past it. A GO TO the splicer turns into EXIT
PARAGRAPH is still not modeled: the statements after it are treated as
running. In a program with USE AFTER EXCEPTION procedures nothing is in
scope: a mocked exception outcome runs one, which may change what runs
next.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from lucille.cobol.ast import (
    ExitStatement,
    GobackStatement,
    GoStatement,
    PerformStatement,
    StopStatement,
)
from lucille.mock.analysis.mock_surface import (
    _all_paragraphs,
    _nested_statement_lists,
    is_cics_terminator,
)


def _unconditional(statements: list[Any], loops_exact: bool = True) -> Any:
    """Statements in `statements` that run whenever the list does: the
    list itself and, recursively, every inline PERFORM body in it -- only
    the non-looping ones unless `loops_exact`."""
    for statement in statements:
        yield statement
        if isinstance(statement, PerformStatement) and (
            loops_exact or not _is_loop(statement)
        ):
            yield from _unconditional(statement.inline_statements or [], loops_exact)


def _is_loop(statement: PerformStatement) -> bool:
    return getattr(statement, "perform_type", "SIMPLE") != "SIMPLE"


def _conditional_performs(statements: list[Any]) -> Any:
    """Every PERFORM nested under something other than an inline PERFORM
    (an IF/EVALUATE branch, an AT END / INVALID KEY body, ...), less the ones in a branch that
    ends the run (`IF NOT MQ-CONNECTED PERFORM 3000-FINALIZE STOP RUN`):
    a paragraph reached that way and also on the straight path still runs
    once either way -- the branch stops the program before the straight
    path gets to it. (Like an early GOBACK, what the stop skips is not
    modeled.)"""
    for statement in _unconditional(statements):
        if isinstance(statement, PerformStatement):
            continue
        for nested in _nested_statement_lists(statement):
            yield from _branch_performs(nested)


def _branch_performs(statements: list[Any]) -> Any:
    ends_run = any(_stops_run(statement) for statement in statements)
    for statement in statements:
        if isinstance(statement, PerformStatement) and statement.target_paragraph:
            if not ends_run:
                yield statement
        for nested in _nested_statement_lists(statement):
            yield from _branch_performs(nested)


def _stops_run(statement: Any) -> bool:
    if isinstance(statement, GobackStatement):
        return True
    if isinstance(statement, ExitStatement) and statement.exit_type == "PROGRAM":
        return True
    if is_cics_terminator(statement):
        return True
    return isinstance(statement, StopStatement) and statement.stop_type == "RUN"


def _walk(statements: list[Any]) -> Any:
    for statement in statements:
        yield statement
        for nested in _nested_statement_lists(statement):
            yield from _walk(nested)


@dataclass
class _Layout:
    """Where each paragraph and section of a PROCEDURE DIVISION is."""

    ordered: list[Any] | None
    by_name: dict[str, Any]
    section_members: dict[str, list[str]]
    #: What one `PERFORM <section>` runs: its first paragraph and the ones
    #: reached from it by fall-through, not a member after an EXIT SECTION
    #: / GOBACK / GO TO that ends the range.
    section_ranges: dict[str, list[str]]

    def members(self, target: str | None, thru: str | None) -> list[str] | None:
        """Paragraph names one PERFORM of `target` [THRU `thru`] executes
        directly, or None when the range can't be resolved."""
        from lucille.mock.analysis.refusal._reachability import _expand_thru_range

        if not target:
            return None
        if thru:
            names, problem = _expand_thru_range(self.ordered, target, thru, "")
            return None if problem is not None else names
        if target in self.section_ranges:
            return list(self.section_ranges[target])
        return [target] if target in self.by_name else None


def _layout(procedure: Any) -> _Layout:
    from lucille.mock.analysis.refusal._reachability import (
        _section_range,
        _source_ordered_paragraphs,
    )

    by_name: dict[str, Any] = {}
    for para in _all_paragraphs(procedure):
        by_name.setdefault(para.paragraph_name, para)
    sections = getattr(procedure, "_sections", {})
    return _Layout(
        ordered=_source_ordered_paragraphs(procedure),
        by_name=by_name,
        section_members={
            name: [p.paragraph_name for p in section.paragraphs]
            for name, section in sections.items()
            if name
        },
        section_ranges={
            name: [p.paragraph_name for p in _section_range(section)]
            for name, section in sections.items()
            if name
        },
    )


@dataclass
class _Edges:
    """Edges out of every reachable paragraph: the top-level PERFORMs
    (`straight`), and every other way it hands control to a paragraph."""

    straight: dict[str, list[str]] = field(default_factory=dict)
    other: dict[str, set[str]] = field(default_factory=dict)
    go_to: set[str] = field(default_factory=set)
    range_ends: set[str] = field(default_factory=set)


def exact_count_scope(
    program: Any,
    entry: str,
    reachable: set[str],
    neutralized_goto: frozenset[str] = frozenset(),
    loops_exact: bool = False,
    thru: str | None = None,
) -> tuple[set[str], set[int]] | None:
    """(paragraph/section names, ids of statements) whose boundary sites
    run on every `PERFORM entry [THRU thru]` (each paragraph of the range
    runs once, falling into the next) -- see the module docstring -- or None
    when the program's paragraphs can't be laid out (the caller then keeps
    its older, coarser check)."""
    procedure = program.get_division("PROCEDURE") if program is not None else None
    if procedure is None:
        return None
    from lucille.mock.analysis.declaratives import use_procedures

    if use_procedures(program) is not None:
        # A mocked file statement with an exception outcome runs a USE
        # procedure, which may end a loop or change what runs next (NIST
        # SQ122A): no count is exact.
        return set(), set()
    layout = _layout(procedure)
    edges = _collect_edges(layout, reachable, neutralized_goto, loops_exact)
    if edges is None:
        return None
    start = _start_range(layout, entry, thru)
    tainted = _tainted_paragraphs(
        program, layout, edges, start, neutralized_goto, loops_exact
    )
    exact = _exact_paragraphs(start, edges.straight, tainted)
    statement_ids = {
        id(statement)
        for name in exact
        if name in layout.by_name
        for statement in _unconditional(layout.by_name[name].statements, loops_exact)
    }
    before_stop = _before_first_conditional_stop(
        start, exact, layout.by_name, layout.members, loops_exact
    )
    return exact, statement_ids & before_stop


def _start_range(layout: _Layout, entry: str, thru: str | None) -> list[str]:
    """What the case's `PERFORM entry [THRU thru]` runs straight through:
    the whole range when the program falls from one paragraph into the next
    and nothing in it PERFORMs or jumps into the range (each paragraph then
    runs once), else the entry alone, as before."""
    alone = layout.members(entry, None) or []
    ranged = layout.members(entry, thru) if thru else None
    if not ranged or len(ranged) <= len(alone):
        return alone
    inside = set(ranged)
    run: list[str] = []
    for name in ranged:
        paragraph = layout.by_name.get(name)
        if paragraph is None or _enters_range(paragraph.statements, inside):
            return alone
        run.append(name)
        if any(_stops_run(st) for st in _unconditional(paragraph.statements)):
            break  # the run ends here: nothing after it falls in
    return run


def _enters_range(statements: list[Any], inside: set[str]) -> bool:
    """A GO TO anywhere, a PERFORM of a paragraph in `inside`, or an EXIT
    PARAGRAPH / SECTION (what follows it in the paragraph may not run)."""
    for statement in _walk(statements):
        if isinstance(statement, GoStatement):
            return True
        if isinstance(statement, ExitStatement) and statement.exit_type in (
            "PARAGRAPH",
            "SECTION",
        ):
            return True
        if isinstance(statement, PerformStatement) and (
            statement.target_paragraph in inside or statement.thru_paragraph in inside
        ):
            return True
    return False


def _collect_edges(
    layout: _Layout,
    reachable: set[str],
    neutralized_goto: frozenset[str],
    loops_exact: bool,
) -> _Edges | None:
    """The edges out of every reachable paragraph, or None when a straight
    PERFORM's range can't be resolved."""
    edges = _Edges()
    for name in reachable:
        paragraph = layout.by_name.get(name)
        if paragraph is None:
            continue
        straight = _straight_performs(paragraph, layout, loops_exact)
        if straight is None:
            return None
        targets, others = straight
        if not loops_exact:
            others |= _loop_body_performs(paragraph, layout)
        others |= _jump_edges(paragraph, neutralized_goto, edges)
        others |= _procedure_handoffs(paragraph, layout)
        edges.straight[name] = targets
        edges.other[name] = others
    return edges


def _straight_performs(
    paragraph: Any, layout: _Layout, loops_exact: bool
) -> tuple[list[str], set[str]] | None:
    """(straight targets, looped targets) of the paragraph's unconditional
    out-of-line PERFORMs, or None when one's range can't be resolved."""
    targets: list[str] = []
    others: set[str] = set()
    for statement in _unconditional(paragraph.statements, loops_exact):
        if isinstance(statement, PerformStatement) and statement.target_paragraph:
            names = layout.members(statement.target_paragraph, statement.thru_paragraph)
            if names is None:
                return None
            if loops_exact or not _is_loop(statement):
                targets.extend(names)
            else:
                others.update(names)
    return targets, others


def _loop_body_performs(paragraph: Any, layout: _Layout) -> set[str]:
    """A PERFORM nested in an inline loop's body runs once per pass
    of the loop: whatever it reaches is not exact either."""
    others: set[str] = set()
    for statement in _unconditional(paragraph.statements):
        if not (isinstance(statement, PerformStatement) and _is_loop(statement)):
            continue
        for inner in _walk(statement.inline_statements or []):
            if isinstance(inner, PerformStatement) and inner.target_paragraph:
                names = layout.members(inner.target_paragraph, inner.thru_paragraph)
                others.update(names or [inner.target_paragraph])
    return others


def _jump_edges(
    paragraph: Any, neutralized_goto: frozenset[str], edges: _Edges
) -> set[str]:
    """GO TO targets (also recorded in `edges.go_to`); records the ends of
    PERFORM ... THRU ranges in `edges.range_ends`."""
    from lucille.mock.analysis.refusal._reachability import _go_statement_target

    others: set[str] = set()
    for statement in _walk(paragraph.statements):
        if isinstance(statement, PerformStatement) and statement.thru_paragraph:
            edges.range_ends.add(statement.thru_paragraph)
        elif isinstance(statement, GoStatement):
            found = _go_targets(statement, neutralized_goto, _go_statement_target)
            edges.go_to |= found
            others |= found
    return others


def _procedure_handoffs(paragraph: Any, layout: _Layout) -> set[str]:
    """Conditional PERFORM targets, SORT/MERGE procedures and XML PARSE
    processing procedures."""
    from lucille.mock.analysis.refusal._reachability import (
        _find_sort_merge_statements,
        _find_xml_parse_statements,
    )

    others: set[str] = set()
    for statement in _conditional_performs(paragraph.statements):
        names = layout.members(statement.target_paragraph, statement.thru_paragraph)
        others.update(names or [statement.target_paragraph])
    for statement in _find_sort_merge_statements(paragraph.statements):
        for attr in ("input_procedure", "output_procedure"):
            if getattr(statement, attr, None):
                others.add(getattr(statement, attr))
    for statement in _find_xml_parse_statements(paragraph.statements):
        if getattr(statement, "processing_procedure", None):
            others.add(statement.processing_procedure)
    return others


def _tainted_paragraphs(
    program: Any,
    layout: _Layout,
    edges: _Edges,
    start: list[str],
    neutralized_goto: frozenset[str],
    loops_exact: bool,
) -> set[str]:
    """Paragraphs that may run a different number of times than the entry.

    Whatever a non-straight edge reaches may run a different number of
    times. A GO TO target also falls through into the paragraphs after
    it -- unless it is the end of a PERFORM ... THRU range (the `GO TO
    nnnn-EXIT` idiom), where the range's own return stops it.
    """
    from lucille.mock.analysis.refusal._reachability import _reachable_paragraphs

    stack = [target for targets in edges.other.values() for target in targets]
    if not loops_exact:
        stack.extend(_reached_twice(start, edges.straight))
    for target in edges.go_to - edges.range_ends:
        reached, _ = _reachable_paragraphs(
            program, target, neutralized_goto=neutralized_goto
        )
        stack.extend(reached)
    tainted: set[str] = set()
    while stack:
        name = stack.pop()
        if name in tainted:
            continue
        tainted.add(name)
        stack.extend(layout.section_members.get(name, []))
        stack.extend(edges.straight.get(name, []))
        stack.extend(edges.other.get(name, set()))
    return tainted


def _reached_twice(start: list[str], straight: dict[str, list[str]]) -> list[str]:
    """Reached by two straight PERFORMs, a paragraph runs twice a pass --
    and so does one the entry's own section range falls into that a
    straight PERFORM also names."""
    twice: list[str] = []
    seen: set[str] = set()
    for targets in [start, *straight.values()]:
        for target in targets:
            if target in seen:
                twice.append(target)
            seen.add(target)
    return twice


def _exact_paragraphs(
    start: list[str], straight: dict[str, list[str]], tainted: set[str]
) -> set[str]:
    """Paragraphs reached from the entry by straight edges alone."""
    exact: set[str] = set()
    stack = [name for name in start if name not in tainted]
    while stack:
        name = stack.pop()
        if name in exact:
            continue
        exact.add(name)
        stack.extend(t for t in straight.get(name, []) if t not in tainted)
    return exact


class _ConditionalStopWalker:
    """Walk straight-path statements up to the first one that may end the run."""

    def __init__(
        self,
        exact: set[str],
        by_name: dict[str, Any],
        members: Any,
        loops_exact: bool,
    ) -> None:
        self.exact = exact
        self.by_name = by_name
        self.members = members
        self.loops_exact = loops_exact
        self.stops_cache: dict[str, bool] = {}
        self.kept: set[int] = set()
        # None until the first statement that may end the run; then the
        # paragraphs whose statements still count (see may_stop).
        self.rescue: set[str] | None = None

    def _perform_targets(self, statement: PerformStatement) -> list[str]:
        names: list[str] | None = self.members(
            statement.target_paragraph, statement.thru_paragraph
        )
        if names:
            return names
        return [statement.target_paragraph] if statement.target_paragraph else []

    def may_stop_in(self, name: str, visiting: frozenset[str]) -> bool:
        """Whether running `name` can reach a terminator at all."""
        if name in self.stops_cache:
            return self.stops_cache[name]
        paragraph = self.by_name.get(name)
        if paragraph is None or name in visiting:
            return False
        found = False
        for statement in _walk(paragraph.statements):
            if _stops_run(statement):
                found = True
            elif isinstance(statement, PerformStatement) and statement.target_paragraph:
                found = any(
                    self.may_stop_in(t, visiting | {name})
                    for t in self._perform_targets(statement)
                )
            if found:
                break
        self.stops_cache[name] = found
        return found

    def _rescued_before_stop(self, nested: list[Any], top_stop: int) -> set[str]:
        return {
            t
            for inner in nested[:top_stop]
            if isinstance(inner, PerformStatement)
            and inner.target_paragraph
            and not inner.inline_statements
            and not _is_loop(inner)
            for t in self.members(inner.target_paragraph, inner.thru_paragraph) or []
        }

    def _has_nested_stop(self, nested: list[Any]) -> bool:
        for inner in _walk(nested):
            # A GO TO in a branch (`READ ... AT END GO TO P-END`) skips
            # the rest of the straight path just as a STOP RUN does
            # (NIST RW301M's empty input never reached its OPEN).
            if _stops_run(inner) or isinstance(inner, GoStatement):
                return True
            if (
                isinstance(inner, PerformStatement)
                and inner.target_paragraph
                and any(
                    self.may_stop_in(t, frozenset())
                    for t in self._perform_targets(inner)
                )
            ):
                return True
        return False

    def may_stop(self, statement: Any, straight_targets: list[str]) -> set[str] | None:
        """None when `statement` cannot end the run other than through a
        straight PERFORM (walked in place instead). Otherwise the
        paragraphs every stopping branch PERFORMs at its top level before
        its own terminator: they run once on either path (DEPTMQP's `IF NOT
        MQ-CONNECTED PERFORM 3000-FINALIZE STOP RUN`), so their counts
        stay exact."""
        stops = False
        rescued: set[str] | None = None
        for nested in _nested_statement_lists(statement):
            top_stop = next(
                (k for k, inner in enumerate(nested) if _stops_run(inner)), None
            )
            if top_stop is not None:
                stops = True
                ran = self._rescued_before_stop(nested, top_stop)
                rescued = ran if rescued is None else rescued & ran
                nested = nested[:top_stop]
            if self._has_nested_stop(nested):
                return set()
        if (
            isinstance(statement, PerformStatement)
            and statement.target_paragraph
            and not straight_targets
            and any(
                self.may_stop_in(t, frozenset())
                for t in self._perform_targets(statement)
            )
        ):
            return set()
        return (rescued or set()) if stops else None

    def _straight_targets(self, statement: Any) -> list[str]:
        if not (
            isinstance(statement, PerformStatement)
            and statement.target_paragraph
            and not statement.inline_statements
            and (self.loops_exact or not _is_loop(statement))
        ):
            return []
        return [
            t
            for t in self.members(statement.target_paragraph, statement.thru_paragraph)
            or []
            if t in self.exact
        ]

    def visit(self, name: str, path: frozenset[str]) -> None:
        paragraph = self.by_name.get(name)
        if paragraph is None or name in path:
            return
        for statement in _unconditional(paragraph.statements, self.loops_exact):
            if self.rescue is None or name in self.rescue:
                self.kept.add(id(statement))
            straight_targets = self._straight_targets(statement)
            if self.rescue is None:
                rescued = self.may_stop(statement, straight_targets)
                if rescued is not None:
                    self.rescue = rescued
            for target in straight_targets:
                self.visit(target, path | {name})


def _before_first_conditional_stop(
    start: list[str],
    exact: set[str],
    by_name: dict[str, Any],
    members: Any,
    loops_exact: bool,
) -> set[int]:
    """Ids of the straight-path statements that run before the first one
    that may end the run on some pass (see the module docstring), in
    execution order: the entry's statements, each straight PERFORM's
    target expanded in place."""
    walker = _ConditionalStopWalker(exact, by_name, members, loops_exact)
    for name in start:
        if name in exact:
            walker.visit(name, frozenset())
    return walker.kept


def _go_targets(statement: Any, neutralized_goto: Any, single_target: Any) -> set[str]:
    target = single_target(statement)
    if target is not None and target in neutralized_goto:
        return set()
    targets = list(statement.target_paragraphs or [])
    if not targets and statement.target_paragraph:
        targets = [statement.target_paragraph]
    return set(targets)
