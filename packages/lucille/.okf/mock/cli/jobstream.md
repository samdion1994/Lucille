---
type: Module
title: CLI job, carve, and datasets
description: Reference for lu mock job (JCL step runner, COND/IF, SORT/IEBGENER/OUTFIL/JOINKEYS/SYMNAMES, VSAM/IDCAMS, GDG, step PARM & RC, --trace, --allow-degraded), lu mock carve, and lu mock datasets.
tags: [cli, jobstream, jcl, idcams, sort, gdg, carve, datasets]
timestamp: 2026-12-19T00:00:00Z
---

# CLI `job`, `carve`, and `datasets`

Single-job JCL execution (`job`), trace-to-unit-test carving (`carve`), and synthetic dataset
generation (`datasets`), backed by `src/lucille/mock/jobstream/`. Whole-application mapping,
diffs, and real-data/PII/sign workflows live in [app-and-data.md](app-and-data.md). See
[../cli.md](../cli.md) for the routing table.

## Contents

- [`job` (JCL job-stream runner)](#job-jcl-job-stream-runner)
- [Conditions (`COND=` and `IF/THEN/ELSE`)](#conditions-cond-and-ifthenelse)
- [Utilities (`IEFBR14`, `IEBGENER`, `SORT` / `MERGE`)](#utilities-iefbr14-iebgener-sort--merge)
- [VSAM, `IDCAMS`, and relative GDG generations](#vsam-idcams-and-relative-gdg-generations)
- [Step `PARM=`, return codes, and `--trace DIR`](#step-parm-return-codes-and---trace-dir)
- [`carve` (trace carving to `.cut`)](#carve-trace-carving-to-cut)
- [`datasets` (standalone dataset generation)](#datasets-standalone-dataset-generation)

## `job` (JCL job-stream runner)

```
lu mock job JCL --data DIR [--src DIR ...] [--expected DIR] [--record]
  [--generate-inputs] [--rows N] [--copybook-path DIR ...] [--proclib DIR ...]
  [--ddl PATH ...] [--db-seed PATH ...] [--dbd PATH ...] [--psb PATH ...]
  [--ims-data PATH ...] [--seed N] [--timeout S] [--signs native|mainframe]
  [--allow-degraded] [--trace DIR] [--json-report FILE] [--work-dir DIR] [--keep]
```

`cli/commands/job.py` -> `src/lucille/mock/jobstream/runner.py::run_job_stream` (requires
the `jcl` extra / `lucille.cobol.jcl`). Exit codes: `0` passed/recorded, `1` failed, `2`
usage error (`--timeout` or `--rows` < 1), `3` (`INCOMPLETE`) when any step gaps. Applies
`lucille.toml` copybook paths and seed (`--seed` defaults to `None`, then `0`). Creates
`--work-dir` if missing.

- **Step execution:** `JobRun._run` verifies engine availability (`_require_engine_for_cobol`),
  evaluates step conditions (`_evaluate_step_conditions`), and runs steps via
  `_execute_job_steps`. COBOL steps are generated and reduced to one case with all DD-bound
  sequential and indexed files real (`step_suite`, via `_step_suite_mock_open` and
  `_step_suite_in_mock`, including files of `USE REAL CALL` callees via `_step_files(reals=)`),
  and run in process through `JobOptions.engine` (`engine.suite_engine.ENGINE`, capturing
  output via `_console.capture`; `.cut` rewrites are atomic). Stub steps (`JobRun._run_stub`)
  delegate input staging and output action resolution to `_stage_stub_inputs` and
  `_resolve_stub_output_data`. Launchers (`runner.LAUNCHERS`, from `lucille.jcl.api`'s
  `TSO_LAUNCHERS` / `IMS_LAUNCHERS` via `JobStep.effective_programs()`) unwrap
  `IKJEFT01`/`1A`/`1B` (single-program in-stream `SYSTSIN`, `launched_program`) and IMS batch
  regions (`PGM=DFSRRC00,PARM='DLI|DBB|BMP,X,PSB'`). An unresolved `EXEC PROC` is a gap.
- **Real DB2 & IMS/DL/I (`src/lucille/mock/jobstream/db_state.py`):**
  - When `--ddl` (`JobOptions.ddl`, optional `--db-seed`) is provided, `JobDbState` opens a
    persistent SQLite `Db2SqliteEngine` shared across all steps of the job (and carried
    across jobs of `lu mock app` via `catalog/.lucille-mock-db2.sqlite`, reopened with
    `load_ddl(..., if_not_exists=True)`). Steps with `EXEC SQL` emit bare `USE REAL SQL`,
    drop generated placeholder `MOCK SQL` blocks, inject explicit `app.toml` `MOCK SQL`
    overrides per statement (`_inject_case_mocks`), commit on clean exit (`commit_step`),
    and roll back uncommitted changes on abend/failure (`rollback_step`).
  - When `--dbd` / `--psb` (`JobOptions.dbd`/`psb`, optional `--ims-data`) are provided,
    `DFSRRC00`/`DFSRRC02` steps (`ims_step_info`) run with `RunSuiteRequest.real_ims=True`
    against shared `DliDatabase`s via `ImsBatchTask` (`CMPAT=YES`/`BMP` prepends batch I/O
    PCB; `DLI`/`DBB` with `CMPAT=NO` binds arg 1 to first DB PCB), rolling back on `ROLL` /
    `CEE3ABD` / `ILBOABN0` or crash, and persisting across jobs via `catalog/.lucille-mock-ims/<DBD>.seg`.
    Hybrid DB2+IMS steps route `SQL` vs `CICS`/DL/I wire requests through `StepBroker`.
  - Modified tables and IMS databases record/compare as `DB2.<TABLE>.json`
    (`diff_table_snapshots`) and `IMS.<DBD>.seg` (`diff_segment_dumps`) in `--expected`.
    Absent `--ddl`/`--dbd`/`--psb`, existing mocked jobs behave identically; missing
    explicit DDL/DBD/PSB, `--db-seed` without `--ddl`, `--ims-data` without `--dbd`, or
    untranslatable SQL without an override fail honestly as gaps.
- **Dispositions, framing, and datasets:**
  - `runner._disposition` wraps `lucille.jcl.api.effective_disposition`: omitted normal disp
    is `DELETE` for `NEW` and `KEEP` for `OLD`/`SHR`/`MOD` (`KEEP` on `&&` temps behaves as
    `PASS` across readers).
  - Files opened `EXTEND` or `I-O` (`RealFilePlan.opens_existing`) stage with existing
    records regardless of `DISP`, and `DISP=MOD` does not double-prepend
    (`_write_output(holds_existing=)`).
  - Datasets without coded LRECL inherit the writing COBOL FD length or copy input LRECL;
    `JobRun.records_of(key, reader_lrecl)` splits unframed binary/converted data when it is
    an exact multiple of the reader's `INDEXED` or `IDCAMS REPRO` cluster length (else gap
    "record length unknown"). Newline-framed text read by `RECORD SEQUENTIAL` stages padded
    to record length (`_input_file(record_length=)`). Variable-length (`RECFM=V*` via
    `_dd_recfm_variable` as fallback in `_resolve_variable` when writer-reported
    `variable` is `None`, or COBOL `RealFilePlan.variable`) datasets are tracked in
    `JobRun.variable_datasets` (cleared by `_StepCatalog.store` when overwritten with a
    VSAM cluster and persisted as `"variable"` in `.lucille-mock-layouts.json`)
    and compared via `_compare_layout` with `FileLayout("SEQUENTIAL", ..., variable=True)`
    so RDW diffs report logical record numbers and payloads.
- **Fail-closed utilities & `--allow-degraded`:** unsupported utility control statements fail
  closed (`status="gap"`, `verdict="incomplete"`). Passing `--allow-degraded` opts into
  copy-through (`status="degraded"`, `trust_verdict="degraded"`, populated `degraded_steps`,
  preserving known input framings via `_framings`).
- **Date-filter diagnostics (`jobstream/diagnostics.py::clock_filter_notes`):** warns when an
  RC=0 COBOL or `SORT` step reads non-empty input and writes 0 bytes while using
  `CURRENT-DATE` / `ACCEPT FROM DATE` or date `INCLUDE`/`OMIT` cards (`C'YYYY...'`, `DATE1`,
  `&DATE1`) with `LUCILLE_MOCK_CURRENT_DATE` unset.
- **Catalog path safety (`catalog_file`):** every external read/write/unlink in `carry`,
  `--expected`, and `--data` goes through `catalog_file`, refusing `/`, `\`, `:`, NUL, `.`,
  `..`, or paths escaping the folder as a gap (`verdict="incomplete"`).
- **App-integration `JobOptions`:** `carry` (persists surviving non-temp datasets,
  `.lucille-mock-layouts.json` framing/variable/LRECL/VSAM/PATH metadata, `.lucille-mock-db2.sqlite`,
  and `.lucille-mock-ims/<DBD>.seg` across jobs), `stubs`
  (`StubSpec`: `rc`, `copy DD ...`/`empty`/`file PATH`, optional `steps` filter overriding
  even emulated utilities), `mocks` (`apply_mocks`: swaps `MOCK` bodies into step suites),
  and `probes` (appends `steps/<STEP>.<DD>.probed` to staged inputs).

## Conditions (`COND=` and `IF/THEN/ELSE`)

`src/lucille/mock/jobstream/conditions.py` evaluates z/OS step conditions on real return
codes (`runner._conditions` evaluates `JobStep.if_condition` first, then `JobStep.cond`;
both must permit execution):

- `COND=` supports lists including `EVEN`/`ONLY`, ignores tests referencing bypassed steps
  (tracked in `bypassed`), and resolves unqualified step names inside a `PROC` to the same
  PROC invocation (`B.PS2`'s `PS1` -> `B.PS1`; ambiguous names are a gap).
- `IF` (`_IfParser`, with `_run_atom` and `_rc_atom` for `.RUN` and `.RC` tests) supports `|`
  (OR), lone `¬` (NOT), `NG`/`¬>`/`^>` (LE), `NL`/`¬<`/`^<` (GE), `ABEND = TRUE/FALSE`,
  `stepname.RUN = TRUE/FALSE` (`EQ`/`NE`/`¬=`), and `ABENDCC` (false when no abend occurred;
  gap if abended since abend codes are not tracked). Evaluates `AND` and `OR` at equal
  precedence, left to right, with short-circuit skipping of unevaluated operands (unrun steps
  on skipped branches do not gap).

## Utilities (`IEFBR14`, `IEBGENER`, `SORT` / `MERGE`)

`src/lucille/mock/jobstream/utilities.py` and `src/lucille/mock/jobstream/sort_tasks.py`
(SYSIN may be instream or a cataloged dataset / PDS member via `_control_lines`):

- **Framing:** splits newline-terminated records (LF or CRLF, dropping CR so `CH` keys
  never see `X'0D'`) regardless of DCB LRECL (short lines blank-padded), falling back to
  LRECL chunks for unframed data and gapping data that fits neither.
- **Control-card parsing (`_StatementReader`, `control_statements`):** quote-aware (`C'...'`
  preserves case, `''` is one apostrophe), strips remarks after first operand blank before
  joining continuations, honors DFSORT column-1 labels (a verb coded in column 1 is a label
  -> gap; column-1 continuation is a gap), handles `,` / `;` / `:` continuations (`;` inside
  parentheses or trailing on OUTREC is a gap), implements column-72 continuation into column
  16 (or columns 2-15 when nonblank), and stops at `END` (retaining post-`END` `MODS` as a
  gap). `apply_symnames` expands `SYMNAMES` fields/constants in columns 1-71 outside quotes
  (gapping if expansion overflows column 71 or participates in column-72 continuation).
- **DFSORT execution order (`SortPlan`):** `SKIPREC`/`STOPAFT` -> `INCLUDE`/`OMIT` -> `INREC`
  -> `SORT`/`MERGE` -> `SUM FIELDS=NONE` (keeps first record per key; other `SUM` forms gap)
  -> `OUTREC` (`FIELDS=`/`BUILD=`, `ZD` `EDIT=(T/I/literals)`, sign `S` gaps) -> `OUTFIL`
  (`FNAMES`/`FILES`, `INCLUDE`/`OMIT`, `SAVE`, `BUILD`/`OUTREC`; unreferenced `SORTOUT` still
  gets main output).
- **Formats & collation:** supports `CH`, `ZD` (both native and mainframe signs), `BI`, `PD`,
  `FI`, `FL` (4/8-byte IEEE), `UFF`, `SFF`. `CH` sorts in EBCDIC CP037 order
  (`runtime._ebcdic.EBCDIC_TABLE`, keeping `X'00'`/`X'FF'` at extremes; non-printable
  non-ASCII bytes in `CH` keys gap and suggest `BI`).
- **`JOINKEYS`:** `FILE=F1/F2` or `F1=dd`, ascending keys, `REFORMAT` with `?`,
  `JOIN UNPAIRED[,F1][,F2][,ONLY]`; joined output feeds the main sort task.
- **Options:** `EQUALS`/`NOEQUALS`/`SIZE=En|Un`/`FILSZ=En|Un`/`CKPT` are ignored; exact
  `SIZE=n` or `FILSZ=n` mismatch ends with RC `16` and DFSORT `ICE047A` (`SortTerminated`),
  writing nothing to `SORTOUT`.
- **`IEBGENER`:** emulates copy and `GENERATE` + `RECORD FIELD=(len,pos|'literal',,out)`
  (conversions, `IDENT`, `LABELS`, `EXITS`, `MEMBER` gap). `check_sort` validates all of the
  above for `app init`'s `utility_gap`.

## VSAM, `IDCAMS`, and relative GDG generations

- **`IDCAMS` (`src/lucille/mock/jobstream/idcams.py`):**
  - Line continuations: trailing `-` continues after a blank; `+` continues the token itself.
  - `DEFINE CLUSTER` (`KSDS`/`ESDS`/`RRDS`, `KEYS`, `RECORDSIZE`, `REUSE`; `DATA (...)`
    overrides `CLUSTER`; RC `12` if already cataloged; unrecognized non-placement operands gap).
    Stored as fixed records of max `RECORDSIZE` and persisted in layouts metadata (`VsamCluster`).
  - `DEFINE ALTERNATEINDEX` (`VsamAlternateIndex`: `KEYS`, `UNIQUEKEY`/`NONUNIQUEKEY`,
    `RELATE`) and `DEFINE PATH` (`PATHENTRY`, supporting multiple `path_names` per AIX):
    carried as `path_of` so COBOL steps resolve reads/writes via `JobRun.base_of`.
    `BLDINDEX` checks each output dataset and validates `UNIQUEKEY` uniqueness (RC `4` on
    duplicates, RC `0` for `NONUNIQUEKEY`). `DEFINE GDG`/`NONVSAM` are no-ops.
  - `REPRO` (`Idcams._repro`, via `_repro_options`, `_repro_input_records`, and
    `_repro_target`; `INFILE`/`INDATASET` -> `OUTFILE`/`OUTDATASET`): loads empty KSDS in
    input order (out-of-order key RC `8`, `ERRORLIMIT` gaps), merges into non-empty KSDS in
    key order (duplicate dropped RC `8` unless `REPLACE`), `REUSE` resets reusable clusters
    (gaps if non-empty without `REUSE`). Unsupported operands (`FROMKEY`, `COUNT`, `ALTER`) gap.
  - `DELETE`: RC `8` if uncataloged; supports single-qualifier `*` (not first) and `%`
    wildcards (`HLQ.A*`, `**`, `MASK` gap); deleting a PDS removes its `NAME(member)` entries
    (`JobRun.delete_dataset`).
  - `LISTCAT` (`ENTRIES`/`LEVEL`: RC `4` if missing), `PRINT`, `VERIFY` (RC `12` if missing
    catalog entry or DD dataset via `_StepCatalog.dd_exists`), `SET MAXCC`/`LASTCC` (0-16;
    16 flushes remaining SYSIN), `IF ... THEN ... ELSE` with `DO ... END`. Step RC = `MAXCC`;
    catalog metadata changes propagate via `metadata_changed`.
- **GDG generations (`src/lucille/mock/jobstream/gdg.py`):** base name holds newest
  generation (compared at end of job), while `JobRun.gdg` (`GdgGenerations`) tracks every
  `(+n)` written during the job and job-start `BASE(0)`/`BASE(-n)` snapshots (preserving
  layout/unsplit blobs via `gdg_previous` / `gdg_previous_layout` / `gdg_previous_unsplit`,
  gapping via `previous_generation_gap` if `(0)` is missing/unreadable after `(+1)` is
  written). Under `carry`, written GDGs roll `BASE(0)`, `BASE(-1)`, ... cleanly.

## Step `PARM=`, return codes, and `--trace DIR`

- **Step `PARM=` (`JobRun._parm`, `runner.parm_moves`):** when a COBOL step's `PROCEDURE
  DIVISION USING` takes one record whose first field is a halfword binary length
  (`entry_parameters.entry_parameter_fields`), `step_suite(parm=)` populates length + text
  fields in order (length `0` when omitted); other `USING` shapes keep generated values.
- **Return codes:** COBOL steps run with `RunSuiteRequest(return_codes=True)` and read
  `TestResult.return_code` directly (`runner._return_code`, logged as `[RC N] step NAME`).
- **Execution tracing (`--trace DIR`, shared by `job` and `app run`):** passes
  `--case "step <NAME>" --trace-json` and `--branch-coverage` to each COBOL step (stripping
  raw trace from step log via `_without_trace`), writing:
  - `DIR/path.json` (`PATH_VERSION = 1`): ordered step list with relative `trace`, `coverage`,
    `source`, and `called` links.
  - `DIR/path.md` (`jobstream/path_report.py`): step table plus per-program pre-loop
    paragraphs, distinct loop-pass routes with counts, and post-loop paragraphs (called-program
    paragraphs prefixed `called program:`).
  - `DIR/index.html` and self-contained per-program source views (`jobstream/source_view.py`,
    `<STEP>.<PROGRAM>.html` and `<STEP>.<PROGRAM>.<CALLED>.html`, HTML-escaped): marks lines
    `ran` (with counts), `miss`, or `part` (uncovered branch outcomes), propagating marks to
    continuation lines (`_continued`). Walk-through: `docs/mock/whole-app.md`,
    `examples/mock/carddemo-whole-app/`.

## `carve` (trace carving to `.cut`)

```
lu mock carve PROGRAM [--trace FILE | --trace-dir DIR] [--boundaries FILE]
  [-o/--output PATH] [--max-inline-rows N] [--copybook-path DIR ...]
  [--force] [--format text|json]
```

`cli/commands/carve.py` -> `src/lucille/mock/jobstream/carve.py` (`carve_from_files`,
`carve_suite`, `extract_carved_routes`, `find_step_trace`). Refuses overwriting an existing
`.cut` without `--force`.

- Groups loop passes by distinct paragraph route (`path_report.routes`), pairing each route
  with recorded broker events (`runtime/broker.py`). When `RecordedEvent.pass_id` is present,
  attributes the event solely to that pass's route (`path_report.pass_routes`); events without
  a matching `pass_id` shared across routes are duplicated with a `NOTE` comment
  (`shared_event_paragraphs`).
- Emits inline `ROWS` blocks (inlining values unquoted only when strictly numeric) or
  companion `FROM CSV` files above `--max-inline-rows` (default 10), named
  `<suite stem>-route<N>-<category>-<key slug>-<sha8>.csv`.
- Annotates assertions with `*> CHARACTERIZATION: carved from <JOB>.<STEP> (route N, K pass(es))`
  and `VERIFY PARAGRAPH <defining_para> WAS PERFORMED AT LEAST ONCE`.
- Copybook-expands the program (`--copybook-path`/config), compares section-qualified names
  via `flow_targets.bare_name`, upgrades `PERFORM <entry>` to `PERFORM <entry> THRU <last>`
  (`entry_thru`) when needed to reach loop paragraphs, and reports unreachable paragraphs in
  `CarveResult.notes`.

## `datasets` (standalone dataset generation)

```
lu mock datasets TARGET... [-o DIR] [--rows N] [--scenarios happy|branches|all]
  [--random] [--seed N] [--copybook-path DIR ...] [--root DIR] [--force]
```

`cli/commands/datasets.py` -> `src/lucille/mock/jobstream/datasets.py` (`program_files`,
`write_program_datasets`) and `jobstream/app.py::write_job_datasets`. For COBOL targets,
writes one file per read file named by DD (`ddname_of_assign`, running `generate --real-files`
and concatenating scenario records). For JCL targets, maps outside inputs via
`map_application(jcl=..., engine=None)` and writes one file per DSN from its first reader's
`program_files` or `placeholder_lines`. Preserves existing files unless `--force`; `--random`
selects `scenarios="happy"`. Exit `0` written, `1` nothing written, `2` bad arguments
(missing target, mixed COBOL/JCL, or missing `lu jcl`).
