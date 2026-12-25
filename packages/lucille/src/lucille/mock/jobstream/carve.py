"""Route-minimized `.cut` unit-test carving (`lu mock carve`).

Turns a trace from `lu mock job --trace`, `lu mock app run --trace`, or a live
broker recording (:mod:`lucille.mock.runtime.broker`) into a compact,
standalone `.cut` unit test suite:

1. Groups loop passes by distinct paragraph route (reusing
   :func:`lucille.mock.jobstream.path_report.routes`), so a 300-record batch
   step with 3 distinct business routes carves into 3 readable `TESTCASE`s.
2. Pairs each route with its recorded boundary events (if supplied), emitting
   inline `ROWS` blocks when row counts are small or writing companion CSV
   files (`FROM CSV "..."`) above `max_inline_rows`.
3. Labels carved assertions with ``*> CHARACTERIZATION: carved from ...`` so
   `lu mock report` keeps them distinct from human-verified ``INTENT`` checks,
   and adds a `VERIFY PARAGRAPH` reachability check for each route's defining
   paragraph.
"""

from __future__ import annotations

import csv
import hashlib
import json
import logging
import os
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from lucille.core import atomic_write
from lucille.mock.jobstream.path_report import (
    Route,
    paragraphs,
    pass_routes,
    routes,
    squash,
)
from lucille.mock.runtime.broker import RecordedEvent, load_recording

logger = logging.getLogger(__name__)

DEFAULT_MAX_INLINE_ROWS = 10

_QUOTED_CATEGORIES = frozenset({"CALL", "SQL", "CICS", "DLI", "MQ"})
_ROWS_CATEGORIES = frozenset(
    {"SQL", "READ", "RETURN", "CALL", "MQ", "DLI", "CICS", "ACCEPT"}
)
_NUMERIC_RE = re.compile(r"^[+-]?\d+(?:\.\d+)?$")
_SAFE_SLUG_RE = re.compile(r"[^A-Za-z0-9_-]+")
_REPEATED_SUFFIX = " (repeated)"
_CALLED_PREFIX = "called program:"


@dataclass(frozen=True)
class CarvedRoute:
    """One unique execution route extracted from a step trace."""

    index: int
    passes: int
    route: Route
    defining_paragraph: str | None
    events: tuple[RecordedEvent, ...] = ()


@dataclass
class CarveResult:
    """Summary of a `carve_suite` run."""

    program_name: str
    cut_path: Path | None
    cut_text: str
    entry_paragraph: str
    source_label: str
    routes: list[CarvedRoute] = field(default_factory=list)
    csv_files: list[Path] = field(default_factory=list)
    #: The paragraph the cases PERFORM the entry THRU, when the entry
    #: falls through into the routes (None: a bare PERFORM reaches them).
    entry_thru: str | None = None
    #: What the carve could not settle from its inputs, for the reader.
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "program": self.program_name,
            "cut_path": str(self.cut_path) if self.cut_path else None,
            "entry_paragraph": self.entry_paragraph,
            "entry_thru": self.entry_thru,
            "notes": list(self.notes),
            "source_label": self.source_label,
            "route_count": len(self.routes),
            "routes": [
                {
                    "index": r.index,
                    "passes": r.passes,
                    "route": list(r.route),
                    "defining_paragraph": r.defining_paragraph,
                    "event_count": len(r.events),
                }
                for r in self.routes
            ],
            "csv_files": [str(p) for p in self.csv_files],
        }


def _clean_paragraph_name(raw: str) -> str | None:
    if raw.startswith(_CALLED_PREFIX):
        return None
    name = raw.removesuffix(_REPEATED_SUFFIX).strip()
    return name or None


def _defining_paragraph(route: Route, common: set[str]) -> str | None:
    cleaned = [p for p in (_clean_paragraph_name(r) for r in route) if p]
    if not cleaned:
        return None
    for para in reversed(cleaned):
        if para not in common:
            return para
    return cleaned[-1]


