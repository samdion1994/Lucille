---
type: Module
title: Real execution directives and .screens format
description: USE REAL CALL, USE REAL FILE / EXPECT FILE / SAVE FILE, USE REAL SQL, real-suite generators (module_suite.py, real_branches.py, real_file_suite.py), and the .screens terminal session DSL (screen_script.py) for CICS and IMS.
tags: [dsl, real-call, real-file, real-sql, screens, cics, ims]
timestamp: 2026-12-23T00:00:00Z
---

# Real execution directives and `.screens` format

Integration-level directives inside `.cut` files (`USE REAL CALL`, `USE REAL FILE`,
`USE REAL SQL`) plus the standalone `.screens` terminal-session format (`lu mock screens`)
and the DSL modules that rewrite starter suites into real-call or real-file suites.

## Contents

- [`USE REAL CALL` & load-module suites](#use-real-call--load-module-suites)
- [`USE REAL FILE`, `EXPECT FILE`, `SAVE FILE`](#use-real-file-expect-file-save-file)
- [`USE REAL SQL`](#use-real-sql)
- [`.screens` format (`dsl/screen_script.py`)](#screens-format-dslscreen_scriptpy)
- [See also](#see-also)

## `USE REAL CALL` & load-module suites

### `.cut` directive

```
USE REAL CALL "<PROGRAM>" FROM "<path relative to this .cut>"
```

- Valid wherever a `MOCK` is allowed (`TESTCASE`, `BEFORE-EACH`, `BEFORE-ALL`).
- Parsed by `_USE_REAL_RE` into an ordinary `MockCategory.CALL` `MockDirective` with
  `real_source` (path as written) and `real_line`; `MockDirective.is_real` identifies it
  and `describe()` renders `REAL CALL "<PROGRAM>"`.
- Inherits standard `BEFORE-*` precedence and duplicate-`MOCK` rules. Static literal
  `CALL`s only; malformed syntax raises `CutParseError` (`"malformed USE REAL directive"`).

### `dsl/module_suite.py` (`generate --real`)

`link_real_programs(cut_text, links: list[RealLink], cut_path) -> tuple[str, list[str]]`
rewrites a unit `.cut` scaffold into a load-module suite:

1. `_strip_real_call_mocks` removes every `MOCK CALL "<X>"` / `MOCK MQ "<X>"` block for
   each linked `RealLink` and removes lines referencing any `CAPTURE` targets declared
   inside those dropped blocks. `VERIFY CALL "<X>"` lines remain (real calls are still
   counted).
2. `_build_real_program_block` builds one `USE REAL CALL "<X>" FROM "<relpath>"` per linked
   subprogram plus placeholder `MOCK` blocks (from `dsl.generator.directive_snippet`,
   including MQ `CompCode`/`Reason` = 0 and sequential `READ` EOF lines) for every boundary
   of every linked subprogram, turning cross-calls between real subprograms into
   `USE REAL CALL` as well.
3. `_insert_before_each_block` inserts that block into `BEFORE-EACH` (creating one after
   `TESTSUITE` if absent). Individual cases can override any boundary with their own `MOCK`.
4. Calls `dsl.real_branches.add_found_cases` to add lookup-hit cases.

### `dsl/real_branches.py`

`add_found_cases` inspects each linked real subprogram for `IF <record field> = <LINKAGE
item>` patterns (`key_matches`, resolved through `lucille.cobol`'s `ProgramLayoutIndex`) on
files the real program `READ`s. For each match it appends a copy of the first `TESTCASE`
whose `MOCK READ <file>` (`found_record_mock`) returns one matching record (`MOVE <item>
TO <field>`, other fields seeded via `ValueFactory`) followed by the placeholder's
end-of-file body.

## `USE REAL FILE`, `EXPECT FILE`, `SAVE FILE`

### `.cut` directives

```
USE REAL FILE <file> [FROM "<path>"]
EXPECT FILE <file> MATCHES "<path>"
SAVE FILE <file> TO "<path>"
```

- `USE REAL FILE` is allowed in `TESTCASE` before its `PERFORM` or in `BEFORE-EACH`
  (merged into every case; a case's own entry wins). Stored as `model.RealFile(file,
  source, line, anchor)` on `MockTestCase.real_files`.
- `EXPECT FILE` and `SAVE FILE` build `model.FileCheck(file, path, kind, line)` on
  `MockTestCase.file_checks`. `EXPECT FILE` counts as a case assertion. All paths are
  relative to the `.cut` file.

### Expansion, subprogram files, and indexed staging

- `src/lucille/mock/engine/checks.py`'s `expand_real_files` turns every I/O site
  (`OPEN`/`READ`/`WRITE`/`REWRITE`/`CLOSE`/...) of a real file into a pass-through
  `MockDirective(real_file=<file>)` (`describe()` -> `REAL FILE <file> (<VERB>)`),
  refusing `REAL_FILE_UNKNOWN`, `REAL_FILE_ORGANIZATION`, `REAL_FILE_ALSO_MOCKED`,
  `REAL_FILE_MIXED_STATEMENT`, and `FILE_CHECK_NOT_REAL`.
- **Supported organizations**: `model.REAL_ORGANIZATIONS` (`SEQUENTIAL`, `RECORD
  SEQUENTIAL`, `LINE SEQUENTIAL`, `LINE-SEQUENTIAL`); **INDEXED** (`KEYED_ORGANIZATIONS`)
  with full `FROM` / `EXPECT FILE` / `SAVE FILE` support; **RELATIVE** only with no `FROM`
  and no `EXPECT`/`SAVE FILE` (`SELF_BUILT_ORGANIZATIONS`).
- **Pass-through splicing**: a site matched only by pass-through directives is not spliced
  (splicer pass 1 and both the nested and top-level layout refusal gates skip it), so
  nested statements like `WRITE` without `END-WRITE` and shared-line top-level file ops
  run verbatim.
- **Files owned by `USE REAL CALL` subprograms**: `expand_real_files` runs at step 5 with
  `defer` on the entry program; undeclared files wait in `real_file_deferred` and are
  expanded over prepared real programs at step 7a (`_check_real_programs`, recording
  `real_file_owners`: file -> `PROGRAM-ID`). `_stage_real_files` rewrites that subprogram's
  `ASSIGN` in `PreparedReal.lines`, while staging, indexed loading, and `SAVE FILE` stay in
  the entry driver. `rewrite_assigns` inspects columns 8–72 and handles `ASSIGN TO` names
  on continuation lines.
- **Indexed file staging**: `FROM` files and snapshots are fixed-length record files of the
  FD's record length (`file_record_length`), never raw BDB images (which split alternate
  keys across `<file>.N` files). `indexed_layout` computes offsets for `RECORD KEY` and all
  `ALTERNATE RECORD KEY`s via `lucille.cobol`'s `build_record_views` (refusing non-fixed
  offsets). `insert_indexed_declarations` adds a dynamic-access `UT-IXn` `SELECT` (one `01`
  per key) and a record-sequential `UT-SQn` staging file (`ASSIGN USING UT-SQn-PATH`), and
  `insert_case_staging` loads `FROM` records with `WRITE` before the case and unloads them
  in primary-key order with `START`/`READ NEXT` before assertions.

### `dsl/real_file_suite.py`

Rewrites generated suites to exercise real files and sibling subprograms:

- `plan_real_files` selects eligible files (mapping record keys to files via
  `analysis.dependencies.file_of_key`, creating plans with `_create_real_file_plan` and
  recording sites via `_record_site_on_plan` / `_record_open_on_plan`) and tracks
  `RealFilePlan.round_trip`, `RealFilePlan.variable` (via `_is_variable_fd` for
  variable-length `REAL_ORGANIZATIONS` sequential FDs only, excluding `LINE`, `INDEXED`,
  and `RELATIVE`), and `RealFilePlan.partners` (files co-occurring in one
  statement such as `OPEN OUTPUT A B`, which must be real together or not at all).
- `make_real_file_suite` (backed by `_RealFileSuiteRewriter.process_line` and `flush_case`)
  powers `generate --real-files` (all eligible files) and `generate --real-file <F>` (named
  files only), extracting `read_rows` and writing `encode_rows` seed files.
- `round_trip_case` (appended under `generate --scenarios all` without `--real-files`):
  copies the first case, closes `partners` transitively (`_round_trip_files`) so a group
  becomes real only when every member is round-trip (`OPEN OUTPUT`/`EXTEND` before
  `INPUT`/`I-O`) or output-only, marks those files `USE REAL FILE` (no `FROM`), drops their
  mocks/`VERIFY`s/`STUB EXPECT`s, and leaves `EXPECT`s for `--record-expectations`.
  Indexed and relative files qualify (`plan_real_files(self_built=True)`).
- `real_calls_case` (skipped under `--real`): when statically `CALL`ed sibling sources
  (`<NAME>.cbl`/`.cob`..., `_sibling_subprograms`, linkable via `prepare_real_program`)
  exist beside the program, appends a copy of the first case replacing their mocks with
  `USE REAL CALL`.

## `USE REAL SQL`

```
USE REAL SQL [FROM "<ddl>"] [SEED "<seed>"]
```

- Allowed in `TESTCASE` (before any `PERFORM`, including earlier multi-call `PERFORM`s via
  `_has_performed`) or in `BEFORE-EACH`; propagated through `PROVIDER` expansion.
- Stored as `model.RealSql(ddl, seed, line, anchor)` on `MockTestCase.real_sql`.
- Routes reachable translatable `EXEC SQL` statements through the runtime broker to
  `src/lucille/mock/runtime/db2_sqlite.py`. Explicit `MOCK SQL` directives in the same
  case take precedence (`MockDirective.real_sql = False` overrides `real_sql = True`),
  allowing targeted overrides of untranslatable SQL while keeping the rest on SQLite.

## `.screens` format (`dsl/screen_script.py`)

Standalone session script run by `lu mock screens` (not a `.cut` file). Entry point:
`parse_screens(text) -> ScreenScript`, raising `ScreenScriptError` with 1-based line
numbers on any syntax/validation error.

### Lexing & general rules

- Strips a leading UTF-8 BOM and splits lines via `lucille.core.lines.split_source_lines`.
- Strips inline `*>` comments outside quotes via `lucille.mock._lines.strip_inline_comment`.
- Uses a quote-aware tokenizer that preserves quotes (distinguishing literals from names)
  and collapses COBOL doubled quotes (`""` / `''`).
- Keywords are case-insensitive; identifiers are upper-cased; paths are relative to the
  `.screens` file.
- First statement must be `SCREENS "<name>"`. Every file requires a `START` directive and
  at least one `TURN`. Session execution sets `real_cics` / `real_ims` on `MockTestCase` /
  `MockDirective` internally (there is no `.cut` syntax for session tasks).

### CICS session directives

Setup lines (before the first `TURN`):
- `PROGRAMS <path>...`, `COPYBOOKS <path>...`, `MAPS <path>...`, `RESOURCES <path>...`
- `TRANSACTION <t> RUNS <program>`
- `FILE <name> FROM "<path>" RECORD <length> KEY <position> <length> [FIXED|LINES]`
  (1-based position; key must fit within record length; `ScreenFile.layout` is `""` when
  omitted)
- `TESTDATA "<folder>"` (at most once; `ScreenScript.testdata = (folder, line)`, read by
  `src/lucille/mock/engine/screen_testdata.py`)
- `START <transaction>`

Per-turn directives inside `TURN "<name>"`:
- `TYPE "<text>" INTO <field>`
- `PRESS ENTER|CLEAR|PA1..PA3|PF1..PF24` (default `ENTER`, mapped to `DFH...` AID names)
- `EXPECT` assertions (`ScreenExpect(kind, values, name, operator, negated, line)`):
  - `EXPECT MAP <map>`
  - `EXPECT FIELD <field> [NOT] TO BE|CONTAIN "<text>"`
  - `EXPECT SCREEN [NOT] TO BE|CONTAIN "<text>"`
  - `EXPECT PROGRAMS <program>...`
  - `EXPECT NEXT TRANSACTION <t>` / `EXPECT NO NEXT TRANSACTION`
  - `EXPECT ABEND <code>` / `EXPECT NO ABEND`

### IMS session directives

A script is classified as IMS (`ScreenScript.is_ims`) when it contains `MFS`, `PSB`, `DBD`,
`DATABASE`, or `START FORMAT`:
- Setup: `MFS <path>...`, `PSB <path>...`, `DBD <path>...`, `RESOURCES <path>...` (IMS
  system definition), `DATABASE <dbd> FROM "<path>"` (`ScreenScript.databases`),
  `TRANSACTION <code> RUNS <program> [SPA <size>]` (a later `TRANSACTION` for the same code
  replaces its SPA too), `START FORMAT <mod>` (`start_format`, mutually exclusive with
  `START <transaction>`).
- Turn additions: `TYPE "<text>"` without `INTO` sets `turn.text` (IMS-only, unformatted
  screen); `EXPECT FORMAT <mod>` aliases `MAP`.
- Refused in IMS mode: `MAPS`, `FILE`, and `TESTDATA`.
- Executed by `src/lucille/mock/engine/ims_chain.py` (`prepare_ims_session`,
  `run_ims_screens`).

## See also

- [syntax.md](syntax.md) — core `.cut` directives and `MOCK` syntax
- [model-and-parser.md](model-and-parser.md) — `RealFile`, `RealSql`, `FileCheck` dataclasses
- [../runtime.md](../runtime.md) — DB2 SQLite engine and CICS/IMS session execution
- [../cli.md](../cli.md) — `generate --real`, `--real-files`, `--real-file`, `screens`
