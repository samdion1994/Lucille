# COBOL benchmark history

One row per release: the headline numbers from `harness bench`. The
full set and the comparison with the previous release follow. Timings
are from whatever machine recorded the release (see `env` in
`bench-history.json`). Written by `harness bench --release`; do not
edit by hand.

| Release | Date | Clean | Not clean | No finding | Cases pass | Features with evidence | Rewrite findings | Crash signatures | Generator failures | Compiler agrees | Lines/s | p99 ms | Peak MB |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| main@8357a64 | 2026-11-15 | 83.92% | 290 files | 0 | 50 cases | 51.52% | 0 | 0 | 0 | 83.80% | 11,570 lines/s | 189.49 ms | 1,883 MB |
| main@7c68f14 | 2026-11-27 | 83.67% | 394 files | 0 | 217 cases | 100% | 0 | 0 | 0 | 82.39% | 15,298 lines/s | 154.77 ms | 26.54 MB |

## main@7c68f14 against main@8357a64

19 regressed, 22 improved, 34 the same, 16 context changes, 32 not comparable, 33 new, 2 gone.

| Metric | Baseline | Now | Change | Verdict |
|---|---:|---:|---:|---|
| `corpus.added.data_entries` | 79 | 98 | +24.1% | **regressed** (corpus read different inputs) |
| `corpus.baseline.entries` | 290 | 405 | +39.7% | **regressed** (corpus read different inputs) |
| `corpus.baseline.regressions` | 0 | 1 |  | **regressed** (corpus read different inputs) |
| `corpus.caveat_files` | 101 | 126 | +24.8% | **regressed** (corpus read different inputs) |
| `corpus.clean_pct` | 83.92% | 83.67% | -0.3% | **regressed** (corpus read different inputs) |
| `corpus.diagnostics.errors` | 6 | 14 | +133.3% | **regressed** (corpus read different inputs) |
| `corpus.findings` | 14 | 16 | +14.3% | **regressed** (corpus read different inputs) |
| `corpus.missing_input_files` | 58 | 83 | +43.1% | **regressed** (corpus read different inputs) |
| `corpus.not_clean` | 290 files | 394 files | +35.9% | **regressed** (corpus read different inputs) |
| `corpus.status.dropped` | 250 | 348 | +39.2% | **regressed** (corpus read different inputs) |
| `corpus.status.errors` | 6 | 10 | +66.7% | **regressed** (corpus read different inputs) |
| `corpus.status.unchecked` | 26 | 34 | +30.8% | **regressed** (corpus read different inputs) |
| `generate.examples_per_s` | 176.86 inputs/s | 64.41 inputs/s | -63.6% | **regressed** (old value rescaled x0.77 for machine speed) |
| `generate.seconds` | 1.13 s | 3.11 s | +174.6% | **regressed** (old value rescaled x1.30 for machine speed) |
| `harness.cases_s` | 0.06 s | 48.13 s | +75703.1% | **regressed** (old value rescaled x1.30 for machine speed) |
| `harness.coverage_s` | 8.94 s | 12.46 s | +39.4% | **regressed** (old value rescaled x1.30 for machine speed) |
| `harness.generate_s` | 1.13 s | 3.10 s | +174.7% | **regressed** (old value rescaled x1.30 for machine speed) |
| `harness.meta_s` | 15.21 s | 22.53 s | +48.1% | **regressed** (old value rescaled x1.30 for machine speed) |
| `oracle.agree_pct` | 83.80% | 82.39% | -1.7% | **regressed** (oracle read different inputs) |
| `cases.evidence` | 50 cases | 217 cases | +334.0% | improved (cases read different inputs) |
| `cases.pass` | 50 cases | 217 cases | +334.0% | improved (cases read different inputs) |
| `corpus.added.verbs` | 13,953 | 13,943 | -0.1% | improved (corpus read different inputs) |
| `corpus.diagnostics.drop_warnings` | 4,168 | 2,240 | -46.3% | improved (corpus read different inputs) |
| `corpus.lost.data_entries` | 44 | 7 | -84.1% | improved (corpus read different inputs) |
| `corpus.lost.paragraphs` | 12 | 9 | -25.0% | improved (corpus read different inputs) |
| `corpus.lost.verbs` | 70 | 56 | -20.0% | improved (corpus read different inputs) |
| `corpus.source.beginning-cobol.not_clean` | 19 files | 7 files | -63.2% | improved (corpus read different inputs) |
| `corpus.source.gnucobol-testsuite.not_clean` | 246 files | 228 files | -7.3% | improved (corpus read different inputs) |
| `corpus.source.nist-cobol85.not_clean` | 17 files | 16 files | -5.9% | improved (corpus read different inputs) |
| `corpus.status.clean` | 1,514 | 2,018 | +33.3% | improved (corpus read different inputs) |
| `corpus.status.mismatch` | 8 | 2 | -75.0% | improved (corpus read different inputs) |
| `coverage.corpus_weighted_pct` | 88.21% | 100% | +13.4% | improved (coverage read different inputs) |
| `coverage.evidence_pct` | 51.52% | 100% | +94.1% | improved (coverage read different inputs) |
| `coverage.generator_reach_pct` | 11.36% | 76.52% | +573.6% | improved (coverage read different inputs) |
| `coverage.generator_unreached` | 117 | 31 | -73.5% | improved (coverage read different inputs) |
| `coverage.thin_used` | 64 | 0 | -100.0% | improved (coverage read different inputs) |
| `coverage.with_evidence` | 68 | 133 | +95.6% | improved (coverage read different inputs) |
| `coverage.without_evidence` | 64 | 0 | -100.0% | improved (coverage read different inputs) |
| `harness.corpus_s` | 30.17 s | 15.28 s | -49.4% | improved (old value rescaled x1.30 for machine speed) |
| `harness.fuzz_s` | 5.00 s | 3.17 s | -36.6% | improved (old value rescaled x1.30 for machine speed) |
| `harness.perf_s` | 419.84 s | 231.87 s | -44.8% | improved (old value rescaled x1.30 for machine speed) |
| `cases.kind.expect` | 38 cases | 104 cases | +173.7% | changed (cases read different inputs) |
| `cases.provenance.hand` | 1 cases | 64 cases | +6300.0% | changed (cases read different inputs) |
| `cases.provenance.oracle` | 12 cases | 13 cases | +8.3% | changed (cases read different inputs) |
| `cases.provenance.spec` | 37 cases | 140 cases | +278.4% | changed (cases read different inputs) |
| `cases.total` | 50 cases | 217 cases | +334.0% | changed (cases read different inputs) |
| `corpus.baseline.improvements` | 0 | 15 |  | changed (corpus read different inputs) |
| `corpus.files` | 1,804 files | 2,412 files | +33.7% | changed (corpus read different inputs) |
| `corpus.lines` | 530,711 lines | 646,624 lines | +21.8% | changed (corpus read different inputs) |
| `coverage.features` | 132 | 133 | +0.8% | changed (coverage read different inputs) |
| `oracle.syntax.both accept` | 238 | 232 | -2.5% | changed (oracle read different inputs) |
| `oracle.syntax.both reject` | 0 | 2 |  | changed (oracle read different inputs) |
| `oracle.syntax.only the compiler rejects` | 46 | 50 | +8.7% | changed (oracle read different inputs) |
| `perf.files` | 1,804 files | 2,412 files | +33.7% | changed (perf read different inputs) |
| `perf.lines` | 530,711 lines | 646,624 lines | +21.8% | changed (perf read different inputs) |
| `perf.mem_files` | 53 files | 50 files | -5.7% | changed (perf read different inputs) |
| `perf.timing_spread_pct` | 5.88% | 6.54% | +11.2% | changed (perf read different inputs) |
| `cases.seconds` | 0.04 s | 47.83 s | +110610.6% | not comparable (cases read different inputs) |
| `corpus.check_cpu_s` | 91.58 s | 59.92 s | -34.6% | not comparable (corpus read different inputs) |
| `corpus.check_wall_s` | 23.23 s | 15.18 s | -34.6% | not comparable (corpus read different inputs) |
| `fuzz.inputs_per_s` | 194.56 inputs/s | 236.85 inputs/s | +21.7% | not comparable (fuzz read different inputs) |
| `fuzz.seconds` | 3.85 s | 3.17 s | -17.9% | not comparable (fuzz read different inputs) |
| `meta.applicable_pct` | 66.61% | 51.26% | -23.0% | not comparable (meta ran with different settings) |
| `meta.causes` | 0 | 0 |  | not comparable (meta ran with different settings) |
| `meta.checks` | 1,800 | 5,400 | +200.0% | not comparable (meta ran with different settings) |
| `meta.checks_per_s` | 153.46 checks/s | 239.83 checks/s | +56.3% | not comparable (meta ran with different settings) |
| `meta.crashes` | 0 | 0 |  | not comparable (meta ran with different settings) |
| `meta.files` | 300 files | 300 files | +0.0% | not comparable (meta ran with different settings) |
| `meta.findings` | 0 | 0 |  | not comparable (meta ran with different settings) |
| `meta.seconds` | 11.73 s | 22.52 s | +92.0% | not comparable (meta ran with different settings) |
| `meta.transform.fixed-to-free.findings` | 0 | 0 |  | not comparable (meta ran with different settings) |
| `meta.transform.insert-comments.findings` | 0 | 0 |  | not comparable (meta ran with different settings) |
| `meta.transform.lowercase.findings` | 0 | 0 |  | not comparable (meta ran with different settings) |
| `meta.transform.sequence-numbers.findings` | 0 | 0 |  | not comparable (meta ran with different settings) |
| `meta.transform.split-lines.findings` | 0 | 0 |  | not comparable (meta ran with different settings) |
| `meta.transform.strip-sequence.findings` | 0 | 0 |  | not comparable (meta ran with different settings) |
| `perf.files_per_s` | 39.33 files/s | 57.06 files/s | +45.1% | not comparable (perf read different inputs) |
| `perf.growth_exponent` | 1.12 | 1.02 | -8.9% | not comparable (perf read different inputs) |
| `perf.import_ms` | 125.89 ms | 13.14 ms | -89.6% | not comparable (perf read different inputs) |
| `perf.lines_per_s` | 11,570 lines/s | 15,298 lines/s | +32.2% | not comparable (perf read different inputs) |
| `perf.max_ms` | 2,883 ms | 725.53 ms | -74.8% | not comparable (perf read different inputs) |
| `perf.ms_per_kloc` | 86.43 ms | 65.37 ms | -24.4% | not comparable (perf read different inputs) |
| `perf.p50_ms` | 2.47 ms | 2.60 ms | +5.5% | not comparable (perf read different inputs) |
| `perf.p90_ms` | 55.24 ms | 45.56 ms | -17.5% | not comparable (perf read different inputs) |
| `perf.p99_ms` | 189.49 ms | 154.77 ms | -18.3% | not comparable (perf read different inputs) |
| `perf.peak_kb_per_kloc_p50` | 2,479 KB | 2,443 KB | -1.5% | not comparable (perf read different inputs) |
| `perf.peak_mb_max` | 1,883 MB | 26.54 MB | -98.6% | not comparable (perf read different inputs) |
| `perf.peak_mb_p50` | 0.27 MB | 0.10 MB | -63.6% | not comparable (perf read different inputs) |
| `perf.total_s` | 45.87 s | 42.27 s | -7.8% | not comparable (perf read different inputs) |
| `cases.command_evidence_pct` |  | 100% |  | new |
| `cases.commands` |  | 54 commands |  | new |
| `cases.commands_uncovered` |  | 0 commands |  | new |
| `cases.kind.command` |  | 101 cases |  | new |
| `corpus.source.bank-of-z.not_clean` |  | 0 files |  | new |
| `corpus.source.che4z-tests.not_clean` |  | 1 files |  | new |
| `corpus.source.cics-cbsa.not_clean` |  | 0 files |  | new |
| `corpus.source.cobol-rekt.not_clean` |  | 3 files |  | new |
| `corpus.source.cobolcraft.not_clean` |  | 113 files |  | new |
| `corpus.source.etalab-taxe-fonciere.not_clean` |  | 0 files |  | new |
| `corpus.source.exercism-cobol.not_clean` |  | 2 files |  | new |
| `corpus.source.ibm-z-zos.not_clean` |  | 0 files |  | new |
| `corpus.source.martinfx-cobol.not_clean` |  | 8 files |  | new |
| `corpus.source.navikt-dsf.not_clean` |  | 4 files |  | new |
| `corpus.source.openjensen.not_clean` |  | 3 files |  | new |
| `corpus.source.stocktrader-cash-account.not_clean` |  | 0 files |  | new |
| `corpus.source.wopo.not_clean` |  | 1 files |  | new |
| `corpus.source.zecs.not_clean` |  | 0 files |  | new |
| `corpus.source.zos-cweb-toolkit.not_clean` |  | 0 files |  | new |
| `corpus.source.zosconnect-apirequester.not_clean` |  | 0 files |  | new |
| `corpus.source.zosconnect-wola-batch.not_clean` |  | 0 files |  | new |
| `meta.transform.comma-separators.findings` |  | 0 |  | new |
| `meta.transform.continue-literals.findings` |  | 0 |  | new |
| `meta.transform.copy-extract.findings` |  | 0 |  | new |
| `meta.transform.copy-replacing.findings` |  | 0 |  | new |
| `meta.transform.data-semicolons.findings` |  | 0 |  | new |
| `meta.transform.drop-optional-words.findings` |  | 0 |  | new |
| `meta.transform.long-words.findings` |  | 0 |  | new |
| `meta.transform.optional-words.findings` |  | 0 |  | new |
| `meta.transform.reindent.findings` |  | 0 |  | new |
| `meta.transform.semicolon-separators.findings` |  | 0 |  | new |
| `meta.transform.short-words.findings` |  | 0 |  | new |
| `meta.transform.split-words.findings` |  | 0 |  | new |
| `corpus.added.sections` | 1 |  |  | gone |
| `corpus.lost.sections` | 0 |  |  | gone |

