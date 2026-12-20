---
name: lucille-mock-dev
description: Use when making changes to lucille mock's own source (`packages/lucille/src/lucille/mock/`: CLI, DSL parser, splicer, analysis, runtime, report, debug adapter) -- orients into `src/lucille/mock/AGENTS.md` and the `.okf/mock/` knowledge bundle.
---

# lu mock contributor orientation

Contributor orientation, architecture, layering contracts, and load-bearing
gotchas for `lucille.mock` now live in
[`packages/lucille/src/lucille/mock/AGENTS.md`](../../../packages/lucille/src/lucille/mock/AGENTS.md)
(with repository-wide rules in [`AGENTS.md`](../../../AGENTS.md)).

## Workflow

1. Read [`packages/lucille/src/lucille/mock/AGENTS.md`](../../../packages/lucille/src/lucille/mock/AGENTS.md)
   for the pipeline map, `mock-layers` contract, and gotchas.
2. Open [`packages/lucille/.okf/mock/index.md`](../../../packages/lucille/.okf/mock/index.md)
   and load only the specific `.okf/mock/` topic page(s) for the modules you are
   touching (and check `packages/lucille/design/mock/` for feature design docs).
3. After editing `src/lucille/mock/`, update the matching `.okf/mock/` topic
   page(s) (never `.okf/mock/log.md`, which is a closed archive) and run
   `pytest tests/mock/unit -n auto --no-cov`, `lint-imports --no-cache`, and
   `python tools/okf_check.py` from `packages/lucille/`.
