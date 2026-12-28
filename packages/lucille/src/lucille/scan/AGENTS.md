# AGENTS.md — `lucille.scan`

Orientation for coding agents working in `packages/lucille/src/lucille/scan/`.
For repository-wide rules (import layers, ratchets, CI, CLI contracts, release
process), read the root [`AGENTS.md`](../../../../../AGENTS.md).

## OKF Knowledge Bundle

**Load [`.okf/scan/index.md`](../../../.okf/scan/index.md) before editing** — it
documents the scan pipeline, SQLite/PostgreSQL schema versions, incremental
context fingerprints, resolution rules, metrics, flows, results tables, and
shared `testdata/` planning. `.okf/scan/log.md` is a closed archive — never add
entries to it.

## Overview & Pipeline

`lucille.scan` maps every cross-file connection across a mainframe checkout
(COBOL, copybooks, JCL, PROCs, PL/I, HLASM, REXX, CICS/BMS/MFS/DDL/IMS
definitions) into a SQLite (or `[postgres]` PostgreSQL) database, and powers
`lu scan`, `lu entry-points`, `lu call-tree`, and `lu metrics`.

```text
discover.py (suffix + 16 KiB extensionless sniff)
  -> per-language extractors (cobol*.py, jcl*.py, pl1.py, asm.py, rexx.py, defs.py, rules.py, traits.py, measures.py, findings.py)
  -> resolve.py + nearest.py + systems.py (target resolution & IBM system names)
  -> datasets.py + relations.py (COBOL-to-JCL dataset joins & store-to-store dataflow lineage)
  -> store.py + flows.py + metrics.py + results.py + summaries.py (atomic DB write, entry points, metrics, stored analysis results)
```

| Key area | Modules |
|---|---|
| Public surface & CLI | `api.py`, `cli.py` (`lu scan`), `map_cli.py` (`lu entry-points`, `lu call-tree`), `metrics_cli.py` (`lu metrics`) |
| Orchestration & safety | `runner.py`, `context.py` (incremental fingerprints), `lock.py` (`<db>.lock`), `store.py`, `db.py`, `timing.py`, `progress.py` |
| Graph & reachability | `entry_points.py`, `call_tree.py`, `reachability.py`, `mock_results.py` |
| Shared testdata planner | `testdata/` (`plan.py`, `match.py`, `build.py`) — shared by `lu testdata` (`workspace`) and `lu mock app init` (`mock`) |

## Layering & Key Invariants

- **Import layers** (`.importlinter`): `cli > mcp > (mock | workspace) > scan > cobol > (jcl | pl1 | asm | defs) > core`.
  - Reads lower languages strictly through `lucille.<lang>.api` (and `lucille.cobol.ast`).
  - Never imports `lucille.mock` or `lucille.workspace` (`mock_results.py` reads `.lucille/*.{run,mutation,inputs}.json` as plain JSON).
  - External packages import only `lucille.scan` and `lucille.scan.api` (`scan-public`).
- **Atomic writes & cross-process locking** (`lock.py`, `store.py`): `held(db)`
  acquires an exclusive OS lock on `<db>.lock`; writes go to a unique
  `<db>.<random>.tmp` and atomically `os.replace` over `<db>`. Forked workers
  close inherited lock FDs via `os.register_at_fork`; interrupts clean up temp
  files and kill child process groups (`results._kill_group`).
- **Schema & extraction versioning**: bump `PRAGMA user_version` /
  `EXTRACT_VERSION` whenever stored extraction shape changes so `--incremental`
  cleanly falls back to a full rebuild on older databases.
- **Nearest-first resolution**: ambiguous targets resolve via `nearest.py`
  (`same_file` → `same_directory` → shared prefix → deterministic path tie).
- **Fault isolation**: per-file parse/extraction errors mark the file `error` or
  `partial` without aborting the scan; flows and metrics write inside savepoints.

## Commands

Run from `packages/lucille/` with the workspace venv (`.venv`):

```bash
pytest tests/scan -n auto --no-cov             # scan tests (--no-cov skips global floor)
lint-imports --no-cache                        # import contracts (scan-public, layers)
python tools/okf_check.py                      # verify OKF claims, paths, and links

# CLI examples
lu scan <repo> [--db FILE] [--incremental] [--jobs N] [-v|-vv|-vvv]
lu entry-points --db ./.lucille/lucille-connections.db
lu call-tree <NAME> --db ./.lucille/lucille-connections.db
lu metrics --db ./.lucille/lucille-connections.db
```

- **Coverage floor**: 90% branch coverage for `lucille.scan` (`tools/coverage_floors.py`).
- **Profiling**: use Python 3.15's Tachyon statistical profiler (`python -m profiling.sampling run --pstats --sort cumtime -l 40 -m lucille scan ...`), not `cProfile`. `tools/scan_bench.py --profile` still writes cProfile files for compatibility, but prefer Tachyon for new profiling work.
- **Scan performance**: `packages/lucille/design/scan/performance.md` holds the stage-by-stage breakdown (times, multiprocessability, disk/DB I/O) and the optimization history. Update it whenever a scan optimization lands, after re-benchmarking against the parent commit with `tools/scan_bench.py` (same `--work` folder, medians not single runs).
