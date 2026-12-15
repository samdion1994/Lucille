---
type: concept
title: CLI Reference
description: lu jcl CLI usage — a single FILE (or DIR) + positional-query interface (not subcommands), implemented in src/lucille/jcl/cli.py — plus the lu jcl lint script.
timestamp: 2026-11-27T00:00:00Z
tags: [cli, api, lu jcl]
---

# CLI Reference

The `lu jcl` CLI is the command-line interface for the `lucille.jcl` package, installed as the `lu jcl` entry point (`src/lucille/jcl/cli.py:main()`, argument parsing in `_build_arg_parser()`). It is **not** a subcommand-based CLI (no `argparse` subparsers) — the first positional argument is always the JCL `FILE`, and an optional second positional `query` token selects the view.

## Entry Point

`lucille.jcl.api.main(argv, prog="lu jcl")` (`src/lucille/jcl/entry.py`) is the whole `lu jcl` command line. It reads the verb words itself (the longest match of `entry.VERBS`) and runs the command behind them with `prog` = `<prog> <verb words>`, so usage lines read `usage: lu jcl analyze steps`:

| Verb | Runs |
|------|------|
| `parse` | `FILE --json` (`parse --json-schema` prints the schema) |
| `analyze` (`show`: the older spelling of the same command, still routed, not listed) | `FILE [QUERY]` (job summary, or `STEP` / `STEP.DD` / `DD`) |
| `analyze steps|procs|detect|metrics|datasets|sql|paths|lineage` | `FILE <same word> [QUERY]` |
| `analyze utilities` | `FILE analyze [STEP]` |
| `lint` | `checks.lint_main` (`--list-rules` lists the rules) |
| `check syntax` | `FILE --validate` |
| `deps` | `deps.deps_main`: `FILE... [--format json] [-o FILE] [--indent N] [--proc-path DIR]`, one JSON object for one file, a list for several; a missing or unparsable file exits 2. Keys: `file`, `job`, `programs`, `procedures`, `steps`, `unresolved_procedures`, `warnings`, `program_references`, `launched_programs`. A launcher step (IKJEFT01/1A/1B, DFSRRC00/02, BPXBATCH) also runs what `step_launched_programs` reads, as `lu scan` records it (#557): `RUN PROGRAM(x)` / `CALL x` in its TSO commands (in-stream `SYSTSIN` or `PARM`), the second `PARM` field of an IMS `BMP` / `DLI` / `DBB` region (none for `MSG` / `IFP`), `PGM x` of BPXBATCH (`PARM` or in-stream `STDPARM`). Those programs go in `programs` beside the launcher, PROC steps included (after expansion, so a symbolic `PARM` and a `PROCSTEP.SYSTSIN` override count). Each find is in `launched_programs` (`step`, `launcher`, `program`, `via`: `RUN PROGRAM` / `CALL` / `EXEC` / `PARM` / `PGM`, `kind`: `program` or `exec`); a REXX exec or CLIST (`%x`, `EX lib(x)`) is listed there with `kind: exec` but stays out of `programs`. An IMS `PARM` symbol left unresolved (`&MBR`) and a BPXBATCH path whose last part is no member name (`my-tool`) are left out, as scan leaves them. A TSO step whose `SYSTSIN` names a dataset (not read; `DUMMY`, `NULLFILE`, a temporary `&&` dataset, a backward reference and in-stream data, even empty, name none) and that runs nothing else known gets a `warnings` entry (`step T3: IKJEFT01 reads its TSO commands from PROD.CNTL(PAYCMD); the programs they run are unknown`), the case scan's `batch_job` marks `tso_commands_unread`. `tests/jcl/unit/test_deps_launched_programs_557.py`; scan agreement in `tests/scan/test_scan_deps_launched_programs_557.py`. A step that runs a backward reference, `EXEC PGM=*.STEP.DD` or `*.STEP.PROCSTEP.DD` (the bundled `IGYWCLG`'s `GO` step runs `*.LKED.SYSLMOD`), is resolved against the earlier steps' DDs as `lu scan` does (in a step expanded from a PROC, `STEP` is first a step of the same call: `CLG.GO` finds `CLG.LKED`; a job step never finds a PROC's step). The resolution is `resolve_backward_reference`, so a DD whose DSN is itself a backward reference (`//OUT DD DSN=*.LKED.SYSLMOD`, then `PGM=*.COPY.OUT`) is followed to the dataset at the end of the chain. The member of the dataset the DD names goes in `programs` (`&&GOSET(GO)` runs `GO`). Each reference is in `program_references` (`step`, `reference`, `dataset`, `program`). One that names no earlier DD with a dataset, or a dataset without a member, has `program: null`, stays out of `programs` and gets a `warnings` entry (`step GO: PGM=*.LINK.SYSLMOD names ...; its program is unknown`); the exit code is still 0. `steps[].program` keeps the reference as coded (#437) |

Flags and `FILE` may come in any order after the verb words (`analyze steps --profile --profile-top-n 5 FILE` works; `cli.run_query` parses with `parse_intermixed_args`). No verb prints the verb list and returns 2, `--help` returns 0, an unknown verb returns 2. `check` alone (the first word of `check syntax`, `_group()`, #414) lists the verbs under it the same way; anything else after it is an unknown verb. `main` turns argparse's `SystemExit` into its return value. `api.command_help()` gives each verb's one-line help. `lu jcl analyze programs` is a cobol command and stays with the `lucille` controller. `python -m lucille.jcl` (`cli.main`) keeps the `FILE [QUERY]` form below.

## Usage

```bash
lu jcl analyze FILE                          # Show job summary (FILE "-" reads stdin)
lu jcl analyze steps FILE                    # List all steps
lu jcl analyze procs FILE [PROCNAME]         # List/detail procedures
lu jcl analyze procs FILE --explode          # Show procedure expansion audit
lu jcl analyze procs FILE --list-available   # List PROCs in --proc-path libraries
lu jcl analyze FILE STEP                     # Show step details
lu jcl analyze FILE STEP.DDNAME              # Show a specific DD statement
lu jcl analyze FILE DDNAME                   # Show all DDs with that name across steps
lu jcl parse FILE                   # Full parse result as JSON
lu jcl analyze --validate FILE               # Validate the JCL (structural)
lu jcl analyze detect FILE                   # Detect file type (JCL/PROC/UNKNOWN)
lu jcl analyze metrics FILE                  # Structural metrics for the job
lu jcl lint FILE [--format sarif]    # Run lint rules against the job
lu jcl lint --list-rules                   # List all available lint rule codes (no FILE needed)
lu jcl parse --json-schema                 # JSON Schema of the --json document (no FILE needed)
lu jcl analyze datasets FILE                 # Dataset lifecycle analysis
lu jcl analyze sql FILE                      # SQL/DB2 detection
lu jcl analyze utilities FILE [STEPNAME]       # Program profile analysis
lu jcl analyze paths FILE                    # RC feasibility path analysis
lu jcl analyze DIR [lineage] [dot|mermaid]   # Cross-job dataset lineage of a directory of jobs
lu jcl lint DIR [--format sarif]     # Lint every job of a directory
lu jcl analyze --validate DIR [--format sarif] # Validate every file of a directory
lu jcl lint PATH... [--format text|json|sarif] [-o FILE]   # Lint files/dirs (CI, pre-commit)
lu jcl deps FILE... [-o FILE] [--indent N] [--proc-path DIR] # Programs (inside PROCs too) and PROCs each job runs (JSON)
```

## Query Token (`steps` / `procs` / `detect` / `metrics` / `lint` / `datasets` / `sql` / `analyze` / `paths`)

`FILE` is always read as a file (`pathlib.Path(FILE)`, or stdin when it is `-`, decoded like a file, #132), unless it is a directory (see Directory Mode below), so the "a `str` is always content" rule of `parse_jcl` does not affect the CLI. A missing file prints `<prog>: error: file not found: <FILE>` to stderr and exits 2; any other OS error, such as an unreadable file, prints `<prog>: error: <message>` and exits 2. `--validate` is handled before any query token and before `detect`.

These are not argparse subcommands — `_run_query()` matches them case-insensitively against the first positional `query` token (the simple views through the `_JOB_QUERIES` table). `detect` is checked before parsing the file (no parse needed); the rest run after `parse_jcl()` (and after `--explode`, if given).

A token that is, **exactly as typed**, the name of a step or DD in the job wins over the query word (#133): JCL names are uppercase, so `lu jcl analyze FILE SQL` shows a step or DD named `SQL` when there is one, while `sql` is always the SQL query. An uppercase word that names nothing in the job still runs the query (`STEPS` lists the steps). For `DETECT` the file is parsed quietly to find out; a file that does not parse runs `detect`.

A bare step name (`lu jcl analyze FILE PAYSTEP`) or `STEP.DDNAME` falls through to step/DD lookup: the whole token is tried as a step name first (so exploded names like `CALL.PS` work with `--explode`), then — if it contains a dot — split on the **last** dot into step and DD (`CALL.PS.SYSIN`), else searched as a DD name across all steps.

`paths` prints `compute_feasible_paths` findings (unreachable / always skipped / contradictory / duplicate IF branches), then a `Not analysed:` section listing any IF whose search exceeded `rc_analysis.MAX_COMBINATIONS` (or, from the API with `include_abends=False`, that tests `RUN` / `ABEND`) (also printed after `(no feasibility issues found)`, since an unanalysed condition is not a finding). `--json` adds an `unanalysed_conditions` list of `[condition, reason]` pairs (#65).

Exit codes follow `lucille.core.exit_codes`, as in every `lucille` language:

| Exit | When |
|------|------|
| 0 (`OK`) | Ran to completion with nothing to report: no finding at or above `--fail-on`, no lifecycle violation (`datasets`), no SQL (`sql`), every file of a directory parsed (`lineage`). `paths`, `metrics`, `analyze`, `detect`, `steps`, `procs` and the step / DD views always exit 0 once they print |
| 1 (`FINDINGS`) | Output was printed and something was found: `lint` / `DIR lint` / `lu jcl lint` findings at or above `--fail-on` (`--fail-on`, else the config's `fail-on`, else `warning`; a file that does not parse is a `JCL-PARSE-000` ERROR finding); `--validate` / `check syntax` findings at or above `--fail-on` (default `warning`); `datasets` lifecycle violations; `sql` steps with SQL; `DIR lineage` when some files did not parse (the lineage of the rest is printed, the files are listed as `Not parsed:`, on stderr for `dot` / `mermaid`) |
| 2 (`USAGE`) | Nothing useful printed: argparse usage errors; a missing or unreadable `FILE` or path; a parse error (`<prog>: error: parse error: ...`) or `--explode` error (`<prog>: error: explosion error: ...`) of the one file read; a step, DD, `STEP.DDNAME`, `procs PROCNAME` or `analyze STEPNAME` the job does not have (`<prog>: error: step not found: X`, `... no step or DD named 'X' found`); an unreadable lint configuration; `--list-available` without `--proc-path`; a directory or glob with no files; an empty or absolute `--glob` (#147); an unwritable `-o` (`checks.emit_or_error`); `deps` when any file is missing or does not parse |

A JCL parse either succeeds or raises: `job.warnings` (unresolved symbols, an unclosed in-stream data set, ...) are notes and do not change the exit code.

Flags may appear anywhere, including between `FILE` and the query (`lu jcl parse FILE steps`); the CLI uses `parse_intermixed_args`.

## Directory Mode (`lineage`, `lint`, `--validate`)

When `FILE` is a directory, the default query is `lineage`: the CLI runs `load_job_stream(DIR, --glob, proc_base_path=--proc-path, exclude=--exclude, extensions=--extensions)` and prints the cross-job lineage: the jobs read, the PROC members found (`PROC members (used to explode the jobs): ...`, #144), files that did not parse, jobs left unexploded, the run order, jobs a dependency cycle keeps out of it, each producer → consumer dependency with its datasets, external inputs and final outputs, then `Note: ` + `LINEAGE_NOTE` (the `note` key of the JSON): readers and writers come from each DD's DISP and the utility control cards, not from what a program does with the file, so a file a program writes under `DISP=SHR` is listed as read; `lu cobol analyze dataset-users DSN` reads the programs. `lineage dot` / `lineage mermaid` (or just `dot` / `mermaid`) print the job graph instead, and `--json` prints `JobStream.to_dict()` merged with `LineageReport.to_dict()` (`job_names`, `procedures`, `errors`, `warnings`, `jobs`, `run_order`, `cycles`, `dependencies`, `external_inputs`, `final_outputs`, `datasets`). Exit 2 with `<prog>: error: ...` on stderr for a query other than `lineage` / `lint` (or `--validate` combined with a query), an unknown graph format, or a directory with no parseable job. Jobs are always exploded for lineage (`--explode` is implied).

Lint findings include `JCL-VALID-000` (the errors of the basic validation: JCL the system would reject, read with the run's `--proc-path` and silenced by `jcl-lint: disable` comments like a rule; see validation.md). An error rejecting a name or value as invalid (`Invalid ... 'X'`, `PGM=X on step S is not a valid program name`, X up to ` on step`, spaces of a quoted value included) whose rejected text holds a template placeholder (`checks.TEMPLATE_PLACEHOLDER`, `@name@`) is a WARNING instead (any other error, such as PGM= and PROC= on one step, stays one, whatever the step is called), with a note naming `[preprocess]` (#197). Lint parses each file once for the basic and structure levels (`validate_jcl_levels`). `DIR lint` lints every job `load_job_stream(DIR, --glob, explode=--explode, proc_base_path=--proc-path)` finds and every PROC member it lists (each member's PROC body steps, named `PROC.step`; a member with no `PROC` statement too, #149); a file that does not parse is one `JCL-PARSE-000` ERROR finding) and prints `FILE:LINE: SEVERITY [CODE] message` per finding (sorted by line), then `N finding(s) in M of K file(s)`, or `OK - no lint findings.`; `--json` prints `{"files": {path: [finding, ...]}, "count": N}` and `--format sarif` one SARIF run whose results carry each file's path as `artifactLocation.uri`. Exit codes as for `FILE lint`; no job found is exit 2. `DIR --validate` runs `validate_jcl` on every file `--glob` matches (hidden files skipped) with the same three output forms; a binary file or text with no `//` record is one ERROR, not one per line (see [advanced/validation](../advanced/validation.md#strict-parse-fallback)). Exit 1 if a finding reaches `--fail-on` (default warning); 2 if no file matches. A parse-failure message in `DIR lint` / `lu jcl lint` output has non-printable characters replaced by `?` and is cut at 160 characters.

## Lint configuration and suppressions

`lint` (file or directory) and `lu jcl lint` read the `[jcl.lint]` table of the nearest `lucille.toml` (or `[tool.lucille.jcl.lint]` of a `pyproject.toml`) that has one, looking from the linted path (stdin: the working directory) up through its parents; `--config FILE` names a file instead (`--no-config`: none, the defaults) (a `pyproject.toml` contributes its table, any other file is the table itself). Keys: `select` / `ignore` (code lists), `severity` (table of code = `info` / `warning` / `error`), `critical-datasets` (JCL-LINT-003 patterns), `system-hlqs` (HLQs JCL-LINT-001 leaves alone, replacing the default list; a trailing `*` matches a prefix) and `fail-on`. `fail-on` also takes `never`; the default is `warning`. An unknown key or bad value is exit 2 with `<prog>: error: ...`. On Python 3.10 reading TOML needs `tomli`. API: `lucille.jcl.lint.load_lint_config()`, `find_lint_config()`, `lint_config_from_mapping()`.

A comment record `//* jcl-lint: disable=CODE[,CODE...]` suppresses those codes on the next statement (the next `//` record that is not a comment); `//* jcl-lint: disable-file=CODE,...` suppresses them in the whole file; `all` stands for every code. Codes are split on commas with or without blanks around them (`disable=JCL-LINT-001, JCL-LINT-002`); a blank after a code ends the list, and columns 73-80 are ignored. A `//*` record inside in-stream data (`DD *`, `DD DATA`, `DLM=`) is data and never a directive. Matching is by line number, so only the records of the linted file count (not an INCLUDE member's or a PROC's). With `--explode`, a finding in a step brought in from a PROC library member (or a builtin template) is reported on the line of the EXEC that calls it, so a directive before that EXEC covers it; a DD the call overrides or adds keeps its own line. API: `lint_job(job, config, source=text)`, `lucille.jcl.lint.parse_suppressions()`.

## `lu jcl lint`

`lu jcl lint PATH...` (routed to `lucille.jcl.checks:lint_main`) lints any number of files and directories in one run, as pre-commit and CI need: `--format text|json|sarif` / `--json` (same shapes as `DIR lint`), `--output/-o FILE`, `--indent`, `--glob` / `--exclude` / `--extensions` (directories), `--config` / `--no-config`, `--fail-on` (default: the config's, else warning), `--select CODES` / `--ignore CODES` (comma-separated, repeatable; `--ignore` adds to the config's), `--min-severity`, `--explode`, `--proc-path`. Exit 0 / 1 as for `lint`; 2 for an unusable config, a missing path, or a glob that matches nothing (so a misconfigured CI run cannot pass silently). The repository ships a pre-commit hook (the root `.pre-commit-hooks.yaml`, id `jcl-lint`) and a composite GitHub Action (the root `actions/jcl-lint/action.yml`: runs `actions/setup-python` with its `python-version` input, default `3.12` (empty uses the runner's `python3`, which must be 3.11 or later, else the step stops with an error naming the input, #152), installs the action's own checkout into a venv, writes SARIF, uploads it with `github/codeql-action/upload-sarif`, fails on findings at `fail-on`, default `warning`).

## Flags

The shared flags come from `lucille.core.cli_flags` (see `.okf/core/cli-flags.md`), so they read as in every other `lucille` language: `--format`/`--json`/`-o`/`--indent` (`add_output`), `--fail-on` (`add_fail_on`), `--select`/`--ignore`/`--min-severity` (`add_rule_selection`), `--config`/`--no-config` (`add_config`), `--glob`/`--exclude`/`--extensions` (`add_discovery`, with jcl's glob meaning), `--proc-path` (`add_search_path`) and `--profile*` (`add_profile`). A usage, file or parse error is one stderr line `<prog>: error: <message>` (`usage_error`) and exit 2, where `<prog>` is the command typed (`lu jcl analyze steps`).

| Flag | Description |
|------|-------------|
| `--format text\|json\|sarif` | Output format, default `text`; `sarif` applies to `lint` and `--validate` (file or directory) |
| `--json` | Same as `--format json` (permanent alias; cannot be combined with `--format`) |
| `-o/--output FILE` | Write what would go to stdout (any view, text or JSON) to FILE instead, creating its directories (`core.output.emit`) |
| `--indent N` | JSON indentation (default 2; 0 prints one line). All JSON goes through `core.output.emit` |
| `--validate` | `validate_jcl(path, level="structure", proc_base_path=<--proc-path>)`; prints every finding (including `job.validate()` findings, #57), or `OK - no errors found.` when there are none. Exits 1 when a finding reaches `--fail-on` (default **warning**: a duplicate step name or a PROC not found fails; `--fail-on error` lets warnings pass). With `--json`, `valid` is false only when an ERROR is reported. Without `--proc-path`, `JCL_PROCLIB_PATH` applies (#129) |
| `--explode` | Expand procedure calls (`job.explode()`) before displaying |
| `--proc-path DIR` | Base path for external PROC libraries and INCLUDE members (enables `enable_external_procs`); used by the parse and by `--validate`. Repeatable (`add_search_path`): several base directories are searched in the order given, the first match wins; each library of the search order (JCLLIB ORDER, then `SYS1.PROCLIB`) is looked up under every base before the next library, and INCLUDE members the same way (`utils.proc_base_paths`). Without it the parse runs with `enable_external_procs=False`, so no external PROC is loaded and `JCL_PROCLIB_PATH` is not read (unlike `--validate`). The parse already loads every PROC the job calls from it (`procs` lists them `[external]`, and a bundled template from `builtin_procs` `[builtin]`); when none is listed, `procs` notes which called PROCs were not found there, or that the job calls none |
| `--list-available` | With `procs`: list PROCs found under `--proc-path` (requires `--proc-path`) |
| `--lint-list` | List all registered lint rule codes + descriptions, then exit (no FILE required) |
| `--config FILE` / `--no-config` | Lint configuration file (default: the nearest `lucille.toml` with `[jcl.lint]`, or `pyproject.toml` with `[tool.lucille.jcl.lint]`); `--no-config` reads none. The two cannot be combined |
| `--fail-on error\|warning\|info\|never` | Lowest severity that exits 1. For `lint`: `--fail-on`, else the config's `fail-on`, else **warning**; for `--validate`: `--fail-on`, else **warning**. `never` always exits 0 on findings |
| `--select CODES` / `--ignore CODES` | `lint`: run only / skip these rule codes (comma-separated, repeatable, any case; `--ignore` adds to the config's `ignore`) |
| `--min-severity SEV` | `lint`: drop findings below SEV from the output and the exit code (default info) |
| `--glob PATTERN` | Directory mode: the files of `DIR` to read, a `Path.glob` pattern (default `*`; `'**/*.jcl'` recurses). Repeatable: the files any pattern matches (`utils.glob_files`). A pattern must be relative to `DIR`: an empty or absolute one is a usage error, exit 2 (#147) |
| `--exclude PATTERN` | Directory mode: skip files whose path relative to `DIR`, or name, matches PATTERN (`fnmatch`; repeatable) |
| `--extensions EXTS` | Directory mode: keep only files with one of these suffixes (comma-separated, any case) |
| `--json-schema` | Print `JOB_JSON_SCHEMA`, the JSON Schema of the no-query `--json` document, then exit (no FILE required). The `--json` output of the `steps`, `procs`, step and DD queries uses the same `step` / `procedure` / `dd` shapes as the schema's `$defs` |
| `--profile` | Profile the parse. Text output is followed by a `Profiling:` block (wall clock, CPU from `os.times()`, peak memory, a `Note:` per caveat, the `.prof` path, top functions); every `--json` view gains a `profiling` key, and a view whose JSON is a list (`steps`, a DD name) is wrapped as `{"result": [...], "profiling": {...}}` (#131). Peak memory is reset on entry, so it is the peak within the parse even when `tracemalloc` was already running |
| `--profile-top-n N` | Number of top functions in profiling output (default 20) |
| `--profile-output FILE` | Write raw cProfile binary to FILE (`.prof` file); requires `--profile` (usage error, exit 2, without it) |
| `--version` | Print `lu jcl analyze <__version__>` and exit |

`lu jcl` has **no** `--strict` flag. There is no `--format github`: `lucille.core.output` has no GitHub annotation writer yet.

**Help and first-run behaviour.** `--help` prints the query words, examples,
exit codes and where defaults come from (`_HELP_EPILOG`); a bare `lu jcl`
prints the same and exits 2. A query that names no step or DD prints
`<prog>: error: no step or DD named 'X' found` (exit 2) and adds a hint from
`_not_found_hint`: a close query word (`stpes` → `Did you mean the query
'steps'?`) or close step/DD names (`STP1` → `Did you mean: STEP1?`); an
uppercase query tries names first, a lowercase one query words first.

# Citations

[1] [api/public-api.md](public-api.md) — importable Python API (Tier 1/2/3 tables)
[2] [core/parsing-pipeline.md](../core/parsing-pipeline.md) — what the CLI drives under the hood

## lineage over several folders, utilities on a file

`lu jcl analyze DIR lineage DIR2 ...` builds one lineage over the jobs of
every folder (ids prefixed by folder), so a dataset written in one folder and
read in another keeps its edge. `lu jcl analyze FILE utilities` works as the
help lists it (the same as `analyze` on a file).

2026-12-09 (bug hunt 1209): a file holding several jobs (a multi-job deck) is linted, analysed and listed in `deps` job by job (`deck.deck_parts`, `checks._lint_deck`, `cli._run_deck`, `deps._deck_deps`); before, every job after the first was lost.

CodeRabbit on PR 140 (2026-12-09): Multi-job decks: `lu jcl lint` on a folder lints each deck job with its own chunk text and file-relative lines; whole-file `lucille: disable-file` directives before the first JOB apply to every job; `--format sarif` writes one SARIF log for the deck with the deck's own path. `deps` parses deck jobs with the PROC search options.

CodeRabbit on PR 140, second review (2026-12-09): Folder lint groups deck jobs by `JobStream.deck_jobs` (not by a '#' in the key, so `PAY#1.jcl` is one job); `validate --format sarif` on a deck merges each job's rule table and remaps `ruleIndex`, with deck lines and the deck's URI.

CodeRabbit on PR 140, third review (2026-12-09): Folder lint of a deck lints the preamble PROC bodies only with the first job (offset 0); later jobs skip them (`JobStream.deck_preambles`), so a preamble finding is reported once, at its deck line.

Second 2026-12-09 bug hunt, complexity ratchet (refactor only, no behaviour change): `_print_lineage` prints the run order through `_print_run_order`.

CodeRabbit on PR 142 (2026-12-09): `--validate` on a deck checks the bodies of the PROCs coded before the first JOB card once, as a job of their own (`_preamble_errors`), before it drops the jobs' "not found" for them; the source is read once (a piped `/dev/stdin` works), and the preamble ends at the scanner's first JOB card (`//FAKE JOB` in DD DATA is data). Multi-folder lineage keeps `JCL_PROCLIB_PATH` ahead of the other folders when `--proc-path` is absent, and merges each folder's `submitted_by` and `deck_jobs` under the folder prefix.

2026-12-10 (bug hunt 1210): `deps._command_dataset` checks `dd.is_dummy` so `//SYSTSIN DD DUMMY,DSN=...` emits no false unread-commands warning. `cli._is_step_or_dd_name` keeps exact-case step matching independently of case-insensitive `Job.get_step()`.

2026-12-12 (bug hunt 1212): `DIR lineage` / `DIR lint` say when a folder holds no job but its subfolders hold files (`--glob '**/*'`, `cli._subfolder_hint`). A single-file analysis (and `--explode`) reads control cards kept in a library member (`SYSIN DD DSN=PROD.CTL(SORTC)`) from the file's folder and its sibling control folders (`ctl/`, `cntl/`, `parmlib/`...: `control_members.control_roots`). `analyze datasets` shows the events of IEHPROGM, TSO, ADRDSSU, FTP and BPXBATCH commands (`IEHPROGM SCRATCH`, `TSO RENAME`; `command_uses.command_label`), not only IDCAMS's.

2026-12-13 (PR 152 review): `lu jcl lineage` over several folders merges `JobStream.more_submitters` too.

2026-12-13 (bug hunt 1213): `analyze datasets` labels DISP deletes (`DELETE`), and the IDCAMS notes name EXPORT/IMPORT.
