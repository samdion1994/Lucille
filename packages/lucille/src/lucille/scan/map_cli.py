"""``lu entry-points`` and ``lu call-tree``: the batch jobs and online
transactions a scan database records, and everything each one reaches.

Both read the database ``lu scan`` writes (``--db``, default
``./.lucille/lucille-connections.db``). When there is none, they scan ``--repo``
(default: the current directory) into it first, as ``lu scan`` would. The
default database, when it exists, is first brought up to date by an
incremental scan of the repository it was scanned from, so an answer never
predates an edit; a database named with ``--db`` is read as it is. Exit
codes: 0 done, 2 a usage error, an unreadable database, a ``--repo`` that is
no directory, or a name that matches nothing.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from collections.abc import Sequence
from pathlib import Path

from lucille.core.db import (
    DB_ERRORS,
    DatabaseError,
    DbConnection,
    PostgresUnavailableError,
    get_schema_version,
    has_table,
    is_postgres_url,
    read_snapshot,
    redact_db_url,
    resolve_db,
)
from lucille.scan import db as scan_db
from lucille.scan.call_tree import MAX_DEPTH, CallTree, Node, build_tree
from lucille.scan.cli import DEFAULT_DB
from lucille.scan.entry_points import (
    BATCH_JOB,
    IMS_ONLINE_REGIONS,
    KINDS,
    EntryPoint,
    ScanGraph,
    find_entry_points,
    load_graph,
)

#: The schema version that added the program traits (``files.traits_json``).
TRAITS_VERSION = 3
#: The kind of a call tree asked for by the name of a program that is no
#: entry point.
PROGRAM = "program"


def _common(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--db",
        default=None,
        metavar="FILE|URL",
        help="the database `lu scan` wrote (SQLite file or postgresql:// URL); "
        "one named here is read as it is "
        f"(scanned from --repo first when it does not exist). Default: "
        f"./{DEFAULT_DB}, scanned from --repo when missing and otherwise "
        "first brought up to date with the files that changed",
    )
    parser.add_argument(
        "--repo",
        default=".",
        metavar="DIR",
        help="the repository to scan when --db does not exist yet (default: "
        "the current directory); an existing database is read as it is",
    )
    parser.add_argument(
        "--kind",
        action="append",
        choices=KINDS,
        help="only entry points of this kind (repeatable)",
    )
    parser.add_argument(
        "--format", choices=("text", "json"), default="text", help="output format"
    )


def _parse(
    parser: argparse.ArgumentParser, argv: Sequence[str]
) -> argparse.Namespace | int:
    """The parsed arguments, or the exit code of ``--help`` or a usage error."""
    try:
        return parser.parse_args(list(argv))
    except SystemExit as exc:
        return exc.code if isinstance(exc.code, int) else 2


def _scan_first(db: str, repo: str) -> str | None:
    """Scan *repo* into *db*, which does not exist yet; why not, on failure."""
    from lucille.scan.runner import scan_repository

    shown = redact_db_url(db)
    if not Path(repo).is_dir():
        return f"no database at {shown}, and --repo {repo} is not a directory"
    print(f"no database at {shown}: scanning {repo} into it first", file=sys.stderr)
    try:
        summary = scan_repository(Path(repo), db, store_results=True)
    except (OSError, sqlite3.Error, DatabaseError) as exc:
        return f"cannot write {shown}: {exc}"
    if summary.results and summary.results.get("error"):
        error = summary.results["error"]
        if not is_postgres_url(db):
            try:
                Path(db).unlink(missing_ok=True)
            except OSError as exc:
                return (
                    f"scan stored incomplete results in {shown}: {error} "
                    f"(could not remove {shown}: {exc})"
                )
        return f"scan stored incomplete results in {shown}: {error}"
    return None


def _incomplete(target: Path | str) -> bool:
    """Whether the PostgreSQL database *target* holds a scan whose results
    a failed fill left incomplete (:func:`_scan_first` keeps it, where a
    SQLite file is removed): scanned again, not read as it is."""
    from lucille.scan.results import results_failed

    if not is_postgres_url(target):
        return False
    try:
        con = scan_db.connect(target, readonly=True)
        try:
            row = con.execute(
                "SELECT detail_json FROM scans ORDER BY id DESC LIMIT 1"
            ).fetchone()
        finally:
            con.close()
    except DB_ERRORS:
        return False  # unreadable: the read that follows says why
    return row is not None and results_failed(row[0])


def _rescan_incomplete(db: str) -> str | None:
    """Scan the repository the PostgreSQL database *db* was last scanned
    from into it again (its results were left incomplete); why not, on
    failure. Never the current folder: that would put another repository's
    scan in its place."""
    from lucille.scan.runner import scan_repository

    shown = redact_db_url(db)
    root = _scanned_root(db)
    if root is None:
        return (
            f"{shown} holds a scan whose results are incomplete, and the "
            "repository it was scanned from is not there: run `lu scan` on "
            "that repository again"
        )
    print(
        f"{shown} holds incomplete results: scanning {root} into it again",
        file=sys.stderr,
    )
    try:
        summary = scan_repository(root, db, store_results=True)
    except (OSError, sqlite3.Error, DatabaseError) as exc:
        return f"cannot write {shown}: {exc}"
    if summary.results and summary.results.get("error"):
        return f"scan stored incomplete results in {shown}: {summary.results['error']}"
    return None


def _checkout_of(path: Path) -> Path | None:
    """The checkout a database in its ``.lucille`` folder belongs to."""
    resolved = path.resolve()
    if resolved.parent.name != ".lucille":
        return None
    return resolved.parent.parent


def _holds_scanned_files(path: Path | str, folder: Path) -> bool:
    """Whether *folder* is a copy of the checkout the database at *path*
    scanned, not a folder the database was only put in: most of the files
    it read (a sample of up to 50) are in *folder*. Content is not
    compared: a copy is usually copied to be edited."""
    try:
        con = scan_db.connect(path, readonly=True)
        try:
            rows = con.execute("SELECT path FROM files LIMIT 50").fetchall()
        finally:
            con.close()
    except DB_ERRORS:
        return False
    found = sum((folder / str(row[0])).is_file() for row in rows)
    return bool(rows) and 2 * found > len(rows)


def _scanned_root(path: Path | str) -> Path | None:
    """The repository the database at *path* was last scanned from, when it
    is still a directory."""
    try:
        con = scan_db.connect(path, readonly=True)
        try:
            row = con.execute(
                "SELECT repo_root FROM scans ORDER BY id DESC LIMIT 1"
            ).fetchone()
        finally:
            con.close()
    except DB_ERRORS:
        return None
    if row is None or not row[0] or not Path(row[0]).is_dir():
        return None
    return Path(row[0])


def _stored_suites(con: DbConnection) -> set[str]:
    """Relative paths of ``.cut`` suites recorded in ``test_status``."""
    if not has_table(con, "test_status"):
        return set()
    try:
        rows = con.execute("SELECT suites_json FROM test_status").fetchall()
    except DB_ERRORS:
        return set()
    suites: set[str] = set()
    for (raw,) in rows:
        try:
            entries = json.loads(raw)
        except ValueError:
            continue
        if isinstance(entries, list):
            for entry in entries:
                if isinstance(entry, list) and entry and isinstance(entry[0], str):
                    suites.add(entry[0])
    return suites


def _stored_auxiliary(detail_json: str) -> dict[str, list[int]] | None:
    """The ``auxiliary`` stamp map recorded in ``scans.detail_json``, or None."""
    try:
        detail = json.loads(detail_json)
    except ValueError:
        return None
    if not isinstance(detail, dict):
        return None
    aux = detail.get("auxiliary")
    if aux is None:
        return {}
    if isinstance(aux, dict) and all(
        isinstance(k, str)
        and isinstance(v, list)
        and all(isinstance(n, int) and not isinstance(n, bool) for n in v)
        for k, v in aux.items()
    ):
        return aux
    return None


def _auxiliary_up_to_date(
    root: Path,
    recorded: dict[str, list[int]],
    stored_suites: set[str],
) -> bool:
    """Whether ``lucille.toml``, ``.cut`` suites, mock artifact
    directories/JSON files, and JCL control-card members match the snapshot
    recorded by the last scan."""
    from lucille.scan.mock_results import auxiliary_stamps

    if any(not (root / rel).is_file() for rel in stored_suites):
        return False
    return auxiliary_stamps(root) == recorded


def _same_extractor(detail_json: str | None) -> bool:
    """Whether the scan recorded in *detail_json* ran this extractor
    (``extract_version``; a scan from before it was recorded did not)."""
    from lucille.scan.runner import EXTRACT_VERSION

    try:
        detail = json.loads(detail_json or "{}")
    except ValueError:
        return False
    return isinstance(detail, dict) and detail.get("extract_version") == (
        EXTRACT_VERSION
    )


def _results_stored(detail_json: str | None) -> bool:
    """Whether the scan recorded in *detail_json* ran with ``store_results=True``."""
    try:
        detail = json.loads(detail_json or "{}")
    except ValueError:
        return False
    return isinstance(detail, dict) and detail.get("results_stored") is True


def _scan_row_current(
    detail_json: str | None, *, has_cobol: bool, require_results: bool
) -> bool:
    """Whether the latest ``scans`` row's *detail_json* matches this extractor
    and holds complete relations and (when required) stored COBOL results."""
    from lucille.scan.relations import relations_failed
    from lucille.scan.results import results_failed

    if not _same_extractor(detail_json):
        # schema and version match, but another extractor wrote it
        return False
    if relations_failed(detail_json):
        # its dataflow relations were not stored: scan again to retry
        return False
    if results_failed(detail_json):
        # a fill command failed: its stored results are incomplete
        return False
    if require_results and has_cobol and not _results_stored(detail_json):
        # scanned with --no-results: refresh to populate stored COBOL results
        return False
    return True


def _up_to_date(path: Path | str, root: Path, *, require_results: bool = False) -> bool:
    """Whether the database at *path* already describes *root* as it is:
    written by this lucille, with the same files, control members, test
    suites, mock artifacts and config at the same modification times. Then
    there is nothing to scan (the scan would rewrite the whole database to
    say the same)."""
    from lucille import __version__
    from lucille.scan import store
    from lucille.scan.discover import discover
    from lucille.scan.runner import configured_extensions

    try:
        con = scan_db.connect(path, readonly=True)
        try:
            if get_schema_version(con) != store.SCHEMA_VERSION:
                return False
            last = con.execute(
                "SELECT lucille_version, detail_json FROM scans ORDER BY id DESC LIMIT 1"
            ).fetchone()
            stored = dict(con.execute("SELECT path, mtime FROM files"))
            stored_suites = _stored_suites(con)
            has_cobol = (
                con.execute(
                    "SELECT 1 FROM files WHERE language = 'cobol' AND kind = 'program'"
                    " LIMIT 1"
                ).fetchone()
                is not None
            )
        finally:
            con.close()
        if last is None or last[0] != __version__:
            return False
        if not _scan_row_current(
            last[1], has_cobol=has_cobol, require_results=require_results
        ):
            return False
        recorded_aux = _stored_auxiliary(last[1])
        if recorded_aux is None:
            return False
        found = {
            source.rel: source.path.stat().st_mtime
            for source in discover(root, program_suffixes=configured_extensions(root))
        }
        if found != stored:
            return False
        return _auxiliary_up_to_date(root, recorded_aux, stored_suites)
    except (OSError, sqlite3.Error, DatabaseError):
        return False


def _refresh(path: Path | str) -> str | None:
    """Bring the default database up to date with its repository: an
    incremental scan, which reads only the files that changed. A database
    that cannot be refreshed is read as it is, with a warning: an answer
    from before an edit must not pass for a current one unnoticed. A copy
    of another checkout's database that cannot be scanned again is not
    read: why is returned."""
    from lucille.scan.runner import scan_repository

    shown = redact_db_url(path)
    root = _scanned_root(path)
    owner = _checkout_of(path) if isinstance(path, Path) else None
    if (
        owner is not None
        and (root is None or root.resolve() != owner)
        and _holds_scanned_files(path, owner)
    ):
        # a checkout copied with its .lucille folder: the database still
        # names the original, whose files are not this checkout's
        print(
            f"note: {shown} was scanned from {root or 'another folder'}, not "
            f"{owner}: scanning {owner} into it again",
            file=sys.stderr,
        )
        try:
            scan_repository(owner, path, store_results=True)
        except (OSError, sqlite3.Error, DatabaseError) as exc:
            # read as it is, it would answer for the original checkout
            return (
                f"{shown} holds the scan of {root or 'another folder'}, and "
                f"{owner} could not be scanned into it ({exc})"
            )
        return None
    if root is None:
        print(
            f"warning: {shown} could not be brought up to date (the repository "
            "it was scanned from is not there); it is read as it is",
            file=sys.stderr,
        )
        return None
    if _up_to_date(path, root, require_results=True):
        return None
    try:
        scan_repository(root, path, incremental=True, store_results=True)
    except (OSError, sqlite3.Error, DatabaseError) as exc:
        print(
            f"warning: {shown} could not be brought up to date ({exc}); it is "
            "read as it is",
            file=sys.stderr,
        )
    return None


def _open(db: str | None, repo: str) -> ScanGraph | str:
    """The graph of the database at *db*, or why it cannot be read. With no
    *db* named, the default one: scanned from *repo* first when there is
    none, else brought up to date with the files that changed since."""
    named = db is not None
    target = resolve_db(db, repo, default_dir=".")
    shown = redact_db_url(target)
    if not is_postgres_url(target) and Path(target).is_dir():
        return f"database path {shown} is a directory, not a scan database file"
    try:
        exists = scan_db.db_exists(target)
    except PostgresUnavailableError as exc:
        return str(exc)
    if not exists:
        problem = _scan_first(str(target), repo)
        if problem is not None:
            return problem
    elif _incomplete(target):
        problem = _rescan_incomplete(str(target))
        if problem is not None:
            return problem
    elif not named:
        refused = _refresh(target)
        if refused is not None:
            return refused
    try:
        con = scan_db.connect(target, readonly=True)
        try:
            version = get_schema_version(con)
            if version < TRAITS_VERSION:
                print(
                    f"warning: {shown} is a schema version {version} database: it"
                    " records no CICS, IMS or MQ program traits, so only batch"
                    " jobs and CSD transactions are found (scan again)",
                    file=sys.stderr,
                )
            # one scan's files and connections, not a mix of two
            with read_snapshot(con):
                return load_graph(con)
        finally:
            con.close()
    except DB_ERRORS as exc:
        return f"cannot read {shown}: {exc}"


def _filtered(graph: ScanGraph, kinds: Sequence[str] | None) -> list[EntryPoint]:
    found = find_entry_points(graph)
    return [e for e in found if not kinds or e.kind in kinds]


def _ims_note(entry: EntryPoint) -> str:
    """``  [IMS MPP, online: sysgen]`` for an IMS entry point, the regions of
    a job's IMS steps (``  [IMS BMP: LOANPMT]``), else empty."""
    region = entry.detail.get("ims_region")
    if region:
        side = "online" if region in IMS_ONLINE_REGIONS else "batch"
        return f"  [IMS {region}, {side}: {entry.detail.get('ims_region_basis')}]"
    steps = entry.detail.get("ims_steps") or []
    if steps:
        named = ", ".join(f"{s['region']} {s['program']}" for s in steps)
        return f"  [IMS batch: {named}]"
    return ""


