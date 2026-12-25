---
type: Module
title: Report -- Results, Formatters, JSON & Baselines
description: __LUCILLE__ stdout protocol and parser (results.py), console and JUnit XML formatters (formatters.py), JSON run reports (json_report.py), and behaviour baselines (baseline.py).
tags: [report, results, junit, json-report, baseline]
timestamp: 2026-12-19T00:00:00Z
---

# Results, Formatters, JSON Report & Baselines

## `__LUCILLE__` stdout protocol (`report/results.py`)

`parse_stdout(stdout, token=None)` streams stdout line by line through a
`_Parser` class (one handler per marker family).

| Marker | Groups | Effect |
|---|---|---|
| `__LUCILLE__ TESTSUITE: <name>` | `name` | Sets `suite.suite_name` |
| `__LUCILLE__ CASE <id> START: <name>` | `id`, `name` | Creates `TestResult`, appends to `suite.results`, indexes in `by_id`. Colliding `id` appends `(id, previous_name, new_name)` to `suite.duplicate_case_starts` before repointing `by_id[id]`. |
| `__LUCILLE__ CASE <id> FAIL: <reason>` | `id`, `reason` | Appends `reason` to `by_id[id].failure_reasons`; unknown `id` appends `(id, reason)` to `suite.orphan_failures`. |
| `__LUCILLE__ CASE <id> END` | `id` | Sets `by_id[id].ended = True`; unknown `id` appends to `suite.orphan_ends` (non-gating). |
| `__LUCILLE__ SUMMARY: RUN=<n> FAILURES=<n>` | `run`, `failures` | Sets `suite.tests_run` and `suite.failures` (a **check** count, not case count). |
| `__LUCILLE__ MOCK: <label>` | `label` | Positional (`--trace` only): appends to open case's `mock_hits`; dropped outside cases (`BEFORE-ALL`/`AFTER-ALL`). |
| `__LUCILLE__ SITE: <line>` | `line` | Positional (`--boundary-coverage` only): appends normalized-source line to open case's `site_hits`. |
| `__LUCILLE__ RECORD <id> <name>: <value>` | `id`, `name`, `value` | By-id (`--record-expectations` only): appends `(name, value)` to `recorded` (unknown id -> `orphan_records`, non-gating). `_RECORD_RE` reuses `dsl.parser._SUBSCRIPTED_NAME` (supporting spaces in `WS-TABLE(1, 1)`) and greedy `.*` for `value`. |
| `__LUCILLE__ COUNT <id> <n>: <count>` | `id`, `n`, `count` | By-id (`--record-expectations` only): sets `TestResult.counts[n]` via `_COUNT_RE` / `_case_fact`. |
| `__LUCILLE__ EVENT: <label> <key>` | `label` | Positional (baseline mode only): appends `BehaviourEvent` to open case's `events`. |
| `__LUCILLE__ DATA: <hex>[+]` / `DATA: -` | `hex` | Appends hex bytes (from `UTHEXDMP`; `+` = truncated at 32,768 bytes, `-` = non-data-item) to last event. |
| `__LUCILLE__ RC <id>: <value>` | `id`, `rc` | By-id (baseline mode and `RunSuiteRequest.return_codes`): sets `TestResult.return_code` (printed before `END`). |

### Protocol parsing invariants
- **Mid-line markers:** `parse_stdout` locates `__LUCILLE__ ` even after
  leading text, so `DISPLAY ... WITH NO ADVANCING` cannot swallow a marker.
- **Multi-line values (`VALUE-END`):** Every `FAIL`/`RECORD` printing raw field
  bytes is followed by `__LUCILLE__ VALUE-END` (`splicer.driver.VALUE_END_MARKER`).
  Bytes containing `X'0A'` split across lines are rejoined with LF; any text
  preceding `__LUCILLE__ VALUE-END` on the closing line is appended before
  closing.
- **Framing token:** `parse_stdout(stdout, token=T)` reads only
  `__LUCILLE__[T] ` lines (matching `splicer.driver.marker_prefix`), preventing
  program `DISPLAY` output from spoofing markers.
- **Program output cap:** Non-marker stdout lines while a case is open go to
  `TestResult.output` up to `MAX_CASE_OUTPUT_LINES` (2,000); overflow lines are
  counted and SHA-256-hashed into one closing summary line.
- `__LUCILLE__ ERROR:` (unmocked boundary) is intentionally unparsed — it
  reaches raw stdout and increments `UT-FAIL-COUNT`.

### Data model

```python
TestResult(
    case_id, case_name, failure_reasons, ended=False,
    mock_hits, site_hits, recorded, counts, events, output, return_code,
)
# crashed == not ended; passed == not failure_reasons and not crashed

TestSuiteResult(
    suite_name, results, tests_run, failures,
    orphan_failures, duplicate_case_starts, orphan_ends, orphan_records,
)
# all_passed == (
#     failures == 0 and tests_run > 0
#     and not orphan_failures and not duplicate_case_starts
#     and all(r.passed for r in results)
# )
```

`orphan_ends` and `orphan_records` are recorded for visibility but do not gate
`all_passed`. `all_passed` requires both `tests_run > 0` and per-case
`r.passed` so mid-suite crashes and stray `FAIL` markers always fail closed.

## Console & JUnit XML formatters (`report/formatters.py`)

