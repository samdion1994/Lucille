---
type: Module
title: Report -- Test Report, HTML Renderer, Journal & L4 Oracle
description: test_report.py (12-step report builder and L0-L4 levels), program_analysis.py, html_report.py (standalone/fragment HTML + inline SVG), journal.py (step journal), and l4_oracle.py (offline mainframe oracle).
tags: [report, test-report, html-report, journal, l4-oracle]
timestamp: 2026-12-19T00:00:00Z
---

# Test Report, HTML Renderer, Step Journal & L4 Oracle

Backs `lu mock report` and `lu mock journal` ([cli.md](../cli.md)) plus the
`cobol-test` skill handover.

## Test report builder (`report/test_report.py`)

`build_report(ReportOptions) -> dict` orchestrates twelve steps via
`_ReportBuild`, each emitting `{id, title, status (ok|warn|fail|skipped),
summary, details, command?}`:

1. `check_environment` — `runtime.status.probe` (skippable via
   `probe_toolchain=False`; points missing setup to `lu mock setup --check`).
2. `understand_program` — `ProgramFlowAnalyzer` + `ComplexityAnalyzer`.
3. `extract_rules` — `BusinessRuleExtractor` (soft import; sets `rulesAvailable`
   and `skipped` if absent).
4. `analyze_program` — delegates to `program_analysis.analyze_program`.
5. `inventory_suite` — parses `.cut` via `dsl.parser` +
   `assertion_labels.scan_assertion_labels` (joins `PROVIDER` rows via
   `MockTestCase.template_name`; rule `citedBy` lists `expanded_names`).
6. `link_cases` — computes case reach (PERFORM targets closed over non-`CALL`/
   non-`FALL_THROUGH` edges plus `_section_members` for reached `SECTION`s;
   drops synthetic nodes like `X__IF_1`; maps expanded lines back via
   `coverage._matching_index_map`) and populates `boundaries` (`_boundaries`
   over `mock_surface.analyze` sites excluding `STOP RUN`/`GOBACK`, with
   `mockedBy` via `directive_matches_site` keyed by `.cut` line and
   `reachedUnmockedBy`).
7. `lint_suite` — `engine.checks.run_static_checks`.
8. `check_scenarios` — `ProgramFixtureGenerator.generate_with_scenarios_from_file`
   (`scenario_coverage`).
9. `run_suite` — runs or loads `--run-json` / `--execute` (in-process via
   `_run_step` -> `engine.run_suite`, using lazy `_work_dir()` cleaned up in
   `finally`; matches `--run-json` cases by `.cut` line then name-in-order;
   collects unmatched synthetic/orphan entries or failed-count mismatches into
   `run_errors`, raising a high `run-failure` finding and setting
   `summary.runFailed` so `report` exits 1). Also covers the `coverage` step.
10. `measure_mutation` — runs or loads `--mutate` (in-process via `_mutate_step`
    -> `mutation.runner.run_mutation`; writes no report -> `skipped`). Stores
    `scorePercent` truncated (never rounded) to 1 decimal and evaluates the
    threshold via exact `Fraction(100 * (killed + timeouts), scored) >=
    Fraction(str(threshold))` matching `mutate --fail-under`.
11. `flag_dialect` — `_find_risks` via `analysis.dialect_risk.find_dialect_risks`
    with `apply_dialect_filter` when `ReportOptions.dialect` is set, recording
    `neutralizedByDialect` alongside active blocking risks.
12. `decide_levels` — `_case_level` + `_apply_l4_oracle` (when
    `ReportOptions.mainframe_output` is set).

When spawning any child command, `test_report` uses
`lucille.core.selfexec.module_command("lucille.mock")` so standalone binaries
and interrupts (including Windows SIGBREAK) behave cleanly.
`LEADING_SENTENCES_NODE` is imported with a `"PROCEDURE DIVISION"` fallback.

### Verification levels & findings

| Level | Criteria |
|---|---|
| **L0** | Static analysis / lint only |
| **L1** | Executed and passed |
| **L2** | L1 + >= 1 assertion + suite mutation score >= threshold (default 80%) |
| **L3** | L2 + zero active high/medium dialect risks within case reach |
| **L4** | Mainframe-confirmed via `--mainframe-output` (`l4_oracle.py`); shown as reminder only when not provided |

