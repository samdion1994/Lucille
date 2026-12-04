"""Pluggable read-only batch scheduler-order importers (`lucille.mock.jobstream`).

Parses common mainframe scheduler exports offline (zero external dependencies)
to derive job dependencies and run order automatically for ``lu mock app init``:

* **Control-M XML** (``controlm``): ``<DEFTABLE>`` / ``<FOLDER>`` ``<JOB>``
  nodes with ``<INCOND>`` and ``<OUTCOND SIGN="+">`` conditions.
* **CA-7** (``ca7``): ``LJOB`` / trigger / predecessor listings
  (``JOB=``, ``PRED=``, ``SUCC=``, ``TRIGGERS``, ``TRGD BY``).
* **TWS / IWS** (``tws``): IBM Workload Scheduler batch-loader decks
  (``ADSTART``, ``ADOP ... JOBN(...) OPNO(...)``, ``ADDEP PREOPNO(...)``).

Additional site-specific importers can be registered via
:func:`register_scheduler_importer`.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class SchedulerGraph:
    """Normalized job dependency graph extracted from a scheduler export."""

    format: str
    jobs: tuple[str, ...]
    edges: tuple[tuple[str, str], ...]  # (predecessor, successor)
    order: tuple[str, ...]
    warnings: tuple[str, ...] = ()


SchedulerParser = Callable[[str], tuple[list[str], list[tuple[str, str]], list[str]]]

_IMPORTERS: dict[str, SchedulerParser] = {}


def register_scheduler_importer(name: str, parser: SchedulerParser) -> None:
    """Register a custom scheduler-export parser under *name*."""
    _IMPORTERS[name.strip().lower()] = parser


def available_scheduler_formats() -> tuple[str, ...]:
    return tuple(sorted(_IMPORTERS))


def _topo_order(
    jobs: Sequence[str], edges: Sequence[tuple[str, str]]
) -> tuple[tuple[str, ...], list[str]]:
    """Deterministic Kahn topological sort preserving declaration order on ties."""
    ordered_jobs = list(dict.fromkeys(j.upper() for j in jobs if j))
    job_set = set(ordered_jobs)
    rank = {j: idx for idx, j in enumerate(ordered_jobs)}
    succs: dict[str, list[str]] = defaultdict(list)
    indeg: dict[str, int] = dict.fromkeys(ordered_jobs, 0)
    seen_edges: set[tuple[str, str]] = set()
    for pred, succ in edges:
        p, s = pred.upper(), succ.upper()
        if p == s or p not in job_set or s not in job_set or (p, s) in seen_edges:
            continue
        seen_edges.add((p, s))
        succs[p].append(s)
        indeg[s] += 1
    ready = sorted((j for j, d in indeg.items() if d == 0), key=rank.__getitem__)
    result: list[str] = []
    warnings: list[str] = []
    remaining = set(ordered_jobs)
    while remaining:
        if not ready:
            # Break cycle deterministically at earliest remaining job.
            pick = min(remaining, key=rank.__getitem__)
            warnings.append(
                f"scheduler dependency cycle detected; broke cycle at {pick}"
            )
            ready.append(pick)
        node = ready.pop(0)
        if node not in remaining:
            continue
        remaining.remove(node)
        result.append(node)
        for nxt in succs.get(node, ()):
            indeg[nxt] -= 1
            if indeg[nxt] == 0 and nxt in remaining:
                ready.append(nxt)
        ready.sort(key=rank.__getitem__)
    return tuple(result), warnings


# ---------------------------------------------------------------------------
# Built-in importers: Control-M XML, CA-7, TWS / IWS
# ---------------------------------------------------------------------------


def _collect_controlm_conditions(
    elem: ET.Element,
    jname: str,
    producers: dict[str, list[str]],
    consumers: dict[str, list[str]],
) -> None:
    for child in elem:
        ctag = child.tag.split("}")[-1].upper()
        # Condition names are case-sensitive in Control-M: `ready` and
        # `READY` are two conditions (job names are folded, these are not).
        cname = (child.attrib.get("NAME") or "").strip()
        if not cname:
            continue
        if ctag == "OUTCOND":
            if (child.attrib.get("SIGN") or "+").strip() != "-":
                producers[cname].append(jname)
        elif ctag == "INCOND":
            consumers[cname].append(jname)


def _parse_controlm_xml(
    text: str,
) -> tuple[list[str], list[tuple[str, str]], list[str]]:
    root = ET.fromstring(text)
    jobs: list[str] = []
    producers: dict[str, list[str]] = defaultdict(list)
    consumers: dict[str, list[str]] = defaultdict(list)
    for elem in root.iter():
        if elem.tag.split("}")[-1].upper() != "JOB":
            continue
        jname = (
            (
                elem.attrib.get("JOBNAME")
                or elem.attrib.get("MEMNAME")
                or elem.attrib.get("NAME")
                or ""
            )
            .strip()
            .upper()
        )
        if not jname:
            continue
        if jname not in jobs:
            jobs.append(jname)
        _collect_controlm_conditions(elem, jname, producers, consumers)
    edges = [
        (prod, cons)
        for cond, cons_jobs in consumers.items()
        for prod in producers.get(cond, ())
        for cons in cons_jobs
        if prod != cons
    ]
    return jobs, edges, []


# A job name ends where its characters end: `\b` would cut `LOAD#` to
# `LOAD`, the national characters being no word characters.
_JOB_NAME = r"([A-Z0-9@#$]{1,8})(?![A-Z0-9@#$])"
_CA7_JOB_RE = re.compile(rf"\bJOB\s*[:=]\s*{_JOB_NAME}", re.IGNORECASE)
_CA7_PRED_RE = re.compile(
    rf"\b(?:PRED|PREDECESSOR|TRGD\s+BY)\s*[:=]?\s*{_JOB_NAME}",
    re.IGNORECASE,
)
_CA7_SUCC_RE = re.compile(
    rf"\b(?:SUCC|SUCCESSOR|TRIGGERS?)\s*[:=]?\s*{_JOB_NAME}",
    re.IGNORECASE,
)


def _parse_ca7(text: str) -> tuple[list[str], list[tuple[str, str]], list[str]]:
    jobs: list[str] = []
    edges: list[tuple[str, str]] = []
    current_job: str | None = None
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith(("*", "#")):
            continue
        jm = _CA7_JOB_RE.search(line)
        if jm is not None:
            current_job = jm.group(1).upper()
            if current_job not in jobs:
                jobs.append(current_job)
        if current_job is None:
            continue
        for pm in _CA7_PRED_RE.finditer(line):
            pred = pm.group(1).upper()
            if pred not in jobs:
                jobs.append(pred)
            edges.append((pred, current_job))
        for sm in _CA7_SUCC_RE.finditer(line):
            succ = sm.group(1).upper()
            if succ not in jobs:
                jobs.append(succ)
            edges.append((current_job, succ))
    return jobs, edges, []


_TWS_STATEMENT_RE = re.compile(r"^\s*(AD[A-Z]+|OPTIONS|CPSTART|CPOP|CPDEP)\b", re.I)
_TWS_ADID_RE = re.compile(r"\bADID\s*\(\s*([^)\s]+)\s*\)", re.IGNORECASE)
_TWS_JOBN_RE = re.compile(r"\bJOBN\s*\(\s*([A-Z0-9@#$]+)\s*\)", re.IGNORECASE)
_TWS_OPNO_RE = re.compile(r"\bOPNO\s*\(\s*(\d+)\s*\)", re.IGNORECASE)
_TWS_PREOPNO_RE = re.compile(r"\bPREOPNO\s*\(\s*(\d+)\s*\)", re.IGNORECASE)
_TWS_PREJOBN_RE = re.compile(r"\bPREJOBN\s*\(\s*([A-Z0-9@#$]+)\s*\)", re.IGNORECASE)
_TWS_PREADID_RE = re.compile(r"\bPREADID\s*\(\s*([^)\s]+)\s*\)", re.IGNORECASE)


@dataclass(frozen=True)
class _TwsDependency:
    """A predecessor one ADOP or ADDEP names: an operation number (in the
    application `adid`) or a job name, and the job that waits for it."""

    adid: str
    opno: int | None
    job: str | None
    successor: str


def _tws_statements(text: str) -> list[str]:
    """The batch loader's statements, one string each. A statement may run
    over several records with no continuation character: a record that does
    not begin with a statement name belongs to the one before it."""
    statements: list[str] = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith(("*", "/*", "//")):
            continue
        if _TWS_STATEMENT_RE.match(line) or not statements:
            statements.append(line)
        else:
            statements[-1] += " " + line
    return statements


def _tws_predecessor(
    statement: str, adid: str, successor: str
) -> _TwsDependency | None:
    """The predecessor *statement* (an ADOP, which may name one internal
    predecessor itself, or an ADDEP) declares for *successor*. PREADID names
    the application an external predecessor's operation number is in;
    without it the current application applies."""
    opno = _TWS_PREOPNO_RE.search(statement)
    job = _TWS_PREJOBN_RE.search(statement)
    if opno is None and job is None:
        return None
    other = _TWS_PREADID_RE.search(statement)
    return _TwsDependency(
        adid=other.group(1).upper() if other else adid,
        opno=int(opno.group(1)) if opno else None,
        job=job.group(1).upper() if job else None,
        successor=successor,
    )


def _parse_tws(text: str) -> tuple[list[str], list[tuple[str, str]], list[str]]:
    jobs: list[str] = []
    #: Application id -> operation number -> job, so an operation number is
    #: looked up in the application that owns it.
    operations: dict[str, dict[int, str]] = defaultdict(dict)
    pending: list[_TwsDependency] = []
    adid = ""
    unnamed = 0
    current_job: str | None = None
    for statement in _tws_statements(text):
        verb = statement.split(None, 1)[0].upper()
        if verb == "ADSTART":
            named = _TWS_ADID_RE.search(statement)
            unnamed += 1
            adid = named.group(1).upper() if named else f"#{unnamed}"
            current_job = None
        elif verb == "ADOP":
            job = _TWS_JOBN_RE.search(statement)
            if job is None:
                continue
            current_job = job.group(1).upper()
            if current_job not in jobs:
                jobs.append(current_job)
            opno = _TWS_OPNO_RE.search(statement)
            if opno is not None:
                operations[adid][int(opno.group(1))] = current_job
            dependency = _tws_predecessor(statement, adid, current_job)
            if dependency is not None:
                pending.append(dependency)
        elif verb == "ADDEP" and current_job is not None:
            dependency = _tws_predecessor(statement, adid, current_job)
            if dependency is not None:
                pending.append(dependency)
    return jobs, _tws_edges(pending, operations, jobs), []


def _tws_edges(
    pending: list[_TwsDependency],
    operations: Mapping[str, Mapping[int, str]],
    jobs: list[str],
) -> list[tuple[str, str]]:
    """Resolved once every application is read, so a predecessor declared
    further down, or in another application, is still found. A predecessor
    no ADOP named joins *jobs*."""
    edges: list[tuple[str, str]] = []
    for dependency in pending:
        pred = dependency.job or (
            operations.get(dependency.adid, {}).get(dependency.opno)
            if dependency.opno is not None
            else None
        )
        if pred:
            if pred not in jobs:
                jobs.append(pred)
            edges.append((pred, dependency.successor))
    return edges


register_scheduler_importer("controlm", _parse_controlm_xml)
register_scheduler_importer("ca7", _parse_ca7)
register_scheduler_importer("tws", _parse_tws)


def detect_scheduler_format(text: str, path: Path | None = None) -> str:
    """Infer scheduler export format from *text* (and optional *path*)."""
    stripped = text.lstrip()
    if stripped.startswith("<") or (path is not None and path.suffix.lower() == ".xml"):
        return "controlm"
    upper = text.upper()
    if "ADSTART" in upper or "ADOP " in upper or "ADDEP " in upper:
        return "tws"
    if any(tok in upper for tok in ("JOB=", "JOB:", "TRGD BY", "TRIGGERS", "PRED=")):
        return "ca7"
    raise ValueError(
        "could not detect scheduler export format; pass --scheduler-format "
        f"({', '.join(available_scheduler_formats())})"
    )


def import_scheduler_order(
    source: Path | str,
    *,
    fmt: str = "auto",
    known_jobs: Sequence[str] | None = None,
) -> SchedulerGraph:
    """Parse a scheduler export file or text and return its :class:`SchedulerGraph`.

    When *known_jobs* is given, ``order`` is filtered to jobs present in
    *known_jobs* (preserving scheduler topological order and appending any
    unscheduled *known_jobs* at the end in their input order).
    """
    if isinstance(source, Path):
        text = source.read_text(encoding="utf-8", errors="replace")
        path: Path | None = source
    else:
        text = source
        path = None
    chosen = detect_scheduler_format(text, path) if fmt == "auto" else fmt.lower()
    parser = _IMPORTERS.get(chosen)
    if parser is None:
        raise ValueError(
            f"unknown scheduler format {chosen!r} "
            f"(available: {', '.join(available_scheduler_formats())})"
        )
    jobs, edges, warnings = parser(text)
    topo, cycle_warnings = _topo_order(jobs, edges)
    all_warnings = [*warnings, *cycle_warnings]
    if known_jobs is not None:
        known_upper = [j.upper() for j in known_jobs]
        known_set = set(known_upper)
        filtered = [j for j in topo if j in known_set]
        missing = [j for j in known_upper if j not in set(filtered)]
        topo = (*filtered, *missing)
    return SchedulerGraph(
        format=chosen,
        jobs=tuple(jobs),
        edges=tuple(edges),
        order=topo,
        warnings=tuple(all_warnings),
    )
