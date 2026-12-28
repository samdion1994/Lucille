"""Whole-graph post-passes for program flow analysis.

Runs after statement scanning: implicit fall-through edges between
sequential paragraphs, branch convergence nodes, and reachability from the
entry points.
"""

from collections import deque

from .edges import GOTO_EDGE_TYPES, INTERNAL_EDGE_TYPES, PERFORM_EDGE_TYPES
from .models import BranchNode, FlowEdge, FlowEdgeType, FlowNode


def build_fall_through_edges(
    nodes: dict[str, FlowNode],
    edges: list[FlowEdge],
    ordered_procedures: list[str],
    terminating_paragraphs: set[str],
    exit_section_procedures: dict[str, str] | None = None,
    section_ends: dict[str, str] | None = None,
    sections_entered: set[str] | None = None,
    declarative_sections: set[str] | None = None,
    entry_points: list[str] | None = None,
    branch_parents: dict[str, str] | None = None,
) -> None:
    """Build fall-through edges between sequential paragraphs.

    In COBOL, when a paragraph finishes without a GO TO or STOP RUN,
    execution falls through to the next paragraph. This adds those
    implicit edges unless the paragraph ends with a terminator.

    A procedure in *exit_section_procedures* leaves its section by ``EXIT
    SECTION``: control goes to the end of the section, skipping the rest of
    it. When the section keeps running there -- it is fallen into (an
    incoming fall-through edge), or is in *sections_entered* (the entry
    point, an ENTRY, or a GO TO / ALTER / CICS HANDLE landing in it from
    outside) -- it gets a fall-through edge to the procedure after the
    section's last member (*section_ends*). A section that is only
    PERFORMed returns to its performer, so it gets no onward edge.

    A section in *declarative_sections* (a DECLARATIVES USE procedure)
    returns to the runtime when it ends: control never flows out of it,
    into the next declarative section or past END DECLARATIVES into the
    main code (#533). Its last member, and an EXIT SECTION in it, get no
    fall-through edge.

    Given *entry_points* (the first procedure and every ENTRY), a procedure
    control only ever reaches by PERFORM, as the last procedure of the
    performed range, gets no fall-through edge either: when it ends, control
    returns to the performer (see :func:`_sequential_procedures`). Without
    it, every paragraph that does not stop falls through, as before.
    """
    exits = exit_section_procedures or {}
    ends = section_ends or {}
    entered = sections_entered or set()
    declarative = declarative_sections or set()
    declarative_ends = {ends.get(section, section) for section in declarative}
    position = {name: i for i, name in enumerate(ordered_procedures)}
    falls_on = (
        None
        if entry_points is None
        else _sequential_procedures(
            nodes,
            edges,
            ordered_procedures,
            terminating_paragraphs,
            entry_points,
            ends,
            entered,
            declarative,
            exits,
            branch_parents or {},
        )
    )
    fallen_into: set[str] = set()
    for i in range(len(ordered_procedures) - 1):
        current = ordered_procedures[i]
        next_proc = ordered_procedures[i + 1]

        node = nodes.get(current)
        if not node:
            continue

        section = exits.get(current)
        if section is not None:
            if section in declarative:
                continue
            end = position.get(ends.get(section, section))
            if (
                end is not None
                and end + 1 < len(ordered_procedures)
                and (section in entered or section in fallen_into)
            ):
                successor = ordered_procedures[end + 1]
                fallen_into.add(successor)
                edges.append(
                    FlowEdge(
                        source=current,
                        target=successor,
                        edge_type=FlowEdgeType.FALL_THROUGH,
                        location=node.location,
                    )
                )
            continue

        # Skip if any of the paragraph's own TOP-LEVEL statements is an
        # unconditional terminator (STOP RUN, GOBACK, EXIT PROGRAM, or a
        # bare non-DEPENDING GO TO) -- see ProcedureScanner's
        # _is_terminator, which populates terminating_paragraphs. Once such
        # a statement is reached it always fires, so anything physically
        # written after it in the same paragraph is itself unreachable and
        # doesn't change whether the paragraph falls through -- checking
        # only the last statement would miss a mid-paragraph terminator.
        # Deliberately does NOT use node.has_stop_run/has_goback/
        # has_exit_program: those are set whenever the recursive statement
        # walk encounters one ANYWHERE, including nested inside an
        # IF/EVALUATE arm where it only fires conditionally -- the same
        # class of bug this function's GO TO handling fixes.
        if current in terminating_paragraphs:
            continue
        if current in declarative_ends:
            continue
        if falls_on is not None and current not in falls_on:
            continue

        fallen_into.add(next_proc)
        edges.append(
            FlowEdge(
                source=current,
                target=next_proc,
                edge_type=FlowEdgeType.FALL_THROUGH,
                location=node.location,
            )
        )


