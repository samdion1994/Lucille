"""What the floorplan reads from a ``lu scan`` database."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from lucille.core import workdir
from lucille.jcl.api import effective_disposition
from lucille.scan import api as scan_api

#: The scan schemas this reader understands (``PRAGMA user_version`` on SQLite,
#: ``schema_meta`` on PostgreSQL): 3
#: added the ``entry_points`` and ``flow_nodes`` tables, read when present
#: (a scan whose flows could not be stored has neither); 4 added
#: ``business_rules`` and ``program_metrics``; 5 added the metrics of
#: ``lucille.scan.metrics`` (``program_overview``, ``risk``), read when present;
#: 10 added ``lint_findings`` and ``unused_code`` (``lucille.scan.findings``);
#: 11 added ``dataset_touches.generation`` and ``dataset_metrics.gdg`` /
#: ``gdg_limit``; 12 added ``data_relations`` (``lucille.scan.relations``);
#: 13 added ``runtime_stats`` (``lucille.scan.runtime_stats``).
SCHEMA_VERSIONS = (2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13)


class ScanDataError(Exception):
    """The database is missing, unreadable or of another schema version."""


@dataclass(frozen=True)
class ScanFile:
    """One row of ``files``."""

    id: int
    path: str
    language: str
    kind: str
    name: str
    parse_status: str
    error: str = ""
    sha256: str = ""
    #: What the member defines, by kind (``ims_segment``, ``table``, ...).
    defines: dict[str, list[str]] = field(default_factory=dict)
    #: How a program is started (``cics``, ``ims``, ``mq``; ``traits_json``,
    #: ``{}`` when the scan has no such column).
    traits: dict[str, Any] = field(default_factory=dict)


def _defines(raw: str | None) -> dict[str, list[str]]:
    """The ``defines_json`` of a ``files`` row; ``{}`` when absent or bad."""
    try:
        found = json.loads(raw) if raw else {}
    except ValueError:
        return {}
    if not isinstance(found, dict):
        return {}
    return {
        str(k): [str(x) for x in v] for k, v in found.items() if isinstance(v, list)
    }


@dataclass(frozen=True)
class ScanLink:
    """One row of ``connections`` (forward rows only)."""

    source_id: int
    source_name: str
    type: str
    target_name: str
    target_kind: str
    target_id: int | None
    resolution: str
    line: int | None
    detail: dict[str, Any] = field(default_factory=dict)
    #: What the source names (``transaction`` for a CICS transaction defined
    #: in a CSD member or in a job's in-stream DFHCSDUP input, ...).
    source_kind: str = ""
    #: Whether the row was derived by a whole-scan pass (e.g. COBOL-to-dataset).
    derived: bool = False


def access_type(link: ScanLink) -> str:
    """The link's type, except that a DD a utility loads whatever its DISP
    says (an IDCAMS ``REPRO OUTFILE(dd)`` into a ``DISP=SHR`` cluster, a
    sort's ``SORTOUT``; the scan marks it ``written_by``) is a
    ``creates_dataset``: a write, not the read its DISP alone suggests."""
    if link.type == "depends_on_dataset" and link.detail.get("written_by"):
        return "creates_dataset"
    return link.type


def is_scratch(link: ScanLink) -> bool:
    """True when a dataset row (JCL DD or derived ``COBOL_DATASET_*``) is
    job-internal scratch: marked ``scratch`` by the scan (``scratch_dds``),
    or bound to a DD that z/OS deletes at step end (``DISP=NEW``,
    ``DISP=(NEW,DELETE)``, or omitted DISP marked ``disp_defaulted``; fallback
    for older scan databases). False when neither ``scratch``, ``disp`` nor
    ``disp_defaulted`` is present (literal DSN, older scan database, or
    unexpanded PROC override)."""
    if link.detail.get("scratch"):
        return True
    disp = link.detail.get("disp")
    if not disp and not link.detail.get("disp_defaulted"):
        return False
    eff = effective_disposition(disp, temporary=bool(link.detail.get("temporary")))
    return eff.status == "NEW" and eff.normal == "DELETE"


#: How ``lucille.scan.jcl`` starts the warning of a job whose PROC expansion
#: raised (stored as the file's ``error``): such a job's rows were dropped.
_EXPANSION_FAILED = "PROC expansion failed"


def run_procs(scan: ScanData) -> set[int]:
    """File ids of PROC members a job runs, directly or through other PROCs
    (closure over the ``includes`` links to ``proc`` files, starting from the
    ``job`` files whose PROCs the scan expanded).

    Two kinds of link do not count: an ``INCLUDE MEMBER`` (``include_member``:
    it copies cards, nothing runs), and any link of a job whose expansion
    failed (``PROC expansion failed``): no expanded rows replace that PROC's
    own, so it stays listed with its own uses."""
    kinds = {f.id: f.kind for f in scan.files}
    calls: dict[int, set[int]] = {}
    for link in scan.links:
        if (
            link.type == "includes"
            and not link.detail.get("include_member")
            and link.target_id is not None
            and kinds.get(link.target_id) == "proc"
        ):
            calls.setdefault(link.source_id, set()).add(link.target_id)
    seen: set[int] = set()
    todo = [
        f.id
        for f in scan.files
        if f.kind == "job" and not f.error.startswith(_EXPANSION_FAILED)
    ]
    while todo:
        cur = todo.pop()
        for nxt in calls.get(cur, ()):
            if nxt not in seen:
                seen.add(nxt)
                todo.append(nxt)
    return seen


@dataclass(frozen=True)
class FlowNode:
    """One node of an entry point's call tree (scan schema 3,
    ``flow_nodes``), in depth-first order."""

    id: int
    parent_id: int | None
    depth: int
    name: str
    kind: str
    via: str | None
    file_id: int | None
    seen: bool
    detail: dict[str, Any] = field(default_factory=dict)


@dataclass
class EntryPoint:
    """A batch job, transaction or other entry point the scan found, with
    its call tree (scan schema 3, ``entry_points``)."""

    id: int
    kind: str
    name: str
    file_id: int
    nodes: list[FlowNode] = field(default_factory=list)
    #: The application programs it starts directly.
    programs: list[str] = field(default_factory=list)
    #: A transaction's CSD ``group``, a job's ``utilities``, ...
    detail: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ScanDataRelation:
    """One row of ``data_relations`` (scan schema 12)."""

    source_name: str
    source_kind: str
    target_name: str
    target_kind: str
    program: str = ""
    program_file_id: int | None = None
    job: str = ""
    job_file_id: int | None = None
    step: str = ""
    via: str = ""
    confidence: float = 0.8
    detail: dict[str, Any] = field(default_factory=dict)


@dataclass
class ScanData:
    """The files and connections of one scan."""

    repo_root: str
    scanned_at: str
    files: list[ScanFile]
    links: list[ScanLink]
    #: Empty for a schema 2 scan, which recorded none.
    entry_points: list[EntryPoint] = field(default_factory=list)
    #: Per COBOL program path, from ``business_rules`` and
    #: ``program_metrics`` (scan schema 4; empty before): ``rules`` as
    #: ``[text, kind, line, source, paragraph, copybook]``, ``counts`` per
    #: kind and ``complexity`` (``max``, ``total``, ``procedures``, ``worst``).
    rules: dict[str, dict[str, Any]] = field(default_factory=dict)
    #: The scan's schema version (``PRAGMA user_version``; 0 when unknown).
    version: int = 0
    #: Per program path, from the scan's metrics (schema 5; empty before):
    #: ``risk``, ``level``, ``reasons``, what a change reaches (``programs``,
    #: ``jobs``, ``entries``, ``datasets``), ``dead`` paragraphs, ``unused``
    #: fields, ``tokens`` to read it whole and ``tests`` (the last result,
    #: ``none`` without a suite).
    metrics: dict[str, dict[str, Any]] = field(default_factory=dict)
    #: The stored lint findings (schema 10; None before, or when not
    #: stored): ``(file id, rule, severity, message, path, line)``, ``path``
    #: and ``line`` the place the finding is in (a copybook's, when the
    #: program brought it in).
    lint: list[tuple[int, str, str, str, str, int | None]] | None = None
    #: What nothing uses (schema 10; empty before): ``(file id, kind, name,
    #: line, reason)`` per ``unused_code`` row.
    unused: list[tuple[int, str, str, int | None, str]] = field(default_factory=list)
    #: Derived dataflow relations (schema 12; empty before).
    data_relations: list[ScanDataRelation] = field(default_factory=list)
    #: Production runtime execution statistics (schema 13; empty before).
    runtime_stats: list[dict[str, Any]] = field(default_factory=list)


def _detail(text: str) -> dict[str, Any]:
    try:
        value = json.loads(text)
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def load_scan(db_path: Path | str) -> ScanData:
    """The scan stored in *db_path*; raises :class:`ScanDataError` when it
    cannot be read."""
    shown = scan_api.redact_db_url(db_path)
    if not scan_api.is_postgres_url(db_path) and not Path(db_path).is_file():
        raise ScanDataError(f"{shown} does not exist")
    try:
        con = scan_api.connect_database(db_path, readonly=True)
        try:
            # one scan's tables: a PostgreSQL scan landing meanwhile is not mixed in
            with scan_api.read_snapshot(con):
                return _read(con, shown)
        finally:
            con.close()
    except scan_api.DB_ERRORS as exc:
        raise ScanDataError(f"{shown} is unreadable: {exc}") from exc


def _read(con: scan_api.DbConnection, db_label: str) -> ScanData:
    version = scan_api.get_schema_version(con)
    if version not in SCHEMA_VERSIONS:
        raise ScanDataError(
            f"{db_label} has scan schema version {version}, not "
            f"{' or '.join(map(str, SCHEMA_VERSIONS))}; scan again with this lucille"
        )
    run = con.execute(
        "SELECT repo_root, finished_at FROM scans ORDER BY id DESC LIMIT 1"
    ).fetchone()
    columns = set(scan_api.table_columns(con, "files"))
    defines_col = "defines_json" if "defines_json" in columns else "NULL"
    traits_col = "traits_json" if "traits_json" in columns else "NULL"
    conn_cols = set(scan_api.table_columns(con, "connections"))
    derived_col = "derived" if "derived" in conn_cols else "0"
    files = [
        ScanFile(
            row[0],
            row[1],
            row[2],
            row[3],
            row[4],
            row[5],
            row[6] or "",
            row[7] or "",
            _defines(row[8]),
            _detail(row[9]) if row[9] else {},
        )
        for row in con.execute(
            "SELECT id, path, language, kind, name, parse_status, error, sha256,"
            f" {defines_col}, {traits_col} FROM files ORDER BY path"
        )
    ]
    links = [
        ScanLink(
            row[0],
            row[1],
            row[2],
            row[3],
            row[4],
            row[5],
            row[6],
            row[7],
            _detail(row[8]),
            row[9] or "",
            bool(row[10]),
        )
        for row in con.execute(
            "SELECT source_file_id, source_name, type, target_name, target_kind,"
            f" target_file_id, resolution, line, detail_json, source_kind, {derived_col}"
            " FROM connections"
            " ORDER BY id"
        )
    ]
    repo_root, scanned_at = run if run else ("", "")
    entries = _entry_points(con) if version >= 3 else []
    rules = _rules(con) if version >= 4 else {}
    metrics = _metrics(con) if version >= 5 else {}
    lint, unused = _findings(con) if version >= 10 else (None, [])
    rels = _data_relations(con) if version >= 12 else []
    stats = _runtime_stats(con) if version >= 13 else []
    return ScanData(
        repo_root,
        scanned_at,
        files,
        links,
        entries,
        rules,
        version,
        metrics,
        lint,
        unused,
        rels,
        stats,
    )


def _runtime_stats(con: scan_api.DbConnection) -> list[dict[str, Any]]:
    """``runtime_stats`` rows (schema 13; ``[]`` when absent)."""
    # checked first: on PostgreSQL a failed SELECT ends the read snapshot
    if not scan_api.has_table(con, "runtime_stats"):
        return []
    try:
        with scan_api.guarded_read(con, "floorplan_runtime_stats"):
            return scan_api.read_runtime_stats(con)
    except scan_api.DB_ERRORS:
        return []


def _relations_failed(con: scan_api.DbConnection) -> bool:
    """Whether the last scan recorded that it could not store its relations
    (``relations_error`` in ``scans.detail_json``): the rows left are an
    older scan's and may predate the field flows beside them."""
    try:
        with scan_api.guarded_read(con, "floorplan_scan_detail"):
            row = con.execute(
                "SELECT detail_json FROM scans ORDER BY id DESC LIMIT 1"
            ).fetchone()
        detail = json.loads(row[0]) if row and row[0] else {}
    except scan_api.DB_ERRORS:
        return False
    except ValueError:
        return False
    return isinstance(detail, dict) and bool(detail.get("relations_error"))


