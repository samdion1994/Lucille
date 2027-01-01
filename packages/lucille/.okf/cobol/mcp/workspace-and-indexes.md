---
type: Module
title: MCP Workspace, Facts Store & Cross-Program Indexes
description: Workspace & ParsedProgram (workspace.py), FactsStore (facts.py), facts_json.py, ScopeDatabase (scope_store.py), codebase_index.py, and warmup.py — path guard, config, LRU cache, locking/cancellation, per-file caps, and SQLite/PostgreSQL persistence.
tags: [mcp, workspace, cache, indexes, facts-store, scope-store, threading]
timestamp: 2026-12-19T00:00:00Z
---

# MCP Workspace, Facts Store & Cross-Program Indexes

Covers `src/lucille/workspace/agent/workspace.py`, `codebase_index.py`,
`facts.py`, `facts_json.py`, `scope_store.py`, and `warmup.py`. See
[../mcp.md](../mcp.md) for the routing page.

## `Workspace` & `ParsedProgram` (`workspace.py`)

* **Shared analysis facts:** `ParsedProgram.context(unit)` keeps one
  [`ProgramContext`](../analysis.md#calling-conventions) per unit per parse;
  `.xref(unit)` / `.flow(unit)` run under `stdout_to_stderr()`.
  `ParsedProgram.report(name, unit, build)` memoizes other analyzer reports
  beside the parse so the LRU cache drops them together.
* **Encoding:** `Workspace.read_text` uses `read_program_source` (decoding
  cp1252/Latin-1; lossy decodes become `incomplete-analysis` caveats). Plain
  text scans (`jcl_index`, `jcl_common`, `callers`) use
  `lucille.core.source_io.read_source`.
* **Path guard & refused copybook dirs:** `Workspace.resolve()` resolves
  symlinks, then `_within()` allows paths under root and, under a vetted
  outside copybook directory (`_outside`), only members (`_member_of`: suffix
  in `COPYBOOK_MEMBER_SUFFIXES` — `.cpy`, `.cbl`, `.cob`, `.copy`, `.dcl`, `""`
  — and no dot-named component). `program_files()` and `files_named()` apply
  `_within()` so escaping symlinks are never indexed. `_use_config()` filters
  `copybook_path` via `_refusal(dir)`: refuses filesystem root, root ancestors,
  `Path.home()` and its ancestors, `REFUSED_SYSTEM_DIRS` (`/etc`, `/proc`,
  `/sys`, `/dev`, `/boot`, `/run`, `/var/run`), and dot-named components,
  stripping them with `dataclasses.replace` and recording `refused_copybook_dirs`.
  `_parse()` emits an `unresolved-copybook` caveat naming refused dirs when
  COPYs go unexpanded or resolve from `SYSTEM_COPYBOOK_DIR` (`_bundled_members`);
  `lu mcp` warns on stderr per refused dir.
* **Config & site settings:** `_root_config_file(root)` reads `lucille.toml`
  (or `pyproject.toml` `[tool.lucille]`) only in root itself (no walk-up).
  Unless `--config`/`--no-config` (`args._config_explicit`) pinned it,
  `refresh_config()` watches `(mtime_ns, size)` and reloads/clears caches on
  change (`ConfigError` -> `ToolError`, retried next call). Supplies copybook
  paths, source format, `debug_lines`, `define` (`define: [X=]` = empty value),
  and `project.abend_programs` (applied thread-locally via
  `Workspace.site_settings()` -> `using_site_abend_programs()`, wrapped around
  every `BaseTools` public method via `__init_subclass__`, `compute_facts()`,
  and warm-up builds).
* **Parse & bare copybooks:** Always `COLLECT_ALL`, expanding with
  `skip_missing_copybooks=True` + `with_system_copybooks()`. Hard
  `PreprocessingError`s degrade to plain parse with `unresolved-copybook`.
  `>>DEFINE` symbols apply before plain parses. For non-program suffixes with
  no division header, `_parse()` wraps via
  `lucille.cobol.layout.copybook.wrap_copybook_fragment`, unwraps line numbers
  via `_unwrap_source_map()`, and groups 01-less fragments under
  `<STEM>-RECORD` (`_group_fragment` -> `group_fragment_records`,
  `incomplete-analysis` caveat; items before the first 01 get
  `_unresolved_layout_effect`). Program-suffixed files without headers stay
  failed programs.
* **Locations & degraded members:** `ParsedProgram.locate()` maps expanded
  lines via `expansion_source_map` and adds `source_column_offsets()`
  ([../analysis/lint.md](../analysis/lint.md)). `_parse()` maps lexer/parser
  diagnostics (`_member_diagnostics()`) to COPY members (`incomplete-analysis`
  caveat) and records `ParsedProgram.degraded_names` (`names_declared_in()`,
  using `code_area` / `is_fixed_comment_line`). `lint` suppresses undefined-name
  noise on those names (`_without_degraded_undefined()`); `record_layout` and
  `explain_symbol` add `declared_in_degraded_copybook`
  (`_degraded_declaration()`); `decode_record` checks `_missing_fields_caveat()`.
  `_copybook_item_names()` grades unused copybook fields as `info` in `lint`.
  `partial-parse` and unexpanded warnings cite on-disk `file:line`
  (`_describe_error()`, `_cite_expanded_lines()`).
* **Program discovery & sniffing:** `program_files()` walks `lucille.toml`
  `extensions` (default `.cbl`/`.cob`/`.cobol`, skipping hidden dirs and
  in-root copybook dirs) and sniffs suffix-less PDS members or program-suffixed
  members in copybook folders with `_has_program_id` (first 64 KiB has
  `PROGRAM-ID` and no `JOB`/`PROC` statement — checking `is_file()` first so
  FIFOs are never opened, ignoring `//0001* JOB` comments and `//0001 PROC.`
  paragraphs; `_MEMBER_JOB` handles templated `//@jobname@ JOB`). `_resolved_in`
  caches directory listings by `(mtime_ns, size)` (`_stat_stamp`, not kept
  younger than `_SETTLED_NS`, dropped when unwalked or on config change),
  stamping sniffed members by `(mtime_ns, size)` without hashing them whole.
* **LRU cache & stamps:** keyed by resolved path (`--cache-size`, default 32).
  `_stamp` stamps regular files by content (`facts_stamp` — mtime-only touches
  stay hits) and directories by listing (`facts_stamp(path, hidden=True)`:
  names, kinds, symlinks, program roles via `_facts_cache._entry_key`), plus
  nearest config's preprocessor fingerprint. Reuses cached parses only while
  program, copybooks, and copybook dirs/immediate subdirs hold.
* **Locking, cancellation & stdio:** `Workspace` is not thread-safe. Locked
  tools run under `Workspace.lock` via `anyio.to_thread.run_sync(...,
  abandon_on_cancel=True)`; unlocked tools (`locked=False`, `_UNLOCKED`: `scan`
  and `cli`) use a thread-local `Workspace.cancel_scope()` so long commands do
  not block other tools. Cancellation sets `Workspace.cancel` (checked before
  each file by `report_progress` -> `check_cancelled()`, raising `Cancelled`, a
  `BaseException` that `except Exception` cannot turn into a caveat; pooled
  computes close/shutdown immediately without saving; child CLIs are killed
  with their process group every 0.25 s). Warm-up (`cancellable=False`) is
  never cancelled. Library code runs under `stdout_to_stderr()`.
* **Per-file caps & read-only mode:** `Workspace.max_file_bytes` (checked via
  `lucille.core.isolated.oversize_reason` -> `ToolError` / non-transient
  failure) and `FactsStore(timeout_seconds=)` (passed to `iter_isolated`,
  inheriting `$LUCILLE_ITEM_TIMEOUT` via `inherited_timeout()` and pooling even
  small counts when set) are included in `_config_key()` alongside
  `LUCILLE_COPYBOOK_ORDER` and root preprocessor fingerprint
  (`lucille.core.preprocessors`). `lu mcp` and `mcp/mock._cobol_server` default
  them on (`lucille.toml` `[cobol.limits]`, else `DEFAULT_MAX_FILE_BYTES` 16 MiB
  / `DEFAULT_FILE_TIMEOUT_SECONDS` 300 s); library defaults are `None`. While a
  `readOnlyHint` tool runs (`_READ_ONLY_TOOLS`), `Workspace.read_only` is set
  so `scope_store.synced()` returns `None` instead of writing the scan DB.

## Cross-program indexes (`codebase_index.py`)

`Workspace.index(name, build)` caches each root-wide index with `tree_stamps()`
(invalidated on `_use_config()` or stamp changes). Every index records `failed`
and `file_caveats`, folded via `_carry_index_caveats` / `_notes` (`NOTES_SHOWN`
named, then count, root stripped via `_relative`).

| Index | Built on first | Contents |
|-------|----------------|----------|
| `programs` | program-level `callers_of`, `impact_of_change`, `codebase_overview` | `UnitFacts` (`id`, `file`, `depth`, `unit_kind`, `graph_id`, `entries`, `services`, `commarea`, `cics_files`, `_calls`), `CodebaseGraph` via `CodebaseGraphBuilder.assemble()` over `GraphPart`s (no second parse), `copy_sites`, plus `_absorb_other_languages()` |
| `lineage` | field-mode `impact_of_change`, `where_from`, `value_reach` | All units' `FieldFlowAnalyzer` reports (source-mapped) in one `LineageGraph`, JCL bindings (`load_jobs` over `Workspace.proc_directories()`, `configured`, `jcllib_directories`, `discovered`; unread steps -> `join_caveats`), `edge_files`, `start_names`, `program_files`, `bindings`, `passthroughs`, `jcl_caveats` |
| `health` | `codebase_overview` | `TechnicalDebtAnalyzer` grades/scores (reusing memoized flow & redundancy), `cross_file_clone_groups` over a hand-built `ScanReport` with `origin` and `body_origin` |
| `statements` | root-wide `find_statements` (fallback without scan DB) | All `StatementRow`s (`FACTS_VERSION` tracks schema) |

**Lineage hop locations:** `_hop_location` prefers `Hop.origin_file` (from
source-mapped edge `origin.file`), falling back to `edge_files` keyed by
`(PROGRAM, line, kind, statement)` (`None` on collision, never guessed), own
file when unexpanded, else `null` with `unmapped-location`. Join hops have no
`location`.

## `FactsStore`, `ScopeDatabase` & warm-up

* **`FactsStore` (`facts.py`, `Workspace.facts_store` / `store_for()`):**
  computes `FileFacts` once per file via `compute_facts()` (`cached_or_parse`,
  never polluting LRU; shares `parsed.context(unit)` for `_field_flow` /
  `_file_facts`). Stamps cover the program, source-map files,
  `ParseResult.expansion_copybooks`, and copybook dirs.
  * **Parallelism & fault isolation:** with `workers > 1` and >=
    `PARALLEL_THRESHOLD` (12) stale files (or when timeout is set), runs
    `lucille.core.isolated.iter_isolated` (`spawn` context; `_init_worker`
    dup2s stderr->stdout, calls `keep_copybook_lookups()`, builds vetted
    `Workspace`). Pool failures (`_transient(reason)`, `transient=True`: dead
    worker, IPC error, `MemoryError`, startup failure) are never cached; failed
    files retry once alone (`_retry_alone`) and record in `_retried`.
  * **Per-user SQLite cache:** `facts-<sha of root>.sqlite` under
    `default_cache_dir()` (`lucille.core.state` `cache/facts`; one-time
    migration from legacy `~/.cache/lucille/mcp`, guarded by
    `cache/.facts-legacy-checked`, never deleting an unmovable legacy dir).
    Schema: `meta` (key = `FACTS_VERSION`, `lucille.core.build_fingerprint()`,
    Python version, `_config_key()`), rows `(path, core, heavy, scope)` with
    zlib-1 compressed pickles (`_pack`/`_unpack`). `HEAVY_FIELDS` (`lineage`,
    `lineage_problems`, `statements`, ~90% of bytes) load only on
    `facts(heavy=True)` / `surveyed(heavy=True)` (`_load_heavy`); `scope_rows`
    loads per file via `FactsStore.scope_rows()`. `_save()` updates only
    `_dirty` / `_gone` inside one `BEGIN IMMEDIATE` transaction (`DB_TIMEOUT`
    2 s); corrupt DBs are dropped (`_drop_database`), locked DBs skipped.
    Default cache dir evicts other roots' LRU caches (`_evict_once`); explicit
    `--cache-dir` is never evicted. `load_extra(name)` / `save_extra(name, val)`
    store `languages` and `jcl` indexes.
* **Scan database integration (`scope_store.py`, `facts_json.py`):**
  `ScopeDatabase` (`open_for`, `read_scan`, `scan_target`, supporting SQLite
  files and PostgreSQL URLs via `lucille.scan.api.connect_database`, logging
  via `redact_db_url`) shares facts across commands without pickles:
  * `scope_files.core` (`facts_json.encode`/`decode`, schema 7) and
    `scope_files.heavy` (`encode_heavy`, schema 8) hydrate `FactsStore._load`
    and `_load_heavy_scan` when per-user cache is cold.
  * `file_facts.core` (`core_payload`, scan schema 15) hydrates
    `FactsStore._load` through `stored_core` (version-gated, no whole-facts
    unpickle), and `file_facts.heavy` hydrates `_load_heavy_scan` through
    `heavy_facts` — dual-source: the extraction's heavy blob first (stamps
    from its `file_facts.scope` payload, `scope_rows` restored with it),
    else the `scope_files` row under this key.
  * `scope_files.uses` / `program_dd_uses` (`FileFacts.uses`), `scope_names` /
    `scope_rows` (`FileFacts.scope`: `ScopeFacts`), and `statements` /
    `statement_operands` (sorted JSON keys for determinism) answer
    `change_scope`, `find_statements`, `dataset_users`, and `jobs_running`
    without reparsing.
  * `scope_store.synced()` first writes the missing files' `scope_files`
    rows from `file_facts.scope` blobs (`stored_scope` + `write_stored`:
    core and heavy copied verbatim, nothing re-encoded; graph parts kept
    from the `core` blobs via `_keep_stored_graph_parts`) and computes only
    the files without a current scope blob, streaming those via
    `FactsStore.on_computed` to `_Streamed` (batches of 64,
    `synchronous = NORMAL`, stopping cleanly on Ctrl+C or lock failure)
    and populating `file_results` graph parts (`_keep_graph_parts` when
    `_parses_as_graph_command` holds) so `copybook-impact` /
    `codebase-graph` reuse them.
* **Warm-up & progress (`warmup.py`):** `warm_indexes()` runs `warm()` (pooled
  outside `Workspace.lock` with `_busy` cleared so callers wait instead of
  recomputing, or serial under `Workspace.lock` -> `FactsStore.lock`), then
  builds `programs` and `jcl` indexes in a background thread.
  `FactsStore._compute()` reports per-file progress via
  `Workspace.report_progress` (throttled by `PROGRESS_INTERVAL`; raising
  listeners dropped). `facts.py` / `warmup.py` log at INFO/WARNING;
  `FactsStore.status()` serves `lucille://status` lock-free.

## See also

* [../mcp.md](../mcp.md) — routing page
* [tools.md](tools.md) — tools reading `Workspace` and indexes
* [jcl-and-ops.md](jcl-and-ops.md) — JCL index & `ScopeDatabase` consumers
* [server-and-envelope.md](server-and-envelope.md) — stdio server, `off_loop`, logging