def _performed_range_info(
    edges: list[FlowEdge],
    position: dict[str, int],
    section_ends: dict[str, str],
) -> tuple[set[str], dict[str, set[str]], dict[str, str], list[tuple[int, int]]]:
    """Collect THRU range ends/starts, performed-section exits, and spans."""
    range_ends: set[str] = set()
    range_starts: dict[str, set[str]] = {}
    section_exits: dict[str, str] = {}
    spans: set[tuple[int, int]] = set()
    for edge in edges:
        if edge.edge_type not in PERFORM_EDGE_TYPES or edge.target not in position:
            continue
        start = position[edge.target]
        raw_end = edge.thru_target or edge.target
        last_name = section_ends.get(raw_end, raw_end)
        last = position.get(last_name)
        if last is None or last < start:
            continue
        spans.add((start, last))
        if edge.thru_target is not None:
            range_ends.add(last_name)
            range_starts.setdefault(last_name, set()).add(edge.target)
        if last_name != raw_end:
            section_exits[last_name] = raw_end
    return range_ends, range_starts, section_exits, sorted(spans)


def _inside_range_to(
    end: str,
    source: str,
    position: dict[str, int],
    range_starts: dict[str, set[str]],
) -> bool:
    """Whether *source* lies inside some THRU range closing on *end*."""
    end_pos = position.get(end)
    src_pos = position.get(source)
    if end_pos is None or src_pos is None:
        return True
    for start in range_starts.get(end, ()):
        start_pos = position.get(start)
        if start_pos is None or start_pos <= src_pos <= end_pos:
            return True
    return False


def _jumps_out_of_a_range(
    target: str,
    source: str,
    position: dict[str, int],
    spans: list[tuple[int, int]],
) -> bool:
    """Whether a jump from *source* to *target* leaves a performed span."""
    tgt_pos = position.get(target)
    src_pos = position.get(source)
    if tgt_pos is None or src_pos is None:
        return False
    for start_pos, stop_pos in spans:
        if start_pos > src_pos:
            break
        if src_pos <= stop_pos < tgt_pos:
            return True
    return False


def _stays_in_a_range(
    target: str,
    source: str,
    position: dict[str, int],
    range_ends: set[str],
    range_starts: dict[str, set[str]],
    spans: list[tuple[int, int]],
) -> bool:
    """Whether a GO TO from *source* to *target* stays inside one THRU range."""
    tgt_pos = position.get(target)
    src_pos = position.get(source)
    if tgt_pos is None or src_pos is None:
        return False
    low, high = min(src_pos, tgt_pos), max(src_pos, tgt_pos)
    holds = any(
        (end_pos := position.get(end)) is not None
        and end_pos >= high
        and any(
            (start_pos := position.get(start)) is not None and start_pos <= low
            for start in range_starts.get(end, ())
        )
        for end in range_ends
    )
    return holds and not _jumps_out_of_a_range(target, source, position, spans)


