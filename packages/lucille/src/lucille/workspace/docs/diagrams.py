"""The diagrams on the pages of ``lu docs``, as Mermaid flowcharts.

Mermaid is text in a fenced block, which GitHub, GitLab, VS Code and most
Markdown sites draw; elsewhere it stays readable as a list of arrows. Each
function returns the lines of one block, or nothing when there is nothing
to draw or the picture would be too big to read (the tables below it say
the same in full).

- :func:`job_chart`: a job's steps left to right, each with the program it
  runs, the datasets it reads coming in and the ones it writes going out,
  so a dataset one step hands to the next shows as a path.
- :func:`program_chart`: one program with what runs and calls it on the
  left, what it calls on the right, and the data it reads and writes.
- :func:`overview_chart`: for a small checkout, every job with the programs
  it runs and the calls between programs.
"""

from __future__ import annotations

from lucille.workspace.docs.book import Book, Link, Member
from lucille.workspace.docs.markdown import (
    LIBRARY_DDS,
    STEP_DATA,
    command_use,
    data_use,
    dataset_label,
    is_step_data,
)

#: Steps and datasets a job chart holds at most.
MAX_STEPS = 25
MAX_DATASETS = 40
#: Neighbours of one kind a program chart names before "+N more".
MAX_NEIGHBOURS = 8
#: Jobs and programs an overview chart holds at most.
MAX_OVERVIEW = 40

_SHAPES = {
    "program": ('["', '"]'),
    "job": ('(["', '"])'),
    "data": ('[("', '")]'),
    "more": ('("', '")'),
}
_ESCAPES = {'"': "#quot;", "&": "#amp;", "<": "#lt;", ">": "#gt;"}


def _escape(text: str) -> str:
    return "".join(_ESCAPES.get(ch, ch) for ch in text)


class Chart:
    """A flowchart being built: nodes by key, edges once each."""

    def __init__(self) -> None:
        self._ids: dict[object, str] = {}
        self._nodes: list[str] = []
        self._edges: dict[str, None] = {}
        self._classes: set[str] = set()

    def node(self, key: object, label: str, shape: str, css: str = "") -> str:
        """The id of the node *key*, declared on first use. *label* may
        hold several lines."""
        if key not in self._ids:
            name = f"n{len(self._ids)}"
            self._ids[key] = name
            opened, closed = _SHAPES[shape]
            text = "<br/>".join(_escape(line) for line in label.split("\n"))
            suffix = f":::{css}" if css else ""
            self._nodes.append(f"    {name}{opened}{text}{closed}{suffix}")
            if css:
                self._classes.add(css)
        return self._ids[key]

    def edge(self, source: str, target: str, arrow: str = "-->") -> None:
        self._edges[f"    {source} {arrow} {target}"] = None

    def __len__(self) -> int:
        return len(self._edges)

    def lines(self) -> list[str]:
        """The fenced block, or nothing without an edge."""
        if not self._edges:
            return []
        styles = []
        if "focus" in self._classes:
            styles.append("    classDef focus stroke-width:3px")
        if "outside" in self._classes:
            styles.append("    classDef outside stroke-dasharray:4 3")
        body = [*self._nodes, *self._edges, *styles]
        return ["```mermaid", "flowchart LR", *body, "```", ""]


def _program_node(book: Book, chart: Chart, link: Link) -> str:
    """The node of a program a link points at: the scanned file when it
    resolved, else the name, dashed."""
    if link.target_id is not None:
        return chart.node(("file", link.target_id), link.target, "program")
    return chart.node(("name", link.target), link.target, "program", "outside")


# -- jobs ------------------------------------------------------------------


def _step_nodes(member: Member, runs: list[Link], chart: Chart) -> dict[str, str]:
    steps: dict[str, str] = {}
    previous = ""
    for link in runs:
        step = str(link.detail.get("step", ""))
        css = "" if link.resolution == "resolved" else "outside"
        node = chart.node(("step", step), f"{step}\n{link.target}", "program", css)
        if step not in steps:
            steps[step] = node
            if previous:
                chart.edge(previous, node, "==>")
            previous = node
    return steps


