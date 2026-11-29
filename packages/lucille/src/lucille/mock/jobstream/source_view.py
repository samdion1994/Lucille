"""The source pages `--trace DIR` writes: each traced program's own source
with the lines that ran marked, the way a test coverage report shows it.

For each COBOL step that left a trace, `DIR/<JOB>/<STEP>.<PROGRAM>.html`
shows the program's source, line by line:

* a line that ran, with the number of times it ran (from the step's trace,
  which records every statement executed on the original line numbers);
* a statement that did not run (from the step's coverage file);
* a decision some of whose outcomes were never taken, with the count of
  each outcome;
* every other line (comments, data descriptions, continuation lines) left
  unmarked.

`DIR/index.html` lists every step of the run in order and links the pages.

A statement written over several lines is marked on its first line only.
A program the step CALLs for real has no page yet: its trace entries do
not carry its own line numbers, so the index gives its totals only.

Every value that reaches a page goes through `html.escape`; the pages load
nothing from outside.
"""

from __future__ import annotations

import html
import json
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from lucille.core.lines import split_source_lines
from lucille.core.source_io import read_source

#: The page `write_source_views` writes in the trace folder.
INDEX_NAME = "index.html"

#: The entry paragraph the test harness adds; not the program's.
_HARNESS_ENTRY = "UT-ORIGINAL-ENTRY"

_HOW = {"cobol": "COBOL, compiled and run", "utility": "emulated", "stub": "stubbed"}

_CSS = """
:root { --bg:#ffffff; --fg:#1f2328; --dim:#6e7781; --line:#d0d7de;
  --ran:#dafbe1; --ran-bar:#2da44e; --miss:#ffebe9; --miss-bar:#cf222e;
  --part:#fff8c5; --part-bar:#bf8700; --link:#0969da; }
@media (prefers-color-scheme: dark) {
  :root { --bg:#0d1117; --fg:#e6edf3; --dim:#8b949e; --line:#30363d;
    --ran:#12261e; --ran-bar:#3fb950; --miss:#3c1618; --miss-bar:#f85149;
    --part:#352c0b; --part-bar:#d29922; --link:#58a6ff; } }
body { background:var(--bg); color:var(--fg); margin:0; padding:16px;
  font:14px/1.45 system-ui,-apple-system,"Segoe UI",sans-serif; }
h1 { font-size:20px; margin:0 0 4px; } h2 { font-size:16px; margin:20px 0 8px; }
p { margin:4px 0; } .dim { color:var(--dim); } a { color:var(--link); }
table { border-collapse:collapse; }
.steps td, .steps th { border:1px solid var(--line); padding:4px 8px;
  text-align:left; }
.wrap { overflow-x:auto; border:1px solid var(--line); border-radius:6px;
  margin-top:12px; }
.src { font:12.5px/1.5 ui-monospace,SFMono-Regular,Consolas,monospace;
  width:100%; }
.src td { padding:0 8px; white-space:pre; vertical-align:top; }
.src .n, .src .h { text-align:right; color:var(--dim); user-select:none; }
.src .n { border-left:4px solid transparent; }
.src .n a { color:inherit; text-decoration:none; }
tr.ran { background:var(--ran); } tr.ran .n { border-left-color:var(--ran-bar); }
tr.miss { background:var(--miss); } tr.miss .n { border-left-color:var(--miss-bar); }
tr.part { background:var(--part); } tr.part .n { border-left-color:var(--part-bar); }
.src .b { color:var(--dim); }
.key span { display:inline-block; padding:0 6px; margin-right:8px;
  border-left:4px solid; }
.key .ran { background:var(--ran); border-color:var(--ran-bar); }
.key .miss { background:var(--miss); border-color:var(--miss-bar); }
.key .part { background:var(--part); border-color:var(--part-bar); }
.paras a { margin-right:10px; white-space:nowrap; }
.paras a.never { color:var(--miss-bar); }
"""


def _e(value: Any) -> str:
    return html.escape("" if value is None else str(value), quote=True)


def _page(title: str, body: list[str]) -> str:
    return (
        '<!doctype html>\n<html lang="en"><head><meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f"<title>{_e(title)}</title>\n<style>{_CSS}</style></head>\n<body>\n"
        + "\n".join(body)
        + "\n</body></html>\n"
    )


