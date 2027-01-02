---
type: concept
title: lucille.core testing
description: Where the core tests live, how to run them, and the coverage floor
tags: [core, testing, coverage]
timestamp: 2026-11-26
---
# Testing lucille.core

`tests/core/` has one file per area: `test_lines.py` (record splitting, `blank_jcl_records`), `test_source_io.py` (the decoding policy: UTF-8, UTF-8 BOM, UTF-16, cp1252 `\x85`, latin-1 fallback, cp037 with NL records, bytes past the 64 KiB sample, CR normalisation, record framing, explicit / unknown encodings, replace warnings and strict offsets, other error handlers passed through, `max_bytes`, `detect_file_encoding` on a late cp1252 / undefined byte; a scan of `src/lucille` for `read_text()` with no encoding, and an AST scan, `_unencoded_text_io`, for any `read_text` / `write_text` / text-mode `open()`, `Path.open` or `io.open` naming no encoding, #412), `test_errors.py` (the shared `ParseError`), `test_ast.py` (R15: the shared node base's traversal, navigation, the `find_all_by_type` cache returning a copy and dropped up the tree when children change, metadata, the validator), `test_small_modules.py`
(location, recovery, severity, exit codes, paths), `test_find_executable.py`
(`find_executable`: a program in the current folder is not found, with the
`shutil.which` premise checked on Windows; the current folder named on `PATH`,
empty, relative and excluded entries skipped; quoted entries; a name with a
folder part as given; `windows_system_program` under System32 whatever `%SystemRoot%` says, and its fallback refusing a relative SystemRoot or one in the current folder), `test_discovery.py`,
`test_preprocessors.py` (`[preprocess]` modules: order, `None` keeps the text, absolute path, one warning per broken module, missing module, `LUCILLE_NO_PREPROCESS`, no table, fingerprint follows the bytes, an edited module reloads, the shipped samples are no-ops, a module with a dataclass loads, stamps are cached by metadata (content re-read only on a metadata change; a missing file is not cached), failures are counted, `suppressed()` and its environment for child processes, a nested config's own fingerprint; #203: the same text from the same path runs the hook once and a changed text or module again, an unchanged answer kept without a copy, a failing hook tried and counted every time, the memo budget, a slow call logged, its file kept in the stats, `[preprocess] timeout_seconds` / `LUCILLE_PREPROCESS_TIMEOUT` stopping hanging hooks and imports without memoizing, recursive `apply` inside a hook, and pre-call / cache-hit TRACE logs), `test_tracing.py` (#203: level names, `split`, nothing without `LUCILLE_CHILD_LOG`, the prefixed stderr handler, a real `lucille` command logging when asked), `test_wrappers.py` (the `[wrappers.NAME]` tables: defaults, stated positions, fixed values, each error naming the file and table, `ssa_arguments` skipping the other arguments), `test_config.py` (including the `lucille.config` shim; `dump_toml` on
non-ASCII keys and `None` values, #75; `migrate_command` runs
through the controller in `tests/cli/test_controller.py`), `test_legacy_yaml.py`
(the `cobol.yml` subset reader of `lu config migrate`: supported shapes,
every rejected construct with its line, truncated/unterminated flow
collections, escapes and comment stripping),
`test_output.py`
(render, emit, SARIF), `test_interrupt.py` (Ctrl+C returning 130 with one line, `Stopped` returning 128 + the signal, a closed stderr, an ignored SIGHUP kept, nothing installed off the main thread, `deferred()` acting on a signal only as its block ends and holding nothing off the main thread, and a real child stopped by SIGTERM / SIGHUP / SIGINT running its `finally`; the child puts Python's Ctrl+C handler back, since a pytest-xdist worker ignores SIGINT and its children would inherit that), `test_atomic_write.py` (the content replaced with no temporary left, a name at the file system's limit, extended attributes kept, a folder sync error raised and an unsupported one not, `Path.write_text`'s newlines, a failed rename keeping the old file, the mode kept and the umask's for a new file, a link followed, a file the writer may not write refused as before, owner and group kept, a POSIX ACL kept, an owner change refused falling back to an in-place write, attributes changed during the copy copied again), `test_isolated.py` (the worker pool, #58: a worker leaving Ctrl+C to its parent and keeping a parent's own SIGTERM handler, task order without a timeout, a dead worker costing one item, an exception per item, a start-up death raised, a replacement dying at start-up costing no item and replacements that keep dying ending the run, closing early stopping the workers, `on_start` naming each task as it is handed out; timeouts and the worker loop in `tests/cobol/unit/test_file_limits.py`), `test_hook_budget.py` (the hook time budget: the environment override, the countdown, a finished hook left alone, an exhausted one printing its message, running every cleanup and ending with status 0, the timer firing on its own), `test_workdir.py` (the checkout's `.lucille/`: looking creates nothing; an old root database and its `-wal` moved in once, with the `.gitignore`; a new database winning over an old one; an old link left alone; a failed move reading the old file, nothing moved into a linked `.lucille` nor under `LUCILLE_READ_ONLY=1`, no write through a dangling `.gitignore` link, and a database move failing after its WAL moved putting the WAL back, and one that cannot be put back raising, and every later lookup raising while it stays stranded; an old floorplan map moved only when its `.gitignore` carries the floorplan mark; an existing `.gitignore` kept; the old-output note), `test_state.py` (the cache use line and the warning from four fifths of the limit; #66: the root per platform, entries grouped by stem, LRU eviction keeping the cache in use, recent entries, `*.tmp` and never toolchains, clear emptying directories in place, a once-only migration that never overwrites or nests, `lu cache` text / JSON / usage errors; the facts store's side in `tests/workspace/agent/test_mcp_facts.py::TestIssue66StateLayout`), `tests/test_frontend_contract.py` (#69, at the tests root since it reads every language: each language's result satisfies `ParseOutcome`, cobol / pl1 results and batch rows subclass the shared ones, the shared `ParseError` base catches asm's too, asm's error keeps its text, one statistics and options class, a subclass counter in `to_dict` / `reset`, a finished `copy()`, the removed memory fields refused and a non-positive error cap refused, asm's `line_number` `None` when unknown and settable, asm's `to_dict` without `memory_peak_mb`), `test_lazy.py` (`lazy_exports`: relative, absolute and `module:attribute` targets, caching on and off, a deprecated name warning at the reader on every read, submodules, `dir()`; every converted module's names resolving and the source reader in `tests/tools/test_lazy_exports_reader.py`), `test_profiling.py` (the
profiling API, tested here once for all languages), `test_build_fingerprint.py` (an edit changes the
content and stat fingerprints, data files count but bytecode and `_build_info.py` do not, a
baked `_build_info.py` wins, #61; the facts-cache check is in `tests/cobol/unit/test_facts_cache.py`), `test_cli_flags.py` (incl. `git_revision`, #25; `--no-clobber` in either order, a missing FILE allowed, the default still overwriting, `add_output_file` alone, #53; through `lucille` for cobol, jcl, pl1 and asm commands in `tests/cli/test_e2e_commands.py::test_no_clobber_keeps_an_existing_output`)
(every builder, its defaults and errors, the deprecated aliases, and a removed alias's usage error naming its replacement) and
`test_closed_stdout.py` (a closed reader at the final flush exits 141 on
every OS; a closed pipe at argparse's help write exits 141, another write error is still swallowed, a plain exit 0 is not probed, #29; an error inside the command exits 141 only when the stdout probe
says the reader is gone; the probe on real pipes, answering gone, alive or
unknown; unknown (no `ctypes`, a non-pipe on Windows) never swallows the
error; importing the module does not import `ctypes`, checked in a fresh
interpreter; a missing stdout; the Windows `EINVAL` is simulated by patching
`sys.platform` and the probe; the Windows probe itself runs on every OS
against a faked `ntdll` query and `msvcrt`, reading the pipe state field).
`tests/cli/test_closed_stdout_e2e.py` runs the guarded entry points
(`python -m lucille`, `-m lucille.jcl`, `-m lucille.mock`) against a real closed
pipe (141, empty stderr), writes far more than any buffer (`print` and raw
`os.write`) into a real closed pipe so the error comes from inside the command
and the recorded probe answer is "gone", and runs a live pipe with an
unrelated pipe error (shown).

Edge cases pinned there: SARIF with a symlinked base on either side, a
relative URI with a space, `#` and `%` (percent-encoded, #76), an
unknown severity or notification level (raises), a filesystem-root base,
file-level locations only with `file_locations=True`, and `SarifRule`
descriptions next to plain strings;
`Severity.parse` on str-valued Enum members; `fail_on="NEVER"`; a file named
two ways in `iter_sources`; a reused `ProfilerContext`; `test_db.py`
(PostgreSQL URL detection and password redaction, `LUCILLE_DB_URL` / `[scan] db` Also query-parameter and host-list redaction, `split_db_password`, `open_postgres` scrubbing a malformed password from the driver error and setting `lock_timeout`, and `read_snapshot`.
resolution, `DbRow`, SQL/DDL translation, `PostgresConnection` / `PostgresCursor`
error wrapping and metadata helpers); and the 2026-12-10
bug-hunt regression suite in `test_bug_hunt_1210_core.py`.

```bash
# From packages/lucille. --no-cov: one package alone fails the global floor
pytest tests/core --no-cov
pytest -n auto && python tools/coverage_floors.py
```

The floor for `lucille.core` in `[tool.lucille.coverage-floors]` is 90%. McCabe
complexity 12 applies to core through `tools/complexity_ratchet.py`; core has
no entry in `complexity-baseline.txt`, so any function over 12 fails. Every
`except Exception` in `src/lucille` must leave a trace (a log, at least debug, a
warning, a caveat, or a re-raise): `tools/silent_except_ratchet.py` fails on a
silent one beyond `silent-except-baseline.txt` (tests in
`tests/tools/test_silent_except_ratchet.py`).

2026-12-14: `tests/core/test_db.py` expects `[scan] db` relative to lucille.toml's folder and INTEGER translated to BIGINT for PostgreSQL.

Preprocessor dependency tests in `test_preprocessors.py` cover config-relative
dependency paths, content edits that move metadata, deletion, declaration
changes, invalid cache-safety declarations, and non-regular dependencies
(including a FIFO without blocking). A same-size edit under identical
metadata is not re-stamped within a process (the stamp cache is keyed by
metadata); the next process catches it, and a forced rebuild fixes any
stamp stored meanwhile. The `examples/` application has one root `lucille.toml`; its `scan-speed/generate.py` adds the enterprise-scale corpus: 1,200 jobs, 800 PROCs, 50 HLASM members, 240 BMS/MFS definitions, 16 REXX execs, 2,300 copybooks, and 1,000 COBOL programs using those copybooks. `preprocess/fileaid_sysin.py` uses the declared `preprocess/data/$MEPPROD.data` File-AID card. `test_fileaid.py` also
checks that a fixed card takes precedence over a nearer nested card while the
default hook keeps its nearest-card behavior. `tests/scan/test_issue_197.py`
checks that incremental scans re-extract and report stale when a declared
dependency is a FIFO.
2026-12-19: `tests/core/test_failure_modes.py` covers failure-mode and fault-injection tests for `lucille.core` (`config`, `discovery`, `source_io`, `output`, `atomic_write`, `preprocessors`) and public parser entry points (`cobol`, `jcl`, `pl1`, `asm`, `defs`), including symlink-loop guards in `config._walk`.

2026-12-22: `tests/core/test_ai.py` covers `lucille.core.ai` (`[ai]` / `[tool.lucille.ai]` config loading/validation, rejection of executable paths in repo TOML, safe `model` validation, `MAX_TIMEOUT` / `MAX_MAX_TURNS` upper bounds across TOML/env/CLI, CLI > env > config precedence, `find_cli` / `pick_engine` / `resolve_cli` / `prompt_budget`, case-insensitive `cli_env` scrubbing, `secret_paths`, JSON extraction, protocol-envelope guards, zero-exit plain non-JSON classification, non-whitespace control-char stripping, `OSError`/`ValueError` handling, error classification, and `run_structured` against stand-in Claude Code and GitHub Copilot CLIs).

2026-12-25: `tests/core/test_caveats.py` covers `lucille.core.caveats` (multiline `re.DOTALL` tagged caveat parsing and whitespace-only `effect` normalization to `None`); `tests/core/test_preprocessors.py` additionally pins runner abort/fork safety, load-timeout threshold retry on larger/disabled timeouts, and `LUCILLE_PREPROCESS_TIMEOUT=0.0` disabling timeouts.
