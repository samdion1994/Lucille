---
okf_version: "0.1"
---

# lu cobol OKF Bundle

Knowledge bundle for the **lucille.cobol** Python library — COBOL → AST for IBM
Enterprise COBOL, plus the static analysis, generators and z/OS JCL front end
built on top of it. Author: Samuel Dion. (The package version lives in
`pyproject.toml`, kept current by release-please; it is deliberately not
mirrored here.)

**Load one topic file per task** — the row below that matches it. Every active
topic file is concise (<= 450 lines); large areas (`preprocessing`, `parser`,
`ast-models`, `analysis`, `generators`, `cli`, `mcp`, `tests`) are folders with
a short routing page in front.

## Which file do I load?

| Task | Load |
|------|------|
| Tokenization, `TokenType`, literal helpers | [lexer.md](lexer.md) |
| Fixed-format normalization, column helpers, `>>SOURCE FORMAT`, format detection | [preprocessing/normalization.md](preprocessing/normalization.md) |
| `PROCESS`/`CBL` cards, `_sql_comments`, conditional compilation (`>>IF`/`>>DEFINE`), `REPLACE` | [preprocessing/directives.md](preprocessing/directives.md) |
| `expand_copybooks`, `CopyStatementLexer`, `REPLACING`, caching, encoding/EBCDIC, source map | [preprocessing/copybook-expansion.md](preprocessing/copybook-expansion.md) |
| `PathResolver`, `CopybookSearchPath`, `_fs_memo`, `sniff_member`, `PreprocessingError` hierarchy | [preprocessing/path-resolution.md](preprocessing/path-resolution.md) |
| Not sure which preprocessing file | [preprocessing.md](preprocessing.md) (routing page, pipeline, module map) |
| `CobolParser`, `parse_cobol`, `ParseResult`, error recovery, `frontend/`, config classes, profiling | [parser/orchestration.md](parser/orchestration.md) |
| IDENTIFICATION / ENVIRONMENT / PROCEDURE division parsing, `UNSUPPORTED_VERBS` | [parser/divisions.md](parser/divisions.md) |
| DATA DIVISION parsing: PICTURE / VALUE / USAGE / OCCURS, FD/SD/RD, REPORT SECTION, 88/66 | [parser/data-division.md](parser/data-division.md) |
| Statement-parser registry, boundary rules, shared helpers, adding a parser | [parser/statements.md](parser/statements.md) |
| IF, EVALUATE, PERFORM, GO TO, CALL, SEARCH, STOP/EXIT, legacy verbs | [parser/statements-control.md](parser/statements-control.md) |
| MOVE, arithmetic, COMPUTE, SET, INITIALIZE/INSPECT, STRING/UNSTRING, DISPLAY/ACCEPT, XML/JSON | [parser/statements-data.md](parser/statements-data.md) |
| File I/O verbs, SORT/MERGE, EXEC SQL/CICS/IMS, Report Writer | [parser/statements-io.md](parser/statements-io.md) |
| Not sure which parser file | [parser.md](parser.md) (routing page, pipeline, public API) |
| `ASTNode` base, `CobolProgram`, traversal (`walk.py`), `to_json()`, AST JSON schema | [ast-models/program.md](ast-models/program.md) |
| `CobolDataItem`, `PictureClause`, `OccursClause`, `calculate_size()`, `_storage.py`, `sync_slack.py` | [ast-models/data-items.md](ast-models/data-items.md) |
| Statement AST nodes (`models/statements/`), `sql_statements.py`, `exec_statements.py` | [ast-models/statements.md](ast-models/statements.md) |
| Not sure which AST model file | [ast-models.md](ast-models.md) (routing page) |
| Program flow (CFG), `_procedures`, `_abend`, `_cics`, `_sql_whenever` | [analysis/flow.md](analysis/flow.md) |
| Dead code (`DeadCodeAnalyzer`), `InputDependenceAnalyzer`, `_values` | [analysis/dead-code.md](analysis/dead-code.md) |
| Recursion risk, complexity, redundancy, technical debt / health score | [analysis/metrics.md](analysis/metrics.md) |
| Data names (`_names.py`), `UnusedVariableAnalyzer` | [analysis/data-use.md](analysis/data-use.md) |
| `XrefAnalyzer` | [analysis/xref.md](analysis/xref.md) |
| `MoveTypeChecker`, `LinkageChecker` | [analysis/move-linkage.md](analysis/move-linkage.md) |
| `IOLogger`, `IOSequenceAnalyzer`, `CRUDMatrixGenerator`, `IOCoverageReporter`, `_files` | [analysis/io-analysis.md](analysis/io-analysis.md) |
| `DynamicCallAnalyzer` (`value_tracker.py`) | [analysis/dynamic-calls.md](analysis/dynamic-calls.md) |
| Host variables, DCLGEN, SQL/CICS lint, IMS segments & PSB check | [analysis/sql-cics-ims.md](analysis/sql-cics-ims.md) |
| `LanguageEnvironmentAnalyzer` & LE signatures | [analysis/language-env.md](analysis/language-env.md) |
| `LintAnalyzer`, PII, bug/compiler/code pattern rules, SARIF | [analysis/lint.md](analysis/lint.md) |
| Field lineage, `field-impact`, cross-program & JCL joins | [analysis/lineage.md](analysis/lineage.md) |
| Statement-ordered value reach (`value_reach.py`, `value_reach_jobs.py`) | [analysis/value-reach.md](analysis/value-reach.md) |
| Field widening (`field_widening.py`) | [analysis/field-widening.md](analysis/field-widening.md) |
| Business-rule extraction | [analysis/business-rules.md](analysis/business-rules.md) |
| Codebase graph, copybook impact, `ReferenceChecker`, `UnusedCodeAnalyzer` | [analysis/codebase.md](analysis/codebase.md) |
| Program signatures, `CallInterfaceChecker`, `_copy_holes`, semantic diff (`ast_diff.py`) | [analysis/interfaces-diff.md](analysis/interfaces-diff.md) |
| `BoundaryInventoryAnalyzer`, `invocation_counts`, literal values (`gen-fixtures` analysis) | [analysis/fixtures-support.md](analysis/fixtures-support.md) |
| `ConstraintExtractor`, `field_constraint.py`, `_loop_entry.py` | [analysis/constraints.md](analysis/constraints.md) |
| Domain solver (`domains.py`) | [analysis/domains.md](analysis/domains.md) |
| `ConstantFolder` (`const_fold.py`) | [analysis/const-fold.md](analysis/const-fold.md) |
| Not sure which analyzer file | [analysis.md](analysis.md) (routing page, module map, calling conventions) |
| Dialect tables, EXEC SQL/CICS/IMS node types, intrinsic/LE lookups | [dialects.md](dialects.md) |
| Copybook layout, `FieldSpec` flattening, byte widths/offsets (`layout/`, `_storage.py`) | [generators/layout.md](generators/layout.md) |
| `CopybookDataGenerator`, value generation, encodings, record images, RECFM=F/V, masking (`gen-data`) | [generators/record-data.md](generators/record-data.md) |
| Decoding record images, REDEFINES views, compare & convert (`decode`, `compare`, `convert`) | [generators/decode-compare.md](generators/decode-compare.md) |
| `ProgramLayoutIndex` (`layout/program.py`) | [generators/program-layout.md](generators/program-layout.md) |
| `ProgramFixtureGenerator`, `FixtureBundle`, `commarea.py`, `cut_emitter.py` (`gen-fixtures`) | [generators/fixtures.md](generators/fixtures.md) |
| Scenario planner, path conditions, expectations, self-verification (`scenarios.py`, `verification.py`) | [generators/scenarios.md](generators/scenarios.md) |
| Mermaid / DOT flowcharts | [generators/flowchart.md](generators/flowchart.md) |
| Not sure which generator file | [generators.md](generators.md) (routing page, lazy exports) |
| `parse_files`, `scan_files`, batch fault isolation, `_facts_cache.py`, cross-file clones | [batch.md](batch.md) |
| z/OS JCL: jobs, steps, DD → dataset bindings (via lu jcl) | [jcl.md](jcl.md) |
| CICS CSD and BMS maps, DB2 DDL, IMS DBD/PSB (now `lucille.defs`, its own package) | [../defs/index.md](../defs/index.md) |
| Verified CLI subcommand table & routing | [cli.md](cli.md) |
| CLI entry points, verbs, exit codes, `--format`/`--json`, `lucille.toml`, shared flags | [cli/core.md](cli/core.md) |
| CLI `parse`/`batch`/`expand`, `gen-data`/`decode`/`convert`/`compare`, `gen-fixtures`, coverage CLI | [cli/parsing-and-data.md](cli/parsing-and-data.md) |
| CLI `lint` and `check` (`lu cobol check edits`, git baseline, hook) | [cli/lint-and-check.md](cli/lint-and-check.md) |
| CLI analyzers, `scan`, `lineage`/`field-impact`/`reach`, codebase/JCL/LE/workspace commands | [cli/analysis-commands.md](cli/analysis-commands.md) |
| MCP server (`lu mcp`): server wiring, envelope, caveats, packaging | [mcp/server-and-envelope.md](mcp/server-and-envelope.md) |
| MCP COBOL/workspace tool surface & prompts | [mcp/tools.md](mcp/tools.md) |
| MCP workspace guard, caches, cross-program indexes & facts store | [mcp/workspace-and-indexes.md](mcp/workspace-and-indexes.md) |
| MCP JCL, claims, floorplan, maintenance & `run_command` ops | [mcp/jcl-and-ops.md](mcp/jcl-and-ops.md) |
| Not sure which MCP file | [mcp.md](mcp.md) (routing page) |
| Test layout, markers, shared fixtures, coverage floor | [tests/structure-and-conventions.md](tests/structure-and-conventions.md) |
| Corpora (open-source, enterprise), OKF & contract guards | [tests/corpora-and-guards.md](tests/corpora-and-guards.md) |
| Where behaviour is pinned & regression suites | [tests/behavior-pins.md](tests/behavior-pins.md) |
| Not sure which test file | [tests.md](tests.md) (routing page) |
| What the backend adapter and mocky-mock consume (summary of `design/cobol/interface-contract.md`) | [integration.md](integration.md) |