def _goto_frees_target(
    edge: FlowEdge,
    src: str,
    free: set[str],
    sections_entered: set[str],
    position: dict[str, int],
    range_ends: set[str],
    range_starts: dict[str, set[str]],
    section_exits: dict[str, str],
    spans: list[tuple[int, int]],
) -> bool:
    """Whether a GOTO-family edge lets control keep falling through after its target."""
    tgt = edge.target
    if tgt in section_exits:
        sec = section_exits[tgt]
        return sec in sections_entered or sec in free
    written = edge.edge_type in (FlowEdgeType.GOTO, FlowEdgeType.GOTO_DEPENDING)
    if tgt in range_ends:
        if not written:
            return edge.edge_type == FlowEdgeType.SQL_WHENEVER and src in free
        return (
            src in free
            or not _inside_range_to(tgt, src, position, range_starts)
            or _jumps_out_of_a_range(tgt, src, position, spans)
        )
    if not written:
        return True
    return src in free or not _stays_in_a_range(
        tgt, src, position, range_ends, range_starts, spans
    )


def _propagate_free_forward(
    ordered_procedures: list[str],
    terminating_paragraphs: set[str],
    declarative_ends: set[str],
    exit_section_procedures: dict[str, str],
    section_ends: dict[str, str],
    sections_entered: set[str],
    declarative_sections: set[str],
    position: dict[str, int],
    free: set[str],
    reachable: set[str],
) -> None:
    """Propagate *free* (and *reachable*) forward through non-terminating procedures."""
    for index, name in enumerate(ordered_procedures[:-1]):
        if name not in free:
            continue
        sec = exit_section_procedures.get(name)
        if sec is not None:
            if sec not in declarative_sections and (
                sec in sections_entered or sec in free
            ):
                end_pos = position.get(section_ends.get(sec, sec))
                if end_pos is not None and end_pos + 1 < len(ordered_procedures):
                    succ = ordered_procedures[end_pos + 1]
                    free.add(succ)
                    reachable.add(succ)
            continue
        if name in terminating_paragraphs or name in declarative_ends:
            continue
        nxt = ordered_procedures[index + 1]
        free.add(nxt)
        reachable.add(nxt)


def _walk_performed_range(
    start: int,
    last: int,
    ordered_procedures: list[str],
    terminating_paragraphs: set[str],
    declarative_ends: set[str],
    exit_section_procedures: dict[str, str],
    section_ends: dict[str, str],
    free: set[str],
    jump_targets: set[str],
    reachable: set[str],
    in_range: set[str],
) -> None:
    """Walk a performed range in source order, stopping at unconditional terminators.

    Mirrors ``DeadCodeAnalyzer._mark_thru_ranges``: an intermediate paragraph
    bypassed by an unconditional ``GO TO`` / terminator (with no other jump
    landing in it) is neither added to *reachable* nor given a fall-through
    edge into the next paragraph.
    """
    live = True
    section_exited = False
    for idx in range(start, last + 1):
        name = ordered_procedures[idx]
        resumes = section_exited and name in section_ends
        if resumes:
            section_exited = False
        reached = live or resumes or name in free or name in jump_targets
        if reached:
            reachable.add(name)
            if name in exit_section_procedures:
                section_exited = True
        can_fall = (
            reached
            and name not in terminating_paragraphs
            and name not in exit_section_procedures
            and name not in declarative_ends
        )
        if can_fall and idx < last:
            in_range.add(name)
        live = can_fall


def _initial_free_procedures(
    nodes: dict[str, FlowNode],
    ordered_procedures: list[str],
    entry_points: list[str],
    section_ends: dict[str, str],
    declarative_sections: set[str],
    position: dict[str, int],
) -> set[str]:
    """Procedures reachable freely at the start (entries and declaratives)."""
    free: set[str] = {p for p in entry_points if p in position}
    for name in ordered_procedures:
        node = nodes.get(name)
        if node is not None and node.is_declarative:
            free.add(name)
    for section in declarative_sections:
        first_at = position.get(section)
        last_at = position.get(section_ends.get(section, section))
        if first_at is not None and last_at is not None:
            free.update(ordered_procedures[first_at : last_at + 1])
    return free


def _ranges_by_name(
    edges: list[FlowEdge],
    position: dict[str, int],
    section_ends: dict[str, str],
    ordered_procedures: list[str],
) -> dict[str, list[tuple[int, int]]]:
    """Every performed range, keyed by the procedures it spans.

    A name that becomes free or a jump target later re-walks the ranges
    holding it (``_walk_performed_range`` reads both sets).
    """
    by_name: dict[str, list[tuple[int, int]]] = {}
    for edge in edges:
        if edge.edge_type not in PERFORM_EDGE_TYPES or edge.target not in position:
            continue
        start = position[edge.target]
        raw_end = edge.thru_target or edge.target
        last = position.get(section_ends.get(raw_end, raw_end))
        if last is None or last < start:
            continue
        for idx in range(start, last + 1):
            by_name.setdefault(ordered_procedures[idx], []).append((start, last))
    return by_name


