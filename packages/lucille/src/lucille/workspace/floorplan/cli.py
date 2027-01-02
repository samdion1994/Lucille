"""``lu floorplan build|describe|query|serve``: map a checkout."""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from lucille.core import preprocessors, workdir
from lucille.core.ai import AIError, add_ai_flags, resolve_ai_config
from lucille.core.config import ConfigError
from lucille.scan import api as scan_api
from lucille.workspace.floorplan import saved
from lucille.workspace.floorplan.architecture import (
    ArchitectureError,
    load_architecture,
    load_descriptions,
)
from lucille.workspace.floorplan.describe import write_worksheets
from lucille.workspace.floorplan.describe_fill import (
    DEFAULT_BATCH_SIZE,
    FillReport,
    fill_descriptions,
)
from lucille.workspace.floorplan.graph import build_graph
from lucille.workspace.floorplan.health import cobol_lint
from lucille.workspace.floorplan.modes import MODES
from lucille.workspace.floorplan.page import render_page
from lucille.workspace.floorplan.query import (
    KINDS,
    GraphQuery,
    QueryError,
    load_graph,
)
from lucille.workspace.floorplan.scan_data import (
    ScanData,
    ScanDataError,
    load_scan,
    map_scan_db,
)
from lucille.workspace.floorplan.scan_facts import (
    ScanError,
    ScanFacts,
    add_ids,
    map_ids,
)

#: The map folder, in the repository's .lucille/ unless --out names another.
MAP_DIR = f"{workdir.DIR}/{workdir.FLOORPLAN}"
#: The scan database kept in the map folder between builds.
CACHE_DB = Path(".cache") / "scan.db"


def _common(verb: argparse.ArgumentParser) -> None:
    verb.add_argument(
        "repo",
        nargs="?",
        default=".",
        help="the repository (a directory) to map (default: the current directory)",
    )
    verb.add_argument(
        "--out",
        metavar="DIR",
        help=f"the map folder (default: <repo>/{MAP_DIR}); it ignores itself in git",
    )
    verb.add_argument(
        "--db",
        metavar="FILE",
        help="read this `lu scan` database instead of scanning",
    )
    verb.add_argument(
        "--no-progress",
        action="store_true",
        help="do not show build or scan progress on stderr",
    )


def _parser(prog: str) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=prog,
        description=(
            "Draw an interactive map of a mainframe checkout: programs, "
            "copybooks, jobs and definitions grouped into parts, the calls, "
            "includes and job steps between them, and the tables, datasets "
            "and IMS databases they use. The viewer is floorplan's "
            "(github.com/haydenschmitty/floorplan, MIT)."
        ),
    )
    verbs = parser.add_subparsers(dest="verb", metavar="<verb>")
    build = verbs.add_parser(
        "build",
        help="Scan the checkout and write .lucille/floorplan/index.html and graph.json",
        description=(
            "Scan the checkout (incrementally, keeping the database in "
            "<out>/.cache/scan.db) unless --db names an existing scan, then "
            "write <out>/graph.json and the self-contained <out>/index.html. "
            "<out>/architecture.json, when present, names the parts, flows "
            "and tour; <out>/descriptions/*.json name the members."
        ),
    )
    _common(build)
    build.add_argument(
        "--debug-freshness",
        action="store_true",
        help="show timings for scan freshness checks on stderr",
    )
    build.add_argument(
        "--lint",
        action="store_true",
        help="for a scan from before lucille stored lint findings: run lu "
        "cobol lint on every COBOL program and show its errors and warnings "
        "in the map's Health panel (a newer scan's stored findings are shown "
        "without it)",
    )
    build.add_argument(
        "--mode",
        choices=MODES,
        help="the mode the map opens in: analyst (business areas, journeys, "
        "data), developer (members, calls, copybooks, lines) or architect "
        "(online and batch, shared data, hot spots); default: from "
        "architecture.json's audience, else analyst. Viewers can switch, and "
        "the map remembers each viewer's choice",
    )
    _describe_verb(verbs)
    _query_verb(verbs)
    _serve_verb(verbs)
    return parser


