"""Whether a read loop's stop (GOBACK / STOP RUN / EXIT PROGRAM / CICS
RETURN) can be taken by the rows `generate --with-data` feeds it.

`analysis.loops.LoopGuard.stops` demotes a loop's exact READ count to "count
not exact" when one pass of the loop can end the run. That is right when the
stop depends on the rows (PDBRP16A: `IF IN-V9 ... GOBACK`), but the usual
batch loop also PERFORMs an abend paragraph guarded by a condition no
generated row meets (a file status, a WORKING-STORAGE counter limit), and
that loop's count is still exact (bug hunt 2026-11-14 02:00).

A stop counts as row-driven when some path from the loop to it is

* unconditional (it runs on the first pass), or
* guarded by a condition that reads a field a READ fills: a FILE SECTION
  record or anything under it, a READ ... INTO target, or a field a MOVE /
  COMPUTE / ... fills from one of those (a fixpoint over the whole
  program), or
* guarded by a condition that reads a field the loop itself changes (its
  body, or a paragraph it reaches): a counter the loop ADDs to, a switch it
  SETs. How many rows are fed decides when such a guard turns true, so
  `IF WS-CNT > 3 ... STOP RUN` ends a ten-row run on the fourth row (bug
  hunt 2026-11-15 00:00), or
* inside a clause body other than READ / RETURN AT END (NOT AT END runs on
  every row; INVALID KEY, ON SIZE ERROR, ... are counted as row-driven to
  stay on the safe side).

A store into one of the loop's own UNTIL words (`MOVE 'Y' TO WS-STOP`
under `PERFORM ... UNTIL END-OF-FILE OR WS-STOP = 'Y'`) is treated as a
stop by the same rules: the loop ends there, so on a row-driven path the
rows fed are not the read count either (DOSTIP0A, 2026-11-16).

A stop under AT END runs on the end-of-file read, after the count it would
otherwise cut short, so it is never row-driven. Anything the walk cannot
follow (an unresolved target, a paragraph the reachability walk reaches but
this walk does not) counts as row-driven: the answer only ever moves from
"count not exact" to an exact count when every path is understood.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Any

from lucille.cobol.ast import (
    WHEN_ARM_ATTRS,
    ClauseAttr,
    ConditionNameItem,
    EvaluateStatement,
    GoStatement,
    IfStatement,
    PerformStatement,
    iter_clause_bodies,
)
from lucille.mock.analysis._program_walk import (
    _all_paragraphs,
    _branch_condition_words,
    _nested_statement_lists,
)

_WORD_RE = re.compile(r"[A-Za-z][A-Za-z0-9-]*")

#: Statements that write no data item of the program's own (a READ's
#: record is row data already; its INTO target is read separately).
_NO_WRITE = frozenset(
    {
        "CLOSE",
        "CONTINUE",
        "DELETE",
        "DISPLAY",
        "EVALUATE",
        "EXIT",
        "GO",
        "GOBACK",
        "IF",
        "OPEN",
        "PERFORM",
        "READ",
        "RELEASE",
        "RETURN",
        "REWRITE",
        "START",
        "STOP",
        "WRITE",
    }
)
#: Attributes naming a statement's receiving items.
_WRITE_ATTRS = ("targets", "target", "givings", "giving", "into_target", "remainder")
_LITERAL_RE = re.compile(r"\"[^\"]*\"|'[^']*'")

# Path classes, in order of precedence when a path picks up another guard.
_UNGUARDED = 0  # no condition yet: runs on every pass
_CLEAN = 1  # only conditions on data the rows never fill
_DIRTY = 2  # a condition on row data, or a row-driven clause body
_EOF = 3  # under AT END: runs only on the end-of-file read
_ROW_DRIVEN = frozenset({_UNGUARDED, _DIRTY})


def _words(text: object) -> set[str]:
    return {w.upper() for w in _WORD_RE.findall(_LITERAL_RE.sub(" ", str(text or "")))}


def _combine(state: int, guard: int) -> int:
    return max(state, guard)


def _data_items(program: Any) -> Iterable[Any]:
    data = program.get_division("DATA")
    if data is None:
        return []
    stack = list(getattr(data, "sections", None) or data.children)
    items = []
    while stack:
        node = stack.pop()
        if getattr(node, "name", None):
            items.append(node)
        stack.extend(getattr(node, "children", None) or [])
    return items


def _statement_words(statement: Any) -> set[str]:
    words: set[str] = set()
    for attr in ("operands", "source", "targets", "expression", "into_target"):
        value = getattr(statement, attr, None)
        if isinstance(value, list | tuple):
            for entry in value:
                words |= _words(entry)
        elif value is not None:
            words |= _words(value)
    return words


def _build_field_hierarchy(
    program: Any,
) -> tuple[dict[str, set[str]], dict[str, set[str]], set[str]]:
    children: dict[str, set[str]] = {}
    parents: dict[str, set[str]] = {}
    tainted: set[str] = set()
    for item in _data_items(program):
        name = str(item.name).upper()
        metadata = getattr(item, "_metadata", None) or {}
        if metadata.get("fd_file_name"):
            tainted.add(name)
        for child in getattr(item, "children", None) or []:
            child_name = getattr(child, "name", None)
            if child_name:
                children.setdefault(name, set()).add(str(child_name).upper())
                parents.setdefault(str(child_name).upper(), set()).add(name)
    return children, parents, tainted


def _close_related_fields(
    names: set[str],
    children: dict[str, set[str]],
    parents: dict[str, set[str]],
) -> set[str]:
    out = set(names)
    stack = list(names)
    while stack:
        name = stack.pop()
        for related in children.get(name, set()) | parents.get(name, set()):
            if related not in out:
                out.add(related)
                stack.append(related)
    return out


def row_fields(program: Any, procedure: Any) -> set[str]:
    """Uppercased names of the fields whose value can come from a READ's
    row (see the module docstring). A superset is safe."""
    children, parents, tainted = _build_field_hierarchy(program)
    statements = [
        statement
        for paragraph in _all_paragraphs(procedure)
        for statement in _walk(paragraph.statements)
    ]
    for statement in statements:
        into = getattr(statement, "into_target", None)
        if into:
            tainted |= _words(into)
    tainted = _close_related_fields(tainted, children, parents)
    changed = True
    while changed:
        changed = False
        for statement in statements:
            if isinstance(
                statement, IfStatement | EvaluateStatement | PerformStatement
            ):
                continue
            words = _statement_words(statement)
            if words & tainted and not words <= tainted:
                tainted = _close_related_fields(tainted | words, children, parents)
                changed = True
    return tainted


def _attr_written_words(statement: Any) -> set[str]:
    words: set[str] = set()
    for attr in _WRITE_ATTRS:
        value = getattr(statement, attr, None)
        if isinstance(value, list | tuple):
            for entry in value:
                words |= _words(entry)
        elif value:
            words |= _words(value)
    return words


def _clause_written_words(statement: Any) -> set[str]:
    words: set[str] = set()
    for entry in getattr(statement, "into_targets", None) or []:
        if isinstance(entry, dict):
            for key in ("target", "delimiter_var", "count_var"):
                words |= _words(entry.get(key))
    for clause in getattr(statement, "tallying_clauses", None) or []:
        if isinstance(clause, dict):
            words |= _words(clause.get("counter"))
    for parameter in getattr(statement, "using_parameters", None) or []:
        words |= _words(getattr(parameter, "name", parameter))
    for attr in ("pointer", "tallying", "tallying_var", "pointer_var"):
        words |= _words(getattr(statement, attr, None))
    return words


def written_words(statement: Any) -> set[str]:
    """Names `statement` may store into. A superset is safe: a statement of
    a kind not modelled here counts every name it mentions."""
    words = _attr_written_words(statement) | _clause_written_words(statement)
    # PERFORM is in _NO_WRITE, but its VARYING / AFTER identifiers are
    # stored each pass (#489).
    words |= _varying_words(statement)
    statement_type = str(getattr(statement, "statement_type", "") or "").upper()
    if not words and statement_type not in _NO_WRITE:
        words = _statement_words(statement)
    return words


def _varying_words(statement: Any) -> set[str]:
    """The identifiers a PERFORM ... VARYING (and each AFTER) advances."""
    words: set[str] = set()
    clauses = [getattr(statement, "varying_clause", None)]
    clauses += list(getattr(statement, "after_clauses", None) or [])
    for clause in clauses:
        if isinstance(clause, dict):
            words |= _words(clause.get("variable"))
    return words


def _walk(statements: list[Any]) -> Any:
    for statement in statements:
        yield statement
        for nested in _nested_statement_lists(statement):
            yield from _walk(nested)


class _Walk:
    def __init__(self, program: Any, procedure: Any, stops_run: Any) -> None:
        self.procedure = procedure
        self.stops_run = stops_run
        self.tainted = row_fields(program, procedure)
        ordered = sorted(
            _all_paragraphs(procedure),
            key=lambda p: getattr(getattr(p, "location", None), "line", 0) or 0,
        )
        self.ordered = ordered
        self.index = {id(p): i for i, p in enumerate(ordered)}
        self.by_name: dict[str, list[Any]] = {}
        for paragraph in ordered:
            name = str(getattr(paragraph, "paragraph_name", "") or "").upper()
            if name:
                self.by_name.setdefault(name, []).append(paragraph)
        self.sections: dict[str, list[Any]] = {}
        for key, section in getattr(procedure, "_sections", {}).items():
            members = sorted(
                section.paragraphs,
                key=lambda p: getattr(getattr(p, "location", None), "line", 0) or 0,
            )
            self.sections[str(key).upper()] = members
        self.ancestors: dict[str, set[str]] = {}
        self.descendants: dict[str, set[str]] = {}
        self.owners: dict[str, set[str]] = {}
        for item in _data_items(program):
            name = str(item.name).upper()
            for child in getattr(item, "children", None) or []:
                child_name = getattr(child, "name", None)
                if child_name:
                    if isinstance(child, ConditionNameItem):
                        self.owners.setdefault(str(child_name).upper(), set()).add(name)
                    self.ancestors.setdefault(str(child_name).upper(), set()).add(name)
                    self.descendants.setdefault(name, set()).add(
                        str(child_name).upper()
                    )
        self.seen: set[tuple[int, int]] = set()
        self.visited: set[int] = set()
        self.row_driven = False
        self.unresolved = False
        self.loop_written: set[str] = set()
        #: The loop's UNTIL words and every item sharing storage with one
        #: (`overlapping`): a store into one of them can end the loop.
        self.exit_words: set[str] = set()

    def exits_loop(self, statement: Any) -> bool:
        """Whether `statement` may store into the loop's UNTIL condition:
        a name in `exit_words`, a level-88 of one (SET NOT-EOF TO TRUE
        changes the field EOF is a condition of), or a group holding one."""
        if not self.exit_words or isinstance(
            statement, PerformStatement | GoStatement | IfStatement | EvaluateStatement
        ):
            return False
        for name in written_words(statement):
            stored = {name} | self.owners.get(name, set())
            stored |= self._related({name}, self.descendants)
            if stored & self.exit_words:
                return True
        return False

    def _related(self, names: set[str], links: dict[str, set[str]]) -> set[str]:
        out = set(names)
        stack = list(names)
        while stack:
            for related in links.get(stack.pop(), set()):
                if related not in out:
                    out.add(related)
                    stack.append(related)
        return out

    def overlapping(self, names: set[str]) -> set[str]:
        """`names`, plus every item sharing storage with one of them: its
        groups and everything under it (a level-88 sits under its field)."""
        return self._related(names, self.ancestors) | self._related(
            names, self.descendants
        )

    def guard_state(self, words: set[str]) -> int:
        if not words or words & self.tainted or words & self.loop_written:
            return _DIRTY
        return _CLEAN

    def members(self, target: str, thru: str | None) -> list[Any] | None:
        target = target.upper()
        if thru:
            starts = self.by_name.get(target) or self.sections.get(target)
            ends = self.by_name.get(thru.upper()) or self.sections.get(thru.upper())
            if not starts or not ends:
                return None
            first = self.index[id(starts[0])]
            last = self.index[id(ends[-1])]
            if last < first:
                return None
            return self.ordered[first : last + 1]
        if target in self.sections:
            return self.sections[target]
        return self.by_name.get(target)

    def visit_paragraph(self, paragraph: Any, state: int, falls: bool) -> None:
        key = (id(paragraph), state)
        if key in self.seen or self.row_driven:
            return
        self.seen.add(key)
        self.visited.add(id(paragraph))
        self.walk(list(getattr(paragraph, "statements", []) or []), state)
        if falls:
            from lucille.mock.analysis.refusal._reachability import _falls_through

            position = self.index.get(id(paragraph))
            if (
                position is not None
                and position + 1 < len(self.ordered)
                and _falls_through(paragraph)
            ):
                self.visit_paragraph(self.ordered[position + 1], state, True)

    def perform(self, target: str | None, thru: str | None, state: int) -> None:
        if not target:
            return
        members = self.members(target, thru)
        if members is None:
            self.unresolved = True
            return
        for member in members:
            self.visit_paragraph(member, state, False)

    def _walk_perform(self, statement: PerformStatement, state: int) -> None:
        if statement.inline_statements:
            # A nested loop or an inline body: same guard. A nested
            # looping PERFORM's own UNTIL does not guard its body.
            self.walk(statement.inline_statements, state)
        else:
            self.perform(statement.target_paragraph, statement.thru_paragraph, state)

    def _walk_go(self, statement: GoStatement, state: int) -> None:
        targets = list(getattr(statement, "target_paragraphs", None) or [])
        if not targets and statement.target_paragraph:
            targets = [statement.target_paragraph]
        for target in targets:
            members = self.members(target, None)
            if members is None:
                self.unresolved = True
                continue
            self.visit_paragraph(members[0], state, True)

    def _walk_clause_bodies(self, statement: Any, state: int) -> None:
        for body in iter_clause_bodies(statement):
            if body.attr in WHEN_ARM_ATTRS:
                continue  # SEARCH's WHEN arms: walked just below
            if body.attr == ClauseAttr.AT_END and getattr(
                statement, "statement_type", ""
            ) in ("READ", "RETURN"):
                continue  # runs on the end-of-file read
            self.walk(body.statements, _combine(state, _DIRTY))
        if getattr(statement, "statement_type", "") == "SEARCH":
            for nested in _nested_statement_lists(statement):
                self.walk(nested, _combine(state, _DIRTY))

    def walk(self, statements: list[Any], state: int) -> None:
        if state == _EOF:
            return
        for statement in statements:
            if self.row_driven:
                return
            if self.stops_run(statement) or self.exits_loop(statement):
                if state in _ROW_DRIVEN:
                    self.row_driven = True
                    return
                continue
            if isinstance(statement, PerformStatement):
                self._walk_perform(statement, state)
                continue
            if isinstance(statement, GoStatement):
                self._walk_go(statement, state)
                continue
            if isinstance(statement, IfStatement | EvaluateStatement):
                inner = _combine(
                    state, self.guard_state(_branch_condition_words(statement))
                )
                for nested in _nested_statement_lists(statement):
                    self.walk(nested, inner)
                continue
            self._walk_clause_bodies(statement, state)


class RowStops:
    """One program's row-driven-stop analysis: the row fields and paragraph
    indexes are built once, then `loop_stops` answers per loop."""

    def __init__(self, program: Any, procedure: Any, stops_run: Any) -> None:
        self.program = program
        self.procedure = procedure
        self.stops_run = stops_run
        self._base: _Walk | None = None

    def _walk(self) -> _Walk:
        if self._base is None:
            self._base = _Walk(self.program, self.procedure, self.stops_run)
        walk = self._base
        walk.seen = set()
        walk.visited = set()
        walk.row_driven = False
        walk.unresolved = False
        walk.loop_written = set()
        walk.exit_words = set()
        return walk

    def _loop_written(self, walk: _Walk, loop: Any, reached: set[str]) -> set[str]:
        """Every name the loop's own code may store into: its inline body
        and each paragraph the reachability walk reaches from it."""
        statements = list(_walk(list(loop.inline_statements or [])))
        for paragraph in walk.ordered:
            name = str(getattr(paragraph, "paragraph_name", "") or "").upper()
            if name in reached:
                statements.extend(_walk(list(paragraph.statements or [])))
        # The loop's own VARYING counter is stored by the loop (#489).
        written = _varying_words(loop)
        for statement in statements:
            written |= written_words(statement)
        return walk.overlapping(written)

    def loop_stops(
        self,
        loop: PerformStatement,
        reached: set[str],
        until_words: frozenset[str] = frozenset(),
    ) -> bool:
        """Whether a row the loop is fed can make one of its passes end the
        run, or leave the loop through a store into one of `until_words`
        (see the module docstring). `reached` is the reachability walk's
        set of paragraph names for the loop; a stop in one of them this
        walk did not visit counts as row-driven."""
        walk = self._walk()
        reached = {name.upper() for name in reached}
        walk.loop_written = self._loop_written(walk, loop, reached)
        walk.exit_words = walk.overlapping({word.upper() for word in until_words})
        if loop.inline_statements:
            walk.walk(loop.inline_statements, _UNGUARDED)
        if loop.target_paragraph and not walk.row_driven:
            walk.perform(loop.target_paragraph, loop.thru_paragraph, _UNGUARDED)
        if walk.row_driven:
            return True
        visited = set() if walk.unresolved else walk.visited
        return _any_stop(
            walk, reached, visited, lambda s: self.stops_run(s) or walk.exits_loop(s)
        )


def _any_stop(
    walk: _Walk, reached: set[str], visited: set[int], stops_run: Any
) -> bool:
    for paragraph in walk.ordered:
        if id(paragraph) in visited:
            continue
        name = str(getattr(paragraph, "paragraph_name", "") or "").upper()
        if name not in reached and name:
            continue
        if not name and not reached & {""}:
            continue
        if any(stops_run(s) for s in _walk(list(paragraph.statements or []))):
            return True
    return False
