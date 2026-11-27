# `lucille bench`: Enterprise Self-Benchmark Design

Status: accepted, 2026-11-26.

## Goal

Enterprise mainframe teams rarely share proprietary COBOL, JCL, PL/I, or HLASM
checkouts externally. `lucille bench <repo>` gives those teams a single,
zero-network, strictly read-only command they can run inside an air-gapped
environment (from source or from the standalone Nuitka executable) to evaluate
`lucille` on their own codebase in minutes.

It answers four adoption questions in one pass:

1. **Speed & footprint**: how fast is a cold repository scan on this machine,
   how do incremental scans scale on no-op, single-program, and hot-copybook
   edits, and how fast are interactive queries (`entry-points`, `call-tree`,
   `program_brief`, `impact_of_change`, and `floorplan`)?
2. **Coverage & encoding readiness**: what languages, extensionless PDS
   members, and character encodings (`cp037` EBCDIC, `utf-8`, `cp1252`,
   `latin-1`) exist, and what share parses cleanly (`ok` / `partial` / `error`)?
3. **Resolution & configuration gaps**: what share of `COPY`, `CALL`, `EXEC`,
   and `PROC` references resolve locally or to known IBM system targets, and
   which top missing members or configuration changes would unlock the biggest
   coverage gains?
4. **Immediate architectural insight**: what entry points, business rules,
   most-shared copybooks, and highest-complexity paragraphs were discovered,
   plus an optional shareable `--redact` scorecard that strips every path,
   symbol, and diagnostic string for management sign-off or feedback.

## Command Line Contract

```text
lucille bench <repo> [--format text|markdown|json] [--out FILE]
                   [--redact] [--quick] [--floorplan DIR] [--keep-db FILE]
                   [--jobs N] [--suffix-only] [--no-progress]
```

* **Exit codes**: `0` when the benchmark completes and the report is written
  (parse failures inside `<repo>` are metrics, not fatal); `2` for invalid
  arguments, a non-directory `<repo>`, or an I/O / SQLite write failure on
  `--out`, `--keep-db`, or `--floorplan`.
* **Read-only guarantee**: all scratch SQLite databases, `FactsStore` caches,
  and temporary floorplan builds live in a `tempfile.TemporaryDirectory`.
  Nothing is written inside `<repo>` unless the caller explicitly sets
  `--out`, `--keep-db`, or `--floorplan` to a path inside it.
* **Zero optional runtime dependencies**: uses Python standard library only
  (`sqlite3`, `tempfile`, `time`, `platform`, `ctypes`/`resource`, `json`,
  `shutil`, `argparse`).

## Benchmark Pipeline

### Stage 1: Cold Full Scan & Inventory

Runs `lucille.scan.api.scan_repository(repo, work_db, incremental=False, ...)`
with a `PhaseTimer` wrapping `ProgressLine` (unless `--no-progress`) to measure
wall-clock seconds per phase (`discover`, `read`, `extract`, `resolve`,
`write`), files/s, lines/s, SQLite database byte size, and OS-reported peak
process RSS (`GetProcessMemoryInfo` on Windows; `resource.getrusage` self +
children on POSIX).

Reads each scanned file once to compute exact line/byte totals, extensionless
member counts, and encoding distribution via
`lucille.core.source_io.detect_encoding`.

### Stage 2: Safe Incremental Probes

Measures `--incremental` behavior directly against `work_db` without modifying
any file in `<repo>`:

* **No-op rescan (`noop`)**: immediate `--incremental` pass verifying baseline
  hash/context verification overhead (`extracted == 0`).
* **Single-program edit (`single_program`)**: invalidates `sha256` on one
  program row in `work_db` (preferring a COBOL program) and measures the
  incremental rescan (`extracted == 1`).
* **Hot-copybook edit (`hot_copybook`)**: locates the resolved copybook with
  the highest distinct-caller fan-out, follows transitive resolved `includes`
  edges in `work_db`, invalidates `sha256` on that copybook row and `context`
  on its transitive dependents in `work_db`, and measures the incremental
  rescan. Because this final incremental pass restores true hashes and
  contexts, `work_db` ends completely consistent (safe for `--keep-db`).

### Stage 3: Interactive Query & Map Probes

Opens `work_db` read-only (`mode=ro`) and times:

* `entry_points`: `load_graph` + `find_entry_points`.
* `call_tree`: `build_tree` on the largest discovered entry point (by
  `flow_nodes` count).
* When `--quick` is **not** set:
  * `program_brief`: `CobolTools.program_brief` on a representative COBOL
    program using an isolated scratch `FactsStore` cache directory.
  * `impact_of_change`: `CobolTools.impact_of_change` on the hottest copybook.
* `floorplan_build`: runs when `--quick` is **not** set OR when
  `--floorplan DIR` is given. Times `load_scan`, `build_graph`, and
  `render_page`; writes `graph.json`, `index.html`, and `.gitignore` when
  `--floorplan DIR` is set.

### Stage 4: Coverage, Resolution & Recommendations

Queries `work_db` and `ScanSummary` for:

* Per-language counts, LOC, bytes, and `ok` / `partial` / `error` /
  `not_parsed` breakdowns.
* Categorized partial/error buckets (`missing-copybook`, `missing-proc`,
  `jcl-syntax-recovery`, `worker-crash`, `decode-error`, `parse-error`).
* Connection counts by resolution (`resolved`, `system`, `builtin_proc`,
  `external`, `internal`, `unresolved`) and by connection type, plus
  ambiguous namesake and tie counts.
* Top unresolved targets ranked by reference count and distinct source files.
* Executive snapshot: entry points by kind, total extracted business rules,
  unreached program count, top shared copybooks, and highest-complexity
  programs/paragraphs.
* Prioritized, actionable recommendations (e.g., resolving top missing
  copybooks, setting `JCL_PROCLIB_PATH`, confirming extensionless/EBCDIC
  handling).

## Privacy-Safe Redaction (`--redact`)

When `--redact` is passed, `redact_report()` transforms the finished
`BenchReport` (`schema_version = 1`):

* Replaces `repo` and `artifacts` values with `"[REDACTED]"`.
* Deterministically anonymizes all file paths, program names, copybook names,
  PROC names, entry-point names, and paragraph names via per-kind counters
  (`PROGRAM_001`, `COPYBOOK_001`, `PROC_001`, `FILE_001`, `ENTRY_001`,
  `PARA_001`, `TARGET_001`) so relative fan-out stays visible with zero IP leak.
* Strips diagnostic error samples (`sample = None`) and identifying fields in
  query probe details.
* Generates redaction-safe recommendations that cite counts and percentages
  without member or path names.

## Architecture & Placement

`lucille.workspace.bench` sits in `lucille.workspace`, strictly respecting
`.importlinter` (`cli > mcp > (mock | workspace) > scan > cobol > ... > core`):

* `src/lucille/workspace/bench/` (`model.py`, `metrics.py`, `diagnose.py`,
  `runner.py`, `redact.py`, `render.py`, `cli.py`, `__init__.py`).
* Exported to the CLI controller via `lucille.workspace.api.bench_main`.
* Routed as top-level command `lucille bench` in `lucille.cli`.
* Covered by `tests/cli/golden_commands.tsv`, `tests/cli/test_e2e_commands.py`,
  `tests/workspace/bench/`, `.okf/workspace/index.md`, and `docs/general/`.
