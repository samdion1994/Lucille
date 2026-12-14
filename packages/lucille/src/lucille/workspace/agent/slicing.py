"""``slice``: only the statements that can affect a field, or that it affects.

"How is WS-INTEREST computed?" is a question about perhaps twenty lines of
a three-thousand-line program. A model reading the program to find them
spends its context on the other lines; ``slice`` returns just those
statements, grouped under their paragraphs, each cited ``file:line`` with
its text on disk.

The data part comes from the program's field-flow report
(:class:`~lucille.cobol.analysis.field_lineage.FieldFlowAnalyzer`): backward,
every edge into the field and, transitively, into whatever fed it; forward,
every edge out of it and on. It stops at the program's ports (a file, a DB2
column, a CALL argument, the console), which the answer lists as where the
values come from or go. The control part is the statements a data
statement is written under (the IF, EVALUATE, inline PERFORM or AT END it
only runs inside), and, forward, the conditions that test a field of the
slice. Alias edges (REDEFINES, a table's occurrences) are followed as the
lineage tools follow them: never two of one kind in a row.

The slice is static and flow-insensitive: a statement whose value is
overwritten before it reaches the field is still listed (``where_from``
marks those paths). Like :mod:`.tools`, this module imports no SDK.
"""

from __future__ import annotations

import difflib
import functools
from collections import deque
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from lucille.cobol.ast import CobolParagraph, CobolProgram, CobolStatement

from .envelope import Response, ToolError
from .workspace import Workspace

if TYPE_CHECKING:
    from lucille.cobol.api import XrefReport

#: Most statements one slice lists.
MAX_SLICE_STATEMENTS = 200


@dataclass
class _Row:
    line: int
    verb: str
    paragraph: str | None
    role: str  # "data" | "control" | "decision" | "controlled"
    flows: set[str] = field(default_factory=set)


def slice_field(
    workspace: Workspace,
    file: str,
    field_name: str,
    direction: str = "backward",
    program: str | None = None,
    limit: int | None = None,
    aliases: bool = False,
) -> dict[str, Any]:
    """The statements of one program that can affect *field_name*
    (``backward``) or that it affects (``forward``). An inexact alias edge
    (a REDEFINES or a shared record area over fields of other layouts, a
    table as a whole) is followed only with *aliases*: it reaches every
    field under the other name, which is mostly noise."""
    from lucille.cobol.api import LineageGraph

    from .codebase_index import _field_flow

    direction = direction.lower()
    if direction not in ("backward", "forward"):
        raise ToolError("direction must be backward or forward")
    response = Response()
    parsed = workspace.program(file)
    from .tools.common import _carry_parse_caveats

    _carry_parse_caveats(parsed, response)
    unit = parsed.unit(program, response)
    program_info = parsed.program_info(unit)
    report = parsed.report(
        "lineage", unit, functools.partial(_field_flow, parsed.context(unit))
    )
    graph = LineageGraph([report])
    program_id = (report.program_id or "").upper()
    wanted = " ".join(field_name.upper().replace(" IN ", " OF ").split())
    groups, matched = graph._start_groups(wanted, [program_id])
    start_names = sorted(n for names in matched.values() for n in names)
    if not start_names:
        names = sorted(
            {str(item["qualified_name"]).split(".")[-1] for item in report.items}
        )
        return response.build(
            {
                "field": wanted,
                "direction": direction,
                "found": False,
                "suggestions": difflib.get_close_matches(
                    wanted.split(" OF ")[0], [n for n in names if n != wanted], n=5
                ),
            },
            program_info,
        )

    walk = _SliceWalk(
        graph,
        program_id,
        direction,
        aliases,
        _statements_by_line(unit),
        _XrefIndex(parsed.xref(unit)),
    )
    walk.run(start_names)
    shown = _shown_rows(workspace, parsed, walk.rows, response)
    cap = MAX_SLICE_STATEMENTS if limit is None else max(1, min(limit, 1000))
    kept = response.cap(shown, cap, "statements")
    answer = _slice_answer(
        wanted, start_names, direction, walk, shown, _by_paragraph(kept), response
    )
    return response.build(answer, program_info)


