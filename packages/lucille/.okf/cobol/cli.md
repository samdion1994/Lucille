---
type: Module
title: CLI
description: lu cobol command-line interface — every subcommand with their flags and defaults, exit codes, output identification, shared flags, and the lucille.toml project config (src/lucille/cobol/cli/, src/lucille/cobol/config/, __main__.py).
tags: [cli, command-line, subcommands, output-identification, cobol-yml, project-config]
timestamp: 2026-11-18T00:00:00Z
---

# CLI

The `lu cobol` command: <!-- okf:gen cli-subcommand-count -->57<!-- /okf:gen --> subcommands that parse, tokenize, preprocess,
expand, analyze, generate/decode/compare record data for, and graph COBOL
(plus one for JCL and one for the LE catalogue), all built with `argparse`
(top-level parser in `src/lucille/cobol/cli/parse.py`, subcommands in
`src/lucille/cobol/cli/commands/`), and the `lucille.toml` project config every
subcommand reads. Start with the [subcommand reference](#subcommand-reference)
table (every flag and default), then [Exit codes](#exit-codes) and
[Shared flags](#shared-flags); per-subcommand behaviour follows by family.

## Contents

* [Entry points and `main()`](#entry-points-and-main) · [Subcommand reference](#subcommand-reference) · [Exit codes](#exit-codes) · [Output format](#output-format) · [Output identification](#output-identification)
* [Project config file (`lucille.toml`)](#project-config-file-lucilletoml) — discovery, precedence, the `[cobol]` tables, `config`
* [Shared flags](#shared-flags) — `--error-recovery`, `--copybook-path`/`--define`, `--source-format`/`--debug-lines`, `--program`, origin stamping, profiling
* [Parsing subcommands](#parsing-subcommands) · [Record data subcommands](#record-data-subcommands) · [gen-fixtures](#gen-fixtures)
* [Single-file analyzers](#single-file-analyzers) · [lint](#lint) · [scan](#scan) · [lineage / field-impact](#lineage--field-impact)
* [diff, codebase-graph, copybook-impact, jcl, le-info](#diff-codebase-graph-copybook-impact-jcl-le-info) · [check](#check) · [unused](#unused) · [ask, init and the question subcommands](#ask-init-and-the-question-subcommands) · [IO coverage tools](#io-coverage-tools-srclucillecobolclicoveragepy) · [See also](#see-also)

## Entry points and `main()`

All entry points reach `lucille.cobol.cli.parse.main`: the `lu cobol`
console script (`[project.scripts]` → `lucille.cobol.cli:main`, which
`cli/__init__.py` re-exports), `python -m lucille.cobol` (`__main__.py`), and
`python -m lucille.cobol.cli.parse` (a `__main__` guard). `python -m lucille.cobol` (`parse.main`) runs under `lucille.core.interrupt.guard`: Ctrl+C exits 130 and SIGTERM 143 with one line, after the clean-ups. `python -m
lucille.cobol.cli.coverage` is a **separate** program (see
[IO coverage tools](#io-coverage-tools-srclucillecobolclicoveragepy)).

**`lucille.cobol.api.main(argv, prog="lu cobol") -> int`** (`cli/entry.py`)
is `lu cobol` as a function: it reads the shared verb words, not cobol's
command names, and returns the exit code (a `SystemExit` inside becomes the
return value; `sys.argv` and `PROG_NAMES` are left alone). `cli/verbs.py`
holds the table: `VERBS` (`parse`, `preprocess`, `tokenize` (hidden),
`lint`, `deps`, `analyze` (= `health`), `analyze NAME` (`ANALYZE`),
`check NAME` (`CHECK`), `generate data|decode|fixtures`; the verbs in
`RETIRED` (`analyze dead-code|unused-variables|redundancy|slice|field-impact|le-info`,
`check recursion|move-types|linkage|sql-cics|widen`) still run but are hidden
from every help, and `lucille.cli.RETIRED` names the spelling that replaced
each on stderr, plus the `lucille`
verbs cobol owns: `config`, `ask`, `init`, `defs`, and the hidden `jcl` for
`lu jcl analyze programs`, also spelled `jcl analyze programs` so the
usage line the controller prints, `prog="lu"`, names the lucille verb),
matched longest first, and
`command_argv()` with the special forms: a `MODES` flag turns one command
into another (`unused --inside` is `redundancy`, `reach --all-paths` is
`field-impact`, `language-env --lookup` is `le-info`; `mode_argv()`, which
`cli/parse.py::run` applies too, so `python -m lucille.cobol` takes them); `parse` of several files, a
directory or `--jobs` is `batch` (`--jobs` becomes `--workers`),
`preprocess --expand` is `expand`, `analyze [NAME] --tree` is `scan
[--analyzer NAME]`. A verb's usage line is `{prog} {verb words}` (passed to
`parse.run(argv, prog_names)`); the `lucille` verbs are reached with
`prog="lu"`. No argument or `--help` prints the group help (exit 2 / 0),
an unknown verb exits 2. A first word that only starts longer verbs
(`check`, `generate`: `_group()`, #414) prints those verbs the same way
(exit 2 alone, 0 with `--help`); anything else after it is an unknown verb. `command_help()` is `{verb words: help}` of the
listed verbs, an analyzer's or check's taken from its subcommand.
`deps` (`commands/deps.py`, library `lucille.cobol.deps.deps(paths)`) prints
each file's static `calls`, `dynamic_calls`, `copybooks` and `parsed` as
JSON (one file: the object; `--indent`, default 2); a missing file exits 2.
`parse.main()` (cobol's command names from `sys.argv`, used by the console
script's controller and `python -m lucille.cobol`) runs the same
`parse.run(argv)`.

**Source:** `cli/parse.py` is the entry point only: `_SUBCOMMANDS`,
`_build_parser()` (adds every subcommand, in the order the reference table
below lists them) and `main()`. Each subcommand is a `_build_<name>_parser()`
plus a `_cmd_<name>()` in one module of `cli/commands/`:

| Module | Subcommands |
|---|---|
| `commands/source.py` | `parse` (and its AST `path` resolution), `batch`, `tokenize`, `preprocess`, `expand` |
| `commands/data.py` | `gen-data` (`--mask`), `decode` (`--redact`, REDEFINES- and `FILLER`-aware), `compare`, `gen-fixtures` (`--emit-test` / `--format cut`, resolving `PROGRAM` relative to `-o`), `gen-schema`, `convert` (rejects identical `-o`/`--report`, writes output atomically before `--report`, sets `records_written = 0` on `--strict` rejection) |
| `commands/analyze.py` | the single-file analyzers: the `ANALYZERS` table (flag set **A**) plus `unused-variables`, `program-flow`, `redundancy`, `business-rules`, `le-info` |
| `commands/lint.py` | `lint` (single/many files, baselines, GitHub/SARIF/summary output) |
| `commands/lineage.py` | `lineage`, `field-impact`, `widen-check`, `reach` |
| `commands/codebase.py` | `scan`, `diff`, `codebase-graph`, `copybook-impact`, `call-check`, `unused` |
| `commands/check.py` | `check` (change set from git, folder discovery, the baseline run) |
| `commands/definition_members.py` | the `--ddl` / `--psb` members `dclgen-check` and `ims-dli` read (`_load_ddl`, `_load_psb`) |
| `commands/project.py` | `config` (the MCP server is `lu mcp`, `lucille.mcp.api`) |
| `commands/deps.py` | `deps` (a verb of `lucille.cobol.api.main` only, not a subcommand of the parser) |

`cli/_format.py` adds `--format` / `--json` to every subcommand and
`cli/_render.py` renders any result as text (see
[Output format](#output-format)). `cli/_common.py` holds what they share: the common flag helpers
(`_add_copybook_args`, `_add_source_format_args`, ...), `_read_source`, the
parse-then-guard path (`_do_parse` → `_parse_result_or_fail` /
`_parse_or_fail`, `--program` selection), the output functions (`_json_out`,
`_emit_report`, `_identification`, `_text_out`, `_verbatim_out`) and `_fail`.
A command module imports from `_common`, never from another command module.
Also `cli/_project_config.py` (the `lucille.toml` → argv merge),
`cli/coverage.py`, `src/lucille/cobol/config/` (`project.py` schema + discovery).

`lu cobol --help` prints the subcommands grouped by task (`cli/_help.py`
`COMMAND_GROUPS`, listed flat by `grouped_command_names()`, rendered by
`TopLevelParser.format_help()` instead of
argparse's flat `{parse,batch,...}` block), then a quick start, the exit
codes and where defaults come from. `python -m lucille.cobol --help` prints
`QUESTIONS` first ("Which command answers your question"), each command
spelled as `lu` takes it (`lu cobol analyze reach`, `lu cobol analyze change-scope X --to PIC`,
`lu jcl analyze`, `lu ask`), never cobol's own command names, since agents
copy the line (`lu init` puts the same table in AGENTS.md); it names `lu
metrics NAME` (the scan's stored summary, size, risk and reach) as the
thing to read before the source, and `lu testdata` (input files for the
batch programs, to upload to z/OS; `.okf/workspace/index.md`);
`test_question_command_tables.py` runs every one under `lu`. `cli/entry.py`
also prints `_help.ANALYZE_COMMON_QUESTIONS` (a compact 6-line "Most common
questions" routing header highlighting `reach --dataset`, `change-scope`,
`data-items`, `dead-code`, `codebase-graph`, and `lu ask`) at the top of
`lu cobol --help` and `lu cobol analyze --help` (which lists all
`analyze <NAME>` verbs), and the `lineage` and `field-impact` epilogs
cross-reference `lu cobol analyze reach` for forward multi-step / JCL lineage.
Every registered subcommand must sit in
exactly one group (`tests/cobol/unit/cli/test_cli_help_overview.py`), so a new one
needs a line there too. `<name> --help` shows flags,
defaults and runnable examples: subparsers are built with
`parser_class=SubcommandParser` (`cli/_help.py`), a plain
`argparse.ArgumentParser` whose `format_help()` adds the
`SUBCOMMAND_CONFIG_NOTE` (`--config` / `--no-config`). They used to inherit
`TopLevelParser`, so every `<name> --help` printed the top-level overview.
`lu mcp` is not a `lu cobol` subcommand: it is its own command in
`lucille.mcp.api` (see [mcp.md](mcp.md)). **Adding a single-file analyzer:** add an
`AnalyzerCommand(help=..., examples=..., profiling=...)` entry to
`ANALYZERS` in `cli/commands/analyze.py` and an `_add_analyzer(subparsers,
"name")` line at its place in `_build_parser()`. Both build through
`_build_analyzer_parser` (the standard flag set **A**; `examples` is required
and becomes the `--help` epilog — hand-built parsers set `epilog=`
themselves). An analyzer that only parses, runs one method and prints
`report.to_dict()` needs no handler: `analyzer=("module", "Class",
"method")` (module under `lucille.cobol.analysis`) does it (`dead-code`,
`complexity`, `io-sequence`, `move-type-check`, `linkage-check`,
`dclgen-check`, `sql-cics-check`). Anything more takes `handler=_cmd_<name>`,
which emits through `_emit_report(..., ast=ast)` so the output is identified
and origin-stamped.

**`main()`:**

* `--version` prints `lu cobol <version>`; `--config FILE` / `--no-config`
  are global and may sit on either side of the subcommand. `--no-config`
  also runs the command inside `lucille.core.preprocessors.suppressed()`:
  no `[preprocess]` module runs (#197).
* **Legacy spelling**: if the first non-flag argument is not in
  `_SUBCOMMANDS`, `parse` is prepended (`lu cobol parse prog.cbl` is `parse
  prog.cbl`). Before that, a first word that does not exist on disk, has no
  `/` or `.`, and is a close match of a command is rejected as a typo:
  `error: unknown command 'dead-cod' (did you mean 'dead-code'?)`, exit 2
  (`_reject_mistyped_command`). An empty argv prints the grouped `--help`
  overview and exits 2.
* `FILE` naming a directory is `error: X is a directory; ...` (pointing at
  `lint --glob` / `scan`), not an encoding error.
* A `--copybook-path` / `--callee-path` / `--proc-path` entry typed on the
  command line that is not a directory prints `warning: --copybook-path X is
  not an existing directory` (`_warn_missing_search_dirs`; `lucille.toml`
  entries are warned about with the file name instead).
* A single-program command run without `--copybook-path` whose program has
  `COPY` statements prints `warning: FILE: N copybook(s) not expanded (A, B);
  pass --copybook-path DIR ...` to stderr (`_hint_unexpanded_copybooks`):
  the parse still succeeds, and before this the only trace was a warning
  inside the JSON.
* An `EXEC SQL INCLUDE` member that a copybook path does not resolve (other
  than SQLCA / SQLDA) prints `warning: FILE: N EXEC SQL INCLUDE member(s) not
  found (A); their declarations are missing from the analysis`
  (`_hint_unexpanded_sql_includes`), since an unresolved INCLUDE never fails
  the parse.
* A closed stdout (`... | head`) exits **141** quietly, no `BrokenPipeError`
  (on Windows a closed pipe raises `OSError` EINVAL with no file name). Only
  stdout's own reader counts: an error raised by the command counts only
  when a probe of stdout confirms its reader is gone, so an unrelated EINVAL
  or broken pipe still shows. `run()` calls
  `lucille.core.closed_stdout.guard`, which flushes inside its `try` so the
  error that buffered output only raises at the end is covered too.
* `entry.main` runs the command inside `_facts_cache.reusing_connections()`,
  so a database `--cache-dir` is opened once per thread for the run, not
  once per file read or write ([batch.md](batch.md), incremental cache).
* CLI errors go through `_fail()`: one `error: ...` line on stderr, exit 2 (`USAGE`),
  never a traceback.

**Shared flag helpers** (each subcommand composes a subset):
`_add_compact_arg`, `_add_source_format_args` (`--source-format` |
`--free-form`, plus `--debug-lines`; `--source-format` comes from
`lucille.core.cli_flags.add_exclusive_option`, so `--free-form --source-format
auto` is rejected on Python 3.11 too), `_add_debug_lines_arg`,
`_add_dialect_arg`, `_add_error_recovery_arg`, `_add_copybook_args`,
`_add_program_arg`, `_add_define_args`, `_add_output_arg` (`-o/--output` and `--no-clobber`, through `lucille.core.cli_flags.add_output_file`, #53),
`_add_profiling_args`, `_add_record_file_args` (decode/compare),
`_add_min_clone_statements_arg` (redundancy/scan), `_add_direction_args`
(lineage/field-impact).

## Subcommand reference

Verified against `python -m lucille.cobol <cmd> --help` on 2026-10-15. Every row also takes `--format` and `--json` ([Output format](#output-format)). Order is
`_build_parser()`'s. Flag-set legend for the last column:

* **A** — the standard analyzer set from `_build_analyzer_parser()`:
  `--compact`, `--source-format {auto,fixed,free}` (default `auto`) |
  `--free-form`, `--debug-lines`/`--no-debug-lines`, `--dialect {ibm-enterprise}`
  (default), `--error-recovery {fail-fast,collect-all}` (default `collect-all`),
  `--copybook-path DIR`..., `--program NAME` (default: the outermost unit),
  `--define SYMBOL[=VALUE]`..., `--abend-program NAME`... (site abend
  routines a static CALL of never returns; config `project.abend_programs`),
  `--encoding ENC` (default: detected, #522),
  `--strict-copybooks` (exit 1 on a missing COPY member instead of analyzing
  without it), `-o/--output FILE`. Wherever `-o` is listed, `--no-clobber`
  comes with it: an existing FILE is then a usage error (exit 2) and is left
  as it was (#53); without it FILE is overwritten.
* **+prof** — also `--profile`, `--profile-top-n N` (default 20; implies
  `--profile`), `--profile-output PATH` (implies `--profile`).
* **dl** — `--debug-lines`/`--no-debug-lines` without `--source-format`.

| Subcommand | Positionals | Own flags (default) | Shared flags | Output |
|---|---|---|---|---|
| `parse` | `file [path]` | `--errors`, `--stats`, `--find-type NODE_TYPE` | A without `--program`; +prof | AST JSON; exit 2 on a recovered-but-errored parse |
| `batch` | `[files ...]` | `--glob PATTERN`..., `--copybook-path DIR`... (none: no COPY expanded), `--strict-copybooks`, `--workers N` (CPU count), `--timeout SECONDS` (none), `--max-file-bytes N` (none), `--encoding` (detected), `--errors`, `--stats` | `--compact`, `--dialect`, `--error-recovery`, `-o`, dl; +prof | JSON list, one entry per file |
| `tokenize` | `file` | — | `--compact`, `--source-format`/`--free-form`, dl, `--dialect`, `--encoding`, `-o` | `{source_file, tokens}` |
| `preprocess` | `file` | `--strip-directives` | `--source-format`/`--free-form`, dl, `--define`, `--encoding` (no `--compact`, no `-o`) | free-form source text |
| `expand` | `file` | `--keep-comments`, `--source-map`, `--max-depth N` (100), `--strict-copybooks` | `--copybook-path`, `--compact`, `--define`, `--encoding`, `-o`, dl | expansion JSON |
| `gen-data` | `file` (copybook or program) | `--rows/-n` (10), `--seed`, `--record`, `--view NAME` (a REDEFINES view to generate through, named as `decode --view` names it), `--list-records`, `--describe`, `--header-style {short,path}`, `--include-filler`, `--include-redefines`, `--no-expand-occurs`, `--max-occurs`, `--no-semantic`, `--ignore-values`, `--unique FIELD`, `--blank-rate`, `--mask`, `--format {csv,json,record,hex}` (csv), `--charset` (ascii), `--endian` (auto), `--record-format` (fixed), `--record-varying MIN:MAX`, `--record-separator` (none) | `--copybook-path`, `--compact`, `--encoding`, `-o` | CSV / JSON / record bytes / hex |
| `gen-schema` | `file` (copybook or program) | `--to {json-schema,avro,protobuf,sql,python,java}` (json-schema), `--record`, `--view NAME`, `--charset` (ascii), `--endian` (auto), `--table-name NAME` | `--copybook-path`, `--compact`, `--encoding`, `-o` | JSON Schema / Avro / Protobuf / SQL DDL / Python `@dataclass` / Java `record` |
| `decode` | `[file]` | `--copybook FILE` (required), `--record`, `--view`, `--list-views`, `--format {csv,json,hex}` (csv), `--charset`, `--endian`, `--record-format`, `--record-length N`, `--record-separator`, `--max-records N` (all), `--skip N` (0), `--strict`, `--redact` | `--copybook-path`, `--compact`, `-o` | CSV / JSON / hex |
| `convert` | `file` | `--copybook FILE` (required), `--from {record,csv,json,jsonl}`, `--to {record,csv,json,jsonl}`, `--record`, `--view`, `--charset`, `--out-charset`, `--endian`, `--record-format`, `--record-length N`, `--record-separator`, `--mask`, `--report FILE`, `--strict` | `--copybook-path`, `--compact`, `-o` | converted record / CSV / JSON / JSONL bytes plus optional conversion report |
| `compare` | `expected actual` | `--copybook FILE` (required), `--record`, `--view`, `--key FIELD`..., `--ignore FIELD`..., `--compare-bytes`, `--max-differences N`, `--format {text,json}` (text), the decode file-format flags (`--charset`, `--endian`, `--record-format`, `--record-length N`, `--record-separator`) | `--copybook-path`, `--compact`, `-o` | report; exit 0/1/2 like `cmp` |
| `gen-fixtures` | `file` | `--callee-path DIR`..., `--rows/-n` (10), `--seed`, `--max-occurs N\|all` (10), `--scenarios {happy,branches,all}` (happy), `--format {json,csv-dir,cut}` (json), `--emit-test`, `--list-boundaries`, `--strict`, `--strict-copybooks`, `--pretty`, `--bundle-version {1,2}` (2) | `--copybook-path`, `--compact`, `-o`, dl | `FixtureBundle` JSON (compact unless `--pretty`), CSV dir, or `.cut` suite |
| `analyze` | `file` | — | A; +prof | dynamic CALL targets |
| `dead-code` | `file` | — | A; +prof | `DeadCodeAnalyzer` |
| `unused-variables` | `file` | `--exclude-copybook-variables` | A; +prof | `UnusedVariableAnalyzer` |
| `program-flow` | `file` | `--format {json,mermaid,dot}` (json) | A; +prof | CFG JSON / Mermaid / DOT |
| `recursion-check` | `file` | — | A; +prof | `RecursionRiskAnalyzer` |
| `complexity` | `file` | — | A; +prof | `ComplexityAnalyzer` |
| `health` | `file` | — | A; +prof | `TechnicalDebtAnalyzer` |
| `io-sequence` | `file` | — | A (no profiling) | `IOSequenceAnalyzer` |
| `move-type-check` | `file` | — | A (no profiling) | `MoveTypeChecker` |
| `linkage-check` | `file` | — | A (no profiling) | `LinkageChecker` |
| `language-env` | `file` | `--lookup` (describe LE services and functions by NAME instead: runs `le-info`) | A (no profiling) | `LanguageEnvironmentAnalyzer` |
| `ims-dli` | `file` | `--psb FILE` (the program's PSBGEN member: each call's PCB, findings, caveats) | A (no profiling) | `IMSSegmentAnalyzer`; with `--psb` also `psb` (`check_against_psb`) and `psb_pcb` per call |
| `dclgen-check` | `file` | `--ddl FILE`... (DB2 DDL instead of the DCLGEN copy; reports drift) | A; +prof | `DclgenChecker` (its `ddl` key is null unless DDL is given) |
| `redundancy` | `file` | `--min-clone-statements N` (3) | A; +prof | `RedundancyAnalyzer` |
| `scan` | `[files ...]` | `--glob`..., `--files-from FILE`, `--analyzer NAME`... (`health,redundancy`), `--clones`, `--min-clone-members N` (2), `--min-clone-statements N` (3), `--workers N` (CPU count), `--timeout SECONDS` (none), `--max-file-bytes N` (none), `--encoding` (detected), `--cache-dir DIR` (off), `--format {json,sarif}` (json; sarif runs `lint`) | A without `--program` | `scan_version` report, or a SARIF log of every file's lint findings |
| `lint` | `[FILE ...]` | `--glob PATTERN`..., `--files-from FILE`, `--changed-since REF`, `--extension EXT`... (`.cbl .cob .cobol`), `--rule RULE`... (all, incl. `line-length`; `call-check` only with `--callee-path`), `--callee-path DIR`... (off; config `callee_path`), `--disable RULE`..., `--severity RULE[/KIND]=LEVEL`..., `--min-severity {error,warning,info}` (warning for text/github, info for json/sarif), `--fail-on {error,warning,info,never}` (never), `--format {json,text,sarif,github}` (json), `--exclude PATTERN`..., `--baseline FILE`, `--write-baseline FILE`, `--strict-copybooks`, `--workers N` (CPU count), `--timeout SECONDS` (none), `--max-file-bytes N` (none; a single FILE over it is refused, exit 2; `--timeout` applies to several files, #58), `--new-code-since REF`, `--scope [RULE=]new\|all`... (new; config `lint.scope`), `--summary-file FILE` | A (`--program` default: every unit); +prof (one file only) | findings (or a SARIF 2.1.0 log, or GitHub workflow commands); several files: `{files, failures, summary}`; exit 1 on `--fail-on`; 2 when a file could not be linted |
| `data-items` | `file` | `--record NAME`... (only that record or group and the items under it; a name nothing declares exits 2) | A; +prof | `compute_program_data_items()` |
| `program-signature` | `file` | — | A (`--program` default: every unit); +prof | `{"signatures": [...]}` |
| `xref` | `file` | — | A; +prof | `XrefReport` |
| `diff` | `old new` | `--format {json,text}` (json), `--rename-threshold RATIO` (0.8) | A without `--program` | `DiffReport` |
| `codebase-graph` | `PATH ...` | `--format {json,dot,mermaid}` (json), `--extension EXT`... (`.cbl .cob .cobol`), `--workers N` (by size), `--cache-dir DIR` (`./.lucille/lucille-connections.db` when `lu scan` stored results in it, else the per-user cache), `--no-disk-cache` (each file's part of the graph is kept between runs; only changed files are parsed) | `--compact`, `--copybook-path`, `-o`, dl | graph |
| `copybook-impact` | `member PATH ...` | `--extension`..., `--workers`, `--cache-dir DIR`, `--no-disk-cache` (as `codebase-graph`) | `--compact`, `--copybook-path`, `-o`, dl | `ImpactReport` |
| `call-check` | `PATH ...` | `--extension`..., `--workers`, `--min-severity {error,warning,info}` (info), `--fail-on {error,warning,info,never}` (never), `--format {json,text,sarif}` (json) | `--compact`, `--copybook-path`, `-o`, dl | `CallInterfaceReport` (or SARIF); exit 1 on `--fail-on` (judged on the findings `--min-severity` keeps, as `lint`), 2 when a file is missing or failed to parse |
| `check` | `[files ...]` (default: what git reports changed since the baseline) | `--since REF` (changed since the merge base of REF and HEAD; also the baseline), `--baseline REF` (`HEAD` inside git, the `--since` merge base with it; `none`), `--all` (old findings too), `--hook` (a Claude Code PostToolUse event on stdin), `--root DIR` (git work tree, else cwd), `--callee-path DIR`..., `--proc-path DIR`..., `--extension EXT`... (all three discovered under `--root` when neither flag nor `lucille.toml` sets them), `--fail-on {error,warning,info,never}` (warning), `--format {json,text,github}` (json) | `--copybook-path`, `--compact`, `-o`, dl | `ReferenceCheckReport` (`reference_check`): `findings` (rule, severity, `file:line` on disk, `symbol`, the `program` whose check found it), `summary` (counts, `preexisting`), `checked` programs and JCL with the reason each was picked, `baseline`, `caveats`; exit 1 on `--fail-on`; `--hook`: exit 2 with the findings on stderr, 0 silent, 1 when the check could not run |
| `unused` | `PATH ...` | `--inside` (one FILE: runs `redundancy`), `--jcl PATH`... (needs `lucille.jcl`), `--proc-path DIR`..., `--extension EXT`..., `--workers N`, `--format {json,text}` (json), `--cache-dir DIR`, `--no-disk-cache` (as `codebase-graph`) | `--compact`, `--copybook-path`, `-o`, dl | `UnusedCodeReport` (`unused_code`): `unused_copybooks`, `uncalled_programs`, `jcl_entry_points`, `summary`, `caveats`; exit 2 like `codebase-graph` |
| `sql-cics-check` | `file` | — | A; +prof | `SqlCicsReport` |
| `business-rules` | `file` | `--format {json,text}` (json), `--include-technical` | A; +prof | `BusinessRuleReport` |
| `lineage` | `file` | `--field NAME`, `--direction {forward,backward}` (forward), `--format {json,text}` (json), `--summary-limit N` (10000; `all`, or 0 for none) | A (no profiling) | `FieldFlowReport` |
| `pii` | `file` | — | A (no profiling) | `PiiReport` (`PiiAnalyzer`) |
| `field-impact` | `[FIELD] PATH ...` | `--program NAME` (every program with that field), `--table T.C`, `--dataset DSN`, `--direction` (forward), `--depth N` (unlimited), `--jcl PATH`..., `--proc-path DIR`... (from `project.proc_path`), `--bindings FILE.json`, `--key-relationships`, `--workers N`, `--cache-dir DIR` (`./.lucille/lucille-connections.db` when `lu scan` stored results in it, else the per-user cache), `--no-disk-cache` (each program's lineage report is kept between runs; only changed files are parsed), `--format {json,text}` (json) | `--compact`, `--copybook-path`, `--source-format`, `--define`, `-o`, dl | `ImpactResult`; exit 1 when the start matches nothing. Hidden `--store-only` (what `lu scan`'s fill passes to `reach`, which hands it on): keep each program's lineage report in `--cache-dir` (`portfolio.store_reports`, only files with no current row) and print nothing, exit 0; exit 2 with each problem on stderr when nothing was held and no file gave a report |
| `widen-check` | `FIELD PATH ...` | `--to PIC` (required), `--usage USAGE` (kept), `--program NAME`, `--depth N`, `--jcl PATH`..., `--proc-path DIR`..., `--bindings FILE.json`, `--min-severity {error,warning,info}` (info), `--fail-on {error,warning,info,never}` (never), `--workers N`, `--cache-dir DIR` (`./.lucille/lucille-connections.db` when `lu scan` stored results in it, else the per-user cache), `--no-disk-cache` (each program's lineage report is kept between runs; only changed files are parsed), `--format {json,text}` (json) | `--compact`, `--copybook-path`, `--source-format`, `--define`, `-o`, dl | `WideningReport`; exit 2 when nothing produced a report, the field matches nothing or nothing could be checked; exit 1 on `--fail-on` (judged on the findings `--min-severity` keeps) |
| `reach` | `FIELD PATH ...` | `--all-paths` (runs `field-impact`), `--program NAME` (every program declaring FIELD), `--dataset DSN` (every program a JCL step reads DSN with), `--jcl PATH`..., `--proc-path DIR`..., `--bindings FILE.json`, `--format {json,text}` (json) | `--compact`, `--copybook-path`, `--dialect`, `--encoding`, `--error-recovery`, `--source-format`, `--define`, `-o`, dl | `JobReachReport` (`value_reach_jobs`): per program run, the WRITEs and the fields their reached bytes fill (each with `evidence`, the statement chain cited through the expansion source map, and `origin`), the decisions that read the value, `explanation` for a run that reaches no WRITE, every dataset reached and `final_datasets`; exit 1 when the start matches nothing. Text: the datasets reached first, then the evidence. With `--program` or `--dataset` a file is parsed only when the flow asks for a program it may hold (`_ReachPrograms`: the PROGRAM-ID each file spells on a non-comment line, or its file stem, is the hint; the parser's PROGRAM-ID decides; a file spelling none is parsed at once), and `problems` holds only those of the programs asked for plus the JCL members that name a dataset or program of the answer (`_related_jcl_problems`; the rest are one counting line). With neither flag every problem is listed, as before, and each file's PROGRAM-ID, parse caveats and start names are kept between runs (`--cache-dir DIR`, `--no-disk-cache`, as `field-impact`; `_KeptPrograms`, `_reach_files.py`), so a later run parses only the programs FIELD can be found in and those the flow gets to. A `--bindings` file's rows are turned into `DatasetBinding` / `Passthrough` (they reached the flow as dicts and failed) |
| `slice` | `file field` | `--forward` (backward), `--aliases`, `--program NAME`, `--limit N` (50) | `--root DIR` (`.`), `--copybook-path`, `--workers N` (CPUs, at most 8), `--cache-dir DIR`, `--no-disk-cache`, `--json` (text otherwise), `--compact`, `-o` | the MCP `slice` envelope (text: statements by paragraph as `file:line  [role]  text`); exit 1 when the tool cannot answer, 2 on a `partial-parse` caveat |
| `brief` | `file` | `--follow-calls`, `--program NAME`, `--limit N` (50) | `--root DIR` (`.`), `--copybook-path`, `--workers N` (CPUs, at most 8), `--cache-dir DIR`, `--no-disk-cache`, `--json` (text otherwise), `--compact`, `-o` | the MCP `program_brief` envelope; exit 1 when the tool cannot answer, 2 on a `partial-parse` caveat |
| `callers-of` | `name [file]` | `--program NAME`, `--limit N` (50) | `--root DIR` (`.`), `--copybook-path`, `--workers N` (CPUs, at most 8), `--cache-dir DIR`, `--no-disk-cache`, `--json` (text otherwise), `--compact`, `-o` | the MCP `callers_of` envelope (no FILE: a PROGRAM-ID across `--root`); exit 1 when the tool cannot answer, 2 on a `partial-parse` caveat |
| `where-from` | `field [file]` | `--statements` (needs `file`: the `slice` answer, backward), `--aliases` (with `--statements`), `--program NAME`, `--depth N` (unlimited), `--full-paths`, `--limit N` (50) | `--root DIR` (`.`), `--copybook-path`, `--workers N` (CPUs, at most 8), `--cache-dir DIR`, `--no-disk-cache`, `--json` (text otherwise), `--compact`, `-o` | the MCP `where_from` envelope; exit 1 when the tool cannot answer, 2 on a `partial-parse` caveat |
| `find-statements` | `[file]` | `--verb`, `--operand`, `--role`, `--literal`, `--paragraph`, `--program NAME`, `--limit N` (50) | `--root DIR` (`.`), `--copybook-path`, `--workers N` (CPUs, at most 8), `--cache-dir DIR`, `--no-disk-cache`, `--json` (text otherwise), `--compact`, `-o` | the MCP `find_statements` envelope (no FILE: every program under `--root`); exit 1 when the tool cannot answer, 2 on a `partial-parse` caveat |
| `change-scope` | `FIELD` | `--program NAME`, `--copybook MEMBER`, `--to PIC` (runs `lu cobol check widen FIELD ROOT --to PIC`; with it `--usage USAGE`, `--jcl PATH`..., `--proc-path DIR`...) | `--root DIR` (`.`), `--copybook-path`, `--workers N`, `--cache-dir DIR`, `--no-disk-cache`, `--json` (text otherwise), `--compact`, `-o` | the MCP `change_scope` envelope: every line under `--root` referring to FIELD (`references`, file -> lines), the 01 / 77 `records` holding it, the programs to `recompile`; exit 1 when no program declares FIELD |
| `dataset-users` | `dataset` | `--limit N` (50) | `--root DIR` (`.`), `--copybook-path`, `--workers N` (CPUs, at most 8), `--cache-dir DIR`, `--no-disk-cache`, `--json` (text otherwise), `--compact`, `-o` | the MCP `dataset_users` envelope; needs `lucille.jcl`; exit 1 when the tool cannot answer, 2 on a `partial-parse` caveat |
| `jobs-running` | `program` | `--follow-calls`, `--limit N` (50) | `--root DIR` (`.`), `--copybook-path`, `--workers N` (CPUs, at most 8), `--cache-dir DIR`, `--no-disk-cache`, `--json` (text otherwise), `--compact`, `-o` | the MCP `jobs_running` envelope; needs `lucille.jcl`; exit 1 when the tool cannot answer, 2 on a `partial-parse` caveat |
| `jcl` | `file` | `--dd-map`, `--bindings`, `--program NAME`, `--proc-path DIR`..., `--strict` | `--compact`, `-o` | job JSON; needs `lucille.jcl`; exit 1 on `--strict` |
| `defs` | `file...` (one, or several with `--link`) | `--kind {csd,bms,ddl,dbd,psb,acb}` (detected), `--link` (cross-check IMS DBD/PSB/ACBGEN members), `--strict` | `--compact`, `-o` | `{source_file, kind, ..., warnings, caveats}` (`lucille.defs`; `caveats` sums up the warnings); with `--link` `{source_files, kind: "IMS", databases, psbs, acb, findings, summary, warnings, caveats}`; exit 2 when no kind is detected, 1 on `--strict` with warnings (or any finding with `--link`) |
| `le-info` | `[name ...]` | `--kind {service,function,all}` (all) | `--compact`, `-o` | LE / intrinsic signature catalogue |
| `config` | — | `--json` | `--compact`, `-o` | effective `lucille.toml` |
| `ask` | `[question ...]` | `--hook` (a Claude Code UserPromptSubmit event on stdin), `--root DIR` (the event's cwd, else cwd), `--max-lines N` (80; 0: all) | — | each planned command (reach from the dataset, change-scope, data-items or dead-code) with its text output; nothing matched: a one-line note, exit 0; `--hook`: `{"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": ...}}` or nothing, always exit 0; a command the hook's time budget (60 s, `LUCILLE_HOOK_BUDGET`) does not cover is named as not finished, with what to do |
| `init` | — | `--root DIR` (cwd), `--file NAME`... (`AGENTS.md`, `CLAUDE.md`; a missing parent folder inside `--root`, such as `.github/`, is created; a write that fails exits 1), `--no-config-file`, `--no-hooks`, `--no-warm`, `--dry-run` | — | writes the marked routing block into each file (replacing an earlier one), a `lucille.toml` naming the discovered copybook folders when there is none, and the four Claude Code hooks into `.claude/settings.json` unless `--no-hooks` (only those it does not run yet; a settings file that is not a JSON object exits 1 before any write); exit 2 when no program is found |

Subcommands that take none of the COBOL parse flags (`--source-format`,
`--dialect`, `--debug-lines`, `--define`, `--error-recovery`): `gen-data`,
`decode`, `compare` (they read a record layout only), `jcl`, `le-info`, `config`
and the question subcommands (they read `lucille.toml` instead).

## Exit codes

| Code | Meaning |
|------|---------|
| `0` | Ran to completion; findings alone never change it. Analyzer subcommands exit 0 on a partial parse too, printing `warning: <file> parsed with N error(s); analysis may be incomplete` to stderr (`_parse_result_or_fail`) |
| `1` | A gate tripped: `lint --fail-on` (any file of a multi-file run; a file that could not be linted makes it 2 instead) / `call-check --fail-on` / `widen-check --fail-on` / `check --fail-on` threshold hit; `jcl --strict` hit an unparseable card; `defs --strict`; `compare`: the files differ; the question subcommands: nothing found |
| `2` | The CLI failed (`_fail()`): unreadable file, `ast is None`, unwritable output, a `lucille.toml` error, a missing extra, an invalid option value, a copybook expansion failure (`gen-fixtures` included). Also: Argparse rejected the arguments; `parse` (incl. `--find-type`) got a recovered-but-errored parse — JSON still printed, summary on stderr (`_exit_if_partial_parse`; with `--errors` it says the errors are in the JSON instead of the re-run hint, #745); `batch` had a file with a `read_error` or `success=false`; `scan` had a file in `failures`, and `codebase-graph` / `copybook-impact` a file in the graph's `errors` (missing, unreadable or parsed with errors) -- output still written, a `warning:` on stderr, plus `error: no such file or directory: X` per missing path (`_exit_on_graph_errors`, #325, owner's option (a): any failed file, as `batch`); `gen-fixtures --strict` found unresolved items; a multi-file `lint` had a file in `failures` (as `scan`); `batch --strict-copybooks` had a file with a `copybook_error`; `call-check` had a missing file (before any parse) or a file that failed to parse (after the report) |
| `141` | stdout closed (128 + SIGPIPE) |

Every lucille command shares this contract: 0 clean, 1 findings (a gate
tripped), 2 the tool could not do its job (usage, unreadable or unparsable
input). So a CI gate never confuses "this program has problems" with "the
tool never ran". `compare` follows `cmp` (0 equal / 1 different / 2 could
not compare);
`field-impact` exits 2 when nothing produced a report or the start matches
nothing.

## Output format

One way to choose the output on every subcommand (`cli/_format.py`;
pinned by `tests/cobol/contracts/test_cli_output_format.py`):

* **Flags:** `install_format_flags()` (end of `_build_parser()`) gives every
  subcommand but `preprocess` and `mcp` (`NO_FORMAT`) a `--format` and a
  `--json`. A command with its own `--format` keeps its choices, dest and
  default (`program-flow` and `gen-fixtures` store it in `args.format`,
  the rest in `args.output_format`), with `text` appended; the others get
  `--format {json,text}`. `NO_TEXT` (`parse`, `batch`, `tokenize`,
  `expand`, `gen-data`, `decode`, `gen-fixtures`: source, records or an
  AST) gets no `text`. Defaults are unchanged: text for `TEXT_DEFAULT`
  (`compare`, `config`, the question subcommands), else the command's own.
* **`--json`** is `--format json` (`resolve_format()` in `main()`, after
  the `lucille.toml` merge), and sets `args.json`; with a typed `--format`
  other than `json` it is `error: --json contradicts --format X`, exit 2.
* **Generic text:** `--format text` on a command with no renderer of its
  own (`_native_text` false) arms the `GENERIC_TEXT` context var, and
  `_json_out` then prints the report through `_render.render_report_text`:
  `<command> -- <program_id> (<source_file>)`, underlined, the report's
  keys as `key: value` lines (a location dict `{line, column, ...}` as
  `file:line`, from `origin_file`/`origin_line` after expansion, else the
  report's own file), then the caveats block. SARIF / Mermaid / DOT / CSV
  paths do not reach `_json_out`'s text branch.
* **Caveats block:** every text output ends with
  `analysis.caveats.caveats_text()`: a blank line, `Caveats (what could not
  be checked):`, one `  - sentence` per caveat wrapped at 100 columns (an
  MCP caveat dict as `[kind] detail -- effect`), nothing when there are
  none. Every `to_text()` that has caveats uses it (`BusinessRuleReport`,
  `DiffReport`, `FieldFlowReport`, `ImpactResult`, `WideningReport`,
  `CallInterfaceReport`, `CompareResult`), and the CLI adds what the parse
  lost to `report.caveats` before rendering, so the text block holds the
  same sentences as the JSON `caveats`. `lint` text and `github` keep
  compiler-style `file: note:` lines.

## Output identification

Every output identifies its source (`_identification()` in `cli/_common.py`;
pinned by `tests/cobol/unit/cli/test_output_identification.py`):

* **JSON documents** start with `"source_file"` (the path as given). Parsing
  subcommands add `"program_id"` (or `null`) as the second key and, ONLY when
  the file holds more than one unit, `"program_units"` listing every unit in
  source order, so a report can say what it did not cover. Analyzer reports
  get these via `_emit_report(..., ast=ast)`.
* **`caveats`**: every subcommand that prints an analyzer report as JSON has
  a top-level `"caveats"` list of sentences (the shared shape, see
  [analysis.md](analysis.md#calling-conventions) "Honest reports"). After
  the report's own, `_emit_report` adds what the parse lost
  (`args._parse_caveats`, set by `_parse_result_or_fail` from
  `parse_caveats`: recovered errors, statements dropped, `EXEC SQL INCLUDE`
  not found); a report without the key gets `input_caveats(ast)`. Commands
  that print without `_emit_report` add it themselves (`lineage` through
  `_with_parse_caveats`, `diff` per side as `old: ` / `new: `, `field-impact`
  / `widen-check` from each scanned file's `parse_caveats`, `scan` as
  file-level sentences, `analyze`, `data-items`, `program-signature` gather
  theirs). `tests/cobol/contracts/test_cli_report_caveats.py` runs every report
  subcommand; the rest (`parse`, `gen-data`, `jcl`, ...) are listed there as
  not reports, with the reason. Every JSON document has the key, not only
  reports: `parse` (each view) and `batch` (each entry) carry
  `_document_caveats(result)` (`input_caveats` + `parse_caveats`),
  `tokenize` the lexer errors, `expand` the members left as written, `jcl`
  its `errors` / `unresolved` summed up (`_jcl_caveats`), `le-info` its
  `unknown` names, `config --json` its `missing_directories`. Exempt:
  `gen-fixtures` (versioned bundle, `unresolved`), SARIF, `gen-data` /
  `decode` records.
* **`parse`**: full-AST output gets `"source_file"` spliced in (the AST dict
  carries `program_name`); `--errors`/`--stats` wrap as `{"source_file",
  "program_id", "ast", ...}`; a dotted path emits `{..., "path", "result"}`;
  `--find-type` emits `{..., "node_type", "matches"}`.
* **`tokenize`** `{"source_file", "tokens"}`; **`expand`** prefixed with
  `"source_file"` (no `program_id`, nothing is parsed); **`batch`** a list
  whose entries carry `"path"` and, given an AST, `"program_id"`.
* **Text**: Mermaid starts with `%% Program: <name>`; DOT names the digraph
  after the program. `preprocess` output is deliberately unidentified (it is
  source meant to be fed onward).
* **`gen-fixtures`** JSON is `{"source_file", "bundle_version",
  "program_name", ...}` (`program_name` inside the bundle, no `program_id`);
  `csv-dir`'s `MANIFEST.json` carries the same. **`le-info`** has no header
  (there is no source).

## Project config file (`lucille.toml`)

The **universal** project config the tool family reads — this CLI,
`lu mock`, and the COBOL Analyzer extension — so a shop states copybook
paths, layout, dialect and record encoding once. User-facing reference:
`design/cobol/project-config.md`. Tests:
`tests/cobol/unit/test_project_config.py`, `tests/cobol/unit/cli/test_project_config_cli.py`.

**Public API** (`from lucille.cobol.config import ...`):
`load_project_config(start_dir=None, path=None) -> ProjectConfig` (all-default
with `source=None` when nothing is found; `path` loads exactly that file, as
`--config` and the VS Code extension do), `find_config_file(start_dir)`,
`build_config(document, source)`, `resolve(cli_value, config_value,
hardcoded_default)` (the precedence helper),
`ConfigError`, `CONFIG_FILE_NAMES = ("lucille.toml",)`,
`SCHEMA_VERSION = 1`. Finding and reading the file, `ConfigError`,
`CONFIG_FILE` / `LEGACY_FILES`, `dump_toml` and the `resolve` precedence come
from `lucille.core.config`; cobol's module keeps the schema. The CLI's
`_fail` exits `lucille.core.exit_codes.USAGE` (2), `--fail-on` choices are
`FAIL_ON_CHOICES`, the gates use `exit_for`, and `_json_out` renders with
`lucille.core.output.render` (same bytes).

**Schema** (frozen dataclasses; a field not stated is `None`/empty, so "not
stated" stays distinct from "equals the default"):

| Section | Keys → `ProjectConfig` field |
|---|---|
| top level (`[cobol]`) | `version`, `project`, `data`, `lint`, `limits`, `analyzer` (anything else is an error) |
| `[cobol.project]` | `copybook_path`, `callee_path`, `proc_path` (lists, resolved against the file's directory), `source_format` (`auto\|fixed\|free`), `debug_lines` (bool), `dialect` (`ibm-enterprise`), `error_recovery` (`collect-all\|fail-fast`), `seed`, `extensions`, `define` (normalized to `SYMBOL=VALUE`), `abend_programs` |
| `[cobol.data]` → `DataDefaults` | `charset`, `endian`, `record_format`, `record_separator`, `rows` |
| `[cobol.lint]` → `LintDefaults` | `rules`, `min_severity`, `fail_on`, `disable`, `severity` (`rule` or `rule/KIND` → level), `exclude` (globs, resolved against the file's folder), `baseline` (path, likewise), `scope` (`new`/`all` or `{default, rule: new\|all}`, stored as `--scope` values) |
| `[cobol.limits]` → `LimitDefaults` | `timeout_seconds` (number > 0), `max_file_bytes` (int > 0); fill `batch`/`scan`/`lint`'s `--timeout` / `--max-file-bytes` (see [batch.md](batch.md)) and `lu mcp`'s `--file-timeout` / `--max-file-bytes` (#42) |
| `[cobol.analyzer]` | validated only as a mapping, carried verbatim on `ProjectConfig.tools`; `tool_section("analyzer")` returns the mapping or `{}` |

* **Discovery** — `lucille.toml` (or `pyproject.toml` with `[tool.lucille]`) in the cwd and each parent,
  first match wins, at most 32 levels. Finding nothing is normal — except that
  `cli/parse.py` then retries from the nearest `lucille.toml` to the first
  file argument (`_config_anchor`: the dests `file`, `files`, `old`, `new`), so
  `lu cobol dead-code elsewhere/prog.cbl` run from a configless directory
  still parses with the project the file belongs to; `--config` /
  `--no-config` and a config at or above the cwd win over it, as before.
  Paths inside
  resolve against **the file's own directory**, so a run from a subdirectory
  searches the same copybook libraries as one from the root.
* **Precedence** — explicit CLI flag > config file > built-in default, merged
  in one place (`_project_config.apply_project_config`), so every `_cmd_*`
  keeps reading `args.copybook_path` etc. unchanged.
* **`--config FILE` / `--no-config`** are stripped from argv by
  `extract_config_flags()` *before* argparse and before the legacy "prepend
  parse" rewrite — so they work on either side of the subcommand, and the
  rewrite cannot take `--config`'s argument for the source file (they are on
  the top-level parser for `--help` only). Only the exact spellings are
  stripped, and any `--X` / `--X=...` where X is a proper prefix of `config`
  or `no-config` (`--no-conf`, `--no`, `--conf=FILE`, `--co`) is rejected
  (exit 1, `ConfigError`) on either side (#323): argparse's prefix matching
  would otherwise swallow it, or a subcommand would read `--no` as one of its
  `--no-...` flags, and the discovered `lucille.toml` would silently stay in
  force. Done on raw argv rather than `allow_abbrev=False` everywhere, so
  abbreviations that cannot mean these two still work.
* **Typed vs defaulted flags** — most flags have a non-`None` default, so `is
  None` cannot tell "user passed it". `provided_dests()` re-parses argv against
  a throwaway parser whose optional defaults are a sentinel (append actions get
  `None`: argparse's append copies-and-appends to the default, and a non-list
  sentinel would raise). Runs only when a config file was found.
* **Bound dests** — `copybook_path`, `callee_path`, `proc_path`, `source_format`,
  `debug_lines`, `dialect`, `error_recovery`, `seed`, `extensions`, `define`,
  `charset`, `endian`, `record_format`, `record_separator`, `rows`, `rules`,
  `min_severity`, `fail_on`. `extensions`/`rules` are argparse *dests*, not
  the `--extension`/`--rule` spellings — getting that wrong silently binds
  nothing. A subcommand without the dest skips the key; for the keys that
  change *which program* is parsed (`project.define`, a non-`auto`
  `source_format`, a true `debug_lines`) `unapplied_parse_settings()` names
  each one it skipped and `main()` prints `warning: <file> sets
  project.define, but `batch` has no flag for it and parses without it` on
  stderr (#324). It returns nothing for a subcommand with none of `define` /
  `source_format` / `debug_lines` / `copybook_path` (`config`, `le-info`,
  `jcl`, `mcp`), and nothing for `dialect`, which has one value. For
  `gen-data` / `decode` / `compare` / `expand` (`_SOURCE_FORMAT_NOT_WARNED`)
  it leaves out `source_format`, which auto-detection settles for a
  copybook; their `define` warning stays. Every
  subcommand that parses COBOL has `--debug-lines`; `batch`, `gen-fixtures`,
  `codebase-graph`, `copybook-impact`, `call-check`, `gen-data`, `decode`, `compare`,
  `tokenize` and `expand` still lack `--define` and/or `--source-format`.
* **`--free-form`** passed by the user suppresses filling `source_format`:
  `_source_format_kwargs()` reads `--source-format` first, so a config value
  would override the layout stated on the command line.
* **Fail-closed** — a malformed file, unknown key, out-of-range enum value or
  missing `--config` target is `ConfigError` → exit 1 naming the file (and,
  for YAML syntax, the line); exit 2 under `compare` (`main()` routes it via
  `_config_fail()`). Never a silent fallback to defaults.

The old `cobol.yml` YAML subset reader, which only `lu config migrate`
uses, is not part of lucille.cobol since 2.0.0: see
[`../core/config.md`](../core/config.md) ("The cobol.yml reader").

### `config`

Reports which `lucille.toml` is in effect and every setting it supplies;
settings the file does not mention are **omitted**, so what is printed is
exactly what the file changes. No file anywhere: says so, suggests creating
one, exit 0. `--json` emits `{"config_file", "version", "project", "data",
"lint", "tools"}` (`config_file` `null` when none), plus
`missing_directories` only when `ProjectConfig.missing_directories()` names
a path entry that is not a directory; the text form marks those entries
`(not an existing directory)`. Honours `--config` / `--no-config`.

Path entries (`_path_list`) get `os.path.expanduser` + `expandvars` before
the join onto the file's directory: as written, `~/cpy` became
`<cfgdir>/~/cpy` and silently found nothing (#550). `main()` warns on stderr
once per missing entry for a dest the subcommand reads and the user did not
pass explicitly.

## Shared flags

### `--error-recovery`

Default `collect-all` (`ErrorRecoveryMode` via `_add_error_recovery_arg()` /
`_get_error_recovery()`; `lucille.toml` `error_recovery`). Taken by every
`_build_analyzer_parser` subcommand and by `batch`, `scan`, `lint`,
`unused-variables`, `program-flow`, `redundancy`, `business-rules`,
`lineage`, `diff`; not by `tokenize`, `preprocess`, `expand`, `gen-data`,
`decode`, `compare`, `gen-fixtures`, `codebase-graph`, `copybook-impact`,
`call-check`, `field-impact`, `jcl`, `le-info`, `config`.

### `--copybook-path` / `--define`

`parse` and every analyzer go through `_do_parse()`. With copybook paths:
`parse_cobol_with_expansion(..., process_conditionals=True,
defined_symbols=...)`, so `--define` reaches `>>IF`s inside members. The IBM
stand-ins (`DFHAID`, `DFHBMSCA`) are always appended last via
`with_system_copybooks()` — even under `--strict-copybooks` — so CICS programs
resolve `DFHAID`/`DFHBMSCA` while genuinely missing user copybooks still fail.
Unless `--strict-copybooks` (added by `_add_copybook_args(p, strict_flag=True)`),
the parse is lenient (`skip_missing_copybooks=True`), so a missing member stays
as written and `_hint_unexpanded_copybooks` names it on stderr ("N copybook(s)
not expanded (...); not found on the copybook path ..."), exit 0. A circular
COPY, or any missing user member under `--strict-copybooks`, is `error:
Copybook expansion failed ...` (exit 2). Without: `--define` runs `preprocess_conditional_compilation()` on
the raw source (keeping `>>SOURCE FORMAT` directives for the normalizer),
then `parse_cobol`. Conditional-compilation diagnostics (unknown `>>IF`
conditions, stray `>>ELSE`/`>>END-IF`, malformed `>>DEFINE`, unclosed `>>IF`)
are printed as `warning:` lines on stderr — by `preprocess`, and by `parse` /
analyzers given `--define` without `--copybook-path` — so deleted guarded
blocks are never silent. `scan` and `field-impact` take `--define` too
(`ScanOptions.defined_symbols`, same two paths inside the worker; the
directive warnings land in each unit's parse warnings) (#324). With `--copybook-path` the expander runs that pass
and `expand` reports them in `statistics.warnings`.

### Source layout (`--source-format`)

`--source-format {auto,fixed,free}` (default `auto`; exclusive with
`--free-form`; `lucille.toml` `project.source_format`) is taken by `parse`,
`tokenize`, `preprocess`, every `_build_analyzer_parser` subcommand, and the
hand-built `unused-variables`, `program-flow`, `redundancy`, `scan`, `lint`,
`business-rules`, `lineage`, `diff`, `field-impact`. `batch`, `expand`,
`gen-fixtures`, `codebase-graph` and `copybook-impact` always auto-detect
(their APIs expose no layout override; a config value is warned about, see
Bound dests).

| Value | Behaviour |
|-------|-----------|
| `auto` | Detect via `detect_fixed_format` (`preprocess/source_format.py`) (see [parser.md](parser.md)) |
| `fixed` | Always normalise — strips columns 1-6 whatever they hold |
| `free`  | Never normalise |

Reach for `fixed` when a layout defeats auto-detection, e.g. a sequence area
holding a tag with an internal space (a solid tag like `SAPR24` or `28486` is
detected). `--free-form` is the legacy, *weaker* hint: auto-detection may
still normalise source it classifies as fixed (scripts that always passed it
against fixed-format members rely on that). It is **not**
`--source-format=free`, which hard-disables normalisation.

`--debug-lines` / `--no-debug-lines` (`BooleanOptionalAction`, default off;
`lucille.toml` `project.debug_lines`, strictly a boolean, which
`--no-debug-lines` overrides) compiles fixed-format `D` lines as code instead
of dropping them (#334; see [preprocessing.md](preprocessing.md)).
`_source_format_kwargs()` adds `debug_lines=True` only when set; `scan`
forwards it as `ScanOptions.debug_lines`; `preprocess` passes it to
`normalize_fixed_format`. Subcommands without `--source-format` that parse
COBOL take it via `_add_debug_lines_arg()`; `gen-data` / `decode` /
`compare` / `jcl` / `le-info` / `config` have none (pinned by
`test_only_record_layout_subcommands_lack_debug_lines`).

### Selecting a program unit (`--program`)

A file can hold several `PROGRAM-ID`s (stacked or nested), and every analyzer
is program-scoped, so a report is about ONE unit — by default the outermost.
A contained program would otherwise come back "clean" because it was never
examined:

* `--program NAME` (every `_build_analyzer_parser` subcommand, plus
  `unused-variables`, `program-flow`, `redundancy`, `lint`, `business-rules`,
  `lineage`) selects a unit case-insensitively via
  `CobolProgram.find_program_unit`; an unknown name fails listing the units
  there, never a report about a different program.
* A multi-unit file's reports carry `"program_units"` in the header; a
  single-program file's output is unchanged, key for key.
* `lint` and `program-signature` cover every unit unless `--program` narrows
  it. `scan` reports every unit of every file; `diff` has no `--program`
  (contained programs appear as a caveat). `field-impact --program` and `jcl
  --program` mean something else (the PROGRAM-ID owning FIELD; the steps
  running a program).

### Origin stamping (with `--copybook-path`)

With expansion, analyzer locations count lines of the *expanded* text.
`_parse_result_or_fail` keeps `ParseResult.expansion_source_map` on
`args._expansion_source_map`, and `_emit_report` stamps every analyzer
report (`analysis.lint.stamp_report_origins`): each `location` gains a
sibling `"origin": {"file", "line"}` naming the program or copybook the line
came from; `location` is unchanged. Locations under other keys get a sibling
of their own name (#367; `analysis.lint._ORIGIN_KEYS`): xref's `definition` →
`definition_origin`, program-flow's `exit_statement_location` →
`exit_statement_origin`. No map, no `origin` — except `lint`, which always
stamps. An existing `origin` is never overwritten. `gen-fixtures` is not
stamped (bare `line` keys under `bundle_version`); `business-rules --format
text` prints expanded-listing line numbers.

### Profiling flags

`--profile` / `--profile-top-n` / `--profile-output PATH` wrap the parse in a
`ProfilerContext` (see [parser.md](parser.md)) and embed timing/memory
metrics, or write a binary `.prof`. `--profile-output`, or a non-default
`--profile-top-n`, implies `--profile` (#328). A single-file
`--profile-output` naming an existing directory is an `error:` (exit 1)
before the parse; in `batch` it must be a directory (one `.prof` per file)
and a `.prof` name or existing file is an `error:`. Metrics embed only in
JSON, so `program-flow --format mermaid|dot` and `business-rules --format
text` warn on stderr rather than silently drop them.

**Nested profilers** (#274): a `ProfilerContext` entered while another
profiler is active (an outer `ProfilerContext`, a bare `cProfile`, anything on
`sys.setprofile` or `sys.monitoring`'s PROFILER_ID) skips cProfile — its
result has `function_profile_available: false`, empty `top_functions`, no
`.prof`, a `caveats` entry — while wall-clock, CPU and memory are still
measured. A second cProfile would silently replace the outer one on 3.11 and
raise on 3.12+. An inner context never stops a tracemalloc session it did not
start.

## Parsing subcommands

* **`parse`** prints the AST JSON; `json-path` (dotted) extracts a subtree,
  `--errors` shows errors only, `--stats` appends `ParseStatistics`,
  `--find-type T` lists nodes of a type (`ast.find_all_by_type()`). Exit 2 on
  a recovered-but-errored parse, `--find-type` included.
* **Source encoding** (#522): every subcommand that reads one COBOL source
  through `_read_source` (`parse`, `tokenize`, `preprocess`, `expand`,
  `gen-data`, `lint`, every analyzer subcommand) takes `--encoding ENC`,
  default detected as for a copybook (`read_program_source`, on
  `lucille.core.source_io.read_source`): a cp1252 /
  Latin-1 program is read, not refused as "not valid UTF-8". A lossy decode
  prints `warning: Lossy decode ...` on stderr; an unknown codec exits 1.
  `gen-fixtures` and `jcl` still read their own way. `lucille.toml` has no
  source-encoding key.
* **`batch`** parses in parallel (`lucille.core.isolated` worker processes); files positional
  and/or via repeatable `--glob 'src/**/*.cbl'`; `--workers` (CPU count),
  `--encoding` (detected); one JSON result per file, `--errors` / `--stats`
  per file. Exit 2 when any file has a `read_error` or `success=false`.
  `--copybook-path` (repeatable; `project.copybook_path`) switches to
  `parse_files_with_copybooks(skip_missing_copybooks=True)`: a missing member
  stays as written and the rest expand. `--strict-copybooks` passes False, so
  such a file is parsed with no COPY expanded, gets `copybook_error` and
  counts as failed (exit 2). That path runs in one process unless `--timeout`
  is given (the resolver cache is shared). Each entry has
  `unexpanded_copybooks` (from the parse's "was not expanded" warnings) when
  any COPY was left out, with or without `--errors`, and stderr has one
  `warning: N of M file(s) have copybooks that were not expanded` line.
* **`tokenize`** prints `{"source_file", "tokens": [{"type", "value", "line",
  "column"}]}` (`type` is the `TokenType` name) through
  `lexer._tokenize_source`, the same normalize-then-lex path as `parse`, with
  fixed-format comments kept as `COMMENT` tokens; lexer errors are ignored.

### `preprocess`

Prints the normalised, conditionally compiled free-form text on stdout.

* `--strip-directives` runs `strip_compiler_directives()` (PROCESS/CBL cards)
  first.
* Under `auto`, normalisation runs only when `detect_fixed_format` says
  fixed — running it unconditionally slices columns off free-form input.
* `>>IF` / `>>EVALUATE` / `>>DEFINE` are evaluated **with or without
  `--define`** (#271), so an in-source `>>DEFINE` counts and only one arm of
  `>>IF ... >>ELSE` comes out.
* Records split with `_lines.split_source_lines` (`\n` / `\r\n` / `\r` only):
  `str.splitlines()` would cut a comment record at a form feed / NEL / U+2028
  and emit its tail as code.
* Normalisation uses `source_format.normalize_with_recovery()`: an
  unterminated literal at EOF prints `warning: Unterminated string literal
  ...` and the recovered text, exit 0 (#372).
* Fixed-format only: column-72 overflow diagnostics (real content past column
  72, truncated) print as `warning:` lines — see
  [preprocessing.md](preprocessing.md).

### `expand`

Prints `{"source_file", **CopybookExpansion.to_dict()}`. `--copybook-path` is
repeatable (search order); `--max-depth` (100) caps nesting (`max_nesting_depth`). A missing /
circular / traversing COPY is `error: Copybook expansion failed ...`, exit 1.
Conditional compilation always runs in the expander, `--define` or not
(`process_conditionals=True`), so a program's own `>>DEFINE` reaches its
copybooks and only one arm of each `>>IF` survives; diagnostics go to
`statistics.warnings`. Gating it on `--define` printed both arms (#583, the
`expand` twin of #271).

Missing members are lenient by default, as in `_do_parse`: `expand_copybooks(
skip_missing_copybooks=True)` over `with_system_copybooks(paths)`, so a member
not on the path stays as written (with no path, every COPY does). The names go
in `unexpanded_copybooks` (`_missing_members()`, from `statistics.warnings`)
and a `warning:` line on stderr. `--strict-copybooks` restores the exit 1 below.

* `--keep-comments` puts each comment line's text back, in the program and in
  every inlined member. Expansion always blanks comments first (a `COPY`
  inside one must not expand); restoration happens after every substitution
  and moves no line. See [preprocessing.md](preprocessing.md).
* `--source-map` adds `source_location_map`: `{"<expanded line>": {"file",
  "line"}}` per expanded line — how a consumer maps a listing line back to a
  file a human edits. `lint` applies it automatically.

## Record data subcommands

Semantics (encodings, RDW, ODO trimming, FD `RECORD VARYING`, views,
compare rules) live in [generators/record-data.md](generators/record-data.md)
and [generators/decode-compare.md](generators/decode-compare.md); this
section covers what the CLI adds.

### `gen-data`

Synthetic data from a copybook (or a whole program's records). **CSV on
stdout** by default, so it pipes into a fixture file; `--output` writes
through the `csv` module so quoted cells round-trip.

* `--seed` pins the RNG (same seed and copybook, byte-identical output).
  `--list-records` (`{"source_file", "records": [{name, level, size}]}`) and
  `--describe` (layout plus rows, including the `seed` used — how to recover
  an unseeded run's seed) are the JSON modes. `--record NAME` picks a level-01
  (default the first; an unknown name lists the choices).
  `CopybookLayoutError` exits 1.
* **`--format record|hex`** emit the record image (COMP-3 packed, COMP
  big-endian, overpunched signs, ...) instead of display values. `record`
  writes raw bytes via `sys.stdout.buffer` or binary-mode `--output` (a COMP
  field routinely holds `0x0A`). The image is encoded **once** for whichever
  destination; the `--output` branch deliberately avoids
  `GeneratedDataset.write_records()`, which would encode a second time and
  hold both copies (a ceiling on a large `--rows`). `hex` annotates the same
  image field by field (offset, length, name, PICTURE, USAGE, value, bytes).
* Both force the byte-complete layout (`for_record_image()`: FILLER in,
  REDEFINES out, every OCCURS expanded) and say so on stderr, so
  `--include-filler`/`--max-occurs` never look silently ignored. Anything not
  modelled (SYNC alignment, IEEE-vs-hex float, ODO at maximum under `fixed`)
  goes to stderr for `record` and the header for `hex` — never swallowed.
* `--charset ebcdic` = cp037 DISPLAY bytes (IBM-037, the only EBCDIC code
  page; the flag's help says so) and EBCDIC sign zones (the sign
  convention follows the charset). `--endian` (`auto`: big for `ebcdic`, host
  order otherwise) applies to COMP-5 and COMP-1/2 only. `--record-separator
  newline` appends `\n` per record; `none` is a true RECFM=F image.
* **`--record-format fixed|variable|variable-bare|auto`** (record/hex only):
  `fixed` (default, so existing output never moves) writes every ODO
  occurrence; `variable` trims to each record's counter with a 4-byte RDW;
  `variable-bare` trims without RDW; `auto` is `variable` iff the record can
  vary. `--record-varying MIN:MAX` (or `MIN-MAX`) supplies an FD-style range
  for a bare copybook (a whole program's FD `RECORD VARYING` is read with no
  flag); passed alone it resolves to `auto`, while an explicit `fixed` still
  wins (argparse's default is `None` to keep the two apart). A range clamped
  to the record, or ignored because nothing is left, prints a `warning:` on
  stderr and a `* caveat:` in the hex header (#274). `hex` marks fields
  `(past record length)` / `(cut N/M bytes)`.
* The LRECL (or range) goes to stderr for `record` (raw bytes have no
  header) — the *declared* LRECL alongside the span the file happens to
  contain; `hex` puts it in its header with a `(RDW)` row per record. A
  DEPENDING ON counter outside the record is named on stderr and its table
  written at full length. A shorter 01 of a whole program is space-padded to
  the FD's LRECL so `decode` frames it the same way (#362).

### `decode`

The inverse of `gen-data --format record`: **bytes somebody else wrote plus a
copybook, back into a table**.

* Data file positional, copybook `--copybook`; the data file is optional only
  with `--list-views` (layout and every REDEFINES overlay with offsets,
  `length` / `overlay_length` — also how to learn what `--view` accepts).
  Its `framing_length` is the stride decode cuts the file at, a whole
  program's FD LRECL when longer than the record (then also as `lrecl`).
  `--record` goes through the same `select_record()` as `gen-data`.
* `--view` reads the bytes through an overlay, by short name
  (`ADDR-OVERSEAS`) or path (`CUST-REC.ADDR-OVERSEAS`); output is the whole
  record with the overlay in place (every occurrence inside a table), so
  `compare --view` can still `--key` outside it (#296).
* `--format csv` is byte-identical to `gen-data`'s CSV for the same layout;
  `json` adds offset, length, raw hex, `present`/`truncated`/`error` per
  field; `hex` is a byte pane with `! field: error` under bad fields.
* File-format flags are the same `EncodingOptions` as `gen-data`.
  `--record-format auto` resolves identically on both sides: variable for a
  DEPENDING ON table **or** a whole-program `--copybook` whose FD declares
  `RECORD VARYING` (`RecordDecoder.varying`) — judging by the layout alone
  reads `gen-data --record-format auto`'s RDW file as fixed-length garbage.
* `--record-length` (decode-only) cuts fixed-length records longer than the
  layout; a whole-program source defaults it to the FD's LRECL (largest 01, or
  a larger `RECORD CONTAINS`), so `--record HDR-REC` on a shorter 01 frames
  right (#362).
* `--max-records`/`--skip` page a file (a `--max-records` stop is not
  reported as trailing bytes). Negative values, or a non-positive
  `--record-length`, are errors (exit 1; 2 on `compare`).
* stderr always reports caveats, the count of fields that did not decode, and
  trailing bytes that are not a whole record (usually a wrong record length);
  **`--strict`** makes either of the last two exit 1 — the CI form of "does
  this copybook describe this file?".
* The copybook is decoded as `parse` reads source (`lucille.core.source_io`:
  BOM, UTF-8, EBCDIC records, cp1252, latin-1), so a Latin-1 accent in a
  comment no longer fails (it was a traceback before #496, then a one-line
  error until #367). `--encoding ENC` names the copybook's codec (as for
  `generate data`; `compare` takes it too). An unreadable file, or an
  `--encoding` that names no codec, is a one-line
  `error: Cannot read copybook FILE: ...`, as in `compare`.

### `compare`

Expected vs actual output of a batch run, field by field, one copybook.

* **Exit status follows `cmp`/`diff`**: 0 equal, 1 different (incl.
  differing trailing partial records, #250), 2 could not compare (unknown
  key/ignore name, unreadable or non-text file, layout error, unwritable `-o`,
  a `lucille.toml` error). Hence its own `_compare_fail()` (exit 2) and writer
  instead of `_fail()` / `_verbatim_out()`, whose exit 1 would mean "differ".
* LOW-VALUES vs spaces padding in a text field is a difference without
  `--compare-bytes` (#287), except in FILLER, which only `--compare-bytes`
  checks; when two values print the same, the text report adds their hex.
* `--key` (repeatable) pairs by key; `--ignore` (repeatable) drops a column,
  a field name (every occurrence) or a group; both are checked against the
  layout (a typo is exit 2 listing valid columns).
* File-format flags are shared with `decode` (`_add_record_file_args()`,
  same `lucille.toml` `data:` settings); both files use the same options.
* `--format text` (default) uses 1-based record numbers; `json` is
  `CompareResult.to_dict()` plus the three input paths, 0-based.

## gen-fixtures

Points at a whole **program** and produces mock in-data / assert-on stubs for
every boundary it touches (files, CALL/DYNCALL, SQL, CICS, DLI, console
ACCEPT); see [generators.md](generators.md) (program fixtures — phase
numbers below are that initiative's) and `design/cobol/fixture-bundle-schema.md`.

* `--copybook-path` (repeatable) expands COPYs first; an unresolved member
  refuses (`ProgramLayoutError`, exit 1) rather than generate from a layout
  with a hole.
* `--callee-path DIR` (repeatable) finds a statically-CALLed program's source
  (`NAME`, `name` × `""`/`.cbl`/`.CBL`/`.cob`/`.COB`) to resolve its LINKAGE
  writes for the argument-direction ladder's "callee source" rung; a pair in
  one compilation unit (`contained_programs`, e.g. `subprogram_demo.cbl`)
  needs none.
* `--rows` (10) is per **READ** boundary's sequence; every other IN boundary
  (SQL SELECT/FETCH, ACCEPT, CALL argument) gets one value. A negative
  `--rows` / `data.rows`, or `--max-occurs` below 1, is an `error:`, exit 1
  (#327). `--max-occurs N` caps occurrences per OCCURS table.
* `--seed` gives byte-identical JSON; per-boundary sub-seeds mean adding one
  boundary never reshuffles another's values.
* `--scenarios happy` (default) is the single unconstrained scenario (Phase
  3); `branches` targets every reachable, satisfiable arm; `all` adds the
  empty-input / error-status / boundary-values families. Both go through
  `ScenarioPlanner` (Phase 5) via `generate_with_scenarios_from_file` (Phase
  6) and fill `scenario_coverage` (`null` under `happy`).
* `--format csv-dir` needs `--output DIR`: one CSV per file-shaped fixture at
  `DIR/<scenario-slug>/<KEY>.csv` plus `DIR/MANIFEST.json` — the bundle with
  each `sequence` emptied to `[]` (never a hint string, so it stays
  type-compatible) and a `csv_path` per fixture (or `null`, e.g. a
  STATUS_ONLY boundary).
* `--list-boundaries` runs Phases 1-2 only: `{"source_file", "boundaries":
  [{category, key, paragraph, line, direction}]}` — the cheap cross-check
  against a consumer's own walk.
* `--strict` exits **2** (1 stays "could not run") when `bundle.unresolved` is
  non-empty, including any arm whose scenario data *violates* it (#244).
* A missing COPY member is lenient by default
  (`analyze_from_file(strict_copybooks=False)`): it is left out of the layout,
  each one is an `unresolved` entry (so `--strict` exits 2 on it) and stderr
  says how many. `--strict-copybooks` restores the `ProgramLayoutError`,
  exit 1. `--list-boundaries` works the same way.

## Single-file analyzers

Each takes `file` plus **A** (and **+prof** per the
[reference](#subcommand-reference)), parses once, and emits the analyzer's
`to_dict()` via `_emit_report`. Semantics: [analysis.md](analysis.md).

| Subcommand | Runs / reports |
|---|---|
| `analyze` | `DynamicCallAnalyzer`: dynamic `CALL` targets only (`called_program`, `is_dynamic`, `possible_values`, plus `"possible_values_incomplete": true` when the set is not fully resolvable, so it never reads as exhaustive). Not an all-analyzers summary |
| `dead-code` | `DeadCodeAnalyzer`: unreachable paragraphs/sections; one referenced only from dead code is dead too (#384) |
| `program-flow` | `ProgramFlowAnalyzer` CFG; `--format json` (`report.to_dict()`), `mermaid` / `dot` (`generators/flowchart.py`'s `MermaidFlowchartGenerator` / `DotFlowchartGenerator`) |
| `recursion-check` | `RecursionRiskAnalyzer` (builds its own flow graph): `cycle_details` cycles (`PERFORM_RECURSION` HIGH; `GOTO_LOOP`/`MIXED` HIGH or MEDIUM by escape route) and self-recursive CALLs (HIGH) |
| `complexity` | `ComplexityAnalyzer`: per-paragraph McCabe and `extended_complexity`, nesting, fan-in/out, LOW/MODERATE/HIGH `rating`, program summary (`total_complexity`, `mean_complexity`, `goto_density`, ...) |
| `health` | `TechnicalDebtAnalyzer`: 0-100 score, A-F grade, components, `top_offenders`, `complexity_summary`/`redundancy_summary`. A file parsed with errors exits 0 with `"grade": null`, nonzero `parse_error_count` and a caveat (#397); a COPY member not found keeps the grade with a caveat naming it (#897) |
| `io-sequence` / `move-type-check` / `linkage-check` / `language-env` | `IOSequenceAnalyzer` / `MoveTypeChecker` / `LinkageChecker` violations; LE function/service usage |
| `ims-dli` | `IMSSegmentAnalyzer`; `is_ims_program` = `ast.has_ims() or ast.uses_ims_interface()` (a CBLTDLI / AIBTDLI / CEETDLI caller is IMS without `ENTRY 'DLITCBL'`, #398) or a call to a wrapper `lucille.toml` declares (`[wrappers.NAME]`, `_declared_wrappers`; a bad table is a usage error); `primary_segment` is a call's **last** segment |
| `data-items` | `compute_program_data_items()`: `{"items", "unresolved"}` — offset, length, REDEFINES chain, OCCURS min/max, level-88 values, every DATA DIVISION section ([generators/record-data.md](generators/record-data.md)). A bare copybook is wrapped like gen-data's (`args._wrap_copybook_fragment`, read by `_do_parse`); a file with no DATA DIVISION exits 1 instead of printing `"items": []` (#536). A wrapped copybook with no 01 / 77 is grouped under gen-data's made-up `<STEM>-RECORD` (`_group_fragment` runs `group_fragment_records` on the parse, names in `args._fragment_records`), one caveat per made record (offsets and SYNC slack count from its start, not the copying record's), so its offsets match gen-data's; an item outside every 01 gets an `unresolved` line (#555) |
| `dclgen-check` | `DclgenChecker().check(ast)`: `violation_count`, `checked_count`, `unchecked_count`, `worst_severity`, `tables`, `violations`, `checked`, `unchecked`, `ambiguous_columns`; also a lint rule |
| `redundancy` | `RedundancyAnalyzer`: `dead_code`, `unused_variables`, `clone_groups`, `paragraph_fingerprints` (only exposed here). Hand-built for `--min-clone-statements`, shared with `scan` via `_add_min_clone_statements_arg` so the two cannot disagree on what a clone is |
| `xref` | `XrefReport`: `entries` (`definition`, `references`, `reference_count`), `undefined`, `caveats` (+ the parser's unexpanded-COPY warnings, which explain fields looking undeclared), `duplicate_declarations`, `summary` |
| `program-signature` | `{"signatures": [...]}` for **every unit** by default (a caller may target a contained program); `--program` narrows |
| `sql-cics-check` | `SqlCicsReport`; lint rule id `sql-cics-check` |

**`unused-variables`**: `--exclude-copybook-variables` drops unused items that
came from an expanded COPY. It needs `--copybook-path` (else a stderr warning
notes the no-op) because provenance comes from a second parse *without*
expansion (`_parse_without_copybook_expansion`) diffed against the expanded
AST — `expand_copybooks`'s own line tracking cannot answer it.

**`business-rules`**: decision / validation / calculation rules, the level-88
glossary, a rule-to-data lineage table. `--format text` renders
`BusinessRuleReport.to_text()`; `--include-technical` keeps file-status / EOF
/ SQLCODE / EIBRESP rules flagged `technical` (otherwise only counted in
`summary.technical_rules_excluded`). Hand-built
(`_build_business_rules_parser`) only for those two flags.

## lint

`LintAnalyzer` ([analysis.md](analysis.md)): several analyzers over **one**
parse, one severity-graded finding list.

* `--rule` ids are the analyzer subcommand names (`dead-code`,
  `unused-variables`, `move-type-check`, `io-sequence`, `linkage-check`,
  `recursion-check`, `complexity`, `dclgen-check`, `sql-cics-check`), the
  bug-pattern rules (`truncation`, `subscript-range`, `next-sentence`,
  `perform-range`, `file-status`, `uninitialized`, `obsolete-verb`), the
  compiler-check rules (`undefined-name`, `value-clause`, `data-layout`,
  `comparison`, `search-table`, `divide-by-zero`, `subscript-usage`,
  `procedure-structure`, `corresponding`, `arithmetic-operand`; see

  code-pattern rules (`constant-condition`, `duplicate-branch`,
  `self-assignment`, `stop-run-in-subprogram`, `string-pointer`,
  `loop-variable`, `evaluate-other`, `nesting-depth`; see
  [analysis/lint.md](analysis/lint.md)), `line-length` and `call-check`.
  Argparse `choices` rejects an unknown id (exit 2) so a typo never reads as
  "found nothing" (`test_lint_subcommand.py::test_unknown_rule_is_rejected_by_argparse`).
  Selection is normalized to canonical order; `--disable RULE` (`lint.disable`)
  removes rules from it. `--min-severity` filters *after* the rules run, so
  summary counts match what is shown; with no flag and no `lint.min_severity`
  it is `warning` for `--format text`/`github` (a person reading) and `info`
  for `json`/`sarif` (a consumer that filters for itself) --
  `_lint_min_severity`.
* **Policy order in `_lint_one`**, after the source map and line-length:
  `apply_severity_overrides` (`--severity RULE[/KIND]=LEVEL`, else
  `lint.severity`; `_lint_severity_overrides`, a bad value exits 2), then
  `apply_suppressions` (inline `cobol-lint:` comments, read from each
  finding's origin file), then `apply_baseline` (`--baseline`/`lint.baseline`,
  read once per process by `_load_lint_baseline`; missing file exits 1),
  then `--min-severity`. `summary.suppressed` / `summary.baselined` count
  what was hidden; text adds `; N suppressed; M in baseline`. Details of the
  three: [analysis/lint.md](analysis/lint.md).
* **`--write-baseline FILE`**: `_lint_one` skips the baseline and the
  severity filter, `_write_lint_baseline` records every file's findings
  (`baseline_document`, paths relative to FILE's folder) and then trims the
  reports for display; the run exits 0 whatever `--fail-on` says.
* **Copybooks lint leniently** (as every `_do_parse` subcommand does unless
  `--strict-copybooks`): `_do_parse` appends the IBM stand-ins
  (`preprocess/_system_copybooks.py`: `DFHAID`, `DFHBMSCA`, searched last)
  and passes `skip_missing_copybooks=True`; each member still missing is a
  caveat (`... the COPY was left as written; no rule saw what it declares`)
  instead of exit 1. Only with a `--copybook-path`: without one no COPY is
  expanded at all.
* `--format json`: header plus `findings` / `rules_run` / `failed_rules` /
  `caveats` / `summary`. `--format text`: `file:line:column: severity [rule]
  message` per finding (the prefix editors and build logs parse), `note:`
  lines for caveats and failed rules, a summary line; a finding with no
  location prints as `file: severity ...`.
* Exit: 0 completed (findings alone never change it), 1 unreadable / no AST /
  unwritable output, 2 argparse (or no FILE/`--glob`/`--files-from`/
  `--changed-since` at all), 3 `--fail-on` threshold hit.
* **`--format github`**: one `::error`/`::warning`/`::notice` workflow
  command per finding (info is `notice`; GitHub has no info level),
  `title=cobol-lint [rule]`, placed like text output (origin file and line,
  on-disk column when known). Paths are made relative to `$GITHUB_WORKSPACE`
  (else the cwd) when inside it (`_github_path`); values are escaped
  (`_github_escape`: `%`, CR, LF; `:` and `,` in properties). Caveats and
  failed rules print as plain `note:` lines. No problem matcher needed.
* **`--callee-path DIR`** (repeatable; `project.callee_path` in lucille.toml)
  turns on `call-check`: `_lint_one` runs `add_call_check_findings` before
  `apply_source_map`, through one process-wide `CalleeResolver` per
  (callee dirs, copybook dirs) (`_LINT_CALLEE_RESOLVERS`), so a multi-file
  run parses each CALLed program once. A CALL target with no source under
  the directories is a caveat, not a finding. Without `--callee-path` the
  rule does not run and is not in `rules_run`.
* **Several files** (`_lint_many`): more than one FILE, or any of `--glob`,
  `--files-from`, `--changed-since`, `--new-code-since`. `--exclude` / `lint.exclude` globs
  (`_lint_excluded`, fnmatch, `*` crosses folders) drop files first, with a
  `note:`. Each file runs through `_lint_one` isolated (`_lint_one_isolated`:
  `_fail`'s `SystemExit` and any exception become a `failures` entry, its
  stderr passed through), so one bad file never stops the rest; it returns
  the report and the identification dict, not the AST, because
  `_lint_files_parallel` runs files in `--workers` processes (default the CPU
  count, `lucille.core.isolated` workers, order kept; 1 = in process). NIST's 459
  programs: 96 s before, 62 s in one process (one parse per file), 16 s on 4 cores. Text/github print every file's findings, then
  `could not be linted` lines, then one total (`N finding(s) in M file(s):
  ...`); json is `{files: [{source_file, program_id, ...report}], failures:
  [{source_file, error}], summary: {file_count, linted, failed, total, error,
  warning, info, suppressed, baselined}}` plus `changed_since: {ref, changed_files, via_copybook}`;
  sarif is one log with a notification per failure. Exit 2 if any file
  failed (the code `scan` uses), else 3 if any file hit `--fail-on`. `--profile` is ignored with a
  warning. One FILE alone keeps the single-file shapes above unchanged.
* **`--changed-since REF`** (`cli/_changed_files.py`): files changed between
  `git merge-base REF HEAD` and the working tree (committed, staged,
  unstaged), plus untracked non-ignored files; deletions dropped. A program
  is linted when it changed, or when it COPYs (or `EXEC SQL INCLUDE`s) a
  changed copybook at any depth (members read with `extract_copy_statements`,
  copybooks found by name in the `--copybook-path` directories; a `note:` on
  stderr says which copybook pulled each one in). Candidates are the
  FILE/`--glob`/`--files-from` set when given, else every git-tracked or
  untracked program with an `--extension` (`project.extensions`) outside the
  copybook directories. A changed file counts as a copybook when it has no
  program extension or sits in a copybook directory. Nothing changed: a
  clean run, exit 0 (empty json/sarif still written). git missing, not a
  work tree or an unknown REF: exit 1, with a hint about `fetch-depth: 0`.
* **A revision flag** (`--changed-since`, `--new-code-since`, `check
  --since` / `--baseline`) refuses a value that starts with `-`
  (`core.cli_flags.git_revision`, exit 2), and `_changed_files.changed_files`,
  `_new_code.new_code_since`, `check.merge_base` and `check.tree_listing` refuse one too: git would read
  it as an option (#25).
* **`--new-code-since REF`** (`cli/_new_code.py`, Sonar-style new-code
  gate): `new_code_since()` reads `git diff -U0 -M <merge-base>` (plus
  untracked files, which are new as a whole) into a `NewCode` of added or
  edited line numbers per absolute path. In `_lint_one`, after the baseline
  and before `--min-severity`, `apply_new_code` drops each finding of a
  `new`-scoped rule whose origin file and line (else the program and its
  line) is not new code; a finding with no line survives only in a wholly
  new file. The count is `LintReport.outside_new_code` (`None`, and absent
  from `summary`, without the flag); text adds `; N outside new code`, json
  adds `new_code: {ref, default_scope, rule_scopes, changed_files}`.
  **`--scope`** (`parse_scopes`, in `config/_lint_scope.py` so `config` never
  imports `cli`; validated in `_lint_prepare_scopes`, exit 2
  on a bad value): bare `new`/`all` is the default for every rule (default
  `new`), `RULE=…`/`RULE/KIND=…` one rule (`scope_of`: KIND beats rule beats
  default); `lint.scope` in lucille.toml is `new`/`all` or a `{default: …,
  rule: …}` mapping. File selection (`_lint_selection`): every rule `new`
  (`every_rule_new`) lints only the `--changed-since`-style selection;
  otherwise every candidate (FILE/`--glob` or all tracked programs).
  Without `--new-code-since`, `--scope` changes nothing. The GitHub Action
  (the repository root's `actions/cobol-lint/action.yml` +
  `scripts/cobol/github-action/lint.sh`, guide `design/cobol/github-action.md`)
  maps its inputs onto these flags (lucille installed into a venv under
  `$RUNNER_TEMP`, run through `LUCILLE_PYTHON`; python3 older than 3.11 is an
  `::error::`, #214); with no base and no paths it passes
  `--new-code-since HEAD --scope all` to lint every tracked program.
* **`--summary-file FILE`** (`_write_lint_summary`): appends Markdown
  (scope line, totals, per-rule table, what was hidden, failures, up to
  `_SUMMARY_FINDING_LIMIT` = 200 findings sorted by severity) to FILE, e.g.
  `$GITHUB_STEP_SUMMARY`. Single- and multi-file runs; an unwritable file is
  a warning, not a failure.
* **pre-commit**: the repository root's `.pre-commit-hooks.yaml` ships `cobol-lint` (the staged
  programs) and `cobol-lint-changed` (`--changed-since HEAD`,
  `pass_filenames: false`, so programs using a staged copybook are linted
  too); both default to `--fail-on error`. CI recipe: `design/cobol/ci-lint.md`.
* **Parse errors are findings** (#249): a partial AST lints quietly, so
  `_cmd_lint` runs `add_parse_errors()` over `result.errors` before the
  source map and the severity filter — each a `rule: "parse"`, `severity:
  "error"` finding (`kind` = error code or class name). `--fail-on` (any
  level) then exits 1 on a non-COBOL file; without it the exit is 0 and the
  partial findings stay usable. `parse` is not in `RULES`, so `--rule` neither
  selects nor drops it.
* **Every program unit** by default (a contained program left unexamined
  would read as clean); `--program` narrows.
* **`--copybook-path`** expands COPYs so MOVE operands resolve; grades an
  unused copybook item `info` and a program-declared one `warning` (the
  `unused-variables` set difference); and gives real origins — a finding in
  an inlined member names the *copybook*; one the map cannot place has no
  `origin`. `_lint_copybook_item_names` reads it off the expansion source map
  (an item declared on a line that maps to another file came from a
  copybook; a name the program also declares itself is left out), over
  `program_units()` of the (possibly `--program`-narrowed) AST -- no second,
  unexpanded parse any more —
  `test_nested_program_units.py::TestCopybookProvenanceCoversEveryUnit`.
* **On-disk columns** (#301): analyzer columns count the *normalized* text
  (fixed-format columns 8-72, 7 short of an editor). `_lint_column_offset`
  judges the program as `CobolParser` does (`--source-format`, else
  `detect_fixed_format`), each copybook as the expander did
  (`_looks_fixed_format`, which follows the program's format on a tie), and gives a line after `>>SOURCE FORMAT FREE`
  (`free_format_flags`) no shift. `analysis.lint.fixed_format_column_offset`:
  fixed listing + fixed file 7, fixed listing + free member 0 (re-padded by
  7), free listing + fixed member 6 (only the sequence area is cut), free
  throughout 0.
* **Lint always stamps `origin`** (the file itself when nothing is expanded),
  so `origin.column` is the on-disk column and text prints it;
  `location.column` stays the analyzer's. Compare `origin.file` with
  `source_file` to know whether copybooks were involved. Text omits a column
  it cannot vouch for (`LintFinding.column_known` False, an unreadable
  copybook, a line outside the map): `file:line:`, no `origin.column`. Known
  gap: `>>SOURCE FORMAT IS FREE` *inside a copybook* leaves columns off by one.

## scan

Many files, one process: parse *and* analysis run in workers and only report
dicts come back, so a worker's peak memory is one file's AST.
`src/lucille/cobol/portfolio.py`, not `batch.py` (see [batch.md](batch.md)).

* `--analyzer` takes repeated or comma-separated names (`parse_analyzer_list`):
  `health`, `redundancy`, `complexity`, `dead-code`, `unused-variables`,
  `lineage` (the `FieldFlowReport` `field-impact` joins); default
  `health,redundancy`. Unknown names exit 1 from `scan_files` (argparse
  `choices` would reject the comma spelling).
* `--clones` (needs `redundancy`; otherwise no groups rather than an empty
  result) merges paragraph fingerprints into cross-file groups
  (`cross_file_clone_groups`), Type-1 over Type-2, ranked by *duplicated
  volume* (statements x members), NOT by spread: every shop's near-identical
  four-statement `0000-MAIN-PROCESS` would bury a sixteen-statement verbatim
  copy.
* With `--copybook-path`, a paragraph expanded from a PROCEDURE DIVISION
  copybook carries its `origin`; members sharing an origin are one source
  included several times, so `--min-clone-members` and the ranking count
  *distinct sources* (`source_count`) (#352). A copybook paragraph only ever
  arriving by COPY forms no group; one also pasted into another program does.
* `--files-from FILE` (`-` = stdin; `#` comments and blanks skipped; lines
  stripped so a Windows `\r` never joins a path) exists because a Windows
  command line caps at 8191 characters and the COBOL Analyzer extension spawns
  via `shell: true` there. An unreadable list exits 1 rather than scanning
  nothing.
* A directory named as a file (argument or `--files-from` line) exits 1 with
  `X is a directory; pass the files in it, e.g. --glob 'X/**/*.cbl'`, and a
  `--glob` drops the directories its `**` walks through (#737; shared with
  `batch` via `_collect_scan_files`). Before, each one was a `failures` entry
  reading "Encoding error ... Is a directory".
* `--source-format` reaches the parse as `ScanOptions.free_form` +
  `ScanOptions.preprocess_fixed`, the pair `_source_format_kwargs()` hands
  every single-file subcommand (forwarding only `free_form` would leave
  `fixed` auto-detecting).
* Output: `scan_version` (check it first), `analyzers`,
  `min_clone_statements`, `summary` (`file_count == scanned + failed` by
  construction), `files[]`, `failures[]`. An unreadable/unparseable file is a
  `failures` entry; an analyzer raising on one unit lands in that unit's
  `failed_analyzers`, other reports intact; a failed copybook expansion still
  scans unexpanded with `copybook_error`. Every unit is reported with its
  nesting `depth`.

## lineage / field-impact

`lineage` runs `FieldFlowAnalyzer` on one program (ports, edges,
port-to-port summary, key uses; edges origin-stamped). `--field` traces one
data item (a single-report `LineageGraph`). See [analysis.md](analysis.md).

`field-impact` parses every `.cbl/.cob/.cobol` under PATH through
`scan_files(..., analyzers=("lineage",))` and joins the reports in a
`LineageGraph`. Start: FIELD (narrow with `--program`), `--table
[SCHEMA.]TABLE.COLUMN` or `--dataset DSN` — exactly one. Bindings: `--jcl`
(needs lu jcl; `--proc-path` is a flat PROC folder or a JCLLIB base,
repeatable and searched in order, the first folder doubling as the JCLLIB base)
and/or `--bindings` (`{"bindings": [...], "passthroughs": [...]}`, dict forms
of `DatasetBinding` / `Passthrough`; `jcl --bindings` output works as-is: a
row with no `program` or `dataset` is skipped, and a malformed row is a
one-line `error: --bindings: ...` naming it, exit 1, never a traceback). `--depth` caps the joins a path crosses
(dataset or table hop into another program, or a CALL). JSON:
`ImpactResult.to_dict()` + `graph` (statistics, opaque callees, unjoined DDs,
caveats, incl. JCL steps `bindings_from_jobs` could not read, passed as
`join_caveats`) + `problems` (files with no report, JCL that did not parse
or expand). Text groups hits by program with their paths -- item hits and
port hits (`port console:SYSOUT@0+4 line 23 [display]`, an unbound DD, a
CALL argument), the same hits as the JSON (#528) -- then `Unjoined:` and
`Problems:`. Exit 0 when the start was found (hits or not, including a
declared field no value flows through, #546); 1 when no source produced a
report (problems printed first), the start matches no declared item (report
still printed with `"start_found": false`), or on an argument error. Files
that failed while others parsed stay in `problems` only.

**Unexpanded copybooks are a caveat** (`_unresolved_copybook_caveat`): any
file whose `FileScan` has `unexpanded_copybooks` or a `copybook_error` is
named in one leading entry of the result's `caveats` (field-impact and
widen-check alike: "copybooks not expanded in N program file(s): ... (members:
...); field flows in those members are missing ..."), and a start that
matches nothing adds the same text to the exit-1 error. Before, GenApp's
`field-impact CA-CUSTOMER-NUM` reported 2 of 21 programs with nothing said;
MCP `impact_of_change` already had the `unresolved-copybook` caveat. Pinned
by `tests/cobol/regression/test_impact_unresolved_copybook_caveat.py`.

## diff, codebase-graph, copybook-impact, jcl, le-info

Their arguments do not fit `_build_analyzer_parser`'s single-`file` shape, so
each builds its own parser (`_cmd_diff`, `_cmd_codebase_graph`,
`_cmd_copybook_impact`, `_cmd_jcl`, `_cmd_le_info`).

### `diff`

`lu cobol analyze diff old/PROG.cbl new/PROG.cbl`. `--format text` renders
`DiffReport.to_text()` (`+`/`-`/`~`); `--rename-threshold` (0.0–1.0, default
0.8; 1.0 = identical bodies only; out of range exits 1) is the similarity
before an unmatched pair is a rename rather than remove + add. Both sides go
through the single-file parse helper by swapping `args.file`, so
`--source-format`, `--dialect`, `--copybook-path` and `--define` apply
identically — different options per side would make the diff meaningless.
JSON is `{"old_file", "new_file", **report.to_dict()}`. With a copybook
expansion each change's `old_location` / `new_location` counts lines of that
side's expanded text, so `_stamp_diff_origin` adds `old_origin` /
`new_origin` (`{file, line}` on disk) from that side's source map, the way
`_emit_report` stamps `origin` (CMD-C6). No `--program`.

### `codebase-graph` / `copybook-impact`

```bash
lu cobol analyze codebase-graph ./src --copybook-path ./copybooks --format mermaid -o graph.mmd
lu cobol analyze copybook-impact CUSTREC ./src --copybook-path ./copybooks
```

Both take **one directory to walk, or any number of source files**.
`--extension` (repeatable, with or without the dot; `lucille.toml`
`project.extensions`), `--workers` (by input size), `--copybook-path`.
`codebase-graph --format dot|mermaid` uses `to_dot()` / `to_mermaid()` (the
flowchart renderer's conventions). `copybook-impact` takes the member first
(bare name, file name or path) and emits `ImpactReport.to_dict()`:
`direct_programs`, `transitive_programs`, COPY `chains`, the member's
`fields`, `unresolved`, `summary`.

### `jcl`

| Flag | Meaning |
|------|---------|
| `--dd-map` | Only the `ddname -> datasets` mapping (what `SELECT ... ASSIGN TO ddname` resolves through) |
| `--bindings` | One row per DD binding (ddname, dataset, step, job, DISP, RECFM, LRECL, program) instead of the job structure; usable as `field-impact --bindings` input |
| `--program NAME` | Only the steps that run this program (`PGM=`, or `RUN PROGRAM` under IKJEFT01, the DFSRRC00 `PARM` program); filters `--dd-map` (DD names *and* datasets of those steps only) and `--bindings` to the same steps. A name no step runs prints the empty view, then exits 1 (#493) |
| `--proc-path DIR` | Cataloged procedures and INCLUDE members (one per file, named after it; repeatable, in order). Without it only in-stream procedures expand; other `EXEC proc`s go to `unresolved` |
| `--strict` | **Exit 1** when any card could not be parsed (exit 2 means the run failed) |

Not COBOL, so no COBOL parse flags. Reads JCL through `lucille.jcl`, part of
the same distribution. See [jcl.md](jcl.md).

### `le-info`

`lu cobol analyze language-env --lookup [CEEDAYS NUMVAL-C ...] [--kind service|function|all]`.
The only subcommand reading **no source**: it dumps
`dialects/le_signatures.py`'s catalogue for the COBOL Analyzer's LE hover, so
its shape is pinned by `catalog_version`. No name: `{catalog_version,
reference, services[], services_without_signature[], functions[]}`; names:
`{catalog_version, reference, entries[]}` in the order asked. A name the
dialect knows but the catalogue cannot describe has `"parameters": null` and
a note. When every name is unknown it exits 1; when only some are, the known
ones are answered, the rest listed under `unknown` with a stderr warning, and
it exits 0 (a sweep passing every name it found lost them all to one bad one).
A reserved word (`PIC`) is called that in the message. `--kind` restricts
both forms.

## check

`lu cobol check edits` is the post-edit safety net: the references a change
broke, in the files it touched **and** in every program and job those
reach. `cli/commands/check.py` decides what to check and runs the baseline;
`analysis/reference_check.py` (`ReferenceChecker`) checks
([codebase.md](analysis/codebase.md#referencechecker--unusedcodeanalyzer)).
Findings, renamed-file keys and the rerun hint name files relative to the
root with `/` on every OS, like `lu cobol lint`, and so do the paths
`lu cobol init` and `ask` put into commands and `lucille.toml`.

```bash
lu cobol check edits --format text                 # working tree vs HEAD
lu cobol check edits --since origin/main --format github   # CI on a pull request
lu cobol check edits --hook                        # Claude Code PostToolUse hook
```

1. **Change set.** FILE arguments; else git: `git diff --name-status -M`
   against the baseline commit plus untracked files (`changes_since`), so
   deleted files and renames (old -> new) are known. `--hook` takes the
   `tool_input.file_path` of the event on stdin and stays silent (exit 0)
   for a file that is not a program, copybook, JCL or PROC.
2. **Layout** (`discover_layout`): one walk of `--root`, skipping dot
   folders and `node_modules`/`venv`/`build`/... Programs by extension
   (`.cbl .cob .cobol`, or `--extension`), JCL `.jcl .job .jcljob`, PROCs
   `.proc .prc`. A folder list not given by flag or `lucille.toml` is
   discovered: copybook path = folders holding `.cpy .copy .cpyb .cbk .inc`,
   callee path = folders holding programs, procedure path = folders holding
   PROCs or JCL (a caveat says so). A `.jcl` member of a *configured*
   procedure folder is a procedure, not a job.
3. **Plan** (`plan_check`): a changed program; every program COPYing a
   changed or deleted copybook (`select_changed_programs`, nested COPYs
   too); every program naming a changed / deleted program's stem or
   PROGRAM-ID (current and baseline) in a quoted literal; every JCL / PROC
   member naming it as a word; every JCL member that `EXEC`s a changed PROC;
   every changed JCL / PROC member. Each checked file carries its reason
   (`changed`, `COPYs CUSTREC`, `names SUBPGM`, `runs PROG1`,
   `invokes NIGHTLY`).
4. **Baseline** (`run_check`): unless `--all` or `--baseline none`, the same
   files (a renamed one under its old name) and everything they resolve
   against (the three folder lists) are read from the baseline commit with
   `git cat-file --batch` into a temporary tree and checked again; only
   findings the baseline lacked are reported
   (`ReferenceCheckReport.new_since`, by line-free fingerprint, a multiset;
   a renamed file's old findings are moved to its new name first).
   `summary.preexisting` counts what was left out.

`--format text`: `file:line: severity [rule] message`, a summary line, then
the reason each file reached through the change was checked, then caveats.
`--format github`: `::error`/`::warning`/`::notice` workflow commands (a
finding at or above `--fail-on` is `::error`). `--hook` prints only the
findings at or above `--fail-on` to stderr, headed `lu cobol check edits:`,
each naming the program it came through (`(src/PROG2.cbl COPYs CUSTREC)`),
and exits 2 -- which Claude Code hands back to the agent. A failure of the
check itself exits 1 under `--hook` (shown to the user, never blocking).

The Claude Code plugin runs it after every Edit/Write/MultiEdit through
the root marketplace's `cobol` entry -> `ai/plugins/cobol/hooks/check-edit.sh` (a grep keeps other files to one
process; `lucille` from PATH, else `uvx --from` the plugin's own `packages/lucille`
(`$CLAUDE_PLUGIN_ROOT`, else four folders up from the script; never the git
default branch, #85; a missing source is a message, exit 1; the
`[tool.uv] cache-keys` in `pyproject.toml` make uv rebuild when the source
or the shipped `ai/` files change, so an updated plugin never runs a stale
cached build, #184);
`COBOL_CHECK_HOOK=off` disables it). The root `.pre-commit-hooks.yaml` has
`cobol-check`.

## unused

```bash
lu cobol analyze unused ./src --copybook-path ./copybooks --jcl ./jcl --proc-path ./proc
```

`_cmd_unused` (`commands/codebase.py`) builds the graph like
`codebase-graph` (one directory or a file list), reads `--jcl` with
`jcl_runs_from_files` (folders walked for `.jcl`/`.job`/extensionless files)
and prints `UnusedCodeAnalyzer(...).analyze()` (`--format text`:
`UnusedCodeReport.to_text()`). Exit 2 when a file failed, like
`codebase-graph`.

## ask, init and the question subcommands

`ask`, `init`, `defs`, `jcl` (`lu jcl analyze programs`) and the question
subcommands (`slice`, `brief`, `callers-of`, `where-from`, `find-statements`,
`change-scope`, `dataset-users`, `jobs-running`) are `lucille.workspace`'s
commands: [../workspace/index.md](../workspace/index.md). They still run in
this command line: `cli/parse.py` holds a slot for each (`COMMAND_SLOTS`:
`questions`, `jcl`, `defs`, `ask`, `init`), which the caller fills with
`lucille.workspace.api.cobol_commands()` through
`lucille.cobol.api.main(argv, prog, commands=...)` (the `lucille` controller
does; `python -m lucille.cobol` and a call with none load them by name,
`_default_commands`; a mapping that leaves a slot out raises `ValueError`). cobol keeps their names in its tables (verbs, help
groups, `_format` defaults, `_project_config.WORKSPACE_COMMANDS`), so their
flags, `lucille.toml` handling and output formats are unchanged.


On a checkout with several folders: `analyze codebase-graph` and
`copybook-impact` walk every directory given (a mix of directories and files
is the only usage error, "not both"; a file under two of the folders given
is listed once); the stored graph parts are reused only
for a single directory. `lu ask` gives `reach` one `--jcl DIR` flag per JCL
folder. `lu init` takes the checkout as an operand (`lu init DIR`, same as
`--root DIR`; both with different values is a usage error), and its routing
block replaces the help's `src/`, `jcl/` and `copy/` placeholders with the
checkout's folders (`.` when it has none, `--copybook-path DIR/` per
copybook folder). When the question names nothing the COBOL source declares,
`ask` reads the scan database at the root (if there is one, as a file under
the root: a link out of it is not read; opened through `Path.as_uri()`, so a
`#` or `?` in the path is no URI syntax; a database last scanned from
another folder is named with `--db` so the command reads it as it is): a CICS
transaction it names becomes `lu call-tree T`, an assembler or PL/I program
`lu metrics P` (planned as `["@lu", ...]`, run as `python -m lucille ...`
without the config flags).

## IO coverage tools (`src/lucille/cobol/cli/coverage.py`)

A separate argparse program (not a subcommand, not a console script): `python
-m lucille.cobol.cli.coverage <cmd>`, wrapping
`analysis.io_coverage_reporter.IOCoverageReporter` ([analysis.md](analysis.md)).

| Command | Flags (default) |
|---|---|
| `status` | `--artifact` (`io-coverage.json`), `--verb`, `--qualifier`, `--format {table,json}` (table) |
| `generate` | `--pytest-results FILE` (required), `--output` (`io-coverage.json`), `--catalog CSV`, `--schema JSON` |
| `validate` | `--artifact FILE` (required) |
| `render` | `--input FILE` (required), `--output` (stdout), `--format {markdown,csv,summary}` (markdown) |

Artifacts are read as UTF-8 (#26). `main()` returns the command's status (no command: help, exit 1). `status`
falls back to `./io-coverage.json` only when the requested artifact is missing
*and* is not that path (printing a `Note:`), so a stale default is never
served silently. A malformed artifact or pytest-results file is a clean
error, exit 1. Tests: `tests/cobol/unit/cli/test_coverage_cli.py`,
`test_coverage_cli_extra.py`.

**Changed-files COPY scan.** `cli/_changed_files.py` treats a program whose COPY statements cannot be extracted as naming no members. Every such fallback logs at debug with the traceback (`logging.getLogger(module)`), so `logging.basicConfig(level=logging.DEBUG)` shows why an answer was left out (in the process doing the work: an `iter_isolated` worker started by spawn or forkserver has no handlers, so a parallel run drops these records); `tools/silent_except_ratchet.py` keeps new catch-alls from swallowing silently.

## See also

* [index.md](index.md) -- the layer order; imports go at module level
  (`tests/cobol/contracts/test_local_imports.py`)
* [analysis.md](analysis.md) — the analyzers, incl. `BoundaryInventoryAnalyzer`
  and `ConstraintExtractor`/`domains.solve()` behind `gen-fixtures`
* [generators.md](generators.md) — program fixtures, record data, decode/compare, flowcharts
* [parser.md](parser.md) — `parse_cobol`, `ProfilerContext`
* [preprocessing.md](preprocessing.md) — expansion, source map, comment restoration, D lines
* [batch.md](batch.md) — `scan_files` behind `scan`, and why it is not `batch.py`
* [jcl.md](jcl.md) — the lu jcl adapter behind `jcl`
* [tests.md](tests.md) — `tests/cobol/unit/cli/` covers the subcommands
* [`design/cobol/fixture-bundle-schema.md`](../../design/cobol/fixture-bundle-schema.md) — the `FixtureBundle` JSON shape
* [history](history/cli.md) — archived dated notes (former "Recent changes", per-fix narratives)

`config.project.config_to_toml(config)` writes a `ProjectConfig` back as a `lucille.toml` that loads to the same settings from any directory (paths absolute; #102). `lu cobol ask` forwards the `--config FILE` / `--no-config` it was given to every command it runs (`config_flags` in `lucille.workspace`'s `cli/ask.py`), and with one of them its `--copybook-path` fallback reads that config, not the root's `lucille.toml`; each command it shows carries those flags. `extract_config_flags` stops at `--`, so a question that looks like `--no-config` stays a question.

## Copybook-shaped members and EBCDIC newlines

`check` and `codebase` skip members that `may_be_program` calls copybooks
(data entries, no PROGRAM-ID), and `deps` counts a COPY only when its `>>IF`
branch is active (`extract_copy_statements(active_only=True)`).
`data convert` / `data generate` with `--record-separator newline` write
X'15' (NL) when the output code page is EBCDIC and `\n` otherwise; `--mask`
help names `LUCILLE_MASK_KEY`.
`check`'s `Layout.kind_of` calls a member a program when discovery kept it
as one beside copybooks, so a change to it alone is checked and its callers
found. A member is a copybook only with no division header and no
PROGRAM-ID (a program whose header comes from a COPY keeps its own
PROCEDURE DIVISION).

`check`'s discovery keeps a member under a copybook folder when `may_be_program` says it may be one (a division header or PROGRAM-ID, comments excluded), so a program whose IDENTIFICATION DIVISION comes from a COPY stays a program.

2026-12-09 (bug hunt 1209):

- `--changed-since HEAD` (lint, `_changed_files`, `_new_code`) and `check edits` in a repository with no commit yet diff against the empty tree (`_changed_files.unborn_head_base`, sha1 or sha256 by `rev-parse --show-object-format`): the first commit's pre-commit hooks no longer exit 2.
- `check edits` quotes each path of its `Rerun:` line (`shlex.quote`).
- `lint` with no copybook path given or configured looks for the conventional folders (`cpy`, `copy`, `copybook(s)`, `copylib`, `cpy-bms`) beside each named program's folder and under the current folder, one level down too (`lint._discover_copybook_path`); nothing is walked.
- `check widen --to` refuses a malformed PICTURE (exit 2).
- `python -m lucille.cobol.cli.coverage validate|render` says it needs a source checkout (exit 2) instead of an import traceback in an installed lucille.

CodeRabbit on PR 140 (2026-12-09): `lu cobol lint` copybook discovery orders folders nearest-first (the named files' folders, then the working folder and its sorted subfolders), without repeats; explicit `--copybook-path` keeps its order. `generate data` keeps the base layout's CSV columns: the numeric REDEFINES overlay is used only when record bytes are written (`numeric_overlay=wants_record_image`).

CodeRabbit on PR 140, second review (2026-12-09): `lu cobol lint` over several files puts each file's own discovered copybook folders first again (`_own_copybook_order`, from `args.copybook_discovered`), so another input never changes a program's copybooks; a given or configured `--copybook-path` keeps its order.

CodeRabbit on PR 140, third review (2026-12-09): Lint marks copybook discovery as automatic (`copybook_discovered`) even when nothing is found up front, so a file a `--glob` selects still finds the cpy folder beside it.

2026-12-09 (bug hunt 1209b): `lu cobol lineage` expands a folder argument with the default suffixes plus `[cobol.project] extensions` (`_cobol_files(paths, extensions)`), the suffixes the scan reads. `program_deps` lists user-defined function calls (FUNCTION-ID, `unit.user_function_calls()`) with the static CALL targets.

2026-12-12 (bug hunt 1212): `check edits` counts the member names of assembler and PL/I sources under the root (`.asm`, `.hlasm`, `.mlc`, `.pli`, `.pl1`; dot-folders skipped) as programs, so `CALL 'COBDATFT'` to `app/asm/COBDATFT.asm` is no `unresolved-call`.

2026-12-13 (PR 152 review): `check edits` registers a `.pli`/`.pl1` member as a program only when it holds a `NAME: PROC` statement and an assembler member only when it is no `MACRO` definition (`_is_program`). `parse` keeps the flags the user typed in `args._provided_dests`, so change-scope tells a typed `--proc-path` from lucille.toml's even when both name one folder.

2026-12-13 (PR 152 review, third round): `check edits`' `_is_program` strips PL/I comments before `NAME: PROC` (`PAY: /* entry */ PROC`) and reads assembler lines with `split_source_lines` (a form feed is no line break).

2026-12-13 (bug hunt 1213): `check` and `lineage` file a suffix-less PDS member (`COBOL/PAYROLL`, no dot) by its text (`path_resolver.sniff_member`: PROGRAM-ID makes a program, a data-only member a copybook); `.dcl` is a copybook suffix (DCLGEN folders). `data convert` lists a missing CSV column, JSON key, null or blank number as a note (`ConversionReport.absent`) and `--strict` fails on it. The QUESTIONS help names `lu jcl analyze JOB.jcl --explode --proc-path proclib/`.

CodeRabbit on PR 154 (2026-12-13): the codebase graph (`commands/codebase._walk_program_files`) also takes a suffix-less file that `sniff_member` calls a program, as `lu check` and lineage do. `Layout.kind_of` calls a suffix-less file the layout found as a program a program anywhere, not only in a copybook folder, so `lu check edits` (and the edit hook) check it and its callers.

CodeRabbit round 2 on PR 154 (2026-12-13): `check edits` treats a deleted suffix-less member as a program when its baseline text names a PROGRAM-ID (`_kind_of` with *old_names*), so its callers are checked.

CodeRabbit round 3 on PR 154 (2026-12-13): a deleted suffix-less member whose baseline text names a PROGRAM-ID is a program wherever it was (a copybook or procedure folder too), so `check edits` checks its callers (`test_deleting_a_suffix_less_program_in_a_copybook_folder_checks_callers`).

CodeRabbit round 4 on PR 154 (2026-12-13): `program_ids` skips comment lines (`*` or `/` in column 7) and inline `*>` comments, so a deleted copybook holding `* PROGRAM-ID. X.` stays a copybook in `check edits`.

CodeRabbit round 4 on PR 154 (2026-12-13): the baseline check of `check edits` puts a deleted program back on the baseline's program list and, when the callee path was discovered, its folder back on the callee path, so the call its deletion breaks stays a new finding.

CodeRabbit round 5 on PR 154 (2026-12-13): `program_ids` splits records with `split_source_lines` (a form feed inside a comment record does not start a new line).

CodeRabbit round 6 on PR 154 (2026-12-13): `program_ids` ignores a `PROGRAM-ID` that starts inside a quoted literal (`VALUE 'PROGRAM-ID. X'`), while `PROGRAM-ID. 'REAL'.` still counts. With a discovered copybook path a `.jcl` job beside copybooks stays a job. An edited suffix-less member the working tree no longer files (its PROGRAM-ID gone) takes its baseline PROGRAM-IDs, so its callers are checked, and the hook runs for a suffix-less member in a program folder.

2026-12-13 (PR 155, CodeRabbit's last review of PR 152): `check edits` strips PL/I comments with strings kept (`'/*'` in a string opens no comment).

- 2026-12-13 (PR 155 review): `check edits` blanks PL/I strings as well as comments before looking for a PROCEDURE, so a quoted word no longer counts.

- 2026-12-14 (issue #158): `cli/_common.py` (`_cache_dir`, `_keeps_results`) recognizes PostgreSQL URLs (`postgresql://` / `postgres://`) passed via `--cache-dir` or configured through `LUCILLE_DB_URL` / `[scan] db` alongside local SQLite scan databases.

2026-12-14 (bug hunt 1214): `lu config` help and messages say `lucille.toml`, not `lucille.toml/lucille.toml`.
