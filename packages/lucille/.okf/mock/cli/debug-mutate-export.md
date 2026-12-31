---
type: Module
title: CLI debug, mutate, and export
description: Reference for lu mock debug (DAP server over GDB/MI), lu mock mutate (mutation operators, equivalence, zero-baseline hints, parallel workers, coverage gate), and lu mock export (z/OS fixed-format wrapping and provenance).
tags: [cli, debug, dap, mutate, export, mainframe]
timestamp: 2026-12-19T00:00:00Z
---

# CLI `debug`, `mutate`, and `export`

Three specialized subcommands sharing `engine/checks.py` and `engine/build.py`
(`build_instrumented`), each refusing `USE REAL CALL` load-module suites
(`REAL_CALL_UNSUPPORTED`): interactive DAP debugging, mutation testing, and z/OS
fixed-format export. See [../cli.md](../cli.md) for the routing table.

## Contents

- [`debug` (DAP over stdio)](#debug-dap-over-stdio)
- [`mutate` (mutation testing)](#mutate-mutation-testing)
- [`improve` (AI mutation-killing test synthesis)](#improve-ai-mutation-killing-test-synthesis)
- [`export` (z/OS fixed-format build)](#export-zos-fixed-format-build)

## `debug` (DAP over stdio)

```
lu mock debug [program] --cut PATH --case NAME --dap-stdio [--copybook-path DIR ...]
```

`cli/commands/debug.py` (hidden `TOOL_COMMANDS`) starts a long-running Debug Adapter Protocol
server for a single test case. Both `--dap-stdio` (no interactive terminal mode; omitting it
points at the VS Code extension) and exactly one `--case` (one binary, one execution stream)
are required.

Runs static checks (`_print_debug_checks`) + `build_instrumented` (`trace=False`), compiles
with `compile_source(debug=True)` (`-g`) inside `_launch_debug_session`, and hands it to
`DapAdapter`. The sandbox lives for the full session and is torn down when `adapter.run()`
returns. Tested against captured MI transcripts and live containers in
`tests/mock/integration/test_debug.py`.

### Modules (`src/lucille/mock/debug/`)

- **`gdb_session.py`:** manages the long-lived `docker exec -i gdb --interpreter=mi2`
  process (launched with `encoding="utf-8", errors="replace"` so non-UTF-8 debuggee bytes
  never crash the session). Parses MI records (treating untagged lines as debuggee stdout),
  manages breakpoints, `resolve_address` (temporary breakpoint insert/delete), and stepping.
  - **Step coalescing:** `step` coalesces GnuCOBOL's marker/body `#line` pairs and requires
    landing back in the instrumented `.cbl` *and* on an `is_visible_line` (having an original
    source counterpart) so stepping skips splicer-inserted mock/driver lines instead of
    appearing frozen.
  - **Read timeout & escapes:** `send`/`_read_until_stopped` bounds `readline()` to 30s via a
    one-shot daemon thread (portable to Windows pipes), raising `GdbSessionClosedError` on
    expiry so infinite loops never wedge the adapter. `decode_c_escape` decodes both named
    escapes and octal `\NNN` byte escapes.
- **`line_map.py`:** bidirectional original <-> instrumented line mapping built on
  `report/coverage.py`'s `build_original_line_map`.
- **`variable_map.py`:** maps COBOL names to gdb expressions from cobc's `<name>.c.l.h`
  comment table (not gdb symbols) and decodes live values using `cob_field_attr`
  (type/digits/scale/flags), with case-insensitive fallback for `evaluate` (Watch/hover/Console):
  - `COMP-3` (packed decimal): accounts for leading pad nibble on even-digit items (`S9(4)`).
  - Signed `DISPLAY`: decodes overpunched (`-123` = `12s`) and `SIGN ... SEPARATE`.
  - `COMP` vs `COMP-5`: distinguishes big-endian vs host little-endian via `COB_FLAG_BINARY_SWAP`.
  - `COMP-1`/`COMP-2` (`0x13`/`0x14`, including `b_NN`-only via `BufferLayout` /
    `_usage_buffer_layout` inside `_item_layout`): host-order IEEE 754 (shortest
    round-tripping precision for single float).
  - Numeric-edited (`0x24`): storage text as-is.
  - Decimal scaling (`_place_point`): honors `P` scaling (negative scale multiplies, scale
    larger than digits left-pads).
  - Unrecognized type codes render `<unsupported type 0xNN>` rather than raw `cob_field` structs.
  - `EXTERNAL` `b_NN` pointers strip gdb's `0x...` prefix to show text; items materialized
    only as `b_NN` buffers are read via `BufferLayout`.
  - Declared items omitted from `.c.l.h` (`declared_data_names`/`unavailable_names`) appear
    after readable items as `<unavailable: not materialized by cobc>`; unreadable or NULL
    `.data` items (e.g. unbound `LOCAL-STORAGE`) render `UNREADABLE_VALUE`
    (`<unavailable: storage not bound at this point>`) without failing the response.
- **`call_stack.py`:** synthesizes the COBOL paragraph/section call stack from GnuCOBOL's
  `frame_stack[1..depth]` (`frame_stack[0]` is a sentinel; `PERFORM` is a computed goto, not
  a C call). `ParagraphIndex.build(ast, to_original)` maps expanded AST lines back to
  original `.cbl` coordinates (avoiding copybook line shifts). `synthesize_stack` skips
  individual frames on `GdbCommandError` rather than failing the whole `stackTrace`.
- **`adapter.py`:** `Content-Length`-framed DAP JSON (`initialize`, `launch`, `setBreakpoints`,
  `configurationDone`, `threads`, `stackTrace`, `scopes`, `variables`, `evaluate`,
  `continue`, `next`, `stepIn`, `stepOut`, `disconnect`).
  - `evaluate` resolves plain COBOL identifiers in `variable_table` (expressions fail cleanly).
  - `_handle_launch` closes any prior `self._session` and resets `_breakpoint_numbers`.
  - Malformed `Content-Length` raises `DapFramingError`, caught by `run()` for clean shutdown.
  - `setBreakpoints` matches `DebugSession.original_file` via `_is_same_source` (copybooks or
    other files return `verified: false` without inserting gdb breakpoints) and remaps each
    verified breakpoint's `line` to what gdb actually bound (`_bound_original_line`, keeping
    the requested line only if gdb bound into splicer-inserted code).
- **Known limits:** `LOCAL-STORAGE` (`cob_local_ptr`), group items, `OCCURS` tables,
  `REDEFINES` in `variable_map.py`, and deeper `PERFORM THRU`/`GO TO` stacks are not yet
  fully verified.

## `mutate` (mutation testing)

```
lu mock mutate [program] [--cut PATH] [--copybook-path DIR ...] [--list]
  [--timeout S] [-j/--jobs N] [--no-coverage-gate] [--json-report PATH] [--fail-under PCT]
```

`cli/commands/mutate.py` orchestrates `src/lucille/mock/mutation/` (via `_cmd_mutate_list`,
`_print_mutant_progress`, and `_mutation_exit_code`). `--list` prints generated mutants and
exits (pure `mutation.operators`, no Docker).

### Operators and column discipline (`mutation/operators.py`)

- All verb, scope, condition, deletable-verb, and arithmetic patterns (`_ADD_TO`,
  `_SUBTRACT_FROM`, `_MULTIPLY_BY`, `_DIVIDE_INTO`, `_MOVE_INT`) match on COBOL word
  boundaries via `_cobol_word()` (treating `-` as part of an identifier so `WS-READ-COUNT`
  or `GRP-FOR-ADD-CORR-R` is never matched), and `_ARITH_MID` disallows sentence-ending
  periods (`\.(?!\d)`) so arithmetic swaps never cross statement boundaries while still
  matching decimal literals (`1.5`). `generate_mutants` delegates inline-comment
  stripping, `EXEC` block tracking, and per-line site generation to
  `_code_without_inline_comment`, `_advance_exec_block`, and `_mutants_for_line`.
- Every rewrite runs through `_rewrite_code`, editing strictly inside columns 1-72 and
  re-pinning columns 73-80; growing swaps reclaim interior non-literal spaces (never indent,
  which controls Area A vs Area B) and drop mutants that cannot fit.
- `DIVIDE..INTO -> MULTIPLY..BY` skips statements with a `REMAINDER` phrase (`_statement_tail`).
  Arithmetic swaps rewrite a matching same-line `END-<verb>` terminator (`_scope_terminator`)
  and skip sites whose `END-<verb>` is on a later line.
- `stmt-delete` inspects columns 8-72 (preserving 1-7), skips continuation lines (`-`),
  resets `PROCEDURE DIVISION` state at `END PROGRAM`, and requires the statement to finish
  on its own line (a trailing `NAME.` counts as a paragraph header only in Area A, columns
  8-11, not Area B).
- `boundary-literal` (`_REL_INT`) skips both period-decimal (`.\d`) and comma-decimal
  (`,\d`, under `DECIMAL-POINT IS COMMA`) literals as well as hyphenated data names.
- Boundary statements, terminator-plan targets, and all lines inside multi-line
  `EXEC ... END-EXEC` blocks are excluded from mutation.

### Execution, classification, and fault isolation (`mutation/runner.py`, `mutation/report.py`)

- **Baseline run:** `run_mutation` delegates baseline execution, validation, and pre-build
  classification to `_run_baseline`, `_validate_baseline`, and `_preclassify_mutants`.
  Refuses `REAL_CALL_UNSUPPORTED` directly (never wrapping it in "fix the suite first").
  Aborts (exit `1`) on an empty baseline, zero passing cases, any crashing case, or a
  toolchain error. A baseline whose failing cases only failed `EXPECT`/`VERIFY` scores
  mutants against its passing cases (`SuiteRun.failing_cases`, `_classify_without`,
  `MutationOutcome.excluded_cases` / JSON `excludedCases`).
- **Per-mutant statuses (`_classify_execution`):**
  - `killed` — a passing baseline case fails, crashes, produces duplicate starts / orphan
    `CASE FAIL` / zero cases run, or cuts the run short of baseline cases.
  - `timeout` — exceeded `--timeout` (default 15s, minimum 1s); counts as a kill.
  - `survived` — all baseline passing cases still pass.
  - `stillborn` — excluded from score; carries `stillborn_reason` directly from `SuiteRun.phase`
    (`checks` vs `compile`; compile detail uses cobc's first `error:` line via
    `_compile_error_detail`).
  - `equivalent` — excluded from score, `ran=False` (static or declared; see below).
  - `error` — toolchain/worker failure; excluded from score, marks `complete: false`, and
    forces exit `1` regardless of `--fail-under`.
- **Toolchain-fault isolation:** `_run_suite_once` records `docker_toolchain.container_identity()`
  before compile and classifies Docker CLI errors (`docker_failure_line`), missing/stopped
  containers (`toolchain_failure`), changed container identity (another worker restarted it),
  or pre-deadline exit `137` (`SIGKILL_EXIT_CODE`, OOM in `--memory 1g` container; post-deadline
  137 is `timeout`) as `error`. `_run_one_mutant` restarts the toolchain and retries once
  before recording `error`.
- **Parallelism & coverage gate:**
  - `-j/--jobs N` (default 1, >= 1) runs worker processes via `lucille.core.isolated.map_isolated`,
    returning results in submission order (byte-identical output to serial). Worker OOM deaths
    cost only their mutant (`error` with `report.WORKER_DIED_ADVICE`). Default is `1` due to
    the shared container's 1 GB memory cap.
  - Coverage gate (on by default; `--no-coverage-gate` disables): compiles baseline with
    `--coverage`, maps gcov via `map_coverage_to_original`, and marks mutants on provably
    unexecuted lines `survived` (`ran: false`, `totals.not_compiled`, printed `uncovered`)
    without building them. Missing remap lines are always built; a baseline compile failure
    or timeout is re-run plain before trusting.
- **Scoring & notes:** `--fail-under PCT` compares exact fractions (`MutationOutcome.score_below`).
  `mutation/report.py::format_console` delegates console rendering to
  `_format_survivors_section`, `_format_stillborn_section`, `_format_non_scored_sections`,
  and `_format_summary_section`. All deduplicated `StaticCheckResult.notes` (e.g. waived
  paragraph-scoped warnings) print as `lu mock mutate: <note>`.

### Equivalence and zero-baseline hints

- **Static equivalence (`mutation/equivalence.py::equivalence_reason`):** proves two
  single-line complete-statement shapes equivalent before building (never crossing sentence
  periods that may close an `IF`):
  1. `stmt-delete` of `MOVE` / `SET <88> TO TRUE` / `INITIALIZE` whose targets (or enclosing
     group) are immediately overwritten by a literal `MOVE` or `SET <88> TO TRUE` (refused
     conservatively via `_has_odo` whenever any overwritten item contains an `OCCURS DEPENDING
     ON` table, since the group `MOVE` reads the ODO counter to compute its length).
  2. `arith-verb-swap` (`ADD`/`SUBTRACT n`) on an unsigned, non-edited zoned or packed
     field (not binary `COMP`, which wraps `0 - 5` to `65531`) zeroed by the immediately
     preceding line (`MOVE ZERO/0 TO f` or `INITIALIZE f`).
- **Declared equivalents (`mutation/declared.py`):** reads `<cut stem>.equivalent.json`
  beside the `.cut` (committed with the suite, hashed into `report/artifacts.fingerprint`).
  Entries match by `operator` + normalized columns-8-72 `original` text and/or `line`,
  optional `mutated`, and mandatory `reason` (invalid/unmatched entries become `notes`).
- **Zero-baseline hints (`mutation/zero_baseline.py::zero_baseline_hint`):** attaches
  `MutantResult.hint` to built `ADD..TO`/`SUBTRACT..FROM` survivors (skipping `GIVING`) where
  every receiver is an unsigned, non-edited, non-`OCCURS`, non-binary WS/LS item reset to
  zero, never written by any test case (`_seeded_names` / `_mock_seeded_names`), observed by
  an `EXPECT` or xref read (excluding its own update and `DISPLAY`), and not executed in a
  loop (`analysis/loops.py`, mapped through `source_location_map`). Console prints `!` hints
  plus a skeleton `equivalent.json` snippet (`report._declaration_snippet`) with empty
  `reason`s; `lu mock report` classifies them as `untestable-mutant`.

## `improve` (AI mutation-killing test synthesis)

```
lu mock improve [SUITE] [--program FILE] [--cut FILE] [-I/--copybook-path DIR ...]
  [--toolchain auto|docker|native] [--signs native|mainframe] [--timeout S] [-j/--jobs N]
  [--no-coverage-gate] [--max-mutants N] [--max-cases N] [--max-rounds N] [--batch-size N]
  [--operators LIST] [--paragraphs LIST] [--out FILE] [--dry-run] [--format text|json]
  [--engine auto|claude|copilot] [--model MODEL] [--claude PATH] [--copilot PATH] [--ai-timeout S]
```

`cli/commands/improve.py` (`register_improve`, `_cmd_improve`, lazy imports) orchestrates
`src/lucille/mock/mutation/improve.py` (`improve_suite`, `ImproveOptions`, `ImproveReport`,
`MutationJudge` / `DefaultMutationJudge`) and `src/lucille/mock/mutation/_improve_safety.py`.

- **Baseline refusal & short-circuit:** parses the existing `.cut` suite (`dsl.parser.parse_cut`),
  then runs mutation analysis via `mutation/runner.py::run_mutation` (passing optional
  `mainframe_signs` and `mutant_filter` for `--operators`, `--paragraphs`, `--max-mutants`;
  when `mutant_filter` eliminates all generated mutants, `runner.py` reports the filter count
  distinctly from zero mutable statements; `_procedure_scopes_by_line` tracks both enclosing
  `SECTION` and child paragraph names across fixed-format and free-format COBOL via
  `detect_fixed_format` while stripping inline `*>` comments so `--paragraphs <SECTION>`
  matches mutants inside child paragraphs, while `_paragraph_by_line` returns the innermost
  scope name).
  Refuses cleanly if the suite is malformed, has any failing baseline case (`excluded_cases`),
  or produced an incomplete mutation outcome (`errors > 0`). When 0 surviving mutants exist,
  exits `0` with zero AI CLI calls.
- **Read-only local AI synthesis (`lucille.core.ai`):** resolves `[ai]` config honoring
  `--no-config`, `--config`, `selected_config`, and `MAX_TIMEOUT` / `MAX_MAX_TURNS` upper
  bounds; packs surviving mutants into prompt batches using untruncated length estimates
  against `prompt_budget(engine)` (with Copilot argv overhead); runs `run_structured` with
  `allow_read=False` and `IMPROVE_SCHEMA` inside a fresh empty temporary working directory
  (preventing CLI auto-discovery of repo dotfiles); and caps proposals evaluated per batch to
  `max(batch_size * 2, 20)`. Multi-round synthesis tracks `len(state.remaining)` alongside
  kept/rejected counts so collateral-kill-only rounds still proceed to subsequent rounds.
- **Zero-trust allowlist verification loop (`_improve_safety.py`):** every LLM-proposed
  `TESTCASE` block must pass:
  1. Collateral-kill check: when earlier kept cases already kill the target mutant, records
     `collateral_killed` and skips redundant candidates.
  2. Prefix, immutability, hygiene, and strict allowlist AST safety gate: requires the first
     non-blank, non-comment line of `cut_block` to start with `TESTCASE "..."`; verifies
     `suite.test_cases[:-1]`, suite headers, profiles, and hooks are unchanged after parsing;
     rejects ASCII/C1 control chars, ANSI escapes, Unicode bidi overrides, `>>` compiler
     directives, `==` pseudo-text delimiters, and unterminated quotes (stripping control/bidi
     chars from display metadata); enforces a strict qualified identifier (including valid
     digit-prefixed COBOL data-names containing a letter, e.g. `100-AMOUNT`) + simple
     subscript/refmod allowlist on every target, data-name, column, capture, and `PERFORM`
     slot; restricts `MOVE`/`ROWS`/`TERMINAL` values to single safe literals (including
     comma-decimal literals such as `12,50` / `-0,05` for `DECIMAL-POINT IS COMMA`),
     figuratives, or names and `EXPECT` values to safe single values or safe comparison tails;
     allowlists safe data-setup statements in `MOCK` bodies (`MOVE` with quote-aware `TO`
     splitting, `SET <ident> TO TRUE|FALSE`, `ADD`/`SUBTRACT`/`MULTIPLY`/`DIVIDE`/`COMPUTE`,
     `INITIALIZE`, `IF`/`ELSE`/`END-IF`, `EVALUATE`/`WHEN` with quote-aware `ALSO`/`THRU`/
     `THROUGH` splitting/`END-EVALUATE`, `CONTINUE`) with strict operand/operator alternation
     in `COMPUTE`/`IF`/`WHEN` expressions, balanced `IF`/`EVALUATE` block nesting, rejection
     of `END-*` scope terminators and `EXHIBIT`/`INITIATE`/`GENERATE`/`TERMINATE`/`RAISE`/
     `COMMIT`/`READY`/`TRACE`/`ON SIZE ERROR`, and forbids writes to `UT-*` harness fields
     other than `UT-MOCK-STATUS` (plus `UT-CAP-*` for `CAPTURE`).
  3. Unmutated baseline run (`_run_suite_once` on the cumulative suite in an isolated temp dir,
     passing `cut_origin` so relative `FROM CSV` / `USE PROFILE` still resolve) — must pass.
  4. Independent target mutant kill check (`_run_one_mutant` against original baseline + this
     candidate alone) — kept only when `status` is `killed` or `timeout`.
- **Atomic & symlink-safe output:** `_check_not_source_path` runs up front and before atomic
  write, refusing `--out` targeting the COBOL SUT (directly, via symlinks, or hard links)
  with exit `2` (`USAGE`). `--dry-run` previews verified cases without writing;
  otherwise `_check_safe_write_path` runs fail-fast up front and before atomic write, walking
  every raw uncollapsed segment (`_walk_uncollapsed` from `Path(target.anchor)` for absolute
  paths and `Path.cwd().resolve()` for relative paths, blocking both `link/../escaped.cut`
  and unrelated absolute `--out` intermediate symlinks while exempting only non-leaf OS
  root/temp ancestor symlinks via `_os_ancestor_symlinks`), verifying resolved anchor
  containment, and writing via `lucille.core.atomic_write.write_text` preserving CRLF/LF
  endings. `--format json` / `--json` guarantees a single JSON object with a `"code"` key on
  every error path, and `ConfigError` / missing `--config` on `improve` consistently exits `2`
  (`USAGE`) with stderr in text mode.

## `export` (z/OS fixed-format build)

```
lu mock export [program] [--cut PATH] [-o/--output PATH] [--copybook-path DIR ...]
  [--case NAME ...] [--tag TAG ...]
```

`cli/commands/export.py` (printing check diagnostics via `_print_export_checks`) ->
`src/lucille/mock/engine/mainframe_export.py` (Docker-free).
Default output is `<program-stem>.mainframe.cbl` beside the input `.cbl`.

- Runs `run_static_checks(..., model_rebinds=False)`: folded `LINKAGE` rebinds keep the
  IBM-legal `UT-ADDR-SINK` redirect instead of GnuCOBOL/Micro Focus `BASED` + `SET ADDRESS OF`,
  listing affected items in `StaticCheckResult.unmodelled_rebinds`, warning on console, and
  noting them in the provenance header.
- Preserves `PROCESS`/`CBL` cards, restores fixed-format 7-space Area A indentation *before*
  splicing (`splice_program(..., column_offset=SEQUENCE_AREA_WIDTH)` so `lift_clause_bodies`
  finds AST offsets accurately), and inserts the provenance/disclaimer header directly before
  `IDENTIFICATION DIVISION` / `ID DIVISION` (or after leading `CBL`/`PROCESS` cards, which
  IBM requires before comments). Passes `has_fd_records` to `build_provenance_header` so
  programs with `FILE SECTION` records note the unopened-FD reset caveat.
- **Column fitting (`fit_within_columns`):** measures widths in **UTF-8 bytes** (`_width()`,
  splitting only between characters) to enforce column 72. Full-line `*>` comments are exempt.
  Four passes in order (earlier pass declines are re-examined by later passes):
  1. `wrap_long_display_lines` (via `_wrap_single_display_line` / `_peel_display_tail`) —
     splits generated `DISPLAY`s into `WITH NO ADVANCING` chunks.
  2. `wrap_long_literal_lines` — splits single-literal lines with column-7 `-` continuations
     re-opened at column 12, padding every continued line to **exact column 72** before the
     opening delimiter (trailing blanks to column 72 are part of an open literal under fixed
     format; verified in `tests/mock/integration/test_export_literal_continuation.py`).
  3. `_break_at_whitespace` — wraps literal-free lines at spaces with remainders at Area B
     (column 12).
  4. `_fit_single_literal_with_breaks` — rescues single-literal lines whose prefix and/or
     suffix tokens (e.g. `TO <long qualified target>`) exceed column 72 by continuing the
     literal and breaking the surrounding tokens onto Area B lines.
- Any line no pass can fit (a word > 61 bytes, multiple literals on one line, or a long
  `CBL`/`PROCESS` card) refuses with `COLUMN_OVERFLOW` and writes nothing, attributing the
  line factually via `SourceAttribution` (built from `insert_driver_with_origins` indices plus
  exact `.cut`/`.cbl` matches, identifying lucille-mock-generated lines honestly).