## How each file reads

Every topic file has one shape: frontmatter, a `#` title, a few lines saying
what the area is and where to start, a `## Contents` list (files over ~200
lines), `##` reference sections named for topics, and `## See also` last.
Topic files describe how things **are**. Why a rule exists — the input that
broke a naive version — is kept beside the rule as a one- or two-line
invariant, so a future change does not undo a fix.

## Layers

Dependencies point one way, down this stack (lowest first); a module may
import its own package and anything on a lower or equal layer, and equal
layers must not form a cycle:

1. leaves: `_errors`, `_lines`, `_literals`, `_vocabulary` (COBOL word
   lists), `_source_text` (fixed-format normalization, source-format
   detection), `_storage`, `_file_limits`, `_source_directive`, `_suffixes` (program and copybook file suffixes), `_version` (`__version__`; release-please edits it),
   `profiling`, `jcl`; then `plugins`
2. `models` (the AST)
3. `lexer`, `dialects`
4. `preprocess`, `frontend`
5. `parsers`, then `parser`, then `batch` and `deps` (CALL / COPY dependencies)
6. `layout` (record layout: field specs, offsets, `ProgramLayoutIndex`)
7. `analysis`, then `generators`
8. `portfolio`, `config`, `mcp`, `cli`, then the `lucille.cobol`
   facade, the public `api` and `ast` modules beside it, and `__main__`

