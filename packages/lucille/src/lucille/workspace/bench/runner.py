"""Execution engine for the ``lu bench`` self-benchmark command."""

from __future__ import annotations

import contextlib
import os
import platform
import shutil
import sqlite3
import tempfile
import time
from collections import deque
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

from lucille import __version__
from lucille.scan.api import (
    EntryPoint,
    ProgressLine,
    ScannedFile,
    ScanSummary,
    build_tree,
    find_entry_points,
    load_graph,
    scan_repository,
)
from lucille.workspace.agent import (
    CobolTools,
    ConfigError,
    FactsStore,
    ToolError,
    Workspace,
)
from lucille.workspace.bench.diagnose import (
    build_error_buckets,
    build_inventory,
    build_recommendations,
    build_resolution,
    build_snapshot,
    find_top_missing,
)
from lucille.workspace.bench.metrics import (
    FileStats,
    PhaseTimer,
    measure_files,
    peak_rss_mb,
)
from lucille.workspace.bench.model import (
    SCHEMA_VERSION,
    BenchOptions,
    BenchReport,
    ColdScanMetrics,
    EnvironmentInfo,
    IncrementalProbe,
    QueryProbe,
)
from lucille.workspace.bench.redact import redact_report
from lucille.workspace.floorplan.graph import build_graph as build_floorplan_graph
from lucille.workspace.floorplan.page import render_page as render_floorplan_page
from lucille.workspace.floorplan.scan_data import load_scan as load_floorplan_scan


def _default_jobs() -> int:
    return max(1, min(os.cpu_count() or 1, 16))


def _open_ro(db_path: Path) -> sqlite3.Connection:
    return sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True)


def _pick_single_program(files: Sequence[ScannedFile]) -> str | None:
    for record in files:
        if record.language == "cobol" and record.kind == "program":
            return record.path
    for record in files:
        if record.kind == "program":
            return record.path
    return files[0].path if files else None


def _pick_cobol_program(files: Sequence[ScannedFile]) -> str | None:
    for record in files:
        if record.language == "cobol" and record.kind == "program":
            return record.path
    return None


def _pick_hot_copybook(con: sqlite3.Connection) -> tuple[int, str, str] | None:
    row = con.execute(
        "SELECT f.id, f.name, f.path "
        "FROM connections c "
        "JOIN files f ON f.id = c.target_file_id "
        "WHERE c.type = 'includes' AND c.resolution = 'resolved' "
        "AND f.kind = 'copybook' "
        "GROUP BY f.id "
        "ORDER BY COUNT(DISTINCT c.source_file_id) DESC, f.name ASC "
        "LIMIT 1"
    ).fetchone()
    if row is None:
        return None
    return int(row[0]), str(row[1]), str(row[2])


def _transitive_dependents(con: sqlite3.Connection, copybook_id: int) -> list[int]:
    reverse: dict[int, list[int]] = {}
    for source_id, target_id in con.execute(
        "SELECT DISTINCT source_file_id, target_file_id "
        "FROM connections "
        "WHERE type = 'includes' AND resolution = 'resolved' "
        "AND target_file_id IS NOT NULL"
    ):
        reverse.setdefault(int(target_id), []).append(int(source_id))

    seen: set[int] = {copybook_id}
    queue: deque[int] = deque([copybook_id])
    dependents: list[int] = []
    while queue:
        current = queue.popleft()
        for source_id in reverse.get(current, ()):
            if source_id not in seen:
                seen.add(source_id)
                dependents.append(source_id)
                queue.append(source_id)
    return dependents