def _describe_verb(verbs: Any) -> None:
    describe = verbs.add_parser(
        "describe",
        help="Write worksheets for naming the members not described yet",
        description=(
            "Scan as build does, then write <out>/.cache/worksheets/<part>.md "
            "(a digest of every member and transaction no "
            "descriptions/*.json describes yet) and an empty entry for each "
            "in <out>/descriptions/<part>.json, to fill in and build again. "
            "Pass --fill to fill the worksheets automatically using Claude Code "
            "or GitHub Copilot CLI."
        ),
    )
    _common(describe)
    describe.add_argument(
        "--fill",
        action="store_true",
        help="fill empty and changed descriptions/*.json entries using the "
        "configured local AI CLI (claude or copilot)",
    )
    describe.add_argument(
        "--architecture",
        action="store_true",
        help="with --fill, also propose <out>/architecture.json when none "
        "exists yet (written only if valid)",
    )
    describe.add_argument(
        "--build",
        action="store_true",
        help="with --fill, rebuild <out>/graph.json and <out>/index.html "
        "after filling descriptions",
    )
    describe.add_argument(
        "--batch-size",
        type=int,
        default=DEFAULT_BATCH_SIZE,
        metavar="N",
        help=f"members per AI CLI call with --fill (default: {DEFAULT_BATCH_SIZE})",
    )
    add_ai_flags(describe)


def _query_verb(verbs: Any) -> None:
    query = verbs.add_parser(
        "query",
        help="Look things up in a built map (what the Ask bar's agent runs)",
        description=(
            "Read <map>/graph.json and print JSON: overview; find WORDS "
            "(parts, members, transactions by name and description); show ID "
            "(one item, what it uses and what uses it); path FROM TO (the "
            "shortest chain of calls, copies and data between two items); "
            "impact ID (what a change to a member or store may reach: who "
            "copies, calls, runs or starts it, the data it changes and who "
            "reads that next); crud ID (the CRUD matrix's row for a member or "
            "column for a store, with lines); "
            "lineage STORE (upstream predecessors, downstream successors, and "
            "mediating programs and jobs for a dataset, VSAM, DB2 table or IMS segment); "
            "facts NAME... (what the scan database says about a program, job, "
            "transaction, file, dataset or table: who writes, reads, uses, "
            "calls, copies or runs it and what it does, with member and line). "
            "IDs: n:<part>, f:<member path>, r:<n>, or a bare path, part id "
            "or 'TRAN <id>'."
        ),
    )
    query.add_argument("map", help="the map folder (holding graph.json) or graph.json")
    query.add_argument(
        "command",
        choices=(
            "overview",
            "find",
            "show",
            "path",
            "impact",
            "crud",
            "lineage",
            "facts",
        ),
    )
    query.add_argument("args", nargs="*", help="words, an id, or two ids")
    query.add_argument(
        "--kind",
        type=str.lower,
        choices=tuple(KINDS),
        help="find only these (function = symbol; external = parts outside "
        "the codebase)",
    )
    query.add_argument("--limit", type=int, default=15, help="find at most this many")
    query.add_argument(
        "--db",
        metavar="FILE",
        help="the scan database facts reads (default: <map>/.cache/scan.db)",
    )