`tests/cobol/contracts/test_layer_dependencies.py` enforces it from the source
(module-level, function-local and `TYPE_CHECKING` imports alike), fails on a
module-level import loop anywhere, and keeps any allowed upward import in
`KNOWN_UPWARD` with its reason (empty since 2.0.0). The lexer reads the normalizer
from the `_source_text` leaf, so it no longer imports `preprocess`. Nothing below the facade
imports from `lucille.cobol` itself: read the version from `_version`.

**Imports go at module level.** `tests/cobol/contracts/test_local_imports.py`
fails on function-local imports unless allowlisted (lazy facades, CLI/config/portfolio/jcl
on-demand stacks, and named pairs). When two modules need each other, move the
shared piece into a lower module (as `analysis/field_constraint.py` does).

The facade (`lucille/cobol/__init__.py`) and `api` are lazy (PEP 562): a name's
module is imported on first use, so `import lucille.cobol` loads only
`_version`, and `from lucille.cobol.api import SOURCE_SUFFIXES` adds only
`api` and `_suffixes`. A new facade name goes in `_LAZY` (read by
`lucille.core.lazy.lazy_exports`, imported as `_lazy_exports`), `__all__`, and
`TYPE_CHECKING`; `tests/cobol/contracts/test_lazy_import.py` keeps them in step.

## History (not loaded by default)

Point-in-time material lives outside the topic files (and is excluded from
ripgrep/agent search via root `.rgignore` / `.ignore`):

* [history/](history/) — one archive per topic (`history/parser.md`, …): closed archive of dated fix write-ups and audits moved verbatim on 2026-10-15.
* [log.md](log.md) — closed dated bundle update log (closed 2026-11-25; never add entries).

## Keeping this bundle honest

Two checks, both run by `.githooks/pre-commit` and the test suite:

* **Staleness** — `tools/okf_staleness_check.py` maps every source module
  to the topic file that documents it (`OKF_MAP`); `tests/cobol/test_okf_staleness_map.py`
  fails when a module has no entry.
* **Content** — `tools/okf_check.py` verifies imports, dotted names, symbols,
  repo paths, links/anchors, page size budgets, the CLI table in `cli.md`, and
  generated spans (<!-- okf:gen analysis-module-count -->50<!-- /okf:gen --> analysis
  modules, <!-- okf:gen tokentype-count -->220<!-- /okf:gen --> `TokenType`
  members, <!-- okf:gen cli-subcommand-count -->57<!-- /okf:gen -->
  subcommands). Refresh spans with `python tools/okf_check.py --write`;
  `tests/cobol/test_okf_claims.py` runs the same checks. Declare external
  names with `<!-- okf:external Name ... -->`.
