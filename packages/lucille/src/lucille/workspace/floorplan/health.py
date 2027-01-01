"""The map's Health panel: what the scan (and the lint findings it stored,
or with ``--lint`` lu cobol lint) found worth a look.

Each issue follows floorplan's shape: ``id``, ``kind``, ``severity``
(``high`` / ``medium`` / ``low``), ``title``, ``detail``, ``items`` (map
references), ``notes`` (per reference), ``locations`` (file and line) and
``fix`` (a request to paste into an agent; the read-only map hides it).

From the scan: members that did not parse fully, copybooks and programs
named in the code but not in the repository, CALLs through a variable the
scan could not resolve, and the programs and copybooks nothing uses
(``unused_code``). From lint: one issue per rule with error or warning
findings. A scan that stored them (``lint_findings``: every COBOL program
read with its copybooks, and every JCL file) gives them always; for an older
scan, ``--lint`` lints the COBOL programs here, read without their
copybooks, so the rules that need the copybooks' data names (undefined and
unused names) are left out for programs that COPY anything.
"""

from __future__ import annotations

import logging
import re
from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from lucille.workspace.floorplan.scan_data import ScanData, ScanFile

logger = logging.getLogger(__name__)

#: References and locations listed per issue, at most.
MAX_ITEMS = 40
#: Lint severities that become issues, and the Health severity of each.
LINT_SEVERITY = {"error": "high", "warning": "medium"}
#: Lint rules that need the copybooks' data names to be right.
NEEDS_COPYBOOKS = frozenset({"undefined-name", "unused-variables", "uninitialized"})


@dataclass
class _Issue:
    id: str
    kind: str
    severity: str
    title: str
    detail: str
    fix: str
    notes: dict[str, list[str]] = field(default_factory=dict)
    locations: list[dict[str, Any]] = field(default_factory=list)
    #: Findings per file, every one counted: `notes` and `locations` keep
    #: at most MAX_ITEMS, so a dismissal compares these.
    counts: dict[str, int] = field(default_factory=dict)

    def add(
        self, path: str, note: str, line: int | None, at: str | None = None
    ) -> None:
        """A *note* under the member *path*; the location is file *at* (the
        copybook a finding is in, say) when given, else *path*, at *line*."""
        ref = f"f:{path}"
        where = at or path
        self.counts[where] = self.counts.get(where, 0) + 1
        if ref not in self.notes and len(self.notes) >= MAX_ITEMS:
            return
        listed = self.notes.setdefault(ref, [])
        if note not in listed and len(listed) < 8:
            listed.append(note)
        if len(self.locations) < MAX_ITEMS:
            self.locations.append({"file": at or path, "line": line or 1})

    def as_json(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "kind": self.kind,
            "severity": self.severity,
            "title": self.title,
            "detail": self.detail,
            "items": list(self.notes),
            "notes": {ref: "; ".join(notes) for ref, notes in self.notes.items()},
            "locations": self.locations,
            "count": sum(self.counts.values()),
            "file_counts": dict(sorted(self.counts.items())),
            "fix": self.fix,
        }


_NOT_EXPANDED = re.compile(r"^COPY ([A-Z0-9@#$-]+) was not expanded", re.IGNORECASE)


def supplied_copies_only(scan: ScanData) -> set[int]:
    """Members read in full but for copybooks no application repository
    holds: those IBM or a vendor ships (DFHAID, DFHBMSCA, SQLCA, the MQ
    CMQ* members) and the symbolic maps the BMS assembly generates from a
    map in the repository. Nothing the map draws is missing from them."""
    maps = {f.name.upper() for f in scan.files if f.kind == "bms"}
    supplied: dict[int, set[str]] = defaultdict(set)
    unresolved: set[int] = set()
    for link in scan.links:
        if link.type != "includes":
            continue
        if link.resolution == "system":
            supplied[link.source_id].add(link.target_name.upper())
        elif link.resolution == "unresolved":
            if link.target_name.upper() in maps:
                supplied[link.source_id].add(link.target_name.upper())
            else:
                unresolved.add(link.source_id)
    out = set()
    for f in scan.files:
        found = _NOT_EXPANDED.match(f.error or "")
        if f.parse_status != "partial" or found is None or f.id in unresolved:
            continue
        name = found.group(1).upper()
        if name in supplied[f.id] or name in maps:
            out.add(f.id)
    return out


