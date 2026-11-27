# JCL corpus history

One row per release: how many corpus files are not clean (the
baseline) and how many of those no finding explains. The baseline
should shrink every release, and the last column should stay 0.
Written by `harness history`; do not edit by hand.

| Release | Date | Files | Clean | Baseline | Change | No finding |
|---|---|---:|---:|---:|---:|---:|
| main@ab54264 | 2026-11-15 | 233 | 223 | 10 |  | 0 |

## Files per finding (last releases)

| Finding | main@ab54264 |
|---|---:|
| FIXTURE-1 | 1 |
| INVALID-BY-DESIGN | 8 |
| LENIENT-1 | 1 |