def _entry_line(entry: EntryPoint) -> str:
    programs = ", ".join(entry.programs)
    line = f"{entry.kind:<17} {entry.name:<10} {programs}  ({entry.path})"
    return line + _ims_note(entry)


def entry_points_main(argv: Sequence[str], prog: str = "lu entry-points") -> int:
    """Run ``lu entry-points``."""
    parser = argparse.ArgumentParser(
        prog=prog,
        description=(
            "List the batch jobs (every JCL job, utility-only ones included) and "
            "online transactions (CSD transactions, CICS programs, IMS "
            "message programs, MQ listeners) a `lu scan` database records. "
            "With no database yet, --repo is scanned into --db first."
        ),
    )
    _common(parser)
    args = _parse(parser, argv)
    if isinstance(args, int):
        return args
    graph = _open(args.db, args.repo)
    if isinstance(graph, str):
        print(f"{prog}: {graph}", file=sys.stderr)
        return 2
    entries = _filtered(graph, args.kind)
    if args.format == "json":
        print(json.dumps([e.to_dict() for e in entries], indent=2))
        return 0
    for entry in entries:
        print(_entry_line(entry))
    counts = ", ".join(
        f"{kind} {n}" for kind in KINDS if (n := sum(e.kind == kind for e in entries))
    )
    print(f"{len(entries)} entry points" + (f": {counts}" if counts else ""))
    return 0