def _serve_verb(verbs: Any) -> None:
    serve = verbs.add_parser(
        "serve",
        help="Serve the built map on 127.0.0.1 with its Ask bar",
        description=(
            "Serve <out>/index.html's map on 127.0.0.1 with what a file copy "
            "hides: the Ask bar (questions answered by the Claude Code CLI or "
            "the GitHub Copilot CLI on your account, read-only, in the "
            "repository), saved flows, "
            "dismissing Health issues, Export, mock data, unit-test suites "
            "generated with the dependencies you pick kept real, and reload "
            "when the map is built again. Build it first with lu "
            "floorplan build."
        ),
    )
    serve.add_argument(
        "repo",
        nargs="?",
        default=".",
        help="the repository the map is of (default: the current directory)",
    )
    serve.add_argument(
        "--out", metavar="DIR", help=f"the map folder (default: <repo>/{MAP_DIR})"
    )
    serve.add_argument("--port", type=int, default=4378, help="the port (default 4378)")
    serve.add_argument(
        "--engine",
        choices=("auto", "claude", "copilot"),
        default=None,
        help="who answers the Ask bar: claude (Claude Code), copilot (GitHub "
        "Copilot) or auto (Claude Code if installed, else GitHub Copilot; the "
        "default, or [ai] engine in lucille.toml)",
    )
    serve.add_argument("--model", help="the model the CLI answers with")
    serve.add_argument(
        "--db",
        metavar="FILE",
        help="the scan database answers are checked against (default: the "
        "scan the map was built from: the checkout's "
        ".lucille/lucille-connections.db for a map in .lucille/floorplan, "
        "else <out>/.cache/scan.db)",
    )
    serve.add_argument(
        "--no-cache",
        action="store_true",
        help="ask every question again instead of reusing a saved answer to "
        "the same question on the same map",
    )
    serve.add_argument("--claude", metavar="PATH", help="the Claude Code CLI to run")
    serve.add_argument(
        "--copilot", metavar="PATH", help="the GitHub Copilot CLI to run"
    )
    serve.add_argument(
        "--auto-refresh",
        action="store_true",
        help="watch the repository for file changes and rebuild the map automatically",
    )
    serve.add_argument(
        "--no-open", action="store_true", help="do not open the map in a browser"
    )
    serve.add_argument(
        "--stop", action="store_true", help="stop the server serving this map"
    )


def _scan(
    repo: Path,
    db: Path | str,
    prog: str,
    progress: bool,
    *,
    results: bool = False,
    notify: Callable[[str], None] | None = None,
) -> None:
    if isinstance(db, Path):
        db.parent.mkdir(parents=True, exist_ok=True)
    line = scan_api.ProgressLine(prog=prog) if progress else None
    last_phase = ""
    labels = {
        "discover": "finding files",
        "read": "reading files",
        "extract": "extracting files",
        "resolve": "resolving connections",
        "write": "writing scan database",
        "results": "storing analysis results",
    }

    def show(phase: str, done: int, total: int) -> None:
        nonlocal last_phase
        if notify is not None and phase != last_phase:
            if line is not None:
                line.clear()
            notify(f"scan: {labels[phase]}")
            last_phase = phase
        if line is not None:
            line(phase, done, total)

    try:
        scan_api.scan_repository(
            repo,
            db,
            incremental=True,
            progress=show if progress else None,
            store_results=results,
        )
    finally:
        if line is not None:
            line.close()


def _write(out: Path, graph: dict[str, Any]) -> Path:
    from lucille.workspace.floorplan.refresh import write_atomic_text

    out.mkdir(parents=True, exist_ok=True)
    ignore = out / ".gitignore"
    if not ignore.exists() and not ignore.is_symlink():
        ignore.write_text(f"{workdir.FLOORPLAN_MARK}\n*\n", "utf-8")
    write_atomic_text(
        out / "graph.json",
        json.dumps(graph, ensure_ascii=False, separators=(",", ":")),
    )
    page = out / "index.html"
    write_atomic_text(page, render_page(graph))
    return page


def _described(items: list[dict[str, Any]]) -> str:
    return f"{sum(1 for i in items if not i.get('auto'))}/{len(items)}"


