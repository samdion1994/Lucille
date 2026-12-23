"""Flowchart generators for COBOL program flow reports.

Converts a :class:`~lucille.cobol.analysis.program_flow.ProgramFlowReport`
into either a **Mermaid** flowchart string (renders on GitHub, VS Code, …)
or a **Graphviz DOT** digraph string.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from ..analysis.program_flow import (
        BranchArm,
        FlowEdge,
        FlowNode,
        ProgramFlowReport,
    )


# ---------------------------------------------------------------------------
# Options
# ---------------------------------------------------------------------------


@dataclass
class FlowchartOptions:
    """Display options shared by both generators.

    Attributes:
        show_statement_counts: Annotate nodes with their statement count.
        show_edge_labels: Show edge-type labels on arrows (e.g. "PERFORM").
        show_fall_through: Include implicit fall-through edges.  Hidden by
            default to keep diagrams readable.
        show_unreachable: Include nodes that are never reached.
        show_external_calls: Add synthetic nodes for external CALL targets.
    """

    show_statement_counts: bool = True
    show_edge_labels: bool = True
    show_fall_through: bool = False
    show_unreachable: bool = True
    show_external_calls: bool = True


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

# FlowEdgeType values whose labels are worth showing explicitly
_VERBOSE_EDGE_TYPES = {
    "GOTO",
    "GOTO_DEPENDING",
    "CALL",
    "CALL_DYNAMIC",
    "SORT_INPUT_PROCEDURE",
    "SORT_INPUT_PROCEDURE_THRU",
    "SORT_OUTPUT_PROCEDURE",
    "SORT_OUTPUT_PROCEDURE_THRU",
    "MERGE_OUTPUT_PROCEDURE",
    "MERGE_OUTPUT_PROCEDURE_THRU",
    "XML_PROCESSING_PROCEDURE",
    "XML_PROCESSING_PROCEDURE_THRU",
    "CICS_HANDLE",
    "SQL_WHENEVER",
    "ALTER",
    "IF_THEN",
    "IF_ELSE",
    "EVALUATE_WHEN",
    "EVALUATE_WHEN_OTHER",
}

# Edge types this generator treats as a "PERFORM-style call" versus a GO
# TO-family unconditional branch -- string-value mirrors of the enum sets
# already defined in analysis/program_flow/edges.py, kept local (rather
# than imported) since this module works entirely in the `.value` string
# space already (see etype handling throughout generate()).
_PERFORM_EDGE_TYPE_VALUES = frozenset(
    {
        "PERFORM",
        "PERFORM_THRU",
        "SORT_INPUT_PROCEDURE",
        "SORT_INPUT_PROCEDURE_THRU",
        "SORT_OUTPUT_PROCEDURE",
        "SORT_OUTPUT_PROCEDURE_THRU",
        "MERGE_OUTPUT_PROCEDURE",
        "MERGE_OUTPUT_PROCEDURE_THRU",
        "XML_PROCESSING_PROCEDURE",
        "XML_PROCESSING_PROCEDURE_THRU",
    }
)
_GOTO_EDGE_TYPE_VALUES = frozenset(
    {"GOTO", "GOTO_DEPENDING", "ALTER", "CICS_HANDLE", "SQL_WHENEVER"}
)

_RECURSION_LINK_STYLE = "stroke:#e0a800,stroke-width:2px,stroke-dasharray:5 5"
_GOTO_LINK_STYLE = "stroke:#d6336c,stroke-width:2px,stroke-dasharray:3 3"


def _external_call_target(ext: dict[str, Any]) -> str:
    """The called-program name from an external-call record.

    ``EdgeCollector.process_call`` (analysis/program_flow/edges.py) emits the
    name under the ``"program"`` key; ``"target"`` is kept as a fallback for
    hand-built report dicts that predate this fix. Returned UPPERCASED so the
    synthetic ``EXT_*`` node id agrees with ``FlowEdge.target``, which the
    edge collector uppercases (``call_info["program"]`` keeps the source's
    original case) -- otherwise a lowercase CALL literal produced an edge
    pointing at an ``EXT_`` id no node declared.
    """
    target = ext.get("program") or ext.get("target") or ""
    return target.upper()


def _escape_mermaid_label(text: str) -> str:
    """Escape characters Mermaid mangles inside quoted label text.

    A bare ``>`` is silently swallowed by Mermaid's (v11, htmlLabels:false)
    label sanitization -- ``WS-PURGE-ERRORS > ZERO`` renders as
    ``WS-PURGE-ERRORS ZERO`` and ``>=`` as ``=``. Mermaid's ``#name;``
    entity syntax survives both the lexer and the sanitizer for ``<``/``>``
    (``<`` included: followed by a letter it reads as an HTML tag opener and
    would be stripped the same way).

    ``"`` breaks the quoted-string lexing outright, and its ``#quot;``
    entity is NOT decoded on the SVG-text label path -- it renders as
    literal ``&quot;`` (verified against Mermaid 11.12). These are
    display-only labels, so a double quote becomes a plain apostrophe
    instead: the parser normalizes COBOL literals to double quotes, and
    ``MOVE 'ACTIVE' TO WS-STATE`` is how the source read anyway.
    """
    return text.replace('"', "'").replace("<", "#lt;").replace(">", "#gt;")


def _arm_summary_label(arm: BranchArm) -> str:
    """Display label for a branch arm box.

    Prefers the arm's statement summary ("MOVE 8 TO RETURN-CODE") over the
    bare arm keyword ("THEN"/"ELSE"/"WHEN x"), which duplicates the edge
    label and says nothing about what the arm does.
    """
    if arm.summary:
        return arm.summary
    return arm.label


def _is_empty_if_arm(branch_type: str, arm: BranchArm) -> bool:
    """True for an IF arm with no statements and no nested transfers.

    Every IF gets an ELSE arm from the scanner even when the source has no
    ELSE clause; drawing an empty "ELSE" box is pure noise. EVALUATE arms
    are never dropped. Stacked WHENs (``WHEN 'A' WHEN 'B' stmt``) are
    already one arm by the time they get here (see
    `EvaluateStatement.when_groups`); an EVALUATE arm that is still empty
    is a WHEN whose selector value is deliberately left with no action.
    """
    return (
        branch_type == "IF" and arm.statement_count == 0 and not arm.nested_call_targets
    )


def _sanitize_id(name: str) -> str:
    """Return a safe identifier derived from *name*.

    Replaces every character that is not ``[A-Za-z0-9_]`` with ``_`` and
    prepends ``N_`` when the first character is a digit.
    """
    safe = re.sub(r"[^A-Za-z0-9_]", "_", name)
    if safe and safe[0].isdigit():
        safe = "N_" + safe
    return safe or "N_UNKNOWN"


class _IdAllocator:
    """One chart's mapping from ``(kind, name)`` to a unique node id.

    ``_sanitize_id`` is lossy: ``A-B`` and ``A_B`` both become ``A_B``, and
    an external program ``SUBPGM`` (``EXT_SUBPGM``) meets a paragraph named
    ``EXT-SUBPGM``. Emitting those ids unchecked silently merged distinct
    nodes, and every edge into either landed on the merged box (#266). Each
    generated chart owns one allocator; every node declaration *and* every
    edge endpoint asks it for the id, so the same ``(kind, name)`` always
    gets the same id and two different ones never share an id. A collision
    gets a numeric suffix (``A_B``, ``A_B_2``); a chart with no collisions
    is emitted exactly as before.

    Kinds: ``"node"`` (paragraph / section / branch / arm, keyed by the raw
    name edges refer to them by), ``"ext"`` (called program) and ``"exit"``
    (a paragraph's exit-statement terminal).
    """

    def __init__(self) -> None:
        self._ids: dict[tuple[str, str], str] = {}
        self._taken: set[str] = set()

    def get(self, kind: str, name: str) -> str:
        """Return the id for *name*, allocating it on first use."""
        key = (kind, name)
        found = self._ids.get(key)
        if found is not None:
            return found
        if kind == "ext":
            candidates = ["EXT_" + _sanitize_id(name)]
        elif kind == "exit":
            # ``PERFORM X THRU X-EXIT`` is a common idiom, so a real
            # paragraph named ``X-EXIT`` is likely: fall back to
            # ``_FLOWEXIT`` before resorting to a numeric suffix.
            nid = self.get("node", name)
            candidates = [f"{nid}_EXIT", f"{nid}_FLOWEXIT"]
        else:
            candidates = [_sanitize_id(name)]
        chosen = next((c for c in candidates if c not in self._taken), None)
        if chosen is None:
            base = candidates[-1]
            suffix = 2
            while f"{base}_{suffix}" in self._taken:
                suffix += 1
            chosen = f"{base}_{suffix}"
        self._taken.add(chosen)
        self._ids[key] = chosen
        return chosen

    @classmethod
    def for_report(cls, report: ProgramFlowReport) -> _IdAllocator:
        """An allocator with every declared node pre-allocated.

        Paragraphs/sections first, so in a collision the real paragraph
        keeps the plain id; then branch and arm boxes, called programs and
        exit terminals.
        """
        ids = cls()
        for node in report.nodes:
            ids.get("node", node.key)
        for bn in report.branch_nodes:
            ids.get("node", bn.node_id)
            for arm in bn.arms:
                ids.get("node", arm.arm_id)
        for ext in report.external_calls:
            target = _external_call_target(ext)
            if target:
                ids.get("ext", target)
        for node in report.nodes:
            if node.exit_statement_kind and node.exit_statement_location:
                ids.get("exit", node.key)
        return ids


# DOT's reserved words, matched case-independently by Graphviz. A bare
# keyword can never be a node ID: ``NODE [label=...]`` is read as the
# default-node attribute statement and ``MAIN -> STRICT;`` is a syntax error.
_DOT_KEYWORDS: frozenset[str] = frozenset(
    {"NODE", "EDGE", "GRAPH", "DIGRAPH", "SUBGRAPH", "STRICT"}
)


def _dot_id(safe_id: str) -> str:
    """Emit a sanitized id as a DOT ID, quoting it when it is a keyword.

    ``_sanitize_id`` already restricts ids to ``[A-Za-z0-9_]``, which is a
    valid unquoted DOT ID *except* for the six reserved words -- and a COBOL
    paragraph may well be called ``NODE``, ``EDGE``, ``GRAPH`` or ``STRICT``.
    A quoted ``"NODE"`` is an ordinary ID naming the same node.
    """
    if safe_id.upper() in _DOT_KEYWORDS:
        return f'"{safe_id}"'
    return safe_id


def _hidden_ids(
    report: ProgramFlowReport, options: FlowchartOptions, unreachable_set: set[str]
) -> set[str]:
    """Raw names of every node ``show_unreachable=False`` leaves out.

    An unreachable paragraph, plus the IF/EVALUATE decision and arm boxes
    that live inside it. Skipping only the paragraph's own node line was not
    enough: its outgoing edges (PERFORM / GO TO / CALL / its branch edges)
    were still emitted, and both Mermaid and Graphviz silently re-create an
    undeclared edge endpoint -- the hidden paragraph came back as a bare,
    unstyled box.
    """
    if options.show_unreachable:
        return set()
    hidden = set(unreachable_set)
    for bn in report.branch_nodes:
        if bn.parent_proc in unreachable_set:
            hidden.add(bn.node_id)
            hidden.update(arm.arm_id for arm in bn.arms)
    return hidden


def _external_targets(report: ProgramFlowReport, hidden: set[str]) -> list[str]:
    """Distinct called-program names, in first-call order, whose call sits in
    a paragraph that is drawn (a CALL made only from a hidden paragraph
    would otherwise leave an orphaned external box behind)."""
    targets: list[str] = []
    for ext in report.external_calls:
        target = _external_call_target(ext)
        if not target or target in targets:
            continue
        caller = ext.get("called_from")
        if caller and caller in hidden:
            continue
        targets.append(target)
    return targets


def _recursion_pairs(report: ProgramFlowReport) -> set[tuple[str, str]]:
    """(source, target) pairs that close a PERFORM_RECURSION cycle."""
    pairs: set[tuple[str, str]] = set()
    for cycle in report.cycle_details:
        if cycle.get("kind") != "PERFORM_RECURSION":
            continue
        cycle_nodes = cycle.get("nodes", [])
        n = len(cycle_nodes)
        for i in range(n):
            pairs.add((cycle_nodes[i], cycle_nodes[(i + 1) % n]))
    return pairs


def _short_edge_label(edge_type: str) -> str:
    """Human-readable, concise label for an edge type value."""
    label_map: dict[str, str] = {
        "PERFORM": "PERFORM",
        "PERFORM_THRU": "PERFORM THRU",
        "GOTO": "GO TO",
        # ASCII only (here and in every emitted label): the CLI writes
        # stdout in the console's locale encoding on Windows (cp1252), while
        # consumers (the VS Code extension among them) decode UTF-8 -- any
        # non-ASCII character renders as U+FFFD "?" in the diagram.
        "GOTO_DEPENDING": "GO TO ... DEPENDING",
        "CALL": "CALL",
        "CALL_DYNAMIC": "CALL (dynamic)",
        "SORT_INPUT_PROCEDURE": "SORT INPUT",
        "SORT_INPUT_PROCEDURE_THRU": "SORT INPUT THRU",
        "SORT_OUTPUT_PROCEDURE": "SORT OUTPUT",
        "SORT_OUTPUT_PROCEDURE_THRU": "SORT OUTPUT THRU",
        "MERGE_OUTPUT_PROCEDURE": "MERGE OUTPUT",
        "MERGE_OUTPUT_PROCEDURE_THRU": "MERGE OUTPUT THRU",
        "XML_PROCESSING_PROCEDURE": "XML PARSE handler",
        "XML_PROCESSING_PROCEDURE_THRU": "XML PARSE handler THRU",
        "CICS_HANDLE": "CICS HANDLE",
        "SQL_WHENEVER": "SQL WHENEVER",
        "ALTER": "ALTER",
        "FALL_THROUGH": "fall-through",
        "IF_BRANCH": "IF",
        "IF_THEN": "THEN",
        "IF_ELSE": "ELSE",
        "EVALUATE_BRANCH": "EVALUATE",
        "EVALUATE_WHEN": "WHEN",
        "EVALUATE_WHEN_OTHER": "WHEN OTHER",
    }
    return label_map.get(edge_type, edge_type)


def _resolve_visible_edge(
    edge: FlowEdge,
    options: FlowchartOptions,
    ids: _IdAllocator,
    unreachable_set: set[str],
    hidden_ids: set[str],
    skipped_arm_ids: set[str],
) -> tuple[str, str, str] | None:
    """Return ``(etype, src_id, tgt_id)`` for a visible edge, or None if hidden."""
    etype = (
        edge.edge_type.value
        if hasattr(edge.edge_type, "value")
        else str(edge.edge_type)
    )
    if etype == "FALL_THROUGH" and not options.show_fall_through:
        return None
    if etype.endswith("_THRU"):
        # THRU spans collapse into a badge on the base edge
        # (Task 6) instead of a second, redundant arrow.
        return None
    if edge.source in hidden_ids:
        return None
    src_id = ids.get("node", edge.source)
    # target: external call or internal procedure
    if etype in ("CALL", "CALL_DYNAMIC"):
        if not options.show_external_calls:
            return None
        tgt_id = ids.get("ext", edge.target.upper())
        return etype, src_id, tgt_id
    if not options.show_unreachable and edge.target in unreachable_set:
        return None
    # An edge into an arm box that was dropped as empty would
    # make Mermaid/DOT re-create the node with its bare id as label.
    if edge.target in skipped_arm_ids:
        return None
    tgt_id = ids.get("node", edge.target)
    return etype, src_id, tgt_id


# ---------------------------------------------------------------------------
# Mermaid generator
# ---------------------------------------------------------------------------


class MermaidFlowchartGenerator:
    """Generates a Mermaid ``flowchart TD`` diagram from a flow report."""

    def generate(
        self,
        report: ProgramFlowReport,
        options: FlowchartOptions | None = None,
    ) -> str:
        """Return the Mermaid diagram as a plain string.

        Parameters
        ----------
        report:
            The analysis result produced by
            :class:`~lucille.cobol.analysis.program_flow.ProgramFlowAnalyzer`.
        options:
            Display options.  Defaults to :class:`FlowchartOptions` defaults.
        """
        if options is None:
            options = FlowchartOptions()

        lines: list[str] = [
            f"%% Program: {report.program_name or 'PROGRAM'}",
            "flowchart TD",
            # ---- class definitions -----------------------------------------
            "    classDef entry fill:#2d6a4f,stroke:#1b4332,color:#fff",
            "    classDef exit fill:#c1121f,stroke:#780000,color:#fff",
            "    classDef unreachable fill:#adb5bd,stroke:#6c757d,color:#333",
            "    classDef external fill:#6a0dad,stroke:#3d007a,color:#fff",
            "    classDef branch fill:#ffd60a,stroke:#e9c46a,color:#333",
            "    classDef arm fill:#caf0f8,stroke:#0096c7,color:#333",
            "    classDef terminal fill:#1b1b1b,stroke:#c1121f,color:#fff",
        ]

        if not report.nodes and not report.external_calls:
            lines.append("    EMPTY[No procedures found]")
            return "\n".join(lines)

        unreachable_set = set(report.unreachable_nodes)
        hidden_ids = _hidden_ids(report, options, unreachable_set)
        ids = _IdAllocator.for_report(report)

        self._append_procedure_nodes(lines, report, options, ids, unreachable_set)
        terminal_link_count = self._append_terminal_nodes(
            lines, report, options, ids, unreachable_set
        )
        if options.show_external_calls:
            for target in _external_targets(report, hidden_ids):
                eid = ids.get("ext", target)
                lines.append(f'    {eid}(["{target}"])')
                lines.append(f"    class {eid} external")
        skipped_arm_ids = self._append_branch_nodes(lines, report, ids, hidden_ids)
        self._append_edges(
            lines,
            report,
            options,
            ids,
            unreachable_set,
            hidden_ids,
            skipped_arm_ids,
            terminal_link_count,
        )
        return "\n".join(lines)

    # ------------------------------------------------------------------
    # Private helpers
    # ------------------------------------------------------------------

    def _append_procedure_nodes(
        self,
        lines: list[str],
        report: ProgramFlowReport,
        options: FlowchartOptions,
        ids: _IdAllocator,
        unreachable_set: set[str],
    ) -> None:
        for node in report.nodes:
            if not options.show_unreachable and node.key in unreachable_set:
                continue
            nid = ids.get("node", node.key)
            label = self._node_label(node, options)
            # paragraph → rectangle; section → rounded rectangle
            shape = f"({label})" if node.procedure_type == "SECTION" else f"[{label}]"
            lines.append(f"    {nid}{shape}")
            if node.is_entry_point:
                lines.append(f"    class {nid} entry")
            elif node.is_exit_point:
                lines.append(f"    class {nid} exit")
            elif node.key in unreachable_set:
                lines.append(f"    class {nid} unreachable")

    @staticmethod
    def _append_terminal_nodes(
        lines: list[str],
        report: ProgramFlowReport,
        options: FlowchartOptions,
        ids: _IdAllocator,
        unreachable_set: set[str],
    ) -> int:
        terminal_link_count = 0
        for node in report.nodes:
            if not node.exit_statement_kind or not node.exit_statement_location:
                continue
            if not options.show_unreachable and node.key in unreachable_set:
                continue
            nid = ids.get("node", node.key)
            exit_id = ids.get("exit", node.key)
            # "@" (not a middle dot) -- emitted labels must stay ASCII, see
            # the encoding note on _short_edge_label's map.
            label = f"{node.exit_statement_kind} @ {node.exit_statement_location.line}"
            lines.append(f'    {exit_id}((("{label}")))')
            lines.append(f"    {nid} --> {exit_id}")
            lines.append(f"    class {exit_id} terminal")
            terminal_link_count += 1
        return terminal_link_count

    @staticmethod
    def _append_branch_nodes(
        lines: list[str],
        report: ProgramFlowReport,
        ids: _IdAllocator,
        hidden_ids: set[str],
    ) -> set[str]:
        skipped_arm_ids: set[str] = set()
        for bn in report.branch_nodes:
            if bn.node_id in hidden_ids:
                continue
            bn_id = ids.get("node", bn.node_id)
            cond = _escape_mermaid_label(bn.condition_text)
            lines.append(f'    {bn_id}{{"[{bn.branch_type}] {cond}"}}')
            lines.append(f"    class {bn_id} branch")
            for arm in bn.arms:
                if _is_empty_if_arm(bn.branch_type, arm):
                    skipped_arm_ids.add(arm.arm_id)
                    continue
                arm_id = ids.get("node", arm.arm_id)
                arm_label = _escape_mermaid_label(_arm_summary_label(arm))
                if arm.summary and arm.statement_count > 1:
                    arm_label += f"\\n+{arm.statement_count - 1} more"
                lines.append(f'    {arm_id}["{arm_label}"]')
                lines.append(f"    class {arm_id} arm")
        return skipped_arm_ids

    def _append_edges(
        self,
        lines: list[str],
        report: ProgramFlowReport,
        options: FlowchartOptions,
        ids: _IdAllocator,
        unreachable_set: set[str],
        hidden_ids: set[str],
        skipped_arm_ids: set[str],
        terminal_link_count: int,
    ) -> None:
        recursion_pairs = _recursion_pairs(report)
        link_styles: list[str] = []
        # Mermaid's `linkStyle N` addresses links by their order of
        # *definition in the whole diagram*, not just within this loop.
        # The terminal-node loop above already emitted `terminal_link_count`
        # `-->` links, so this loop's own link indices must start after
        # them -- otherwise every terminal-node link shifts all of these
        # indices and recursion/GO TO colors land on the wrong arrows.
        link_index = terminal_link_count
        for edge in report.edges:
            resolved = _resolve_visible_edge(
                edge, options, ids, unreachable_set, hidden_ids, skipped_arm_ids
            )
            if resolved is None:
                continue
            etype, src_id, tgt_id = resolved
            arrow, label_parts = self._edge_style(etype, edge, options)
            if label_parts:
                # Quoted (not bare) label text: an unquoted "(" or "["
                # inside a Mermaid `|label|` is read by the flowchart
                # lexer as the start of a node shape (PS / SQS tokens),
                # not literal text -- e.g. a PERFORM UNTIL edge's "(loop)"
                # suffix or a THRU edge's "[THRU n]" badge breaks parsing
                # without the quotes. _escape_mermaid_label additionally
                # neutralizes the "/</> that COBOL condition text can
                # carry into the label.
                label_text = _escape_mermaid_label(" ".join(label_parts))
                edge_str = f'    {src_id} {arrow}|"{label_text}"| {tgt_id}'
            else:
                edge_str = f"    {src_id} {arrow} {tgt_id}"
            lines.append(edge_str)

            if (
                etype in _PERFORM_EDGE_TYPE_VALUES
                and (edge.source, edge.target) in recursion_pairs
            ):
                link_styles.append(
                    f"    linkStyle {link_index} {_RECURSION_LINK_STYLE}"
                )
            elif etype in _GOTO_EDGE_TYPE_VALUES:
                link_styles.append(f"    linkStyle {link_index} {_GOTO_LINK_STYLE}")
            link_index += 1

        lines.extend(link_styles)

    @staticmethod
    def _node_label(node: FlowNode, options: FlowchartOptions) -> str:
        """Build the display label for a node, escaping Mermaid special chars."""
        # Mermaid labels inside [] / () don't need quoting but some chars must
        # be escaped.  We keep it simple: wrap in double-quotes when needed.
        name = node.key
        if options.show_statement_counts and node.statement_count > 0:
            label = f'"{name}\\n({node.statement_count} stmts)"'
        else:
            label = f'"{name}"'
        return label

    @staticmethod
    def _edge_style(
        etype: str,
        edge: FlowEdge,
        options: FlowchartOptions,
    ) -> tuple[str, list[str]]:
        """Return ``(arrow_str, label_parts)`` for a Mermaid edge."""
        # Arrow style
        if etype == "FALL_THROUGH":
            arrow = "-.->"
        elif etype in ("GOTO", "GOTO_DEPENDING", "ALTER"):
            arrow = "==>"
        else:
            arrow = "-->"

        label_parts: list[str] = []
        if options.show_edge_labels and etype in _VERBOSE_EDGE_TYPES:
            if etype in ("IF_THEN", "IF_ELSE", "EVALUATE_WHEN", "EVALUATE_WHEN_OTHER"):
                label_parts.append(edge.condition or _short_edge_label(etype))
            else:
                label_parts.append(_short_edge_label(etype))
        elif options.show_edge_labels and etype == "PERFORM" and edge.condition:
            label_parts.append(f"{_short_edge_label(etype)} UNTIL {edge.condition}")
        if edge.is_loop:
            label_parts.append("(loop)")
        if edge.thru_target and edge.range_members:
            label_parts.append(f"[THRU {len(edge.range_members)}]")

        return arrow, label_parts


# ---------------------------------------------------------------------------
# DOT (Graphviz) generator
# ---------------------------------------------------------------------------

# Colour palette (hex, no alpha)
_DOT_COLORS: dict[str, str] = {
    "entry": "#2d6a4f",
    "exit": "#c1121f",
    "unreachable": "#adb5bd",
    "external": "#6a0dad",
    "branch": "#ffd60a",
    "arm": "#caf0f8",
    "default": "#e9ecef",
}

_DOT_FONT_COLOR: dict[str, str] = {
    "entry": "white",
    "exit": "white",
    "unreachable": "#333333",
    "external": "white",
    "branch": "#333333",
    "arm": "#333333",
    "default": "#212529",
}


class DotFlowchartGenerator:
    """Generates a Graphviz DOT digraph from a flow report.

    The generated DOT can be rendered with ``dot -Tsvg``, ``dot -Tpng``, or
    any Graphviz-compatible tool.
    """

    def generate(
        self,
        report: ProgramFlowReport,
        options: FlowchartOptions | None = None,
    ) -> str:
        """Return the DOT source as a plain string.

        Parameters
        ----------
        report:
            The analysis result produced by
            :class:`~lucille.cobol.analysis.program_flow.ProgramFlowAnalyzer`.
        options:
            Display options.  Defaults to :class:`FlowchartOptions` defaults.
        """
        if options is None:
            options = FlowchartOptions()

        prog_name = report.program_name or "PROGRAM"
        # DOT identifiers must be quoted when they contain special chars
        quoted_name = self._dot_str(prog_name)

        lines: list[str] = [
            f"digraph {quoted_name} {{",
            "    rankdir=TB;",
            '    node [fontname="Courier New", fontsize=10, style=filled];',
            '    edge [fontname="Courier New", fontsize=9];',
            "",
        ]

        if not report.nodes and not report.external_calls:
            lines.append('    EMPTY [label="No procedures found"];')
            lines.append("}")
            return "\n".join(lines)

        unreachable_set = set(report.unreachable_nodes)
        hidden_ids = _hidden_ids(report, options, unreachable_set)
        ids = _IdAllocator.for_report(report)

        self._append_procedure_nodes(lines, report, options, ids, unreachable_set)
        self._append_terminal_nodes(lines, report, options, ids, unreachable_set)
        if options.show_external_calls:
            for target in _external_targets(report, hidden_ids):
                eid = ids.get("ext", target)
                fill = _DOT_COLORS["external"]
                fontcolor = _DOT_FONT_COLOR["external"]
                lines.append(
                    f"    {eid} [label={self._dot_str(target)}, shape=ellipse,"
                    f' fillcolor="{fill}", fontcolor="{fontcolor}"];'
                )
        skipped_arm_ids = self._append_branch_nodes(lines, report, ids, hidden_ids)
        lines.append("")
        self._append_edges(
            lines, report, options, ids, unreachable_set, hidden_ids, skipped_arm_ids
        )
        lines.append("}")
        return "\n".join(lines)

    def _append_procedure_nodes(
        self,
        lines: list[str],
        report: ProgramFlowReport,
        options: FlowchartOptions,
        ids: _IdAllocator,
        unreachable_set: set[str],
    ) -> None:
        for node in report.nodes:
            if not options.show_unreachable and node.key in unreachable_set:
                continue
            nid = ids.get("node", node.key)
            role = self._node_role(node, unreachable_set)
            fill = _DOT_COLORS[role]
            fontcolor = _DOT_FONT_COLOR[role]
            shape = "box" if node.procedure_type == "PARAGRAPH" else "ellipse"
            label = self._node_label_dot(node, options)
            lines.append(
                f"    {_dot_id(nid)} [label={label}, shape={shape},"
                f' fillcolor="{fill}", fontcolor="{fontcolor}"];'
            )

    def _append_terminal_nodes(
        self,
        lines: list[str],
        report: ProgramFlowReport,
        options: FlowchartOptions,
        ids: _IdAllocator,
        unreachable_set: set[str],
    ) -> None:
        for node in report.nodes:
            if not node.exit_statement_kind or not node.exit_statement_location:
                continue
            if not options.show_unreachable and node.key in unreachable_set:
                continue
            nid = ids.get("node", node.key)
            exit_id = ids.get("exit", node.key)
            # "@" (not a middle dot): keep emitted labels ASCII, matching the
            # Mermaid generator (see the encoding note on _short_edge_label).
            label = self._dot_str(
                f"{node.exit_statement_kind} @ {node.exit_statement_location.line}"
            )
            lines.append(
                f"    {exit_id} [label={label}, shape=doublecircle,"
                f' fillcolor="#1b1b1b", fontcolor="#c1121f"];'
            )
            lines.append(f"    {_dot_id(nid)} -> {exit_id};")

    def _append_branch_nodes(
        self,
        lines: list[str],
        report: ProgramFlowReport,
        ids: _IdAllocator,
        hidden_ids: set[str],
    ) -> set[str]:
        skipped_arm_ids: set[str] = set()
        for bn in report.branch_nodes:
            if bn.node_id in hidden_ids:
                continue
            bn_id = ids.get("node", bn.node_id)
            cond_label = self._dot_str(f"[{bn.branch_type}] {bn.condition_text}")
            fill = _DOT_COLORS["branch"]
            fontcolor = _DOT_FONT_COLOR["branch"]
            lines.append(
                f"    {bn_id} [label={cond_label}, shape=diamond,"
                f' fillcolor="{fill}", fontcolor="{fontcolor}"];'
            )
            for arm in bn.arms:
                if _is_empty_if_arm(bn.branch_type, arm):
                    skipped_arm_ids.add(arm.arm_id)
                    continue
                arm_id = ids.get("node", arm.arm_id)
                arm_text = _arm_summary_label(arm)
                if arm.summary and arm.statement_count > 1:
                    # Single-line "(+N more)" -- a "\n" here would collide
                    # with _dot_str's backslash escaping.
                    arm_text += f" (+{arm.statement_count - 1} more)"
                arm_label = self._dot_str(arm_text)
                afill = _DOT_COLORS["arm"]
                afontcolor = _DOT_FONT_COLOR["arm"]
                lines.append(
                    f"    {arm_id} [label={arm_label}, shape=box,"
                    f' fillcolor="{afill}", fontcolor="{afontcolor}"];'
                )
        return skipped_arm_ids

    def _append_edges(
        self,
        lines: list[str],
        report: ProgramFlowReport,
        options: FlowchartOptions,
        ids: _IdAllocator,
        unreachable_set: set[str],
        hidden_ids: set[str],
        skipped_arm_ids: set[str],
    ) -> None:
        recursion_pairs = _recursion_pairs(report)
        for edge in report.edges:
            resolved = _resolve_visible_edge(
                edge, options, ids, unreachable_set, hidden_ids, skipped_arm_ids
            )
            if resolved is None:
                continue
            etype, src_id, tgt_id = resolved
            attrs = self._edge_attrs(etype, edge, options)
            if (
                etype in _PERFORM_EDGE_TYPE_VALUES
                and (edge.source, edge.target) in recursion_pairs
            ):
                attrs["color"] = "#e0a800"
                attrs["style"] = "dashed"
            elif etype in _GOTO_EDGE_TYPE_VALUES:
                attrs["color"] = "#d6336c"
                attrs["style"] = "dashed"
            if attrs:
                attr_str = (
                    " ["
                    + ", ".join(f"{k}={self._dot_str(v)}" for k, v in attrs.items())
                    + "]"
                )
            else:
                attr_str = ""
            lines.append(f"    {_dot_id(src_id)} -> {_dot_id(tgt_id)}{attr_str};")

    # ------------------------------------------------------------------
    # Private helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _node_role(node: FlowNode, unreachable_set: set[str]) -> str:
        if node.is_entry_point:
            return "entry"
        if node.is_exit_point:
            return "exit"
        if node.key in unreachable_set:
            return "unreachable"
        return "default"

    @staticmethod
    def _dot_str(text: str) -> str:
        """Wrap *text* in double-quotes, escaping internal quotes."""
        escaped = text.replace("\\", "\\\\").replace('"', '\\"')
        return f'"{escaped}"'

    def _node_label_dot(self, node: FlowNode, options: FlowchartOptions) -> str:
        label = self._dot_str(node.key)
        if options.show_statement_counts and node.statement_count > 0:
            # The "\n" line break is DOT escape syntax and must reach the
            # output as-is: passed through _dot_str it became "\\n", which
            # Graphviz renders as a literal backslash followed by "n".
            label = f'{label[:-1]}\\n({node.statement_count} stmts)"'
        return label

    def _edge_attrs(
        self,
        etype: str,
        edge: FlowEdge,
        options: FlowchartOptions,
    ) -> dict[str, str]:
        attrs: dict[str, str] = {}

        # style
        if etype == "FALL_THROUGH":
            attrs["style"] = "dashed"
        elif etype in ("GOTO", "GOTO_DEPENDING", "ALTER"):
            attrs["penwidth"] = "2"
        if edge.is_loop:
            attrs["color"] = "darkorange"

        # label
        if options.show_edge_labels and etype in _VERBOSE_EDGE_TYPES:
            if etype in ("IF_THEN", "IF_ELSE", "EVALUATE_WHEN", "EVALUATE_WHEN_OTHER"):
                lbl = edge.condition or _short_edge_label(etype)
            else:
                lbl = _short_edge_label(etype)
            if edge.is_loop:
                lbl += " (loop)"
            attrs["label"] = lbl
        elif options.show_edge_labels and etype == "PERFORM" and edge.condition:
            lbl = f"{_short_edge_label(etype)} UNTIL {edge.condition}"
            if edge.is_loop:
                lbl += " (loop)"
            attrs["label"] = lbl
        elif edge.is_loop:
            attrs["label"] = "(loop)"

        if edge.thru_target and edge.range_members:
            n = len(edge.range_members)
            attrs["label"] = f"{attrs.get('label', '')} [THRU {n}]".strip()

        return attrs