def _data_relations(con: scan_api.DbConnection) -> list[ScanDataRelation]:
    """``data_relations`` rows (schema 12; ``[]`` when absent, or when the
    last scan failed to store them, so lineage derives from the links)."""
    # checked first: on PostgreSQL a failed SELECT ends the read snapshot
    if _relations_failed(con) or not scan_api.has_table(con, "data_relations"):
        return []
    try:
        with scan_api.guarded_read(con, "floorplan_relations"):
            rows = con.execute(
                "SELECT source_name, source_kind, target_name, target_kind,"
                " program, program_file_id, job, job_file_id, step, via,"
                " confidence, detail_json FROM data_relations ORDER BY id"
            ).fetchall()
    except scan_api.DB_ERRORS:
        return []
    return [
        ScanDataRelation(
            row[0],
            row[1],
            row[2],
            row[3],
            row[4] or "",
            row[5],
            row[6] or "",
            row[7],
            row[8] or "",
            row[9] or "",
            float(row[10]),
            _detail(row[11]),
        )
        for row in rows
    ]


def _findings(
    con: scan_api.DbConnection,
) -> tuple[
    list[tuple[int, str, str, str, str, int | None]] | None,
    list[tuple[int, str, str, int | None, str]],
]:
    """``lint_findings`` and ``unused_code`` (None and [] when the scan
    could not store them: the tables are missing, or the metrics write
    failed and left them empty, which ``file_metrics`` empty beside stored
    files tells)."""
    try:
        with scan_api.guarded_read(con, "floorplan_findings"):
            (failed,) = con.execute(
                "SELECT EXISTS (SELECT 1 FROM files)"
                " AND NOT EXISTS (SELECT 1 FROM file_metrics)"
            ).fetchone()
            if failed:
                return None, []
            lint = [
                (row[0], row[1], row[2], row[3], row[4], row[5])
                for row in con.execute(
                    "SELECT file_id, rule, severity, message, path, line"
                    " FROM lint_findings ORDER BY id"
                )
            ]
            unused = [
                (row[0], row[1], row[2], row[3], row[4])
                for row in con.execute(
                    "SELECT file_id, kind, name, line, reason FROM unused_code ORDER BY id"
                )
            ]
    except scan_api.DB_ERRORS:
        return None, []
    return lint, unused