def job_chart(book: Book, member: Member) -> list[str]:
    """The steps of a job and the datasets passing through them (module doc)."""
    runs = [run.link for run in book.runs(member.id)]
    data = [
        link
        for link in book.out.get(member.id, ())
        if is_step_data(link)
        and link.detail.get("ddname") not in LIBRARY_DDS
        # a dataset a step only deletes is not drawn, so it is not counted
        and command_use(link) != "deletes"
    ]
    if not runs or len(runs) > MAX_STEPS:
        return []
    if len({dataset_label(link.target) for link in data}) > MAX_DATASETS:
        return []
    chart = Chart()
    steps = _step_nodes(member, runs, chart)
    uses = book.dd_uses(member)
    for link in data:
        name = str(link.detail.get("step", ""))
        step = steps.get(name)
        if step is None:
            continue
        by_command = command_use(link)
        label = dataset_label(link.target)
        dataset = chart.node(("data", label), label, "data")
        hows = uses.get((name, str(link.detail.get("ddname", ""))))
        hows = {by_command} if by_command else hows or {STEP_DATA[link.type]}
        if hows >= {"reads", "writes"}:
            chart.edge(step, dataset, "<-->")
        elif "reads" in hows:
            chart.edge(dataset, step)
        else:
            chart.edge(step, dataset)
    return chart.lines()


# -- programs --------------------------------------------------------------


def _capped(chart: Chart, group: str, keys: list[object]) -> tuple[list[object], str]:
    """The first keys of a group and, past the cap, the id of a "+N more"
    node standing for the rest."""
    more = len(keys) - MAX_NEIGHBOURS
    if more <= 0:
        return keys, ""
    return keys[:MAX_NEIGHBOURS], chart.node(("more", group), f"+{more} more", "more")


def _incoming(book: Book, member: Member, chart: Chart, focus: str) -> None:
    sources: dict[object, tuple[str, str]] = {}
    for link in book.into.get(member.id, ()):
        if link.type not in ("executes", "calls") or link.source == member.id:
            continue
        starter = book.members[link.source]
        if link.source_kind == "transaction":
            sources["tran", link.source_name] = (link.source_name, "job")
        elif starter.kind in ("job", "proc"):
            sources["file", link.source] = (link.source_name or starter.name, "job")
        else:
            sources["file", link.source] = (starter.name, "program")
    # what starts it (transactions, jobs) before what calls it
    ordered = sorted(sources, key=lambda key: sources[key][1] != "job")
    shown, more = _capped(chart, "in", ordered)
    for key in shown:
        label, shape = sources[key]
        chart.edge(chart.node(key, label, shape), focus)
    if more:
        chart.edge(more, focus)


def _outgoing(book: Book, member: Member, chart: Chart, focus: str) -> None:
    targets: dict[object, Link] = {}
    for link in book.out.get(member.id, ()):
        if link.type == "calls" and link.target_id != member.id:
            targets.setdefault((link.target, link.target_id), link)
    shown, more = _capped(chart, "out", list(targets))
    for key in shown:
        chart.edge(focus, _program_node(book, chart, targets[key]))
    if more:
        chart.edge(focus, more)


def _data(book: Book, member: Member, chart: Chart, focus: str) -> None:
    used: dict[object, set[str]] = {}
    for link in book.out.get(member.id, ()):
        use = data_use(link)
        if use is None or use[0] == "file":  # a COBOL file name is the program's own
            continue
        used.setdefault(link.target, set()).add(use[1])
    shown, more = _capped(chart, "data", list(used))
    for name in shown:
        node = chart.node(("data", name), str(name), "data")
        hows = used[name]
        if hows == {"reads"}:
            chart.edge(node, focus)
        elif "reads" in hows or "uses" in hows:
            chart.edge(focus, node, "<-->")
        else:
            chart.edge(focus, node)
    if more:
        chart.edge(focus, more, "---")


def program_chart(book: Book, member: Member) -> list[str]:
    """A program and its direct neighbours (module doc)."""
    chart = Chart()
    focus = chart.node(("file", member.id), member.name, "program", "focus")
    _incoming(book, member, chart, focus)
    _outgoing(book, member, chart, focus)
    _data(book, member, chart, focus)
    return chart.lines()


# -- overview --------------------------------------------------------------


def overview_chart(book: Book) -> list[str]:
    """Every job with the programs it runs, and the calls between programs,
    when the checkout is small enough to read as one picture."""
    paged = [*book.paged("jobs"), *book.paged("programs")]
    if len(paged) > MAX_OVERVIEW:
        return []
    chart = Chart()
    for member in paged:
        shape = "job" if member.kind == "job" else "program"
        wanted = "executes" if member.kind == "job" else "calls"
        for link in book.out.get(member.id, ()):
            target = book.members.get(link.target_id) if link.target_id else None
            if link.type != wanted or target is None or not target.page:
                continue
            source = chart.node(("file", member.id), member.name, shape)
            chart.edge(source, chart.node(("file", target.id), target.name, "program"))
    return chart.lines()