def _events_for_route(
    route: Route,
    recording: Sequence[RecordedEvent],
    passes: Sequence[Route] = (),
) -> tuple[RecordedEvent, ...]:
    """The recorded events of `route`. An event that names its loop pass
    (`RecordedEvent.pass_id`, 1 for the first pass) belongs to the route
    that pass took (`passes`, from `path_report.pass_routes`); any other
    goes to every route that runs its paragraph."""
    if not recording:
        return ()
    route_paras = {
        p.upper() for p in (_clean_paragraph_name(r) for r in route) if p is not None
    }
    tagged = [e for e in recording if e.paragraph or _pass_of(e, passes)]
    if not tagged:
        return tuple(recording)
    matched: list[RecordedEvent] = []
    for event in recording:
        taken = _pass_of(event, passes)
        if taken is not None:
            if taken == route:
                matched.append(event)
        elif event.paragraph and event.paragraph.upper() in route_paras:
            matched.append(event)
    return tuple(matched)


def _pass_of(event: RecordedEvent, passes: Sequence[Route]) -> Route | None:
    """The route of the loop pass `event` names, None when it names none
    (or one past the trace's passes)."""
    pass_id = event.pass_id
    if pass_id is None or not 1 <= pass_id <= len(passes):
        return None
    return passes[pass_id - 1]


def shared_event_paragraphs(carved: Sequence[CarvedRoute]) -> list[str]:
    """Paragraphs whose recorded events went to more than one route.

    A recorded event names the paragraph it ran in, not the loop pass, so
    where two routes both run a paragraph (the `READ-NEXT` every pass
    takes), each of them is given all of that paragraph's events: the
    recording cannot say which pass read which record. The carve says so
    rather than present those events as one route's own. An event that
    names its pass went to that pass's route alone and is not counted."""
    owners: dict[int, set[int]] = {}
    paragraph_of: dict[int, str] = {}
    for route in carved:
        for event in route.events:
            if event.paragraph:
                owners.setdefault(id(event), set()).add(route.index)
                paragraph_of[id(event)] = event.paragraph.upper()
    return sorted(
        {paragraph_of[key] for key, routes_ in owners.items() if len(routes_) > 1}
    )


def entry_thru(
    program_path: Path,
    entry: str,
    carved: Sequence[CarvedRoute],
    copybook_paths: Sequence[str] | None = None,
) -> tuple[str | None, list[str]]:
    """(the paragraph to PERFORM *entry* THRU, notes).

    A bare `PERFORM entry` returns at the end of that paragraph. When the
    entry falls through into the loop, as an initialization paragraph
    does, the routes' defining paragraphs never run under it and every
    `VERIFY PARAGRAPH ... WAS PERFORMED` fails. Then the case performs the
    entry THRU the program's last paragraph, the rule the scaffold uses
    for a main line that carries on (`main_line_thru`). A paragraph
    neither form reaches is named in a note. `copybook_paths`: where the
    program's COPY members are, so paragraphs a copybook brings in count
    (without them the program is read as it is)."""
    wanted = {r.defining_paragraph.upper() for r in carved if r.defining_paragraph}
    if not wanted:
        return None, []
    try:
        from lucille.cobol import parse_cobol
        from lucille.mock.analysis.flow_targets import (
            bare_name,
            normalize_flow_targets,
        )
        from lucille.mock.analysis.refusal._plans import program_last_paragraph
        from lucille.mock.analysis.refusal._reachability import _reachable_paragraphs

        text = _expanded(
            program_path.read_text(encoding="utf-8", errors="replace"),
            copybook_paths,
        )
        program = parse_cobol(text, filename=program_path.name).ast
        normalize_flow_targets(program)
        # A trace names a paragraph by its own name; one two SECTIONs share
        # is keyed `X OF S` here.
        bare = {
            bare_name(name.upper()) for name in _reachable_paragraphs(program, entry)[0]
        }
        if wanted <= bare:
            return None, []
        last = program_last_paragraph(program)
        if last is None:
            # No paragraph order to reason about (a stub, or a source the
            # parser could not order): keep the bare PERFORM and say nothing.
            return None, []
        if last.upper() != entry.upper():
            ranged = {
                bare_name(name.upper())
                for name in _reachable_paragraphs(program, entry, last)[0]
            }
            if wanted <= ranged:
                return last, []
            bare |= ranged
    except Exception:  # noqa: BLE001 - an unreadable program keeps the bare PERFORM
        logger.debug("carve: cannot work out the entry range", exc_info=True)
        return None, []
    missing = ", ".join(sorted(wanted - bare))
    return None, [
        f"PERFORM {entry} does not reach {missing}: the carved cases that "
        f"verify it will fail until their PERFORM names a paragraph that does"
    ]