def _metrics(con: scan_api.DbConnection) -> dict[str, dict[str, Any]]:
    """The scan's stored metrics, per program path ({} when the scan could
    not store them)."""
    try:
        with scan_api.guarded_read(con, "floorplan_metrics"):
            rows = con.execute(
                "SELECT o.path, o.risk, o.risk_level, COALESCE(r.reasons_json, '[]'),"
                " o.blast_programs, o.blast_jobs, o.blast_entry_points,"
                " o.blast_datasets, o.dead_paragraphs, o.unused_fields, o.tokens,"
                " o.test_result FROM program_overview o"
                " LEFT JOIN risk r ON r.file_id = o.file_id"
            ).fetchall()
    except scan_api.DB_ERRORS:
        return {}
    return {
        row[0]: {
            "risk": row[1],
            "level": row[2],
            "reasons": _list(row[3]),
            "programs": row[4] or 0,
            "jobs": row[5] or 0,
            "entries": row[6] or 0,
            "datasets": row[7] or 0,
            "dead": row[8] or 0,
            "unused": row[9] or 0,
            "tokens": row[10] or 0,
            "tests": row[11],
        }
        for row in rows
    }


def _rules(con: scan_api.DbConnection) -> dict[str, dict[str, Any]]:
    """``business_rules`` and ``program_metrics``, per program path."""
    out: dict[str, dict[str, Any]] = {}
    for path, *m in con.execute(
        "SELECT f.path, m.validations, m.calculations, m.decisions,"
        " m.max_complexity, m.total_complexity, m.paragraphs, m.worst_paragraph"
        " FROM program_metrics m JOIN files f ON f.id = m.file_id"
    ):
        out[path] = {
            "rules": [],
            "counts": {"validation": m[0], "calculation": m[1], "decision": m[2]},
            "complexity": {
                "max": m[3],
                "total": m[4],
                "procedures": m[5],
                "worst": m[6],
            },
        }
    for path, *row in con.execute(
        "SELECT f.path, r.text, r.kind, r.line, r.source, r.paragraph, r.copybook"
        " FROM business_rules r JOIN files f ON f.id = r.file_id"
        " ORDER BY r.file_id, r.seq"
    ):
        if path in out:
            out[path]["rules"].append(row)
    return out


