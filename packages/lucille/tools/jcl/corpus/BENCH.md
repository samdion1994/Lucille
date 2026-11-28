# JCL benchmark history

One row per release: the headline numbers from `harness bench`. The
full set and the comparison with the previous release follow. Timings
are from whatever machine recorded the release (see `env` in
`bench-history.json`). Written by `harness bench --release`; do not
edit by hand.

| Release | Date | Clean | Not clean | No finding | Cases pass | Features with evidence | Rewrite findings | Crash signatures | Generator failures | Mutation score | Lines/s | p99 ms | Peak MB |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| main@2721154 | 2026-11-15 | 95.71% | 10 files | 0 | 36 cases | 36.60% | 0 | 0 | 0 | 55% | 54,021 lines/s | 3.67 ms | 0.39 MB |
| main@7c68f14 | 2026-11-27 | 92.71% | 24 files | 0 | 146 cases | 92.42% | 0 | 0 | 0 | 80% | 48,352 lines/s | 5.96 ms | 0.75 MB |

## main@7c68f14 against main@2721154

13 regressed, 10 improved, 37 the same, 14 context changes, 37 not comparable, 23 new, 0 gone.

| Metric | Baseline | Now | Change | Verdict |
|---|---:|---:|---:|---|
| `corpus.baseline.entries` | 10 | 24 | +140.0% | **regressed** (corpus read different inputs) |
| `corpus.clean_pct` | 95.71% | 92.71% | -3.1% | **regressed** (corpus read different inputs) |
| `corpus.diagnostics.errors` | 10 | 62 | +520.0% | **regressed** (corpus read different inputs) |
| `corpus.findings` | 3 | 5 | +66.7% | **regressed** (corpus read different inputs) |
| `corpus.missing_input_files` | 2 | 7 | +250.0% | **regressed** (corpus read different inputs) |
| `corpus.not_clean` | 10 files | 24 files | +140.0% | **regressed** (corpus read different inputs) |
| `corpus.status.errors` | 7 | 21 | +200.0% | **regressed** (corpus read different inputs) |
| `generate.examples_per_s` | 164.97 inputs/s | 72.94 inputs/s | -55.8% | **regressed** (old value rescaled x0.82 for machine speed) |
| `generate.seconds` | 1.21 s | 2.74 s | +126.2% | **regressed** (old value rescaled x1.22 for machine speed) |
| `harness.cases_s` | 0.02 s | 11.25 s | +70629.6% | **regressed** (old value rescaled x1.22 for machine speed) |
| `harness.coverage_s` | 1.25 s | 2.81 s | +124.4% | **regressed** (old value rescaled x1.22 for machine speed) |
| `harness.generate_s` | 1.21 s | 2.74 s | +126.1% | **regressed** (old value rescaled x1.22 for machine speed) |
| `harness.meta_s` | 0.92 s | 1.77 s | +92.9% | **regressed** (old value rescaled x1.22 for machine speed) |
| `cases.evidence` | 36 cases | 146 cases | +305.6% | improved (cases read different inputs) |
| `cases.pass` | 36 cases | 146 cases | +305.6% | improved (cases read different inputs) |
| `corpus.status.clean` | 223 | 305 | +36.8% | improved (corpus read different inputs) |
| `coverage.corpus_weighted_pct` | 92.85% | 99.80% | +7.5% | improved (coverage read different inputs) |
| `coverage.evidence_pct` | 36.60% | 92.42% | +152.5% | improved (coverage read different inputs) |
| `coverage.generator_reach_pct` | 16.67% | 87.20% | +423.1% | improved (coverage read different inputs) |
| `coverage.generator_unreached` | 155 | 16 | -89.7% | improved (coverage read different inputs) |
| `coverage.thin_used` | 123 | 10 | -91.9% | improved (coverage read different inputs) |
| `coverage.with_evidence` | 71 | 122 | +71.8% | improved (coverage read different inputs) |
| `coverage.without_evidence` | 123 | 10 | -91.9% | improved (coverage read different inputs) |
| `cases.kind.expect` | 34 cases | 67 cases | +97.1% | changed (cases read different inputs) |
| `cases.kind.metamorphic` | 2 cases | 3 cases | +50.0% | changed (cases read different inputs) |
| `cases.provenance.oracle` | 2 cases | 3 cases | +50.0% | changed (cases read different inputs) |
| `cases.provenance.spec` | 34 cases | 61 cases | +79.4% | changed (cases read different inputs) |
| `cases.total` | 36 cases | 146 cases | +305.6% | changed (cases read different inputs) |
| `corpus.files` | 233 files | 329 files | +41.2% | changed (corpus read different inputs) |
| `corpus.lines` | 12,901 lines | 19,003 lines | +47.3% | changed (corpus read different inputs) |
| `coverage.features` | 194 | 132 | -32.0% | changed (coverage read different inputs) |
| `harness.corpus_s` | 0.15 s | 0.19 s | +32.9% | changed |
| `harness.fuzz_s` | 0.33 s | 0.35 s | +5.8% | changed |
| `perf.files` | 233 files | 329 files | +41.2% | changed (perf read different inputs) |
| `perf.lines` | 12,901 lines | 19,003 lines | +47.3% | changed (perf read different inputs) |
| `perf.mem_files` | 48 files | 51 files | +6.2% | changed (perf read different inputs) |
| `perf.timing_spread_pct` | 8.92% | 8.86% | -0.7% | changed (perf read different inputs) |
| `cases.seconds` | 0.01 s | 11.13 s | +118264.9% | not comparable (cases read different inputs) |
| `corpus.check_cpu_s` | 0.34 s | 0.66 s | +92.4% | not comparable (corpus read different inputs) |
| `corpus.check_wall_s` | 0.14 s | 0.19 s | +32.5% | not comparable (corpus read different inputs) |
| `fuzz.inputs_per_s` | 2,304 inputs/s | 2,178 inputs/s | -5.5% | not comparable (fuzz read different inputs) |
| `fuzz.seconds` | 0.33 s | 0.34 s | +5.8% | not comparable (fuzz read different inputs) |
| `meta.applicable_pct` | 91.07% | 64.58% | -29.1% | not comparable (meta ran with different settings) |
| `meta.causes` | 0 | 0 |  | not comparable (meta ran with different settings) |
| `meta.checks` | 1,165 | 3,600 | +209.0% | not comparable (meta ran with different settings) |
| `meta.checks_per_s` | 1,562 checks/s | 2,043 checks/s | +30.7% | not comparable (meta ran with different settings) |
| `meta.crashes` | 0 | 0 |  | not comparable (meta ran with different settings) |
| `meta.files` | 233 files | 300 files | +28.8% | not comparable (meta ran with different settings) |
| `meta.findings` | 0 | 0 |  | not comparable (meta ran with different settings) |
| `meta.seconds` | 0.75 s | 1.76 s | +136.4% | not comparable (meta ran with different settings) |
| `meta.transform.comment-statements.findings` | 0 | 0 |  | not comparable (meta ran with different settings) |
| `meta.transform.compact-fields.findings` | 0 | 0 |  | not comparable (meta ran with different settings) |
| `meta.transform.pad-fields.findings` | 0 | 0 |  | not comparable (meta ran with different settings) |
| `meta.transform.sequence-numbers.findings` | 0 | 0 |  | not comparable (meta ran with different settings) |
| `meta.transform.split-operands.findings` | 0 | 0 |  | not comparable (meta ran with different settings) |
| `mutate.killed` | 11 | 24 | +118.2% | not comparable (mutate ran with different settings) |
| `mutate.module.lucille.jcl.continuation_handler.mutants` | 20 | 30 | +50.0% | not comparable (mutate ran with different settings) |
| `mutate.module.lucille.jcl.continuation_handler.score_pct` | 55% | 80% | +45.5% | not comparable (mutate ran with different settings) |
| `mutate.module.lucille.jcl.continuation_handler.survived_reached` | 9 | 6 | -33.3% | not comparable (mutate ran with different settings) |
| `mutate.mutants` | 20 | 30 | +50.0% | not comparable (mutate ran with different settings) |
| `mutate.score_pct` | 55% | 80% | +45.5% | not comparable (mutate ran with different settings) |
| `perf.files_per_s` | 975.65 files/s | 837.11 files/s | -14.2% | not comparable (perf read different inputs) |
| `perf.growth_exponent` | 0.39 | 0.46 | +18.3% | not comparable (perf read different inputs) |
| `perf.import_ms` | 58.74 ms | 107.57 ms | +83.1% | not comparable (perf read different inputs) |
| `perf.lines_per_s` | 54,021 lines/s | 48,352 lines/s | -10.5% | not comparable (perf read different inputs) |
| `perf.max_ms` | 4.18 ms | 14.99 ms | +259.0% | not comparable (perf read different inputs) |
| `perf.ms_per_kloc` | 18.51 ms | 20.68 ms | +11.7% | not comparable (perf read different inputs) |
| `perf.p50_ms` | 0.70 ms | 0.68 ms | -2.3% | not comparable (perf read different inputs) |
| `perf.p90_ms` | 2.07 ms | 2.49 ms | +20.0% | not comparable (perf read different inputs) |
| `perf.p99_ms` | 3.67 ms | 5.96 ms | +62.3% | not comparable (perf read different inputs) |
| `perf.peak_kb_per_kloc_p50` | 661.00 KB | 676.93 KB | +2.4% | not comparable (perf read different inputs) |
| `perf.peak_mb_max` | 0.39 MB | 0.75 MB | +90.1% | not comparable (perf read different inputs) |
| `perf.peak_mb_p50` | 0.03 MB | 0.02 MB | -24.4% | not comparable (perf read different inputs) |
| `perf.total_s` | 0.24 s | 0.39 s | +64.6% | not comparable (perf read different inputs) |
| `cases.command_evidence_pct` |  | 100% |  | new |
| `cases.commands` |  | 65 commands |  | new |
| `cases.commands_uncovered` |  | 0 commands |  | new |
| `cases.kind.command` |  | 76 cases |  | new |
| `cases.provenance.hand` |  | 82 cases |  | new |
| `corpus.added.control` |  | 0 |  | new |
| `corpus.lost.control` |  | 39 |  | new |
| `corpus.source.bank-of-z.not_clean` |  | 0 files |  | new |
| `corpus.source.cics-cbsa.not_clean` |  | 13 files |  | new |
| `corpus.source.ibm-z-zos.not_clean` |  | 0 files |  | new |
| `corpus.source.stocktrader-cash-account.not_clean` |  | 0 files |  | new |
| `corpus.source.z-ansible-samples.not_clean` |  | 0 files |  | new |
| `corpus.source.zecs.not_clean` |  | 0 files |  | new |
| `corpus.source.zos-cweb-toolkit.not_clean` |  | 0 files |  | new |
| `corpus.source.zosconnect-apirequester.not_clean` |  | 1 files |  | new |
| `corpus.source.zowe-install-packaging.not_clean` |  | 0 files |  | new |
| `meta.transform.comment-fields.findings` |  | 0 |  | new |
| `meta.transform.continue-quoted.findings` |  | 0 |  | new |
| `meta.transform.instream-dlm.findings` |  | 0 |  | new |
| `meta.transform.instream-end-marker.findings` |  | 0 |  | new |
| `meta.transform.library-procs.findings` |  | 0 |  | new |
| `meta.transform.reorder-keywords.findings` |  | 0 |  | new |
| `meta.transform.split-every-comma.findings` |  | 0 |  | new |

