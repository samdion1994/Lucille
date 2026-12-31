---
type: Module
title: Report -- Trace, Recording Rewrite & Corpus Sweeps
description: Execution trace parsing and formatting (trace.py), branch/boundary coverage streaming, record-expectations .cut rewriting (record_rewrite.py), and corpus-sweep snapshots/diffs (sweep.py).
tags: [report, trace, record-rewrite, branch-coverage, sweep]
timestamp: 2026-12-19T00:00:00Z
---

# Execution Trace, Record-Expectations Rewrite & Corpus Sweeps

## Execution trace (`report/trace.py`)

Backs `lu mock run --trace` and `--trace-json` (`TRACE_JSON_VERSION = 1`,
consumed by the VS Code extension). Two channels compose into one report:

1. **Executed path (`COB_TRACE_FILE`):** GnuCOBOL writes runtime trace lines
   with `COB_TRACE_FORMAT='%P|%S|%L'` (space-padded fields; two delimiter-less
   preamble lines). `case_entries` slices the trace from `UT-TESTCASE-<id>`
   entry to `CASE <id> END` (keeping `BEFORE-EACH`/`AFTER-EACH`, dropping
   `BEFORE-ALL`/`AFTER-ALL`), then remaps instrumented line numbers back to
   source via `coverage.build_original_line_map` (dropping splicer-inserted
   lines).
2. **Mock timeline (`__LUCILLE__ MOCK:` markers):** Necessary because channel 1
   drops splicer-inserted lines. `USE REAL CALL` sites print `CALL X (real)`
   (`splicer.injector.REAL_SUFFIX`), converted by `_mock_entry` to
   `{"label": "CALL X", "real": true}` (console header `mocks and real calls,
   in order:`).

### Collapse, copybooks, called programs & streaming
- **Spliced-block collapse:** A contiguous run of trace entries mapping to one
  original line from multiple instrumented lines collapses into a single entry
  with `"spliced": true` and `_statement_verb` (console: `READ (mocked or
  linked by lu mock)`). Loop re-entry starts a new entry; two statements on one
  instrumented line stay separate.
- **Procedure copybooks:** `format_trace_json`'s `copybook_lines`
  (`coverage.build_copybook_line_map` from `StaticCheckResult.source_location_map`)
  retains copybook statements with an additive `file` key (console:
  `(CALCPERF.CPY)`). Entries without `file` belong to `programFile`.
- **Real callees (`USE REAL CALL`):** `format_trace_json`'s `called` map
  (PROGRAM-ID -> source filename + line map from `run._called_line_maps`)
  attributes `TraceEntry.program` entries via `_where` with `file` and
  `program` keys (dropping copybook/splicer lines of the callee).
- **Bounded streaming:** `read_trace` caps reads at `TRACE_BYTE_CAP` (128 MiB,
  `runtime/executor.py`) into `TraceFile` (`cut=True` sets `"traceCut": true`
  in `--branch-coverage` output and prints a warning; `TraceFile.lines()`
  splits lazily and drops a partial tail line). `iter_trace` and
  `iter_case_entries` stream without holding the full trace in memory;
  `TRACE_ENTRY_CAP` (50,000) bounds `--trace` with `truncated: true`.
- **Branch & boundary coverage:** `report/branch_coverage.py`
  (`measure_trace`, one `_Fold` per program using `ClauseAttr` and
  `coverage.build_normalized_line_map` — exact when `line_origins` are present;
  credits `UT-ORIGINAL-ENTRY` by name when absent from `to_normalized`;
  `_Fold._resolve_pending` attributes a pending trailing branch when an
  unmapped paragraph runs or when `finish()` ends after unmapped driver
  statements, keeping trailing `IF` without `ELSE` order-independent while
  leaving traces cut directly on a branch unattributed;
  `program_report` serializes branch outcomes via `_branch_report_items`) folds
  the streamed trace in one pass. `report/boundary_coverage.py` consumes
  `SITE:` hits; `report/unreachable.py` identifies statically unreachable
  branches so self-check dead arms are not reported as gaps.

## Record-expectations rewrite (`report/record_rewrite.py`)