#: The entry point kinds the map reads: the batch jobs and CICS transactions
#: it draws flows for, and the IMS transactions and MQ listeners of the
#: Transactions menu (``screens.build_screens``).
ENTRY_KINDS = ("batch_job", "cics_transaction", "ims_transaction", "mq_listener")


def _list(text: str | None) -> list[str]:
    try:
        value = json.loads(text or "[]")
    except ValueError:
        return []
    return [str(v) for v in value] if isinstance(value, list) else []


def _entry_points(con: scan_api.DbConnection) -> list[EntryPoint]:
    tables = scan_api.list_tables(con)
    if not {"entry_points", "flow_nodes"} <= tables:
        return []
    kinds = ", ".join(f"'{k}'" for k in ENTRY_KINDS)
    entries = {
        row[0]: EntryPoint(
            row[0], row[1], row[2], row[3], [], _list(row[4]), _detail(row[5])
        )
        for row in con.execute(
            "SELECT id, kind, name, file_id, programs_json, detail_json"
            f" FROM entry_points WHERE kind IN ({kinds}) ORDER BY id"
        )
    }
    # only the nodes the map can show: members, not datasets, tables, ...
    for row in con.execute(
        "SELECT n.entry_point_id, n.id, n.parent_id, n.depth, n.name, n.kind,"
        " n.via, n.file_id, n.seen, n.detail_json FROM flow_nodes n"
        " JOIN entry_points e ON e.id = n.entry_point_id"
        f" WHERE e.kind IN ({kinds}) AND n.file_id IS NOT NULL ORDER BY n.id"
    ):
        entry = entries.get(row[0])
        if entry is not None:
            entry.nodes.append(
                FlowNode(
                    row[1],
                    row[2],
                    row[3],
                    row[4],
                    row[5],
                    row[6],
                    row[7],
                    bool(row[8]),
                    _detail(row[9]),
                )
            )
    return list(entries.values())


