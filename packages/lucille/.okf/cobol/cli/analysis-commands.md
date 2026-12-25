---
type: Module
title: CLI — Analysis, Codebase, Lineage & Workspace Commands
description: CLI behavior for single-file analyzers (commands/analyze.py, definition_members.py), scan, diff, codebase-graph, copybook-impact, call-check, unused (commands/codebase.py), lineage/field-impact/widen-check/reach (commands/lineage.py), jcl, le-info, and ask/init/question slots.
tags: [cli, analyze, scan, lineage, field-impact, reach, codebase-graph, jcl, workspace]
timestamp: 2026-12-19T00:00:00Z
---

# Analysis, Codebase, Lineage & Workspace Commands

Covers `src/lucille/cobol/cli/commands/analyze.py`,
`cli/commands/chunks.py`, `cli/commands/definition_members.py`,
`cli/commands/lineage.py`, and `cli/commands/codebase.py`, plus the workspace
command slots wired in `cli/parse.py`. For the full flag table see
[../cli.md#subcommand-reference](../cli.md#subcommand-reference).

## Contents

* [Single-file analyzers](#single-file-analyzers)
* [`scan`](#scan)
* [`lineage`, `field-impact`, `widen-check`, and `reach`](#lineage-field-impact-widen-check-and-reach)
* [`diff`, `codebase-graph`, `copybook-impact`, `call-check`, `unused`, `jcl`, `le-info`](#diff-codebase-graph-copybook-impact-call-check-unused-jcl-le-info)
* [`ask`, `init`, and the question subcommands](#ask-init-and-the-question-subcommands)
* [See also](#see-also)

## Single-file analyzers

Each takes `file` plus shared flag set **A** (and **+prof** per the reference
table), parses once, and emits `to_dict()` via `_emit_report`. Semantics live
in [../analysis.md](../analysis.md).

| Subcommand | Runs / CLI specifics |
|---|---|
| `analyze` | `DynamicCallAnalyzer` (dynamic `CALL` targets only; sets `possible_values_incomplete: true` when not exhaustive) |
| `dead-code` | `DeadCodeAnalyzer` (unreachable paragraphs/sections, including dead-only chains) |
| `program-flow` | `ProgramFlowAnalyzer` CFG; `--format json\|mermaid\|dot` (`MermaidFlowchartGenerator` / `DotFlowchartGenerator`) |
| `recursion-check` | `RecursionRiskAnalyzer` (`cycle_details`: `PERFORM_RECURSION`, `GOTO_LOOP`, `MIXED`, self-recursive CALLs) |
| `complexity` | `ComplexityAnalyzer` (per-paragraph McCabe, `extended_complexity`, nesting, fan-in/out, rating) |
| `health` | `TechnicalDebtAnalyzer` (0-100 score, A-F grade; parse errors exit 0 with `"grade": null` and caveat; missing COPY keeps grade with caveat) |
| `io-sequence` / `move-type-check` / `linkage-check` / `language-env` | `IOSequenceAnalyzer` / `MoveTypeChecker` / `LinkageChecker` / `LanguageEnvironmentAnalyzer` (`language-env --lookup` routes to `le-info`) |
| `ims-dli` | `IMSSegmentAnalyzer` (`is_ims_program` via `ast.has_ims() or ast.uses_ims_interface()` or `[wrappers.NAME]` `_declared_wrappers`; `--psb` loads PSBGEN via `definition_members._load_psb` and runs `check_against_psb`; repeatable `--dbd FILE` loads DBDGEN via `definition_members._load_dbds` and runs `check_against_dbds`, attaching `output["dbd"]` and merging caveats) |
| `data-items` | `compute_program_data_items()` ([../generators/record-data.md](../generators/record-data.md)). Wraps bare copybooks (`args._wrap_copybook_fragment`), exits 1 if no DATA DIVISION, and groups level-01-less fragments under `<STEM>-RECORD` (`_group_fragment` / `group_fragment_records`, `args._fragment_records`) with a caveat per synthetic record |
| `dclgen-check` | `DclgenChecker().check(ast)`; `--ddl` loads DB2 DDL via `definition_members._load_ddl` |
| `redundancy` | `RedundancyAnalyzer` (`--min-clone-statements` shared with `scan` via `_add_min_clone_statements_arg`) |
| `xref` | `XrefReport` (`entries`, `undefined`, `duplicate_declarations`, `caveats`, `summary`) |
| `chunks` | `ProgramChunker.chunk()` (`cli/commands/chunks.py`): runs dialect pre-source directives (`_prepare_source_for_expansion`) before expanding copybooks (preserving comments and source-location map), emits paragraph/section chunks (`--include-data` adds DATA DIVISION sections, `--max-lines N` splits into linked continuations, `--format json\|jsonl`; JSON goes through `_emit_report`, JSONL attaches `caveat_envelope` per record under `--caveat-envelope`) |
| `program-signature` | `{"signatures": [...]}` for every unit by default (`--program` narrows) |
| `sql-cics-check` | `SqlCicsReport` |
| `pii` | `PiiReport` (`PiiAnalyzer`) |
| `unused-variables` | `UnusedVariableAnalyzer`; `--exclude-copybook-variables` diffs against a second unexpanded parse (`_parse_without_copybook_expansion`; warns if no `--copybook-path`) |
| `business-rules` | `BusinessRuleReport` (`_build_business_rules_parser`); `--format text` calls `to_text()`, `--include-technical` retains file-status/EOF/SQLCODE/EIBRESP rules |

## `scan`

Multi-file analysis backed by `src/lucille/cobol/portfolio.py` (parse and
analysis run inside workers so peak worker memory is one AST; see
[../batch.md](../batch.md)).

* `--analyzer` accepts repeated or comma-separated names (`parse_analyzer_list`:
  `health`, `redundancy`, `complexity`, `dead-code`, `unused-variables`,
  `lineage`; default `health,redundancy`; unknown names exit 1).
* `--clones` (requires `redundancy`) builds `cross_file_clone_groups` (Type-1
  over Type-2, ranked by duplicated volume = statements x distinct sources
  `source_count`; copybook-originated paragraphs sharing one origin count as
  one source).
* `--files-from FILE` (`-` = stdin, `#` comments/blanks skipped, `\r` stripped
  for Windows 8191-char command-line limits; unreadable exits 1). Passing a
  directory exits 1 with a `--glob` hint; `--glob` drops directory entries
  (`_collect_scan_files`, shared with `batch`).
* `--source-format` forwards both `ScanOptions.free_form` and
  `ScanOptions.preprocess_fixed` via `_source_format_kwargs()`.
* Output: `scan_version`, `analyzers`, `min_clone_statements`, `summary`
  (`file_count == scanned + failed`), `files[]` (per unit with nesting
  `depth`), `failures[]`. `--format sarif` runs `lint` across all files.

## `lineage`, `field-impact`, `widen-check`, and `reach`

Covers `cli/commands/lineage.py` (see [../analysis/lineage.md](../analysis/lineage.md)):

* **`lineage`**: single-program `FieldFlowAnalyzer` (`--field` traces one item
  via single-report `LineageGraph`; `--summary-limit` caps summary rows;
  epilog cross-references `lu cobol analyze reach`). Expands folder arguments
  with default suffixes + `[cobol.project] extensions` (`_cobol_files`), and
  sniffs suffix-less PDS members via `path_resolver.sniff_member`.
* **`field-impact`**: scans files (`scan_files(..., analyzers=("lineage",))`,
  cached in `--cache-dir` unless `--no-disk-cache`) and joins in
  `LineageGraph`. Requires exactly one start (`FIELD`, `--table [SCHEMA.]T.C`,
  or `--dataset DSN`). Accepts `--jcl` + `--proc-path` (first folder also
  serves as JCLLIB base) and/or `--bindings` JSON (`DatasetBinding` /
  `Passthrough`; malformed row exits 1 without traceback). Hidden
  `--store-only` populates `--cache-dir` via `portfolio.store_reports` for
  `lu scan`. `_cmd_field_impact` delegates text/JSON emission to
  `_emit_field_impact_output()` (text renders item and port hits, `Unjoined:`,
  and `Problems:`).
  Exit 0 when start found; 1 when no reports or start matches nothing.
* **`widen-check`**: checks widening `FIELD` to `--to PIC` (refuses malformed
  PICTURE, exit 2) across programs/JCL (`WideningReport`; exit 1 on `--fail-on`
  evaluated after `--min-severity`).
* **`reach`**: statement-ordered `JobReachReport` (`value_reach_jobs`).
  `--all-paths` dispatches to `field-impact`. With `--program` or `--dataset`,
  `_ReachPrograms` parses files lazily using `PROGRAM-ID` hints and filters
  `problems` to requested programs plus related JCL (`_related_jcl_problems`).
  Without either flag, `_KeptPrograms` (`_reach_files.py`) caches per-file
  `PROGRAM-ID`, caveats, and start names between runs. Converts `--bindings`
  rows to `DatasetBinding` / `Passthrough`.
* **Unexpanded copybooks**: `_unresolved_copybook_caveat` prepends a caveat
  naming files/members with unexpanded copybooks or `copybook_error` in both
  `field-impact` and `widen-check` (and appends it to exit-1 "start not found"
  errors; `tests/cobol/regression/test_impact_unresolved_copybook_caveat.py`).

## `diff`, `codebase-graph`, `copybook-impact`, `call-check`, `unused`, `jcl`, `le-info`

* **`diff`** (`_cmd_diff`): `old new`, `--rename-threshold` (0.0–1.0, default
  0.8), `--format json|text`. Both sides share the same parse flags;
  `_stamp_diff_origin` adds `old_origin`/`new_origin` from each side's source
  map. No `--program`. Scope guardrail flags (`analysis/diff_expect.py`):
  repeatable `--expect SCOPE` (`paragraph:`, `data:`, `file:`, or bare),
  `--expect-paragraph NAME`, `--expect-data NAME`, `--expect-file NAME`, plus
  `--allow-add`, `--allow-remove`, `--allow-reorder`, `--fail-on-caveats`;
  attaches `"expectation"` to JSON / appends `ExpectReport.to_text()` to text
  and exits 1 (`FINDINGS`) on violations (2 on invalid `--expect` prefix).
* **`codebase-graph` / `copybook-impact` / `call-check` / `unused`**
  (`commands/codebase.py`): accept one or more directories OR a list of files
  (mixing both is a usage error; duplicate files deduplicated; single-directory
  cache reuse). `_walk_program_files` skips copybook-shaped members
  (`may_be_program`) and includes suffix-less files `sniff_member` classifies
  as programs. `codebase-graph` emits JSON/DOT/Mermaid and accepts repeatable
  `--jcl PATH` and `--proc-path DIR` to attach JCL jobs, steps, datasets, and
  `executes`/`reads_dataset`/`writes_dataset` edges; `copybook-impact` emits
  `ImpactReport`; `call-check` emits `CallInterfaceReport` or SARIF (exit 1 on
  `--fail-on` after `--min-severity`, 2 on missing/unparseable files); `unused`
  (`_cmd_unused`) adds `--jcl` via `jcl_runs_from_files` and emits
  `UnusedCodeReport` (`--inside` routes to `redundancy`).
* **`jcl`** (`_cmd_jcl`, via `lucille.jcl`, [../jcl.md](../jcl.md)): no COBOL
  parse flags. `--dd-map`, `--bindings` (compatible with `field-impact --bindings`),
  `--program NAME` (matches `PGM=`, `IKJEFT01 RUN PROGRAM`, `DFSRRC00 PARM`;
  unknown exits 1), `--proc-path DIR`, `--strict` (exit 1 on unparseable card).
* **`le-info`** (`_cmd_le_info`): reads no source; dumps
  `dialects/le_signatures.py` (`catalog_version`, `services`,
  `services_without_signature`, `functions`, or `entries` for named lookups;
  partial unknown names warn and exit 0; all unknown exit 1; `--kind` filters).

## `ask`, `init`, and the question subcommands

`ask`, `init`, `defs`, `jcl` (`lu jcl analyze programs`), and the 8 question
subcommands (`slice`, `brief`, `callers-of`, `where-from`, `find-statements`,
`change-scope`, `dataset-users`, `jobs-running`) are implemented in
`lucille.workspace` ([../../workspace/index.md](../../workspace/index.md)).
`cli/parse.py` reserves `COMMAND_SLOTS` (`questions`, `jcl`, `defs`, `ask`,
`init`) filled by `lucille.workspace.api.cobol_commands()` via
`lucille.cobol.api.main(argv, prog, commands=...)` (or `_default_commands`
when omitted; missing slots raise `ValueError`), while cobol keeps their names
in its verb, help, format, and `_project_config.WORKSPACE_COMMANDS` tables.

* `lu ask` passes one `--jcl DIR` per JCL folder to `reach`, forwards
  `--config`/`--no-config` (`config_flags` in workspace `cli/ask.py`) to every
  planned command, and falls back to the root scan DB (read via `Path.as_uri()`
  if inside root, passing `--db` when scanned elsewhere) to plan `lu call-tree T`
  (CICS tx) or `lu metrics P` (ASM/PL/I) via `["@lu", ...]`.
* `lu init [DIR]` (equivalent to `--root DIR`; differing values error) rewrites
  help placeholders (`src/`, `jcl/`, `copy/`) with discovered folders.

## See also

* [../cli.md](../cli.md) — subcommand reference table
* [core.md](core.md) — entry points, exit codes, config, shared flags
* [lint-and-check.md](lint-and-check.md) — `lint` and `check`
* [../analysis.md](../analysis.md) — analyzer internals
* [../../workspace/index.md](../../workspace/index.md) — `ask`, `init`, `defs`, and question commands
