"""The Markdown pages of ``lu docs``, worded from a :class:`~.book.Book`.

:func:`build` returns every page by its path under the output folder:
``index.md``, ``programs/<NAME>.md``, ``jobs/<NAME>.md`` and the
cross-references of :mod:`~.xref` (``data.md``, ``copybooks.md``).

- A program page: what its header comment says it is for, the stored
  summary, a diagram of its direct neighbours, what starts it, what it calls
  and what calls it, its copybooks, the tables, datasets, files and IMS
  segments it reads and writes, its business rules with their lines, then
  size, complexity, reach, tests and risk.
- A job page: a diagram of its steps and the datasets passing through them,
  the steps in order with what each runs, the datasets each step reads and
  writes, and the CICS transactions it defines.
- The index: what was scanned, a diagram of a small checkout, the online
  transactions with the program each starts, every job, every program by
  directory, then what the scan could not read whole, grouped by reason.

A page says so when its source was not read whole or changed after the
scan. Pages carry no date (the index does), only the first characters of
the source's hash, so a page changes only when what it says does.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from typing import Any

from lucille.workspace.docs import diagrams, xref
from lucille.workspace.docs.book import Book, Link, Member
from lucille.workspace.docs.markdown import (
    COPYBOOKS_PAGE,
    DATA_PAGE,
    MARKER,
    STEP_DATA,
    command_use,
    data_use,
    is_step_data,
    listed,
    nav,
)
from lucille.workspace.docs.markdown import code as _code
from lucille.workspace.docs.markdown import count as _count
from lucille.workspace.docs.markdown import href as _href
from lucille.workspace.docs.markdown import ref as _ref
from lucille.workspace.docs.markdown import table as _table
from lucille.workspace.floorplan.purpose import purpose

#: Entry points listed on a program page before "+N more".
ENTRIES_LISTED = 12
#: Files a reason under "Not read whole" names before "+N more".
FILES_LISTED = 20

_LANGUAGES = {
    "cobol": "COBOL",
    "pl1": "PL/I",
    "asm": "assembler",
    "rexx": "REXX",
    "jcl": "JCL",
}
_ENTRY_KINDS = {
    "cics_program": "CICS programs no scanned definition starts",
    "ims_transaction": "IMS transactions",
    "mq_listener": "MQ listeners",
    "program_entry": "Programs with an ENTRY point",
}
_ENTRY_KIND = {
    "batch_job": "job",
    "cics_transaction": "CICS transaction",
    "cics_program": "CICS program",
    "ims_transaction": "IMS transaction",
    "mq_listener": "MQ listener",
    "program_entry": "ENTRY point in",
}
_UNRESOLVED = {
    "system": "system",
    "builtin_proc": "IBM-supplied",
    "unresolved": "not in the scan",
}
_TEST_RESULTS = {
    "passed": "the last run passed",
    "failed": "the last run failed",
    "stale": "the last run is older than the code",
    "not_run": "never run",
}

#: The cross-reference pages, written beside the index when they list
#: anything.
ROOT_PAGES = (DATA_PAGE, COPYBOOKS_PAGE)

__all__ = ["MARKER", "ROOT_PAGES", "build", "index_page", "job_page", "program_page"]


def _lines_of(links: list[Link]) -> str:
    found = sorted({link.line for link in links if link.line})
    return ", ".join(str(line) for line in found)


def _purpose(book: Book, member: Member) -> str:
    if book.root is None or member.synthetic:
        return ""
    return purpose(book.root, member.path, member.language, member.name)


def _summary(book: Book, member: Member) -> str:
    """The stored summary without its leading name and without the "not
    read whole" sentence, which the page shows as a warning."""
    text = book.summaries.get(member.id, "")
    text = text.partition(" Not read whole (")[0]
    text = text.partition(": ")[2] or text
    return text[:1].upper() + text[1:]


