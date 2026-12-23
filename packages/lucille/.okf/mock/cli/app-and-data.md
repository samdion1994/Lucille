---
type: Module
title: CLI app, real data, mainframe signs, and PII masking
description: Reference for lu mock app (init, run, diff), scheduler imports, probes, real-data conversion (--data), mainframe signs (--signs), --mask-pii, --subset, and key-linked synthetic inputs.
tags: [cli, app, jobstream, diff, real-data, pii, signs, schedulers]
timestamp: 2026-12-19T00:00:00Z
---

# CLI `app`, real data, mainframe signs, and PII masking

Whole-application batch mapping, execution, regression diffing, scheduler imports, and
real-data / PII / mainframe-sign handling in `src/lucille/mock/cli/commands/app.py` and
`src/lucille/mock/jobstream/`. Single-job JCL execution, utilities, IDCAMS, and GDG rules
live in [jobstream.md](jobstream.md). See [../cli.md](../cli.md) for the routing table.

## Contents

- [`app init`](#app-init)
- [`app run`](#app-run)
- [`app diff` and `--hook`](#app-diff-and---hook)
- [Real data (`--data`), mainframe signs (`--signs`), and `--mask-pii`](#real-data---data-mainframe-signs---signs-and---mask-pii)
- [Subsetting (`--subset N`) and key-linked synthetic inputs](#subsetting---subset-n-and-key-linked-synthetic-inputs)

## `app init`

```
lu mock app init [ROOT] [--jcl DIR] [--src DIR] [--copybook-path DIR ...]
  [--proclib DIR ...] [--ddl PATH ...] [--db-seed PATH ...]
  [--dbd PATH ...] [--psb PATH ...] [--ims-data PATH ...]
  [--data DIR ...] [--inputs DIR] [--order JOB,JOB,...]
  [--scheduler FILE [--scheduler-format auto|controlm|ca7|tws]]
  [--signs native|mainframe] [--mask-pii] [--subset N]
  [--random-inputs] [--no-probes] [--no-mocks] [--seed N] [--force]
```

`jobstream/app.py::map_application` (delegating job/step scanning to `_parse_app_jobs`,
`_process_job_steps`, and `_collect_step_dd_uses`) -> `write_app_toml` (via
`_format_programs_toml` and `_format_stubs_toml`) / `load_app_toml`:

- **Discovery:** walks `ROOT` (`discover`, with `_scan_support_dirs` when JCL folders are
  explicit; explicit folder flags resolve against cwd first, then `ROOT` via
  `commands/app._given`). JCL files with a `JOB` card become jobs; `JOB`-less JCL
  members register their folder as a PROC library (listed once across all jobs via
  `JclParser(library=library_members(...))`); `.cbl`/`.cob` folders become sources;
  `.cpy`/`.copy`/`.cbk`/`.dcl` folders become copybooks; valid DB2 DDL files (`.sql`/`.ddl`
  declaring tables via `parse_ddl`) and IMS `.dbd`/`.psb` folders are discovered via
  `db_state.discover_db_definitions` (overridable via `--ddl`/`--dbd`/`--psb`, plus optional
  `--db-seed`/`--ims-data`, serialized in `[app]`). Excludes the inputs/expected/probes
  folders only when they sit inside `ROOT` and hold nothing else (`_app_folders`), so
  layouts keeping application code under `app/` still map cleanly.
- **Lineage & job ordering:**
  - Default order applies `lucille.jcl.lineage` rules: a job runs after every job writing a
    dataset it reads, and a deleting job runs after every other user; ties keep file order,
    cycles break at the first job in file order with a note. DB2 table read/write lineage
    (`db_state.db2_table_access`) and IMS PSB `PROCOPT` read/write lineage
    (`db_state.ims_psb_access`) feed `_order` (via `_collect_rw_maps`, `_add_dataset_edges`,
    `_apply_db_edges`, and `_topo_order_jobs`) and populate `[[job]] db_reads` / `db_writes`
    (`DB2.<TABLE>`, `IMS.<DBD>`).
  - DD roles (`app._role`) come from `effective_disposition`, except utility output DDs
    (`SYSUT2`, `SORTOUT`/`SORTOFnn`, `SYSLMOD`, `SYSLIN`/`SYSPUNCH`) and COBOL files opened
    strictly `OUTPUT`/`EXTEND` (`datasets.dd_open_modes`) which write in place; `SYSLIB` and
    `app.SYSTEM_DDS` (`STEPLIB`, `JOBLIB`, `IMS`, `DFSRESLB`, `IMSACB`, `DFSVSAMP`,
    `IEFRDER`, `IMSLOGR`, `DBDLIB`, `PSBLIB`) have no data role; a library written by any
    step is internal.
  - `IDCAMS` steps derive reads/writes from their commands (`_idcams_uses`: `REPRO`, `PRINT`,
    `VERIFY`, `LISTCAT ENTRIES` minus same-job creations via `_without_own_listings`,
    `DEFINE CLUSTER`/`ALTERNATEINDEX`/`PATH`, `BLDINDEX`, `DELETE`, SYSIN dataset) and are
    never stubbed.
  - `--order JOB,JOB,...` (repeatable) writes `[app] order` (allowing a job to run twice,
    with the second run stored under `expected/<JOB>.2/` and reported as `<JOB>.2`).
  - `--scheduler FILE [--scheduler-format auto|controlm|ca7|tws]` (`jobstream/schedulers.py`,
    extensible via `register_scheduler_importer`) imports Control-M XML (case-sensitive
    condition names), CA-7 (full job names), or TWS/IWS (operation-number predecessors
    resolved per owning application) into `app.order` when `--order` is omitted.
- **Inputs, control members, mocks, probes, and stubs:**
  - Control-library member inputs (`X(MEMBER)`) copy a matching non-COBOL/non-JCL file from
    under `ROOT` (`_member_inputs`, `generate = "member"`), skipping empty namesakes,
    preferring `ctl`/`cntl`/`parm` folders/suffixes below `ROOT` (`_control_like(path, root)`),
    and picking the unique shallowest match (remaining ties noted).
  - Outside inputs default to `generate = "layout"` (COBOL reader with source) or `"lines"`
    (LRECL placeholder lines). With `scenario_inputs=True` (default unless `--random-inputs`
    or `--no-mocks`), `write_scenario_inputs` writes `--scenarios all --real-files` records
    (`generate = "scenarios"`).
  - Probes (`probes=True`, default unless `--no-probes` or `--no-mocks`): `write_probes`
    generates `probes/<PROGRAM>.<DD>` records for every internal (non-outside) DD read by
    each COBOL program and records `[[program]] probes = { DD = "path" }`; staged alongside
    real upstream output in both record and compare runs so downstream guards see both sides.
  - Each COBOL program records DB2 tables (`ExecSQLStatement.tables`), IMS DBDs
    (`ims_databases`), and resource `MOCK`s (`SQL`, `CICS`, `DLI`, `CALL`, `MQ`, `ACCEPT`)
    from the first scenario of `generate` (stripping generated placeholder `SQL` mocks when
    `ddl` is configured and `CBLTDLI`/`CEETDLI` mocks when `dbd`+`psb` are configured so
    only explicit user overrides take precedence over real execution).
  - Unsourced/unemulated programs get `[[stub]]` entries (`copy` inputs or `empty`);
    `SORT`/`IEBGENER` steps failing `utility_gap` (`sort_tasks.check_sort`) get `steps_only`
    stubs (unless SYSIN/SYMNAMES is a control member found under `ROOT`).

## `app run`

```
lu mock app run [APP.toml] [--record] [--allow-degraded] [--trace DIR]
  [--json-report FILE] [--work-dir DIR] [--keep]
```

`jobstream/app.py::run_application` runs every job in order through `run_job_stream` over a
shared `catalog/` work folder (`data=catalog`, `carry=catalog`, `expected=expected/<JOB>`),
passing `engine.suite_engine.ENGINE`, configured `signs` (invalid `[app] signs` exits `2`),
DB2/IMS paths (`ddl`, `db_seed`, `dbd`, `psb`, `ims_data` — carrying `.lucille-mock-db2.sqlite`
and `.lucille-mock-ims/<DBD>.seg` across jobs and excluding internal carry artifacts from
`new_datasets`), stubs, mocks, and probes:

- `--record` (`generate_inputs=True`) generates missing `"lines"` inputs and stages inputs
  into `catalog/` via `_stage_app_inputs`, clears each `expected/<JOB>/`, and copies newly
  generated inputs back to the app's inputs folder via `_collect_generated_inputs` and
  `catalog_file` so later compare runs read identical records.
- A job with gaps does not halt later jobs (missing downstream datasets gap their readers).
- Report carries per-job results plus `name`, `new_datasets`, `generated_inputs`,
  `first_failure`, `degraded_jobs` (under `--allow-degraded`), `execution_path` (under
  `--trace DIR`), and `verdict` (`incomplete` > `failed` > `passed`/`recorded`). Exit codes:
  `0` passed/recorded, `1` failed, `3` (`INCOMPLETE`).

## `app diff` and `--hook`

```
lu mock app diff [ROOT] [--base REF] [--inputs DIR] [--order JOB,JOB,...]
  [--all-jobs] [--hook] [--format text|json]
```

`cli/commands/app.py::_cmd_app_diff` -> `src/lucille/mock/jobstream/app_diff.py`
(`app_diff`, `format_app_diff`) and `src/lucille/mock/jobstream/app_reach.py`:

- **Base vs changed execution:** rejects `--base` starting with `-` (`git_revision`, exit `2`)
  and unknown `--order` jobs (`OrderError`, exit `2`, on both reached and full-map paths).
  Copies the git repo (with `.git`) to `scratch/new`, maps the app if no `app.toml` exists
  (default inputs folder: `--inputs`, else first of `app/inputs`, `data`, `inputs`), copies
  `new` to `base`, and runs `restore_base` (`git checkout --no-overlay -q BASE -- .` using a
  private `GIT_INDEX_FILE` so `git worktree` staged state is untouched; untracked files,
  `app.toml`, and inputs folder are kept identical across both trees). Runs
  `run_application(record=True)` in `base`, shares any newly generated placeholder inputs
  (`_share_generated_inputs`) into `new`, copies `base`'s expected folder into `new`, and
  runs the comparison.
- **Reachability pruning (`jobstream/app_reach.py`, unless `--all-jobs`):**
  1. Name closure (`reached_members`): changed files plus any member whose uppercased text
     contains a reached file name, stem, or `PROGRAM-ID` as a whole word (covering `COPY`,
     `CALL`, `EXEC PGM=`, `EXEC PROC`, DD members, DDL, DBD, and PSB without full parsing).
  2. Dataset & DB closure (`dataset_closure`): downstream jobs reading/writing datasets or
     DB2/IMS resources (`db_reads`/`db_writes`) written by reached jobs (`LIB(MEMBER)` as
     `LIB`), plus upstream `AppJob.after` prerequisites.
  3. Without `app.toml`, uses a 3-stage map (`_reached_job_files`): light map of all jobs
     (`map_application(light=True)`, DISP-only) -> accurate mock-free map of `sharing_jobs`
     (`only_jobs=`) -> full mocked map of `reached_jobs`. Changes to `app.toml`, inputs,
     `ddl`, `db_seed`, or `ims_data` reach every job (`reached_jobs` returns `None`);
     unreached changes run nothing (`AppDiff.unreached`, naming `--all-jobs`).
- **Verdict & diagnostics:**
  - `differs` (`differing_datasets`): datasets whose *last* comparison is
    `differs`/`missing`/`new`, plus any differing GDG base name (each `(+1)` is distinct).
  - `restored` (`restored_datasets`): differed after an earlier job but matched again after
    a later job ("Not in that list").
  - `gaps`: `gap`/`abended`/`failed` steps tagged `"in both runs"`, `"at BASE only"`, or
    `"with the change only"`.
  - Reports a problem (`_nothing_ran`, exit `2`) when no step ran (distinguishing all-bypassed
    vs toolchain failure, listing gaps) or when changed program sources never executed
    (`_changed_programs`).
  - `format_app_diff` always prints differing datasets first, then restored, run summary,
    and gaps (truncating secondary lists under `list_lines=HOOK_LIST_LINES` = 15, never the
    answer).
- **Claude Code `UserPromptSubmit` hook (`--hook`):** wired in `plugin_hooks/hooks.json`
  (disabled via `LUCILLE_MOCK_APP_DIFF_HOOK=off`). Silent unless the prompt matches
  `asks_about_datasets`, git has `changed_sources`, and `ROOT` has `job_members`. Extracts
  job order from the longest 3+ uppercase comma-separated list in the prompt
  (`order_from_text`). Caches results in `$(git rev-parse --absolute-git-dir)/mockymock/app-diff.json`
  keyed by `change_fingerprint`. Enforces `DIFF_HOOK_BUDGET` (120s, override via
  `LUCILLE_HOOK_BUDGET`, `0`/`off` disables; on timeout prints `_out_of_time`, removes
  scratch, and exits `0`). Any internal exception exits `0` silently.

## Real data (`--data`), mainframe signs (`--signs`), and `--mask-pii`

`src/lucille/mock/jobstream/signs.py`, `src/lucille/mock/jobstream/real_data.py`, and
`src/lucille/mock/jobstream/linked_inputs.py`:

- **Mainframe signs (`--signs native|mainframe`):** `run --signs mainframe` passes
  `compile_source(mainframe_signs=True)`; `job` and `app run` propagate it to COBOL steps
  (`runner._sign_flags`). Generated layout inputs, scenario inputs, and probes convert
  zoned signed non-`SIGN SEPARATE` fields via `signs.to_mainframe`. When `app init` omits
  `--signs`, `signs.detect_mainframe_signs` or EBCDIC conversions auto-select
  `signs = "mainframe"` (preserved across `app init --force` on the same inputs folder) and
  normalize other init-written inputs via `real_data.normalize_signs` (never touching
  user-placed files).
- **Real-data import (`app init --data DIR`, repeatable):** runs before synthetic generation
  for outside datasets lacking an inputs file (`generate = "file"`):
  - With a resolved COBOL 01 reader layout (`resolve_reader_record`): `convert_real_input`
    decodes EBCDIC (`COMP-3`/binary included) via `lucille.cobol.api.RecordDecoder`, runs
    `classify_view_fields` for PII, and re-encodes to GnuCOBOL ASCII (`CONVERTED_LAYOUT`).
    Decode errors/trailing bytes (`REFUSED_DECODE`) or ambiguous `REDEFINES` without
    `[[input]] view = "..."` (`REFUSED_VIEW`) fail closed without writing. ASCII newline-ended
    text files (`utilities.line_framed`, dropping CR) copy directly (or decode/rewrite
    line-by-line under `--mask-pii`).
  - Without a reader layout: falls back to CP037 text (`CONVERTED`), refusing binary bytes
    (`holds_binary` / `REFUSED`).
  - Provenance tracking: `app init` stamps each written file's SHA-256 (`sha256`, `masked`,
    `view`) in `app.toml` (`_stamp_inputs`). On `--force` over the same inputs folder,
    `_replaced_inputs` reuses views, retries `view_retry` datasets, and only overwrites/removes
    files whose digest still matches what init wrote (user-edited or foreign-cased files
    `_foreign_variants` are never modified).
- **`--mask-pii` guarantees:**
  - Refuses datasets with no reader layout (never copies unmasked).
  - Stops before writing (`_refuse_unmasked_without_data`) if `--data` is omitted while
    prior unmasked init-written copies remain; removes stale unmasked copies on refusal or
    missing `--data` source (leaving `--data` untouched).
  - Masks all fields classified as PII across *any* `REDEFINES` view (`classify_view_fields`),
    while preserving bytes belonging to the reader's `RECORD KEY` (`real_files.key_range`)
    and cross-file `linked_inputs.link_spans` where *both* ends have real files
    (`app._kept_spans`). Text fields partially overlapping key bytes are masked with only
    key characters restored (`_partly_protected`); packed/binary key fields stay whole.

## Subsetting (`--subset N`) and key-linked synthetic inputs

- **Referential subsetting (`--subset N`, `real_data.subset_linked_inputs`,
  `linked_inputs.apply_real_subset`):** cuts newly imported target/unlinked files to `N`
  records (line-based for text; sized by `max(length, lrecl)` for fixed records, comparing
  link keys on record bodies) and iteratively filters referencing files to records whose
  targets remain. Pre-existing inputs are read-only and transitively pin (`real_data._pinned`)
  referenced records beyond `N`. A failed scan cuts nothing and adds a note.
- **Key-linked synthetic inputs (`linked_inputs.write_linked_inputs`):** for remaining
  unpopulated datasets sharing cross-file keys in a scratch scan DB (closed before cleanup
  on Windows), calls `lucille.scan.api.build_testdata(charset=Charset.ASCII)` (`generate =
  "linked"`) before falling back to per-program scenarios. Only links where both ends are
  being generated participate; all-or-nothing per linked set.
- **Atomic multi-file publish (`real_data.publish_together`):** stages every shrinking or
  linked file beside its target, backs up replaced files via hard link (`_set_aside`), and
  rolls back on failure (`_put_back`; unrecoverable backups stay as `*.lucille-backup`).