def _plural(count: int, singular: str, plural: str | None = None) -> str:
    """Format *count* with singular or plural noun (e.g. ``1 finding``, ``4 findings``)."""
    word = singular if count == 1 else (plural or f"{singular}s")
    return f"{count} {word}"


def _verb(count: int, singular: str, plural: str) -> str:
    """Return *singular* when *count* is 1, else *plural*."""
    return singular if count == 1 else plural


def _supplied_issue(scan: ScanData, ids: set[int]) -> _Issue | None:
    if not ids:
        return None
    n = len(ids)
    issue = _Issue(
        "scan:supplied-copybooks",
        "supplied-copybooks",
        "low",
        f"{_plural(n, 'program')} {_verb(n, 'copies', 'copy')} "
        "IBM-supplied or generated copybooks",
        "These programs COPY members no application repository holds: those "
        "IBM or a vendor ships with CICS, DB2 or MQ (DFHAID, DFHBMSCA, SQLCA, "
        "CMQV...) and the symbolic maps generated from a BMS map. That is "
        "normal. lucille read the rest of each program, so its calls, screens "
        "and data use are on the map.",
        "Nothing to fix. If you want these copybooks' fields in the map too, "
        "point lucille at the CICS, DB2 or MQ macro libraries.",
    )
    for f in scan.files:
        if f.id in ids:
            issue.add(f.path, f.error, 1)
    return issue


def _parse_issue(files: Iterable[ScanFile], fine: set[int]) -> _Issue | None:
    broken = [f for f in files if f.parse_status != "ok" and f.id not in fine]
    if not broken:
        return None
    issue = _Issue(
        "scan:parse",
        "parse",
        "medium",
        f"{_plural(len(broken), 'member')} could not be read completely",
        "lucille could not parse these members in full, so their calls, copies "
        "and data use may be missing from the map.",
        "Look at the lu scan errors for these members and tell me whether "
        "each is a real syntax problem, a missing copybook or a dialect lucille "
        "does not handle yet. Do not change the source.",
    )
    for f in broken:
        issue.add(f.path, f.error or f.parse_status, 1)
    return issue


def _missing_issue(
    scan: ScanData, by_id: dict[int, ScanFile], target_kind: str
) -> _Issue | None:
    word = "copybook" if target_kind == "copybook" else "program"
    maps = {f.name.upper() for f in scan.files if f.kind == "bms"}
    links = [
        link
        for link in scan.links
        if link.resolution == "unresolved"
        and link.target_kind == target_kind
        and link.source_id in by_id
        # a symbolic map: the BMS assembly generates it from the map here
        and not (word == "copybook" and link.target_name.upper() in maps)
    ]
    if not links:
        return None
    names = sorted({link.target_name for link in links})
    n = len(names)
    issue = _Issue(
        f"scan:missing-{word}",
        f"missing-{word}",
        "medium" if word == "copybook" else "low",
        f"{_plural(n, word)} named in the code {_verb(n, 'is', 'are')} "
        "not in the repository",
        f"These {word}s are {'copied' if word == 'copybook' else 'called'} but "
        f"no member defines them: {', '.join(names[:20])}"
        f"{', ...' if len(names) > 20 else ''}. "
        + (
            "A program that copies one cannot be compiled from this checkout."
            if word == "copybook"
            else "They may live in another library or be vendor modules."
        ),
        f"For each {word} the map lists as not in the repository, find where it "
        "comes from (another library, a vendor product, a renamed member) and "
        "tell me; do not create stand-ins.",
    )
    for link in links:
        issue.add(by_id[link.source_id].path, link.target_name, link.line)
    return issue


