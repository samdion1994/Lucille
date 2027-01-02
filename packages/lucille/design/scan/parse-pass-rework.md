# Parse-pass rework: fusing per-file analysis in `lu scan` extraction

Status: design (2027-01-02). Builds on
[`facts-move-down.md`](./facts-move-down.md) (facts derived during
extraction) and the single-`ProgramContext` dedup. This is the
extract half of the fresh-scan `<60s` problem (Item 14 in
[`performance.md`](./performance.md)); the write half is separate.

## Measured premise

Sub-phase split of one worker process, every-20th largest-first
sample of `examples` (293 files, 50 COBOL programs), warmup pass
first, wrapper-timed. Three runs agree within noise; seconds are
per program in parentheses. `extract_program` totals ~7.0s.

| Phase | Seconds | Share of extract |
|---|---|---|
| `cobol._parse` | 2.30 | 27% |
| `cobol._derive_facts` | 2.10 | 24% |
| `findings.cobol_lint` | 1.59 | 18% |
| `rules.program_rules` | 0.57 | 7% |
| `measures.program_measures` | 0.14 | 2% |
| `cobol._ast_connections` | 0.11 | 1% |

`_parse` 2.30s: `expand_copybooks` 0.99 (19.8 ms), `parse_program`
0.66, `tokenize` 0.45, `_preprocess_source` 0.21, pre-expansion
source prep ~0.

`_derive_facts` 2.10s: `_health_facts` 0.88, `_lineage_facts` 0.38,
`builder.absorb` 0.29, `_scope_facts` 0.16, `_statement_facts` 0.09,
`_uses_facts` 0.03, `_unit_facts` 0.01, view/build/stamps 0.26.
Inside `_health_facts` (P0 re-measured it at 0.36–0.37s;
`RedundancyAnalyzer` dominates, `TechnicalDebtAnalyzer` 0.07s —
health is redundancy, not debt; see "P0 results" below).

`cobol_lint` 1.59s: `LintAnalyzer.analyze` 1.09 (21.8 ms per unit),
post-processing residual 0.47 (source-map remap, line-length,
suppressions — these re-read files from disk), `copybook_item_names`
0.01.

Expansion internals: `_scan_copy_statements` 0.14, `_splice_member`
0.01, `_normalize_for_copy_scan` 0.03, `_fit_origins` 0.00. The
remaining ~0.81s of `expand_copybooks` is first-touch member work
per worker process (read, normalize, recursive expansion, member
symbols, conditional compilation) — the member cache and the
file-content cache are already process-scoped and stamp-validated.

## Already shared — do not redo

- `ProgramContext` memoizes flow, xref, procedures, value tracker
  (`dynamic_calls`), dead code, unused variables, layouts; unit
  contexts are built once per contained program.
- `CobolParseView(root=ctx)` hands the scan's contexts to
  `derive_facts`; `CodebaseGraphBuilder.absorb(..., context=ctx)`
  reuses the value tracker.
- Expansion members are cached process-wide through
  `_fs_memo.memo_expansion` with dependency-stamp validation;
  file contents through `_FILE_CONTENT_CACHE`.
- Facts are derived once, during extraction
  ([`facts-move-down.md`](./facts-move-down.md)), and stored as
  payloads; `lu scan` does not re-parse for fill.

The remaining duplication is per-analyzer AST walks and
per-program text handling, not analyzer construction.

## Options

### P1. Redundancy: one paragraph sweep instead of three

`RedundancyAnalyzer.analyze` (0.36–0.37s in P0) runs
`_find_clone_groups` and `_paragraph_fingerprints` as two
independent sweeps, each re-collecting paragraphs and
re-fingerprinting every paragraph with `_Fingerprinter` (type-1
and type-2), and `_paragraph_fingerprints` adds a third
`traverse_depth_first` pass per paragraph in `_body_lines`.
The docstring on `_paragraph_fingerprints` declines to merge
the sweeps to protect the Type-1/Type-2 precedence logic pinned
by tests. P0 shows the merge is worth ~0.1–0.15s, not the
~0.4s first estimated — still the largest single-analyzer win
left in derive_facts.

Design: one per-paragraph pass producing `(type1 digest, type2
digest, leaf_count, body span)`; `_find_clone_groups` and the
fingerprint rows are reductions over that single result, preserving
the current precedence logic verbatim. Also route
`_find_clone_groups`' fresh `ProcedureIndex.build` through
`ctx.procedures`. Gate: the existing clone-group tests must pass
unchanged, and `facts.fingerprints` must be byte-identical.
P0 target (revised): `_find_clone_groups` is 0.31–0.32s and
`_paragraph_fingerprints` 0.05s; the single sweep removes one
full double-fingerprint pass and the `ProcedureIndex` rebuild —
~0.1–0.15s per 50 programs, not the ~0.4s first estimated.

### P2. Memoize complexity on `ProgramContext` — dead (P0)

