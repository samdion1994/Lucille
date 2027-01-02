---
type: Module
title: CLI
description: Routing page and verified subcommand table for lu cobol (src/lucille/cobol/cli/, src/lucille/cobol/config/, __main__.py).
tags: [cli, command-line, subcommands, output-identification, project-config]
timestamp: 2026-12-19T00:00:00Z
---

# CLI

The `lu cobol` command: <!-- okf:gen cli-subcommand-count -->60<!-- /okf:gen --> subcommands that parse, tokenize, preprocess,
expand, analyze, generate/decode/compare record data for, and graph COBOL
(plus JCL, definitions, and the LE catalogue), built with `argparse`
(`src/lucille/cobol/cli/parse.py` — where `run()` delegates project-config
loading and warning emission to `_resolve_project_config()` and
`_apply_and_warn_project_config()` — plus `src/lucille/cobol/cli/commands/`),
and the `lucille.toml` project config. Detailed behavior is split under
[cli/](cli/) — load the sub-page matching your task.

## Which file?

| Task / modules | Load |
|---|---|
| Entry points (`cli/parse.py`, `cli/entry.py`, `cli/verbs.py`, `commands/deps.py`, `commands/project.py`), exit codes, `--format`/`--json`/`--caveat-envelope` (`_format.py`, `_render.py`), output identification, `lucille.toml` (`config/`), shared flags (`_common.py`), profiling | [cli/core.md](cli/core.md) |
| `parse`, `batch`, `tokenize`, `preprocess`, `expand` (`commands/source.py`), `format` (`commands/format.py`), `gen-data`, `gen-schema`, `decode`, `convert`, `compare`, `gen-fixtures` (`commands/data.py`), IO coverage CLI (`cli/coverage.py`) | [cli/parsing-and-data.md](cli/parsing-and-data.md) |
| `lint` (`commands/lint.py`, `_changed_files.py`, `_new_code.py`, `config/_lint_scope.py`), `rename` (`commands/rename.py`), `check` / `lu cobol check edits` (`commands/check.py`, PostToolUse hook) | [cli/lint-and-check.md](cli/lint-and-check.md) |
| Single-file analyzers (`commands/analyze.py`, `commands/chunks.py`, `commands/definition_members.py`), `scan`, `diff`, `codebase-graph`, `copybook-impact`, `call-check`, `unused` (`commands/codebase.py`), `lineage`/`field-impact`/`widen-check`/`reach` (`commands/lineage.py`), `jcl`, `le-info`, `ask`/`init`/question slots | [cli/analysis-commands.md](cli/analysis-commands.md) |
| Historical fix write-ups and audits | [history/cli.md](history/cli.md) |

## Subcommand reference