def _warnings(book: Book, member: Member) -> list[str]:
    lines = []
    if member.status != "ok":
        why = f": {member.error}" if member.error else ""
        lines.append(
            f"> **Not read whole** ({member.status}{why}). "
            "This page may miss part of what the source does."
        )
    state = book.stale.get(member.path)
    if state:
        lines.append(
            f"> **The source was {state} after the scan.** "
            "Run `lu scan` and `lu docs` again."
        )
    return [*lines, ""] if lines else []


_MD_BLOCK_START = re.compile(r"^([#\-*+_=~`]|\d+[.)](?=\s))")


def _safe_ai_prose(text: str) -> str:
    """Escape raw HTML and leading Markdown block syntax in AI-generated prose."""
    clean = " ".join(text.split())
    clean = clean.replace("<", "&lt;").replace(">", "&gt;")
    clean = clean.replace("```", "\\`\\`\\`").replace("~~~", "\\~\\~\\~")
    return _MD_BLOCK_START.sub(r"\\\1", clean)


def _ai_label(engine: str, model: str | None) -> str:
    raw = f"{engine} / {model}" if model else engine
    return " ".join(raw.replace("`", "").split())


def _ai_overview(book: Book, member: Member) -> list[str]:
    found = book.enrichments.get(member.id)
    if found is None or not found.summary:
        return []
    who = _ai_label(found.engine, found.model)
    return [
        "## Plain-language overview",
        "",
        f"> *AI-generated from scanned facts (`{who}`, content `{member.sha[:12]}`).*",
        "",
        _safe_ai_prose(found.summary),
        "",
    ]


def _head(book: Book, member: Member, what: str) -> list[str]:
    lines = [MARKER, "", f"# {member.name}", "", f"*{what} · `{member.path}`*", ""]
    said = _purpose(book, member)
    if said:
        lines += [f"> {said}", ""]
    summary = _summary(book, member)
    if summary:
        lines += [summary, ""]
    lines += _warnings(book, member)
    return lines + _ai_overview(book, member)


def _foot(book: Book, member: Member) -> list[str]:
    return [
        "---",
        "",
        f"{nav(book, member.page)} · written by `lu docs` from "
        f"`{member.path}` as scanned (content `{member.sha[:12]}`).",
        "",
    ]


def _grouped(links: Iterable[Link], key: Callable[[Link], object]) -> list[list[Link]]:
    groups: dict[object, list[Link]] = {}
    for link in links:
        groups.setdefault(key(link), []).append(link)
    return list(groups.values())


def _target(book: Book, page: str, link: Link) -> str:
    label = _ref(book, page, link.target_id, link.target)
    note = _UNRESOLVED.get(link.resolution)
    return f"{label} ({note})" if note else label


# -- program pages ---------------------------------------------------------


def _direct_starts(book: Book, member: Member) -> tuple[list[str], set[object]]:
    """The lines for what runs a program directly, and what they name (the
    files of the jobs, the names of the transactions)."""
    lines: list[str] = []
    named: set[object] = set()
    runs = [link for link in book.into.get(member.id, ()) if link.type == "executes"]
    for group in _grouped(runs, lambda r: (r.source, r.source_kind, r.source_name)):
        link = group[0]
        starter = book.members[link.source]
        if link.source_kind == "transaction":
            named.add(link.source_name)
            lines.append(
                f"- Started by CICS transaction {_code(link.source_name)} "
                f"(defined in {_ref(book, member.page, starter.id, starter.path)})"
            )
            continue
        named.add(link.source)
        steps = sorted({str(r.detail["step"]) for r in group if r.detail.get("step")})
        where = f", step {', '.join(_code(s) for s in steps)}" if steps else ""
        label = _ref(book, member.page, starter.id, link.source_name or starter.name)
        lines.append(f"- Run by {starter.kind} {label}{where}")
    return lines, named