`LintAnalyzer._complexity` and `rules.program_rules` each call
`ComplexityAnalyzer().analyze(ctx)`; `ProgramContext` has no
`complexity` property. P0 split the call sites: the first call
(`program_rules`, 0.18s / 50 programs, 3.6 ms each) pays the
memoized `ctx.flow` build; the later calls (lint 0.03s,
`TechnicalDebtAnalyzer`'s 0.03s) re-run only the cheap
per-paragraph walk over the shared flow. Memoizing would save
≤0.06s per 50 programs. Do not do it.

### P3. Lint post-processing from memory, not disk

`source_column_offsets(abs_path)` and `add_line_length_findings`
re-read the program and every copybook from disk during lint
post-processing (part of the 0.47s residual), although the scan
already holds the program's `text` in memory and the expander
served the members through the file-content cache. Thread an
optional text provider into both helpers (main file from the
caller's `text`; members from `_cached_read_file`), keeping the
disk-read fallback for callers without one. Output-identical;
gate on the lint test suites and a digest comparison.

### P4. Lint pattern-rule shared index (P0-narrowed)

P0 split `LintAnalyzer.analyze` (0.98–0.99s): pattern + compiler
rules total 0.61s, named collectors 0.37s. The pattern rules
already share one `_Context` (data index, xref, CFG) per unit —
the cost is per-rule statement walks. Two rules dominate:
`truncation` 0.22s (4.2 ms/unit) and `uninitialized` 0.15s
(2.9 ms/unit); `compiler:comparison` is next at 0.07s. Build a
shared per-unit statement/data-reference index for those two
rules (MOVE statements with operand categories; data-item
first-write sites) instead of each walking the AST on its own.
Everything else is ≤0.09s and not a target. Gate on the lint
test suites and a digest comparison; expected ~0.2–0.3s per 50
programs if the walks actually fuse.

### Rejected

- Expansion splicing / `_scan_copy_statements` micro-optimizations:
  ≤0.18s combined; first-touch member work dominates and is
  inherent to per-process workers.
- Skip `_preprocess_source` when expansion reports
  `is_normalized`: only 0.21s, and skipping fixed-format
  normalization risks program-level `REPLACE`/`>>IF` handling.
  Prototype-only, behind a digest gate.
- Fused `_ast_connections` walk: 0.11s total; ~7
  `find_all_by_type` walks are not the problem.
- Defer lint/rules to `results.fill`: fill reads stored facts;
  re-parsing there costs more than the 2.16s lint+rules now.
- Threads for independent analyses: analyses share the
  (non-thread-safe, memoized) `ProgramContext`; extraction
  already saturates 16 worker processes.
- Parser/lexer rewrite: out of scope; the Rust question is
  settled in Item 16 of `performance.md`.

## P0 results (2027-01-02)

Wrapper-timed, same 293-file sample, two runs agreeing within
0.1s on every line (wall 7.33s / 7.41s). Absolute seconds vary
with box load; within-run ratios are the signal.

- `scan.program_rules` 0.55–0.56s: `BusinessRuleExtractor` 0.35–0.36s,
  `ComplexityAnalyzer` (first call) 0.18s, residual 0.02s.
- `LintAnalyzer.analyze` 0.98–0.99s: pattern + compiler rules 0.61s,
  named collectors 0.37s, unit loop 0.01s. Top rules:
  `truncation` 0.22s, `uninitialized` 0.15s,
  `compiler:comparison` 0.07s, `_pii_exposure` / `_io_sequence`
  0.09s each; everything else ≤0.05s.
- `RedundancyAnalyzer.analyze` 0.36–0.37s: `_find_clone_groups`
  0.31–0.32s, `_paragraph_fingerprints` 0.05s, `_body_lines`
  0.00s, dead/unused residual 0.00s (memoized by earlier passes).
- `ComplexityAnalyzer` call sites: `in_rules` 0.18s (first call,
  builds `ctx.flow`), `in_lint` 0.03s, `in_other` 0.03s.

P0 kills P2 (complexity memoization saves ≤0.06s), shrinks P1
(~0.1–0.15s), and narrows P4 to `truncation` + `uninitialized`.

## Sequence and expected impact

1. P1 (redundancy single sweep), then P3 (lint from memory) —
   each independently gated on output identity and benchmarked.
2. P4 (pattern-rule shared index) if the two dominant rules'
   walks fuse as expected.
3. P2 dropped.

Honest arithmetic, revised: P1+P3+P4 optimistically recover
~0.5–0.8s of ~8.5s single-process extract (~6–9%), i.e. ~3–4s
of wall (extract 43.0s → ~39–40s). Necessary, not sufficient:
fresh `<60s` still needs the write-side floor work (~5s: flows
insert, metrics reaching). Incremental scans already beat 60s
(Items 13–14).

## Validation

- Output identity is the gate for every phase: existing
  `tests/cobol` analysis/clone/lint suites unchanged, plus the
  scan digest comparisons (incremental vs fresh, `_derived_dump`
  in `tests/scan/test_scan_derived_carry.py`).
- No `EXTRACT_VERSION` or `FACTS_VERSION` bump: fusion must not
  change stored shapes. Any shape change bumps the relevant
  version and re-benchmarks.
- Benchmark: `scan_bench examples --jobs 8 --repeat 2 --warmup 1`
  vs parent commit, medians; update `performance.md` with the
  new item after landing.
- Ratchets: ruff, mypy strict, complexity ≤ 12, silent-except,
  `lint-imports`, OKF staleness/check for touched
  `.okf/cobol/analysis/` and `.okf/scan/` pages.

## Non-goals

No Rust, no parser or lexer rewrite, no facts-payload schema
change, no change to `ProgramContext` sharing semantics, no
cross-process expansion cache.