def _mark_ranges(
    dirty: set[tuple[int, int]],
    ranges_by_name: dict[str, list[tuple[int, int]]],
    names: set[str],
) -> None:
    """Add to *dirty* every range holding one of *names*."""
    for name in names:
        dirty.update(ranges_by_name.get(name, ()))


def _expand_reachable_edges(
    by_source: dict[str, list[FlowEdge]],
    ordered_procedures: list[str],
    terminating_paragraphs: set[str],
    declarative_ends: set[str],
    exit_section_procedures: dict[str, str],
    section_ends: dict[str, str],
    sections_entered: set[str],
    position: dict[str, int],
    range_ends: set[str],
    range_starts: dict[str, set[str]],
    section_exits: dict[str, str],
    spans: list[tuple[int, int]],
    free: set[str],
    jump_targets: set[str],
    reachable: set[str],
    in_range: set[str],
    sources: list[str],
    ranges_to_walk: set[tuple[int, int]],
) -> None:
    """Propagate PERFORM and GOTO-family edges from *sources*.

    Performed ranges are collected in *ranges_to_walk* rather than walked
    here, so the caller can walk each range once per round.
    """
    for src in sources:
        for edge in by_source.get(src, ()):
            if edge.edge_type in PERFORM_EDGE_TYPES:
                start = position[edge.target]
                raw_end = edge.thru_target or edge.target
                last = position.get(section_ends.get(raw_end, raw_end))
                reachable.add(edge.target)
                if last is not None and last >= start:
                    ranges_to_walk.add((start, last))
            elif edge.edge_type in GOTO_EDGE_TYPES:
                reachable.add(edge.target)
                jump_targets.add(edge.target)
                if _goto_frees_target(
                    edge,
                    src,
                    free,
                    sections_entered,
                    position,
                    range_ends,
                    range_starts,
                    section_exits,
                    spans,
                ):
                    free.add(edge.target)