def _started(book: Book, member: Member) -> list[str]:
    lines, named = _direct_starts(book, member)
    for entry in book.entries_of.get(member.id, ()):
        kind = _ENTRY_KIND.get(entry.kind, entry.kind)
        lines.append(f"- It is an entry point itself ({kind} {_code(entry.name)})")
    reached = [
        entry
        for entry in book.reached_by.get(member.id, ())
        if entry.file_id not in named | {member.id} and entry.name not in named
    ]
    by_kind: dict[str, list[str]] = {}
    for entry in reached:
        kind = _ENTRY_KIND.get(entry.kind, entry.kind)
        by_kind.setdefault(kind, []).append(
            _ref(book, member.page, entry.file_id, entry.name)
        )
    for kind, refs in by_kind.items():
        plural = kind if kind.endswith(" in") else kind + ("s" if len(refs) > 1 else "")
        lines.append(
            f"- Reached through other programs from {plural} "
            f"{listed(refs, ENTRIES_LISTED)}"
        )
    return ["## What starts it", "", *lines, ""] if lines else []


def _how_called(link: Link) -> str:
    command = link.detail.get("cics_command")
    how = f"CICS {command}" if command else "CALL"
    return how + (" (name in a variable)" if link.detail.get("is_dynamic") else "")


def _calls(book: Book, member: Member) -> list[str]:
    calls = [link for link in book.out.get(member.id, ()) if link.type == "calls"]
    rows = [
        (_target(book, member.page, group[0]), _how_called(group[0]), _lines_of(group))
        for group in _grouped(
            calls, lambda link: (link.target, link.target_id, _how_called(link))
        )
    ]
    if not rows:
        return []
    return ["## Calls", "", *_table(("Program", "How", "Lines"), rows)]


def _called_by(book: Book, member: Member) -> list[str]:
    callers = [link for link in book.into.get(member.id, ()) if link.type == "calls"]
    rows = []
    for group in _grouped(callers, lambda link: (link.source, _how_called(link))):
        source = book.members[group[0].source]
        label = _ref(book, member.page, source.id, source.name)
        rows.append((label, _how_called(group[0]), _lines_of(group)))
    if not rows:
        return []
    return ["## Called by", "", *_table(("Program", "How", "Lines"), rows)]


_SCREEN_HOW = {"sends_map": "sends", "receives_map": "receives"}


def _all_lines(link: Link) -> str:
    lines = link.detail.get("lines") or ([link.line] if link.line else [])
    return ", ".join(str(line) for line in lines)


def _screens(book: Book, member: Member) -> list[str]:
    """The mapsets a CICS program sends and receives, and the transactions
    it starts next (the scan's ``sends_map``, ``receives_map`` and
    ``starts_transaction`` rows)."""
    out: list[str] = []
    maps = [link for link in book.out.get(member.id, ()) if link.type in _SCREEN_HOW]
    rows = [
        (
            _target(book, member.page, link),
            ", ".join(_code(m) for m in link.detail.get("maps") or ()),
            _SCREEN_HOW[link.type],
            _all_lines(link),
        )
        for link in maps
    ]
    if rows:
        out += ["## Screens", "", *_table(("Mapset", "Maps", "How", "Lines"), rows)]
    starts = [
        link for link in book.out.get(member.id, ()) if link.type == "starts_transaction"
    ]
    nxt = [
        (
            _target(book, member.page, link),
            f"CICS {link.detail.get('cics_command', '')} TRANSID"
            + (" (name in a variable)" if link.detail.get("is_dynamic") else ""),
            _all_lines(link),
        )
        for link in starts
    ]
    if nxt:
        out += [
            "## Next transaction",
            "",
            *_table(("Transaction", "How", "Lines"), nxt),
        ]
    return out


def _see(book: Book, member: Member, page: str, text: str) -> list[str]:
    if page not in book.extra_pages:
        return []
    return [f"{text}: [{page}]({_href(member.page, page)}).", ""]