class _SliceWalk:
    """The fixpoint behind :func:`slice_field`: fields still to follow
    (``pending``) and, for each, its field-flow edges plus, by direction,
    the statements that write it (backward) or test it (forward) and the
    statements those run under or control."""

    def __init__(
        self,
        graph: Any,
        program_id: str,
        direction: str,
        aliases: bool,
        statements: dict[int, Any],
        xref: _XrefIndex,
    ) -> None:
        from lucille.cobol.api import overlay_class

        from .navigation import _procedure_of, _statements_under, statement_verb

        self.overlay_class = overlay_class
        self.procedure_of = _procedure_of
        self.statements_under = _statements_under
        self.statement_verb = statement_verb
        self.graph = graph
        self.direction = direction
        self.aliases = aliases
        self.statements = statements
        self.xref = xref
        self.adjacency = graph._out if direction == "forward" else graph._in
        self.item_nodes = [
            n
            for n in {*graph._out, *graph._in}
            if n[0] == "P" and n[1] == program_id and n[2] == overlay_item_kind()
        ]
        self.rows: dict[int, _Row] = {}
        self.fields: set[str] = set()
        self.ports: set[str] = set()
        self.seen: set[tuple[Any, int]] = set()
        self.skipped: set[str] = set()
        self.done_names: set[str] = set()
        self.pending: deque[str] = deque()

    def reach(self, name: str) -> None:
        """*name* joins the slice and, unless already followed, the queue."""
        self.fields.add(name)
        if name not in self.done_names:
            self.pending.append(name)

    def add_row(self, line: int, statement: Any, role: str) -> _Row:
        held = self.rows.get(line)
        if held is None:
            paragraph, _section = self.procedure_of(statement)
            held = self.rows[line] = _Row(
                line, self.statement_verb(statement), paragraph, role
            )
        return held

    def run(self, start_names: list[str]) -> None:
        self.pending.extend(start_names)
        while self.pending:
            name = self.pending.popleft()
            if name in self.done_names:
                continue
            self.done_names.add(name)
            before = set(self.rows)
            self.follow_graph(name)
            if self.direction == "backward":
                self._add_writes(name)
            for line in set(self.rows) - before:
                self.add_controls(line)
            if self.direction == "forward":
                self._add_tests(name)

    def follow_graph(self, name: str) -> None:
        """The field-flow edges from (forward) or into (backward) *name*."""
        queue: deque[tuple[Any, int]] = deque()
        for node in self.item_nodes:
            if node[3] == name or node[3].startswith((name + ".", name + "(")):
                if (node, 0) not in self.seen:
                    self.seen.add((node, 0))
                    queue.append((node, 0))
        while queue:
            node, arrived = queue.popleft()
            for nxt, info in self.adjacency.get(node, []):
                state = self._follow_edge(node, arrived, nxt, info)
                if state is not None and state not in self.seen:
                    self.seen.add(state)
                    queue.append(state)

    def _follow_edge(
        self, node: Any, arrived: Any, nxt: Any, info: Any
    ) -> tuple[Any, Any] | None:
        """Record one edge; the state to walk on from, or None to stop."""
        graph = self.graph
        overlay = self.overlay_class(info.kind)
        if overlay and overlay == arrived:
            return None
        src, dst = (node, nxt) if self.direction == "forward" else (nxt, node)
        if overlay and info.confidence != "exact" and not self.aliases:
            self.skipped.add(
                f"{_label(graph, src)} -> {_label(graph, dst)} ({info.kind})"
            )
            return None
        if info.seq_line:
            row = self.rows.setdefault(
                info.seq_line,
                _Row(
                    info.seq_line,
                    info.statement or info.kind,
                    info.paragraph,
                    "data",
                ),
            )
            row.flows.add(f"{_label(graph, src)} -> {_label(graph, dst)}")
        _p, reached, kind = graph._describe(nxt)
        if kind == "port":
            self.ports.add(reached)
            return None  # a boundary, never a pass-through
        self.reach(reached)
        return (nxt, overlay)

    def _add_writes(self, name: str) -> None:
        # Writes from no field (a literal, a figurative constant, SET
        # ... TO TRUE, INITIALIZE) make no field-flow edge.
        for line in self.xref.writes_of(name):
            statement = self.statements.get(line)
            if statement is None:
                continue
            row = self.add_row(line, statement, "data")
            row.role = "data"
            if not any(f.endswith(f"-> {name}") for f in row.flows):
                row.flows.add(f"sets {name}")

    def add_controls(self, line: int) -> None:
        """The statements a data statement runs under; backward, the fields
        their conditions test decide the value too (#796)."""
        for ancestor in _enclosing(self.statements.get(line)):
            a_line = ancestor.location.line
            if not a_line:
                continue
            if a_line not in self.rows:
                self.add_row(a_line, ancestor, "control")
            if self.direction == "backward":
                for tested in self.xref.tested_on(a_line):
                    self.reach(tested)

    def _add_tests(self, name: str) -> None:
        for line in self.xref.tests_of(name):
            statement = self.statements.get(line)
            if statement is None:
                continue
            held = self.add_row(line, statement, "decision")
            held.flows.add(f"tests {name}")
            # What runs only when the test goes one way is affected too,
            # and so is whatever it writes (#796).
            for inner in self.statements_under(statement):
                i_line = inner.location.line
                if not i_line:
                    continue
                if i_line not in self.rows:
                    self.add_row(i_line, inner, "controlled")
                for written in self.xref.written_on(i_line):
                    self.reach(written)