def _health(graph: dict[str, Any]) -> str:
    health = graph["health"]
    issues = health["issues"]
    # what `saved.add_dismissed` counted: the issues not dismissed
    counts = health.get("summary") or {
        s: sum(1 for i in issues if i["severity"] == s)
        for s in ("high", "medium", "low")
    }
    # the map's Health badge counts what needs attention (high and medium);
    # low ones are listed apart there, as minor
    urgent = counts["high"] + counts["medium"]
    text = f"{urgent} to look at (high {counts['high']}, medium {counts['medium']})"
    return f"{text}, {counts['low']} minor" if counts["low"] else text


def _report(graph: dict[str, Any], page: Path, warnings: list[str]) -> str:
    nodes, files, routes = graph["nodes"], graph["files"], graph["routes"]
    top = [n["label"] for n in nodes if n["parent"] is None]
    lines = [
        f"parts: {len(top)} ({', '.join(top)}), {len(nodes) - len(top)} smaller",
        f"files: {len(files)}, links: {len(graph['links'])}, transactions: "
        f"{len(routes)}, flows: {len(graph['flows'])}",
        f"descriptions: files {_described(files)}, transactions {_described(routes)}",
        f"health: {_health(graph)}, screens: {len(graph['screens'])}",
        f"recent work: {len(graph.get('recent', {}).get('items', []))} card(s)",
    ]
    lines += [f"warning: {w}" for w in warnings]
    return "\n".join([*lines, f"map: {page}"])


def _ensure_scan(
    repo: Path,
    db: Path | str,
    results: bool,
    prog: str,
    progress: bool,
    notify: Callable[[str], None] | None,
    freshness_debug: Callable[[str], None] | None = None,
) -> None:
    if notify is not None:
        notify("checking scan freshness")
    current = scan_api.scan_is_current(
        repo, db, require_results=results, debug=freshness_debug
    )
    if current:
        if notify is not None:
            notify("scan is current; reusing database")
    else:
        if notify is not None:
            notify("scan is missing or stale; running incremental scan")
        _scan(repo, db, prog, progress, results=results, notify=notify)


def _prepare(
    args: argparse.Namespace,
    prog: str,
    notify: Callable[[str], None] | None = None,
    *,
    fill_results: bool = True,
    freshness_debug: Callable[[str], None] | None = None,
    output: Path | None = None,
) -> tuple[Path, Path, ScanData]:
    repo = Path(args.repo)
    if not repo.is_dir():
        raise ScanDataError(f"{repo} is not a directory")
    out = (
        output
        if output is not None
        else (Path(args.out) if args.out else _default_out(repo, prog))
    )
    # The checkout's database only when the map sits directly in the
    # checkout's .lucille/: readers (query, serve, the MCP tool) look for it
    # beside the map folder (`map_scan_db`), so any other --out keeps its own
    # cache.
    beside = out.resolve().parent == workdir.path(repo).resolve()
    # a named --db is read as it is: the default one is not looked up (nor
    # moved, which could move the very file named)
    configured = scan_api.configured_db(repo) if not args.db else None
    if configured and not _readers_see(configured, out):
        # readers find the database from the map folder (`map_scan_db`):
        # a PostgreSQL database they would not find is not scanned into,
        # and this map keeps its own cache as before
        configured = None
    checkout_db = (
        _checkout_db(repo)
        if beside
        and not args.db
        and not (configured and scan_api.is_postgres_url(configured))
        else None
    )
    if args.db:
        db: Path | str = (
            str(args.db).strip() if scan_api.is_postgres_url(args.db) else Path(args.db)
        )
    elif configured and scan_api.is_postgres_url(configured):
        db = configured
    else:
        db = checkout_db or out / CACHE_DB
    if not args.db:
        _ensure_scan(
            repo,
            db,
            fill_results and db == checkout_db,
            prog,
            not args.no_progress,
            notify,
            freshness_debug,
        )
    if notify is not None:
        notify("loading scan database")
    data = load_scan(db, include_flow_nodes=False)
    if not args.db:
        stale = out / CACHE_DB
        # only once the new database reads: a failed read keeps the map's
        # earlier cache, which its readers still use
        if db != stale and stale.is_file():
            stale.unlink()  # a cache of an earlier build: readers take the checkout's
    return repo, out, data


