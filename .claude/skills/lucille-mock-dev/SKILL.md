---
name: lucille-mock-dev
description: Use when making changes to lucille mock's own source (`packages/lucille/src/lucille/mock/`: CLI, DSL parser, splicer, analysis, runtime, report, debug adapter) -- orients into the .okf/ knowledge bundle and names the load-bearing invariants that don't show up from reading one file in isolation.
---

# lucille mock contributor orientation

lucille mock's own knowledge lives in `packages/lucille/.okf/mock/`, not in this file. Read
[`.okf/mock/index.md`](../../../packages/lucille/.okf/mock/index.md) before any non-trivial change --
it links to every module's own doc (DSL, analysis, splicer, runtime,
report, CLI, testing, coverage, dashboard, publishing). This file is a
router plus a list of gotchas worth knowing before you start, not a
replacement for those docs. Paths below are relative to `packages/lucille/`.

## Module map (entry -> pipeline)

`src/lucille/mock/cli/main.py` is the single argparse entry point. Every
subcommand defers its heavy imports into its own `_cmd_*` function body --
`lucille mock --version`/`--help` must stay fast and Docker-free. The
pipeline most subcommands share:

```
parse (lucille.cobol) -> analyze (mock_surface: CALL/file-I-O/EXEC SQL·CICS·DLI/ACCEPT)
   -> splice (dsl.parser's parsed .cut + boundary sites -> instrumented COBOL)
   -> runtime (Docker-only GnuCOBOL compile/run)
   -> report (__LUCILLE__ stdout protocol -> console/JUnit/JSON)
```

See `.okf/mock/dsl.md`, `.okf/mock/analysis.md`, `.okf/mock/splicer.md`,
`.okf/mock/runtime.md`, `.okf/mock/report.md`, `.okf/mock/cli.md` for each stage.

## Gotchas worth knowing before you start

Each of these is explained in full in `.okf/mock/cli.md`'s own Gotchas
section (or the module doc named) -- read that before touching the code
it covers; this list exists so you know to look, not as a substitute.

- `build_parser()` must not import anything a `_cmd_*` body needs. See
  `.okf/mock/cli.md`'s Gotchas section, the "Nothing in `build_parser()`..."
  bullet.
- `transform_data_division_exec` is deliberately called twice in
  `_cmd_run`. See `.okf/mock/cli.md`'s Gotchas section, the
  "`transform_data_division_exec` is called twice..." bullet.
- Refusal checks are cumulative within one gate, fail-fast between gates.
  See `.okf/mock/cli.md`'s Gotchas section, the "Refusal checks are
  cumulative..." bullet.
- `annotate_nested_sites` ordering is load-bearing in both `generate` and
  `run`. See `.okf/mock/cli.md`'s Gotchas section, the "`annotate_nested_sites`
  ordering is load-bearing..." bullet, and `.okf/mock/splicer.md`.
- `lucille mock lint` never importing `docker_toolchain` is a structural
  guarantee, tested directly. See `.okf/mock/cli.md`'s "`lucille mock lint`"
  subsection.
- Docker-dependent tests are opt-in, not opt-out: `tests/mock/integration/`
  needs a reachable Docker daemon and is skipped automatically when one
  isn't available; `tests/mock/unit/` never touches Docker. See
  `.okf/mock/testing.md`'s "Docker-availability skip pattern" section.

## Before you start

1. Read `.okf/mock/index.md`, then the specific module doc(s) for what you're
   touching.
2. Check `.okf/mock/testing.md` for how the two test tiers are organized and
   `design/mock/` for the design doc of the feature you're extending (most
   non-trivial features have one, named
   `design/mock/YYYY-MM-DD-<topic>-design.md`).
3. After the change, update the matching `.okf/mock/` concept file(s) (refresh
   body + `timestamp`). `.okf/mock/log.md` is a closed archive: add no entry.
