#!/usr/bin/env python3
"""Benchmark ``lu scan``: wall time per scenario and per stage of the scan.

Every measurement runs in a fresh Python process (imports, caches and memory
start cold, as they do for ``lu scan``), over a private copy of the corpus,
so a scenario that edits a file never touches the original.

Scenarios:

* ``full``           a rebuild (no database);
* ``full-results``   a rebuild with ``store_results=True``, so the run
                     includes ``results.fill`` (the analysis subprocesses
                     and ``write_tables``): the shape ``lu scan`` takes
                     by default, and the most expensive one;
* ``noop``           an incremental scan with nothing changed;
* ``copybook``       an incremental scan after one appended comment line in
                     the copybook the most programs COPY;
* ``program``        an incremental scan after one edited COBOL program.

Each stage of the scanning process is timed by wrapping the function that
does it (inclusive times; ``extract`` is the extraction itself, on the
workers when ``--jobs`` > 1, ``scan_all`` adds the reuse checks and the
``extract_json`` dumps around it). Usage::

    python tools/scan_bench.py CORPUS... [--jobs 1,16] [--repeat 3]
        [--scenarios full,noop,copybook,program] [--out run.json]
        [--compare baseline.json] [--profile DIR] [--work DIR]

``--compare`` prints each median beside the baseline's, with the change, and
whether the database came out the same: every table but the scan history
hashed (``same``), the same but for the incremental-reuse fingerprints
(``same rows``), or ``DIFFERENT``. The corpus is copied into ``--work``
(default ``<tmp>/scan-bench-work``, emptied first), a fixed folder so the
absolute paths a scan stores, and with them the hashes, compare across runs.
``--profile`` writes one cProfile file per measurement of the scanning
process (``snakeviz`` / ``python -m pstats`` read it). Corpora are folders;
``tools/cobol/corpus/fetch.py --only carddemo`` fetches CardDemo pinned.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

SCENARIOS = ("full", "full-results", "noop", "copybook", "program")

#: (module, attribute, stage) wrapped in the measured process. A function a
#: module imported by name is wrapped where it is looked up.
_STAGES = (
    ("lucille.scan.runner", "discover", "discover"),
    ("lucille.scan.runner", "_prepare", "prepare"),
    ("lucille.scan.runner", "_load_wrappers", "config"),
    ("lucille.scan.store", "load_previous", "load_previous"),
    ("lucille.scan.store", "load_copy_members", "load_copy_members"),
    ("lucille.scan.runner", "_scan_all", "scan_all"),
    ("lucille.scan.runner", "_extract", "extract"),
    ("lucille.scan.runner", "resolve", "resolve"),
    ("lucille.scan.runner", "_mark_external_copybooks", "external_copybooks"),
    ("lucille.scan.datasets", "resolve_datasets", "datasets"),
    ("lucille.scan.store", "write_database", "write"),
    ("lucille.scan.store", "_insert_files", "write.files"),
    ("lucille.scan.store", "_insert_connections", "write.connections"),
    ("lucille.scan.store", "_insert_rules", "write.rules"),
    ("lucille.scan.flows", "write_flows", "write.flows"),
    ("lucille.scan.metrics", "write_metrics", "write.metrics"),
    ("lucille.scan.results", "carry", "write.carry"),
    # ``fill`` runs its analysis commands as subprocesses, so only the
    # parent-side total (and ``write_tables``) is timed here.
    ("lucille.scan.results", "fill", "results.fill"),
    ("lucille.scan.results", "write_tables", "results.write_tables"),
)


# --------------------------------------------------------------------------
# The measured process
# --------------------------------------------------------------------------


def _instrument(times: dict[str, float]) -> None:
    import functools
    import importlib

    for module_name, attr, stage in _STAGES:
        module = importlib.import_module(module_name)
        original = getattr(module, attr)

        def timed(*a: Any, _f: Any = original, _s: str = stage, **k: Any) -> Any:
            t0 = time.perf_counter()
            try:
                return _f(*a, **k)
            finally:
                times[_s] = times.get(_s, 0.0) + time.perf_counter() - t0

        setattr(module, attr, functools.wraps(original)(timed))


def _peak_rss_mb() -> float | None:
    try:
        from lucille.workspace.bench.metrics import peak_rss_mb
    except ImportError:
        return None
    return peak_rss_mb()[0]


def _digests(db: str) -> dict[str, str]:
    """What the scan wrote, hashed: ``all`` covers every table but the scan
    history (and file modification times); ``rows`` leaves out the
    incremental-reuse fingerprints too (``files.context`` and the context
    inside ``extract_json``), which a change to what a fingerprint covers
    changes on purpose."""
    import hashlib
    import sqlite3

    con = sqlite3.connect(db)
    try:
        full, rows = hashlib.sha256(), hashlib.sha256()
        tables = [
            r[0]
            for r in con.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name"
            )
        ]
        for table in tables:
            if table == "scans":
                continue
            cols = [r[1] for r in con.execute(f"PRAGMA table_info({table})")]
            cols = [c for c in cols if c != "mtime"]
            query = f"SELECT {', '.join(cols)} FROM {table} ORDER BY {', '.join(cols)}"
            for row in con.execute(query):
                full.update(repr(row).encode())
                if table == "files":
                    record = dict(zip(cols, row, strict=True))
                    record.pop("context", None)
                    try:
                        extract = json.loads(record.get("extract_json") or "{}")
                    except ValueError:
                        extract = {}
                    extract.pop("context", None)
                    record["extract_json"] = json.dumps(extract, sort_keys=True)
                    row = tuple(sorted(record.items()))
                rows.update(repr(row).encode())
        return {"all": full.hexdigest()[:16], "rows": rows.hexdigest()[:16]}
    finally:
        con.close()


def _measure_one(args: argparse.Namespace) -> None:
    t0 = time.perf_counter()
    from lucille.scan.api import scan_repository

    import_s = time.perf_counter() - t0
    times: dict[str, float] = {}
    _instrument(times)
    profiler = None
    if args.profile_to:
        import cProfile

        profiler = cProfile.Profile()
        profiler.enable()
    t1 = time.perf_counter()
    summary = scan_repository(
        args.repo,
        args.db,
        incremental=args.incremental,
        jobs=args.jobs,
        store_results=args.store_results,
    )
    wall = time.perf_counter() - t1
    if profiler is not None:
        profiler.disable()
        profiler.dump_stats(args.profile_to)
    connections = sum(len(f.connections) for f in summary.files)
    print(
        json.dumps(
            {
                "wall_s": wall,
                "import_s": import_s,
                "stages": times,
                "files": len(summary.files),
                "connections": connections,
                "mode": summary.mode,
                "detail": {
                    k: v
                    for k, v in summary.detail.items()
                    if k in ("reused", "extracted", "deleted")
                },
                "peak_rss_mb": _peak_rss_mb(),
                "digest": _digests(args.db),
            }
        )
    )


# --------------------------------------------------------------------------
# The driver
# --------------------------------------------------------------------------


def _run_child(
    repo: Path,
    db: Path,
    jobs: int,
    incremental: bool,
    profile_to: Path | None,
    store_results: bool = False,
) -> dict[str, Any]:
    cmd = [
        sys.executable,
        __file__,
        "--one",
        "--repo",
        str(repo),
        "--db",
        str(db),
        "--jobs",
        str(jobs),
    ]
    if incremental:
        cmd.append("--incremental")
    if store_results:
        cmd.append("--store-results")
    if profile_to is not None:
        cmd += ["--profile-to", str(profile_to)]
    t0 = time.perf_counter()
    out = subprocess.run(cmd, capture_output=True, text=True)
    if out.returncode:
        sys.stderr.write(out.stderr)  # the scan's own traceback
        out.check_returncode()
    result: dict[str, Any] = json.loads(out.stdout.strip().splitlines()[-1])
    result["process_s"] = time.perf_counter() - t0
    return result


def _hot_copybook(db: Path) -> str | None:
    import sqlite3

    con = sqlite3.connect(db)
    try:
        row = con.execute(
            "SELECT f.path FROM connections c JOIN files f ON f.id = c.target_file_id"
            " WHERE c.type = 'includes' AND f.kind = 'copybook'"
            " AND f.language = 'cobol'"
            " GROUP BY f.path ORDER BY COUNT(DISTINCT c.source_file_id) DESC, f.path"
            " LIMIT 1"
        ).fetchone()
        return row[0] if row else None
    finally:
        con.close()


def _a_program(db: Path) -> str | None:
    import sqlite3

    con = sqlite3.connect(db)
    try:
        row = con.execute(
            "SELECT path FROM files WHERE language = 'cobol' AND kind = 'program'"
            " ORDER BY path LIMIT 1"
        ).fetchone()
        return row[0] if row else None
    finally:
        con.close()


def _touch(path: Path) -> None:
    """Append a comment line (fixed-format COBOL: '*' in column 7)."""
    data = path.read_bytes()
    newline = b"\r\n" if b"\r\n" in data else b"\n"
    if data and not data.endswith(newline):
        data += newline
    path.write_bytes(data + b"      * scan_bench edit" + newline)


def _resolved(path: Path) -> Path | None:
    """*path* resolved; None when it cannot be: a link loop or a link to
    nothing (strict, since on Python 3.13 a loop no longer raises and
    resolves to itself)."""
    try:
        return path.resolve(strict=True)
    except (OSError, RuntimeError, ValueError):
        return None


def _is_link(path: Path) -> bool:
    """A symlink, or a Windows junction (which copytree descends into)."""
    if path.is_symlink():
        return True
    isjunction = getattr(os.path, "isjunction", None)  # Python 3.12+
    if isjunction is not None:
        return bool(isjunction(path))
    parent = _resolved(path.parent)
    return (
        path.is_dir() and parent is not None and _resolved(path) != parent / path.name
    )


def _copy_corpus(corpus: Path, repo: Path) -> None:
    """Copy the resolved *corpus* to *repo*. A link or junction leading
    outside it, or resolving nowhere, is left out, so nothing from outside
    reaches the scratch folder; every other symlink is re-pointed at the
    copy of its target (a relative one may leave the corpus and come back),
    so the scan judges it as it would in the corpus."""

    def inside(path: Path) -> bool:
        real = _resolved(path)
        return real is not None and real.is_relative_to(corpus)

    def outside(folder: str, names: list[str]) -> set[str]:
        return {
            name
            for name in names
            if _is_link(Path(folder, name)) and not inside(Path(folder, name))
        }

    shutil.copytree(corpus, repo, symlinks=True, ignore=outside)
    for folder, dirs, files in os.walk(repo):
        for name in dirs + files:
            link = Path(folder, name)
            if link.is_symlink():
                real = _resolved(corpus / link.relative_to(repo))
                if real is None or not real.is_relative_to(corpus):
                    continue  # the copy left it out (``outside``)
                link.unlink()
                link.symlink_to(
                    repo / real.relative_to(corpus), target_is_directory=real.is_dir()
                )


def _bench_corpus(
    corpus: Path, args: argparse.Namespace, work: Path
) -> dict[str, list[dict[str, Any]]]:
    repo = work / corpus.name
    _copy_corpus(corpus, repo)
    db = work / f"{corpus.name}.db"
    runs: dict[str, list[dict[str, Any]]] = {}

    def profile_path(key: str, n: int) -> Path | None:
        if not args.profile:
            return None
        Path(args.profile).mkdir(parents=True, exist_ok=True)
        return Path(args.profile) / f"{corpus.name}-{key}-{n}.prof"

    for jobs in args.jobs:
        for scenario in args.scenarios:
            key = f"{scenario}@j{jobs}"
            runs[key] = []
            for n in range(args.warmup + args.repeat):
                # every scenario but a rebuild starts from a fresh full scan
                if scenario not in ("full", "full-results") or n == 0:
                    db.unlink(missing_ok=True)
                    _run_child(repo, db, jobs, False, None)
                if scenario in ("full", "full-results"):
                    db.unlink(missing_ok=True)
                    result = _run_child(
                        repo,
                        db,
                        jobs,
                        False,
                        profile_path(key, n),
                        store_results=scenario == "full-results",
                    )
                else:
                    target = None
                    if scenario == "copybook":
                        target = _hot_copybook(db)
                    elif scenario == "program":
                        target = _a_program(db)
                    if scenario != "noop" and target is None:
                        # timing a no-op scan as an edit would mislead
                        print(
                            f"{corpus.name} {key}: nothing to edit, skipped",
                            file=sys.stderr,
                            flush=True,
                        )
                        break
                    backup = None
                    if target is not None:
                        backup = (repo / target).read_bytes()
                        _touch(repo / target)
                    try:
                        result = _run_child(repo, db, jobs, True, profile_path(key, n))
                    finally:
                        if target is not None and backup is not None:
                            (repo / target).write_bytes(backup)
                    result["edited"] = target
                if n >= args.warmup:
                    runs[key].append(result)
                _report_line(corpus.name, key, n < args.warmup, result)
    return runs


def _report_line(corpus: str, key: str, warmup: bool, r: dict[str, Any]) -> None:
    tag = " (warm-up)" if warmup else ""
    print(
        f"  {corpus:<12} {key:<14} {r['wall_s']:8.2f}s  files={r['files']}"
        f" {r['detail']}{tag}",
        file=sys.stderr,
        flush=True,
    )


def _summarise(runs: dict[str, list[dict[str, Any]]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, results in runs.items():
        if not results:
            continue
        stages = sorted({s for r in results for s in r["stages"]})
        out[key] = {
            "wall_s": statistics.median(r["wall_s"] for r in results),
            "wall_min_s": min(r["wall_s"] for r in results),
            "process_s": statistics.median(r["process_s"] for r in results),
            "import_s": statistics.median(r["import_s"] for r in results),
            "files": results[0]["files"],
            "connections": results[0]["connections"],
            "peak_rss_mb": max((r["peak_rss_mb"] or 0) for r in results) or None,
            "digest": results[0].get("digest"),
            "stages": {
                s: statistics.median(r["stages"].get(s, 0.0) for r in results)
                for s in stages
            },
        }
    return out


def _same_output(new: dict[str, str] | None, old: dict[str, str] | None) -> str:
    """``same`` (every table), ``same rows`` (only the incremental-reuse
    fingerprints differ), ``DIFFERENT``, or ``?`` without both digests."""
    if not new or not old:
        return "?"
    if new.get("all") == old.get("all"):
        return "same"
    if new.get("rows") == old.get("rows"):
        return "same rows"
    return "DIFFERENT"


def _print_table(
    summary: dict[str, dict[str, Any]], baseline: dict[str, dict[str, Any]] | None
) -> None:
    for corpus, keys in summary.items():
        print(f"\n== {corpus}")
        for key, s in keys.items():
            base = (baseline or {}).get(corpus, {}).get(key)
            line = f"{key:<14} wall {s['wall_s']:8.2f}s (min {s['wall_min_s']:.2f})"
            if base:
                change = (s["wall_s"] - base["wall_s"]) / base["wall_s"] * 100
                line += f"   baseline {base['wall_s']:8.2f}s  {change:+6.1f}%"
                line += f"   output {_same_output(s.get('digest'), base.get('digest'))}"
            print(line)
            for stage, value in sorted(s["stages"].items(), key=lambda kv: -kv[1]):
                if value < 0.005:
                    continue
                cell = f"    {stage:<20} {value:8.3f}s"
                old = (base or {}).get("stages", {}).get(stage)
                if old:
                    cell += f"   {old:8.3f}s  {(value - old) / old * 100:+6.1f}%"
                print(cell)


def _environment() -> dict[str, Any]:
    try:
        rev = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            capture_output=True,
            text=True,
            check=False,
        ).stdout.strip()
    except OSError:
        rev = ""
    return {
        "python": platform.python_version(),
        "platform": platform.platform(),
        "cpus": os.cpu_count(),
        "git": rev,
        "when": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }


def _path_problem(corpora: list[Path], work: Path) -> str | None:
    """Why the resolved *corpora* cannot be benchmarked in *work*, which is
    emptied: one of them overlaps it, or two would share a path there (each
    is copied to ``work/<name>``, scanned into ``work/<name>.db`` and
    reported under its name)."""
    taken: set[str] = set()
    for corpus in corpora:
        if corpus.is_relative_to(work) or work.is_relative_to(corpus):
            return f"--work {work} overlaps the corpus {corpus}"
        paths = {corpus.name, f"{corpus.name}.db"}
        if paths & taken:
            return f"the corpus {corpus} would share a path in --work with another"
        taken |= paths
    return None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("corpora", nargs="*", type=Path)
    parser.add_argument("--jobs", default="1,16")
    parser.add_argument("--repeat", type=int, default=3)
    parser.add_argument("--warmup", type=int, default=1)
    parser.add_argument("--scenarios", default=",".join(SCENARIOS))
    parser.add_argument("--out", type=Path)
    parser.add_argument("--compare", type=Path)
    parser.add_argument("--profile")
    parser.add_argument("--work", type=Path, help="scratch folder (emptied)")
    # the measured process
    parser.add_argument("--one", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--repo", help=argparse.SUPPRESS)
    parser.add_argument("--db", help=argparse.SUPPRESS)
    parser.add_argument("--incremental", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--store-results", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--profile-to", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if args.one:
        args.jobs = int(args.jobs)
        _measure_one(args)
        return 0
    if not args.corpora:
        parser.error("name at least one corpus folder")
    args.jobs = [int(j) for j in args.jobs.split(",")]
    args.scenarios = [s for s in args.scenarios.split(",") if s]
    unknown = set(args.scenarios) - set(SCENARIOS)
    if unknown:
        parser.error(f"unknown scenarios: {', '.join(sorted(unknown))}")
    summary: dict[str, Any] = {}
    # One fixed folder, emptied first: the absolute paths a scan stores are
    # then the same from run to run, so the output digests compare.
    work = args.work or Path(tempfile.gettempdir()) / "scan-bench-work"
    if _is_link(work):  # emptying it would empty what it points at
        parser.error(f"--work {work} is a link: name the folder itself")
    work = work.resolve()
    corpora = [c.resolve() for c in args.corpora]
    problem = _path_problem(corpora, work)
    if problem:
        parser.error(problem)
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True, mode=0o700)  # the copies stay private
    try:
        for corpus in corpora:
            print(f"{corpus}", file=sys.stderr, flush=True)
            runs = _bench_corpus(corpus, args, work)
            summary[corpus.name] = _summarise(runs)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    baseline = None
    if args.compare:
        baseline = json.loads(args.compare.read_text(encoding="utf-8"))["results"]
    _print_table(summary, baseline)
    if args.out:
        args.out.write_text(
            json.dumps({"environment": _environment(), "results": summary}, indent=2),
            encoding="utf-8",
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