def map_scan_db(out: Path) -> Path | str:
    """The scan database the map in *out* was built from: its own
    ``.cache/scan.db``, else the PostgreSQL database the checkout configures
    (``LUCILLE_DB_URL`` or ``[scan] db``, which a default ``lu floorplan
    build`` scans into: :func:`configured_map_db`), else the checkout's
    database beside the map folder, ``.lucille/lucille-connections.db``
    (``lu floorplan build`` reads that one, up to date, when ``lu scan``
    wrote it, instead of keeping a second database)."""
    own = out / ".cache" / "scan.db"
    if own.is_file():
        return own
    configured = configured_map_db(out)
    if configured is not None:
        return configured
    root = _map_checkout(out)
    if root is None:
        return own
    # the checkout's database in either layout: a map moved into .lucille/
    # before its root database was, or a map still at the root whose
    # database a scan already moved; default_db moves nothing here and
    # refuses an old database whose journal a failed move left in .lucille/
    checkout = workdir.default_db(root, migrate=False)
    if checkout.is_file() and not checkout.is_symlink():
        return checkout
    return own


def _map_checkout(out: Path) -> Path | None:
    """The checkout the map folder *out* belongs to, found through a link to
    the map folder (maps/current -> .lucille/floorplan); None when its
    ``.lucille`` is a link, which must not pick a database outside it."""
    # the map folder's parent as written, links not followed
    written = Path(os.path.abspath(out)).parent
    if written.name == workdir.DIR and written.is_symlink():
        return None
    # then the map's real place
    beside = out.resolve().parent
    root = beside.parent if beside.name == workdir.DIR else beside
    if workdir.path(root).is_symlink():
        return None
    return root


def configured_map_db(out: Path) -> str | None:
    """The PostgreSQL database the checkout of the map folder *out*
    configures: looked up from the folder as written, then from the
    checkout a link to the map folder leads to (:func:`_map_checkout`)."""
    beside_map = Path(os.path.abspath(out)).parent
    written_root = beside_map.parent if beside_map.name == workdir.DIR else beside_map
    roots = [written_root]
    resolved = _map_checkout(out)
    if resolved is not None and resolved != written_root:
        roots.append(resolved)
    for root in roots:
        configured = scan_api.configured_db(root)
        if configured is not None and scan_api.is_postgres_url(configured):
            return configured
    return None