def _program_entry(graph: ScanGraph, name: str) -> list[EntryPoint]:
    """A program or exec called *name*, or a job that is no entry point (it
    runs only utilities), walked as if it were an entry point."""
    found = [
        EntryPoint(PROGRAM, f.name, f.id, f.path, [f.name])
        for f in graph.files.values()
        if f.name == name and f.kind in ("program", "exec")
    ]
    jobs = {
        row.source_file_id
        for row in graph.rows
        if row.source_kind == "job" and row.source_name == name
    }
    for file_id in sorted(jobs):
        f = graph.files[file_id]
        found.append(EntryPoint(BATCH_JOB, name, f.id, f.path))
    return found


def _select(
    graph: ScanGraph, args: argparse.Namespace
) -> tuple[list[EntryPoint], list[str]]:
    """The entry points the arguments name, and the names that match none."""
    entries = _filtered(graph, args.kind)
    if args.all:
        return entries, []
    chosen: list[EntryPoint] = []
    missing: list[str] = []
    for raw in args.names:
        name = raw.strip().upper()
        found = [e for e in entries if e.name == name]
        if not found and not args.kind:
            found = _program_entry(graph, name)
        if not found:
            missing.append(raw)
        chosen.extend(e for e in found if e not in chosen)
    return chosen, missing


