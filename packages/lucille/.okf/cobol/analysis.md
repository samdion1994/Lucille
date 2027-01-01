---
type: Module
title: Static Analysis
description: Routing page for src/lucille/cobol/analysis/ (39 public modules + the program_flow/ package + 6 private helpers) and dialects/le_signatures.py -- calling conventions shared by every analyzer, which .okf/analysis/*.md file covers which analyzer, the module map and the public imports.
tags: [analysis, routing, dead-code, program-flow, lint, xref, field-lineage, business-rules, fixtures, codebase-graph, sql-cics-lint, le-signatures]
timestamp: 2026-10-15T00:00:00Z
---

# Static Analysis

`src/lucille/cobol/analysis/` holds every static analyzer: 39 public modules, the
`program_flow/` package (the control-flow graph, 8 modules) and 6 private
helpers (`_procedures.py`, `_names.py`, `_files.py`, `_cics.py`,
`_sql_whenever.py`, `_sql_flow.py`) the analyzers share so they cannot
disagree. The reference is split by family under [analysis/](analysis/): read
[Calling conventions](#calling-conventions), then load only the file [Which
file?](#which-file) names. Most analyzers back a same-named [CLI](cli.md) subcommand.

## Calling conventions

**Shape.** Every analyzer takes a parsed `CobolProgram` (`parse_cobol(...).ast`)
and returns a report dataclass with `to_dict()` (`IMSSegmentAnalyzer` returns a
plain `list[IMSDLICall]`). Most are `<Analyzer>().analyze(ast) -> <Report>`;
the exceptions are `MoveTypeChecker` / `LinkageChecker` / `DclgenChecker`
(`.check(ast)`), `HostVariableResolver` (`.resolve(ast)`), `ConstantFolder`
(`.fold(ast, index, seed_values=...)`), `ProgramDiffer`
(`.diff(old_ast, new_ast)`), `CodebaseGraphBuilder` (`.build(paths)` /
`.build_from_directory(root)`, many files), `ConstraintExtractor`
(`.extract(ast, index, boundary_report)`), `BoundaryInventoryAnalyzer`
(`.analyze(ast, index, ...)`, needs a `ProgramLayoutIndex`), and
`DynamicCallAnalyzer` (`.analyze(ast) -> None`: it annotates the AST's CALL
statements in place). CFG consumers (recursion, complexity, debt, lint) accept
a precomputed `flow_report=`.

**Shared facts: `ProgramContext`.** `analysis/context.py`'s `ProgramContext(ast)`
builds one unit's cross-reference (`.xref`), flow graph (`.flow`) and
`ProcedureIndex` (`.procedures`, `None` without a PROCEDURE DIVISION), the
value tracker run over it (`.dynamic_calls`, a `DynamicCallAnalyzer` whose run
filled the dynamic CALLs' possible targets), its `DeadCodeReport`
(`.dead_code`) and its `UnusedVariableReport` (`.unused_variables`, keyed on
the include-copybook-variables flag and the `copybook_item_names` provenance
set, so lint's copybook-excluded run and measures/redundancy's default run
share one build when they ask the same question) lazily, once each. The
analyzers that read those facts take a context wherever they
take an AST: `XrefAnalyzer` / `ProgramFlowAnalyzer` (which then return the
memoized report), `LintAnalyzer`, `BugPatternAnalyzer`, `CodePatternAnalyzer`,
`CompilerCheckAnalyzer`, `ComplexityAnalyzer`, `RecursionRiskAnalyzer`,
`TechnicalDebtAnalyzer`, `RedundancyAnalyzer`, `BusinessRuleExtractor`,
`ProgramSignatureExtractor`, `ConstraintExtractor.extract` and
`ProgramFixtureGenerator.generate*`. A bare AST gets a context for that one
call (`ProgramContext.of`), so nothing is shared across calls unless the caller
passes the same context; `ctx.unit(program)` keeps one per contained program.
`lu scan` builds one per program and hands it to its call rows, business
rules, measures, lint and fact derivation, so the value tracker, dead code,
flow graph, xref and unused-variable run once per unit, not once per reader.
The MCP server keeps one per unit per parse
(`ParsedProgram.context` / `.xref` / `.flow`). Invariants: facts are shared, so
a reader must not mutate a report it got from a context (the `xref` CLI appends
caveats to its own report, which it builds bare); and a context assumes its AST
no longer changes. `BusinessRuleExtractor` and `FieldFlowAnalyzer` keep their
own `XrefAnalyzer` instance: they call its name-resolution helpers, which read
and write the instance's state, so a shared report would not do. Given a
context, `FieldFlowAnalyzer.analyze` still keeps its own instance but takes
the undefined names from `ctx.xref`, the dynamic CALL targets from
`ctx.dynamic_calls` (the unit's own memoized run, `ctx.unit(program)` for a
contained unit, so it is safe whatever the unit contains), and the file
lookups from `ctx.file_layout` (`ProgramLayoutIndex.build_file_index`, once;
`ctx.layout`'s full `build` is only for field resolution). `LintAnalyzer`'s
unused check, `ProgramSignatureExtractor` in lineage and the workspace facts
(`_field_flow`, `_file_facts`) read the same context, so the scan's lineage
and lint run each of these once per unit. `DynamicCallAnalyzer.analyze` and
`DynamicCallAnalyzer`'s per-unit value tracker reuse the unit's `.xref` when
given a context, and `CodebaseGraphBuilder.absorb(..., context=...)` reuses
the parse's context for its CICS and pre-pass value tracker runs. One
exception stays duplicated by design: xref folding of a contained program's
GLOBAL references into its parent's report needs analyzer-internal data-item
identity that `XrefEntry` drops, so a parent's xref runs once per contained
program on top of its own.

**Imports.** Modules here import at module level. The only function-local
imports left are the lazy facade in `analysis/__init__.py` (a `_LAZY` map
given to `lucille.core.lazy.lazy_exports`, imported as `_lazy_exports`, not cached; importing the package
must not load every analyzer) and
`ProgramContext.xref` / `.flow` (both analyzers import `ProgramContext`) and
`.dynamic_calls` (`value_tracker` imports `xref`).
`tests/cobol/contracts/test_local_imports.py` (the rule for all of
`lucille.cobol`: [index.md](index.md)) fails on any other
import inside a function, and `test_layer_dependencies.py` fails on an
eager import loop between modules. When two modules need each other, move
the shared piece into a lower module (as `field_constraint.py` does for
`constraints.py` and `domains.py`) instead of hiding the import in a
function.

**One interface.** `analysis/protocol.py`'s `ProgramAnalyzer` (a
`typing.Protocol`, exported from `lucille.cobol`) is `analyze(ast) -> report`
and `Report` is `to_dict()`. The checkers and `HostVariableResolver` also
answer `analyze()` (delegating to `check()` / `resolve()`).
`tests/cobol/contracts/test_analyzer_protocol.py` lists every class with an
`analyze` as conforming or as a named exception (`BoundaryInventoryAnalyzer`,
`CopybookImpactAnalyzer`, `FieldWideningAnalyzer`, `IMSSegmentAnalyzer`,
`DynamicCallAnalyzer`), and fails on an unlisted new one. The public tiers:
[`design/cobol/public-api.md`](../../design/cobol/public-api.md).

**Scope.** Most analyzers are program-unit scoped: they examine the unit they
are given and skip `ast.contained_programs` (iterate `ast.program_units()` to
cover a file; `LintAnalyzer` and the `program-signature` CLI do).
`LinkageChecker` is the exception: by default
(`include_contained_programs=True`) it walks every contained unit too.
`CobolProgram.get_all_statements()` includes the contained units'
statements, so a unit-scoped analyzer reads `models.walk.own_statements(ast)`
instead: `CRUDMatrixGenerator`, `IOLogger`, the invocation-count ALTER check,
`LanguageEnvironmentAnalyzer`, the constraints EOF-flag scan, the IMS entry
point and PSB checks and the program-flow WHENEVER / ENTRY passes do (#87;
the CRUD matrix gave an outer program its nested program's files, and so did
`program_brief`). `CRUDMatrixGenerator(include_contained=True)` and
`IOLogger(include_contained=True)` cover the whole compilation unit (the mock
program-analysis report asks for that).

**Honest reports: the shared `caveats` key.** "Exact by construction, or
absent" has a second half: what an analyzer could not check is said, never
dropped, so a quiet report is never a clean one. Every report's `to_dict()`
has a top-level `"caveats"`: a list of plain sentences, empty only when the
analyzer saw everything it needed. A report with a more specific field
(`unchecked`, `unresolved`, `unresolved_count`, `ambiguous_columns`, ...)
keeps it and also names it in `caveats`, so a consumer that reads one key
reads every gap. The blind spots the *program* causes are worded once, in
`analysis/caveats.py`, and carried by every analyzer they affect:

| Helper | Gap | Carried by |
|---|---|---|
| `input_caveats(ast)` | a COPY member not expanded (`CobolProgram.omitted_copy_lines`) | every report |
| `flow_caveats(flow)` / `missing_procedure_caveats` | a PERFORM / GO TO / THRU / SORT procedure naming no paragraph or section | `ProgramFlowReport` (and through it complexity, recursion, health), dead code, redundancy |
| `call_caveats(ast)` | a dynamic `CALL identifier` no analysis resolved | flow, recursion, health, `IOLogger`, `LanguageEnvironmentAnalyzer` (`LinkageChecker` names every CALL it could not check, dynamic or external) |
| `parse_caveats(errors, warnings)` | what the *parse* lost: recovered errors, statements dropped ("Unparsed tokens ... skipped"), `EXEC SQL INCLUDE` not found | added by the CLI (`_emit_report`) and `scan` (`FileScan.parse_caveats`); no AST-level analyzer can see it |
| `error_caveats(errors)` | a file a multi-file report could not read | `CodebaseGraph`, `CallInterfaceReport` |

`merge_caveats` joins lists without repeating a sentence; `with_caveats(data,
...)` adds the key to a dict. `analysis/caveats.py` also re-exports
`lucille.core.caveats` (`CAVEAT_ENVELOPE_KEY`, `CAVEAT_KINDS`,
`StructuredCaveat`, `CaveatEnvelope`, `classify_caveat`,
`build_caveat_envelope`) and adds `with_caveat_envelope(data)` to attach the
structured `"caveat_envelope"` (`{complete, count, items}`) alongside
`data["caveats"]` without changing `data["caveats"]` from `list[str]`.
`tests/cobol/contracts/test_report_caveats.py` pins the string-list contract
and `tests/cobol/contracts/test_caveat_envelope.py` pins classification across
every `CONFORMING` analyzer; `test_cli_report_caveats.py` runs every report
subcommand and wants a top-level `caveats` naming the gaps, including a dropped
statement. A new analyzer or subcommand fails them until it fits.
`IMSSegmentAnalyzer.analyze` still returns a plain list; `.report(ast)` returns
an `IMSDLIReport` with caveats (unresolved function codes and segment names),
which `ims-dli` prints. `ConstraintReport` (fixture-generator input, not a
report) has no key. Report origins after copybook expansion:
[analysis/lint.md](analysis/lint.md).

**Structure-aware chunking (`analysis/chunks.py`).** `ProgramChunker.chunk(ast,
source_text, *, source_map=None, source_file=None, include_data=False,
max_lines=None, context=None) -> ChunksReport` (named `.chunk`, not `.analyze`,
because it takes expanded source text alongside the AST) emits
paragraph/section-bounded `CodeChunk` records with deterministic stable IDs
(`<PROGRAM>::<SECTION>::<LEAF>::<sha8>`, or `#part<N>` when split by
`max_lines` with `prev_chunk_id` / `next_chunk_id` continuation links),
`ChunkOrigin` (`file`, `start_line`, `end_line`), `callers`, `callees`,
`data_items` (`ChunkDataItem`: `name`, `role`, `level`, `pic`, `def_line`),
optional DATA DIVISION section chunks (`include_data=True`), JSON (`to_dict()`)
and JSONL (`to_jsonl()`) rendering, and top-level `caveats`. Backed by
`cli/commands/chunks.py` (`_build_chunks_parser`, `_cmd_chunks`).

## Which file?

| Task / question | Classes | Load |
|---|---|---|
| Control-flow graph, shared procedure/CICS/abend/WHENEVER rules | `ProgramFlowAnalyzer`, `ProcedureIndex`, `cics_exit_kind`, `whenever_coverage` | [analysis/flow.md](analysis/flow.md) |
| Dead paragraphs, input-independent decisions, branch-coverage pruning | `DeadCodeAnalyzer`, `InputDependenceAnalyzer`, `ValuePass` | [analysis/dead-code.md](analysis/dead-code.md) |
| Recursion risk, complexity, clones/fingerprints, technical debt | `RecursionRiskAnalyzer`, `ComplexityAnalyzer`, `RedundancyAnalyzer`, `TechnicalDebtAnalyzer` | [analysis/metrics.md](analysis/metrics.md) |
| Data-name normalization (`_names.py`), unused variables | `UnusedVariableAnalyzer`, `base_data_name`, `callee_names` | [analysis/data-use.md](analysis/data-use.md) |
| Symbol cross-reference (definitions, references, roles, `data-items`) | `XrefAnalyzer` | [analysis/xref.md](analysis/xref.md) |
| MOVE type legality, same-file CALL/LINKAGE checks | `MoveTypeChecker`, `LinkageChecker` | [analysis/move-linkage.md](analysis/move-linkage.md) |
| File I/O facts, logging, sequencing, CRUD matrix, coverage | `file_io_facts`, `IOLogger`, `IOSequenceAnalyzer`, `CRUDMatrixGenerator`, `IOCoverageReporter` | [analysis/io-analysis.md](analysis/io-analysis.md) |
| Dynamic CALL / EXEC CICS target value tracking | `DynamicCallAnalyzer` | [analysis/dynamic-calls.md](analysis/dynamic-calls.md) |
| Embedded SQL, DCLGEN, CICS, IMS DL/I and PSB checks | `HostVariableResolver`, `DclgenChecker`, `SqlCicsAnalyzer`, `IMSSegmentAnalyzer`, `check_against_psb` | [analysis/sql-cics-ims.md](analysis/sql-cics-ims.md) |
| IBM Language Environment services, intrinsic functions & signatures | `LanguageEnvironmentAnalyzer`, `le_service_signature`, `intrinsic_signature` | [analysis/language-env.md](analysis/language-env.md) |
| Lint findings, PII exposure, bug/compiler/code-pattern rules, origins, SARIF | `LintAnalyzer`, `PiiAnalyzer`, `BugPatternAnalyzer`, `CompilerCheckAnalyzer`, `CodePatternAnalyzer`, `apply_source_map`, `sarif_log` | [analysis/lint.md](analysis/lint.md) |
| Flow-insensitive field lineage across programs, datasets, tables | `FieldFlowAnalyzer`, `LineageGraph`, `bindings_from_jobs` | [analysis/lineage.md](analysis/lineage.md) |
| Flow-sensitive byte-level value reach across statements and jobs | `ValueReachAnalyzer`, `reach_across_jobs` | [analysis/value-reach.md](analysis/value-reach.md) |
| PICTURE/USAGE widening impact (truncation, layout, refmods) | `FieldWideningAnalyzer` | [analysis/field-widening.md](analysis/field-widening.md) |
| Business rules as decision tables | `BusinessRuleExtractor` | [analysis/business-rules.md](analysis/business-rules.md) |
| Call/copy graph, copybook impact, reference checks, unused code | `CodebaseGraphBuilder`, `CopybookImpactAnalyzer`, `ReferenceChecker`, `UnusedCodeAnalyzer` | [analysis/codebase.md](analysis/codebase.md) |
| Callee signatures, cross-file CALL interface checks, AST diff | `ProgramSignatureExtractor`, `CallInterfaceChecker`, `ProgramDiffer` | [analysis/interfaces-diff.md](analysis/interfaces-diff.md) |
| `gen-fixtures`: boundary inventory and invocation counts | `BoundaryInventoryAnalyzer`, `count_invocations` | [analysis/fixtures-support.md](analysis/fixtures-support.md) |
| `gen-fixtures`: branch/loop/status/carrier constraint extraction | `ConstraintExtractor`, `FieldConstraint`, `first_test` | [analysis/constraints.md](analysis/constraints.md) |
| `gen-fixtures`: domain propagation & witness solver | `solve`, `Witness`, `Unsatisfiable` | [analysis/domains.md](analysis/domains.md) |
| `gen-fixtures`: constant folding & keyed READ keys | `ConstantFolder`, `keyed_read_key` | [analysis/const-fold.md](analysis/const-fold.md) |
| JCL DD -> dataset bindings | `lucille.cobol.jcl` | [jcl.md](jcl.md) |

## Module map (`src/lucille/cobol/analysis/` unless a path is given)

| Module | Main public names | File |
|---|---|---|
| `program_flow/` | `ProgramFlowAnalyzer`, `FlowEdgeType`, `LEADING_SENTENCES_NODE` | [flow](analysis/flow.md) |
| `_procedures.py` | `ProcedureIndex`, `enclosing_section`, `qualify` | [flow](analysis/flow.md) |
| `_abend.py` | `abend_call_target`, `is_abend_program`, `set_site_abend_programs` / `site_abend_programs` / `using_site_abend_programs` | [flow](analysis/flow.md) |
| `_cics.py` | `cics_exit_kind`, `cics_terminator_kind`, `cics_identifier_options` | [flow](analysis/flow.md), [data-use](analysis/data-use.md) |
| `_sql_whenever.py` | `whenever_coverage` | [flow](analysis/flow.md) |
| `dead_code.py` | `DeadCodeAnalyzer`, `DeadCodeReport`, `DeadCodeItem` | [dead-code](analysis/dead-code.md) |
| `input_dependence.py` | `InputDependenceAnalyzer`, `InputDependenceReport`, `Decision`, `UnreachableResult` | [dead-code](analysis/dead-code.md#inputdependenceanalyzer) |
| `_values.py` | `ValuePass` (the value pass behind `InputDependenceAnalyzer`) | [dead-code](analysis/dead-code.md#inputdependenceanalyzer) |
| `recursion_risk.py` | `RecursionRiskAnalyzer` | [metrics](analysis/metrics.md) |
| `complexity.py` | `ComplexityAnalyzer`, `ComplexityThresholds` | [metrics](analysis/metrics.md) |
| `redundancy.py` | `RedundancyAnalyzer` (clone groups, paragraph fingerprints) | [metrics](analysis/metrics.md) |
| `technical_debt.py` | `TechnicalDebtAnalyzer`, `DebtWeights` | [metrics](analysis/metrics.md) |
| `protocol.py` | `ProgramAnalyzer`, `Report` (the shared analyzer interface) | [analysis](#calling-conventions) |
| `caveats.py` | `input_caveats`, `flow_caveats`, `call_caveats`, `parse_caveats`, `error_caveats`, `missing_procedure_caveats`, `merge_caveats`, `with_caveats`, `with_caveat_envelope`, `CAVEATS_KEY`, `CAVEAT_ENVELOPE_KEY`, `CAVEAT_KINDS`, `StructuredCaveat`, `CaveatEnvelope`, `classify_caveat`, `build_caveat_envelope`, `caveats_text` / `CAVEATS_HEADING` | [analysis](#calling-conventions) |
| `chunks.py` | `ProgramChunker`, `CodeChunk`, `ChunksReport` (`to_jsonl(include_caveat_envelope=...)`), `ChunkOrigin`, `ChunkDataItem`; `_unit_end_line` clamps at `END PROGRAM`/contained/following unit headers | [analysis](#calling-conventions) |
| `context.py` | `ProgramContext` (memoized xref, flow graph, procedure index, value tracker, dead code, layout, file-only layout) | [analysis](#calling-conventions) |
| `unused_variables.py` | `UnusedVariableAnalyzer`, `collect_declared_items`, `qualified_data_name` | [data-use](analysis/data-use.md) |
| `_names.py` | `base_data_name`, `strip_subscripts`, `strip_qualification`, `bare_item_name`, `qualified_references`, `callee_names`, `IDENTIFIER_TOKEN_RE`, `strip_translator_arguments`, `is_translator_function` | [data-use](analysis/data-use.md) |
| `xref.py` | `XrefAnalyzer` | [xref](analysis/xref.md) |
| `move_type_checker.py` | `MoveTypeChecker`, `DataCategory`, `MoveViolationKind` | [move-linkage](analysis/move-linkage.md) |
| `linkage_checker.py` | `LinkageChecker`, `LinkageViolationKind` | [move-linkage](analysis/move-linkage.md) |
| `io_logger.py` | `IOLogger` | [io-analysis](analysis/io-analysis.md) |
| `io_sequence.py` | `IOSequenceAnalyzer`, `IOViolationKind` | [io-analysis](analysis/io-analysis.md) |
| `io_coverage_reporter.py` | `IOCoverageReporter`, `CoverageStatus`, `TestType`, `IoCoverageArtifact` | [io-analysis](analysis/io-analysis.md) |
| `crud_matrix.py` | `CRUDMatrixGenerator`, `CRUDMatrix`, `CRUDFlags` | [io-analysis](analysis/io-analysis.md) |
| `io_facts.py` | `file_io_facts`, `sql_fact`, `sql_facts`, `cics_file_fact`, `cics_file_facts`, `FileIOFact`, `SqlFact`, `CicsFileFact`, `sql_table_name`, `CICS_FILE_ACCESS` | [io-analysis](analysis/io-analysis.md) |
| `_files.py` | `record_to_file_map`, `resolve_file_name`, `same_record_area_groups` | [io-analysis](analysis/io-analysis.md) |
| `value_tracker.py` | `DynamicCallAnalyzer` | [dynamic-calls](analysis/dynamic-calls.md) |
| `host_var_resolver.py` | `HostVariableResolver` | [sql-cics-ims](analysis/sql-cics-ims.md) |
| `dclgen_check.py` | `DclgenChecker` | [sql-cics-ims](analysis/sql-cics-ims.md) |
| `sql_cics_lint.py` | `SqlCicsAnalyzer` | [sql-cics-ims](analysis/sql-cics-ims.md) |
| `ims_segment_analyzer.py` | `IMSSegmentAnalyzer`, `IMSDLICall`, `IMSEntryPoint`, `IMSDLIReport` | [sql-cics-ims](analysis/sql-cics-ims.md) |
| `ims_psb_check.py` | `check_against_psb`, `PsbCheckReport`, `PsbFinding`, `IO_PCB` | [sql-cics-ims](analysis/sql-cics-ims.md#dli-calls-against-the-psb) |
| `language_env_analyzer.py` | `LanguageEnvironmentAnalyzer` | [language-env](analysis/language-env.md) |
| `dialects/le_signatures.py` | `le_service_signature`, `intrinsic_signature`, `catalog_to_dict` | [language-env](analysis/language-env.md) |
| `bug_patterns.py` | `BugPatternAnalyzer`, `BUG_PATTERN_RULES`, `BUG_PATTERN_DESCRIPTIONS`, `walk_statements` | [lint](analysis/lint.md#bug-pattern-rules) |
| `compiler_checks.py` | `CompilerCheckAnalyzer`, `CompilerChecks`, `COMPILER_RULES`, `COMPILER_RULE_DESCRIPTIONS` | [lint](analysis/lint.md#compiler-check-rules) |
| `code_patterns.py` | `CodePatternAnalyzer`, `CODE_PATTERN_RULES`, `CODE_PATTERN_DESCRIPTIONS`, `run_code_pattern` | [lint](analysis/lint.md#code-pattern-rules) |
| `pii.py` | `PiiAnalyzer`, `PiiCategory`, `classify_field`, `classify_in_group` | [lint](analysis/lint.md) |
| `lint.py` | `LintAnalyzer`, `RULES`, `ALL_RULES`, `add_call_check_findings`, `add_line_length_findings`, `line_length_findings`, `filter_by_severity`, `add_parse_errors`, `apply_source_map`, `stamp_report_origins`, `fixed_format_column_offset` | [lint](analysis/lint.md) |
| `sarif.py` | `sarif_log`, `SarifResult`, `SarifNotification`, `lint_results`, `call_check_results` | [lint](analysis/lint.md#sarif-output) |
| `field_lineage.py` | `FieldFlowAnalyzer` | [lineage](analysis/lineage.md) |
| `lineage_graph.py` | `LineageGraph` | [lineage](analysis/lineage.md) |
| `lineage_jcl.py` | `bindings_from_jobs`, `load_jobs`, `jobs_from_sources` | [lineage](analysis/lineage.md) |
| `_sql_flow.py` | `analyze_sql` | [lineage](analysis/lineage.md) |
| `value_reach.py` | `ValueReachAnalyzer`, `ValueReachReport`, `ReachedWrite`, `ReachedField`, `DependentDecision`, `operand_names` | [value-reach](analysis/value-reach.md) |
| `value_reach_jobs.py` | `reach_across_jobs`, `JobReachReport`, `ReachedDataset`, `ProgramRun` | [value-reach](analysis/value-reach.md) |
| `field_widening.py` | `FieldWideningAnalyzer` | [field-widening](analysis/field-widening.md) |
| `business_rules.py` | `BusinessRuleExtractor` | [business-rules](analysis/business-rules.md) |
| `codebase.py` | `CodebaseGraphBuilder`, `CopybookImpactAnalyzer` | [codebase](analysis/codebase.md) |
| `reference_check.py` | `ReferenceChecker`, `ReferenceCheckReport`, `ReferenceFinding`, `RULES`, `is_system_program` | [codebase](analysis/codebase.md#referencechecker--unusedcodeanalyzer) |
| `unused_code.py` | `UnusedCodeAnalyzer`, `UnusedCodeReport`, `jcl_runs_from_files` | [codebase](analysis/codebase.md#referencechecker--unusedcodeanalyzer) |
| `program_signature.py` | `ProgramSignatureExtractor`, `extract_signatures` | [interfaces-diff](analysis/interfaces-diff.md) |
| `call_interface.py` | `CallInterfaceChecker`, `CalleeResolver`, `find_callee_file` | [interfaces-diff](analysis/interfaces-diff.md) |
| `_copy_holes.py` | `items_with_copy_holes` | [interfaces-diff](analysis/interfaces-diff.md) |
| `ast_diff.py` | `ProgramDiffer` | [interfaces-diff](analysis/interfaces-diff.md) |
| `boundary_inventory.py` | `BoundaryInventoryAnalyzer` | [fixtures-support](analysis/fixtures-support.md) |
| `invocation_counts.py` | `count_invocations`, `is_plain_eof_loop`, `status_sites` | [fixtures-support](analysis/fixtures-support.md) |
| `constraints.py` | `ConstraintExtractor` | [constraints](analysis/constraints.md) |
| `field_constraint.py` | `FieldConstraint` (re-exported from `constraints.py`) | [constraints](analysis/constraints.md) |
| `_loop_entry.py` | `first_test`, `residual_test`, `loop_tests`, `initial_value`, `written_value`, `times_operand` | [constraints](analysis/constraints.md) |
| `domains.py` | `solve`, `Witness`, `Unsatisfiable`, `NumericDomain` / `TextDomain` / `EnumDomain` | [domains](analysis/domains.md) |
| `const_fold.py` | `ConstantFolder`, `keyed_read_key` | [const-fold](analysis/const-fold.md) |

## Public API

```python
# Importable from the top-level package
from lucille.cobol import (
    DeadCodeAnalyzer, UnusedVariableAnalyzer, ProgramFlowAnalyzer,
    RecursionRiskAnalyzer, ComplexityAnalyzer, RedundancyAnalyzer,
    TechnicalDebtAnalyzer, LintAnalyzer, BusinessRuleExtractor, DclgenChecker,
    IOLogger, IOSequenceAnalyzer, MoveTypeChecker, LinkageChecker,
    LanguageEnvironmentAnalyzer, CRUDMatrixGenerator, DynamicCallAnalyzer,
    ProgramContext,
)
# lucille.cobol.analysis re-exports all of the above plus
from lucille.cobol.analysis import IMSSegmentAnalyzer, HostVariableResolver
# The rest import from their own module
from lucille.cobol.analysis.program_flow import FlowEdgeType, LEADING_SENTENCES_NODE
from lucille.cobol.analysis.xref import XrefAnalyzer
from lucille.cobol.analysis.input_dependence import InputDependenceAnalyzer
from lucille.cobol.analysis.program_signature import ProgramSignatureExtractor, extract_signatures
from lucille.cobol.analysis.call_interface import CallInterfaceChecker
from lucille.cobol.analysis.codebase import CodebaseGraphBuilder, CopybookImpactAnalyzer
from lucille.cobol.analysis.sql_cics_lint import SqlCicsAnalyzer
from lucille.cobol.analysis.ast_diff import ProgramDiffer
from lucille.cobol.analysis.field_lineage import FieldFlowAnalyzer
from lucille.cobol.analysis.lineage_graph import LineageGraph
from lucille.cobol.analysis.lineage_jcl import bindings_from_jobs, load_jobs, jobs_from_sources
from lucille.cobol.analysis.boundary_inventory import BoundaryInventoryAnalyzer
from lucille.cobol.analysis.constraints import ConstraintExtractor
from lucille.cobol.analysis.domains import solve, Witness, Unsatisfiable
from lucille.cobol.analysis.const_fold import ConstantFolder
from lucille.cobol.analysis.invocation_counts import count_invocations
from lucille.cobol.dialects.le_signatures import le_service_signature, intrinsic_signature
```

`lucille.cobol.__all__` lists only the first group (`IOSequenceAnalyzer`, `MoveTypeChecker`,
`LinkageChecker` import but are not in it); `lucille.cobol.analysis.__all__` adds
the second group and the report / item / enum types.

## See also

* [ast-models.md](ast-models.md) (input AST) · [cli.md](cli.md) (CLI wrappers) ·
  [batch.md](batch.md) (`scan`) · [tests.md](tests.md) (`tests/cobol/unit/analysis/`)
* [generators.md](generators.md) -- `ProgramLayoutIndex`, `ScenarioPlanner`,
  `ProgramFixtureGenerator`, flowcharts; [preprocessing.md](preprocessing.md) --
  the expansion source map behind `origin`; [jcl.md](jcl.md) -- JCL adapter
* [history](history/analysis.md) -- dated fix write-ups, audits and bug hunts