def _sequential_procedures(
    nodes: dict[str, FlowNode],
    edges: list[FlowEdge],
    ordered_procedures: list[str],
    terminating_paragraphs: set[str],
    entry_points: list[str],
    section_ends: dict[str, str],
    sections_entered: set[str],
    declarative_sections: set[str],
    exit_section_procedures: dict[str, str],
    branch_parents: dict[str, str],
) -> set[str]:
    """The procedures whose end can run on into the next procedure.

    A PERFORM of ``A`` (``THRU C``) returns to its performer at the end of
    ``C`` (of ``A`` without THRU; of a section's last member when the range
    ends on a section): only reachable, non-terminating members of ``A`` up to
    the procedure before that end fall through *because of* the PERFORM. Any
    procedure control can also reach otherwise -- the entry point or an ENTRY,
    a DECLARATIVES procedure, or a GO TO / ALTER / CICS HANDLE / SQL WHENEVER
    target from a reachable procedure that is not merely an in-range jump
    inside a PERFORM THRU or performed section -- falls through as well,
    matching ``DeadCodeAnalyzer``'s runtime-accurate fall-through semantics.
    """
    position = {name: i for i, name in enumerate(ordered_procedures)}
    declarative_ends = {section_ends.get(s, s) for s in declarative_sections}
    range_ends, range_starts, section_exits, spans = _performed_range_info(
        edges, position, section_ends
    )
    by_source: dict[str, list[FlowEdge]] = {}
    for edge in edges:
        src = branch_parents.get(edge.source, edge.source)
        if src in position and edge.target in position:
            by_source.setdefault(src, []).append(edge)

    free = _initial_free_procedures(
        nodes,
        ordered_procedures,
        entry_points,
        section_ends,
        declarative_sections,
        position,
    )
    reachable: set[str] = set(free)
    jump_targets: set[str] = set()
    in_range: set[str] = set()
    ranges_by_name = _ranges_by_name(edges, position, section_ends, ordered_procedures)
    dirty_sources: set[str] = set(reachable)
    dirty_ranges: set[tuple[int, int]] = set()
    while True:
        before = (len(reachable), len(free), len(in_range), len(jump_targets))
        prev_free = set(free)
        prev_reachable = set(reachable)
        _propagate_free_forward(
            ordered_procedures,
            terminating_paragraphs,
            declarative_ends,
            exit_section_procedures,
            section_ends,
            sections_entered,
            declarative_sections,
            position,
            free,
            reachable,
        )
        new_free = free - prev_free
        new_reachable = reachable - prev_reachable
        dirty_sources |= new_free | new_reachable
        _mark_ranges(dirty_ranges, ranges_by_name, new_free)
        if dirty_sources:
            prev_jump = set(jump_targets)
            _expand_reachable_edges(
                by_source,
                ordered_procedures,
                terminating_paragraphs,
                declarative_ends,
                exit_section_procedures,
                section_ends,
                sections_entered,
                position,
                range_ends,
                range_starts,
                section_exits,
                spans,
                free,
                jump_targets,
                reachable,
                in_range,
                list(dirty_sources),
                dirty_ranges,
            )
            dirty_sources = reachable - prev_reachable
            new_jump = jump_targets - prev_jump
            dirty_sources |= new_jump
            _mark_ranges(dirty_ranges, ranges_by_name, new_jump)
        for start, last in dirty_ranges:
            _walk_performed_range(
                start,
                last,
                ordered_procedures,
                terminating_paragraphs,
                declarative_ends,
                exit_section_procedures,
                section_ends,
                free,
                jump_targets,
                reachable,
                in_range,
            )
        dirty_ranges.clear()
        dirty_sources |= reachable - prev_reachable
        if (len(reachable), len(free), len(in_range), len(jump_targets)) == before:
            break

    return free | in_range


def compute_convergence_nodes(
    edges: list[FlowEdge], branch_nodes: list[BranchNode]
) -> None:
    """Set convergence_node on each branch decision.

    The convergence node is the paragraph that execution reaches after all
    arms of the branch complete.  For the common case this is the paragraph
    that follows the branch's parent procedure in source order (i.e. the
    target of the parent's FALL_THROUGH edge).  Called after
    :func:`build_fall_through_edges` so those edges are already present.
    """
    fall_through: dict[str, str] = {}
    for edge in edges:
        if edge.edge_type == FlowEdgeType.FALL_THROUGH:
            fall_through[edge.source] = edge.target
    for bn in branch_nodes:
        bn.convergence_node = fall_through.get(bn.parent_proc)


def find_unreachable_nodes(
    nodes: dict[str, FlowNode],
    edges: list[FlowEdge],
    ordered_procedures: list[str],
    entry_points: list[str],
) -> list[str]:
    """Find nodes not reachable from any entry point via internal edges.

    Uses breadth-first search from all known entry points. Nodes that
    cannot be reached are returned as unreachable, in source order.

    Intermediate members of ``PERFORM ... THRU`` and SORT/MERGE ranges are
    reached through their runtime ``FALL_THROUGH`` and ``GO TO`` edges rather
    than blindly via ``range_members``, so a paragraph bypassed by an
    unconditional ``GO TO`` or terminator inside a THRU range is reported
    unreachable (matching ``DeadCodeAnalyzer``).
    """
    adj: dict[str, list[str]] = {name: [] for name in nodes}
    for edge in edges:
        if edge.edge_type in INTERNAL_EDGE_TYPES and edge.source in adj:
            if edge.target in nodes:
                adj[edge.source].append(edge.target)

    reachable: set[str] = set()
    queue: deque[str] = deque(entry_points)

    while queue:
        node = queue.popleft()
        if node in reachable or node not in nodes:
            continue
        reachable.add(node)
        for neighbor in adj.get(node, []):
            if neighbor not in reachable:
                queue.append(neighbor)

    return [name for name in ordered_procedures if name not in reachable]