- **`format_console(suite, crash_detail=None, not_run=..., risky=...)`:**
  Renders `TESTSUITE: <name>`, indented `[PASS]`/`[FAIL]`/`[CRASH]`/`[NOT RUN]`
  lines via `_format_console_cases` (risky zero-assertion cases print
  `[PASS] X (risky: asserts nothing)`), optional `ORPHANED FAILURES` /
  `DUPLICATE CASE IDS` blocks via `_format_console_anomalies`, and a summary
  `<run> run, <failed cases> failed[ (<checks> failed checks)][, <n> crashed][, <n> not run][, <n> risky]`.
  Escapes C0 controls (except tab) and DEL via `_console_safe` on printed lines
  only (parsed/JSON values stay raw).
- **`format_junit_xml(suite, crash_detail=None, not_run=...)`:**
  Builds `<testsuite>` via `xml.etree.ElementTree` (`indent` + `tostring`,
  avoiding `minidom` attribute whitespace mangling). Every `<testcase>` carries
  `classname="<suite name>"`. Failing cases get `<failure>` children; crashed
  cases, not-run cases, orphan failures (`orphan-<id>`), and duplicate starts
  (`duplicate-<id>`) get `<error>` children counted into `errors=` and `tests=`.
  Sanitizes XML-1.0-illegal characters with `_xml_safe` (`\xNN`). No `time`
  attributes are emitted (protocol has no timestamps).

### Formatter gotchas
- **Case count vs check count:** `suite.failures` counts failed *checks*, while
  JUnit `failures=` and console `<n> failed` count failed *cases* (excluding
  crashed cases). Console appends `(<checks> failed checks)` only when the two
  differ. Never replace JUnit's recomputed case count with `suite.failures`.
- **Crashed-run summary fallback:** When a mid-suite `STOP RUN` or abort
  prevents `SUMMARY` from printing, `suite.tests_run` and `suite.failures` stay
  `0`. Formatters fall back to `len(suite.results)` and summed failure reasons
  for *display only* — never mutate `suite.tests_run` because `all_passed`
  relies on `tests_run > 0` staying False.
- **Crash detail:** Pass real evidence (`crash_detail`, e.g. timeout exit 124
  or nonzero exit code) when available; only on clean exit 0 without `END` does
  the fallback hypothesis (`_DEFAULT_CRASH_HYPOTHESIS` /
  `CLEAN_EXIT_CRASH_DETAIL`) mention `STOP RUN` or an escaping `GO TO`.
  `driver.END_OF_PROGRAM_TRAP` (`UT-END-OF-PROGRAM SECTION`) catches fall-off
  past the last paragraph directly and emits a `CASE <id> FAIL:` line.

## JSON run report (`report/json_report.py`)

`build_json_report(suite_result, cut_suite=None, crash_detail=None, cut_file=None,
program_file=None, pictures=None, decimal_comma=False, cut_text=None)` produces
the v1 `--json-report` dict (`format_json_report` serializes it):
- Keys `.cut` lookups by 1-based case position (`cut_cases_by_index`), never
  `MockTestCase.name`, so duplicate `TESTCASE` names are never misattributed or
  dropped from `"not_run"` synthesis (`not_run_case_names`).
- Attributes each failure to `kind` (`expect`/`verify`/`unknown`), `.cut` line,
  `expected`, and `actual` (matching each directive's exact rendered head first,
  then splitting on the last `", got "` with `_EXPECT_HEAD_RE` over
  `model.EXPECT_OPERATORS`; only `rstrip()`s `actual` so leading spaces stay
  visible). Plain `=` keeps bare `expected`; other operators prefix it.
- With `pictures` (`dsl.pictures.field_pictures`), renders plain numeric
  `actual` via `dsl.pictures.display_numeric_value` (keeping raw bytes in
  `actualRaw` and `got -12.34 (displayed as 0001234-)` in `message`).
  `readable_suite` applies the same display formatting to console and JUnit.
- Attaches `returnCode` (when present), `assertions`, `risky` (`risky_case_ids`),
  `summary.casesRisky`, `duplicateCaseStarts`, `orphanEnds`, and (when
  `cut_text` is given) `summary.assertionQuality`.

## Behaviour baselines (`report/baseline.py`)

- `build_baseline(suite_result, inputs, version)` records per-case `name`,
  `status`, `return_code`, `events` (label + hex values), and `output`, plus
  newline-normalized (`read_utf8_source`, BOM stripped, CRLF/CR -> LF) SHA-256
  digests of inputs (`sha256_file`).
- `write_baseline` writes LF JSON via `lucille.core.atomic_write`.
- `load_baseline` (`BaselineError` -> exit 2) supports `VERSION = 3` (v2 adds
  cursor inputs & returned `LINKAGE`; v3 adds `EXEC CICS RIDFLD` and resource
  names) and older `READABLE_VERSIONS` (1, 2) by projecting new runs down via
  `_as_version` and recording `BaselineComparison.notes`.
- `compare()` matches cases by name and occurrence index (for duplicate case
  names) into `same` / `differs` / `new` / `not-run`; only `differs` fails
  `BaselineComparison.matches`. `compare_case` reports the first differing
  event/output/RC/status. `format_comparison` renders console text; `to_dict()`
  backs `--baseline-json`.