def _expanded(text: str, copybook_paths: Sequence[str] | None) -> str:
    """`text` with its COPY members expanded from `copybook_paths` (as is
    without any)."""
    if not copybook_paths:
        return text
    from lucille.cobol.api import expand_copybooks

    return expand_copybooks(text, copybook_paths=list(copybook_paths)).expanded_source


def extract_carved_routes(
    trace: dict[str, Any],
    recording: Sequence[RecordedEvent] = (),
) -> tuple[str, list[CarvedRoute]]:
    """Return ``(entry_paragraph, carved_routes)`` from a statement trace JSON."""
    names = paragraphs(trace)
    start, loop, _end = routes(names)
    entry_raw = start[0] if start else (names[0] if names else "MAIN-PARA")
    entry = _clean_paragraph_name(entry_raw) or "MAIN-PARA"
    if not loop:
        single = squash(names) if names else (entry,)
        return entry, [
            CarvedRoute(
                index=1,
                passes=1,
                route=single,
                defining_paragraph=_defining_paragraph(single, set()),
                events=tuple(recording),
            )
        ]
    para_sets = [
        {p for p in (_clean_paragraph_name(r) for r in route) if p} for route, _ in loop
    ]
    common = set.intersection(*para_sets) if len(para_sets) > 1 else set()
    pass_order = pass_routes(names)
    carved: list[CarvedRoute] = []
    for idx, (route, passes) in enumerate(loop, start=1):
        carved.append(
            CarvedRoute(
                index=idx,
                passes=passes,
                route=route,
                defining_paragraph=_defining_paragraph(route, common),
                events=_events_for_route(route, recording, pass_order),
            )
        )
    return entry, carved


def _format_literal(value: str) -> str:
    # The whole value, spaces included: `" 123 "` unquoted would replay as
    # `MOVE 123`, which is not the text that was recorded.
    if _NUMERIC_RE.fullmatch(value):
        return value
    escaped = value.replace('"', '""')
    return f'"{escaped}"'


def _directive_target(category: str, key: str) -> str:
    cat = category.upper()
    if cat in _QUOTED_CATEGORIES:
        escaped = key.replace('"', '""')
        return f'{cat} "{escaped}"'
    return f"{cat} {key.upper()}"


def _write_csv_companion(
    csv_path: Path, columns: Sequence[str], rows: Sequence[dict[str, str]]
) -> None:
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    with csv_path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(columns))
        writer.writeheader()
        for row in rows:
            writer.writerow({col: row.get(col, "") for col in columns})


_IMPLICIT_EOF_CATEGORIES = frozenset({"SQL", "READ", "RETURN"})


def _rows_block_lines(
    cat: str,
    target: str,
    rows: Sequence[dict[str, str]],
    *,
    route_index: int,
    program_name: str,
    key: str,
    max_inline_rows: int,
    csv_dir: Path | None,
    cut_dir: Path | None,
    csv_files: list[Path],
) -> list[str]:
    lines = [f"    MOCK {target} ROWS"]
    if len(rows) > max_inline_rows and csv_dir is not None:
        # One file per mock: the category and a digest of the whole key
        # keep READ CUSTOMER and CALL "CUSTOMER" (or two keys with one
        # slug) apart, and `program_name` carries the suite's own name so
        # a second carved suite does not replace the first one's data.
        slug = _SAFE_SLUG_RE.sub("_", key).strip("_").lower()[:40] or "data"
        digest = hashlib.sha256(f"{cat}\0{key}".encode()).hexdigest()[:8]
        csv_path = csv_dir / (
            f"{program_name.lower()}-route{route_index}-{cat.lower()}-{slug}-{digest}.csv"
        )
        columns = list(dict.fromkeys(k for row in rows for k in row))
        _write_csv_companion(csv_path, columns, rows)
        csv_files.append(csv_path)
        rel = (
            os.path.relpath(csv_path, cut_dir).replace("\\", "/")
            if cut_dir is not None
            else csv_path.name
        )
        lines.append(f'        FROM CSV "{rel}"')
    else:
        for row in rows:
            assigns = ", ".join(
                f"{col.upper()} = {_format_literal(val)}" for col, val in row.items()
            )
            lines.append(f"        ( {assigns} )")
    if cat not in _IMPLICIT_EOF_CATEGORIES:
        term = ", ".join(
            f"{col.upper()} = {_format_literal(val)}" for col, val in rows[-1].items()
        )
        lines.append(f"        TERMINAL ( {term} )")
    lines.append("    END-MOCK")
    return lines