Backs `lu mock run --record-expectations`, turning `*> STUB EXPECT <name>` and
`*> STUB VERIFY ...` comments into concrete assertions without ever touching
hand-written `EXPECT`/`VERIFY` lines (once a stub line is replaced, it can no
longer match the scanner's `*> STUB` pattern on a subsequent run).

```text
StubScanResult (dsl.stub_expectations) ─┐
                                        ├─► build_recording_report() ─► RecordingReport
TestSuiteResult (report.results)       ─┘                                     │
                                                                              ▼
                                                                      rewrite_cut_text()
```

### Value rendering & skip rules (`render_expect_value`, `build_recording_report`, `_classify_recorded_stub`)
- **Plain numeric vs quoted:** Bare for `^-?\d+(\.\d+)?$` (or comma-decimal
  when `decimal_comma=True`, matching `DECIMAL-POINT IS COMMA`), otherwise
  quoted with trailing spaces trimmed (`rstrip(" ")` only — never strip
  `X'09'`–`X'0D'`/`X'1C'`–`X'1F'` control bytes) and `"` doubled.
- **PICTURE-aware rules** (via `dsl/pictures.py`'s `field_pictures` and
  `picture_for`, keyed by bare name when unambiguous and by dotted qualified
  name `OUT-REC.AMT` via `_qualified.qualified_lookup`; group items map to
  `X(length)`):
  - Alphanumeric/alphabetic/national (`is_alphanumeric_picture`: `X`/`A`/`N`/`G`)
    is always quoted; all-spaces renders as `SPACES` (never `""`).
  - All-`LOW-VALUES` in an `is_alphanumeric_picture` item renders as
    `EXPECT NAME TO BE LOW-VALUES`; numeric items and groups stay skipped.
  - Other control bytes (`_not_text_reason`) are skipped non-finally so a later
    run may record them.
  - U+FFFD is checked before control bytes: non-UTF-8 bytes (e.g. packed binary)
    are skipped as `SkippedStub.final=True` (`*> NOT RECORDABLE NAME -- reason`),
    **except** `HIGH-VALUES` (U+FFFD + spaces) in an `X`/`A` item or group
    (`_high_values_in_text`), which stays non-final.
  - `POINTER`/`INDEX` (`address_fields`) and P-scaled items (`has_p_scaling`,
    `_never_recordable`) are skipped as `final=True`.
  - Level-88 condition names (`condition_names`, resolved via
    `qualified_member`) record via driver `IF` checks as `EXPECT F TO BE
    TRUE|FALSE`, and `INDEXED BY` index-names (`splicer.reset.index_names`)
    record bare occurrence numbers, both via `RecordedExpectation.rendered`.
- **Missing recorded value:** Reported skipped as "case crashed before reaching
  the record point" (`--case`/`--tag` exclusions are filtered upstream by the
  scanner).
- **Call counts (`count_targets`, `recorded_counts`):** Resolves each
  `CountStub` to `(category, key)` via `MockDirective.describe()` and pairs
  positionally with `TestResult.counts[n]` (`__LUCILLE__ COUNT` markers) to
  emit `VERIFY` lines. `rewrite_cut_text` rewrites even when only counts were
  recorded.

### File rewrite & label preservation (`rewrite_cut_text`, `demote_reach_checks`)
- Returns `None` when nothing was recorded so the CLI never writes a no-op.
- With `label=True` (default), inserts `assertion_labels.RECORDED_LABEL` above
  each recorded run (bottom-up) and a closing label line (`_closing_label_line`,
  repeating the covering label of the first following non-inline-labelled
  assertion, or a blank line) so recorded lines never inherit an `INTENT` label
  and inline labels are never duplicated.
- `demote_reach_checks` splits lines with `split_source_lines(..., keepends=True)`
  so mixed CRLF/LF files keep exact line numbers and original line terminators.

## Corpus-sweep snapshots & diffs (`report/sweep.py`)

Backs `scripts/mock/corpus_sweep.py` (`lu mock generate` across `--corpus DIR`
with `--timeout`/`--jobs` child processes):
- `classify_output` (via `_tally_boundaries` and `_tally_blockers`) turns
  stdout + exit status into `ProgramResult` with blocker categories
  (`refused (<CODE>)`, `PARSE_ERROR`, `UNRESOLVED_COPYBOOK`, `NO_TEST_CASE`,
  `NO_SCENARIO`, `TIMEOUT`, `EXCEPTION`, or `OTHER` with first line as
  `detail`). Refusal lines on exit 0 are not blockers; unmockable boundary
  sites are tallied separately.
- `SweepSnapshot` serializes as JSON (`format: "lucille-mock-sweep"`,
  `version: 1`, stable relative labels). `--baseline` diffs via `render_diff`;
  `--fail-on-regression` exits 1 if any program gains a new blocker category.
  Tests: `tests/mock/unit/test_sweep_report.py`.