def _run_cold_scan(
    options: BenchOptions, work_db: Path
) -> tuple[ScanSummary, ColdScanMetrics, FileStats]:
    line = None if options.no_progress else ProgressLine(prog="lu bench")
    timer = PhaseTimer(inner=line)
    t0 = time.perf_counter()
    try:
        summary = scan_repository(
            options.repo,
            work_db,
            incremental=False,
            jobs=options.jobs,
            sniff_extensionless=not options.suffix_only,
            progress=timer,
        )
    finally:
        if line is not None:
            line.close()
    wall = max(0.0, time.perf_counter() - t0)
    phases = timer.finish()
    stats = measure_files(options.repo, summary.files)
    db_bytes = work_db.stat().st_size if work_db.is_file() else 0
    rss_mb, rss_scope = peak_rss_mb()
    file_count = len(summary.files)
    cold = ColdScanMetrics(
        seconds=round(wall, 4),
        phases=phases,
        files=file_count,
        lines=stats.lines,
        bytes=stats.bytes,
        files_per_sec=round(file_count / wall, 2) if wall > 0 else 0.0,
        lines_per_sec=round(stats.lines / wall, 1) if wall > 0 else 0.0,
        db_bytes=db_bytes,
        peak_rss_mb=rss_mb,
        rss_scope=rss_scope,
    )
    return summary, cold, stats


def _probe_from_summary(
    kind: str,
    seconds: float,
    summary: ScanSummary,
    *,
    target: str | None = None,
) -> IncrementalProbe:
    extracted = int(summary.detail.get("extracted", 0))
    return IncrementalProbe(
        kind=kind,
        seconds=round(seconds, 4),
        reused=int(summary.detail.get("reused", 0)),
        extracted=extracted,
        deleted=int(summary.detail.get("deleted", 0)),
        target=target,
        affected_count=extracted,
    )


def _run_incremental_scan(
    options: BenchOptions, work_db: Path
) -> tuple[float, ScanSummary]:
    t0 = time.perf_counter()
    summary = scan_repository(
        options.repo,
        work_db,
        incremental=True,
        jobs=options.jobs,
        sniff_extensionless=not options.suffix_only,
        progress=None,
    )
    return max(0.0, time.perf_counter() - t0), summary


def _invalidate_program(work_db: Path, path: str) -> None:
    with contextlib.closing(sqlite3.connect(work_db)) as con:
        con.execute(
            "UPDATE files SET sha256 = 'bench-invalidated' WHERE path = ?",
            (path,),
        )
        con.commit()


def _invalidate_copybook(
    work_db: Path, copy_id: int, dependents: Sequence[int]
) -> None:
    with contextlib.closing(sqlite3.connect(work_db)) as con:
        con.execute(
            "UPDATE files SET sha256 = 'bench-invalidated' WHERE id = ?",
            (copy_id,),
        )
        for i in range(0, len(dependents), 500):
            chunk = dependents[i : i + 500]
            placeholders = ", ".join("?" for _ in chunk)
            con.execute(
                f"UPDATE files SET context = 'bench-invalidated' "
                f"WHERE id IN ({placeholders})",
                tuple(chunk),
            )
        con.commit()


def _run_incremental_probes(
    options: BenchOptions, work_db: Path, summary: ScanSummary
) -> list[IncrementalProbe]:
    probes: list[IncrementalProbe] = []
    noop_s, noop_summary = _run_incremental_scan(options, work_db)
    probes.append(_probe_from_summary("noop", noop_s, noop_summary))

    program_path = _pick_single_program(summary.files)
    if program_path is not None:
        _invalidate_program(work_db, program_path)
        prog_s, prog_summary = _run_incremental_scan(options, work_db)
        probes.append(
            _probe_from_summary(
                "single_program", prog_s, prog_summary, target=program_path
            )
        )

    with contextlib.closing(_open_ro(work_db)) as con:
        hot = _pick_hot_copybook(con)
        dependents = _transitive_dependents(con, hot[0]) if hot is not None else []
    if hot is not None:
        copy_id, _copy_name, copy_path = hot
        _invalidate_copybook(work_db, copy_id, dependents)
        copy_s, copy_summary = _run_incremental_scan(options, work_db)
        probes.append(
            _probe_from_summary("hot_copybook", copy_s, copy_summary, target=copy_path)
        )
    return probes


def _largest_entry_point(
    con: sqlite3.Connection, entries: Sequence[EntryPoint]
) -> EntryPoint | None:
    if not entries:
        return None
    counts: dict[tuple[str, str], int] = {}
    for kind, name, node_count in con.execute(
        "SELECT e.kind, e.name, COUNT(fn.id) "
        "FROM entry_points e "
        "LEFT JOIN flow_nodes fn ON fn.entry_point_id = e.id "
        "GROUP BY e.id"
    ):
        counts[(str(kind), str(name))] = int(node_count)
    return max(
        entries,
        key=lambda entry: (counts.get((entry.kind, entry.name), 0), entry.name),
    )