def _mock_block_lines(
    category: str,
    key: str,
    events: Sequence[RecordedEvent],
    *,
    route_index: int,
    program_name: str,
    max_inline_rows: int,
    csv_dir: Path | None,
    cut_dir: Path | None,
    csv_files: list[Path],
) -> list[str]:
    cat = category.upper()
    target = _directive_target(cat, key)
    rows = [e.outputs for e in events if e.outputs]
    use_rows = bool(rows) and (
        cat in _IMPLICIT_EOF_CATEGORIES or (cat in _ROWS_CATEGORIES and len(rows) > 1)
    )
    if use_rows:
        return _rows_block_lines(
            cat,
            target,
            rows,
            route_index=route_index,
            program_name=program_name,
            key=key,
            max_inline_rows=max_inline_rows,
            csv_dir=csv_dir,
            cut_dir=cut_dir,
            csv_files=csv_files,
        )
    lines = [f"    MOCK {target}"]
    if rows:
        for col, val in rows[0].items():
            lines.append(f"        MOVE {_format_literal(val)} TO {col.upper()}")
    lines.append("    END-MOCK")
    return lines


def _case_name(route: CarvedRoute) -> str:
    label = " > ".join(route.route[:4])
    if len(route.route) > 4:
        label += " > ..."
    suffix = "pass" if route.passes == 1 else "passes"
    full = f"route {route.index} ({route.passes} {suffix}): {label}"
    return full.replace('"', "'")[:120]


def _render_case(
    route: CarvedRoute,
    entry_paragraph: str,
    source_label: str,
    *,
    thru: str | None = None,
    shared: Sequence[str] = (),
    program_name: str,
    max_inline_rows: int,
    csv_dir: Path | None,
    cut_dir: Path | None,
    csv_files: list[Path],
) -> list[str]:
    lines = [f'TESTCASE "{_case_name(route)}"']
    grouped: dict[tuple[str, str], list[RecordedEvent]] = {}
    for ev in route.events:
        grouped.setdefault((ev.category.upper(), ev.key), []).append(ev)
    for (cat, key), evs in grouped.items():
        lines.extend(
            _mock_block_lines(
                cat,
                key,
                evs,
                route_index=route.index,
                program_name=program_name,
                max_inline_rows=max_inline_rows,
                csv_dir=csv_dir,
                cut_dir=cut_dir,
                csv_files=csv_files,
            )
        )
    lines.append(f"    PERFORM {entry_paragraph}" + (f" THRU {thru}" if thru else ""))
    own_shared = sorted(
        {e.paragraph.upper() for e in route.events if e.paragraph} & set(shared)
    )
    if own_shared:
        lines.append(
            f"    *> NOTE: the recording does not say which loop pass produced "
            f"the events of {', '.join(own_shared)};"
        )
        lines.append(
            "    *> every route that runs it is given all of them. Trim the "
            "rows to this route's own before relying on the case."
        )
    origin = source_label or "recorded trace"
    lines.append(
        f"    *> CHARACTERIZATION: carved from {origin} "
        f"(route {route.index}, {route.passes} pass(es))"
    )
    if route.defining_paragraph:
        lines.append(
            f"    VERIFY PARAGRAPH {route.defining_paragraph} WAS PERFORMED AT LEAST ONCE"
        )
    for (cat, key), evs in grouped.items():
        target = _directive_target(cat, key)
        count_spec = "ONCE" if len(evs) == 1 else f"{len(evs)} TIMES"
        lines.append(f"    VERIFY {target} WAS CALLED {count_spec}")
    return lines


def find_step_trace(
    trace_dir: Path, program_name: str
) -> tuple[Path, Path | None, str]:
    """Locate a program's `.trace.json` (and optional `.boundaries.json`) inside
    a `--trace` directory written by `lu mock job` / `lu mock app run`."""
    path_file = trace_dir / "path.json"
    if not path_file.is_file():
        raise ValueError(f"{trace_dir}: no path.json (run with --trace DIR first)")
    data = json.loads(path_file.read_text(encoding="utf-8"))
    wanted = program_name.upper()
    for step in data.get("steps") or []:
        if not isinstance(step, dict):
            continue
        if str(step.get("program") or "").upper() != wanted:
            continue
        trace_rel = step.get("trace")
        if not trace_rel:
            continue
        trace_path = trace_dir / str(trace_rel)
        if not trace_path.is_file():
            continue
        bounds = trace_path.with_name(
            trace_path.name.replace(".trace.json", ".boundaries.json")
        )
        label = f"{step.get('job', 'JOB')}.{step.get('step', 'STEP')}"
        return trace_path, (bounds if bounds.is_file() else None), label
    raise ValueError(f"{trace_dir}: no traced step found for program {wanted}")


