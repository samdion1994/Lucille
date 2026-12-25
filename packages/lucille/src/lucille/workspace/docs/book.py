"""What ``lu docs`` reads from a scan database, loaded once.

A :class:`Book` holds the scanned files that get a page (programs and execs
under ``programs/``, jobs under ``jobs/``), every connection by its source
and by its target file, and the stored rows a page quotes (summaries,
business rules, measures, risk, tests, entry points). Loading everything in
a few queries keeps a checkout of thousands of programs to one pass.

Page file names are the member name. Members sharing a name (two
``CUSTJOB`` in different directories, or names differing only by case, the
same file on Windows and macOS) are told apart by their path.
"""

from __future__ import annotations

import json
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from lucille.jcl import api as jcl_api
from lucille.scan import api as scan_api

if TYPE_CHECKING:
    from lucille.workspace.docs.enrich import MemberEnrichment

PROGRAM_KINDS = ("program", "exec")
JOB_KIND = "job"
#: The ``source_kind`` of the rows that are steps of a job.
STEP_KINDS = ("job", "proc")
_DATASET_USE = {"COBOL_DATASET_READS": "reads", "COBOL_DATASET_WRITES": "writes"}
_UNSAFE = re.compile(r'[<>:"/\\|?*\s]')


@dataclass
class Member:
    """A scanned file."""

    id: int
    path: str
    language: str
    kind: str
    name: str
    sha: str
    status: str
    error: str
    #: Its page, relative to the output folder; '' when it gets none.
    page: str = ""
    #: True for a secondary job split out of a multi-job JCL file (shares
    #: ``path`` with the file's primary member and is not a second file).
    synthetic: bool = False


@dataclass
class Link:
    """One row of ``connections``."""

    source: int
    source_name: str
    #: What in the source file the row is about: ``job`` or ``proc`` for a
    #: step, ``transaction`` for a CSD definition, ``program``...
    source_kind: str
    type: str
    target: str
    target_kind: str
    target_id: int | None
    resolution: str
    line: int | None
    detail: dict[str, Any]


@dataclass
class Run:
    """What one step of a job runs."""

    #: The program: the one a launcher starts, when the step runs a launcher.
    link: Link
    #: The launcher's own row (``DFSRRC00``, ``IKJEFT01``...), when the scan
    #: read which program it starts.
    launcher: Link | None = None


@dataclass
class EntryPoint:
    """One row of ``entry_points``."""

    kind: str
    name: str
    file_id: int | None
    #: The programs it starts, by name.
    programs: list[str] = field(default_factory=list)


@dataclass
class Book:
    """Everything the pages are written from (module doc)."""

    members: dict[int, Member] = field(default_factory=dict)
    #: A job's steps are its ``executes`` rows about a job or PROC; the same
    #: file may also define CICS transactions (in-stream DFHCSDUP input).
    out: dict[int, list[Link]] = field(default_factory=lambda: defaultdict(list))
    into: dict[int, list[Link]] = field(default_factory=lambda: defaultdict(list))
    summaries: dict[int, str] = field(default_factory=dict)
    rules: dict[int, list[dict[str, Any]]] = field(
        default_factory=lambda: defaultdict(list)
    )
    measures: dict[int, dict[str, Any]] = field(default_factory=dict)
    risk_reasons: dict[int, list[str]] = field(default_factory=dict)
    tests: dict[int, dict[str, Any]] = field(default_factory=dict)
    entry_points: list[EntryPoint] = field(default_factory=list)
    #: The entry points a file defines.
    entries_of: dict[int, list[EntryPoint]] = field(
        default_factory=lambda: defaultdict(list)
    )
    #: The entry points whose tree reaches a file.
    reached_by: dict[int, list[EntryPoint]] = field(
        default_factory=lambda: defaultdict(list)
    )
    #: The repository the scan read, when it is still there.
    root: Path | None = None
    scanned_at: str = ""
    version: str = ""
    #: Paths changed or deleted since the scan, and which.
    stale: dict[str, str] = field(default_factory=dict)
    #: The cross-reference pages being written (``data.md``, ``copybooks.md``),
    #: so other pages link only to the ones that exist.
    extra_pages: set[str] = field(default_factory=set)
    #: Optional AI-generated plain-language enrichments (``lu docs --enrich``).
    enrichments: dict[int, MemberEnrichment] = field(default_factory=dict)

    def steps(self, file_id: int) -> list[Link]:
        """The program each step of a job runs, in the order the job runs
        them. The scan stores the steps a PROC call expands to after the
        job's own, with the line of the call, so they are put back by line."""
        found = [
            link
            for link in self.out.get(file_id, ())
            if link.type == "executes" and link.source_kind in STEP_KINDS
        ]
        last = max((link.line or 0 for link in found), default=0) + 1
        return sorted(found, key=lambda link: link.line or last)

    def runs(self, file_id: int) -> list[Run]:
        """The steps of a job, one :class:`Run` per program a step runs: a
        launcher and the program it starts are one, not two."""
        found: list[Run] = []
        for link in self.steps(file_id):
            before = found[-1] if found else None
            launched = "via" in link.detail and "proc" not in link.detail
            if launched and before and _same_step(before.link, link):
                launcher = before.launcher or before.link
                if before.launcher is None:
                    found.pop()
                found.append(Run(link, launcher))
            else:
                found.append(Run(link))
        return found

    def dd_uses(self, job: Member) -> dict[tuple[str, str], set[str]]:
        """``(step, DD)`` -> how the program a step of *job* runs uses the DD
        (``reads``, ``writes``), where the scan matched the program's file
        to the DD or the step is a utility writing the DD (``written_by``).
        It says more than the DISP: a file opened I-O under DISP=SHR is
        written."""
        found: dict[tuple[str, str], set[str]] = {}
        for link in self.out.get(job.id, ()):
            if link.detail.get("written_by"):
                key = (
                    str(link.detail.get("step", "")),
                    str(link.detail.get("ddname", "")),
                )
                found.setdefault(key, set()).add("writes")
        job_upper = job.name.upper()
        for run in self.steps(job.id):
            for link in self.out.get(run.target_id, ()) if run.target_id else ():
                how = _DATASET_USE.get(link.type)
                if how is None or link.detail.get("jcl_file") != job.path:
                    continue
                link_job = str(link.detail.get("job") or "")
                if link_job and link_job.upper() != job_upper:
                    continue
                key = (
                    str(link.detail.get("step", "")),
                    str(link.detail.get("dd_name", "")),
                )
                found.setdefault(key, set()).add(how)
        return found

    def paged(self, folder: str) -> list[Member]:
        """The members with a page under *folder*, by name then path."""
        found = [m for m in self.members.values() if m.page.startswith(folder + "/")]
        return sorted(found, key=lambda m: (m.name.upper(), m.path))


