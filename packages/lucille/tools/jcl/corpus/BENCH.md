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
| main@eb201fb | 2026-11-28 | 92.71% | 24 files | 0 | 146 cases | 92.42% | 0 | 0 | 0 | 80% | 59,651 lines/s | 4.01 ms | 0.75 MB |

## main@eb201fb against main@7c68f14

1 regressed, 1 improved, 128 the same, 4 context changes, 0 not comparable, 0 new, 0 gone.

| Metric | Baseline | Now | Change | Verdict |
|---|---:|---:|---:|---|
| `harness.mutate_s` | 145.42 s | 184.26 s | +26.7% | **regressed** (old value rescaled x0.78 for machine speed) |
| `corpus.check_cpu_s` | 0.51 s | 0.36 s | -29.7% | improved (old value rescaled x0.78 for machine speed) |
| `harness.corpus_s` | 0.19 s | 0.13 s | -33.0% | changed |
| `harness.fuzz_s` | 0.35 s | 0.23 s | -34.6% | changed |
| `perf.mem_files` | 51 files | 52 files | +2.0% | changed |
| `perf.timing_spread_pct` | 8.86% | 7.36% | -16.9% | changed |