def _readers_see(configured: str, out: Path) -> bool:
    """Whether the map in *out* finds *configured* again: ``map_scan_db``
    looks up the configured database from the map folder's checkout."""
    from lucille.workspace.floorplan.scan_data import configured_map_db

    return configured_map_db(out) == configured


def _default_out(repo: Path, prog: str) -> Path:
    """The map folder a build writes: ``.lucille/floorplan``, an older
    ``<repo>/floorplan`` moved there first, unless a server started on that
    old folder is still running (it reloads and saves flows there): then
    the old folder, until the server stops."""
    from lucille.workspace.floorplan import saved, serve

    old = workdir.floorplan_dir(repo, migrate=False)
    if old != workdir.path(repo, workdir.FLOORPLAN):
        state = saved.read_json(old / serve.STATE)
        if isinstance(state, dict) and serve._serving(state):
            print(
                f"{prog}: note: the map stays in {old} while its server runs; "
                f"stop it (lu floorplan serve {repo} --stop) and build again "
                f"to move it to {workdir.path(repo, workdir.FLOORPLAN)}",
                file=sys.stderr,
            )
            return old
    out = workdir.floorplan_dir(repo)
    dot = workdir.path(repo)
    if out.is_symlink() or (out == dot / workdir.FLOORPLAN and dot.is_symlink()):
        link = out if out.is_symlink() else dot
        raise ScanDataError(
            f"refusing to write map through symbolic link {link}; "
            f"pass --out to write elsewhere, or stop any running server first "
            f"(lu floorplan serve {repo} --stop) before removing the link"
        )
    return out


def _checkout_db(repo: Path) -> Path | None:
    """The checkout's ``.lucille/lucille-connections.db`` when ``lu scan`` wrote one
    there for this checkout (a file in it, not a link out of it, whose last
    scan was of *repo*: a database another root's scan left here is not
    refreshed from this one)."""
    db = workdir.default_db(repo)
    if db.is_symlink() or not db.is_file():
        return None
    root = _scanned_root(db)
    if root is not None and Path(root).resolve() != repo.resolve():
        return None
    return db


def _scanned_root(db: Path | str) -> str | None:
    """The root the last scan stored in *db* read (None: none recorded or
    unreadable, which the scan then rewrites)."""
    try:
        con = scan_api.connect_database(db, readonly=True)
        try:
            row = con.execute(
                "SELECT repo_root FROM scans ORDER BY id DESC LIMIT 1"
            ).fetchone()
        finally:
            con.close()
    except scan_api.DB_ERRORS:
        return None
    return str(row[0]) if row and row[0] else None


def _progress(prog: str) -> Callable[[str], None]:
    started = time.monotonic()
    broken = False

    def report(message: str) -> None:
        nonlocal broken
        if broken:
            return
        try:
            print(
                f"{prog}: {time.monotonic() - started:7.2f}s {message}",
                file=sys.stderr,
                flush=True,
            )
        except (OSError, ValueError):
            broken = True

    return report


def _build(args: argparse.Namespace, prog: str) -> str:
    repo = Path(args.repo)
    if not repo.is_dir():
        raise ScanDataError(f"{repo} is not a directory")
    out = Path(args.out) if args.out else _default_out(repo, prog)
    with preprocessors.cached_results(out / ".cache" / "preprocessed-jcl.sqlite"):
        return _build_cached(args, prog, out)


