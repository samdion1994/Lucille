"""Batch schedules kept in a checkout: CA-7 job listings and Control-M
folders (XML export), read into chains of job names in the order they run.

A scheduler states the run order that dataset handoffs can only guess at
(a VSAM master updated in place orders nothing), so the map prefers it. The
files are not members the scan reads; they are found by name and sniffed by
content. XML is read with regular expressions, never an XML parser, so an
entity in a checked-in file expands nothing.
"""

from __future__ import annotations

import os
import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

#: Files larger than this are not read as schedules.
MAX_BYTES = 4_000_000
#: Files looked at, at most, while walking the checkout.
MAX_FILES = 40_000
#: Jobs in one chain, at most.
MAX_CHAIN = 12
_SUFFIXES = {".ca7", ".controlm", ".ctm", ".xml", ".txt", ".lst"}
_SKIP_DIRS = {"node_modules", "floorplan", "__pycache__", "venv", ".venv"}

_CA7_JOB = re.compile(r"^\s*1?\s*LJOB,JOB=([A-Z0-9@#$]+)", re.MULTILINE)
_CA7_TRIGGER = re.compile(r"^\s+JOB=([A-Z0-9@#$]+)\s+SCHID=(\d*)", re.MULTILINE)
#: The job row of an LJOB listing: name, JCL id, JCL member.
_CA7_MEMBER = re.compile(
    r"^\s*([A-Z0-9@#$]+)\s+\d{3}\s+([A-Z0-9@#$]{1,8})\s", re.MULTILINE
)
_CTM_FOLDER = re.compile(
    r"<(SMART_FOLDER|FOLDER|SMART_TABLE|TABLE|SCHED_TABLE)\b([^>]*)>(.*?)</\1>",
    re.DOTALL,
)
_CTM_JOB = re.compile(r"<JOB\b([^>]*?)(?:/>|>(.*?)</JOB>)", re.DOTALL)
_CTM_COND = re.compile(r"<(INCOND|OUTCOND)\b([^>]*?)/?>")
_ATTR = re.compile(r'([A-Z_]+)="([^"]*)"')


@dataclass
class ScheduledChain:
    """Jobs one scheduler runs in this order (job or member names)."""

    scheduler: str
    name: str
    source: str
    jobs: list[str] = field(default_factory=list)


def find_schedules(root: Path) -> list[ScheduledChain]:
    """Every CA-7 and Control-M chain of two jobs or more found under
    *root*, in path order; files that are neither are ignored."""
    from lucille.core.source_io import read_source

    out: list[ScheduledChain] = []
    for path in _candidates(root):
        try:
            text = read_source(path)
        except OSError:
            continue
        rel = path.relative_to(root).as_posix()
        if "<JOB" in text and "JOBNAME=" in text:
            out += read_controlm(text, rel)
        elif "LJOB,JOB=" in text:
            out += read_ca7(text, rel)
    return [c for c in out if len(c.jobs) >= 2]


def _candidates(root: Path) -> list[Path]:
    found: list[Path] = []
    seen = 0
    for top, dirs, files in os.walk(root):
        dirs[:] = sorted(
            d for d in dirs if not d.startswith(".") and d not in _SKIP_DIRS
        )
        for name in sorted(files):
            seen += 1
            if seen > MAX_FILES:
                return found
            path = Path(top) / name
            if _looks_like_schedule(path, path.relative_to(root).as_posix()):
                found.append(path)
    return found


def _looks_like_schedule(path: Path, rel: str) -> bool:
    lower = rel.lower()
    if path.suffix.lower() not in _SUFFIXES and "sched" not in lower:
        return False
    if path.suffix.lower() in (".xml", ".txt", ".lst") and not any(
        w in lower for w in ("sched", "ca7", "controlm", "control-m", "ctm")
    ):
        return False
    try:
        return path.stat().st_size <= MAX_BYTES
    except OSError:
        return False


def _attrs(text: str) -> dict[str, str]:
    return dict(_ATTR.findall(text))


