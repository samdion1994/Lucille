---
type: Module
title: Recursion Risk, Complexity, Clones and Technical Debt
description: Code-quality and structural-risk analyzers built on ProgramFlowAnalyzer -- RecursionRiskAnalyzer (recursion_risk.py), ComplexityAnalyzer (complexity.py), RedundancyAnalyzer (redundancy.py, clones and paragraph fingerprints), and TechnicalDebtAnalyzer (technical_debt.py).
tags: [analysis, recursion-risk, complexity, redundancy, clones, fingerprints, technical-debt, health]
timestamp: 2026-12-19T00:00:00Z
---

# Recursion Risk, Complexity, Clones and Technical Debt

Code-quality and structural-risk analyzers layered over the CFG
([flow.md](flow.md)) and reachability ([dead-code.md](dead-code.md)):
`RecursionRiskAnalyzer`, `ComplexityAnalyzer`, `RedundancyAnalyzer`, and the
composite `TechnicalDebtAnalyzer` (`lu cobol analyze` / `health`). All four
accept a [`ProgramContext`](../analysis.md#calling-conventions) or precomputed
`flow_report=`.

## Contents

* [RecursionRiskAnalyzer](#recursionriskanalyzer)
* [ComplexityAnalyzer](#complexityanalyzer)
* [RedundancyAnalyzer](#redundancyanalyzer)
* [TechnicalDebtAnalyzer](#technicaldebtanalyzer)
* [Caveats](#caveats)
* [See also](#see-also)

## RecursionRiskAnalyzer

```python
from lucille.cobol.analysis import RecursionRiskAnalyzer

report: RecursionRiskReport = RecursionRiskAnalyzer().analyze(ast, flow_report=None)
# report.risks: list[RecursionRisk]
# RecursionRisk.mechanism: "PERFORM" | "GOTO" | "MIXED" | "CALL"
# RecursionRisk.severity: "HIGH" | "MEDIUM" | "LOW" (LOW: CALL into IS RECURSIVE)
# RecursionRisk: mechanism/severity/explanation/procedures/program/is_dynamic/has_escape
```

Detects recursion-driven infinite-loop risks via two mechanisms:

* **PERFORM/GO TO cycles** (reusing `ProgramFlowReport.cycle_details`):
  * `PERFORM_RECURSION` (out-of-line paragraphs performing each other) is
    always `HIGH` regardless of UNTIL/TIMES/VARYING clauses.
  * `GOTO_LOOP` / `MIXED` cycles grade by `_has_escape` over the cycle's
    **strongly connected component** (`_components`, Tarjan over
    `_ESCAPE_EDGE_TYPES` = `INTERNAL_EDGE_TYPES` minus synthetic `IF_BRANCH`/
    `EVALUATE_BRANCH` edges, #393, split with `_escape_successors` and
    `_pop_scc`): `HIGH` if no node in the SCC has an
    outgoing edge or exit (`has_stop_run`, `has_goback`, `has_exit_program`,
    `has_cics_exit`, `has_abend_call`; never `has_return`, which is SORT
    RETURN), else `MEDIUM`. Fall-through-only cycles are never reported.
  * A `MIXED` cycle where a PERFORM of a multi-procedure range (SECTION or
    THRU span) is invoked from *inside* that range with only fall-through hops
    otherwise reports `mechanism="PERFORM"`, `HIGH`
    (`_reenters_own_perform_range`, #350). `_closed_by_perform_range_end`
    (ending SECTION ranges at their last paragraph via `_perform_range`) drops
    impossible priming-read cycles; a hop that is both a PERFORM and a
    fall-through is tried both ways (up to `_MAX_EITHER_HOPS`), dropping the
    cycle only when no execution path can traverse it.
  * **Linear cost per cycle (#373)**: `_FlowIndex` precomputes edge/node maps,
    PERFORM ranges, and per-SCC escape results once per report.
* **Self-recursive and enclosing CALLs**:
  * Static or dynamic CALL (from `ProgramContext.dynamic_calls`) targeting any
    name in `_names_answered_to` (`PROGRAM-ID` + unit's own `ENTRY` names,
    #515) -> `HIGH`, or `LOW` if `IS RECURSIVE`. Walks `own_statements(ast)`
    so contained units' CALLs are not blamed on the outer unit (#274).
  * Contained program CALLing an enclosing unit (`_enclosing_units`:
    `enclosing_program` chain + OO parent units, excluding stacked siblings
    #197) -> `HIGH` (or `LOW` if container is `IS RECURSIVE`), reported on the
    inner unit with `program` = container's name (#274).

Pinned by `tests/cobol/unit/analysis/test_recursion_risk.py` and
`tests/cobol/unit/analysis/program_flow/`. CLI: `lu cobol lint --rule
recursion-check`.

## ComplexityAnalyzer

```python
from lucille.cobol.analysis import ComplexityAnalyzer, ComplexityThresholds

report: ComplexityReport = ComplexityAnalyzer().analyze(ast, flow_report=None)
# report.procedures: list[ProcedureComplexity]
# report.total_complexity / .max_complexity / .mean_complexity / .goto_density (properties)
```

Computes per-procedure McCabe cyclomatic complexity by walking each
procedure's own statement tree (bare `SECTION` headers have complexity 1;
same-named paragraphs in different sections are measured separately via
`ProcedureIndex` keys and `qualified_name`, #258):

* **`cyclomatic_complexity`**: `1` + each `IF`, each `EVALUATE`/`SEARCH`
  `WHEN` arm (excluding `WHEN OTHER`), each loop-form `PERFORM` (`TIMES`/
  `UNTIL`/`VARYING` + each `AFTER` phrase, which also adds 1 nesting level
  #514; plain `PERFORM` adds 0), each target of `GO TO ... DEPENDING ON`
  (plain `GO TO` adds 0), and 1 per present `HANDLER_CLAUSE_PAIRS` pair
  (AT END/NOT AT END, INVALID KEY/NOT INVALID KEY, AT EOP, ON SIZE ERROR, ON
  OVERFLOW, ON EXCEPTION, RECEIVE NO DATA/WITH DATA — 1 whether one or both
  sides are coded #553; SEARCH `AT END` adds 0).
* **`extended_complexity`**: adds 1 per boolean `AND`/`OR` in condition trees
  (`_BOOL_WORD_RE` skips `OR` inside `OR EQUAL`).
* **Nesting, fan-in/out, rating**: `max_nesting_depth` tracks
  IF/EVALUATE/SEARCH/loop-PERFORM only (not handler clauses); `fan_in` /
  `fan_out` count distinct `PERFORM_EDGE_TYPES | GOTO_EDGE_TYPES` neighbors;
  `rating` is LOW/MODERATE/HIGH from `ComplexityThresholds` (defaults
  `moderate=10`, `high=20`). `_analyze_paragraph` delegates traversal and
  scoring to `_walk_node`, `_score_node` (using `_evaluate_bool_ops` for raw
  EVALUATE WHEN conditions), and `_walk_handler_clauses` over
  `HANDLER_CLAUSE_PAIRS`
  ([../ast-models.md](../ast-models.md#nested-statement-bodies)) with an
  `id()` visited set.

Pinned by `tests/cobol/unit/analysis/test_complexity.py`. CLI:
`lu cobol analyze complexity`.

## RedundancyAnalyzer

```python
from lucille.cobol.analysis import RedundancyAnalyzer

report: RedundancyReport = RedundancyAnalyzer().analyze(
    ast, min_clone_statements=3, copybook_item_names=None
)
# report.dead_items / .unused_items (delegated from DeadCodeAnalyzer / UnusedVariableAnalyzer)
# report.dead_ratio / .unused_ratio (properties)
# report.clone_groups: list[CloneGroup]
# report.paragraph_fingerprints: list[ParagraphFingerprint]
```

Combines dead-code/unused-variable ratios (`copybook_item_names` forwarded to
`UnusedVariableAnalyzer`, CMD-C5) with exact whole-paragraph structural clone
detection (no sliding windows or similarity thresholds; groups below
`min_clone_statements`, default 3, are dropped). Given a `ProgramContext`,
`analyze` takes the dead-code and unused-variable reports from the context's
memoized `.dead_code` / `.unused_variables(...)` instead of building fresh
analyzers.

* **Type-1 (exact)**: identical statement tree, operands, conditions, and
  details after `_normalize_text` (collapses whitespace and uppercases outside
  quotes, keeping literal case intact, #391; text with no quote character
  skips the literal split and normalizes in one pass). Unquoted AST-marked literals
  (static CALL/INVOKE/STOP, EVALUATE `WHEN` Literal/Range with `quoted`/
  `start_quoted`/`end_quoted`) are re-quoted (`_unquoted_literals`,
  `_selector_text`).
* **Type-2 (renamed)**: identical structure with identifier tokens
  (`_names.IDENTIFIER_TOKEN_RE` minus `unused_variables._NON_IDENTIFIER_WORDS`)
  consistently mapped to `ID1`, `ID2`, ... per paragraph. Literals and
  behaviour keywords never rename: ACCEPT FROM sources, CALL passing modes,
  SEARCH vs SEARCH ALL (#823), `FUNCTION` names, EXEC CICS option keywords
  with re-quoted `literal_options` (#938), and `_DETAIL_KEYWORDS` (lexer
  keywords + enum values like `LEADING`/`SIZE`/`TIMES`/`INPUT`/rounding
  modes).
* **Fingerprint shape (`_Fingerprinter`)**: nested hashable tuples `(type,
  operands, clauses, details)` (#262) — `clauses` fingerprints
  `HANDLER_CLAUSE_ATTRS` (via `ClauseAttr`), `details` takes `to_dict()` minus
  `_DETAIL_SKIP_KEYS` (positions, bookkeeping, and `possible_values`/
  `possible_values_incomplete`/`possible_values_tracked` so `DynamicCallAnalyzer`
  annotations cannot alter digests #46). Type-1 grouping runs first and
  excludes matched paragraphs by *identity* (not bare name, #353) from Type-2.
  `CloneMember.qualified_name` is set for shared paragraph names (#555).
  Digests are unversioned.

**Paragraph fingerprints (cross-file clones):** `paragraph_fingerprints`
records per-paragraph `name`, `location`, `statement_count`, `body_lines`
`[first, last]` (mapped to `body_origin` by `scan`, #470), and 16-hex-char
blake2b `type1`/`type2` digests over `_canonical` (deterministic
length-prefixed serialization, never `repr()`). Filtered by
`min_clone_statements` and grouped across programs by
`scan.cross_file_clone_groups` (`lu cobol analyze --tree --clones`).

## TechnicalDebtAnalyzer

```python
from lucille.cobol.analysis import TechnicalDebtAnalyzer, DebtWeights

report: TechnicalDebtReport = TechnicalDebtAnalyzer(weights=None, size_threshold=50).analyze(ast)
# report.score: float (0-100, higher = more debt); report.grade: "A".."F" | None
# report.parse_error_count / .caveats / .components / .top_offenders
# report.complexity_summary / .redundancy_summary / .weights
```

Composite explainable debt score combining `ComplexityAnalyzer`,
`RedundancyAnalyzer`, `ProgramFlowAnalyzer`, and `RecursionRiskAnalyzer` (all
accepting precomputed reports or shared `ProgramContext`). Every point traces
to a named finding in `components` (empty programs emit `"no procedures to
rate"`).

* **Four weighted components (`DebtWeights`, defaults 30/30/30/10, normalized
  by sum)**:
  * `complexity`: `(moderate*1 + high*3) / (3*total)`.
  * `redundancy`: mean of `dead_ratio`, `unused_ratio`, and cloned-statement
    ratio.
  * `control_flow`: capped penalties for GO TO density, `ALTER` usage (found
    via `find_all_by_type` on the unit's PROCEDURE DIVISION so contained
    programs' ALTERs are excluded), HIGH recursion risks, and unreachable
    ratio.
  * `size`: share of procedures over `size_threshold` (default 50 statements).
* **Rounding and grading**: clamped `[0, 100]` and rounded to 2 decimals
  before grading so JSON score and grade always agree
  (`TestA7GradeMatchesSerializedScore`): A `<= 10`, B `<= 25`, C `<= 45`, D
  `<= 70`, else F.
* **Parse/copybook errors withhold the grade (#397, #897)**:
  `parse_error_count > 0` or `copybook_error=` keeps `score` but sets
  `grade=None` with a caveat; `unexpanded_copybooks=` keeps the grade and adds
  a caveat unless already withheld (passed by `health` and `scan`).
* **`top_offenders`** (default `top_n=5`): ranks procedures by weighted
  severity (HIGH complexity +30, MODERATE +10, GO TO +3, dead +20, clone +15,
  unreachable +20, no-escape cycle +25).

Pinned by `tests/cobol/unit/analysis/test_technical_debt.py`. CLI:
`lu cobol analyze <file.cbl>`.

## Caveats

Complexity, recursion risk, and health reuse `ProgramFlowReport.caveats`;
`RedundancyReport` merges dead-code and unused-variable caveats;
`TechnicalDebtReport` keeps caller-worded copybook caveats without duplicating
the shared sentence. Shared shape:
[../analysis.md](../analysis.md#calling-conventions).

## See also

* [../analysis.md](../analysis.md) -- routing page, calling conventions, module map
* [flow.md](flow.md) -- `ProgramFlowAnalyzer` and shared procedure/terminator rules
* [dead-code.md](dead-code.md) -- `DeadCodeAnalyzer`
* [data-use.md](data-use.md) -- `UnusedVariableAnalyzer`, `_names.IDENTIFIER_TOKEN_RE`
* [lint.md](lint.md) -- `recursion-check` and `complexity` lint rules
* [../cli.md](../cli.md) · [../batch.md](../batch.md) · [history](../history/analysis.md)