def _build_cached(args: argparse.Namespace, prog: str, out: Path) -> str:
    notify = None if args.no_progress else _progress(prog)
    debug_progress = _progress(prog) if args.debug_freshness else None
    freshness_debug = (
        (lambda message: debug_progress(f"freshness: {message}"))
        if debug_progress is not None
        else None
    )
    repo, out, scan = _prepare(
        args,
        prog,
        notify,
        fill_results=False,
        freshness_debug=freshness_debug,
        output=out,
    )
    warnings: list[str] = []
    found = load_descriptions(out)
    graph = build_graph(
        scan,
        repo,
        load_architecture(out),
        found,
        warnings,
        lint=cobol_lint if args.lint else None,
        mode=args.mode,
        progress=notify,
        layout_cache_path=out / ".cache" / "dataset-layouts.json",
    )
    now = saved.snapshot(scan)
    saved.add_custom_flows(out, graph, warnings)
    saved.add_dismissed(out, graph["health"], warnings)
    saved.add_recent(out, graph, now, warnings)
    _warn_stale_descriptions(out, found.files, now, warnings)
    from lucille.workspace.floorplan.refresh import map_lock

    # the page, graph and snapshot as one step against a serve refresh
    with map_lock(out):
        page = _write(out, graph)
        saved.save_snapshot(out, now)
    return _report(graph, page, warnings)


def _warn_stale_descriptions(
    out: Path,
    described: dict[str, dict[str, str]],
    now: dict[str, str],
    warnings: list[str],
) -> None:
    stale = saved.stale_descriptions(out, described, now)
    if stale:
        more = ", ..." if len(stale) > 5 else ""
        warnings.append(
            f"{len(stale)} described member(s) changed since they were described "
            f"({', '.join(stale[:5])}{more}); lu floorplan describe lists them "
            "for review"
        )


def _format_fill_report(report: FillReport, out: Path, rebuilt: bool) -> list[str]:
    model = f" ({report.model})" if report.model else ""
    parts = [f"{report.files_filled} files", f"{report.routes_filled} transactions"]
    if report.reviewed_updated:
        parts.append(f"{report.reviewed_updated} refreshed")
    lines = [
        f"filled {', '.join(parts)} via {report.engine}{model} "
        f"in {report.batches} batch(es)"
    ]
    if report.facts_verified or report.facts_unverified:
        lines.append(
            f"facts checked: {report.facts_verified} confirmed, "
            f"{report.facts_unverified} unverified"
        )
    if report.rejected_keys:
        sample = ", ".join(report.rejected_keys[:5])
        more = ", ..." if len(report.rejected_keys) > 5 else ""
        lines.append(
            f"ignored {len(report.rejected_keys)} unrecognized key(s): {sample}{more}"
        )
    if report.architecture_written:
        lines.append(f"architecture: {out / 'architecture.json'}")
    lines += [f"warning: {w}" for w in report.architecture_warnings]
    lines += [f"warning: {w}" for w in report.warnings]
    if not rebuilt:
        lines.append(
            "run `lu floorplan build` to update the map with these descriptions"
        )
    return lines


def _rebuild_after_fill(
    repo: Path,
    out: Path,
    scan: ScanData,
    now: dict[str, str],
    notify: Callable[[str], None] | None = None,
) -> str:
    warnings: list[str] = []
    found = load_descriptions(out)
    graph = build_graph(scan, repo, load_architecture(out), found, warnings)
    saved.add_custom_flows(out, graph, warnings)
    saved.add_dismissed(out, graph["health"], warnings)
    saved.add_recent(out, graph, now, warnings)
    _warn_stale_descriptions(out, found.files, now, warnings)
    from lucille.workspace.floorplan.refresh import map_lock

    if notify is not None:
        notify("writing map files")
    # the page, graph and snapshot as one step against a serve refresh
    with map_lock(out):
        page = _write(out, graph)
        saved.save_snapshot(out, now)
    if notify is not None:
        notify("map complete")
    return _report(graph, page, warnings)


def _describe_db_target(args: argparse.Namespace, out: Path) -> Path | str | None:
    if args.db:
        return (
            str(args.db).strip() if scan_api.is_postgres_url(args.db) else Path(args.db)
        )
    return map_scan_db(out)