Every row (except `NO_FORMAT` commands `preprocess` and `format`) also takes `--format`, `--json`, and `--caveat-envelope` ([cli/core.md#output-format](cli/core.md#output-format)). Order is
`_build_parser()`'s. Flag-set legend for the Shared flags column:

* **A** — the standard analyzer set from `_build_analyzer_parser()`:
  `--compact`, `--source-format {auto,fixed,free}` (default `auto`) |
  `--free-form`, `--debug-lines`/`--no-debug-lines`,
  `--dialect {ibm-enterprise,ansi-cobol,micro-focus,gnu-cobol}`
  (default `ibm-enterprise`), `--error-recovery {fail-fast,collect-all}` (default `collect-all`),
  `--copybook-path DIR`..., `--program NAME` (default: the outermost unit),
  `--define SYMBOL[=VALUE]`..., `--abend-program NAME`... (site abend
  routines a static CALL of never returns; config `project.abend_programs`),
  `--encoding ENC` (default: detected), `--strict-copybooks`, `-o/--output FILE`
  (with `--no-clobber`).
* **+prof** — also `--profile`, `--profile-top-n N` (default 20), `--profile-output PATH`.
* **dl** — `--debug-lines`/`--no-debug-lines` without `--source-format`.

| Subcommand | Positionals | Own flags (default) | Shared flags | Output |
|---|---|---|---|---|
| `parse` | `file [path]` | `--errors`, `--stats`, `--find-type NODE_TYPE` | A without `--program`; +prof | AST JSON; exit 2 on a recovered-but-errored parse |
| `batch` | `[files ...]` | `--glob PATTERN`..., `--copybook-path DIR`... (none: no COPY expanded), `--strict-copybooks`, `--workers N` (CPU count), `--timeout SECONDS` (none), `--max-file-bytes N` (none), `--encoding` (detected), `--errors`, `--stats` | `--compact`, `--dialect`, `--error-recovery`, `-o`, dl; +prof | JSON list, one entry per file |
| `tokenize` | `file` | — | `--compact`, `--source-format`/`--free-form`, dl, `--dialect`, `--encoding`, `-o` | `{source_file, tokens}` |
| `preprocess` | `file` | `--strip-directives` | `--source-format`/`--free-form`, dl, `--define`, `--encoding` (no `--compact`, no `-o`) | free-form source text |
| `expand` | `file` | `--keep-comments`, `--source-map`, `--max-depth N` (100), `--strict-copybooks` | `--copybook-path`, `--compact`, `--define`, `--encoding`, `-o`, dl | expansion JSON |
| `format` | `file` | `--style {fixed,free}` (fixed), `--indent N` (4), `--keyword-case {upper,lower}` (upper), `--identifier-case {preserve,upper,lower}` (preserve), `--line-length N` (72), `--check`, `-i/--in-place`, `--allow-lossy`, `--diff` | `--source-format`/`--free-form`, dl, `--dialect`, `--error-recovery`, `--copybook-path`, `--strict-copybooks`, `--define`, `--encoding`, `-o` | formatted COBOL source or unified diff; `--check` exits 1 when changes needed; `--in-place` refuses lossy rewrites unless `--allow-lossy` |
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
| `ims-dli` | `file` | `--psb FILE` (PSBGEN member), `--dbd FILE`... (repeatable DBDGEN member(s) for segment/hierarchy/SSA field validation) | A (no profiling) | `IMSSegmentAnalyzer`; with `--psb` adds `psb`/`psb_pcb`; with `--dbd` adds `dbd` (`check_against_dbds`) |
| `dclgen-check` | `file` | `--ddl FILE`... (DB2 DDL instead of the DCLGEN copy; reports drift) | A; +prof | `DclgenChecker` (its `ddl` key is null unless DDL is given) |
| `redundancy` | `file` | `--min-clone-statements N` (3) | A; +prof | `RedundancyAnalyzer` |
| `scan` | `[files ...]` | `--glob`..., `--files-from FILE`, `--analyzer NAME`... (`health,redundancy`), `--clones`, `--min-clone-members N` (2), `--min-clone-statements N` (3), `--workers N` (CPU count), `--timeout SECONDS` (none), `--max-file-bytes N` (none), `--encoding` (detected), `--cache-dir DIR` (off), `--format {json,sarif}` (json; sarif runs `lint`) | A without `--program` | `scan_version` report, or a SARIF log of every file's lint findings |
| `lint` | `[FILE ...]` | `--glob PATTERN`..., `--files-from FILE`, `--changed-since REF`, `--extension EXT`... (`.cbl .cob .cobol`), `--rule RULE`... (all, incl. `line-length`; `call-check` only with `--callee-path`), `--callee-path DIR`... (off; config `callee_path`), `--disable RULE`..., `--severity RULE[/KIND]=LEVEL`..., `--min-severity {error,warning,info}` (warning for text/github, info for json/sarif), `--fail-on {error,warning,info,never}` (never), `--format {json,text,sarif,github}` (json), `--exclude PATTERN`..., `--baseline FILE`, `--write-baseline FILE`, `--strict-copybooks`, `--workers N` (CPU count), `--timeout SECONDS` (none), `--max-file-bytes N` (none), `--new-code-since REF`, `--scope [RULE=]new\|all`... (new; config `lint.scope`), `--summary-file FILE`, `--fix`, `--dry-run` | A (`--program` default: every unit); +prof (one file only) | findings (or SARIF 2.1.0 / GitHub workflow commands); `--fix` applies deterministic autofixes (`--dry-run` previews without writing); exit 1 on `--fail-on`; 2 on failure |
| `rename` | `file old_name new_name` | `--kind {auto,data-item,paragraph,section,file}` (auto), `--dry-run`, `-i/--in-place`, `--format {diff,source,json}` (diff) | A | unified diff, updated source, or JSON `RenamePlan`; exit 2 on refusal |
| `data-items` | `file` | `--record NAME`... (only that record or group and the items under it; a name nothing declares exits 2) | A; +prof | `compute_program_data_items()` |
| `program-signature` | `file` | — | A (`--program` default: every unit); +prof | `{"signatures": [...]}` |
| `xref` | `file` | — | A; +prof | `XrefReport` |
| `chunks` | `file` | `--format {json,jsonl}` (json), `--include-data`, `--max-lines N` | A; +prof | `ChunksReport` JSON or JSONL paragraph/section chunks with callers, callees, data items, origins, and caveats |
| `diff` | `old new` | `--format {json,text}` (json), `--rename-threshold RATIO` (0.8), `--expect SCOPE`..., `--expect-paragraph NAME`..., `--expect-data NAME`..., `--expect-file NAME`..., `--allow-add`, `--allow-remove`, `--allow-reorder`, `--fail-on-caveats` | A without `--program` | `DiffReport` (with `expectation` when `--expect*` is passed; exits 1 on violations) |
| `codebase-graph` | `PATH ...` | `--format {json,dot,mermaid}` (json), `--extension EXT`... (`.cbl .cob .cobol`), `--jcl PATH`..., `--proc-path DIR`..., `--workers N` (by size), `--cache-dir DIR`, `--no-disk-cache` | `--compact`, `--copybook-path`, `-o`, dl | graph (includes `jobs`, `steps`, `datasets`, `jcl_edges` when `--jcl` is passed) |
| `copybook-impact` | `member PATH ...` | `--extension`..., `--workers`, `--cache-dir DIR`, `--no-disk-cache` | `--compact`, `--copybook-path`, `-o`, dl | `ImpactReport` |
| `call-check` | `PATH ...` | `--extension`..., `--workers`, `--min-severity {error,warning,info}` (info), `--fail-on {error,warning,info,never}` (never), `--format {json,text,sarif}` (json) | `--compact`, `--copybook-path`, `-o`, dl | `CallInterfaceReport` (or SARIF); exit 1 on `--fail-on`, 2 on missing/unparseable file |
| `check` | `[files ...]` | `--since REF`, `--baseline REF`, `--all`, `--hook`, `--root DIR`, `--callee-path DIR`..., `--proc-path DIR`..., `--extension EXT`..., `--fail-on {error,warning,info,never}` (warning), `--format {json,text,github}` (json) | `--copybook-path`, `--compact`, `-o`, dl | `ReferenceCheckReport`; exit 1 on `--fail-on`; `--hook`: exit 2 on findings, 0 silent, 1 on failure |
| `unused` | `PATH ...` | `--inside`, `--jcl PATH`..., `--proc-path DIR`..., `--extension EXT`..., `--workers N`, `--format {json,text}` (json), `--cache-dir DIR`, `--no-disk-cache` | `--compact`, `--copybook-path`, `-o`, dl | `UnusedCodeReport` (`unused_code`) |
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
| `change-scope` | `FIELD` | `--program NAME`, `--copybook MEMBER`, `--to PIC` (runs `lu cobol check widen FIELD ROOT --to PIC`; with it `--usage USAGE`, `--jcl PATH`..., `--proc-path DIR`...) | `--root DIR` (`.`), `--copybook-path`, `--workers N`, `--cache-dir DIR`, `--no-disk-cache`, `--json` (text otherwise), `--compact`, `-o`, `--verbose`, `--debug` | the MCP `change_scope` envelope: every line under `--root` referring to FIELD (`references`, file -> lines), the 01 / 77 `records` holding it, the programs to `recompile`; exit 1 when no program declares FIELD |
| `dataset-users` | `dataset` | `--limit N` (50) | `--root DIR` (`.`), `--copybook-path`, `--workers N` (CPUs, at most 8), `--cache-dir DIR`, `--no-disk-cache`, `--json` (text otherwise), `--compact`, `-o` | the MCP `dataset_users` envelope; needs `lucille.jcl`; exit 1 when the tool cannot answer, 2 on a `partial-parse` caveat |
| `jobs-running` | `program` | `--follow-calls`, `--limit N` (50) | `--root DIR` (`.`), `--copybook-path`, `--workers N` (CPUs, at most 8), `--cache-dir DIR`, `--no-disk-cache`, `--json` (text otherwise), `--compact`, `-o` | the MCP `jobs_running` envelope; needs `lucille.jcl`; exit 1 when the tool cannot answer, 2 on a `partial-parse` caveat |
| `jcl` | `file` | `--dd-map`, `--bindings`, `--program NAME`, `--proc-path DIR`..., `--strict` | `--compact`, `-o` | job JSON; needs `lucille.jcl`; exit 1 on `--strict` |
| `defs` | `file...` (one, or several with `--link`) | `--kind {csd,bms,ddl,dbd,psb,acb}` (detected), `--link` (cross-check IMS DBD/PSB/ACBGEN members), `--strict` | `--compact`, `-o` | `{source_file, kind, ..., warnings, caveats}` (`lucille.defs`; `caveats` sums up the warnings); with `--link` `{source_files, kind: "IMS", databases, psbs, acb, findings, summary, warnings, caveats}`; exit 2 when no kind is detected, 1 on `--strict` with warnings (or any finding with `--link`) |
| `field-impact` | `[FIELD] PATH ...` | `--program NAME`, `--table T.C`, `--dataset DSN`, `--direction` (forward), `--depth N`, `--jcl PATH`..., `--proc-path DIR`..., `--bindings FILE.json`, `--key-relationships`, `--workers N`, `--cache-dir DIR`, `--no-disk-cache`, `--format {json,text}` (json), hidden `--store-only` | `--compact`, `--copybook-path`, `--source-format`, `--define`, `-o`, dl | `ImpactResult`; exit 1 when start matches nothing |
| `widen-check` | `FIELD PATH ...` | `--to PIC` (required), `--usage USAGE`, `--program NAME`, `--depth N`, `--jcl PATH`..., `--proc-path DIR`..., `--bindings FILE.json`, `--min-severity {error,warning,info}` (info), `--fail-on {error,warning,info,never}` (never), `--workers N`, `--cache-dir DIR`, `--no-disk-cache`, `--format {json,text}` (json) | `--compact`, `--copybook-path`, `--source-format`, `--define`, `-o`, dl | `WideningReport`; exit 2 on no report / unknown field; exit 1 on `--fail-on` |
| `reach` | `FIELD PATH ...` | `--all-paths`, `--program NAME`, `--dataset DSN`, `--jcl PATH`..., `--proc-path DIR`..., `--bindings FILE.json`, `--cache-dir DIR`, `--no-disk-cache`, `--format {json,text}` (json) | `--compact`, `--copybook-path`, `--dialect`, `--encoding`, `--error-recovery`, `--source-format`, `--define`, `-o`, dl | `JobReachReport` (`value_reach_jobs`); exit 1 when start matches nothing |
| `slice` | `file field` | `--forward`, `--aliases`, `--program NAME`, `--limit N` (50) | `--root DIR` (`.`), `--copybook-path`, `--workers N`, `--cache-dir DIR`, `--no-disk-cache`, `--json`, `--compact`, `-o` | MCP `slice` envelope; exit 1 cannot answer, 2 `partial-parse` |
| `brief` | `file` | `--follow-calls`, `--program NAME`, `--limit N` (50) | `--root DIR` (`.`), `--copybook-path`, `--workers N`, `--cache-dir DIR`, `--no-disk-cache`, `--json`, `--compact`, `-o` | MCP `program_brief` envelope |
| `callers-of` | `name [file]` | `--program NAME`, `--limit N` (50) | `--root DIR` (`.`), `--copybook-path`, `--workers N`, `--cache-dir DIR`, `--no-disk-cache`, `--json`, `--compact`, `-o` | MCP `callers_of` envelope |
| `where-from` | `field [file]` | `--statements`, `--aliases`, `--program NAME`, `--depth N`, `--full-paths`, `--limit N` (50) | `--root DIR` (`.`), `--copybook-path`, `--workers N`, `--cache-dir DIR`, `--no-disk-cache`, `--json`, `--compact`, `-o` | MCP `where_from` envelope |
| `find-statements` | `[file]` | `--verb`, `--operand`, `--role`, `--literal`, `--paragraph`, `--program NAME`, `--limit N` (50) | `--root DIR` (`.`), `--copybook-path`, `--workers N`, `--cache-dir DIR`, `--no-disk-cache`, `--json`, `--compact`, `-o` | MCP `find_statements` envelope |
| `change-scope` | `FIELD` | `--program NAME`, `--copybook MEMBER`, `--to PIC`, `--usage USAGE`, `--jcl PATH`..., `--proc-path DIR`... | `--root DIR` (`.`), `--copybook-path`, `--workers N`, `--cache-dir DIR`, `--no-disk-cache`, `--json`, `--compact`, `-o`, `--verbose`, `--debug` | MCP `change_scope` envelope |
| `dataset-users` | `dataset` | `--limit N` (50) | `--root DIR` (`.`), `--copybook-path`, `--workers N`, `--cache-dir DIR`, `--no-disk-cache`, `--json`, `--compact`, `-o` | MCP `dataset_users` envelope |
| `jobs-running` | `program` | `--follow-calls`, `--limit N` (50) | `--root DIR` (`.`), `--copybook-path`, `--workers N`, `--cache-dir DIR`, `--no-disk-cache`, `--json`, `--compact`, `-o` | MCP `jobs_running` envelope |
| `jcl` | `file` | `--dd-map`, `--bindings`, `--program NAME`, `--proc-path DIR`..., `--strict` | `--compact`, `-o` | job JSON (via `lucille.jcl`); exit 1 on `--strict` |
| `defs` | `file...` | `--kind {csd,bms,ddl,dbd,psb,acb}`, `--link`, `--strict` | `--compact`, `-o` | `lucille.defs` JSON; exit 2 undetected kind, 1 `--strict` |
| `le-info` | `[name ...]` | `--kind {service,function,all}` (all) | `--compact`, `-o` | LE / intrinsic signature catalogue |
| `config` | — | `--json` | `--compact`, `-o` | effective `lucille.toml` |
| `ask` | `[question ...]` | `--hook`, `--root DIR`, `--max-lines N` (80) | — | planned command output or Claude Code UserPromptSubmit hook JSON |
| `init` | — | `--root DIR`, `--file NAME`..., `--no-config-file`, `--no-hooks`, `--no-warm`, `--dry-run` | — | routing block, `lucille.toml`, and Claude Code hooks |

Subcommands without COBOL parse flags (`--source-format`, `--dialect`,
`--debug-lines`, `--define`, `--error-recovery`): `gen-data`, `decode`,
`compare`, `jcl`, `le-info`, `config`, and the question subcommands.

## Section pointers

### Entry points and `main()`

See [cli/core.md#entry-points-and-main](cli/core.md#entry-points-and-main).

### Output format

See [cli/core.md#output-format](cli/core.md#output-format).

### lint

See [cli/lint-and-check.md#lint](cli/lint-and-check.md#lint).

### check

See [cli/lint-and-check.md#check-lu-cobol-check-edits](cli/lint-and-check.md#check-lu-cobol-check-edits).

## See also

* [index.md](index.md) — layer order; imports go at module level (`tests/cobol/contracts/test_local_imports.py`)
* [analysis.md](analysis.md) — analyzers behind CLI commands
* [generators.md](generators.md) — record data, decode/compare, `gen-fixtures`, flowcharts
* [preprocessing.md](preprocessing.md) — expansion, source map, D lines
* [batch.md](batch.md) — `scan_files` and `_facts_cache.py`
* [mcp.md](mcp.md) — `lu mcp` server
* [jcl.md](jcl.md) — `lu jcl` adapter
* [tests.md](tests.md) — `tests/cobol/unit/cli/`
* [history/cli.md](history/cli.md) — archived dated notes