def _dynamic_issue(scan: ScanData, by_id: dict[int, ScanFile]) -> _Issue | None:
    links = [
        link
        for link in scan.links
        if link.type == "calls"
        and link.target_kind == "variable"
        and link.source_id in by_id
    ]
    if not links:
        return None
    issue = _Issue(
        "scan:dynamic-call",
        "dynamic-call",
        "low",
        f"{_plural(len(links), 'CALL')} through a variable the scan could not follow",
        "The program to call is held in a data item whose value the scan could "
        "not work out, so these calls are missing from the map.",
        "For each dynamic CALL listed, find which programs the variable can "
        "name (lu cobol analyze dynamic-calls helps) and tell me.",
    )
    for link in links:
        issue.add(by_id[link.source_id].path, f"CALL {link.target_name}", link.line)
    return issue


#: (path, source text) -> [(rule, severity, message, line)].
LintFn = Callable[[str, str], list[tuple[str, str, str, int | None]]]


def cobol_lint(path: str, text: str) -> list[tuple[str, str, str, int | None]]:
    """lu cobol lint's findings for one program, read without its
    copybooks; [] when it does not parse."""
    from lucille.cobol import api as cobol_api

    try:
        result = cobol_api.parse_cobol(text, filename=path)
        if result.ast is None:
            return []
        report = cobol_api.LintAnalyzer().analyze(result.ast)
    except Exception:  # noqa: BLE001 - one program's lint never stops the map
        logger.debug("cobol lint failed for %s", path, exc_info=True)
        return []
    return [
        (f.rule, f.severity, f.message, f.location.line if f.location else None)
        for f in report.findings
    ]


def _lint_issues(scan: ScanData, root: Path, lint: LintFn) -> list[_Issue]:
    from lucille.core.source_io import read_source

    copies = {link.source_id for link in scan.links if link.type == "includes"}
    by_rule: dict[str, _Issue] = {}
    counts: dict[str, int] = defaultdict(int)
    for f in scan.files:
        if f.kind != "program" or f.language != "cobol":
            continue
        try:
            text = read_source(root / f.path)
        except OSError:
            continue
        for rule, severity, message, line in lint(f.path, text):
            if severity not in LINT_SEVERITY:
                continue
            if f.id in copies and rule in NEEDS_COPYBOOKS:
                continue
            issue = by_rule.get(rule)
            if issue is None:
                issue = by_rule[rule] = _Issue(
                    f"lint:{rule}",
                    "lint",
                    LINT_SEVERITY[severity],
                    f"Lint: {rule}",
                    f"lu cobol lint's {rule} rule.",
                    f"Run lu cobol lint --rules {rule} on the programs listed "
                    "and fix what it reports, one program at a time.",
                )
            elif LINT_SEVERITY[severity] == "high":
                issue.severity = "high"
            counts[rule] += 1
            issue.add(f.path, message, line)
    for rule, issue in by_rule.items():
        issue.title = f"Lint: {rule} ({_plural(counts[rule], 'finding')})"
    return list(by_rule.values())


def _stored_lint_issues(scan: ScanData) -> list[_Issue]:
    """One issue per rule of the scan's stored lint findings of severity
    error or warning."""
    paths = {f.id: f.path for f in scan.files}
    by_rule: dict[str, _Issue] = {}
    counts: dict[str, int] = defaultdict(int)
    for file_id, rule, severity, message, path, line in scan.lint or ():
        if severity not in LINT_SEVERITY or file_id not in paths:
            continue
        issue = by_rule.get(rule)
        if issue is None:
            tool = "lu jcl lint" if rule.startswith("JCL-") else "lu cobol lint"
            issue = by_rule[rule] = _Issue(
                f"lint:{rule}",
                "lint",
                LINT_SEVERITY[severity],
                f"Lint: {rule}",
                f"{tool}'s {rule} rule, as the scan stored it.",
                f"Run {tool} on the members listed and fix what its {rule} "
                "rule reports, one member at a time.",
            )
        elif LINT_SEVERITY[severity] == "high":
            issue.severity = "high"
        counts[rule] += 1
        where = path if path and path != paths[file_id] else ""
        note = f"{where}: {message}" if where else message
        issue.add(paths[file_id], note, line, path or None)
    for rule, issue in by_rule.items():
        issue.title = f"Lint: {rule} ({_plural(counts[rule], 'finding')})"
    return list(by_rule.values())