def _copybooks(book: Book, member: Member) -> list[str]:
    rows = []
    includes = [
        link
        for link in book.out.get(member.id, ())
        if link.type == "includes" and link.target_kind == "copybook"
    ]
    for group in _grouped(includes, lambda link: (link.target, link.target_id)):
        first = group[0]
        found = book.members.get(first.target_id) if first.target_id else None
        where = _code(found.path) if found else _UNRESOLVED.get(first.resolution, "")
        rows.append((_code(first.target), where, _lines_of(group)))
    if not rows:
        return []
    see = _see(book, member, COPYBOOKS_PAGE, "What else includes each copybook")
    return ["## Copybooks", "", *_table(("Copybook", "File", "Lines"), rows), *see]


def _data_detail(link: Link) -> str:
    detail = link.detail
    if link.target_kind == "dataset":
        parts = [("job", "job"), ("step", "step"), ("dd_name", "DD")]
        return ", ".join(
            f"{word} {detail[key]}" for key, word in parts if key in detail
        )
    if detail.get("ddname"):
        return f"DD {detail['ddname']}"
    return ""


def _data(book: Book, member: Member) -> list[str]:
    used: dict[tuple[str, str], tuple[list[str], list[str]]] = {}
    for link in book.out.get(member.id, ()):
        use = data_use(link)
        if use is None:
            continue
        hows, details = used.setdefault((use[0], link.target), ([], []))
        if use[1] not in hows:
            hows.append(use[1])
        detail = _data_detail(link)
        if detail and detail not in details:
            details.append(detail)
    rows = [
        (_code(name), what, " and ".join(hows), "; ".join(details))
        for (what, name), (hows, details) in sorted(used.items())
    ]
    if not rows:
        return []
    head = ("Name", "Kind", "Use", "Where")
    see = _see(book, member, DATA_PAGE, "What else reads and writes these")
    return ["## Data it reads and writes", "", *_table(head, rows), *see]


def _rules(book: Book, member: Member) -> list[str]:
    enrichment = book.enrichments.get(member.id)
    plain_rules = enrichment.rules if enrichment is not None else {}
    rows: list[tuple[object, ...]] = []
    for idx, rule in enumerate(book.rules.get(member.id, ())):
        where = rule["paragraph"]
        if rule["copybook"]:
            where = f"{where} (copybook {rule['copybook']})".strip()
        if plain_rules:
            rows.append(
                (
                    rule["text"],
                    _safe_ai_prose(plain_rules.get(idx, "")),
                    rule["kind"],
                    rule["line"] or "",
                    where,
                )
            )
        else:
            rows.append((rule["text"], rule["kind"], rule["line"] or "", where))
    if not rows:
        return []
    if plain_rules and enrichment is not None:
        enriched_head = ("Rule", "Plain English", "Kind", "Line", "Where")
        who = _ai_label(enrichment.engine, enrichment.model)
        note = f"*Plain-language descriptions generated by AI (`{who}`) from the scanned rules.*"
        return ["## Business rules", "", *_table(enriched_head, rows), note, ""]
    head = ("Rule", "Kind", "Line", "Where")
    return ["## Business rules", "", *_table(head, rows)]


def _size(m: dict[str, Any]) -> list[str]:
    if not m.get("lines"):
        return []
    return [
        f"- Size: {m['lines']:,} lines ({m['code_lines']:,} of code), "
        f"about {m['tokens']:,} tokens to read whole"
    ]


def _complexity(m: dict[str, Any]) -> list[str]:
    if m.get("max_complexity") is None:
        return []
    lines = [
        f"- Complexity: highest {m['max_complexity']} in one paragraph, total "
        f"{m['total_complexity']}, {_count(m['paragraphs'], 'paragraph')}"
    ]
    if m.get("statements") is not None:
        lines[0] += (
            f", {m['statements']} statements, {m['gotos']} GO TO, {m['alters']} ALTER"
        )
        unused = []
        if m["dead_paragraphs"]:
            unused.append(
                f"{_count(m['dead_paragraphs'], 'paragraph')} nothing performs"
            )
        if m["unused_fields"]:
            unused.append(f"{_count(m['unused_fields'], 'field')} nothing uses")
        if unused:
            lines.append("- Unused: " + ", ".join(unused))
    return lines