def _shown_rows(
    workspace: Workspace, parsed: Any, rows: dict[int, _Row], response: Response
) -> list[dict[str, Any]]:
    """Each row in source order, located on disk with its text."""
    from .navigation import _Lines

    lines = _Lines(workspace)
    shown: list[dict[str, Any]] = []
    for row in sorted(rows.values(), key=lambda r: r.line):
        located = parsed.locate(row.line, None, response)
        entry: dict[str, Any] = {
            "location": located,
            "paragraph": row.paragraph,
            "verb": row.verb,
            "role": row.role,
            "text": (lines.text(located["file"], located["line"]) if located else ""),
        }
        if row.flows:
            entry["flows"] = sorted(row.flows)
        shown.append(entry)
    return shown


def _by_paragraph(kept: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Consecutive rows grouped under their paragraph (the key moves out)."""
    paragraphs: list[dict[str, Any]] = []
    for entry in kept:
        name = entry.pop("paragraph")
        if not paragraphs or paragraphs[-1]["paragraph"] != name:
            paragraphs.append({"paragraph": name, "statements": []})
        paragraphs[-1]["statements"].append(entry)
    return paragraphs


def _slice_answer(
    wanted: str,
    start_names: list[str],
    direction: str,
    walk: _SliceWalk,
    shown: list[dict[str, Any]],
    paragraphs: list[dict[str, Any]],
    response: Response,
) -> dict[str, Any]:
    fields, ports, skipped = walk.fields, walk.ports, walk.skipped
    return {
        "field": wanted,
        "matched": start_names,
        "direction": direction,
        "found": True,
        "statement_count": len(shown),
        "by_role": _by_role(shown),
        "fields": sorted(fields - set(start_names)),
        **(
            {
                "note": (
                    "nothing in this program writes the field from another "
                    "field; the statements listed set it from literals or "
                    "conditions"
                    if walk.rows
                    else "nothing in this program writes or tests the field"
                )
            }
            if not ports and not (fields - set(start_names)) and direction == "backward"
            else {}
        ),
        "ports": sorted(ports),
        "paragraphs": paragraphs,
        **(
            {
                "aliases_not_followed": response.cap(
                    sorted(skipped), 20, "aliases_not_followed"
                )
            }
            if skipped
            else {}
        ),
        "legend": (
            "the statements that can affect the field (backward) or that it "
            "affects (forward), in source order under their paragraphs. role "
            "data: the statement moves a value (flows: from -> to); control: "
            "a data statement runs only inside it (backward, the fields its "
            "condition tests join the slice); decision (forward): it "
            "tests a field of the slice; controlled: it runs only on one "
            "outcome of such a test, and the fields it writes join the "
            "slice. A write from a literal or SET ... TO TRUE is a data "
            "statement with flow 'sets <field>'. ports: the files, DB2 columns, CALL "
            "arguments and console the values "
            + ("come from" if direction == "backward" else "go to")
            + "; where_from / impact_of_change follow them across programs. "
            "Flow-insensitive: a value overwritten before it is used is "
            "still listed. aliases_not_followed: inexact REDEFINES / record-"
            "area / whole-table aliases left out; aliases=true follows them."
        ),
    }


def _label(graph: Any, node: Any) -> str:
    _program, name, _kind = graph._describe(node)
    return str(name)


def _by_role(rows: list[dict[str, Any]]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for row in rows:
        counts[row["role"]] = counts.get(row["role"], 0) + 1
    return counts


def _statements_by_line(unit: CobolProgram) -> dict[int, Any]:
    """The innermost statement starting on each parsed line of *unit*."""
    from lucille.cobol.api import own_statements

    by_line: dict[int, Any] = {}
    for statement in own_statements(unit):
        location = getattr(statement, "location", None)
        if location is None or not location.line:
            continue
        held = by_line.get(location.line)
        # get_all_statements lists a statement before the ones inside it,
        # so the last on a line is the innermost.
        if held is None or _depth(statement) >= _depth(held):
            by_line[location.line] = statement
    return by_line


def _depth(statement: Any) -> int:
    depth = 0
    node = getattr(statement, "parent", None)
    while node is not None and not isinstance(node, CobolParagraph):
        depth += 1
        node = getattr(node, "parent", None)
    return depth


def _enclosing(statement: Any) -> list[Any]:
    """The statements *statement* is written inside, innermost first."""
    found: list[Any] = []
    node = getattr(statement, "parent", None) if statement is not None else None
    while node is not None and not isinstance(node, (CobolParagraph, CobolProgram)):
        if isinstance(node, CobolStatement):
            found.append(node)
        node = getattr(node, "parent", None)
    return found


class _XrefIndex:
    """Where each field of a unit is written and tested, keyed by the
    qualified name the field-flow report spells (outermost first, ``.``).

    A level-88 is read as the item it is declared under: ``SET FLAG-ON TO
    TRUE`` writes it, ``IF FLAG-ON`` tests it.
    """

    def __init__(self, report: XrefReport) -> None:
        from lucille.cobol.api import ROLE_CONDITION, ROLE_WRITE

        self._writes: dict[str, set[int]] = {}
        self._tests: dict[str, set[int]] = {}
        self._written_on: dict[int, set[str]] = {}
        self._tested_on: dict[int, set[str]] = {}
        for entry in report.entries:
            if entry.kind not in ("data-item", "condition-name"):
                continue
            chain = [a.upper() for a in reversed(entry.ancestors)]
            if entry.kind == "data-item":
                chain.append(entry.name.upper())
            if not chain:
                continue
            qualified = ".".join(chain)
            for ref in entry.references:
                line = ref.location.line
                if not line:
                    continue
                if ref.role == ROLE_WRITE:
                    self._writes.setdefault(qualified, set()).add(line)
                    self._written_on.setdefault(line, set()).add(qualified)
                elif ref.role == ROLE_CONDITION:
                    self._tests.setdefault(qualified, set()).add(line)
                    self._tested_on.setdefault(line, set()).add(qualified)

    def _under(self, table: dict[str, set[int]], name: str) -> set[int]:
        """Lines of *name* and of every field under it (a group's writes)."""
        out: set[int] = set()
        for key, lines in table.items():
            if key == name or key.startswith((name + ".", name + "(")):
                out |= lines
        return out

    def writes_of(self, name: str) -> list[int]:
        return sorted(self._under(self._writes, name))

    def tests_of(self, name: str) -> list[int]:
        return sorted(self._under(self._tests, name))

    def written_on(self, line: int) -> set[str]:
        return self._written_on.get(line, set())

    def tested_on(self, line: int) -> set[str]:
        return self._tested_on.get(line, set())


def overlay_item_kind() -> str:
    """The node kind of a data item in the lineage graph."""
    from lucille.cobol.api import FIELD_FLOW_ITEM as ITEM

    return str(ITEM)