def _same_step(one: Link, other: Link) -> bool:
    return one.line == other.line and one.detail.get("step") == other.detail.get("step")


def _rows(con: scan_api.DbConnection, sql: str) -> list[dict[str, Any]]:
    cursor = con.execute(sql)
    names = [column[0] for column in cursor.description]
    return [dict(zip(names, row, strict=True)) for row in cursor]


def _slug(text: str) -> str:
    return _UNSAFE.sub("_", text)


def _assign_pages(members: dict[int, Member]) -> None:
    """Give each program, exec and job its page (module doc)."""
    folders = dict.fromkeys(PROGRAM_KINDS, "programs") | {JOB_KIND: "jobs"}
    paged = [m for m in members.values() if m.kind in folders]
    shared = Counter((folders[m.kind], m.name.upper()) for m in paged)
    taken: Counter[str] = Counter()
    for member in sorted(paged, key=lambda m: (m.path, m.name.upper())):
        folder = folders[member.kind]
        stem = _slug(member.name)
        if shared[folder, member.name.upper()] > 1:
            where = member.path.rpartition("/")[0] or "top"
            stem += "--" + _slug(where.replace("/", "-"))
        key = f"{folder}/{stem}".upper()
        taken[key] += 1
        if taken[key] > 1:
            stem += f"-{taken[key]}"
        member.page = f"{folder}/{stem}.md"


def _load_members(con: scan_api.DbConnection, book: Book) -> None:
    for row in _rows(
        con,
        "SELECT id, path, language, kind, name, sha256, parse_status, error"
        " FROM files ORDER BY id",
    ):
        book.members[row["id"]] = Member(
            id=row["id"],
            path=row["path"],
            language=row["language"],
            kind=row["kind"],
            name=row["name"],
            sha=row["sha256"],
            status=row["parse_status"],
            error=row["error"] or "",
        )


def _split_job_file(
    book: Book,
    member: Member,
    next_id: int,
    job_ids: dict[tuple[int, str], int],
) -> int:
    """Split secondary jobs defined in multi-job JCL *member* into synthetic
    :class:`Member` records and partition *member*'s outgoing links."""
    links = book.out.get(member.id)
    if not links:
        return next_id
    primary = member.name.upper()
    extra_names: dict[str, str] = {}
    for link in links:
        if link.source_kind == JOB_KIND and link.source_name:
            upper = link.source_name.upper()
            if upper != primary and upper not in extra_names:
                extra_names[upper] = link.source_name
    if not extra_names:
        return next_id
    for upper, name in extra_names.items():
        book.members[next_id] = Member(
            id=next_id,
            path=member.path,
            language=member.language,
            kind=JOB_KIND,
            name=name,
            sha=member.sha,
            status=member.status,
            error=member.error,
            synthetic=True,
        )
        job_ids[(member.id, upper)] = next_id
        next_id -= 1
    kept: list[Link] = []
    for link in links:
        target_id = (
            job_ids.get((member.id, link.source_name.upper()))
            if link.source_kind == JOB_KIND and link.source_name
            else None
        )
        if target_id is not None:
            link.source = target_id
            book.out[target_id].append(link)
        else:
            kept.append(link)
    book.out[member.id] = kept
    return next_id