def carve_suite(
    program_path: Path,
    trace: dict[str, Any],
    *,
    recording: Sequence[RecordedEvent] = (),
    source_label: str = "",
    output_path: Path | None = None,
    max_inline_rows: int = DEFAULT_MAX_INLINE_ROWS,
    copybook_paths: Sequence[str] | None = None,
) -> CarveResult:
    """Build a route-minimized `.cut` suite from *trace* and *recording*.

    When *output_path* is given, writes the `.cut` file (and any companion
    `FROM CSV` files under ``<output_path.parent>/carved-data/``).
    `copybook_paths`: where the program's COPY members are (`entry_thru`).
    """
    program_name = program_path.stem.upper()
    entry, carved_routes = extract_carved_routes(trace, recording)
    thru, notes = entry_thru(program_path, entry, carved_routes, copybook_paths)
    shared = shared_event_paragraphs(carved_routes)
    if shared:
        notes.append(
            f"the recording does not say which loop pass produced the events "
            f"of {', '.join(shared)}: each route that runs it was given all "
            f"of them"
        )
    cut_dir = output_path.parent.resolve() if output_path is not None else None
    csv_dir = (cut_dir / "carved-data") if cut_dir is not None else None
    prog_ref = (
        os.path.relpath(program_path.resolve(), cut_dir).replace("\\", "/")
        if cut_dir is not None
        else program_path.name
    )
    csv_files: list[Path] = []
    lines = [
        f'TESTSUITE "{program_name} (carved)"',
        f'PROGRAM "{prog_ref}"',
    ]
    for route in carved_routes:
        lines.append("")
        lines.extend(
            _render_case(
                route,
                entry,
                source_label,
                thru=thru,
                shared=shared,
                # The data files carry the suite file's name, so two suites
                # carved from one program keep their own.
                program_name=(output_path.stem if output_path else program_name),
                max_inline_rows=max_inline_rows,
                csv_dir=csv_dir,
                cut_dir=cut_dir,
                csv_files=csv_files,
            )
        )
    cut_text = "\n".join(lines) + "\n"
    if output_path is not None:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write.write_text(output_path, cut_text, newline="\n")
    return CarveResult(
        program_name=program_name,
        cut_path=output_path,
        cut_text=cut_text,
        entry_paragraph=entry,
        source_label=source_label,
        routes=carved_routes,
        csv_files=csv_files,
        entry_thru=thru,
        notes=notes,
    )


def carve_from_files(
    program_path: Path,
    *,
    trace_path: Path | None = None,
    trace_dir: Path | None = None,
    boundaries_path: Path | None = None,
    output_path: Path | None = None,
    max_inline_rows: int = DEFAULT_MAX_INLINE_ROWS,
    copybook_paths: Sequence[str] | None = None,
) -> CarveResult:
    """Load trace/boundary files (or resolve them from *trace_dir*) and carve."""
    source_label = ""
    if trace_path is None and trace_dir is not None:
        trace_path, auto_bounds, source_label = find_step_trace(
            trace_dir, program_path.stem
        )
        if boundaries_path is None:
            boundaries_path = auto_bounds
    if trace_path is None:
        raise ValueError("pass --trace FILE or --trace-dir DIR")
    if not trace_path.is_file():
        raise ValueError(f"trace file not found: {trace_path}")
    trace = json.loads(trace_path.read_text(encoding="utf-8"))
    if not isinstance(trace, dict):
        raise ValueError(f"{trace_path}: trace must be a JSON object")
    if not source_label:
        source_label = trace_path.name
    events: list[RecordedEvent] = []
    if boundaries_path is not None:
        if not boundaries_path.is_file():
            raise ValueError(f"boundaries file not found: {boundaries_path}")
        events = load_recording(boundaries_path)
    return carve_suite(
        program_path,
        trace,
        recording=events,
        source_label=source_label,
        output_path=output_path,
        max_inline_rows=max_inline_rows,
        copybook_paths=copybook_paths,
    )