def _run_scan_queries(work_db: Path) -> list[QueryProbe]:
    probes: list[QueryProbe] = []
    with contextlib.closing(_open_ro(work_db)) as con:
        t0 = time.perf_counter()
        graph = load_graph(con)
        entries = find_entry_points(graph)
        ep_s = max(0.0, time.perf_counter() - t0)
        probes.append(
            QueryProbe(
                name="entry_points",
                seconds=round(ep_s, 4),
                detail={"count": len(entries)},
            )
        )
        picked = _largest_entry_point(con, entries)
        if picked is not None:
            t1 = time.perf_counter()
            tree = build_tree(graph, picked)
            tree_s = max(0.0, time.perf_counter() - t1)
            summary = tree.summary()
            node_count = sum(1 for _ in tree.root.walk())
            probes.append(
                QueryProbe(
                    name="call_tree",
                    seconds=round(tree_s, 4),
                    detail={
                        "entry_point": picked.name,
                        "entry_kind": picked.kind,
                        "nodes": node_count,
                        "programs": len(summary.get("programs", ())),
                        "copybooks": len(summary.get("copybooks", ())),
                        "datasets": len(summary.get("datasets", ())),
                        "tables": len(summary.get("tables", ())),
                        "unresolved": len(summary.get("unresolved", ())),
                    },
                )
            )
    return probes


def _probe_program_brief(tools: CobolTools, cobol_path: str) -> QueryProbe:
    t0 = time.perf_counter()
    try:
        result = tools.program_brief(cobol_path)
    except (ToolError, ConfigError, OSError) as exc:
        elapsed = max(0.0, time.perf_counter() - t0)
        return QueryProbe(
            name="program_brief",
            seconds=round(elapsed, 4),
            detail={"file": cobol_path, "error": str(exc)},
        )
    elapsed = max(0.0, time.perf_counter() - t0)
    return QueryProbe(
        name="program_brief",
        seconds=round(elapsed, 4),
        detail={
            "file": cobol_path,
            "caveats": len(result.get("caveats", ())),
        },
    )


def _probe_impact(tools: CobolTools, copybook_arg: str) -> QueryProbe:
    t0 = time.perf_counter()
    try:
        result = tools.impact_of_change(copybook_arg)
    except (ToolError, ConfigError, OSError) as exc:
        elapsed = max(0.0, time.perf_counter() - t0)
        return QueryProbe(
            name="impact_of_change",
            seconds=round(elapsed, 4),
            detail={"copybook": copybook_arg, "error": str(exc)},
        )
    elapsed = max(0.0, time.perf_counter() - t0)
    answer = result.get("answer", {})
    return QueryProbe(
        name="impact_of_change",
        seconds=round(elapsed, 4),
        detail={
            "copybook": copybook_arg,
            "direct_programs": len(answer.get("copied_by", ())),
            "transitive_programs": len(answer.get("copied_through_other_members", ())),
            "caveats": len(result.get("caveats", ())),
        },
    )


def _run_agent_probes(
    repo: Path,
    scratch: Path,
    cobol_path: str | None,
    copybook_arg: str | None,
) -> list[QueryProbe]:
    if cobol_path is None and copybook_arg is None:
        return []
    probes: list[QueryProbe] = []
    try:
        ws = Workspace(repo)
        ws.facts_store = FactsStore(ws, workers=1, cache_dir=scratch / "facts-cache")
        tools = CobolTools(ws)
    except (ToolError, ConfigError, OSError) as exc:
        name = "program_brief" if cobol_path else "impact_of_change"
        return [QueryProbe(name=name, seconds=0.0, detail={"error": str(exc)})]
    if cobol_path is not None:
        probes.append(_probe_program_brief(tools, cobol_path))
    if copybook_arg is not None:
        probes.append(_probe_impact(tools, copybook_arg))
    return probes