def _unused_issue(scan: ScanData) -> _Issue | None:
    paths = {f.id: f.path for f in scan.files}
    found = [
        (paths[file_id], kind, reason)
        for file_id, kind, _name, _line, reason in scan.unused
        if kind in ("program", "copybook") and file_id in paths
    ]
    if not found:
        return None
    programs = sum(1 for _, kind, _ in found if kind == "program")
    copybooks = len(found) - programs
    issue = _Issue(
        "scan:unused",
        "unused",
        "low",
        f"{_plural(programs, 'program')} and {_plural(copybooks, 'copybook')} "
        "nothing in the repository uses",
        "No job, transaction or entry point reaches these programs, and no "
        "member COPYs these copybooks. That is not proof they are dead: a "
        "scheduler, another system or a dynamic CALL lucille could not "
        "resolve may still start a program.",
        "For each member listed, check whether anything outside this "
        "repository uses it (the scheduler, other systems, the CSD), and tell "
        "me which ones are safe to retire. Do not delete anything.",
    )
    for path, _kind, reason in found:
        issue.add(path, reason, 1)
    return issue


def _dead_program_entries(
    graph: dict[str, Any], period: object
) -> list[tuple[str, str]]:
    dead_files: list[tuple[str, str]] = []
    for entry in graph.get("files") or []:
        if not isinstance(entry, dict) or entry.get("kind") != "program":
            continue
        rt = entry.get("runtime")
        path = str(entry.get("p") or "")
        if not path or not isinstance(rt, dict) or not rt.get("dead"):
            continue
        days = rt.get("periodDays") or period
        note = (
            f"0 executions in production over {days} days"
            if days
            else "0 executions in production runtime stats"
        )
        dead_files.append((path, note))
    return dead_files


def _dead_in_prod_issue(graph: dict[str, Any] | None) -> _Issue | None:
    if not isinstance(graph, dict):
        return None
    runtime = graph.get("runtime")
    if not isinstance(runtime, dict) or not runtime.get("hasStats"):
        return None
    dead_files = _dead_program_entries(graph, runtime.get("periodDays"))
    if not dead_files:
        return None
    n = len(dead_files)
    issue = _Issue(
        "runtime:dead_in_prod",
        "dead_in_prod",
        "low",
        f"{_plural(n, 'program')} {_verb(n, 'has', 'have')} zero production executions",
        "Imported production runtime statistics recorded zero executions for "
        "these programs (or omitted them while recording other programs). "
        "Verify seasonal, annual, or disaster-recovery schedules before retiring.",
        "Review each dead-in-production program against yearly batch schedules "
        "and CICS/IMS transaction logs before scheduling retirement.",
    )
    for path, note in dead_files:
        issue.add(path, note, 1)
    return issue


def build_health(
    scan: ScanData,
    root: Path,
    lint: LintFn | None = None,
    *,
    graph: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """The graph's ``health``: the scan's findings, and lint's: the stored
    findings when the scan has them, else those *lint* finds when given
    (see :func:`cobol_lint`)."""
    by_id = {f.id: f for f in scan.files}
    fine = supplied_copies_only(scan)
    found = [
        _parse_issue(scan.files, fine),
        _supplied_issue(scan, fine),
        _missing_issue(scan, by_id, "copybook"),
        _missing_issue(scan, by_id, "program"),
        _dynamic_issue(scan, by_id),
        _unused_issue(scan),
        _dead_in_prod_issue(graph),
    ]
    issues = [i for i in found if i is not None]
    if scan.lint is not None:
        issues += _stored_lint_issues(scan)
    elif lint is not None:
        issues += _lint_issues(scan, root, lint)
    order = {"high": 0, "medium": 1, "low": 2}
    issues.sort(key=lambda i: (order[i.severity], i.id))
    return {"issues": [i.as_json() for i in issues]}
