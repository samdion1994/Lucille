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
| main@eb201fb | 2026-11-28 | 83.67% | 394 files | 0 | 217 cases | 100% | 0 | 0 | 0 | 82.39% | 19,549 lines/s | 121.06 ms | 26.54 MB |

## main@eb201fb against main@7c68f14

1 regressed, 1 improved, 153 the same, 1 context changes, 0 not comparable, 0 new, 0 gone.

| Metric | Baseline | Now | Change | Verdict |
|---|---:|---:|---:|---|
| `corpus.baseline.entries` | 405 | 406 | +0.2% | **regressed** |
| `corpus.baseline.regressions` | 1 | 0 | -100.0% | improved |
| `perf.timing_spread_pct` | 6.54% | 5.66% | -13.5% | changed |

