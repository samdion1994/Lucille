"""What a program depends on, as the choices a `.cut` suite can make.

`mock_surface` lists boundary *sites*, one per statement. A user deciding
what to mock and what to keep real thinks in dependencies: the program
CALLed (however many times), the file (whatever is done to it), the SQL
statement, the console ACCEPT. `group_dependencies` folds the sites into
those, says what can be kept real and why the rest cannot
(design/mock/2026-11-26-floorplan-mock-picker-design.md). Resolving a
called program's source and planning a real file's data are the CLI's
work (`cli/commands/dependencies.py`): this module reads only the AST and
the surface.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from lucille.mock.analysis.mock_surface import (
    _TERMINATOR_LABELS,
    BoundarySite,
    MockSurface,
    is_answered_site,
)
from lucille.mock.model import FILE_OP_CATEGORIES, REAL_ORGANIZATIONS, MockCategory

#: Leading ASSIGN segments that are a device or organization code, never
#: part of the DD name (`UT-S-INFILE` is DD INFILE) -- the list
#: lucille cobol's field lineage and the LegacyLens backend strip.
ASSIGN_PREFIXES = frozenset(
    {
        "UT",
        "UR",
        "DA",
        "S",
        "AS",
        "DISK",
        "TAPE",
        "SYSDA",
        "VIO",
        "VS",
        "GS",
        "SD",
        "SQ",
    }
)

#: Why a kind of dependency is always mocked.
MOCK_ONLY_REASONS = {
    "dyncall": (
        "a dynamic CALL stays mocked: the program it reaches is only known "
        "when it runs (a USE REAL CALL of that program, written by hand, "
        "still runs it for real)"
    ),
    "sql": "EXEC SQL is always mocked: the test run has no DB2",
    "cics": "EXEC CICS is always mocked: the test run has no CICS",
    "dli": "EXEC DLI is always mocked: the test run has no IMS",
    "accept": "a console ACCEPT is always mocked: waiting on input would hang the run",
    "mq": "an MQ entry point is always mocked: the test run has no queue manager",
}

#: The Report Writer verbs: one entry per report (or detail group) named.
REPORT_WRITER_KINDS = {
    MockCategory.INITIATE: "initiate",
    MockCategory.GENERATE: "generate",
    MockCategory.TERMINATE: "terminate",
}

#: Kinds listed once per statement, their id built from its line.
STATEMENT_KINDS = ("sql", "cics", "dli")

#: How long a statement's text is shown in the list, at most.
STATEMENT_CHARS = 120


def ddname_of_assign(assign: str | None) -> str | None:
    """The DD name an `ASSIGN TO` names: `UT-S-INFILE` -> `INFILE`,
    `"CUSTIN"` -> `CUSTIN`; None for a path-like literal."""
    if not assign:
        return None
    text = assign.strip().strip("\"'").upper()
    if not text or any(ch in text for ch in "/\\. "):
        return None
    parts = text.split("-")
    while len(parts) > 1 and parts[0] in ASSIGN_PREFIXES:
        parts = parts[1:]
    return "-".join(parts)


def file_of_key(index: Any, name: str) -> str | None:
    """The file a boundary key names: the file itself, or the file whose
    record it is (WRITE / REWRITE / RELEASE are keyed by record)."""
    if index.file_facts(name) is not None:
        return name
    for file in index.file_names():
        facts = index.file_facts(file)
        if facts is not None and name in {n.upper() for n in facts.record_names}:
            return str(file).upper()
    return None


def select_assigns(ast: Any) -> dict[str, str | None]:
    """File name -> what its SELECT ASSIGNs it to (None when the SELECT
    has no ASSIGN), upper-cased names."""
    out: dict[str, str | None] = {}
    environment = getattr(ast, "environment_division", None)
    if environment is None:
        return out
    for select in environment.find_all_by_type("SelectStatement"):
        name = str(getattr(select, "file_name", "") or "").upper()
        if name:
            out[name] = getattr(select, "assign_to", None)
    return out


@dataclass
class Dependency:
    """One thing the program depends on, and whether it may stay real."""

    id: str
    #: call, dyncall, file, sql, cics, dli, accept, initiate, generate,
    #: terminate
    kind: str
    name: str
    sites: list[BoundarySite] = field(default_factory=list)
    #: None: may be kept real (a call still needs its source found).
    real_reason: str | None = None
    #: A call or dynamic call: reaches an MQI entry point (MQGET, MQPUT, ...).
    mq: bool = False
    #: A file (`operations` too for a Report Writer entry).
    assign: str | None = None
    dd: str | None = None
    organization: str | None = None
    operations: list[str] = field(default_factory=list)
    records: list[str] = field(default_factory=list)
    partners: list[str] = field(default_factory=list)
    #: SQL / CICS / DLI: the tables named, the normalized text, the
    #: `MOCK ...` header a scaffold writes for it.
    tables: list[str] = field(default_factory=list)
    statement: str | None = None
    directive: str | None = None

    @property
    def lines(self) -> list[int]:
        return sorted({site.line for site in self.sites})

    @property
    def paragraphs(self) -> list[str]:
        seen: dict[str, None] = {}
        for site in sorted(self.sites, key=lambda s: s.line):
            seen.setdefault(site.paragraph_name, None)
        return list(seen)


@dataclass
class Unsupported:
    """A site no `.cut` directive can cover (`category is None`; STOP RUN,
    GOBACK and the sites the splicer answers itself are left out)."""

    label: str
    line: int
    paragraph: str
    reason: str


@dataclass
class DependencyList:
    program_id: str
    dependencies: list[Dependency]
    unsupported: list[Unsupported]
    #: Every file the program declares (FD and SD), upper case.
    files: list[str] = field(default_factory=list)


_KIND_ORDER = {
    "call": 0,
    "dyncall": 1,
    "file": 2,
    "sql": 3,
    "cics": 4,
    "dli": 5,
    "accept": 6,
    "initiate": 7,
    "generate": 8,
    "terminate": 9,
}


def group_dependencies(
    ast: Any, surface: MockSurface, origin_line: dict[int, int] | None = None
) -> DependencyList:
    """The program's dependencies, in kind order then first line.
    *origin_line* maps a line of the COPY-expanded source to the program
    file's own line: an SQL / CICS / DLI id is built from that line, so it
    does not move with the copybook search path."""
    from lucille.cobol.api import ProgramLayoutIndex

    index = ProgramLayoutIndex.build(ast)
    assigns = select_assigns(ast)
    origin = origin_line or {}
    found: dict[str, Dependency] = {}
    unsupported: list[Unsupported] = []
    for site in sorted(surface.boundary_sites, key=lambda s: s.line):
        if site.category is None:
            # STOP RUN / GOBACK are judged per case (usually safe) and the
            # splicer answers the console ones itself: neither is a choice.
            if site.label not in _TERMINATOR_LABELS and not is_answered_site(site):
                unsupported.append(_unsupported(site))
            continue
        for dependency in _dependencies_of(site, index, assigns):
            if dependency.kind in STATEMENT_KINDS:
                dependency.id = _statement_id(
                    found, dependency.kind, origin.get(site.line, site.line)
                )
            kept = found.setdefault(dependency.id, dependency)
            if kept is not dependency:
                _merge(kept, dependency)
    _mark_partners(found)
    ordered = sorted(
        found.values(), key=lambda d: (_KIND_ORDER.get(d.kind, 99), d.lines[0], d.id)
    )
    return DependencyList(
        str(getattr(ast, "program_name", "") or ""),
        ordered,
        unsupported,
        sorted(str(name).upper() for name in index.file_names()),
    )


def _statement_id(found: dict[str, Dependency], kind: str, line: int) -> str:
    """`sql:<line>`; `sql:<line>.2`, ... for the next statements on that line
    (two on one line, or several from one copybook, which all map to its
    COPY statement's line)."""
    ident = f"{kind}:{line}"
    number = 2
    while ident in found:
        ident = f"{kind}:{line}.{number}"
        number += 1
    return ident


def _unsupported(site: BoundarySite) -> Unsupported:
    reason = site.unspliceable_reason or (
        f"a {site.label} statement no MOCK directive covers"
    )
    return Unsupported(site.label, site.line, site.paragraph_name, reason)


def _merge(kept: Dependency, more: Dependency) -> None:
    kept.sites.extend(more.sites)
    for operation in more.operations:
        if operation not in kept.operations:
            kept.operations.append(operation)
    for record in more.records:
        if record not in kept.records:
            kept.records.append(record)
    for partner in more.partners:
        if partner not in kept.partners:
            kept.partners.append(partner)
    kept.mq = kept.mq or more.mq


def _dependencies_of(
    site: BoundarySite, index: Any, assigns: dict[str, str | None]
) -> list[Dependency]:
    category = site.category
    assert category is not None
    if category in (MockCategory.CALL, MockCategory.DYNCALL):
        return [_call_dependency(site, category)]
    if category in FILE_OP_CATEGORIES or category in (
        MockCategory.SORT,
        MockCategory.MERGE,
        MockCategory.RELEASE,
        MockCategory.RETURN,
    ):
        return _file_dependencies(site, index, assigns)
    if category is MockCategory.SQL:
        return [_exec_dependency(site, "sql")]
    if category is MockCategory.CICS:
        return [_exec_dependency(site, "cics")]
    if category is MockCategory.DLI:
        return [_exec_dependency(site, "dli")]
    if category is MockCategory.ACCEPT:
        name = str(site.keys[0] if site.keys else "").strip().upper()
        return [
            Dependency(
                f"accept:{name}",
                "accept",
                name,
                [site],
                real_reason=MOCK_ONLY_REASONS["accept"],
            )
        ]
    if category in REPORT_WRITER_KINDS:
        return _report_dependencies(site, category)
    # Covered by its MOCK, not a dependency a user keeps real (no other
    # category is a boundary site today).
    name = str(site.keys[0] if site.keys else category.value).strip().upper()
    return [
        Dependency(
            f"{category.value.lower()}:{name}",
            category.value.lower(),
            name,
            [site],
            real_reason=f"{category.value} is always mocked",
        )
    ]


def _call_dependency(site: BoundarySite, category: MockCategory) -> Dependency:
    """A static CALL (`call:`), or a dynamic one (`dyncall:`, always
    mocked). An MQI entry point is always mocked: a static CALL of one
    (`is_mq`) or a dynamic CALL that can only reach one (`mq_target`)."""
    name = str(site.keys[0] if site.keys else "").strip().upper()
    kind = "call" if category is MockCategory.CALL else "dyncall"
    mq = bool(site.is_mq if kind == "call" else site.mq_target)
    reason = None
    if mq:
        reason = MOCK_ONLY_REASONS["mq"]
    elif kind == "dyncall":
        reason = MOCK_ONLY_REASONS["dyncall"]
    return Dependency(f"{kind}:{name}", kind, name, [site], real_reason=reason, mq=mq)


def _report_dependencies(
    site: BoundarySite, category: MockCategory
) -> list[Dependency]:
    """INITIATE / TERMINATE name one report or more (one key each), GENERATE
    one report or detail group: one entry per name, always mocked."""
    kind = REPORT_WRITER_KINDS[category]
    names = dict.fromkeys(str(key).strip().upper() for key in site.keys if key)
    return [
        Dependency(
            f"{kind}:{name}",
            kind,
            name,
            [site],
            real_reason=(
                f"a Report Writer {category.value} is always mocked: its "
                f"MOCK {category.value} stands in for the report file"
            ),
            operations=[category.value],
        )
        for name in names or {category.value: None}
    ]


def _file_dependencies(
    site: BoundarySite, index: Any, assigns: dict[str, str | None]
) -> list[Dependency]:
    assert site.category is not None
    files: dict[str, Dependency] = {}
    for key in site.keys:
        name = str(key).strip().upper()
        file = file_of_key(index, name) or name
        facts = index.file_facts(file)
        organization = ((facts.organization if facts else None) or "SEQUENTIAL").upper()
        if facts is not None and facts.record_type == "SD":
            organization = "SD"
        operation = site.category.value
        if site.category is MockCategory.OPEN:
            mode = (site.open_modes or {}).get(file, "")
            operation = f"OPEN {mode}".strip()
        dependency = files.get(file)
        if dependency is None:
            dependency = Dependency(
                f"file:{file}",
                "file",
                file,
                [site],
                assign=assigns.get(file),
                dd=ddname_of_assign(assigns.get(file)),
                organization=organization,
                records=[str(r).upper() for r in (facts.record_names if facts else ())],
                real_reason=_file_real_reason(file, organization, facts),
            )
            files[file] = dependency
        if operation not in dependency.operations:
            dependency.operations.append(operation)
    partners = list(files)
    for dependency in files.values():
        dependency.partners = [p for p in partners if p != dependency.name]
    return list(files.values())


def _file_real_reason(file: str, organization: str, facts: Any) -> str | None:
    if facts is None:
        return (
            f"{file} has no record layout (no FD, or its record copybook was "
            f"not found): there is nothing to build its data from, so it stays "
            f"mocked"
        )
    if organization == "SD":
        return f"{file} is a SORT/MERGE work file (SD): it is always mocked"
    if organization not in REAL_ORGANIZATIONS and organization != "INDEXED":
        # an INDEXED file is real with FROM records, loaded by key
        return (
            f"{organization} files cannot be real: GnuCOBOL's are not VSAM "
            f"images, so {file} stays mocked"
        )
    return None


def _mark_partners(found: dict[str, Dependency]) -> None:
    """A file that shares a statement with one that cannot be real cannot
    be real either (the statement runs once, for both)."""
    changed = True
    while changed:
        changed = False
        for dependency in found.values():
            if dependency.kind != "file" or dependency.real_reason is not None:
                continue
            for partner in dependency.partners:
                other = found.get(f"file:{partner}")
                if other is not None and other.real_reason is not None:
                    dependency.real_reason = (
                        f"{dependency.name} shares a statement with {partner}, "
                        f"which cannot be real"
                    )
                    changed = True
                    break


def _exec_dependency(site: BoundarySite, kind: str) -> Dependency:
    statement = site.statement
    text = (site.match_text or "").strip()
    tables: list[str] = []
    if kind == "sql":
        verb = str(getattr(statement, "sql_type", "") or "").upper()
        tables = [str(t).upper() for t in (getattr(statement, "tables", None) or [])]
        if not verb or verb == "UNKNOWN":
            verb = text.split(" ", 1)[0] if text else "SQL"
        name = " ".join([verb, *tables[:2]]) if tables else verb
        cursor = getattr(statement, "cursor_name", None)
        if cursor and not tables:
            name = f"{verb} {str(cursor).upper()}"
    elif kind == "cics":
        command = str(getattr(statement, "cics_command", "") or "").upper()
        name = command or (text.split(" ", 1)[0] if text else "CICS")
    else:
        command = str(getattr(statement, "ims_command", "") or "").upper()
        name = f"DLI {command}" if command else "DLI"
    shown = (
        text if len(text) <= STATEMENT_CHARS else text[: STATEMENT_CHARS - 3] + "..."
    )
    return Dependency(
        f"{kind}:{site.line}",
        kind,
        name,
        [site],
        real_reason=MOCK_ONLY_REASONS[kind],
        tables=tables,
        statement=shown or None,
    )


def real_file_refusal(listed: DependencyList, names: Iterable[str]) -> str | None:
    """Why `generate --real-file` cannot keep the files *names* real, or None:
    a file the program does not have or never uses, one the list says stays
    mocked (its reason), or one sharing a statement with a file left out
    (the statement runs once, for both). The list is the one rule set:
    what it calls real-able is exactly what this accepts."""
    entries = {d.name: d for d in listed.dependencies if d.kind == "file"}
    chosen = list(dict.fromkeys(name.strip().upper() for name in names))
    for name in chosen:
        entry = entries.get(name)
        if entry is None:
            if name in listed.files:
                return f"{name} has no OPEN, READ or WRITE to make real"
            known = ", ".join(listed.files) or "none"
            return f"the program has no file {name} (its files: {known})"
        if entry.real_reason is not None:
            return entry.real_reason
    for name in chosen:
        # A partner that cannot be real already gave this file a reason
        # (`_mark_partners`): every one still missing can be named.
        missing = [p for p in entries[name].partners if p not in chosen]
        if missing:
            return (
                f"{name} shares a statement with {', '.join(missing)}: name "
                f"{'them' if len(missing) > 1 else 'it'} too (--real-file "
                f"{' --real-file '.join(missing)}) or keep {name} mocked"
            )
    return None


def as_json(dependency: Dependency, real: dict[str, Any]) -> dict[str, Any]:
    """The entry's JSON form; *real* is `{}`, `{"source": path}` or
    `{"reason": text}`."""
    doc: dict[str, Any] = {
        "id": dependency.id,
        "kind": dependency.kind,
        "name": dependency.name,
        "sites": len(dependency.sites),
        "lines": dependency.lines,
        "paragraphs": dependency.paragraphs,
        "real": real,
    }
    if dependency.kind in ("call", "dyncall"):
        doc["mq"] = dependency.mq
    if dependency.kind in REPORT_WRITER_KINDS.values():
        doc["operations"] = dependency.operations
    if dependency.kind == "file":
        doc.update(
            {
                "assign": dependency.assign,
                "dd": dependency.dd,
                "organization": dependency.organization,
                "operations": dependency.operations,
                "records": dependency.records,
                "partners": dependency.partners,
            }
        )
    if dependency.kind in ("sql", "cics", "dli"):
        doc["statement"] = dependency.statement
        doc["directive"] = dependency.directive
        if dependency.kind == "sql":
            doc["tables"] = dependency.tables
    return doc