def _run_floorplan_probe(
    repo: Path, work_db: Path, out_dir: Path | None
) -> tuple[QueryProbe, str | None]:
    import json

    t0 = time.perf_counter()
    scan_data = load_floorplan_scan(work_db)
    fp_graph = build_floorplan_graph(scan_data, repo)
    html = render_floorplan_page(fp_graph)
    elapsed = max(0.0, time.perf_counter() - t0)

    artifact_path: str | None = None
    if out_dir is not None:
        out_dir.mkdir(parents=True, exist_ok=True)
        ignore = out_dir / ".gitignore"
        if not ignore.exists():
            ignore.write_text("# lu floorplan output\n*\n", encoding="utf-8")
        (out_dir / "graph.json").write_text(
            json.dumps(fp_graph, ensure_ascii=False, separators=(",", ":")),
            encoding="utf-8",
        )
        page = out_dir / "index.html"
        page.write_text(html, encoding="utf-8")
        artifact_path = str(page)

    probe = QueryProbe(
        name="floorplan_build",
        seconds=round(elapsed, 4),
        detail={
            "nodes": len(fp_graph.get("nodes", ())),
            "links": len(fp_graph.get("links", ())),
            "flows": len(fp_graph.get("flows", ())),
            "html_bytes": len(html.encode("utf-8")),
        },
    )
    return probe, artifact_path


def _copybook_probe_arg(copy_name: str, copy_path: str) -> str:
    leaf = Path(copy_path).name
    return leaf if Path(copy_path).suffix else copy_name


def run_benchmark(options: BenchOptions) -> BenchReport:
    """Run the four-stage read-only self-benchmark against *options.repo*."""
    repo = options.repo.resolve()
    opts = BenchOptions(
        repo=repo,
        jobs=options.jobs,
        suffix_only=options.suffix_only,
        quick=options.quick,
        redact=options.redact,
        keep_db=options.keep_db,
        floorplan_dir=options.floorplan_dir,
        no_progress=options.no_progress,
    )
    with tempfile.TemporaryDirectory(prefix="lucille-bench-") as tmp_dir:
        scratch = Path(tmp_dir)
        work_db = scratch / "bench.db"
        summary, cold_scan, stats = _run_cold_scan(opts, work_db)
        incremental = _run_incremental_probes(opts, work_db, summary)
        queries = _run_scan_queries(work_db)

        with contextlib.closing(_open_ro(work_db)) as con:
            hot = _pick_hot_copybook(con)
            inventory = build_inventory(summary.files, stats)
            error_buckets = build_error_buckets(summary.files)
            resolution = build_resolution(con, summary)
            top_missing = find_top_missing(con)
            snapshot = build_snapshot(con, summary)

        if not opts.quick:
            cobol_path = _pick_cobol_program(summary.files)
            copy_arg = _copybook_probe_arg(hot[1], hot[2]) if hot is not None else None
            queries.extend(_run_agent_probes(repo, scratch, cobol_path, copy_arg))

        artifacts: dict[str, str] = {}
        if (not opts.quick) or (opts.floorplan_dir is not None):
            fp_probe, fp_path = _run_floorplan_probe(repo, work_db, opts.floorplan_dir)
            queries.append(fp_probe)
            if fp_path is not None:
                artifacts["floorplan"] = fp_path

        if opts.keep_db is not None:
            opts.keep_db.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(work_db, opts.keep_db)
            artifacts["db"] = str(opts.keep_db)

    recommendations = build_recommendations(
        inventory, resolution, top_missing, error_buckets, redacted=False
    )
    env = EnvironmentInfo(
        lucille_version=__version__,
        python_version=platform.python_version(),
        platform=f"{platform.system()} {platform.machine()}".strip(),
        cpu_count=os.cpu_count() or 1,
        jobs_used=opts.jobs if opts.jobs is not None else _default_jobs(),
    )
    report = BenchReport(
        schema_version=SCHEMA_VERSION,
        generated_at=datetime.now(UTC).isoformat(timespec="seconds"),
        repo=str(repo),
        redacted=False,
        quick=opts.quick,
        environment=env,
        cold_scan=cold_scan,
        incremental=incremental,
        queries=queries,
        inventory=inventory,
        error_buckets=error_buckets,
        resolution=resolution,
        top_missing=top_missing,
        snapshot=snapshot,
        recommendations=recommendations,
        artifacts=artifacts,
    )
    return redact_report(report) if opts.redact else report
