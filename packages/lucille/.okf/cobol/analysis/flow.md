---
type: Module
title: Control Flow Graph and Shared Procedure Rules
description: ProgramFlowAnalyzer (the program_flow/ package CFG) plus the shared procedure-name index (_procedures.py), CICS terminators (_cics.py), abend CALLs (_abend.py), and SQL WHENEVER handlers (_sql_whenever.py).
tags: [analysis, program-flow, cfg, procedures, cics, abend, sql-whenever]
timestamp: 2026-12-23T00:00:00Z
---

# Control Flow Graph and Shared Procedure Rules

The inter-procedure control-flow graph (`program_flow/`) and the shared
procedure-resolution and termination rules (`_procedures.py`, `_cics.py`,
`_abend.py`, `_sql_whenever.py`) every control-flow consumer shares. Related
pages split out by concern:

* Reachability, dead procedures, and input-dependence pruning (`dead_code.py`,
  `input_dependence.py`, `_values.py`): [dead-code.md](dead-code.md)
* Recursion risk, complexity, clones, and technical debt
  (`recursion_risk.py`, `complexity.py`, `redundancy.py`,
  `technical_debt.py`): [metrics.md](metrics.md)

Calling conventions: [../analysis.md](../analysis.md#calling-conventions).

## Contents

* [Same-named procedures](#same-named-procedures)
* [Procedure roots and terminators](#procedure-roots-and-terminators)
* [CICS and abend terminators](#cics-and-abend-terminators)
* [ProgramFlowAnalyzer](#programflowanalyzer)
* [Caveats](#caveats)
* [See also](#see-also)

## Same-named procedures

Two paragraphs in different sections may share a name (`X1` in `S1` and `S2`),
so analyzers never key procedures by bare name (#258; data-item half in
[data-use.md](data-use.md)).

* **`analysis/_procedures.py`**: `ProcedureIndex.build(proc_div)` assigns
  every section/paragraph a unique *key*: bare name when unique, `"X1 OF S2"`
  when shared. `resolve(name, qualifier, from_section)` follows COBOL rules:
  explicit `OF`/`IN` qualifier (`target_qualifier` / `thru_qualifier`), else
  same-section paragraph (`enclosing_section(stmt)` walks `.parent`), else
  unique name; ambiguous references resolve to *every* candidate. Range
  helpers on keys: `span(key)` (section -> header + paragraphs),
  `thru_range(start, end)` (section end runs through its last paragraph, #577;
  `None` if unknown or backwards), `section_paragraphs(key)`, `position(key)`.
  Shared by `program_flow` (scanner + `EdgeCollector.range_members`),
  `DeadCodeAnalyzer`, `ComplexityAnalyzer`, `IOSequenceAnalyzer`,
  `RecursionRiskAnalyzer` (`_FlowIndex.perform_range`), `perform-range` lint,
  `BusinessRuleExtractor`, `const_fold._Procedures`, and `invocation_counts`
  (R10, pinned by `tests/cobol/unit/analysis/test_procedure_ranges.py`).
* **Output contract**: `FlowNode.name` stays bare; `FlowNode.qualified_name`
  is emitted only for shared names; `FlowNode.key` is used by every edge
  `source`/`target`, `thru_target`, `range_members`, entry/exit point, cycle,
  `unreachable_nodes`, and branch `parent_proc`. Consumers join on
  `qualified_name ?? name`. Same field on `DeadCodeItem` and
  `ProcedureComplexity`.

## Procedure roots and terminators

`ProgramFlowAnalyzer`, `DeadCodeAnalyzer`, `IOSequenceAnalyzer`, and
`ConstantFolder` share the same rules for entry points and paragraph
termination (each `_is_terminator` kept deliberately in step):

* **Source order**: sections and top-level paragraphs interleave by
  `location.line` (COBOL allows paragraphs before the first `SECTION`).
  `_procedure_names` guards dedup across registration branches; a SECTION
  header over a same-named top-level paragraph keeps `PARAGRAPH` and ensures
  `_section_paragraphs[name].setdefault()`.
* **Entry point**: first non-declarative procedure (after `END DECLARATIVES`)
  or `LEADING_SENTENCES_NODE`. Declarative sections register as entry points
  (`FlowNode.is_declarative`, serialized when True) so they are never
  unreachable. `IOSequenceAnalyzer._collect_procedures` skips declaratives.
* **Runtime-invoked handlers**: `XML PARSE ... PROCESSING PROCEDURE p [THRU
  q]` -> `FlowEdgeType.XML_PROCESSING_PROCEDURE[_THRU]`
  (`EdgeCollector.process_xml_parse`); `EXEC CICS HANDLE AID|CONDITION|ABEND
  option(paragraph)` -> `FlowEdgeType.CICS_HANDLE` (`process_cics_handle`,
  known procedure targets only). Both live in `INTERNAL_EDGE_TYPES` and
  PERFORM/GOTO sets consumed by cycles, complexity, and flowcharts.
* **SQL WHENEVER (`_sql_whenever.py`, #349)**: `EXEC SQL WHENEVER
  SQLERROR|SQLWARNING|NOT FOUND GO TO p` (`GOTO`, `:p`, `GOTO:P`) is a
  precompiler directive inserting `GO TO p` after each subsequent executable
  SQL statement in source order until replaced or disabled by `CONTINUE`
  (`DECLARE GLOBAL TEMPORARY TABLE` is executable; DECLARE/INCLUDE/BEGIN|END
  DECLARE SECTION are not). `whenever_coverage()` maps covered SQL statement
  `id`s to targets once per run; `EdgeCollector.process_sql_whenever` emits
  `FlowEdgeType.SQL_WHENEVER` from the procedure holding the covered SQL (not
  the directive's paragraph). Pinned by
  `tests/cobol/unit/analysis/test_sql_whenever_references.py`.
* **Terminators**: a paragraph terminates (no fall-through) when *any*
  top-level statement is a hard terminator: `STOP RUN` (not `STOP 'literal'`),
  `GOBACK`, `EXIT PROGRAM`, a CICS/abend terminator (below), any non-
  `DEPENDING` `GoStatement` (including alterable `GO TO.`), `EXIT SECTION`, or
  an exhaustive branch whose every arm terminates (`_procedures.branch_terminates`:
  IF with ELSE, EVALUATE with WHEN OTHER, empty WHEN sharing the next WHEN's
  statements, trailing empty WHEN falling through, #586). Bare `SECTION`
  headers never terminate; terminators inside unconditional inline PERFORMs
  are not top-level.
* **`EXIT SECTION`**: scanner records `exit_section_procedures`;
  `build_fall_through_edges` draws `FALL_THROUGH` to the section's successor
  only when the section is fallen into or in
  `ProgramFlowAnalyzer._sections_entered` (entry/ENTRY, cross-section GO TO,
  or any `GOTO_EDGE_TYPES` target). Pinned by
  `tests/cobol/unit/analysis/test_exit_section_and_alterable_goto.py`.
* **PERFORM-only procedures do not fall through**:
  `graph._sequential_procedures(entry_points)` seeds free procedures via
  `_initial_free_procedures` and runs a reachability fixpoint (propagating via
  `_propagate_free_forward` and `_expand_reachable_edges`) matching
  `DeadCodeAnalyzer`: reachable non-terminating interior of performed ranges
  (walked via `_walk_performed_range`, stopping at unconditional terminators
  so bypassed intermediate paragraphs stay unreachable, matching
  `find_unreachable_nodes`), plus entries, ENTRYs, declaratives, non-PERFORM
  targets not merely in-range jumps inside a `PERFORM THRU` or performed
  section, and successors of non-terminating `free` procedures. A paragraph
  only PERFORMed as its range's end gets no `FALL_THROUGH` edge (eliminating
  priming-read false `MIXED` cycles), and entering a section mid-way does not
  free later members (#842). Declarative sections' last members and `EXIT
  SECTION`s never emit fall-through out of DECLARATIVES (`declarative_sections`,
  #533).
* **Own statements only**: `ProcedureScanner.collect_entry_points` and the
  WHENEVER pass read `models.walk.own_statements(ast)` (#87) so nested
  programs' statements never leak into the outer unit.

## CICS and abend terminators

`_cics.py` (#392) and `_abend.py` (#817) define two rules:

* `cics_exit_kind(stmt)`: `EXEC CICS RETURN`, `XCTL`, or `ABEND` (sets
  `FlowNode.has_cics_exit`, `exit_points`, `exit_statement_kind`, and counts
  as an escape in `RecursionRiskAnalyzer._has_escape` even with `RESP`).
* `cics_terminator_kind(stmt)`: same, minus `RETURN`/`XCTL` carrying
  `RESP`/`RESP2`/`NOHANDLE` (those continue on error and keep fall-through);
  `ABEND` always terminates.
* `_abend.abend_call_target` / `abend_call_terminates`: static
  `CALL 'CEE3ABD'` or `CALL 'ILBOABN0'` (plus site-configured abend modules
  via `set_site_abend_programs` / `using_site_abend_programs` from
  `--abend-program` / `project.abend_programs` / `ScanOptions.abend_programs`
  / MCP `Workspace.site_settings()`; `using_*` is thread-local and overrides
  process-wide `set_*`). Terminates fall-through unless an `ON EXCEPTION` /
  `ON OVERFLOW` handler can continue, sets `FlowNode.has_abend_call`, adds an
  exit point (`"CALL 'CEE3ABD'"`), and counts as an escape in recursion risk.

Pinned by `tests/cobol/unit/analysis/test_cics_terminators.py`. `_cics.py`
also provides `cics_identifier_options()` for data-use sweeps (#588; see
[data-use.md](data-use.md)).

## ProgramFlowAnalyzer

```python
from lucille.cobol.analysis.program_flow import FlowEdgeType, LEADING_SENTENCES_NODE
from lucille.cobol.analysis import ProgramFlowAnalyzer

report: ProgramFlowReport = ProgramFlowAnalyzer().analyze(ast)
# report.nodes: list[FlowNode]   report.edges: list[FlowEdge]
# report.entry_points / .exit_points / .external_calls / .program_cancellations
# report.cycles / .cycle_details / .unreachable_nodes / .branch_nodes
```

Builds the inter-procedure CFG plus synthetic IF/EVALUATE branch nodes.
`FlowEdgeType` members: `PERFORM` / `PERFORM_THRU`, `GOTO` / `GOTO_DEPENDING`,
`CALL` / `CALL_DYNAMIC`, `SORT_INPUT_PROCEDURE[_THRU]`,
`SORT_OUTPUT_PROCEDURE[_THRU]`, `MERGE_OUTPUT_PROCEDURE[_THRU]`,
`XML_PROCESSING_PROCEDURE[_THRU]`, `CICS_HANDLE`, `SQL_WHENEVER`, `ALTER`,
`FALL_THROUGH`, and branch edges `IF_BRANCH`/`IF_THEN`/`IF_ELSE`/
`EVALUATE_BRANCH`/`EVALUATE_WHEN`/`EVALUATE_WHEN_OTHER` (grouped into
`INTERNAL_EDGE_TYPES`, `PERFORM_EDGE_TYPES`, `GOTO_EDGE_TYPES` in `edges.py`).
Sentences before the first header form `LEADING_SENTENCES_NODE`
(`"PROCEDURE DIVISION"`, `scanner.leading_sentences()`).

**Package layout (`src/lucille/cobol/analysis/program_flow/`):**

* `models.py`: `FlowNode` (`to_dict()` emits boolean flags from
  `_FLOW_NODE_ROLE_FLAGS` and `_FLOW_NODE_STATEMENT_FLAGS`), `FlowEdge`,
  `FlowEdgeType`, `BranchArm`, `BranchNode`, `ProgramFlowReport`.
* `scanner.py`: `ProcedureScanner` (each paragraph walked by `_ParagraphScan`
  via an explicit thunk stack dispatching `_VISITORS`, then `_mark_terminating`).
* `edges.py`: `EdgeCollector` (all edge types + `range_members`).
* `cycles.py`: `detect_cycles` / `classify_cycles` — explicit-stack DFS
  reporting one cycle per back edge deduplicated by canonical rotation (#47),
  run over all internal edges, then PERFORM-only, then GO TO-only so pure
  cycles surface regardless of edge order (#203).
* `graph.py`: `build_fall_through_edges`, `compute_convergence_nodes`,
  `find_unreachable_nodes`.
* `condition_text.py` / `statement_text.py`: text rendering (below).
* `analyzer.py`: `ProgramFlowAnalyzer` orchestrator.

**Graph rules:**

* **THRU range reachability**: intermediate paragraphs ride in
  `FlowEdge.range_members` (running through a THRU-end SECTION's last
  paragraph via `_section_last_member`, #577); `find_unreachable_nodes` walks
  runtime edges while cycle detection uses explicit edges only. Pinned by
  `tests/cobol/unit/analysis/test_program_flow_thru_reachability.py`.
* **Fall-through suppression**: reads `terminating_paragraphs` (top-level
  terminators only), never `has_stop_run`/`has_goback`/`has_exit_program`
  (which include nested arms for terminal flowchart nodes and `is_exit_point`).
* **`RETURN` is not an exit**: SORT/MERGE `RETURN` sets `node.has_return`
  only, never `_exit_points`.
* **Every clause body is scanned**: `scan()` special-cases inline PERFORM,
  CALL handlers, IF/EVALUATE/SEARCH/RETURN, XML/JSON exception bodies, and
  iterates `HANDLER_CLAUSE_ATTRS` with an `id`-based `visited` set.

**Condition and statement text:**

* `condition_text.py`: `render_condition_text(expr)` renders
  `ConditionalExpression`/`LogicalExpression` trees (parenthesized `AND`/`OR`/
  `NOT`), falling back through `operands[0]`, `metadata["raw_condition"]`, and
  `expression_type`. Used on `BranchNode.condition_text` and PERFORM UNTIL.
* `FlowNode.exit_statement_kind` / `exit_statement_location` record first
  reached exit (`_record_exit_statement`, serialized only when both set).
* `statement_text.py`: `summarize_statement(stmt)` dispatches through
  `_STATEMENT_SUMMARIZERS` to per-statement helpers (`_summarize_move`,
  `_summarize_perform`, `_summarize_go`, `_summarize_set`, `_summarize_compute`,
  `_summarize_add_subtract`, `_summarize_multiply_divide`, etc.) to render
  compact COBOL one-liners (truncated to 48 chars; `summarize_arm(statements)`
  populates `BranchArm.summary`). Preserves `SET UP/DOWN BY / TO FALSE`,
  `source_operands` + `GIVING`, `MULTIPLY`/`DIVIDE` `division_mode` (#495),
  `PERFORM VARYING`/`TIMES`, and per-receiver `ROUNDED [MODE IS m]`
  (`rounding_of`, #274/#517) because `ast_diff` compares it. EVALUATE
  subjects narrow with `isinstance(s, CobolExpression)`.

## Caveats

`ProgramFlowReport.caveats` collects input gaps, missing procedures
(`flow_caveats`), and unresolved dynamic CALLs once per graph; complexity,
recursion risk, and health reuse it. Shared shape:
[../analysis.md](../analysis.md#calling-conventions).

## See also

* [../analysis.md](../analysis.md) -- routing page, calling conventions, module map
* [dead-code.md](dead-code.md) -- `DeadCodeAnalyzer`, `InputDependenceAnalyzer`, `_values.py`
* [metrics.md](metrics.md) -- `RecursionRiskAnalyzer`, `ComplexityAnalyzer`, `RedundancyAnalyzer`, `TechnicalDebtAnalyzer`
* [const-fold.md](const-fold.md) -- `ConstantFolder`, which shares `_Procedures`
* [../generators.md](../generators.md) · [../cli.md](../cli.md) · [history](../history/analysis.md)
