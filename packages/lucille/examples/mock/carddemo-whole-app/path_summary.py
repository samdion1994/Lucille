"""Summarise the traces `run.sh` recorded into one readable execution path.

Usage: python path_summary.py WORK_DIR > path.md

Reads WORK_DIR/record.json (the report of `lu mock app run`) and
WORK_DIR/traces/<PROGRAM>.trace.json (written by `lu mock run --trace-json`).
Prints the jobs and steps in the order they ran, then, for each traced
program, the distinct routes its main loop took and how many passes took each.
"""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

HOW = {"cobol": "COBOL, compiled and run", "utility": "emulated", "stub": "stubbed"}


def _squash(names: list[str]) -> tuple[str, ...]:
    """Fold a run of the same paragraph into one entry."""
    out: list[str] = []
    for name in names:
        if out and out[-1] in (name, name + " (repeated)"):
            out[-1] = name + " (repeated)"
        else:
            out.append(name)
    return tuple(out)


def _paragraphs(trace: dict) -> list[str]:
    main = Path(trace["programFile"]).stem
    names = []
    for entry in trace["path"]:
        if "paragraph" in entry:
            # An entry with a "file" ran in a program called for real.
            where = "" if "file" not in entry else "called program:"
            names.append(where + entry["paragraph"])
    return names if names else [main]


def _routes(names: list[str]) -> tuple[list[str], list[tuple[tuple[str, ...], int]], list[str]]:
    """Split a paragraph sequence into start, loop passes and end.

    The loop head is the first paragraph entered more than once; the end is
    the tail of paragraphs entered exactly once.
    """
    count = Counter(names)
    head = next((name for name in names if count[name] > 1), None)
    if head is None:
        return names, [], []
    first = names.index(head)
    start, body = names[:first], names[first:]
    cut = len(body)
    while cut and count[body[cut - 1]] == 1:
        cut -= 1
    body, end = body[:cut], body[cut:]
    passes: list[tuple[str, ...]] = []
    current: list[str] = []
    for name in body:
        if name == head and current:
            passes.append(_squash(current))
            current = []
        current.append(name)
    if current:
        passes.append(_squash(current))
    tally = Counter(passes)
    return start, [(route, tally[route]) for route in dict.fromkeys(passes)], end


def main(work: Path) -> None:
    report = json.loads((work / "record.json").read_text())
    print("# Execution path\n")
    print("## Jobs and steps, in the order they ran\n")
    print("| Job | Step | Program | How it ran | RC | Writes |")
    print("| --- | --- | --- | --- | --- | --- |")
    for job in report["jobs"]:
        for step in job["steps"]:
            print(
                f"| {job['name']} | {step['name']} | {step['program']} "
                f"| {HOW.get(step['kind'], step['kind'])} | {step.get('rc', '')} "
                f"| {', '.join(step.get('writes', []))} |"
            )
    for path in sorted((work / "traces").glob("*.trace.json")):
        trace = json.loads(path.read_text())
        names = _paragraphs(trace)
        start, routes, end = _routes(names)
        print(f"\n## {path.name.split('.')[0]}\n")
        print(f"{len(trace['path'])} trace entries, {len(names)} paragraph entries.\n")
        print("Start: " + " > ".join(_squash(start)) + "\n")
        if routes:
            print("| Passes | Route of one pass |\n| --- | --- |")
            for route, passes in routes:
                print(f"| {passes} | {' > '.join(route)} |")
        if end:
            print("\nEnd: " + " > ".join(_squash(end)))


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    main(Path(sys.argv[1]))