def _describe_fill(
    args: argparse.Namespace,
    repo: Path,
    out: Path,
    scan: ScanData,
    graph: dict[str, Any],
    sheets: list[Any],
    now: dict[str, str],
) -> str:
    if args.batch_size <= 0:
        raise ScanDataError("--batch-size must be a positive integer")
    need_arch = (
        bool(args.architecture)
        and bool(graph.get("files"))
        and not (out / "architecture.json").is_file()
    )
    if not sheets and not need_arch:
        if args.build:
            return "\n".join(
                [
                    "every file and transaction is described",
                    _rebuild_after_fill(repo, out, scan, now),
                ]
            )
        return "every file and transaction is described"
    ai_cfg = resolve_ai_config(
        start_dir=repo,
        engine=args.engine,
        model=args.model,
        claude=args.claude,
        copilot=args.copilot,
        timeout=args.ai_timeout,
    )
    report = fill_descriptions(
        sheets,
        graph,
        out,
        repo,
        ai_cfg,
        db=_describe_db_target(args, out),
        batch_size=args.batch_size,
        generate_architecture=bool(args.architecture),
        now=now,
    )
    lines = _format_fill_report(report, out, rebuilt=bool(args.build))
    if args.build:
        lines.append(_rebuild_after_fill(repo, out, scan, now))
    return "\n".join(lines)


def _describe(args: argparse.Namespace, prog: str) -> str:
    if not args.fill and (args.architecture or args.build):
        raise ScanDataError("--architecture and --build require --fill")
    repo, out, scan = _prepare(args, prog)
    found = load_descriptions(out)
    graph = build_graph(scan, repo, load_architecture(out))
    now = saved.snapshot(scan)
    stale = saved.stale_descriptions(out, found.files, now)
    sheets = write_worksheets(graph, scan, found, repo, out, stale)
    if args.fill:
        return _describe_fill(args, repo, out, scan, graph, sheets, now)
    saved.mark_reviewed(out, stale, now)
    files = sum(len(s.files) for s in sheets)
    routes = sum(len(s.routes) for s in sheets)
    review = sum(len(s.review) for s in sheets)
    if not sheets:
        return "every file and transaction is described"
    lines = [
        f"to describe: {files} files and {routes} transactions in "
        f"{len(sheets)} worksheets"
        + (f"; {review} described files changed since, to review" if review else "")
    ]
    lines += [
        f"  {out / '.cache' / 'worksheets' / (s.key + '.md')} -> "
        f"descriptions/{s.key}.json ({len(s.files) + len(s.routes) + len(s.review)})"
        for s in sheets
    ]
    return "\n".join(lines)


def _query(args: argparse.Namespace, prog: str) -> str:
    graph = load_graph(Path(args.map))
    if args.command == "facts":
        result: Any = query_facts(graph, Path(args.map), args.db, args.args)
    else:
        result = GraphQuery(graph).run(args.command, args.args, args.kind, args.limit)
    return json.dumps(result, indent=1, ensure_ascii=False)


def query_facts(
    graph: dict[str, Any], where: Path, db: str | None, names: list[str]
) -> list[dict[str, Any]]:
    """``query facts``: each name's scan facts, with the map's ids."""
    if not names:
        raise QueryError("facts needs one or more names")
    folder = where if where.is_dir() else where.parent
    db_target: Path | str
    if db:
        db_target = str(db).strip() if scan_api.is_postgres_url(db) else Path(db)
    else:
        db_target = map_scan_db(folder)
    try:
        scan = ScanFacts(db_target)
    except ScanError as exc:
        raise QueryError(str(exc)) from exc
    try:
        found = [scan.about(_scan_name(graph, name, scan)) for name in names]
    finally:
        scan.close()
    ids = map_ids(graph)
    for facts in found:
        add_ids(facts, ids)
    return found