def _reach(m: dict[str, Any]) -> list[str]:
    if m.get("blast_programs") is None:
        return []
    return [
        f"- Reach: a change here reaches {_count(m['blast_programs'], 'program')}, "
        f"{_count(m['blast_jobs'], 'job')} and "
        f"{_count(m['blast_entry_points'], 'entry point')}"
    ]


def _tests(book: Book, member: Member, m: dict[str, Any]) -> list[str]:
    lines = []
    tests = book.tests.get(member.id)
    if tests:
        result = _TEST_RESULTS.get(tests["result"], tests["result"])
        if tests["passed"] or tests["failed"]:
            result += f" ({tests['passed']} passed, {tests['failed']} failed)"
        lines.append(
            f"- Tests: {_count(tests['suites'], 'suite')}, "
            f"{_count(tests['cases'], 'case')}, {result}"
        )
    elif m.get("risk") is not None:
        lines.append("- Tests: none")
    if m.get("risk") is not None:
        reasons = "; ".join(book.risk_reasons.get(member.id, []))
        why = f": {reasons}" if reasons else ""
        lines.append(f"- Risk: {m['risk']} of 100 ({m['risk_level']}){why}")
    return lines


def _measures(book: Book, member: Member) -> list[str]:
    m = book.measures.get(member.id)
    if not m:
        return []
    lines = [*_size(m), *_complexity(m), *_reach(m), *_tests(book, member, m)]
    return ["## Measures", "", *lines, ""] if lines else []


def program_page(book: Book, member: Member) -> str:
    """The page of a program or exec."""
    language = _LANGUAGES.get(member.language, member.language)
    lines = _head(book, member, f"{language} {member.kind}")
    lines += diagrams.program_chart(book, member)
    for section in (
        _started,
        _calls,
        _called_by,
        _screens,
        _copybooks,
        _data,
        _rules,
    ):
        lines += section(book, member)
    lines += _measures(book, member)
    return "\n".join(lines + _foot(book, member))


# -- job pages -------------------------------------------------------------


def _steps(book: Book, member: Member) -> list[str]:
    rows = []
    for number, run in enumerate(book.runs(member.id), 1):
        link = run.link
        step = _code(link.detail.get("step", ""))
        what = _target(book, member.page, link)
        if run.launcher:
            what += f", through {_code(run.launcher.target)}"
        rows.append((number, step, what, link.line or ""))
    if not rows:
        return []
    return ["## Steps", "", *_table(("#", "Step", "Runs", "Line"), rows)]


def _step_use(book: Book, member: Member, link: Link) -> str:
    """How a step uses a dataset: what its program does with the DD when
    the scan matched one (a DISP of SHR does not say a file is only read),
    else what the DISP says."""
    by_command = command_use(link)
    if by_command:
        return by_command
    hows = book.dd_uses(member).get(
        (str(link.detail.get("step", "")), str(link.detail.get("ddname", "")))
    )
    if not hows:
        return STEP_DATA[link.type]
    return " and ".join(how for how in ("reads", "writes") if how in hows)


def _step_data(book: Book, member: Member) -> list[str]:
    rows = []
    steps = book.steps(member.id)
    order = {run.detail.get("step"): at for at, run in enumerate(steps)}
    links = [link for link in book.out.get(member.id, ()) if is_step_data(link)]
    # Job-level DDs first, then each step's in the order the steps run.
    last = len(steps)

    def place(link: Link) -> int:
        step = link.detail.get("step")
        return order.get(step, last) if step else -1

    links.sort(key=place)
    for link in links:
        detail = link.detail
        name = _code(link.target) + (" (temporary)" if detail.get("temporary") else "")
        disp = _code(detail["disp"]) if detail.get("disp") else ""
        step = _code(detail.get("step", "")) if detail.get("step") else "job"
        use = _step_use(book, member, link)
        dd = detail.get("ddname", "") or str(detail.get("command") or "")
        rows.append((step, dd, name, use, disp))
    if not rows:
        return []
    head = ("Step", "DD", "Dataset", "Use", "DISP")
    see = _see(book, member, DATA_PAGE, "What else reads and writes these")
    return ["## Datasets", "", *_table(head, rows), *see]


