---
type: Module
title: Test Result Reporting
description: Routing page for src/lucille/mock/report/ -- __LUCILLE__ stdout protocol, TestResult/TestSuiteResult, console/JUnit/JSON formatters, behaviour baselines, execution trace, record-expectations rewrite, corpus sweeps, HTML test reports, step journal, and L4 mainframe oracle.
tags: [report, results, cli-output, trace, record-rewrite, html-report, l4-oracle]
timestamp: 2026-12-19T00:00:00Z
---

# Test Result Reporting

`src/lucille/mock/report/` parses the compiled COBOL test binary's `__LUCILLE__`
stdout stream, renders console/JUnit XML/JSON/HTML reports, compares behaviour
baselines and L4 mainframe artifacts, replays execution traces, and rewrites
recorded expectations back into `.cut` files. Load only the sub-page the table
below names.

## Which file?

| Topic / module | Load |
|---|---|
| `results.py` (`__LUCILLE__` protocol, `TestResult`/`TestSuiteResult`, `all_passed`, framing token), `formatters.py` (console & JUnit XML, crash detail, `END_OF_PROGRAM_TRAP`, escaping gotchas), `json_report.py` (`build_json_report`, `readable_suite`, risky cases, `assertionQuality`), `baseline.py` (v1–v3 behaviour baselines) | [report/results-and-formatters.md](report/results-and-formatters.md) |
| `trace.py` (`--trace`/`--trace-json`, executed path + mock timeline, streaming `TraceFile`, copybook & called-program maps), `branch_coverage.py` / `boundary_coverage.py` / `unreachable.py`, `record_rewrite.py` (`--record-expectations`, `render_expect_value`, `count_targets`, `demote_reach_checks`), `sweep.py` (`scripts/mock/corpus_sweep.py`) | [report/trace-and-recording.md](report/trace-and-recording.md) |
| `test_report.py` (`build_report`, 12-step `_ReportBuild`, L0–L4 levels, `_findings`, `scenario-gap`, `_boundaries`), `program_analysis.py`, `html_report.py` (`render_html`, inline SVG, readability layer), `journal.py` (JSONL step journal), `l4_oracle.py` (`compare_mainframe_artifacts`, L4 confirmation) | [report/test-report-and-oracle.md](report/test-report-and-oracle.md) |
| `coverage.py` (`lu mock run --coverage`, gcov line remapping, `--coverage-fail-under`) | [coverage.md](coverage.md) |

## Pipeline at a glance

```text
compiled test binary stdout (__LUCILLE__ markers) + COB_TRACE_FILE
   │
   ├─► results.parse_stdout() ──► TestSuiteResult { results: [TestResult], tests_run, failures }
   │       ├─► formatters.format_console()   ──► plain-text [PASS]/[FAIL]/[CRASH]/[NOT RUN]
   │       ├─► formatters.format_junit_xml() ──► JUnit <testsuite> XML
   │       ├─► json_report.build_json_report() ──► --json-report v1 dict
   │       ├─► baseline.build_baseline() / compare() ──► behaviour baseline v3
   │       └─► record_rewrite.build_recording_report() + rewrite_cut_text() ──► .cut EXPECT/VERIFY
   │
   ├─► trace.iter_trace() / format_trace_json() ──► --trace / --branch-coverage
   └─► test_report.build_report() + html_report.render_html() ──► lu mock report HTML + L4 oracle
```

## Layering note

Core report modules (`results`, `formatters`, `json_report`, `baseline`,
`trace`, `record_rewrite`, `sweep`, `coverage`, `branch_coverage`,
`boundary_coverage`, `unreachable`, `artifacts`, `journal`, `l4_oracle`,
`program_analysis`) sit **below** `engine` in `.importlinter`; only
`report.test_report` and `report.html_report` sit above `engine` (as feature
modules). `tests/mock/unit/test_layering.py::test_report_modules_are_all_layered`
fails if a new `report` module is not listed in `.importlinter`.

## See also

- [cli.md](cli.md) — `run`, `report`, and `journal` subcommands
- [dsl.md](dsl.md) — `*> STUB EXPECT` convention and `dsl/pictures.py`
- [splicer.md](splicer.md) — `driver.py` and `behaviour.py` marker codegen
- [coverage.md](coverage.md) — gcov line coverage reporting