def _scan_name(graph: dict[str, Any], name: str, scan: ScanFacts) -> str:
    """The scan name a map id stands for: ``f:cbl/PGMA.cbl`` is the name the
    scan files that member under (its PROGRAM-ID), ``r:0`` the transaction
    of route 0; any other name as given."""
    if name.startswith("f:"):
        return scan.name_of_path(name[2:]) or Path(name[2:]).stem.upper() or name
    if name.startswith("r:") and name[2:].isascii() and name[2:].isdigit():
        routes = graph.get("routes") or []
        index = int(name[2:])
        if index < len(routes) and routes[index].get("p"):
            return str(routes[index]["p"])
    return name


def _serve(args: argparse.Namespace, prog: str) -> str:
    from lucille.workspace.floorplan import agents, serve

    repo = Path(args.repo)
    # serve moves nothing: a server started before the map moved keeps its
    # record, and a running one its saved state, where they were (the next
    # build moves the map)
    out = Path(args.out) if args.out else workdir.floorplan_dir(repo, migrate=False)
    if args.stop:
        return serve.stop(out, repo=repo)
    if not (out / "graph.json").is_file():
        raise ScanDataError(
            f"no map in {out}: build it first with lu floorplan build {repo}"
        )
    already = serve.running(out)
    if already:
        raise ScanDataError(
            f"a map server already serves this map at {already}: open it, or "
            f"stop it first with lu floorplan serve {repo} --stop"
        )
    ai_cfg = resolve_ai_config(
        start_dir=repo,
        engine=args.engine,
        model=args.model,
        claude=args.claude,
        copilot=args.copilot,
    )
    engine, cli = agents.pick_engine(ai_cfg.engine, ai_cfg.claude, ai_cfg.copilot, repo)
    db: Path | str | None
    if args.db:
        db = (
            str(args.db).strip() if scan_api.is_postgres_url(args.db) else Path(args.db)
        )
    else:
        db = None
    state = serve.MapServer(
        repo,
        out,
        cli,
        ai_cfg.model,
        engine,
        db=db,
        cache=not args.no_cache,
        given={"claude": ai_cfg.claude, "copilot": ai_cfg.copilot},
        auto_refresh=args.auto_refresh,
    )
    label = agents.LABELS[engine]

    def ready(url: str) -> None:
        print(f"floorplan: {url}", flush=True)
        print(
            f"asking via {label} ({cli[-1]})"
            if cli
            else f"{label} not found: the map works, but asking needs it (pass "
            f"--{engine} PATH if it is installed somewhere unusual, or --engine "
            "for the other one)",
            flush=True,
        )
        if state.refresher.auto_refresh:
            backend = state.refresh_status()["watcher"]["backend"]
            print(f"auto-refresh: on ({backend})", flush=True)

    serve.serve(state, args.port, not args.no_open, ready)
    return "stopped"


_VERBS = {"build": _build, "describe": _describe, "query": _query, "serve": _serve}


def main(argv: list[str] | None = None, prog: str = "lu floorplan") -> int:
    """Run ``lu floorplan``; 0 done, 1 for a query that fails (an unknown
    id, no graph.json; its JSON says why), 2 for a usage error, an unreadable
    scan, an invalid architecture.json or descriptions file, or an output
    folder it cannot write."""
    parser = _parser(prog)
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return exc.code if isinstance(exc.code, int) else 2
    if args.verb is None:
        parser.print_help()
        return 2
    verb_prog = f"{prog} {args.verb}"
    run = _VERBS[args.verb]
    try:
        print(run(args, verb_prog))
    except QueryError as exc:
        print(json.dumps({"error": str(exc)}))
        return 1
    except ArchitectureError as exc:
        print(f"{verb_prog}: error: invalid map files:\n{exc}", file=sys.stderr)
        return 2
    except (
        AIError,
        ConfigError,
        ScanDataError,
        OSError,
        sqlite3.Error,
        scan_api.DatabaseError,
    ) as exc:
        print(f"{verb_prog}: error: {exc}", file=sys.stderr)
        return 2
    return 0