def _procs(book: Book, member: Member) -> list[str]:
    procs = [
        link
        for link in book.out.get(member.id, ())
        if link.type == "includes" and link.target_kind in ("proc", "include")
    ]
    names = []
    for group in _grouped(procs, lambda link: (link.target, link.target_id)):
        first = group[0]
        found = book.members.get(first.target_id) if first.target_id else None
        where = _code(found.path) if found else _UNRESOLVED.get(first.resolution, "")
        names.append(f"- {_code(first.target)}" + (f" ({where})" if where else ""))
    return ["## Procedures it uses", "", *names, ""] if names else []


def _defines(book: Book, member: Member) -> list[str]:
    rows = [
        (_code(link.source_name), _target(book, member.page, link), link.line or "")
        for link in book.out.get(member.id, ())
        if link.type == "executes" and link.source_kind == "transaction"
    ]
    if not rows:
        return []
    head = ("Transaction", "Program", "Line")
    return ["## CICS transactions it defines", "", *_table(head, rows)]


def job_page(book: Book, member: Member) -> str:
    """The page of a job."""
    lines = _head(book, member, "Batch job")
    lines += diagrams.job_chart(book, member)
    for section in (_steps, _step_data, _procs, _defines):
        lines += section(book, member)
    return "\n".join(lines + _foot(book, member))


# -- index -----------------------------------------------------------------


def _line_for(book: Book, member: Member) -> str:
    """What the index says a member is for: its header comment, else its
    stored summary, else its AI-enriched overview when ``--enrich`` ran."""
    base = _purpose(book, member) or _summary(book, member)
    if base:
        return base
    enrichment = book.enrichments.get(member.id)
    return _safe_ai_prose(enrichment.summary) if enrichment is not None else ""


def _not_whole(book: Book) -> list[str]:
    """The files not read whole, grouped by reason: one missing IBM
    copybook is one line, not one per program including it."""
    reasons: dict[str, list[str]] = {}
    for member in sorted(book.members.values(), key=lambda m: m.path):
        if member.status != "ok" and not member.synthetic:
            why = f"{member.status}: {member.error}" if member.error else member.status
            reasons.setdefault(why, []).append(_code(member.path))
    lines = [
        f"- {why} ({_count(len(paths), 'file')}): {listed(paths, FILES_LISTED)}"
        for why, paths in sorted(reasons.items(), key=lambda item: -len(item[1]))
    ]
    lines += [
        f"- {_code(path)} was {state} after the scan"
        for path, state in sorted(book.stale.items())
    ]
    if not lines:
        return []
    intro = "What the pages may miss, and why. Each page concerned says so too."
    return ["## Needs attention", "", intro, "", *lines, ""]


def _transactions(book: Book) -> list[str]:
    rows = []
    found = [e for e in book.entry_points if e.kind == "cics_transaction"]
    for entry in sorted(found, key=lambda e: e.name):
        started = [
            link
            for link in book.out.get(entry.file_id or -1, [])
            if link.type == "executes"
            and link.source_kind == "transaction"
            and link.source_name == entry.name
        ]
        program = book.members.get(started[0].target_id or -1) if started else None
        name = _target(book, "index.md", started[0]) if started else ""
        rows.append(
            (_code(entry.name), name, _line_for(book, program) if program else "")
        )
    if not rows:
        return []
    head = ("Transaction", "Starts", "What it does")
    return ["## Online transactions", "", *_table(head, rows)]