Severity-ordered `_findings` categories (assembled via `_append_finding`,
`_case_findings`, `_mutation_findings`, `_structure_findings`, and
`_scenario_findings`; kept in sync with `cobol-test`'s `reference/report.md`,
pinned by `tests/mock/unit/test_cobol_testing_plugin.py`):
`refused`, `run-failure`, `test-failure`, `suspected-bug` (failed `INTENT`
assertion), `no-assertion`, `missing-assertion` (surviving mutant), `dead-code`,
`untested-paragraph`, `rule-without-intent`, `unlabelled`, `dialect`,
`coverage`, `scenario-gap`, `scenario-gap-covered-by-hand`.

- **Scenario gap cross-check:** Uses `ArmOutcome.origin` (from
  `stamp_arm_origins`) against `coverage["uncoveredLines"]`: covered by hand
  becomes `scenario-gap-covered-by-hand` (info); uncovered or no coverage stays
  `scenario-gap`. `_plain_arm_reason` strips `EVALUATE@405/WHEN#1:` prefixes
  and maps known reasons via `_ARM_REASONS`.

## Program analysis block (`report/program_analysis.py`)

`analyze_program` fills the report's `analysis` section from the same AST
(static imports via `_load`; any raising analyzer lands in `failed` with its
section set to `None` and step status `warn`, never an empty list): health
(`TechnicalDebtAnalyzer`), complexity, lint (`LintAnalyzer`), redundancy,
signature (`ProgramSignatureExtractor`), boundaries, CRUD, SQL/CICS, xref, and
a paragraph call graph (whose nodes' `testedBy` is populated after inventory).
Large lists are capped (`MAX_DATA_ITEMS`, `MAX_LINT_FINDINGS`, `MAX_EDGES`)
with `truncated`; graphs over `MAX_GRAPH_NODES` omit the SVG.

## HTML renderer (`report/html_report.py`)

- `render_html(report, standalone=True)` produces a single offline file (inline
  CSS/JS, light/dark `[data-theme]` tokens, no network fetches, inline layered
  SVG for the call graph via `_call_graph_svg` / `_call_graph_depths` /
  `_call_graph_layout` / `_svg_edge_paths` / `_svg_node_boxes` — never Mermaid).
  Standalone puts `<title>` and `<style>` inside `<head>` and avoids `<title>`
  inside `<body>` (graph boxes carry `data-tip`, converted to SVG `<title>`
  elements on load). `standalone=False` returns a fragment starting with
  `<title>`.
- Readability layer: `_SEVERITY_LABEL`, `_CATEGORY_LABEL`, `_ADVICE` ("What to
  do" shown for `_EVIDENCE_DETAIL` or empty detail, never info), `_GLOSSARY`,
  `_next_steps` (top 5 prioritized actions), and `_grouped` (folds findings
  sharing `(severity, category, title)`).
- Section order (with `nav.toc`): next steps, findings, test cases, boundaries,
  program analysis, rules, paragraphs, dialect risks, steps, journal, levels,
  glossary. Tolerates older report dicts lacking `analysis`, `boundaries`, or
  carrying legacy `unavailable`.

## Step journal (`report/journal.py`)

Append-only JSONL backed by `STATUSES`, `default_journal_path`, `parse_batch`
(decoding via `_load_batch_items` and validating via `_validate_batch_entry`),
and `read_journal` returning `(entries, problems)` — malformed lines are
reported as problems, never silently dropped.

## Offline L4 mainframe oracle (`report/l4_oracle.py`)

`compare_mainframe_artifacts` -> `L4ComparisonResult` scans `--mainframe-output
DIR` for JES spool logs carrying `__LUCILLE__` markers (parsed via
`report/results.py`) and compares output datasets copybook-aware via
`splicer/real_files.py:compare_file`.
- Matches cases by name; a name is promoted to **L4** only when **every**
  occurrence of that name passed on both sides.
- Any local output dataset missing from `--mainframe-output` records
  `missing_datasets` and blocks all L4 promotions.
- When no output datasets exist, `datasetComparison` is `"not performed"` and
  the level reason and summary state that confirmation rests on spool results
  alone.