def _load(path: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


@dataclass
class ProgramRun:
    """What one step's trace and coverage say of the program it ran."""

    source: Path | None = None
    #: line -> times a statement or paragraph on it ran.
    hits: Counter[int] = field(default_factory=Counter)
    #: Lines of statements that did not run.
    missed: set[int] = field(default_factory=set)
    #: line -> "true 301, false 0" for each decision on it.
    outcomes: dict[int, str] = field(default_factory=dict)
    #: Lines of decisions with an outcome never taken.
    partial: set[int] = field(default_factory=set)
    #: (name, line, hits) of each paragraph.
    paragraphs: list[tuple[str, int, int]] = field(default_factory=list)
    statements: tuple[int, int] = (0, 0)
    branches: tuple[int, int] = (0, 0)
    truncated: bool = False
    #: (program, statements covered, statements) of each program the step
    #: called for real.
    called: list[tuple[str, int, int]] = field(default_factory=list)

    def state(self, line: int) -> str:
        if line in self.hits:
            return "part" if line in self.partial else "ran"
        return "miss" if line in self.missed else ""


def _pair(section: Any) -> tuple[int, int]:
    if not isinstance(section, dict):
        return (0, 0)
    return (int(section.get("covered") or 0), int(section.get("total") or 0))


def _read_branches(run: ProgramRun, items: Any) -> None:
    for item in items or []:
        line = item.get("line")
        outcomes = item.get("outcomes") or []
        if not isinstance(line, int) or not outcomes:
            continue
        text = ", ".join(f"{o.get('label')} {o.get('hits', 0)}" for o in outcomes)
        kind = str(item.get("kind") or "")
        shown = f"{kind}: {text}" if kind else text
        run.outcomes[line] = (
            f"{run.outcomes[line]}; {shown}" if line in run.outcomes else shown
        )
        if not all(o.get("covered") for o in outcomes):
            run.partial.add(line)


def _read_coverage(run: ProgramRun, coverage: dict[str, Any] | None) -> None:
    programs = (coverage or {}).get("programs") or []
    for index, program in enumerate(p for p in programs if isinstance(p, dict)):
        covered, total = _pair(program.get("statements"))
        if index:
            run.called.append((str(program.get("programId")), covered, total))
            continue
        run.statements = (covered, total)
        run.branches = _pair(program.get("branches"))
        statements = program.get("statements") or {}
        run.missed = {
            u["line"]
            for u in statements.get("uncovered") or []
            if isinstance(u.get("line"), int)
        }
        _read_branches(run, (program.get("branches") or {}).get("items"))
        run.paragraphs = [
            (str(p.get("name")), int(p.get("line") or 0), int(p.get("hits") or 0))
            for p in (program.get("paragraphs") or {}).get("items") or []
            if p.get("name") != _HARNESS_ENTRY
        ]


def program_run(
    trace: dict[str, Any] | None, coverage: dict[str, Any] | None
) -> ProgramRun:
    """The run of a step's own program, from its trace and coverage files
    (either may be missing). Trace entries with a `file` ran in a called
    program and are left out: they do not carry that program's lines."""
    run = ProgramRun()
    if trace is not None:
        if trace.get("programFile"):
            run.source = Path(str(trace["programFile"]))
        run.truncated = bool(trace.get("truncated"))
        for entry in trace.get("path") or []:
            if isinstance(entry, dict) and "file" not in entry:
                line = entry.get("line")
                if isinstance(line, int):
                    run.hits[line] += 1
    _read_coverage(run, coverage)
    return run


def _percent(pair: tuple[int, int]) -> str:
    covered, total = pair
    return f"{covered} of {total} ({100 * covered // total}%)" if total else "none"


def _source_rows(lines: list[str], run: ProgramRun) -> list[str]:
    rows = []
    for number, text in enumerate(lines, start=1):
        state = run.state(number)
        hits = f"{run.hits[number]}x" if number in run.hits else ""
        note = run.outcomes.get(number)
        branch = f'  <span class="b">[{_e(note)}]</span>' if note else ""
        css = f' class="{state}"' if state else ""
        rows.append(
            f'<tr id="L{number}"{css}><td class="n"><a href="#L{number}">{number}</a>'
            f'</td><td class="h">{hits}</td><td>{_e(text.rstrip())}{branch}</td></tr>'
        )
    return rows


def _paragraph_links(run: ProgramRun) -> list[str]:
    if not run.paragraphs:
        return []
    links = []
    for name, line, hits in run.paragraphs:
        if not line:
            continue
        css = "" if hits else ' class="never"'
        links.append(f'<a href="#L{line}"{css}>{_e(name)} {hits}x</a>')
    return ["<h2>Paragraphs</h2>", '<p class="paras">' + "\n".join(links) + "</p>"]


def source_page(step: dict[str, Any], run: ProgramRun, lines: list[str]) -> str:
    """The page for one step: `lines` (the program's source) marked with
    what `run` says ran."""
    title = f"{step.get('job')} {step.get('step')}: {step.get('program')}"
    source = run.source.name if run.source else ""
    body = [
        f'<p><a href="../{INDEX_NAME}">All steps</a></p>',
        f"<h1>{_e(step.get('program'))}</h1>",
        f'<p class="dim">Job {_e(step.get("job"))}, step {_e(step.get("step"))}'
        f" · {_e(source)} · return code {_e(step.get('rc'))}</p>",
        f"<p>Statements that ran: {_percent(run.statements)}."
        f" Decision outcomes taken: {_percent(run.branches)}.</p>",
        '<p class="key"><span class="ran">ran (times in the second column)</span>'
        '<span class="miss">statement that did not run</span>'
        '<span class="part">decision with an outcome never taken</span></p>',
    ]
    if run.truncated:
        body.append(
            "<p>The trace was cut short (too long): lines after the cut"
            " show as not run.</p>"
        )
    for name, covered, total in run.called:
        body.append(
            f'<p class="dim">Calls {_e(name)} for real: {_percent((covered, total))}'
            " of its statements ran (no source page for a called program yet).</p>"
        )
    body += _paragraph_links(run)
    body += [
        '<div class="wrap"><table class="src">',
        *_source_rows(lines, run),
        "</table></div>",
    ]
    return _page(title, body)


def _index_row(step: dict[str, Any], run: ProgramRun | None) -> str:
    kind = str(step.get("kind") or "")
    program = _e(step.get("program"))
    ran = ""
    if step.get("source"):
        program = f'<a href="{_e(step["source"])}">{program}</a>'
    if run is not None and run.statements[1]:
        ran = _percent(run.statements)
    cells = [
        _e(step.get("job")),
        _e(step.get("step")),
        program,
        _e(_HOW.get(kind, kind)),
        _e(step.get("status")),
        _e(step.get("rc")),
        ran,
    ]
    return "<tr>" + "".join(f"<td>{cell}</td>" for cell in cells) + "</tr>"


def write_source_views(folder: Path, path: dict[str, Any]) -> Path:
    """Write a source page for each step of `path` (what `path.json`
    holds) that has a trace, name it in the step as `source` (relative to
    `folder`), and write `folder/index.html`; the index's path. A step
    whose source cannot be read gets no page."""
    steps = [s for s in path.get("steps") or [] if isinstance(s, dict)]
    rows = []
    for step in steps:
        run = None
        if step.get("trace"):
            trace_file = folder / str(step["trace"])
            coverage = (
                _load(folder / str(step["coverage"])) if step.get("coverage") else None
            )
            run = program_run(_load(trace_file), coverage)
            lines = _source_lines(run.source)
            if lines is not None:
                target = trace_file.with_name(
                    trace_file.name.removesuffix(".trace.json") + ".html"
                )
                target.write_text(
                    source_page(step, run, lines), encoding="utf-8", newline="\n"
                )
                step["source"] = target.relative_to(folder).as_posix()
        rows.append(_index_row(step, run))
    body = [
        "<h1>What ran</h1>",
        '<p class="dim">Every job and step in the order it ran. A program name'
        " that is a link opens its source with the lines that ran marked.</p>",
        '<table class="steps"><tr><th>Job</th><th>Step</th><th>Program</th>'
        "<th>How it ran</th><th>Status</th><th>RC</th><th>Statements that ran</th></tr>",
        *rows,
        "</table>",
    ]
    index = folder / INDEX_NAME
    index.write_text(_page("What ran", body), encoding="utf-8", newline="\n")
    return index


def _source_lines(source: Path | None) -> list[str] | None:
    if source is None:
        return None
    try:
        return split_source_lines(read_source(source))
    except OSError:
        return None