def _split_multijob(book: Book) -> dict[tuple[int, str], int]:
    """Create synthetic :class:`Member` records for secondary jobs in
    multi-job JCL files, returning ``(file_id, JOB_NAME) -> member_id``."""
    job_ids: dict[tuple[int, str], int] = {}
    next_id = -1
    for member in list(book.members.values()):
        if member.kind == JOB_KIND:
            next_id = _split_job_file(book, member, next_id, job_ids)
    return job_ids


def _load_links(con: scan_api.DbConnection, book: Book) -> None:
    for row in _rows(
        con,
        "SELECT source_file_id, source_name, source_kind, type, target_name, target_kind,"
        " target_file_id, resolution, line, detail_json FROM connections"
        " ORDER BY id",
    ):
        target = row["target_name"]
        if row["target_kind"] == "dataset" and row["source_kind"] == "program":
            # A program writes the GDG; G.H(+1) is a job's way to name it.
            target = jcl_api.dataset_key(target)
        link = Link(
            source=row["source_file_id"],
            source_name=row["source_name"],
            source_kind=row["source_kind"],
            type=row["type"],
            target=target,
            target_kind=row["target_kind"],
            target_id=row["target_file_id"],
            resolution=row["resolution"],
            line=row["line"],
            detail=json.loads(row["detail_json"] or "{}"),
        )
        book.out[link.source].append(link)
        if link.target_id is not None:
            book.into[link.target_id].append(link)


def _load_stored(con: scan_api.DbConnection, book: Book) -> None:
    for row in _rows(con, "SELECT file_id, text FROM summaries"):
        book.summaries[row["file_id"]] = row["text"]
    for row in _rows(
        con,
        "SELECT file_id, kind, text, line, paragraph, copybook FROM business_rules"
        " ORDER BY file_id, seq",
    ):
        book.rules[row["file_id"]].append(row)
    for row in _rows(con, "SELECT * FROM program_overview"):
        book.measures[row["file_id"]] = row
    for row in _rows(con, "SELECT file_id, reasons_json FROM risk"):
        book.risk_reasons[row["file_id"]] = json.loads(row["reasons_json"])
    for row in _rows(con, "SELECT * FROM test_status"):
        book.tests[row["file_id"]] = row


def _load_entry_points(
    con: scan_api.DbConnection,
    book: Book,
    job_ids: dict[tuple[int, str], int] | None = None,
) -> None:
    remapped = job_ids or {}
    by_id = {}
    for row in _rows(
        con,
        "SELECT id, kind, name, file_id, programs_json FROM entry_points ORDER BY id",
    ):
        file_id = row["file_id"]
        if row["kind"] == "batch_job" and file_id is not None:
            file_id = remapped.get((file_id, str(row["name"]).upper()), file_id)
        by_id[row["id"]] = EntryPoint(
            row["kind"],
            row["name"],
            file_id,
            json.loads(row["programs_json"] or "[]"),
        )
    book.entry_points = list(by_id.values())
    for entry in book.entry_points:
        if entry.file_id is not None:
            book.entries_of[entry.file_id].append(entry)
    # not through an EXEC CICS XCTL: the entry point does not run what it
    # hands control to (as `lu metrics` counts them)
    for file_id, found in scan_api.entry_points_reaching(con).items():
        book.reached_by[file_id].extend(
            by_id[entry_id] for entry_id in sorted(found) if entry_id in by_id
        )


def load(con: scan_api.DbConnection) -> Book:
    """The :class:`Book` of the database behind *con*."""
    book = Book()
    _load_members(con, book)
    _load_links(con, book)
    job_ids = _split_multijob(book)
    _assign_pages(book.members)
    _load_stored(con, book)
    for file_id in {fid for fid, _ in job_ids}:
        # The stored summary describes the whole multi-job JCL file, not one job.
        book.summaries.pop(file_id, None)
    _load_entry_points(con, book, job_ids)
    scan = con.execute(
        "SELECT repo_root, lucille_version FROM scans ORDER BY id DESC LIMIT 1"
    ).fetchone()
    if scan is not None:
        book.version = scan[1]
        if scan[0] and Path(scan[0]).is_dir():
            book.root = Path(scan[0])
    book.scanned_at, stale = scan_api.stale_files(con)
    book.stale = {entry["path"]: entry["state"] for entry in stale}
    return book