def read_controlm(text: str, source: str) -> list[ScheduledChain]:
    """One chain per Control-M folder (or table): its jobs ordered by the
    conditions one sets (OUTCOND) and the next waits for (INCOND), ties in
    the order the folder lists them."""
    out = []
    for _tag, head, body in _CTM_FOLDER.findall(text):
        attrs = _attrs(head)
        name = attrs.get("FOLDER_NAME") or attrs.get("TABLE_NAME") or ""
        jobs = _ctm_jobs(body)
        if jobs:
            out.append(ScheduledChain("Control-M", name, source, _ctm_order(jobs)))
    return out


@dataclass
class _CtmJob:
    name: str
    needs: set[str]
    sets: set[str]


def _ctm_jobs(body: str) -> list[_CtmJob]:
    jobs = []
    for head, inner in _CTM_JOB.findall(body):
        attrs = _attrs(head)
        name = (attrs.get("MEMNAME") or attrs.get("JOBNAME") or "").upper()
        if not name:
            continue
        needs: set[str] = set()
        sets: set[str] = set()
        for kind, cond in _CTM_COND.findall(inner or ""):
            c = _attrs(cond)
            if c.get("SIGN") == "-" or not c.get("NAME"):
                continue  # a condition deleted, not set
            (needs if kind == "INCOND" else sets).add(c["NAME"])
        jobs.append(_CtmJob(name, needs, sets))
    return jobs


def _ctm_order(jobs: list[_CtmJob]) -> list[str]:
    """The jobs' names, each after the jobs setting a condition it needs."""
    done: list[int] = []
    left = list(range(len(jobs)))
    while left:
        ready = [
            i
            for i in left
            if all(
                not (jobs[i].needs & jobs[j].sets) or j in done or j == i for j in left
            )
        ]
        pick = ready[0] if ready else left[0]  # a cycle: keep the listed order
        done.append(pick)
        left.remove(pick)
    return [jobs[i].name for i in done]


@dataclass
class _Ca7Chain:
    jobs: list[str]
    schid: str = ""
    #: What the last job listed triggers: job -> schedule id.
    triggers: dict[str, str] = field(default_factory=dict)


def _ca7_extend(chains: list[_Ca7Chain], job: str) -> _Ca7Chain:
    """The chain *job* continues: the latest one whose last job triggers it
    under the same schedule id; else a new chain."""
    for chain in reversed(chains):
        schid = chain.triggers.get(job)
        if schid is None:
            continue
        if chain.schid in ("", schid) and len(chain.jobs) < MAX_CHAIN:
            chain.schid = schid
            chain.jobs.append(job)
            return chain
        break  # triggered under another schedule id: a chain of its own
    chain = _Ca7Chain([job])
    chains.append(chain)
    return chain


def read_ca7(text: str, source: str) -> list[ScheduledChain]:
    """CA-7 ``LJOB`` listings, read in order: a job continues the chain
    whose last job triggers it under the same schedule id (``SCHID``); any
    other starts a new chain. Each job is named by the JCL member it runs
    (CLOSEFIL1 runs member CLOSEFIL) when the listing gives one."""
    starts = list(_CA7_JOB.finditer(text))
    chains: list[_Ca7Chain] = []
    member: dict[str, str] = {}
    for i, match in enumerate(starts):
        end = starts[i + 1].start() if i + 1 < len(starts) else len(text)
        job = match.group(1)
        chain = _ca7_extend(chains, job)
        chain.triggers = dict(_CA7_TRIGGER.findall(text, match.end(), end))
        for name, mem in _CA7_MEMBER.findall(text, match.end(), end):
            if name == job:
                member.setdefault(job, mem)
    named = [[member.get(j, j) for j in c.jobs] for c in chains if len(c.jobs) >= 2]
    return [
        ScheduledChain("CA-7", name, source, jobs)
        for jobs, name in zip(named, chain_names(named), strict=True)
    ]


def chain_names(chains: list[list[str]]) -> list[str]:
    """A name for each chain from the jobs that set it apart: those in
    fewer than half of the chains (CLOSEFIL / OPENFIL style framing jobs
    shared by all of them are left out), up to three."""
    counts = Counter(j for c in chains for j in set(c))
    out = []
    for jobs in chains:
        own = [j for j in jobs if counts[j] * 2 <= len(chains) or len(chains) < 3]
        own = [j for j in own if counts[j] < len(chains)] or jobs
        out.append(" + ".join(own[:3]) + (" + ..." if len(own) > 3 else ""))
    return out