def _label(node: Node) -> str:
    via = "xctl" if node.detail.get("cics_command") == "XCTL" else node.via
    parts = [f"{via} " if via else "", node.name, f" [{node.kind}]"]
    if node.resolution != "resolved":
        parts.append(f" {node.resolution}")
    if node.path and node.via:
        parts.append(f"  {node.path}")
    if node.seen:
        parts.append("  (see above)")
    return "".join(parts)


def _render(node: Node, prefix: str, lines: list[str]) -> None:
    for index, child in enumerate(node.children):
        last = index == len(node.children) - 1
        lines.append(f"{prefix}{'`-- ' if last else '|-- '}{_label(child)}")
        _render(child, prefix + ("    " if last else "|   "), lines)


def format_tree(tree: CallTree, summary_only: bool = False) -> str:
    """*tree* as indented text, then its summary."""
    entry = tree.entry
    lines = [f"{entry.kind} {entry.name}  ({entry.path})"]
    if not summary_only:
        _render(tree.root, "", lines)
    for key, names in tree.summary().items():
        lines.append(f"  {key} ({len(names)}): {', '.join(names)}")
    return "\n".join(lines)


def call_tree_main(argv: Sequence[str], prog: str = "lu call-tree") -> int:
    """Run ``lu call-tree``."""
    parser = argparse.ArgumentParser(
        prog=prog,
        description=(
            "Map everything a batch job or transaction reaches: the programs, "
            "REXX execs and copybooks it runs, calls and includes (walked), "
            "and the PROCs, datasets, files, tables, IMS segments, CICS files, "
            "MQ / DL/I calls and utilities they name. NAME is a job name, a "
            "TRANSID or a program; a program that is no entry point is walked "
            "from itself. With no database yet, --repo is scanned into --db "
            "first."
        ),
    )
    parser.add_argument("names", nargs="*", metavar="NAME", help="what to map")
    parser.add_argument(
        "--all", action="store_true", help="map every entry point (with --kind: of it)"
    )
    parser.add_argument(
        "--depth",
        type=int,
        default=MAX_DEPTH,
        metavar="N",
        help=f"how many levels to walk (default {MAX_DEPTH})",
    )
    parser.add_argument(
        "--summary",
        action="store_true",
        help="print only the names reached, by category, not the tree",
    )
    _common(parser)
    args = _parse(parser, argv)
    if isinstance(args, int):
        return args
    if args.names and args.all:
        parser.print_usage(sys.stderr)
        print(f"{prog}: error: pass names or --all, not both", file=sys.stderr)
        return 2
    if not args.names and not args.all:
        parser.print_usage(sys.stderr)
        print(
            f"{prog}: error: name a job, transaction or program, or pass --all",
            file=sys.stderr,
        )
        return 2
    graph = _open(args.db, args.repo)
    if isinstance(graph, str):
        print(f"{prog}: {graph}", file=sys.stderr)
        return 2
    entries, missing = _select(graph, args)
    for name in missing:
        print(f"{prog}: no entry point or program named {name!r}", file=sys.stderr)
    trees = [build_tree(graph, e, max(args.depth, 0)) for e in entries]
    if args.format == "json":
        print(json.dumps([t.to_dict() for t in trees], indent=2))
    elif trees:
        print("\n\n".join(format_tree(t, args.summary) for t in trees))
    elif args.all:
        print(f"{prog}: no entry point to map", file=sys.stderr)
    return 2 if missing else 0
