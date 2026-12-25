"""The readable execution path `--trace DIR` writes as `DIR/path.md`.

`path.json` lists every step in run order and names each COBOL step's
trace file (every statement executed). This module folds them into one
page: the jobs and steps in the order they ran, then, for each traced
program, the distinct routes its main loop took through its paragraphs
and how many passes took each.

The loop is found from the trace alone: its head is the first paragraph
entered more than once, and the end is the tail of paragraphs entered
exactly once. A program with no repeated paragraph has one route.
"""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from typing import Any

#: The file `write_readable_path` writes, next to `path.json`.
READABLE_NAME = "path.md"

_HOW = {"cobol": "COBOL, compiled and run", "utility": "emulated", "stub": "stubbed"}
_REPEATED = " (repeated)"
#: A paragraph of a program the step CALLs for real.
_CALLED = "called program:"

Route = tuple[str, ...]


def squash(names: list[str]) -> Route:
    """`names` with a run of the same paragraph folded into one entry."""
    out: list[str] = []
    for name in names:
        if out and out[-1] in (name, name + _REPEATED):
            out[-1] = name + _REPEATED
        else:
            out.append(name)
    return tuple(out)


def paragraphs(trace: dict[str, Any]) -> list[str]:
    """The paragraphs a step's trace entered, in order. An entry with a
    `file` ran in a program the step called for real."""
    names = []
    for entry in trace.get("path") or []:
        if isinstance(entry, dict) and entry.get("paragraph"):
            where = _CALLED if "file" in entry else ""
            names.append(where + str(entry["paragraph"]))
    return names


def _passes(body: list[str], head: str) -> list[Route]:
    passes: list[Route] = []
    current: list[str] = []
    for name in body:
        if name == head and current:
            passes.append(squash(current))
            current = []
        current.append(name)
    if current:
        passes.append(squash(current))
    return passes


def pass_routes(names: list[str]) -> list[Route]:
    """The route of each pass of the loop `routes` finds, in the order the
    passes ran (pass 1 first); empty when there is no loop."""
    count = Counter(names)
    head = next((name for name in names if count[name] > 1), None)
    if head is None:
        return []
    body = names[names.index(head) :]
    cut = len(body)
    while cut and count[body[cut - 1]] == 1:
        cut -= 1
    return _passes(body[:cut], head)


def routes(names: list[str]) -> tuple[list[str], list[tuple[Route, int]], list[str]]:
    """(start, [(route of one pass of the loop, passes that took it)], end)
    of a paragraph sequence; the routes in the order they first ran."""
    count = Counter(names)
    head = next((name for name in names if count[name] > 1), None)
    if head is None:
        return names, [], []
    first = names.index(head)
    start, body = names[:first], names[first:]
    cut = len(body)
    while cut and count[body[cut - 1]] == 1:
        cut -= 1
    passes = _passes(body[:cut], head)
    tally = Counter(passes)
    return start, [(route, tally[route]) for route in dict.fromkeys(passes)], body[cut:]


def _steps_table(steps: list[dict[str, Any]]) -> list[str]:
    out = [
        "## Jobs and steps, in the order they ran",
        "",
        "| Job | Step | Program | How it ran | Status | RC |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for step in steps:
        kind = str(step.get("kind") or "")
        rc = "" if step.get("rc") is None else step["rc"]
        out.append(
            f"| {step.get('job')} | {step.get('step')} | {step.get('program')} "
            f"| {_HOW.get(kind, kind)} | {step.get('status') or ''} | {rc} |"
        )
    return out


def _program_section(step: dict[str, Any], trace: dict[str, Any]) -> list[str]:
    names = paragraphs(trace)
    start, loop, end = routes(names)
    entries = len(trace.get("path") or [])
    out = [
        "",
        f"## {step.get('job')}, step {step.get('step')}: {step.get('program')}",
        "",
        f"{entries} trace entries, {len(names)} paragraph entries."
        f" Every statement: `{step['trace']}`.",
    ]
    if step.get("source"):
        out += [
            "",
            f"The source with the lines that ran marked: [{step['source']}]({step['source']}).",
        ]
    for called in step.get("called") or []:
        out += [
            "",
            f"It calls {called.get('program')} for real:"
            f" [{called.get('source')}]({called.get('source')}).",
        ]
    if start:
        out += ["", "Start: " + " > ".join(squash(start))]
    if loop:
        out += ["", "| Passes | Route of one pass |", "| --- | --- |"]
        out += [f"| {passes} | {' > '.join(route)} |" for route, passes in loop]
    if end:
        out += ["", "End: " + " > ".join(squash(end))]
    return out


def readable_path(path: dict[str, Any], folder: Path) -> str:
    """The page for `path` (what `path.json` holds), reading each COBOL
    step's trace file from `folder`. A trace that cannot be read is named
    as such in its section instead of failing the page."""
    steps = [s for s in path.get("steps") or [] if isinstance(s, dict)]
    out = ["# Execution path", "", *_steps_table(steps)]
    for step in steps:
        if not step.get("trace"):
            continue
        try:
            trace = json.loads((folder / step["trace"]).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            trace = None
        if not isinstance(trace, dict):
            out += [
                "",
                f"## {step.get('job')}, step {step.get('step')}: {step.get('program')}",
                "",
                f"No trace was written (`{step['trace']}`).",
            ]
            continue
        out += _program_section(step, trace)
    return "\n".join(out) + "\n"


def write_readable_path(folder: Path, path: dict[str, Any]) -> Path:
    target = folder / READABLE_NAME
    target.write_text(readable_path(path, folder), encoding="utf-8", newline="\n")
    return target
