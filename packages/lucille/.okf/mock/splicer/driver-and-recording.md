---
type: Module
title: Splicer Driver and Recording
description: Test driver scaffold generation, EXPECT/VERIFY codegen, ordering VERIFYs and probes, BEFORE-ALL state snapshots, real programs in one binary, and recording/behaviour instrumentation.
tags: [splicer, driver, snapshot, real-programs, behaviour, recording]
timestamp: 2026-12-19T00:00:00Z
---

# Splicer Driver and Recording

Test harness generation, state snapshotting, multi-program linking, and recording instrumentation in `src/lucille/mock/splicer/`: `driver.py`, `snapshot.py`, `real_programs.py`, and `behaviour.py`.

## Contents

- [Driver scaffold](#driver-scaffold)
- [EXPECT, VERIFY, ordering, and probes](#expect-verify-ordering-and-probes)
- [Long literals and DISPLAY escaping](#long-literals-and-display-escaping)
- [BEFORE-ALL state snapshot](#before-all-state-snapshot)
- [Real programs in one binary](#real-programs-in-one-binary)
- [Recording and behaviour instrumentation](#recording-and-behaviour-instrumentation)
- [See also](#see-also)

## Driver scaffold

`splicer/driver.py`'s `build_driver` (delegating to `_driver_working_storage`, `_suite_main_paragraph`, `_reset_and_snapshot_paragraphs`, and `_build_testcase_paragraph`) returns a `DriverArtifact` (WORKING-STORAGE declarations + PROCEDURE DIVISION paragraphs) prepended before the program's own paragraphs so the program's original first paragraph never executes automatically.

- **Suite entry (`UT-TESTSUITE-<name>`)**: named via `suite_paragraph_name` (capped at 30 chars for IBM Enterprise COBOL), runs `BEFORE-ALL` setup/save once if present, performs `UT-TESTCASE-001`, `002`, ... in order, displays `__LUCILLE__ SUMMARY`, sets `MOVE 0 TO RETURN-CODE`, and executes `STOP RUN` (pass/fail travels in markers, not process exit code).
- **Per-case lifecycle (`UT-TESTCASE-NNN`)**: `_build_testcase_paragraph` delegates setup, checks, and recording markers to `_testcase_setup_lines`, `_expectation_check_lines`, `_verification_check_lines`, and `_record_target_lines`:
  1. Performs `UT-RESET-WORKING-STORAGE` (when `reset_lines` non-empty) and `UT-RESTORE-STATE` (when `BEFORE-ALL` snapshot exists).
  2. Sets `MOVE 0 TO RETURN-CODE`, `MOVE "N" TO UT-EARLY-EXIT`, and `MOVE "<NNN>" TO UT-CURRENT-CASE`.
  3. Initializes case tallies (0, or saved `-START` count from `BEFORE-ALL`), `-BASE` baselines, and ordering counters (`_order_start_lines`).
  4. Displays `CASE <id> START`, runs `BEFORE-EACH` steps (re-taking tally/probe/order baselines after a `BEFORE-EACH` `PERFORM`) and case `setup_moves`.
  5. Runs the target (`PERFORM <target> [THRU <thru|UT-PROGRAM-END>]`, with `_with_program_end` / `_range_end` redirecting both bare and section-qualified `PERFORM X OF|IN SEC THRU <program_end>` ranges to `UT-PROGRAM-END`, or `CALL "LUCILLE-RUN-CASE"` when `call_frame=True`; in CICS session wire mode, first performs `UT-CICS-TASK-START`).
  6. Evaluates `EXPECT` and `VERIFY` checks, emits any `record_targets` (`RECORD`), `count_targets` (`COUNT`), returned-linkage behaviour dumps, and optional `RC <id>: <RETURN-CODE>` (`emit_return_code=True`), then displays `CASE <id> END`.
- **Protocol framing (`token`)**: `build_driver(..., token: str | None = None)` prepends `__LUCILLE__[<token>] ` via `marker_prefix` and stores `token` on `DriverArtifact.token` so `insertion.py`'s `UT-END-OF-PROGRAM` trap uses the identical prefix.
- **Extra WORKING-STORAGE plumbing**: `extra_working_storage_lines` carries declarations synthesized outside `driver.py` (`cics_eib`, `UT-ADDR-SINK`, `UT-LKB-nnn`, `UT-CAP-*`, `UT-IDX-SAVE-*`, `UT-BROKER-*`, `UT-CICS-*`), merged in `engine/checks.py` so `run`, `debug`, `export`, and `mutate` stay in step. `driver._reset_index_ws` declares `01 UT-RST-IDX PIC 9(9) VALUE 0.` whenever `reset.needs_reset_index` is true.

## EXPECT, VERIFY, ordering, and probes

- **`EXPECT` conditions**: delegates operator negation directly to `model.EXPECT_FAIL_CONDITIONS` (so `>=`/`<=` negate to plain COBOL-85 `<`/`>`). When an `EXPECT` compares a numeric-edited field (`numeric_edited`) with unquoted numeric literal(s), it de-edits via `COMPUTE UT-DEEDIT-VALUE = FUNCTION NUMVAL-C(<name>)` (`_DEEDIT_FIELD` `PIC S9(18)V9(13)`) so `DB`, `CR`, currency, `*`, commas, signs, and `DECIMAL-POINT IS COMMA` all preserve exact sign and magnitude under GnuCOBOL 3.2. When the expected value has an unquoted `AND`/`OR` tail (an abbreviated combined condition such as `TO BE GREATER THAN 0 AND < 10` or `TO BE 7 OR 8`), positive operators emit `IF NOT (<name> <op> <value>)` and negated operators (`NOT =`, `NOT >`, ...) emit `IF (<name> <positive-op> <value>)` because COBOL distributes `NOT` across abbreviated relations.
- **`VERIFY` count conditions**: delegates to `model.verify_fail_condition` (`ONCE` → `NOT = 1`, `NEVER` → `NOT = 0`, `AT LEAST ONCE` → `< 1`, `N TIMES` → `NOT = N`). A `VERIFY` referencing an undeclared mock key raises `ValueError` defensively (gated earlier as `VERIFY_WITHOUT_MOCK`).
- **FAIL output formatting**: `EXPECT` failures display `expected <name> <operator> <value>, got ` followed by the raw data item (native `PIC` formatting). `VERIFY` failures move the count through shared `UT-TALLY-EDITED` (`PIC Z(8)9`, declared only when verifications or `count_targets` exist) and `FUNCTION TRIM` so it prints as `3`, not `000000003`.
- **Ordering `VERIFY`s**: `TallyRegistry` adds `-FIRST`/`-LAST` fields and `UT-CALL-ORDER` (`naming.ORDER_SEQUENCE`) only for keys used in ordering `VERIFY`s. `_order_start_lines` zeroes them at case start and after `BEFORE-EACH` `PERFORM`s for both mocked keys and probed keys (`driver._case_order_keys`). `_order_check_lines` fails if either side is `0` or `NOT first(a) < first(b)` (`BEFORE`) / `NOT last(a) > last(b)` (`AFTER`), formatting positions through `UT-ORDER-EDITED-1`/`2`.
- **Paragraph & branch probes**: `TallyRegistry` registers `flow_probes.probe_keys` alongside mock keys. `_case_tally_start_lines` zeroes probe tallies at case start and `_probe_baseline_lines` re-takes baselines after `BEFORE-EACH` `PERFORM`s.

## Long literals and DISPLAY escaping

- **Quote escaping**: `_display_text` doubles embedded `"` in `suite.name`, `case.name`, and EXPECT/VERIFY text before embedding in `DISPLAY "..."`.
- **512-byte `cobc -free` line limit**:
  - Long `DISPLAY` markers (`TESTSUITE`, `CASE START`, `FAIL` lines) route through `_display_lines`, splitting text over `_LONG_LITERAL` (120 chars) into multiple quoted operands of `_LITERAL_CHUNK` (60 chars) so stdout is unchanged.
  - Long alphanumeric or hexadecimal literals (> 120 chars) in `EXPECT`, setup `MOVE`, hook steps (`_step_lines`), `ROWS`/`TERMINAL` moves (`build_rows_block`), and mock body `MOVE <lit> TO <target>` lines (`driver.split_long_move`) are split into `&`-concatenated 60-char pieces (`_literal_pieces`, keeping whole hex bytes and never splitting a doubled quote).
  - Any mock body line still exceeding 512 bytes at its 19-column splice indent is refused upfront as `MOCK_LINE_TOO_LONG` (`refusal.check_mock_body_line_length`).

## BEFORE-ALL state snapshot

When a `.cut` defines `BEFORE-ALL` steps, `splicer/snapshot.py`'s `plan_snapshot(program, linkage_items, ...)` saves the post-`BEFORE-ALL` state once (`UT-SAVE-STATE`) and restores it after reset on every case (`UT-RESTORE-STATE`). Coverage matches `reset.py` (top-level `WORKING-STORAGE`, `LOCAL-STORAGE`, each FD's longest record, neutralized `LINKAGE` items, transparent `01 FILLER` named children, and strictly wider top-level `REDEFINES` processed before their base item via `_wider_redefines_by_base`), plus post-parse synthesized groups (`DFHEIBLK`, `DLIDIB`, `SQLCA`) copied by byte size from `SYNTHESIZED_GROUP_BYTES`, `INDEXED BY` / `USAGE INDEX` items (`UT-SNAP-nnn USAGE INDEX` saved/restored by `SET`), and real-rebind `BASED` linkage addresses (`SET` ahead of data).

| Item | Snapshot field (`UT-SNAP-nnn`) | Copy mechanism |
|---|---|---|
| Group | `01 UT-SNAP-nnn.` + `05 FILLER PIC X(n)` (`n` = conservative upper bound from `_max_bytes`: `REDEFINES` summed, min 16 bytes per elementary, national × 4) | Group `MOVE` (exact byte copy) |
| Elementary with editing PIC (`XX/XX`, `ZZ9.99`, ...) | Same group wrapper as above | Group `MOVE` (avoids re-applying edit mask) |
| Other elementary / PIC-less numeric (`COMP-1`/`-2`, `BINARY-*`) | Same `PIC` + `USAGE` + `SIGN` | `MOVE` |
| `POINTER` family, `INDEX` | Same `USAGE` | `SET` |
| Group with ODO, unreadable `OCCURS`, irreproducible layout, or `01 FILLER` / ambiguous group holding an `OCCURS` table | — | Refused fail-closed (`UNSAVABLE_BEFORE_ALL_STATE`) |

## Real programs in one binary

`splicer/real_programs.py` links real callees (`USE REAL CALL`) into the same compiled binary:

- **`share_driver_state`**: converts `UT-CURRENT-CASE`, `UT-FAIL-COUNT`, `UT-EARLY-EXIT`, every tally, `UT-CALL-ORDER`, and every ordered key's `-FIRST`/`-LAST` into `EXTERNAL` items (turning `VALUE` clauses into `MOVE`s at the top of `UT-TESTSUITE-*`), and returns declarations for each real program plus a **local** `UT-MOCK-STATUS` (sharing it would let a callee's mock overwrite the caller's clause outcome mid-dispatch).
- **`instrument_real_program`**: splices each real program against the full suite and `TallyRegistry`.
- **`cancel_lines`**: emits `CANCEL "<prog>"` inside `UT-RESET-WORKING-STORAGE` so real callees start fresh per case.
- **Static & dynamic `USE REAL CALL`**: for static `CALL`, `build_site_dispatch(..., real_statement=...)` increments the tally and runs the original statement verbatim (skipping `MOVE "00" TO UT-MOCK-STATUS` so the `CALL`'s own `ON EXCEPTION` runs). For dynamic `CALL`, `real_dynamic_routes(site, suite)` and `_route_real_dynamic_calls` wrap the mock dispatch in `EVALUATE TRUE / WHEN (<cases>) AND FUNCTION UPPER-CASE(<ref>) = "X"` (using `called_program_reference` for subscripted/qualified targets like `WS-TAB ( WS-I )`) `/ WHEN OTHER <mock dispatch>`.

## Recording and behaviour instrumentation

### `record_targets` (`--record-expectations`)

`build_driver(..., record_targets: dict[int, list[str]] | None = None)` (built by `lucille.mock.dsl.stub_expectations.scan_stub_expectations`) emits one line per target after `EXPECT`/`VERIFY` checks and before `CASE <id> END`:

```cobol
DISPLAY "__LUCILLE__ RECORD 001 WS-NET-TOTAL: " WS-NET-TOTAL
```

Qualified level-88 targets resolve via `qualified_member` against `pictures.condition_names`. Unlike positional `--trace` `MOCK:` markers, `RECORD` carries an explicit `case_id` for `lucille.mock.report.record_rewrite`.

### `count_targets` (`--record-counts`)

`build_driver(..., count_targets=...)` (from `BuildOptions.count_targets`) emits `_count_record_lines` after `VERIFY` and `RECORD` lines:

```cobol
DISPLAY "__LUCILLE__ COUNT <id> <n>: " FUNCTION TRIM(UT-TALLY-EDITED)
```

reporting `<tally - baseline>` for each `(category, key)` at index `n` (declaring `UT-TALLY-EDITED` when needed).

### Behaviour instrumentation (`splicer/behaviour.py`, `--record-baseline` / `--baseline`)

With `behaviour=True` (`splice_program`, `build_site_dispatch`, `instrument_real_program`, `build_driver`), every mocked branch (not `USE REAL CALL`) emits `EVENT: <site.label> <directive.key>` (wrapped via `event_lines` into 80-char `DISPLAY` operands when over 120 chars) after the `FROM` copy and before the mock body, followed by one `DATA` dump per sent payload (`payload_names`: `CALL USING` args or `DATA: -` for non-data args, `WRITE`/`REWRITE`/`RELEASE` record, non-`INTO` SQL host variables with `GROUP.FIELD` → `FIELD OF GROUP`, and `EXEC CICS` `FROM`/`COMMAREA`). Each payload dumps via `MOVE LENGTH OF x TO UT-BT-LEN` + `CALL "UTHEXDMP" USING x UT-BT-LEN` (`hexdump_program()` is compiled as an extra free-form source; `UT-BT-LEN` from `LENGTH_DECLARATION` is local, never `EXTERNAL`). `build_driver` prints `RC <id>: <RETURN-CODE>` before `CASE END`.

- **Version 2 (`V2_EVENT_PREFIXES`)**: `cursor_host_variables(lines)` follows `OPEN <c>` with `EVENT: SQL CURSOR <c>` dumping the cursor's `DECLARE` host variables; `build_driver(returned=returned_items(ast))` dumps `EVENT: RETURNED LINKAGE` (default entry `USING` items + `DFHCOMMAREA` if declared) before `RC`.
- **Version 3 (`V3_EVENT_PREFIXES`)**: `cics_target_lines` follows an `EXEC CICS` event with `EVENT: CICS RIDFLD` (for non-literal `RIDFLD` data-names) and `CICS RESOURCE <option>` for `FILE`/`DATASET`/`PROGRAM`/`QUEUE`/`TRANSID`/`MAP`/`MAPSET` operands (quoted literals in the label, data-names dumped). Batch keyed `READ` `RECORD KEY` is not recorded.

## See also

- [pipeline.md](pipeline.md) — `insert_driver`, `TallyRegistry`, and `UT-END-OF-PROGRAM`
- [control-and-linkage.md](control-and-linkage.md) — `UT-RESET-WORKING-STORAGE` and `CALL "LUCILLE-RUN-CASE"`
- [report.md](../report.md) — `RECORD`, `COUNT`, and baseline comparison readers
- [runtime.md](../runtime.md) — compilation and stdout marker parsing
