---
type: Module
title: Analysis
description: Routing page for src/lucille/mock/analysis/ -- mock_surface boundary detection, the refusal/ fail-closed reachability and planning gate, helper analyses (linkage, CICS, declaratives, clause bodies, I/O layout, dependencies), mock contracts, assertion labels, and dialect risk.
tags: [analysis, reachability, refusal, fail-closed, contracts, dialect-risk]
timestamp: 2026-12-19T00:00:00Z
---

# Analysis

`src/lucille/mock/analysis/` discovers every mockable external boundary in a
COBOL program, decides per test case and program-wide what must be refused
fail-closed before splicing, and produces quality signals (`assertion_labels`,
`dialect_risk`, `mock_contracts`) for `lu mock lint`, `run`, and `report`. The
reference is split under [analysis/](analysis/) -- load only the file the table
below names.

## Which file?

| Topic / module | Load |
|---|---|
| `mock_surface.py` (boundary categories, fail-closed statement allowlist, nested walking, clock `ACCEPT`, pure/mixed `SORT`), `clause_bodies.py`, `io_copy.py` (host variable shapes, `VARCHAR`, groups, `into_move`), `dependencies.py` | [analysis/surface-and-helpers.md](analysis/surface-and-helpers.md) |
| `cics_resp.py` / `_cics_cvda.py`, `cics_handle.py`, `cics_eib.py`, `linkage.py`, `declaratives.py`, `alter.py`, `sql_whenever.py`, `loops.py`, `exact_counts.py`, `source_map.py`, `flow_targets.py` | [analysis/surface-and-helpers.md](analysis/surface-and-helpers.md) |
| `refusal/` (`_types.py`, `_gates.py`, `_reachability.py`, `_plans.py`, `_explanations.py`): whole-program & paragraph-scoped checks, per-case & program-wide re-checks, `directive_matches_site`, `CANCEL`, `DYNCALL`, `real_programs.py`, `USE REAL SQL`/`real_cics` precedence | [analysis/refusal-and-reachability.md](analysis/refusal-and-reachability.md) |
| Reachability BFS (`PERFORM`/`SECTION`/`THRU`/`GO TO`/`SORT`/`XML PARSE`/`DECLARATIVES`, shared paragraph qualification), `GO TO` fall-through closure & `FALLTHROUGH_BOUNDARY`, section-end & closed-PERFORM-range stops, terminator & `GO TO`-exit plans, `flow_mocks.py`, `flow_probes.py`, linear scaling | [analysis/refusal-and-reachability.md](analysis/refusal-and-reachability.md) |
| `mock_contracts.py` (`CALL`/`SQL` static contracts), `assertion_labels.py` (INTENT/CHARACTERIZATION labels & quality summaries), `dialect_risk.py` (GnuCOBOL vs IBM divergence hotspots & dialect clearance) | [analysis/contracts-and-quality.md](analysis/contracts-and-quality.md) |
| `*> STUB EXPECT` scanner (`src/lucille/mock/dsl/stub_expectations.py`) | [dsl.md](dsl.md) |

## Pipeline at a glance

```text
CobolProgram (after analysis.flow_targets.normalize_flow_targets)
   │
   ▼
mock_surface.analyze() ──────────────► MockSurface
   walks PROCEDURE DIVISION             - call_sites, boundary_sites,
   recurses via iter_clause_bodies        use_procedures, alter_resets,
   classifies closed over verb type       pure_sort_keys, whenever_sites
   │
   ▼
Whole-program checks (refusal/_gates.py):
   check_source_format              -> UNSUPPORTED_SOURCE_FORMAT
   check_whole_program[_scoped]     -> PARSE_ERROR, PARSE_WARNING,
                                       UNSUPPORTED_NESTED_PROGRAM,
                                       UNSUPPORTED_DECLARATIVES,
                                       UNSUPPORTED_ALTER,
                                       UNSUPPORTED_PHANTOM_PARAGRAPH
   check_expansion_warnings         -> EXPANSION_WARNING (lossy decode only)
   check_unresolved_copybooks[_scoped] -> UNRESOLVED_COPYBOOK
   check_nested_exec                -> NESTED_EXEC, UNSPLICEABLE_EXEC,
                                       UNSUPPORTED_SQL_WHENEVER
   check_linkage_layout             -> UNSUPPORTED_LINKAGE_LAYOUT,
                                       UNSUPPORTED_LINKAGE_ADDRESSING
   check_cics_eib_layout[_scoped]   -> UNSUPPORTED_CICS_MACRO,
                                       UNSUPPORTED_CICS_DFHCOMMAREA
   │
   ▼
Per-case & whole-suite gates:
   check_test_case (via _TestCaseGate) -> reachability BFS + directive match +
                                          program-wide re-check + VERIFY/FILE-STATUS/
                                          CAPTURE/CICS condition checks
   find_terminator_plans            -> TerminatorPlan or UNSUPPORTED_TERMINATOR_LAYOUT
   find_goto_exit_plans             -> GotoExitPlan (whole-program fixpoint)
   find_flow_mock_plans             -> FlowMockPlan or UNRESOLVED_/UNSUPPORTED_FLOW_MOCK_TARGET
   check_clause_bodies              -> UNLIFTABLE_CLAUSE_BODY
   check_real_program               -> USE REAL CALL checks
   check_call_contracts / check_sql_contracts -> MOCK_CONTRACT_*
```

## Core invariants

- **Verified-attribute boundary:** `mock_surface` and `refusal/` depend only on
  the pinned `lucille.cobol` AST attributes in [integration.md](integration.md)
  (not on `ProgramFlowAnalyzer` or `DynamicCallAnalyzer`), so gate correctness
  remains independently auditable.
- **Name normalization:** Every parse site must call
  `analysis.flow_targets.normalize_flow_targets(ast)` right after `parse_cobol`
  so `PERFORM`/`GO TO` targets are uppercased, contained programs are detached
  from the outer tree, `ALTER` targets are expanded, and shared paragraph names
  across `SECTION`s are qualified as `X OF S`.
- **Gate superset rule:** Any violation the splicer treats as an invariant
  failure (`AMBIGUOUS_MOCK`, `UNSUPPORTED_NESTED_MOCK_TARGET`,
  `UNSUPPORTED_MOCK_TARGET_LAYOUT`, `CAPTURE_ARG_OUT_OF_RANGE`,
  `UNLIFTABLE_CLAUSE_BODY`) is checked program-wide against the unfiltered site
  set, not only the reachable subset.
- **Every refusal code is explained:** `refusal/_explanations.py`'s
  `REFUSAL_EXPLANATIONS` backs `lu mock explain <CODE>` and is cross-checked in
  both directions by `tests/mock/unit/test_refusal_explanations.py`. No refusal
  message or explanation cites a `design/mock/` path.
- **Layering:** `analysis` never imports `dsl` (the refusal gate receives
  `suggest_fix` from `engine/checks.py`).

## See also

- [splicer.md](splicer.md) — consumes `BoundarySite`, `ScopeMap`, and refusal
  plans to generate spliced COBOL
- [dsl.md](dsl.md) — `.cut` grammar, `MockCategory`/`MockDirective`/`MockTestCase`,
  and `dsl/stub_expectations.py`
- [report.md](report.md) — consumes `assertion_labels`, `dialect_risk`, and
  `mock_surface` for `lu mock report`
- [integration.md](integration.md) — the pinned `lucille.cobol` AST contract
