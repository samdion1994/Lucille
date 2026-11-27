# lucille mock options reference

This is a complete, practical reference for every option lucille mock exposes:
every CLI subcommand and flag, and every directive in the `.cut` test-file
DSL (which is, in effect, the other half of lucille mock's "options" — it's how
you configure what a test case mocks and asserts).

For internals (how each flag is implemented) see the [OKF bundle](../../.okf/mock/index.md),
in particular [`.okf/mock/cli.md`](../../.okf/mock/cli.md) and [`.okf/mock/dsl.md`](../../.okf/mock/dsl.md).
This document only covers *usage*.

## Contents

- [How lucille mock is invoked](#how-lucille-mock-is-invoked)
- [CLI subcommands](#cli-subcommands)
  - [`setup`](#lucille-mock-setup)
  - [`generate`](#lucille-mock-generate)
  - [`fixtures`](#lucille-mock-fixtures)
  - [`run`](#lucille-mock-run)
  - [`debug`](#lucille-mock-debug)
  - [`lint`](#lucille-mock-lint)
  - [`mutate`](#lucille-mock-mutate)
  - [`collect`](#lucille-mock-collect)
  - [`dashboard`](#lucille-mock-dashboard)
  - [`export`](#lucille-mock-export)
  - [`report`](#lucille-mock-report)
  - [`journal`](#lucille-mock-journal)
  - [`skills install`](#lucille-mock-skills-install)
  - [`skills plugin`](#lucille-mock-skills-plugin)
  - [`skills mode`](#lucille-mock-skills-mode)
- [The `.cut` file: directives and options](#the-cut-file-directives-and-options)
- [Environment variables](#environment-variables)
- [Options quick-reference table](#options-quick-reference-table)

## How lucille mock is invoked

```bash
lucille mock <subcommand> [options]
lucille mock --version
```

There are twelve subcommands: `setup`, `generate`, `fixtures`, `run`,
`debug`, `lint`, `mutate`, `collect`, `dashboard`, `export`, `analyze`,
`skills`.
Running `lucille mock` with no subcommand prints help and exits with status 1.

A repeatable flag (noted below as "repeatable") can be passed more than
once: `--copybook-path a/ --copybook-path b/` searches both directories.

Every subcommand that takes `--copybook-path` also takes
`--extra-copybook-path DIR` (repeatable). `--copybook-path` *replaces* the
config file's `copybook_path` list; `--extra-copybook-path` is searched
*after* that list (or after the `--copybook-path` list when both are
given), so a tool can add directories without dropping the project's own.
The VS Code extension passes directories it found itself (zapp.yml,
`cobolAnalyzer.copybookPaths`) this way.

`lucille mock run` and `lucille mock setup` are the only subcommands that need a
running Docker daemon — COBOL is compiled and executed inside a GnuCOBOL
container. Every other subcommand is pure parse-and-analyze and needs
nothing beyond Python.

## Project config file

Rather than repeat the same flags on every invocation, state them once in
`lucille.toml` at the project root, the one config file every lucille command
reads (or under `[tool.lucille]` in `pyproject.toml`). Its `[cobol.project]`
table holds what every command shares; its `[mock]` table holds this CLI's
own keys, and overrides `[cobol.project]` key by key.

```toml
[cobol.project]
copybook_path = ["copybooks", "shared/copybooks"]
seed = 42

[mock]
test_root = "tests"
ai_mode = "guided"
```

| Key | Type | Effect |
|-----|------|--------|
| `copybook_path` | string or list | Default for `--copybook-path` |
| `seed` | integer | Default for `--seed` |
| `test_root` | string | Where `run`/`lint` with no arguments look for `.cut` files |
| `ai_mode` | `hands-on` \| `guided` \| `hands-off` | How much the packaged AI skill checks in |

The file is found by walking from the current directory up through its
parents; the nearest one wins. Paths resolve against the file that declared
them, not against your current directory, so a run from a subdirectory finds
the same copybooks and the same suites as one from the project root. The old
`mockymock.toml`, `[tool.mockymock]` and `cobol.yml` are no longer read:
`lucille config migrate` moves them into `lucille.toml`.

Precedence is always **explicit CLI flag > config file > built-in default**.
An unrecognized key is an error naming the file — including `timeout`, which
is deliberately not config-overridable. `lucille mock doctor` reports every file
that contributed, in the order they apply.

Reading a `lucille.toml` needs lucille cobol >= 1.10, which owns the schema and
the YAML reader; on an older one, a project that has such a file is told
exactly that. Full schema reference: `docs/project-config.md` in the
lucille cobol repo.

## CLI subcommands

### `lucille mock setup`

```bash
lucille mock setup
```

No options. Builds the GnuCOBOL Docker image (if needed) and starts the
`lucille-cobc` container, then prints the compiler version as
confirmation. Optional in normal use — `lucille mock run` does this
automatically on first use — but useful as a fast up-front check or a CI
warm-up step so the first real `run` isn't the one paying for the image
build.

### `lucille mock generate`

```bash
lucille mock generate <program.cbl> [options]
```

Scaffolds a starter `.cut` file from a COBOL program by statically
analyzing which boundaries (`CALL`, file I/O, `EXEC SQL`/`CICS`/`DLI`,
`ACCEPT`) each paragraph touches. Never touches Docker.

| Option | Default | Description |
|---|---|---|
| `program` (positional) | required | The `.cbl` source file to scaffold from. |
| `-o`, `--output PATH` | `<program>.cut` | Where to write the generated `.cut` file. |
| `--copybook-path DIR` (repeatable) | none | A directory to search for `COPY`-referenced copybooks. Pass one per directory. |
| `--with-data` | on (default mode) | Data-driven mode: one `TESTCASE` per scenario, with real generated mock data, using lucille cobol's fixture generator. This is the default; passing it explicitly makes a generator failure fatal instead of falling back to `--per-paragraph`. |
| `--per-paragraph` | off | One `TESTCASE` per paragraph that touches a boundary, with placeholder mock bodies you fill in by hand. Useful for isolating a leaf paragraph. Not valid with `--with-data` or `--fixtures`. |
| `--fixtures PATH` | none | Use an already-generated fixture bundle JSON file (e.g. from `lucille mock fixtures > bundle.json`) instead of generating one on the fly. Implies `--with-data`. Mutually exclusive with `--rows` (that bundle's row count is already fixed). |
| `--seed N` | random | Integer seed for reproducible generated data. Same program + same seed + same `--scenarios` = byte-identical output. Only meaningful with `--with-data` (ignored, and unnecessary, with `--fixtures`, since the bundle's data is already generated). |
| `--scenarios {happy,branches,all}` | `happy` | Which scenario set to generate. `happy` produces exactly one "everything succeeds" scenario. `branches` adds one scenario per reachable, satisfiable IF/EVALUATE/SEARCH branch arm. `all` additionally adds fixed families (empty input, error status, boundary values). Only meaningful with `--with-data`. |
| `--rows N` | generator default | How many data rows to generate per data table (e.g. how many `READ` records a sequential-read loop gets). Must be `>= 0`; `--rows 0` is honored (useful for forcing an immediate-EOF scenario). Mutually exclusive with `--fixtures`. |
| `--placeholder CATEGORY:KEY` (repeatable) | none | Downgrade one specific boundary's generated mock body back to an ordinary placeholder instead of bundle-seeded data — e.g. `--placeholder READ:INV-FILE`. The category is case-insensitive on input (upper-cased internally); the key must match the fixture's own key exactly. A pair that matches nothing prints a warning but does not fail the command. Only meaningful with `--with-data`/`--fixtures`. |
| `--real SUBPROGRAM.cbl` (repeatable) | none | Scaffold a load-module suite: the subprogram runs for real (`USE REAL CALL`) instead of being mocked. Its `MOCK CALL` blocks become one `USE REAL CALL ... FROM` line in `BEFORE-EACH`, and every boundary of the subprogram gets a placeholder `MOCK` there. See `examples/mock/paymod/`. |
| `--json` | off | Print one JSON document on stdout instead of text, with the `cutFile` written and its `testCases` count (see "JSON output" under `lint`). |

Examples:

```bash
# Default: one TESTCASE per scenario, generated data
lucille mock generate ORDRPROC.cbl

# One TESTCASE per paragraph, placeholder bodies to fill in
lucille mock generate ORDRPROC.cbl --per-paragraph

# Custom output path, with copybooks resolved from two directories
lucille mock generate ORDRPROC.cbl -o tests/ORDRPROC.cut \
    --copybook-path copybooks/ --copybook-path shared-copybooks/

# Data-driven: one TESTCASE per branch, real generated data, reproducible seed
lucille mock generate ORDRPROC.cbl --with-data --seed 7 --scenarios branches

# Data-driven with an explicit row count, downgrading one boundary to a plain placeholder
lucille mock generate ORDRPROC.cbl --with-data --rows 5 \
    --placeholder READ:ORDER-FILE

# Reuse a fixture bundle generated earlier (keeps its row counts and seed)
lucille mock fixtures ORDRPROC.cbl --seed 7 --scenarios all > bundle.json
lucille mock generate ORDRPROC.cbl --fixtures bundle.json
```

After scaffolding, `generate` also prints a list of any boundaries it
could **not** mock (e.g. an unidentifiable dynamic `CALL`) — this doesn't
block the scaffold, but `run` will refuse a test case that reaches one of
those sites until you resolve it by hand.

### `lucille mock fixtures`

```bash
lucille mock fixtures <program.cbl> [options]
```

Prints a lucille cobol fixture bundle (generated mock data, scenarios,
expectations) as JSON on stdout — the same generation `generate --with-data`
uses internally, exposed standalone for editor integrations or for piping
into `generate --fixtures`. **stdout is always exactly the JSON document**;
every diagnostic (including a "file not found" error) goes to stderr, so
`lucille mock fixtures ... | jq .` is always safe on success.

| Option | Default | Description |
|---|---|---|
| `program` (positional) | required | The `.cbl` source file. |
| `--scenarios {happy,branches,all}` | `happy` | Same meaning as `generate --scenarios`. |
| `--seed N` | random | Same meaning as `generate --seed`. |
| `--rows N` | generator default | Same meaning as `generate --rows`. |
| `--copybook-path DIR` (repeatable) | none | Same meaning as `generate --copybook-path`. |

Example:

```bash
lucille mock fixtures ORDRPROC.cbl --seed 7 --scenarios all --rows 10 > bundle.json
```

### `lucille mock run`

```bash
lucille mock run <program.cbl> --cut <program.cut> [options]
```

The full pipeline and the command you'll use most: parse the program,
statically check the `.cut` file for problems, splice in the mocks,
compile with real GnuCOBOL inside Docker, execute, and report pass/fail.
This is the only subcommand other than `setup` that requires Docker.

| Option | Default | Description |
|---|---|---|
| `program` (positional) | required | The `.cbl` source file. |
| `--cut PATH` | required | The `.cut` test file to run against `program`. |
| `--junit-xml PATH` | none | Write a JUnit XML report there — for CI systems that consume that format. |
| `--json-report PATH` | none | Write a machine-readable run report: per-case status (`passed`/`failed`/`crashed`/`not_run`), `.cut` line numbers, expected vs. actual values, and tags. |
| `--json` | off | Print one JSON document on stdout instead of text, with each suite's `--json-report` document under `reports` (see "JSON output" under `lint`). |
| `--case NAME` (repeatable) | all cases | Run only the named `TESTCASE`(s). Combines with `--tag` as a union (a case matching either selector runs). An unknown name is reported as a static problem before anything compiles. |
| `--tag TAG` (repeatable) | all cases | Run only `TESTCASE`s carrying this tag (see [`TAGS`](#the-cut-file-directives-and-options) below). Combines with `--case` as a union. |
| `--copybook-path DIR` (repeatable) | none | Same meaning as `generate --copybook-path`. |
| `--keep-sandbox` | off | Don't delete the temporary sandbox directory after the run; its path is printed so you can inspect the instrumented source and binary. |
| `--verbose` | off | On a compile failure, print the path to the instrumented source (and keep the sandbox around so that path is still valid when you go look). |
| `--coverage` | off | Compile with GnuCOBOL's `--coverage` flag and report per-line coverage (via `gcov`). The headline percentage is your **original** `.cbl`'s own coverage, and the uncovered lines are listed by their original line numbers; the instrumented sandbox copy's higher number (it counts lucille mock's injected dispatch/driver lines) is printed below it, labelled. |
| `--coverage-out PATH` | none | Write the full coverage report (percentage plus every uncovered line) to a file. Implies `--coverage`. |
| `--coverage-json PATH` | none | Write a machine-readable coverage report to a file, mapped onto the original `.cbl`'s line numbers. Carries both `original` and `instrumented` percentages. Implies `--coverage`. |
| `--coverage-fail-under PERCENT` | none | Exit 1 if the **original** program's line coverage falls below this percentage — the `run` counterpart of `mutate --fail-under`, so coverage can be CI-gated the same way. A failed `gcov` pass fails the gate rather than silently passing it. Implies `--coverage`. |
| `--trace` | off | Replay one test case's execution: the statement path it actually took through the program, plus the mock timeline, in order. **Requires exactly one `--case` and no `--tag`** — a suite compiles and runs as a single binary, so a trace can only be attributed to one selected case. |
| `--trace-json PATH` | none | Write a machine-readable execution trace to a file. Implies `--trace` (and the same one-case requirement). |
| `--boundary-coverage PATH` | none | Write which of the program's boundaries (every CALL, file I/O statement, EXEC SQL/CICS/DLI, ACCEPT, SORT/MERGE, Report Writer verb) the suite reached, and which of those a `VERIFY` (count or order) pins, to a JSON file. Prints a summary that lists the boundaries no case reached, and those reached but never `VERIFY`ed. Unmockable boundary statements are counted apart. |
| `--boundary-coverage-fail-under PERCENT` | none | Exit 1 when fewer than PERCENT of the program's boundaries were reached. Prints the summary even without `--boundary-coverage`. |
| `--record-expectations` | off | Golden/characterization mode. For every `*> STUB EXPECT <name>` comment in the `.cut` file (see below), capture the value the program actually produced at runtime and rewrite that line into a real `EXPECT <name> TO BE <value>` line, in place. Never overwrites a hand-written `EXPECT`. Best-effort: prints a `recorded N, skipped M` summary and never changes the run's exit code. |
| `--record-baseline FILE` | none | Behaviour baseline. Record what every case sends out of the program to FILE (JSON): each mocked boundary it reaches, in order, with the bytes of every value passed to it (CALL arguments, records written, SQL host variables, CICS FROM/COMMAREA), plus the program's own DISPLAY output and the RETURN-CODE the case ended with. USE REAL CALLs are not recorded: they stay inside the load module. See [the design](2026-11-01-baseline-design.md). |
| `--baseline FILE` | none | Run the suite the same way and compare each case (matched by name) with the baseline: `SAME`, `DIFFERS` (with the first difference), `NEW` or `NOT RUN`. Exits 1 when any case differs, even if every `EXPECT` passed. Says which input files (`.cut`, program, real programs) changed since the baseline. |
| `--baseline-json FILE` | none | Write the `--baseline` comparison as JSON. |

Examples:

```bash
# Basic run
lucille mock run ORDRPROC.cbl --cut ORDRPROC.cut

# CI-friendly: JUnit output, only the "happy path" and "error handling" tags
lucille mock run ORDRPROC.cbl --cut ORDRPROC.cut \
    --junit-xml results.xml --tag happy-path --tag error-handling

# One named case with a full execution trace
lucille mock run ORDRPROC.cbl --cut ORDRPROC.cut \
    --case "rejects negative quantity" --trace --trace-json trace.json

# Line coverage, machine-readable, mapped back to ORDRPROC.cbl's own lines
lucille mock run ORDRPROC.cbl --cut ORDRPROC.cut --coverage-json coverage.json

# Gate CI on coverage, the same way --fail-under gates the mutation score
lucille mock run ORDRPROC.cbl --cut ORDRPROC.cut --coverage-fail-under 80

# Debug a compile failure without deleting the evidence
lucille mock run ORDRPROC.cbl --cut ORDRPROC.cut --verbose --keep-sandbox

# Fill in every "*> STUB EXPECT" placeholder with real captured values
lucille mock run ORDRPROC.cbl --cut ORDRPROC.cut --record-expectations

# Record a behaviour baseline, then check a changed program against it
lucille mock run ORDRPROC.cbl --cut ORDRPROC.cut --record-baseline baseline/ORDRPROC.json
lucille mock run ORDRPROC.cbl --cut ORDRPROC.cut --baseline baseline/ORDRPROC.json
```

`run` exits 0 only if every selected test case passed *and* the compiled
binary itself exited 0 — a crash after the summary line still fails the
run.

A run of the whole suite (no `--case`/`--tag`) also saves its result, and
its coverage when measured, as `.lucille/<cut stem>.run.json` /
`.coverage.json` next to the `.cut`, so `lucille mock report --execute` can
reuse them instead of running everything again.

### `lucille mock debug`

```bash
lucille mock debug <program.cbl> --cut <program.cut> --case <name> --dap-stdio [options]
```

Starts an interactive [Debug Adapter Protocol](https://microsoft.github.io/debug-adapter-protocol/)
(DAP) session for one test case — breakpoints, stepping, and read-only
variable inspection against your *original* `.cbl` source. This is meant
to be launched by an editor (the lucille mock VS Code extension does this
automatically), not typed by hand in a terminal — there is no useful
plain-terminal mode.

| Option | Default | Description |
|---|---|---|
| `program` (positional) | required | The `.cbl` source file. |
| `--cut PATH` | required | The `.cut` test file. |
| `--case NAME` | required, exactly one | The single test case to debug. A suite runs as one binary/one execution stream, so exactly one case must be selected. |
| `--copybook-path DIR` (repeatable) | none | Same meaning as `generate --copybook-path`. |
| `--dap-stdio` | required | Run the DAP adapter over stdio. This flag is effectively mandatory — the command refuses (and points you at the VS Code extension) if it's missing. |

Example (as an editor would invoke it):

```bash
lucille mock debug ORDRPROC.cbl --cut ORDRPROC.cut --case "rejects negative quantity" --dap-stdio
```

### `lucille mock lint`

```bash
lucille mock lint <program.cbl> --cut <program.cut> [options]
```

Runs every static check `run` would run — before compiling anything —
with zero Docker dependency. Good for pre-commit hooks and CI lanes that
don't have (or don't want to pay for) a Docker daemon.

| Option | Default | Description |
|---|---|---|
| `program` (positional) | required | The `.cbl` source file. |
| `--cut PATH` | required | The `.cut` test file. |
| `--copybook-path DIR` (repeatable) | none | Same meaning as `generate --copybook-path`. |
| `--case NAME` (repeatable) | all cases | Check only this TESTCASE: another case's per-case refusals (UNMOCKED_*, ...) no longer fail the lint. File-wide problems are still reported. Across several suites, a suite without the case is skipped. |
| `--tag TAG` (repeatable) | none | Check only TESTCASEs carrying this tag (union with `--case`). |
| `--json` | off | Print one JSON document on stdout instead of text (see "JSON output" below). |

Prints `lucille mock lint: no problems found.` and exits 0 if the `.cut` file
is clean, or one `lucille mock lint: <problem>` line per problem plus a count,
exiting 1.

```bash
lucille mock lint ORDRPROC.cbl --cut ORDRPROC.cut
```

### JSON output (`lint`, `generate`, `run --json`)

With `--json`, `lint`, `generate` and `run` print exactly one JSON
document on stdout, on success and on failure, and nothing else: the text
they would have printed goes into `messages`. Read it instead of the text
when a program (or an assistant) drives mockymock.

```json
{
  "version": 1,
  "command": "lint",
  "ok": false,
  "exitCode": 1,
  "problems": [
    {
      "code": "UNMOCKED_CALL",
      "message": "CALL boundary at line 13 (paragraph 'PROCESS-ORDER', keys DISCRATE) is reachable ...",
      "detail": [],
      "fix": {"target": "this TESTCASE", "text": "    MOCK CALL \"DISCRATE\"\n        MOVE 0 TO RETURN-CODE\n    END-MOCK"},
      "cutFile": "ORDRPROC.cut"
    }
  ],
  "messages": ["lucille mock lint: refused (UNMOCKED_CALL): ...", "..."],
  "suites": [{"programFile": "ORDRPROC.cbl", "cutFile": "ORDRPROC.cut", "problems": ["..."], "warnings": [], "notes": []}]
}
```

- `problems[].code` is the refusal code, or `null` for any other error (a
  missing file, no toolchain, an output that already exists). A failed
  exit always has at least one problem, except a `run` whose test cases
  failed: those are in `reports`, not `problems`.
- `problems[].fix` is the ready-to-paste `.cut` text for an `UNMOCKED_*`
  refusal and where it goes, else `null`; `detail` holds the indented lines
  under a problem (parse errors).
- `lint` adds `suites`, one per suite checked; `generate` adds `cutFile`
  and `testCases` (`dataFiles` with `--real-files`, `cutFile` /
  `filledCases` / `addedBlocks` with `--fill`); `run` adds `reports`, the
  unchanged `--json-report` document of each suite run. `run --json
  --json-report PATH` still writes PATH too.
- `analyze` already prints lucille cobol's JSON; `collect`, `suites`,
  `doctor` and `mutate --json-report` keep their own shapes.

### `lucille mock mutate`

```bash
lucille mock mutate <program.cbl> --cut <program.cut> [options]
```

Mutation testing: measures how good your `.cut` suite actually is by
patching small changes into the program (flipping a comparison operator,
changing a constant, etc.) and checking whether your test suite notices
(a "killed" mutant) or doesn't ("survived" — a gap in your assertions).

| Option | Default | Description |
|---|---|---|
| `program` (positional) | required | The `.cbl` source file. |
| `--cut PATH` | required | The `.cut` test file. |
| `--copybook-path DIR` (repeatable) | none | Same meaning as `generate --copybook-path`. |
| `--list` | off | Only list the mutants that would be generated, and exit. Pure static analysis, no Docker needed. |
| `--timeout SECONDS` | `15` | Per-mutant execution timeout. A mutant run that exceeds this counts as killed (an infinite loop is itself a detectable difference). |
| `--jobs N` / `-j N` | `1` | Build and run N mutants in parallel, each in its own sandbox and worker process. The ceiling that matters is not the core count but the shared `lucille-cobc` container's 1 GiB memory limit, which every concurrent `cobc` draws from at once -- raise it gradually and watch for compile failures on a large program. |
| `--no-coverage-gate` | gate on | Build and run every mutant, including ones on lines the baseline proved the suite never executes. By default those are reported as survivors straight from the baseline's own gcov coverage -- the same verdict, without the compile. |
| `--json-report PATH` | none | Write the full machine-readable mutation report (every mutant, its outcome, and a diff for survivors). |
| `--fail-under PERCENT` | none | Exit 1 if the mutation score falls below this percentage — useful as a CI quality gate. |

Examples:

```bash
# See what would be mutated, no Docker required
lucille mock mutate ORDRPROC.cbl --cut ORDRPROC.cut --list

# Full run with a CI quality gate at 80%
lucille mock mutate ORDRPROC.cbl --cut ORDRPROC.cut \
    --fail-under 80 --json-report mutation-report.json --timeout 30
```

Both cost levers are about doing less work, not less checking: the
coverage gate reports the same verdict a build would have (a mutant on a
line the suite never runs is a survivor either way) and `--jobs` runs the
identical per-mutant pipeline, just several at a time. Results, the live
progress stream and the report are in mutant order regardless of `--jobs`.

Mock bodies and terminator statements are never mutated — mutating them
would test the mocking harness itself, not your program.

Mutants that provably cannot change the program are reported as
`equivalent`, with the reason, never built and never scored: deleting a
MOVE / `SET <88> TO TRUE` whose fields the very next statement overwrites
in full with a literal or another `SET <88> TO TRUE` (a dead store), and
swapping `ADD n TO f` / `SUBTRACT n FROM f` on an unsigned zoned or packed field the
statement right before sets to zero (0 + n and 0 - n store the same
magnitude). Only adjacent, single-line statements with plain operands
qualify, so a real gap is never hidden.

A mutant the Docker toolchain failed under (the container stopped, the
daemon went away) is restarted and retried once, then reported as
`error`: never scored, listed separately, and `mutate` exits 1 because the
score covers fewer mutants than were generated. A complete run also saves
its result as `.lucille/<cut stem>.mutation.json` for
`lucille mock report --mutate` to reuse.

### `lucille mock collect`

```bash
lucille mock collect --cut <program.cut> [options]
```

Lists a suite's test cases with their `.cut` line numbers and tags. Parses
only the `.cut` file — no `.cbl`, no Docker. Built for editor test
discovery and quick suite inspection.

| Option | Default | Description |
|---|---|---|
| `--cut PATH` | required | The `.cut` test file. |
| `--json` | off | Emit machine-readable JSON (`{"version": 1, "cutFile": ..., "suite": {...}, "cases": [...]}`) instead of a human-readable listing. |

```bash
lucille mock collect --cut ORDRPROC.cut
lucille mock collect --cut ORDRPROC.cut --json
```

### `lucille mock dashboard`

```bash
lucille mock dashboard [options]
```

Serves a local, read-only status page (loopback-only — always
`127.0.0.1`, not configurable) showing whether Docker and the GnuCOBOL
toolchain are up. It never builds or starts anything itself; it only
reports status. Runs until you press Ctrl-C.

Two more panels sit below the toolchain status:

- **Test results** lists every `lucille mock report` page (`*.report.html`)
  under the reports directory, newest first, and shows the selected one
  inline (or in its own tab).
- **Plugin · cobol-testing** verifies the cobol-testing skills
  (`lucille mock`, `cobol-analysis`, `cobol-test`) for Claude Code
  (`~/.claude/skills/`) and GitHub Copilot (`~/.copilot/skills/`): each
  is `ok` only when every file is byte-identical to this lucille mock's copy.
  Each assistant's **Install** button does what
  `lucille mock skills install --target claude|copilot` does;
  an installed copy that differs is replaced only after you confirm.
  This button is the only thing the dashboard ever writes.

| Option | Default | Description |
|---|---|---|
| `--port N` | `8765` | TCP port to serve on. Pass `0` to let the OS pick a free port. |
| `--no-browser` | off | Don't automatically open a browser window on start. |
| `--reports-dir DIR` | current directory | Where to look for `*.report.html` test reports (hidden, `node_modules`, build folders skipped; six levels deep). |

```bash
lucille mock dashboard
lucille mock dashboard --port 0 --no-browser
```

### `lucille mock export`

```bash
lucille mock export <program.cbl> --cut <program.cut> [options]
```

Writes the instrumented (mocked) source to a file, adjusted for
compilation on a real fixed-format (z/OS) COBOL compiler instead of
GnuCOBOL — useful for validating that the computational core of your
program compiles cleanly on the target mainframe compiler. It does not
compile or run anything itself, and needs no Docker. The output includes a
disclaimer header noting this is a mock-only build (every boundary is
either mocked or fails loudly; no real I/O executes).

| Option | Default | Description |
|---|---|---|
| `program` (positional) | required | The `.cbl` source file. |
| `--cut PATH` | required | The `.cut` test file (defines which boundaries get mocked into the export). |
| `-o`, `--output PATH` | `<program-stem>.mainframe.cbl` | Where to write the exported source. |
| `--copybook-path DIR` (repeatable) | none | Same meaning as `generate --copybook-path`. |
| `--case NAME` (repeatable) | all cases | Include only the named `TESTCASE`(s)' mocks in the export. Unions with `--tag`. |
| `--tag TAG` (repeatable) | all cases | Include only tagged `TESTCASE`s' mocks. Unions with `--case`. |

```bash
lucille mock export ORDRPROC.cbl --cut ORDRPROC.cut -o ORDRPROC.mainframe.cbl
```

A line past column 72 is fitted automatically where it can be: a long generated
`DISPLAY` splits into `WITH NO ADVANCING` fragments, and a long quoted literal
(a `MOVE` restoring a wide `VALUE` clause, a `.cut` MOCK body's own statement)
splits across fixed-format continuation lines with its content unchanged. Only a
line neither rewrite can fit -- one with no literal to split, two literals, or
non-literal text that alone overflows -- makes `export` refuse rather than write
an invalid fixed-format file.

### `lucille cobol analyze`

```bash
lucille cobol analyze [cobol-parser-args...]
```

A pass-through to the underlying [cobol-parser](https://github.com/Landparty/lucille)
CLI's own analysis subcommands (`dead-code`, `program-flow`, `io-sequence`,
`move-type-check`, `linkage-check`, `language-env`, `ims-dli`, `analyze`
itself). Everything after `lucille cobol analyze` is forwarded verbatim.

```bash
lucille cobol analyze dead-code ORDRPROC.cbl --compact
lucille cobol analyze program-flow ORDRPROC.cbl
```

Those flags belong to lucille cobol, not lucille mock — see lucille cobol's own
CLI documentation for the full list.

### `lucille mock report`

```bash
lucille mock report [PROGRAM.cbl] [--cut PROGRAM.cut] [-o PATH]
    [--json-report PATH] [--execute] [--mutate] [--rerun]
    [--run-json PATH] [--coverage-json PATH] [--mutation-json PATH]
    [--journal PATH] [--scenarios happy|branches|all|none] [--seed N]
    [--timeout S] [--mutation-threshold PCT] [--copybook-path DIR ...]
```

One self-contained HTML page (plus the same data as JSON) for a program and
its suite: eleven steps (environment, understand, rules, inventory, lint,
scenarios, run, coverage, mutation, dialect, verdict), a verification
level per test case (L0 static, L1 executed, L2 strong, L3
dialect-checked), assertion labels (INTENT / CHARACTERIZATION /
unlabelled), and findings ranked by severity.

| Option | Default | Description |
|---|---|---|
| `-o`, `--output` | `.lucille/<cut stem>.report.html` next to the `.cut` | HTML path (one report per suite). |
| `--json-report` | next to the HTML (`.lucille/<cut stem>.report.json`) | Where the report is also written as JSON; it always is. The old spelling `--json PATH` still works for one release, with a deprecation warning. |
| `--execute` | off | Run the suite with coverage now (Docker) -- unless `run` already saved a result for this exact program, suite and copybooks, which is reused. |
| `--mutate` | off | Run mutation testing now (Docker, slower) -- unless `mutate` already saved a complete result for this exact program, suite and copybooks, which is reused. |
| `--rerun` | off | With `--execute`/`--mutate`, run again even when a saved result could be reused. |
| `--run-json` / `--coverage-json` / `--mutation-json` | none | Reuse results an earlier `run --json-report` / `run --coverage-json` / `mutate --json-report` wrote, instead of re-running. |
| `--journal` | `.lucille/<cut stem>.journal.jsonl` if present | The assistant's step journal (see `lucille mock journal`). |
| `--scenarios` | `branches` | How to measure reachable branch arms; `none` skips the fixture step. |
| `--seed` | none | Seed for that fixture generation. |
| `--timeout` | `run`'s own | Per-run timeout passed to `run`. |
| `--mutation-threshold` | `80` | Mutation score (percent) a suite needs for its cases to reach L2. |
| `--copybook-path` | config / defaults | As everywhere else. |

Exits 1 when a test failed or the suite is refused by the static gate,
else 0. Without `--execute`/`--run-json`, nothing is claimed beyond L0.

### `lucille mock journal`

```bash
lucille mock journal (--cut PROGRAM.cut | --file PATH) --step NAME --summary TEXT
    [--status ok|warn|fail|skipped|info] [--command TEXT] [--decision TEXT]
lucille mock journal (--cut PROGRAM.cut | --file PATH) --from FILE|-
```

Appends one JSON line to the suite's journal
(`.lucille/<cut stem>.journal.jsonl` next to the `.cut`, or `--file`;
a journal still at its old place, `<cut stem>.journal.jsonl` next to the
`.cut`, keeps being used), which `lucille mock report` shows as a timeline:
what the assistant did at each step and why. `--from` appends several
entries in one invocation, from a file or stdin (`-`): a JSON array of
objects, or one object per line, each with `step` and `summary` and
optionally `status`, `command` and `decision`. Every entry is checked
before any is written.

### `lucille mock clean`

```bash
lucille mock clean [PROGRAM.cbl | PROGRAM.cut | DIR] [--all] [--dry-run]
```

Removes what lucille mock wrote for a suite (a `.cut`), for every suite of a
program, or for everything under a directory (default: the current one):
the `.lucille/` folders' reports and saved results, plus report files
the older layout left next to programs, and the temporary copies lucille mock
made of copybooks whose file names do not match their member names (see
`copybook_aliases`) when they come from that folder or from the configured
`copybook_path`. Journals are the assistant's own record and are kept
unless `--all`. `--dry-run` lists without removing.

### `lucille mock runner`

```bash
LEGACYLENS_URL=http://backend:9999 RUNNER_TOKEN=... lucille mock runner [--once]
    [--name NAME] [--token-env VAR] [--poll-interval S] [--suite-timeout S]
    [--work-dir DIR] [--keep]
```

The worker of the LegacyLens change-impact oracle
([design](2026-11-01-runner-design.md)). It claims a baseline or compare
job from the backend's runner API (`/api/v1/runner`, header
`X-Runner-Token` from `$RUNNER_TOKEN` or `--token-env`), unpacks the job's
pack, runs every suite listed in its `oracle.json` (scaffolding the `.cut`
with `lucille mock generate` when the pack has none), and posts the baselines
or comparisons back. `--once` stops when the queue is empty; otherwise it
asks again every `--poll-interval` seconds (default 10). Each `generate`
and `run` is a child process limited to `--suite-timeout` seconds (default
900). An unreachable backend is retried; a refused token (401) or a
backend with the runner API off (503) stops it with exit 1. The container
image is `docker/mock/runner/Dockerfile` (GnuCOBOL 3.2, native toolchain).

### `lucille mock skills install`

```bash
lucille mock skills install [--project] [--force] [--skill NAME ...] [--target claude|copilot|all]
```

Installs the packaged agent skills so a Claude Code or GitHub Copilot
session can use them: `lucille mock` (scaffold, edit and run `.cut` files), `cobol-test`
(the whole job from understanding a program to the HTML report) and
`cobol-analysis` (which lucille cobol subcommand answers which question) and
`lucille-mock-setup` (sets a repository and VS Code workspace up for lucille mock:
asks for copybook folders, source and test folders and the toolchain, then
writes `lucille.toml` and `.vscode/settings.json`).

| Option | Default | Description |
|---|---|---|
| `--project` | off | Install into the current directory instead of the home directory: `./.claude/skills/<name>`, or `./.github/skills/<name>` for Copilot. |
| `--target` | `claude` | Which assistant: `claude` (`~/.claude/skills/`), `copilot` (GitHub Copilot: `~/.copilot/skills/`, read by the Copilot CLI, cloud agent and VS Code / JetBrains agent mode) or `all`. The skill files are identical; they are standard Agent Skills. |
| `--force` | off | Overwrite existing installs. Without it, any existing target refuses the whole install (nothing is written) so local edits are never silently clobbered. |
| `--skill` | all four | Install only this skill (repeatable): `lucille mock`, `cobol-analysis`, `cobol-test`, `lucille-mock-setup`. |

```bash
lucille mock skills install
lucille mock skills install --project --force
lucille mock skills install --target copilot
```

### `lucille mock skills plugin`

```bash
lucille mock skills plugin [DIRECTORY] [--force]
```

Writes the `cobol-testing` Claude Code plugin as a local marketplace, so
it installs from disk with no clone and no network:

```
<DIRECTORY>/.claude-plugin/marketplace.json      (marketplace "lucille-local")
<DIRECTORY>/cobol-testing/.claude-plugin/plugin.json
<DIRECTORY>/cobol-testing/skills/{lucille mock,cobol-analysis,cobol-test,lucille-mock-setup}/
```

| Option | Default | Description |
|---|---|---|
| `DIRECTORY` | `~/.lucille/mock/claude-plugin` | Where to write it. An empty or missing directory is fine. |
| `--force` | off | Replace an earlier export there (re-run after upgrading lucille mock). A non-empty directory that is not an earlier export is refused even with `--force`. |

Then, in Claude Code:

```
/plugin marketplace add ~/.lucille/mock/claude-plugin
/plugin install cobol-testing@lucille-local
```

or, for one session only, `claude --plugin-dir ~/.lucille/mock/claude-plugin/cobol-testing`.

### `lucille mock skills mode`

```bash
lucille mock skills mode [--set MODE] [--json]
```

Shows (or sets) the **AI assistant mode**: how much the packaged skill
checks in with the developer while it builds a suite. Three modes, from
most to least developer involvement — `hands-on` (propose first, wait for
a yes before each change), `guided` (the default: narrate every step,
stop at the checkpoints), `hands-off` (run the whole workflow, report
once at the end). The mode never changes the floor the assistant always
asks about: editing the `.cbl` under test, overwriting a `.cut` it didn't
write, turning a suspected program bug into a passing assertion, or
acting outside the lucille mock loop.

The mode lives in the project config file as `ai_mode`, so it is per-repo
and survives across sessions. `lucille mock doctor` reports the active mode
too.

| Option | Default | Description |
|---|---|---|
| `--set MODE` | — | Persist `ai_mode = "MODE"` to the project's `lucille.toml`, creating it if there is none. Refuses when the project configures lucille mock through `pyproject.toml`'s `[tool.lucille.mock]` — a `lucille.toml` written beside it would shadow that table wholesale — or through a `lucille.toml`, which lucille mock reads but does not rewrite; prints the lines to add instead. |
| `--json` | off | Print the active mode, its source, and every mode's contract as JSON. |

```bash
lucille mock skills mode
lucille mock skills mode --set hands-off
lucille mock skills mode --json
```

## The `.cut` file: directives and options

The `.cut` file is a small DSL, not YAML/JSON/TOML — it's the other place
you "configure" lucille mock: which boundaries to mock, what data to move in
first, which paragraph to run, and what to assert afterward. Full grammar
in [`.okf/mock/dsl.md`](../../.okf/mock/dsl.md); this section is the practical
cheat-sheet.

### Top-level shape

```
TESTSUITE "<name>"

[ PROVIDER <name>
      HEADER <col>, ...
      ROW <value>, ... ]*

[ BEFORE-ALL
      MOCK ... END-MOCK
  END-BEFORE ]

[ BEFORE-EACH
      MOCK ... END-MOCK
  END-BEFORE ]

TESTCASE "<name>" [ TAGS "<tag>" ... ] [ USING PROVIDER <name> ]
    [ MOCK <category> <key> ... END-MOCK ]*
    [ MOVE <value> TO <target> ]*
    PERFORM <paragraph> [ THRU|THROUGH <paragraph> ]
    [ EXPECT <data-name> TO BE <value> ]*
    [ VERIFY [<category>] <key> WAS CALLED|PERFORMED <expectation> ]*
```

Rules that matter in practice:

- Exactly one `TESTSUITE` per file, at most one `BEFORE-ALL` and one
  `BEFORE-EACH`, exactly one `PERFORM` per `TESTCASE`.
- Every keyword is case-sensitive uppercase, **except** `END-MOCK`/
  `END-BEFORE` (case-insensitive, optional trailing period — `end-mock.`
  is fine).
- Paragraph, section and bare key names are not keywords: as in COBOL, any
  case works (`PERFORM read-one` finds `READ-ONE`). Quoted keys
  (`MOCK CALL "X"`, SQL/CICS/DLI text) are matched exactly as written.
- Lines starting with `*>` are comments outside a `MOCK` body; inside a
  body they pass through as ordinary COBOL comments.

### `TESTSUITE "<name>"`

One per file. The suite's display name.

### `TESTCASE "<name>" [TAGS "<tag>" ...] [USING PROVIDER <name>]`

One test case. Options:

- `TAGS "<tag>" ["<tag>" ...]` — attaches selection tags, used by
  `run --tag` and shown in `collect`'s output. Purely for selection; no
  runtime effect. It may also follow `USING PROVIDER <name>`; give it once.
- `USING PROVIDER <name>` — binds this case as a template that gets
  expanded once per row of the named `PROVIDER` block (see below).

### `MOCK <category> <key> ... END-MOCK`

Declares what happens when the program reaches one boundary. Two key
syntaxes, split by category:

| Category | Key syntax | Example |
|---|---|---|
| `CALL` (static) | quoted literal | `MOCK CALL "DISCRATE"` |
| `CALL` (dynamic, called through a variable) | bare identifier | `MOCK CALL WS-PGM-NAME` |
| `MQ` (sugar for `CALL`) | quoted literal | `MOCK MQ "MQPUT"` |
| `SQL`, `CICS`, `DLI` | quoted literal (prefix of the statement text) | `MOCK SQL "UPDATE INVENTORY"` |
| `OPEN`, `CLOSE`, `READ`, `WRITE`, `REWRITE`, `DELETE`, `START`, `UNLOCK` | bare file/record name | `MOCK OPEN INV-FILE`, `MOCK WRITE RPT-REC` |
| `ACCEPT` | bare data-name | `MOCK ACCEPT WS-CONFIRM` |
| `PARAGRAPH`, `SECTION` | bare paragraph/section name | `MOCK PARAGRAPH CALC-TOTALS` |

The body between `MOCK` and `END-MOCK` is free-form COBOL, spliced in
verbatim when that boundary is reached (typically `MOVE` statements
setting return codes, SQLCODE, or output fields):

```
MOCK CALL "DISCRATE"
    MOVE 0.15 TO WS-DISCOUNT-RATE
END-MOCK
```

`PARAGRAPH`/`SECTION` mocks replace the whole body of that paragraph or
section, letting you isolate a caller from its own collaborators.

#### `ROWS` — multi-row cursor sugar (`SQL` and `READ` only)

For a `SQL` cursor `FETCH` loop or a sequential `READ` loop that should
return a fixed sequence of rows and then signal exhaustion:

```
MOCK SQL "FETCH CUST_CURSOR" ROWS
    ( CUST-NAME = "ALICE", CUST-BAL = 100.00 )
    ( CUST-NAME = "BOB",   CUST-BAL = 250.50 )
END-MOCK
```

```
MOCK READ INV-FILE ROWS
    ( INV-QTY = 5 )
    ( INV-QTY = 12 )
    TERMINAL ( WS-EOF = "Y" )
END-MOCK
```

- Each `( FIELD = value, ... )` group is one row, returned in order on
  successive calls.
- `TERMINAL ( FIELD = value, ... )` (`READ` only, optional, at most one)
  sets the fields for the rows-exhausted branch. If your loop guard is a
  flag set by the program's own `AT END` clause (not the file status), put
  that flag's `MOVE` here too, or the loop will never terminate.
- `SQL`'s exhausted branch is fixed (`SQLCODE = 100`, DB2's "not found"
  code) and needs no `TERMINAL` group.
- `ROWS` is valid on `SQL`, `READ`, `RETURN`, `CALL` (static or dynamic),
  `MQ`, `DLI`, `CICS` and `ACCEPT`; using it elsewhere is a parse error.

##### Rows from a CSV file: `FROM CSV "<file.csv>"`

A `ROWS` block can read its rows from a CSV file instead of, or as well
as, inline `( ... )` rows. The CSV's first row names the fields; every
later row is one call's row. The path is relative to the `.cut` file.

```
MOCK READ CUST-FILE ROWS
    FROM CSV "data/customers.csv"
END-MOCK
```
```
CUST-ID,CUST-NAME,CUST-BAL
1001,SMITH,100.50
1002,"O'BRIEN, JR",-20.25
```

Cells are plain data, not COBOL literals: lucille mock writes each one the
way its field's PICTURE needs it (text is quoted, numbers are not, an
empty cell is `SPACES` or `0`, a level-88 takes `TRUE`/`FALSE`, and
`SPACES`, `ZEROS`, `HIGH-VALUES`, `LOW-VALUES` pass as they are).
Inline rows and `FROM CSV` lines can be mixed in one block, and the rows
keep the order they are written in. `TERMINAL` stays inline.

A cell its field cannot hold is refused (`CSV_ROWS_INVALID`) instead of
being cut by a `MOVE`: text longer than the field, a number with too many
integer or decimal digits, a negative number for an unsigned field. So is
a missing file, a header naming a field the program does not declare, and
a row with more or fewer cells than the header. The message names the
`.cut` line and the CSV line.

A `MOCK READ` can also take a CSV **without** a header, `FROM CSV
"<file.csv>" BY POSITION`: column 1 sets the record's first elementary
field, column 2 the second, and so on through any groups, the way a dump of
the file lays them out. FILLER is not a column. It is refused for a file
with several record layouts, a record holding a table (OCCURS) or a
REDEFINES, and a field whose name the program declares more than once.

```
MOCK READ CUST-FILE ROWS
    FROM CSV "data/customers-dump.csv" BY POSITION
END-MOCK
```
```
1001,SMITH,100.50
1002,"O'BRIEN, JR",-20.25
```

### `USE REAL CALL "<program>" FROM "<path>"`

Runs the real subprogram instead of mocking the CALL. The program is
compiled from `<path>` (relative to the `.cut` file) into the same test
binary, and the suite's `MOCK`s answer its own boundaries too: a
`MOCK SQL` whose text matches an `EXEC SQL` inside the subprogram answers
it there, and its body names the subprogram's data. Allowed in a
`TESTCASE`, `BEFORE-EACH` or `BEFORE-ALL`; a `MOCK CALL` of the same
program in a `TESTCASE` overrides a shared `USE REAL CALL`.

```
BEFORE-EACH
    USE REAL CALL "PAYCALC" FROM "PAYCALC.cbl"
END-BEFORE
TESTCASE "prices one employee"
    MOCK SQL "SELECT HOURLY_RATE"
        MOVE 20.00 TO WS-RATE
    END-MOCK
    PERFORM 0000-MAIN
    VERIFY CALL "PAYCALC" WAS CALLED ONCE
```

- Every boundary of the subprogram must be mocked in every case that
  makes it real, or `run`/`lint` refuse with the `MOCK` to add.
- Its PROGRAM-ID must be the CALL's literal (`REAL_PROGRAM_ID_MISMATCH`).
- Each case starts the subprogram fresh (`CANCEL` between cases).
- `VERIFY CALL` counts the real calls.
- Static `CALL "literal"` only. `debug`, `export` and `mutate` do not
  support these suites yet.

### `MOVE <value> TO <target>`

Sets up working-storage before the test runs, evaluated in file order (a
later `MOVE` to the same target wins, same as COBOL):

```
MOVE 100 TO WS-ORDER-QTY
MOVE "ACTIVE" TO WS-STATUS
```

### `PERFORM <paragraph> [THRU|THROUGH <paragraph>]`

The entry point for the test case — exactly one per `TESTCASE`:

```
PERFORM MAIN-PROCESS
PERFORM VALIDATE-INPUT THRU VALIDATE-INPUT-EXIT
```

### `EXPECT <data-name> TO BE <value>`

An assertion checked after `PERFORM` returns:

```
EXPECT WS-TOTAL-QTY TO BE 10
EXPECT WS-TABLE(1, 2) TO BE "Y"
```

Subscripts (`FIELD(1, 2)` or `FIELD(1:5)` reference modification) are
supported for both the data-name and the `MOVE` target above; qualified
names (`FIELD OF RECORD`) are not.

### `VERIFY [<category>] <key> WAS CALLED|PERFORMED <expectation>`

Asserts how many times a boundary was reached, or (see Ordering below)
the order two boundaries ran in. `CALLED` and `PERFORMED`
are interchangeable. `<expectation>` is one of:

| Expectation | Meaning |
|---|---|
| `ONCE` | Exactly one call. |
| `NEVER` | Zero calls. |
| `AT LEAST ONCE` | One or more calls. |
| `<n> TIMES` | Exactly `n` calls. |

```
VERIFY READ INV-FILE WAS PERFORMED 3 TIMES
VERIFY WRITE RPT-REC WAS PERFORMED NEVER
VERIFY CALL "DISCRATE" WAS CALLED ONCE
```

A bare `VERIFY "X" WAS CALLED ...` with no category keyword defaults to
`CALL` (kept for backward compatibility).

#### Counting a real paragraph: `VERIFY PARAGRAPH|SECTION <name>` without a MOCK

A `VERIFY PARAGRAPH` or `VERIFY SECTION` in a test case that does not mock
it counts how often the real paragraph or section was entered: a PERFORM,
a fall-through or a GO TO. Its body runs as written. Use it to prove a case
took the branch it is about:

```
TESTCASE "a rejected order takes the reject path"
    MOVE "X" TO ORD-STATUS
    PERFORM 2000-VALIDATE
    VERIFY PARAGRAPH 2100-REJECT WAS PERFORMED ONCE
    VERIFY PARAGRAPH 2200-ACCEPT WAS PERFORMED NEVER
```

Every count and ordering form works (`ONCE`, `NEVER`, `AT LEAST ONCE`,
`<n> TIMES`, `BEFORE` / `AFTER`). Refused: a name the program does not
declare or declares twice (`UNRESOLVED_PROBE_TARGET`), a header that shares
its line with code (`PROBE_HEADER_LAYOUT`), a paragraph another case of
the suite mocks (`PROBE_ON_MOCKED_TARGET`), and a paragraph the program
ALTERs (`PROBE_ON_ALTERED_PARAGRAPH`: it must stay one GO TO sentence).


To count entries into one IF / EVALUATE arm, name it with `VERIFY BRANCH
"<PARAGRAPH>@<line>[:<column>]/<arm>" WAS TAKEN <expectation>`, the arm
being `THEN`, `ELSE`, `WHEN <n>` (the nth WHEN, stacked WHENs counting as
one) or `WHEN OTHER`. The line (and column) is the IF's or EVALUATE's own,
as lucille cobol numbers it, which is how generated branch cases are named:

```
VERIFY BRANCH "2000-VALIDATE@60/ELSE" WAS TAKEN ONCE
VERIFY BRANCH "2100-ROUTE@82:5/WHEN 2" WAS TAKEN NEVER
```

The count goes on a line in front of the arm's first statement, so that
statement must start a line of its own (not `ELSE MOVE ...` or `WHEN 1
PERFORM ...`), and an arm with no statement cannot be counted. A branch
that cannot be counted, or is no longer there because the program changed
since the suite was written, does not stop the run: `lint` and `run` print
a note, and that VERIFY fails with `got no such branch: <reason>`.

`lucille mock generate --scenarios branches|all` writes `VERIFY BRANCH "<arm>"
WAS TAKEN AT LEAST ONCE` in each branch case lucille cobol verified (or, when
the arm's first statement shares a line, `VERIFY PARAGRAPH <target> WAS
PERFORMED AT LEAST ONCE` for each paragraph the arm PERFORMs), so a case
whose data does not reach its arm fails instead of passing. Each such line
ends in `*> reach check`. `run --record-expectations`, which fills and greens
a generated suite, turns a reach check that failed into a `*> NOTE: this case
never reached the arm it is named for ...` line, so the recorded suite plays
green and the finding stays in the file; a hand-written VERIFY is never
demoted.

#### Ordering: `VERIFY <a> WAS CALLED BEFORE|AFTER <b>`

Asserts the order two mocked boundaries ran in. `<b>` is named the way a
`VERIFY` names its own key (`READ INV-FILE`, `CALL "AUDIT"`, `SQL
"UPDATE"`, a bare `"X"` for a static `CALL`), and both sides need a
`MOCK` in the test case.

| Phrase | Passes when |
|---|---|
| `<a> WAS CALLED BEFORE <b>` | the first `<a>` ran before the first `<b>` |
| `<a> WAS CALLED AFTER <b>` | the last `<a>` ran after the last `<b>` |

Either side never called fails. Like a count `VERIFY`, only the calls of
the test case's own `PERFORM`s count, not a `BEFORE-EACH` hook's.

```
VERIFY OPEN INV-FILE WAS CALLED BEFORE READ INV-FILE   *> no READ before the OPEN
VERIFY CLOSE INV-FILE WAS CALLED AFTER WRITE INV-REC   *> no WRITE after the CLOSE
VERIFY SQL "COMMIT" WAS CALLED AFTER SQL "UPDATE"      *> commit the last update
```

A failure reports each side's place in the case's call order (`0` =
never called):

```
VERIFY OPEN INV-FILE WAS CALLED BEFORE READ INV-FILE, got first OPEN INV-FILE at call 2, first READ INV-FILE at call 1 (0 = never called)
```

### `FILE-STATUS IS <mnemonic-or-"code">`

Usable once, inside a `MOCK OPEN|CLOSE|READ|DELETE|START|UNLOCK` body
(not `WRITE`/`REWRITE`). Sets the file-status field lucille mock generates
for that file.

| Mnemonic | File status code |
|---|---|
| `SUCCESS` | `00` |
| `END-OF-FILE` | `10` |
| `DUPLICATE-KEY` | `22` |
| `RECORD-NOT-FOUND` | `23` |
| `FILE-NOT-FOUND` | `35` |
| `ALREADY-OPEN` | `41` |
| `NOT-OPEN` | `42` |
| `NO-CURRENT-RECORD` | `43` |

A quoted two-character code also always works, e.g. `FILE-STATUS IS "92"`.
Every eligible category gets an implicit `MOVE "00"` (success) before its
own body automatically, whether or not `FILE-STATUS IS` is used — you
only need this directive to signal something *other* than success.

The status also picks which of the program's own clause bodies run after
the mock: `END-OF-FILE` runs `AT END`, `RECORD-NOT-FOUND` (any `2x`) runs
`INVALID KEY`, and success runs `NOT AT END` / `NOT INVALID KEY`. A mocked
`CALL` runs `NOT ON EXCEPTION` unless its body does `MOVE "EX" TO
UT-MOCK-STATUS`. See "A mock replaces the statement, not its clauses" in
the `.cut` DSL reference for the full rules and the cases where a clause
body cannot run and is left out.

```
MOCK OPEN INV-FILE
    FILE-STATUS IS FILE-NOT-FOUND
END-MOCK
```

### `BEFORE-ALL` / `BEFORE-EACH ... END-BEFORE`

Shared `MOCK` directives, declared once and applied to every `TESTCASE` in
the suite — useful when most cases need the same boundary mocked the same
way, with only a few needing to override it. Precedence on a collision is
`TESTCASE`'s own mock > `BEFORE-EACH` > `BEFORE-ALL`. The two blocks
differ *only* in that precedence — there's no timing difference despite
the xUnit-style names.

```
BEFORE-EACH
    MOCK OPEN INV-FILE
    END-MOCK
END-BEFORE

TESTCASE "override for one case"
    MOCK OPEN INV-FILE
        FILE-STATUS IS FILE-NOT-FOUND
    END-MOCK
    ...
```

### `PROVIDER <name>` / `HEADER` / `ROW` — parameterized test cases

Runs the same `TESTCASE` body once per row of a data table, substituting
`{ColumnName}` placeholders into that case's `MOVE` and `EXPECT` values
only (mock bodies, `PERFORM` target, and `VERIFY` stay identical across
every row):

```
PROVIDER StateCodes
    HEADER State, ExpectedRegion
    ROW "NY", "NORTHEAST"
    ROW "CA", "WEST"
    ROW "TX", "SOUTH"

TESTCASE "region lookup" USING PROVIDER StateCodes
    MOVE "{State}" TO WS-STATE-CODE
    PERFORM LOOKUP-REGION
    EXPECT WS-REGION TO BE "{ExpectedRegion}"
```

This expands into three ordinary test cases, named
`"region lookup [row 1: NY]"`, etc.

A placeholder inside a quoted literal gets the row value's text without
its quotes, so `"{State}"` is `"NY"` whether the row says `"NY"` or `NY`,
and a value can be embedded in a longer literal: `EXPECT WS-MSG TO BE
"Region: {ExpectedRegion}"`. A placeholder outside quotes gets the row
value exactly as written (`MOVE {State}` needs `ROW "NY"`, or a number or
data-name).

A comma between two digits is read as a decimal comma, not a separator,
for programs with `DECIMAL-POINT IS COMMA`: `ROW 100,5, 125,62` has two
values. Separate values with a comma and a space. `PROVIDER` must be declared before any
`TESTCASE` that references it.

### `*> STUB EXPECT <data-name> [-- <note>]`

Not new grammar — an ordinary `*>` comment convention. Write it where a
real `EXPECT` would go, for a field whose correct value you don't know
yet:

```
TESTCASE "computes total"
    MOCK READ INV-FILE
        MOVE 5 TO INV-QTY
    END-MOCK
    PERFORM MAIN-PROCESS
    *> STUB EXPECT WS-TOTAL-QTY -- computed in CALC-TOTALS
```

Run `lucille mock run ... --record-expectations` to turn every such stub into
a real `EXPECT <name> TO BE <value>` line, filled in with the value the
program actually produced.

## Environment variables

None. lucille mock reads no environment variables of its own — everything is
controlled through CLI flags and the `.cut` DSL. (Docker itself, invoked
as a subprocess by `run`/`setup`/`debug`/`mutate`, honors its own standard
variables like `DOCKER_HOST`, but lucille mock never reads or forwards them.)

## Options quick-reference table

| Subcommand | Needs Docker? | Key options |
|---|---|---|
| `setup` | yes | *(none)* |
| `generate` | no | `-o`, `--json`, `--copybook-path`, `--with-data`, `--per-paragraph`, `--fixtures`, `--seed`, `--scenarios`, `--rows`, `--placeholder` |
| `fixtures` | no | `--scenarios`, `--seed`, `--rows`, `--copybook-path` |
| `run` | yes | `--cut`, `--junit-xml`, `--json-report`, `--json`, `--case`, `--tag`, `--copybook-path`, `--keep-sandbox`, `--verbose`, `--coverage[-out\|-json]`, `--coverage-fail-under`, `--trace[-json]`, `--record-expectations`, `--record-baseline`, `--baseline[-json]`, `--branch-coverage`, `--boundary-coverage[-fail-under]` |
| `debug` | yes | `--cut`, `--case`, `--copybook-path`, `--dap-stdio` |
| `lint` | no | `--cut`, `--copybook-path`, `--case`, `--tag`, `--json` |
| `mutate` | yes (unless `--list`) | `--cut`, `--copybook-path`, `--list`, `--timeout`, `--json-report`, `--fail-under` |
| `collect` | no | `--cut`, `--json` |
| `dashboard` | read-only probe | `--port`, `--no-browser`, `--reports-dir` |
| `export` | no | `--cut`, `-o`, `--copybook-path`, `--case`, `--tag` |
| `analyze` | no | *(forwarded to lucille cobol)* |
| `report` | only with `--execute`/`--mutate` | `--cut`, `-o`, `--json`, `--execute`, `--mutate`, `--run-json`, `--coverage-json`, `--mutation-json`, `--journal`, `--scenarios`, `--seed`, `--timeout`, `--mutation-threshold`, `--copybook-path` |
| `journal` | no | `--cut`, `--file`, `--step`, `--summary`, `--status`, `--command`, `--decision` |
| `skills install` | no | `--project`, `--force`, `--skill`, `--target` |
| `skills plugin` | no | `--force` |
| `skills mode` | no | `--set`, `--json` |