def _jobs_index(book: Book) -> list[str]:
    rows = [
        (_ref(book, "index.md", m.id, m.name), _line_for(book, m), _code(m.path))
        for m in book.paged("jobs")
    ]
    if not rows:
        return []
    return ["## Jobs", "", *_table(("Job", "What it does", "File"), rows)]


def _program_row(book: Book, member: Member) -> tuple[object, ...]:
    m = book.measures.get(member.id) or {}
    risk = f"{m['risk']} {m['risk_level']}" if m.get("risk") is not None else ""
    return (
        _ref(book, "index.md", member.id, member.name),
        _line_for(book, member),
        m.get("lines") or "",
        risk,
    )


def _programs_index(book: Book) -> list[str]:
    folders: dict[str, list[Member]] = {}
    for member in book.paged("programs"):
        folders.setdefault(member.path.rpartition("/")[0], []).append(member)
    if not folders:
        return []
    lines = ["## Programs", ""]
    head = ("Program", "What it does", "Lines", "Risk")
    for folder in sorted(folders):
        rows = [_program_row(book, member) for member in folders[folder]]
        lines += [f"### {_code(folder or '.')}", "", *_table(head, rows)]
    return lines


def _entries_index(book: Book) -> list[str]:
    lines = []
    for kind, title in _ENTRY_KINDS.items():
        found = [e for e in book.entry_points if e.kind == kind]
        if not found:
            continue
        refs = [_ref(book, "index.md", e.file_id, e.name) for e in found]
        lines.append(f"- {title} ({len(found)}): {', '.join(refs)}")
    return ["## Other ways in", "", *lines, ""] if lines else []


def _contents(book: Book) -> list[str]:
    links = []
    if DATA_PAGE in book.extra_pages:
        links.append(
            f"- [Data]({DATA_PAGE}): every dataset, table and file, with what "
            "reads it and what writes it"
        )
    if COPYBOOKS_PAGE in book.extra_pages:
        links.append(
            f"- [Copybooks]({COPYBOOKS_PAGE}): every copybook, with what includes it"
        )
    return [*links, ""] if links else []


def _scanned(book: Book) -> str:
    programs, jobs = book.paged("programs"), book.paged("jobs")
    where = f" of `{book.root.name}`" if book.root is not None else ""
    real_files = [member for member in book.members.values() if not member.synthetic]
    partial = sum(member.status != "ok" for member in real_files)
    text = (
        f"{_count(len(programs), 'program')} and {_count(len(jobs), 'job')}{where}, "
        f"from {_count(len(real_files), 'file')} scanned "
        f"{book.scanned_at or 'at an unknown time'} by Lucille {book.version}. "
        "Every page is written from the scan database: run `lu docs` again "
        "after a change."
    )
    if partial:
        text += (
            f" {_count(partial, 'file')} could not be read whole: see "
            "[Needs attention](#needs-attention)."
        )
    return text


def index_page(book: Book) -> str:
    """``index.md``."""
    lines = [MARKER, "", "# Application documentation", "", _scanned(book), ""]
    lines += _contents(book)
    lines += diagrams.overview_chart(book)
    for section in (
        _transactions,
        _jobs_index,
        _programs_index,
        _entries_index,
        _not_whole,
    ):
        lines += section(book)
    return "\n".join(lines)


def build(book: Book) -> dict[str, str]:
    """Every page by its path under the output folder (module doc)."""
    extras = {
        DATA_PAGE: xref.data_page(book),
        COPYBOOKS_PAGE: xref.copybooks_page(book),
    }
    pages = {name: text for name, text in extras.items() if text}
    book.extra_pages = set(pages)
    pages["index.md"] = index_page(book)
    for member in book.paged("jobs"):
        pages[member.page] = job_page(book, member)
    for member in book.paged("programs"):
        pages[member.page] = program_page(book, member)
    return pages
