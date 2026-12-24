# lu mock CLI: subcommand and flag reference

`lu mock <subcommand> [options]`. `lu mock --help` describes six:
`setup`, `init`, `run`, `report`, `app`, `screens`. It names the rest on
one line: `generate`, `lint`, `suites`, `affected`, `mutate`, `improve`,
`job`, `datasets`, `carve`, `dependencies`, `explain`, `export`, `clean`,
`skills`, `dashboard`. `fixtures`, `debug`, `journal` and `runner` are for
editors, assistants and the LegacyLens backend, and `doctor` (now `setup
--check`) and `collect` (now `suites --cases`) are retired: no help lists
these six, but every one still runs and is documented below. Running
`lu mock` with no subcommand prints help and exits 2.

Only `setup`, `run`, `init`, `debug`, `mutate`, and `improve` need a GnuCOBOL
toolchain: GnuCOBOL 3.2 or later on this machine by default (`lu mock setup`
downloads a pinned 3.2 tree on Linux x64/arm64 and Windows when none is
installed, or says what to install on macOS), or
the `lucille-cobc-<tag>` Docker container with `LUCILLE_MOCK_TOOLCHAIN=docker`.
Everything else is pure parse-and-analyze -- which is what makes `lint`
the fast inner loop while writing a `.cut` file.

## Argument inference and the project config file

Most subcommands can work out their own arguments:

- Pass only `--cut SUITE.cut` and the program is inferred, first match
  wins: the suite's own `PROGRAM "<path>"` line (right after
  `TESTSUITE`, relative to the `.cut`); a sibling with the same stem or
  the same base name (`PROG.errors.cut` -> `PROG.cbl`; `.cbl`, `.cob`,
  `.cobol` and upper-case variants); for a suite under `tests/`, the
  same relative folder under the source root (`tests/pay/PROG.cut` ->
  `src/pay/PROG.cbl`); or the only `PROG.cbl` under the source root.
  Pass only `PROG.cbl` and its suite is inferred the same way; a program
  with several suites needs `--cut`, except `run`/`lint`, which then
  process every one. Either explicit path always wins. `lu mock
  suites` shows the pairing.
- `run` and `lint` with **neither** argument discover and process every
  `.cut` file under the current directory (or the config file's
  `test_root`), skipping `.git`, `node_modules`, `.venv`, `dist`,
  `build`, and the other usual suspects.
- A `lucille.toml`, or a `[tool.lucille.mock]` table in `pyproject.toml`,
  found by walking up from the source file, supplies defaults for
  `copybook_path`, `seed`, `test_root` (also where new suites go;
  default `tests/`), and `source_root` (what `tests/` mirrors; default
  `src/` when it exists, else the project root). Precedence is always
  explicit flag > config file > built-in default, and an unrecognized
  key is an error rather than silently ignored. `lu mock setup --check`
  reports which config file (if any) is in effect.

`--extra-copybook-path DIR` (repeatable) is accepted wherever
`--copybook-path` is: it is searched after the config file's (or the
`--copybook-path`) list instead of replacing it.

Flags every command shares with `lu cobol`, `lu jcl` and the other
languages:

- `--config FILE` reads that `lucille.toml` (or `pyproject.toml`) instead of
  searching for one; `--no-config` reads none at all. The two cannot be
  combined, and a `FILE` that does not exist is a usage error (exit 2).
  Commands that start another `lu mock` command (`affected`, `report
  --execute`, `app run`) pass the choice on.
- `--format text|json` (default `text`) on every command that can print
  JSON (`setup --check`, `suites`, `affected`, `generate`, `run`, `lint`,
  `improve`, `collect`, `dependencies`, `explain`, `doctor`, `carve`,
  `app diff`, `screens`, `skills mode`); `--json` is the permanent short
  form of `--format json`.
- `--copybook-path DIR` is repeatable everywhere; giving none uses the
  config file's list.
- `-j N` / `--jobs N` (at least 1) and `-v` / `--verbose` mean the same on
  every command that takes them.

## `lu mock setup`

```bash
lu mock setup [--rebuild] [--check] [--json]
```

Makes sure GnuCOBOL is ready, then prints where it is and its version.
By default that is GnuCOBOL on this machine: `LUCILLE_MOCK_GNUCOBOL_HOME`
if set, else a GnuCOBOL 3.2 or later `cobc` on PATH (or Windows installer
folder; an older or pre-release (`-dev`, `-rc`) `cobc` is ignored), else
a pinned, SHA-256-verified GnuCOBOL 3.2 tree downloaded on Linux x64/arm64
(needs `gcc` on PATH) and Windows (bundles `gcc` and `gcov`). On macOS
(no download), it says what to install (`brew install gnucobol`). With
`LUCILLE_MOCK_TOOLCHAIN=docker` it builds the GnuCOBOL image (if needed)
and starts the `lucille-cobc-<tag>` container instead. `--rebuild` forces
a fresh download of a pinned native tree (when no system `cobc` is used)
or a fresh Docker image build. Optional in normal use -- `lu mock run`
does this automatically -- but useful as an up-front check or CI warm-up
so the first real `run` isn't the one paying for the download or build.

## `lu mock init`

```bash
lu mock init <program.cbl> [options]
```

One command from a COBOL program to a `.cut` file with real, recorded
assertions: `generate --with-data` followed by `run
--record-expectations`, so the first scaffold has generated mock data
and recorded expected values instead of empty bodies. Needs a GnuCOBOL
toolchain (native or Docker) for the recording half; without it, degrades
to a plain data-driven scaffold and prints the next step.

| Option | Default | Description |
|---|---|---|
| `program` (positional) | required | The `.cbl` source file. |
| `-o`, `--output PATH` | `tests/<folder>/<program>.cut` | Where to write the `.cut` file. Same default as `generate -o`. |
| `--name NAME` | none | Write a second suite, `<program>.<NAME>.cut`. Same meaning as `generate --name`. |
| `--seed N` | random | Seed for the fixture bundle's generated data. |
| `--scenarios {happy,branches,all}` | `happy` | Same meaning as `generate --scenarios`. |
| `--copybook-path DIR` (repeatable) | none | Same meaning as `generate --copybook-path`. |
| `--force` | off | Overwrite the output `.cut` file if it already exists. |

Like `generate`, `init` **refuses to overwrite** an existing `.cut`
without `--force`. Recorded expectations are characterization values
(what the program does today), not verified intent -- read them back
before treating them as assertions.

## `lu mock generate`

```bash
lu mock generate <program.cbl> [options]
```

Scaffolds a starter `.cut` file. By default it writes one `TESTCASE` per
scenario through the program's entry point, with generated mock data; when
the fixture generator can't handle the program it falls back to one
`TESTCASE` per paragraph that touches a boundary (`--per-paragraph`), and
says so. Neither mode writes `EXPECT`/`VERIFY` lines -- use `init` for
that. Never touches Docker.

| Option | Default | Description |
|---|---|---|
| `program` (positional) | required | The `.cbl` source file to scaffold from. |
| `-o`, `--output PATH` | `tests/<folder>/<program>.cut` | Where to write the generated `.cut` file: under the tests folder, mirroring the program's folder under the source root -- or beside the program when it already has a `<program>.cut` there or lies outside the source root. An existing file is refused without `--force` -- see `--fill` to add to it. |
| `--name NAME` | none | Write another suite for the same program, `<program>.<NAME>.cut` (e.g. `--name errors`), in the same place. |
| `--force` | off | Overwrite the output `.cut` file if it already exists. |
| `--json` | off | Print one JSON document on stdout instead of text, with the `cutFile` written and its `testCases` count (see "JSON output" under `lint`). |
| `--fill CUT_FILE` | none | Insert only the `MOCK` blocks `CUT_FILE`'s existing test cases are missing (from the same `UNMOCKED_*` analysis `lint` runs), writing back in place. Every existing directive, `EXPECT`, `VERIFY`, and comment is preserved byte for byte; an existing `MOCK` block is never edited, even if its body is empty. Mutually exclusive with `-o/--output`, `--with-data`, and `--fixtures`. |
| `--copybook-path DIR` (repeatable) | none | A directory to search for `COPY`-referenced copybooks. |
| `--with-data` | on (default mode) | Data-driven mode: one `TESTCASE` per scenario, with real generated mock data. This is the default; passing it explicitly makes a fixture-generator failure fatal instead of falling back to `--per-paragraph`. |
| `--per-paragraph` | off | One `TESTCASE` per paragraph that touches a boundary, with placeholder mock bodies, instead of one per scenario. Useful for isolating a leaf paragraph. Not valid with `--with-data` or `--fixtures`. |
| `--fixtures PATH` | none | Use an already-generated fixture bundle JSON file instead of generating one on the fly. Implies `--with-data`. Mutually exclusive with `--rows`. |
| `--seed N` | random | Integer seed for reproducible generated data (`--with-data` only). |
| `--scenarios {happy,branches,all}` | `happy` | `happy` = one "everything succeeds" scenario. `branches` = one scenario per reachable branch arm. `all` = branches plus fixed families (empty input, error status, boundary values). `--with-data` only. |
| `--rows N` | generator default | Rows to generate per data table (`--rows 0` is honored, e.g. to force an immediate-EOF scenario). Mutually exclusive with `--fixtures`. |
| `--placeholder CATEGORY:KEY` (repeatable) | none | Downgrade one boundary's generated mock body back to a plain placeholder, e.g. `--placeholder READ:INV-FILE`. |
| `--real SUBPROGRAM.cbl` (repeatable) | none | Load-module suite: the subprogram runs for real (`USE REAL CALL ... FROM`), its own boundaries get placeholder MOCKs in BEFORE-EACH. |
| `--real-files` | off | Level-2 suite: every sequential and indexed file is real. Each case's READ data is written to `data/<PROG>/<n>-<FILE>.dat` (`USE REAL FILE ... FROM`), indexed files are loaded by key, and each output file gets `EXPECT FILE ... MATCHES "expected/..."`, recorded by the first `run --record-expectations`. Relative files stay mocked. Not with `--per-paragraph`. |
| `--real-file FILE` (repeatable) | none | `--real-files` for the named files only; the rest stay mocked. Files named in one OPEN or CLOSE (`OPEN INPUT A OUTPUT B`) must be named together. Not with `--real-files` or `--per-paragraph`. `lu mock dependencies` lists the candidates: what it shows as real-able is exactly what this accepts, and a refusal (exit 2) gives its reason. |

Examples:

```bash
lu mock generate ORDRPROC.cbl
lu mock generate ORDRPROC.cbl --fill ORDRPROC.cut
lu mock generate ORDRPROC.cbl --per-paragraph
lu mock generate ORDRPROC.cbl -o tests/ORDRPROC.cut --copybook-path copybooks/
lu mock generate ORDRPROC.cbl --with-data --seed 7 --scenarios branches
lu mock generate ORDRPROC.cbl --with-data --rows 5 --placeholder READ:ORDER-FILE
lu mock fixtures ORDRPROC.cbl --seed 7 --scenarios all > bundle.json
lu mock generate ORDRPROC.cbl --fixtures bundle.json
```

After scaffolding, `generate` also prints a list of any boundaries it
could **not** mock -- this doesn't block the scaffold, but `run` will
refuse a test case reaching one of those sites until you resolve it.

## `lu mock fixtures`

```bash
lu mock fixtures <program.cbl> [options]
```

Prints a fixture bundle (generated mock data, scenarios, expectations) as
JSON on stdout -- the same generation `generate --with-data` uses
internally. **stdout is always exactly the JSON document**; every
diagnostic goes to stderr, so `lu mock fixtures ... | jq .` is always
safe on success.

| Option | Default | Description |
|---|---|---|
| `program` (positional) | required | The `.cbl` source file. |
| `--scenarios {happy,branches,all}` | `happy` | Same meaning as `generate --scenarios`. |
| `--seed N` | random | Same meaning as `generate --seed`. |
| `--rows N` | generator default | Same meaning as `generate --rows`. |
| `--copybook-path DIR` (repeatable) | none | Same meaning as `generate --copybook-path`. |

```bash
lu mock fixtures ORDRPROC.cbl --seed 7 --scenarios all --rows 10 > bundle.json
```

## `lu mock run`

```bash
lu mock run <program.cbl> --cut <program.cut> [options]
```

The full pipeline and the command you'll use most: parse, statically check
the `.cut` file, splice in the mocks, compile with real GnuCOBOL (native
or in Docker), execute, and report pass/fail.

| Option | Default | Description |
|---|---|---|
| `program` (positional) | inferred | The `.cbl` source file. Omit to infer it from `--cut`'s sibling; omit both to run every `.cut` under the current directory (or the config file's `test_root`). |
| `--cut PATH` | inferred | The `.cut` test file to run against `program`. Omit to infer it from the program's sibling `.cut`. |
| `--junit-xml PATH` | none | Write a JUnit XML report there. |
| `--json-report PATH` | none | Write a machine-readable run report (per-case status, `.cut` line numbers, expected vs. actual, tags). |
| `--json` | off | Print one JSON document on stdout instead of text, with each suite's `--json-report` document under `reports` (see "JSON output" under `lint`). |
| `--case NAME` (repeatable) | all cases | Run only the named `TESTCASE`(s). Unions with `--tag`. |
| `--tag TAG` (repeatable) | all cases | Run only `TESTCASE`s carrying this tag. Unions with `--case`. |
| `--copybook-path DIR` (repeatable) | none | Same meaning as `generate --copybook-path`. |
| `--keep-sandbox` | off | Don't delete the temporary sandbox directory; print its path. |
| `-v`, `--verbose` | off | On a compile failure, print the path to the instrumented source. |
| `--coverage` | off | Compile with `--coverage`/`gcov` and report per-line coverage, remapped onto your original line numbers. |
| `--coverage-out PATH` | none | Write the full coverage report to a file. Implies `--coverage`. |
| `--coverage-json PATH` | none | Write machine-readable coverage, mapped onto the original `.cbl`'s line numbers. Implies `--coverage`. |
| `--coverage-fail-under PCT` | none | Exit nonzero when the original `.cbl`'s line coverage is below this percentage -- `run`'s counterpart to `mutate --fail-under`. Implies `--coverage`. |
| `--timeout SECONDS` | `30` | Binary execution timeout. A mocked `CALL` that removes a loop's terminating condition would otherwise hang until this kills it. |
| `--trace` | off | Replay one test case's execution path plus the mock timeline, in order. **Requires exactly one `--case` and no `--tag`.** |
| `--trace-json PATH` | none | Write a machine-readable execution trace. Implies `--trace`. |
| `--signs native\|mainframe` | `native` | How a signed DISPLAY field keeps its sign. `mainframe` compiles the program to read and write the form of a z/OS file transcoded to ASCII (`{` and A-I for a positive last digit, `}` and J-R for a negative one), so a real mainframe file is read as it is. `native` is GnuCOBOL's own form (a plain digit, `p`-`y`). |
| `--record-expectations` | off | For every `*> STUB EXPECT <name>` comment, capture the value the program actually produced and rewrite it into a real `EXPECT`, in place. Never overwrites a hand-written `EXPECT`. Never changes the run's exit code. |
| `--branch-coverage FILE` | none | Paragraph, IF / EVALUATE outcome and statement coverage of every case, read from the GnuCOBOL trace, as JSON (real subprograms of a load-module suite measured too). Prints a one-line summary per program. |
| `--boundary-coverage FILE` | none | Which of the program's boundaries (CALLs, file I/O, EXEC SQL/CICS/DLI, ACCEPT, ...) the suite reached, and which of those a VERIFY pins, as JSON. Prints a summary listing the boundaries no case reached and those reached but never VERIFYed. |
| `--boundary-coverage-fail-under PERCENT` | none | Exit non-zero when fewer than PERCENT of the program's boundaries were reached. Prints the summary even without `--boundary-coverage`. |
| `--record-baseline FILE` | none | Record what every case sends out of the program (each mocked boundary in order, the bytes of each value passed to it, the program's DISPLAY output, RETURN-CODE) as a JSON baseline. |
| `--baseline FILE` | none | Compare the run's behaviour with a recorded baseline, case by case. Exits 1 when any case differs, even if every `EXPECT` passed. |
| `--baseline-json FILE` | none | Write the `--baseline` comparison as JSON. |

Examples:

```bash
lu mock run ORDRPROC.cbl --cut ORDRPROC.cut
lu mock run ORDRPROC.cbl --cut ORDRPROC.cut --junit-xml results.xml --tag happy-path
lu mock run ORDRPROC.cbl --cut ORDRPROC.cut --case "rejects negative quantity" --trace --trace-json trace.json
lu mock run ORDRPROC.cbl --cut ORDRPROC.cut --coverage-json coverage.json
lu mock run ORDRPROC.cbl --cut ORDRPROC.cut --verbose --keep-sandbox
lu mock run ORDRPROC.cbl --cut ORDRPROC.cut --record-expectations
lu mock run ORDRPROC.cbl --cut ORDRPROC.cut --record-baseline baseline/ORDRPROC.json
lu mock run ORDRPROC.cbl --cut ORDRPROC.cut --baseline baseline/ORDRPROC.json
```

`run` exits 0 only if every selected test case passed *and* the compiled
binary itself exited 0 -- a crash after the summary line still fails the
run.

A run of the whole suite (no `--case`/`--tag`) also saves its result, and
its coverage when measured, as `.lucille/<cut stem>.run.json` /
`.coverage.json` next to the `.cut`, so `lu mock report --execute` can
reuse them instead of running everything again.

## `lu mock debug`

```bash
lu mock debug <program.cbl> --cut <program.cut> --case <name> --dap-stdio [options]
```

Starts an interactive Debug Adapter Protocol (DAP) session for one test
case -- breakpoints, stepping, read-only variable inspection against your
*original* `.cbl` source. Meant to be launched by an editor (the lu mock
VS Code extension does this automatically), not typed by hand -- there is
no useful plain-terminal mode; the command refuses without `--dap-stdio`.

| Option | Default | Description |
|---|---|---|
| `program` (positional) | required | The `.cbl` source file. |
| `--cut PATH` | required | The `.cut` test file. |
| `--case NAME` | required, exactly one | The single test case to debug. |
| `--copybook-path DIR` (repeatable) | none | Same meaning as `generate --copybook-path`. |
| `--dap-stdio` | required | Run the DAP adapter over stdio. |

## `lu mock lint`

```bash
lu mock lint <program.cbl> --cut <program.cut> [options]
```

Runs every static check `run` would run, before compiling anything, with
zero Docker dependency. Good for a fast inner loop, pre-commit hooks, and
CI lanes without a daemon.

| Option | Default | Description |
|---|---|---|
| `program` (positional) | required | The `.cbl` source file. |
| `--cut PATH` | required | The `.cut` test file. |
| `--copybook-path DIR` (repeatable) | none | Same meaning as `generate --copybook-path`. |
| `--case NAME` (repeatable) | all cases | Check only this TESTCASE: another case's per-case refusals (UNMOCKED_*, ...) no longer fail the lint. File-wide problems are still reported. Across several suites, a suite without the case is skipped. |
| `--tag TAG` (repeatable) | none | Check only TESTCASEs carrying this tag (union with `--case`). |
| `--json` | off | Print one JSON document on stdout instead of text (see "JSON output" below). |

Prints `lu mock lint: no problems found.` and exits 0 if clean, or one
`lu mock lint: <problem>` line per problem plus a count, exiting 1.

Warnings never change the exit code. The main ones:

- `warning (NO_ASSERTION): .cut line N: TESTCASE "X" asserts nothing ...`
  for a test case with no `EXPECT` or `VERIFY`. It passes whenever its
  `PERFORM` runs, and `run` reports it as risky. When the case still holds
  `*> STUB EXPECT` comments the line says `asserts nothing yet` and points
  at `run --record-expectations`; `generate` lists those cases separately
  from the ones with nothing at all, so the two counts add up.
- `warning (FALLTHROUGH_BOUNDARY): CALL boundary at line N ... is reachable
  only by falling through from a GO TO target ...`: a boundary the case
  could only reach by falling off the end of a paragraph some `GO TO`
  jumps to. No `MOCK` is required for it. It never runs for real: if a
  case does reach it, that case fails with `unmocked CALL boundary (line
  N) reached -- add a MOCK for it`.
- `warning (ORPHAN_ASSERTION_LABEL)`: a `*> INTENT` / `*> CHARACTERIZATION`
  label that covers no assertion.
- `warning (FALLTHROUGH_ONLY_MOCK)`: a BEFORE-EACH / BEFORE-ALL mock that
  cases reach only through GO TO fall-through. It can be removed: the
  boundary is trapped like any other `FALLTHROUGH_BOUNDARY`.

### JSON output (`lint`, `generate`, `run --json`)

With `--json`, `lint`, `generate` and `run` print exactly one JSON
document on stdout, on success and on failure, and nothing else: the text
they would have printed goes into `messages`. Read it instead of the text
when a program (or an assistant) drives lu mock.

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
  "messages": ["lu mock lint: refused (UNMOCKED_CALL): ...", "..."],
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
- `collect`, `suites`, `doctor` and `mutate --json-report` keep their own shapes.

## `lu mock mutate`

```bash
lu mock mutate <program.cbl> --cut <program.cut> [options]
```

Mutation testing: measures how good a `.cut` suite actually is by
patching small changes into the program and checking whether the suite
notices ("killed") or doesn't ("survived" -- a gap in the assertions).

| Option | Default | Description |
|---|---|---|
| `program` (positional) | required | The `.cbl` source file. |
| `--cut PATH` | required | The `.cut` test file. |
| `--copybook-path DIR` (repeatable) | none | Same meaning as `generate --copybook-path`. |
| `--list` | off | Only list the mutants that would be generated, no Docker needed. |
| `--timeout SECONDS` | `15` | Per-mutant execution timeout; a mutant that exceeds it counts as killed. |
| `--jobs N` / `-j N` | `1` | Build and run N mutants in parallel, each in its own sandbox and worker process. The ceiling that matters is not the core count but the shared `lucille-cobc` container's 1 GiB memory limit, which every concurrent `cobc` draws from at once -- raise it gradually and watch for compile failures on a large program. |
| `--no-coverage-gate` | gate on | Build and run every mutant, including ones on lines the baseline proved the suite never executes. By default those are reported as survivors straight from the baseline's own gcov coverage -- the same verdict, without the compile. |
| `--json-report PATH` | none | Write the full machine-readable mutation report. |
| `--fail-under PERCENT` | none | Exit 1 if the mutation score is below this percentage. |

Mock bodies and terminator statements are never mutated.

Mutants that provably cannot change the program are reported as
`equivalent`, with the reason, never built and never scored: deleting a
MOVE / `SET <88> TO TRUE` whose fields the very next statement overwrites
in full with a literal or another `SET <88> TO TRUE` (a dead store), and
swapping `ADD n TO f` / `SUBTRACT n FROM f` on an unsigned zoned or packed field the
statement right before sets to zero (0 + n and 0 - n store the same
magnitude). Only adjacent, single-line statements with plain operands
qualify, so a real gap is never hidden.

For any other mutant no test can kill, declare it in
`<cut stem>.equivalent.json` next to the `.cut`, with a reason:

```json
{"equivalent": [
  {"operator": "arith-verb-swap", "original": "ADD 1 TO WS-RETRY-COUNT",
   "line": 212, "reason": "WS-RETRY-COUNT is unsigned and always 0 here"}
]}
```

`original` (the statement, whitespace-insensitive) keeps the declaration
attached when lines move; `line` picks one when the statement repeats;
`mutated` narrows it to one mutation on the line. A declared mutant is
reported as `equivalent` ("declared equivalent: <reason>"), never built
and never scored. An entry with no reason, or one that matches no mutant
any more, is ignored and printed as a note. `mutate --list` shows each
mutant's line and operator.

A mutant the Docker toolchain failed under (the container stopped, the
daemon went away, another `--jobs` worker restarted it mid-run, or the
out-of-memory killer ended the binary with exit 137 before its timeout) is
restarted and retried once, then reported as
`error`: never scored, listed separately, and `mutate` exits 1 because the
score covers fewer mutants than were generated. A complete run also saves
its result as `.lucille/<cut stem>.mutation.json` for
`lu mock report --mutate` to reuse.

## `lu mock improve`

```bash
lu mock improve <suite.cut> [options]
```

Closed-loop, self-verifying mutation-killing test synthesizer: runs baseline
mutation analysis, asks the configured local AI CLI (Claude Code or GitHub
Copilot via `lucille.core.ai`) for candidate `.cut` `TESTCASE` blocks targeting
surviving mutants, and keeps **only** cases that parse cleanly, pass against
the unmutated program in GnuCOBOL, and kill their target mutant. Refuses on a
broken baseline and short-circuits with zero AI calls when 0 mutants survive.

| Option | Default | Description |
|---|---|---|
| `suite` (positional) | inferred | Path to the `.cut` test suite to improve (or COBOL program whose sibling `.cut` is improved). |
| `--program FILE` | inferred | Explicit COBOL program path (inferred from `suite` when omitted). |
| `--cut FILE` | inferred | Explicit `.cut` suite path (when passing a COBOL program positionally). |
| `-I`, `--copybook-path DIR` (repeatable) | none | Directory to search for copybooks. |
| `--extra-copybook-path DIR` (repeatable) | none | Extra directory searched after `--copybook-path` / config paths. |
| `--toolchain {auto,docker,native}` | env/auto | Override `LUCILLE_MOCK_TOOLCHAIN` for this run. |
| `--signs {native,mainframe}` | `native` | Signed DISPLAY representation (same meaning as `run --signs`). |
| `--timeout SECONDS` | `15` | Per-run execution timeout in seconds. |
| `-j`, `--jobs N` | `1` | Run N baseline mutants in parallel. |
| `--no-coverage-gate` | gate on | Build and run every mutant instead of coverage-gating uncovered lines. |
| `--max-mutants N` | unlimited | Cap on generated mutants evaluated. |
| `--max-cases N` | `5` | Maximum new verified `.cut` test cases to keep per run. |
| `--max-rounds N` | `1` | Maximum AI synthesis rounds over remaining surviving mutants. |
| `--batch-size N` | `5` | Maximum surviving mutants per AI prompt batch. |
| `--operators LIST` | all | Comma-separated mutation operators (`rel-swap`, `arith-verb-swap`, `move-literal`, `boundary-literal`, `stmt-delete`). |
| `--paragraphs LIST` | all | Comma-separated paragraph/section names to restrict mutation analysis. |
| `--out FILE` | in-place | Write the improved `.cut` suite to `FILE` instead of updating `suite` atomically in place. |
| `--dry-run` | off | Preview verified generated cases without writing any `.cut` file. |
| `--format {text,json}` / `--json` | `text` | Print one structured JSON report on stdout instead of text. |
| `--engine {auto,claude,copilot}` | `auto` | AI CLI engine; overrides `[ai] engine` and `$LUCILLE_AI_ENGINE`. |
| `--model MODEL` | config | Model passed to the AI CLI; overrides `[ai] model` and `$LUCILLE_AI_MODEL`. |
| `--claude PATH` | auto | Path to the Claude Code CLI. |
| `--copilot PATH` | auto | Path to the GitHub Copilot CLI. |
| `--ai-timeout SECONDS` | `300` | Timeout per AI CLI invocation. |

## `lu mock suites`

```bash
lu mock suites [--cases] [--json]
lu mock suites <program.cbl> [--name NAME] [--cases] [--json]
```

`lu mock suites --cases` also lists each suite's test cases (name, line,
tags) without running anything.

Which program each `.cut` suite under the project tests, and by which
rule (`program`, `sibling`, `mirror`, `unique` -- see "Argument
inference" above), or the error for a suite that pairs with nothing.
With a program: that program's suites, and where a new one would go
(`newSuitePath` in JSON). No Docker, no parsing.

| Option | Default | Description |
|---|---|---|
| `program` (positional) | none | List this program's suites instead of every suite. |
| `--name NAME` | none | With `program`: report the path for `<program>.<NAME>.cut`. |
| `--json` | off | Machine-readable output (what the VS Code extension reads). |

## `lu mock affected`

```bash
lu mock affected [FILE ...] [--since REF] [--list] [--json]
lu mock affected --hook          # Claude Code PostToolUse hook (stdin event)
```

Runs every suite a change can break: a suite depends on its `.cut`, its
program, every copybook the program COPYs (transitively) and every
`USE REAL CALL` program. With no FILE, the changed files are what git
reports since `--since` (default HEAD), untracked files included. Inside
git a failing suite is run again on HEAD's copy of its files, so only
failures the change introduced are reported (exit 1, or 2 with
`--hook`). A changed program no suite covers is named, with the
`lu mock init` command that would cover it. The cobol-testing plugin
runs `affected --hook` after every Edit/Write and every shell command
that changed a watched file since the last check (`LUCILLE_MOCK_AFFECTED_HOOK=off`
turns it off).

| Option | Default | Description |
|---|---|---|
| `FILE` (positional) | git changes | The changed programs, copybooks or suites. |
| `--since REF` | `HEAD` | With no FILE: the files changed since REF. |
| `--hook` | off | Read a PostToolUse event on stdin; new failures go to stderr with exit 2. |
| `--list` | off | List the affected suites and run nothing. |
| `--run` | on | Run the affected suites (default; overrides `--list`). |
| `--watch` | off | Watch COBOL, copybook, and `.cut` files and re-run affected suites on edit. |
| `--interval SEC` | `0.5` | Poll interval in seconds for `--watch`. |
| `--no-baseline` | off | Report every failure, without the HEAD re-run. |
| `--max-suites N` | 8 | Run at most N suites; the rest are listed as not run. |
| `--timeout SECONDS` | 30 | Per-case timeout passed to each run. |
| `--copybook-path DIR` | config | Copybook directory (repeatable). |
| `--json` | off | One JSON document: suites, `newFailures`, `preExistingFailures`. |

## `lu mock collect`

Editor integrations call this (`--boundaries`). To list a suite's test
cases yourself, use `lu mock suites --cases`.

```bash
lu mock collect --cut <program.cut> [options]
lu mock collect <program.cbl> --cut <program.cut> --json --boundaries
```

Lists a suite's test cases with `.cut` line numbers and tags. Parses only
the `.cut` file -- no `.cbl`, no Docker -- unless `--boundaries` is
given.

| Option | Default | Description |
|---|---|---|
| `--cut PATH` | required (optional with `--boundaries`) | The `.cut` test file. |
| `--json` | off | Emit machine-readable JSON instead of a human-readable listing. |
| `program` (positional) | none | Required only with `--boundaries`. |
| `--boundaries` | off | Also report every mockable boundary site in `program` (category, key, paragraph, line, and the `MOCK` directive that would cover it). Requires `--json` and `program`. |
| `--copybook-path DIR` (repeatable) | none | Same meaning as `generate --copybook-path` (`--boundaries` only). |

`--boundaries` is the cheapest way to answer "what can I mock here, and
what is this suite already covering?" for a program that already has a
`.cut` file -- no fixture generation, no Docker.
The boundaries come back even when the `.cut` doesn't parse (beside the
`error`, exit 1) or when `--cut` is omitted: they are the program's.

## `lu mock dependencies`

```bash
lu mock dependencies <program.cbl> [--copybook-path DIR ...] [--extra-copybook-path DIR ...] [--json]
```

Lists what the program depends on, one line per thing rather than per
statement: each called program (`call:<NAME>`), dynamic CALL, file, EXEC
SQL / CICS / DLI statement (`sql:<line>`, the program file's line), console
ACCEPT and Report Writer INITIATE / GENERATE / TERMINATE, with its lines and
paragraphs, and whether `generate` can keep it real (`--real <path>` for a
called program whose source is found beside the program or under the
project's source root; `--real-file <FILE>` for a sequential file, together
with any file one OPEN or CLOSE names with it) or why it stays mocked. The
last line is the `generate` command that keeps every realable dependency
real, with the copybook flags you gave: drop the `--real` / `--real-file`
entries you want mocked. No Docker.

| Option | Default | Description |
|---|---|---|
| `program` (positional) | required | The COBOL program. |
| `--copybook-path DIR` (repeatable) | none | Same meaning as `generate --copybook-path`. |
| `--extra-copybook-path DIR` (repeatable) | none | Searched after the configured copybook folders. |
| `--json` | off | One JSON document: `version`, `program`, `programId`, `dependencies`, `unsupported` (`label`, `line`, `paragraph`, `reason`), `command` (the generate argv after `lucille`, a list), `problems`. Each dependency: `id`, `kind` (`call`, `dyncall`, `file`, `sql`, `cics`, `dli`, `accept`, `initiate`, `generate`, `terminate`), `name`, `sites`, `lines`, `paragraphs`, `real` (`{}` for a real-able file, `{"source": path}` for a real-able call, the path relative to the program's folder, or `{"reason": text}`); plus `mq` (call, dyncall), `assign` / `dd` / `organization` / `operations` / `records` / `partners` (file), `operations` (Report Writer), `statement` / `directive` (`tables` for SQL). |

Exits 1 on an unresolved COPY (listed in `problems`), a missing program or
a parse failure.
## `lu mock explain`

```bash
lu mock explain <CODE>
lu mock explain --list
```

Prints the catalogued explanation for a refusal code -- one shared
source of truth for what `UNMOCKED_CALL`, `UNSUPPORTED_DECLARATIVES`,
`PARSE_WARNING`, and the rest actually mean, instead of re-deriving it
from the message text.

| Option | Default | Description |
|---|---|---|
| `code` (positional) | none | The refusal code, e.g. `UNSUPPORTED_DECLARATIVES`. Case-insensitive. |
| `--list` | off | List every catalogued code instead of explaining one. |
| `--json` | off | Machine-readable output. |

Exits 1 on an uncatalogued code (and says so, listing the known ones).

## `lu mock setup --check`

```bash
lu mock setup --check [--json]
```

`lu mock doctor` is the older name of this report and still runs.

Terminal-native readiness report: the GnuCOBOL in use and where it
came from, its C compiler and version (with `LUCILLE_MOCK_TOOLCHAIN=docker`:
Docker daemon, toolchain image, `lucille-cobc-<tag>` container, GnuCOBOL
compiler), `lu cobol` import,
and which config file is in effect -- each `[ OK]`/`[FAIL]`/`[ N/A]`,
with the fix for anything failing. Read-only; never builds or starts
anything. Exits nonzero when something is not ready. `--json` for
scripting.

## `lu mock dashboard`

```bash
lu mock dashboard [options]
```

Serves a local, read-only, loopback-only status page showing whether
Docker and the GnuCOBOL toolchain are up. Never builds or starts
anything; runs until Ctrl-C. Also lists the `lu mock report` HTML pages
under `--reports-dir` and shows one inline, and verifies the cobol-testing
skills for Claude Code (`~/.claude/skills/`) and GitHub Copilot
(`~/.copilot/skills/`), with an Install button for each (the same copy as
`skills install --target`; the only write the dashboard makes).

| Option | Default | Description |
|---|---|---|
| `--port N` | `8765` | TCP port to serve on; `0` picks a free one. |
| `--no-browser` | off | Don't automatically open a browser window. |
| `--reports-dir DIR` | current directory | Where to look for `*.report.html` reports. |

## `lu mock export`

```bash
lu mock export <program.cbl> --cut <program.cut> [options]
```

Writes the instrumented (mocked) source to a file, adjusted for a real
fixed-format (z/OS) COBOL compile instead of GnuCOBOL -- validates that
the computational core compiles cleanly on the target mainframe compiler.
No Docker needed. Includes a disclaimer header noting this is a mock-only
build (every boundary is mocked or fails loudly; no real I/O executes).

| Option | Default | Description |
|---|---|---|
| `program` (positional) | required | The `.cbl` source file. |
| `--cut PATH` | required | Defines which boundaries get mocked into the export. |
| `-o`, `--output PATH` | `<program-stem>.mainframe.cbl` | Where to write the exported source. |
| `--copybook-path DIR` (repeatable) | none | Same meaning as `generate --copybook-path`. |
| `--case NAME` (repeatable) | all cases | Include only the named `TESTCASE`(s)' mocks. Unions with `--tag`. |
| `--tag TAG` (repeatable) | all cases | Include only tagged `TESTCASE`s' mocks. Unions with `--case`. |

A line past column 72 is fitted automatically where it can be: a long generated
`DISPLAY` splits into `WITH NO ADVANCING` fragments, and a long quoted literal
(a `MOVE` restoring a wide `VALUE` clause, a `.cut` MOCK body's own statement)
splits across fixed-format continuation lines with its content unchanged. Only a
line neither rewrite can fit -- one with no literal to split, two literals, or
non-literal text that alone overflows -- makes `export` refuse rather than write
an invalid fixed-format file.

## COBOL analyzers

`lu mock` has no analyzer pass-through: run them as `lu cobol analyze
NAME` (`lu cobol analyze unused --inside ORDRPROC.cbl --compact`). Those flags
belong to lu cobol; see its own reference.

## `lu mock report`

```bash
lu mock report [PROGRAM.cbl] [--cut PROGRAM.cut] [-o PATH]
    [--json-report PATH] [--execute] [--mutate] [--rerun]
    [--run-json PATH] [--coverage-json PATH] [--mutation-json PATH]
    [--mainframe-output DIR] [--journal PATH]
    [--scenarios happy|branches|all|none] [--seed N]
    [--timeout S] [--mutation-threshold PCT] [--copybook-path DIR ...]
```

One self-contained HTML page (plus the same data as JSON) for a program and
its suite: twelve steps (environment, understand, rules, analysis,
inventory, lint, scenarios, run, coverage, mutation, dialect, verdict), a
program-analysis section (health score, call graph, complexity, lint, data
flow, interface, dead code and duplicates, from lu cobol), a verification
level per test case (L0 static, L1 executed, L2 strong, L3
dialect-checked, or L4 mainframe-confirmed with `--mainframe-output`),
assertion labels (INTENT / CHARACTERIZATION / unlabelled), and findings
ranked by severity.

| Option | Default | Description |
|---|---|---|
| `-o`, `--output` | `.lucille/<cut stem>.report.html` next to the `.cut` | HTML path (one report per suite). |
| `--json-report` | next to the HTML (`.lucille/<cut stem>.report.json`) | Where the report is also written as JSON; it always is. The old spelling `--json PATH` was removed in 2.0.0 and exits 2 naming `--json-report FILE`. |
| `--execute` | off | Run the suite with coverage now (GnuCOBOL) -- unless `run` already saved a result for this exact program, suite and copybooks, which is reused. |
| `--mutate` | off | Run mutation testing now (GnuCOBOL, slower) -- unless `mutate` already saved a complete result for this exact program, suite and copybooks, which is reused. |
| `--rerun` | off | With `--execute`/`--mutate`, run again even when a saved result could be reused. |
| `--run-json` / `--coverage-json` / `--mutation-json` | none | Reuse results an earlier `run --json-report` / `run --coverage-json` / `mutate --json-report` wrote, instead of re-running. |
| `--journal` | `.lucille/<cut stem>.journal.jsonl` if present | The assistant's step journal (see `lu mock journal`). |
| `--scenarios` | `branches` | How to measure reachable branch arms; `none` skips the fixture step. |
| `--seed` | none | Seed for that fixture generation. |
| `--timeout` | `run`'s own | Per-run timeout passed to `run`. |
| `--mutation-threshold` | `80` | Mutation score (percent) a suite needs for its cases to reach L2. |
| `--mainframe-output DIR` | none | Directory of offline z/OS JES spool / dataset outputs from an exported run; matching cases are promoted to L4 (Mainframe-confirmed). |
| `--copybook-path` | config / defaults | As everywhere else. |

Exits 1 when a test failed or the suite is refused by the static gate,
else 0. Without `--execute`/`--run-json`, nothing is claimed beyond L0.

## `lu mock journal`

```bash
lu mock journal (--cut PROGRAM.cut | --file PATH) --step NAME --summary TEXT
    [--status ok|warn|fail|skipped|info] [--command TEXT] [--decision TEXT]
lu mock journal (--cut PROGRAM.cut | --file PATH) --from FILE|-
```

Appends one JSON line to the suite's journal
(`.lucille/<cut stem>.journal.jsonl` next to the `.cut`, or `--file`;
a journal still at its old place, `<cut stem>.journal.jsonl` next to the
`.cut`, keeps being used), which `lu mock report` shows as a timeline:
what the assistant did at each step and why. `--from` appends several
entries in one invocation, from a file or stdin (`-`): a JSON array of
objects, or one object per line, each with `step` and `summary` and
optionally `status`, `command` and `decision`. Every entry is checked
before any is written.

## `lu mock clean`

```bash
lu mock clean [PROGRAM.cbl | PROGRAM.cut | DIR] [--all] [--cache] [--dry-run]
```

Removes what lu mock wrote for a suite (a `.cut`), for every suite of a
program, or for everything under a directory (default: the current one):
the `.lucille/` folders' reports and saved results, plus report files
the older layout left next to programs. Journals are the assistant's own
record and are kept unless `--all` (which removes both journals and the
compiled-binary cache). `--cache` clears the compiled GnuCOBOL binary
cache without removing journals. `--dry-run` lists without removing.

## `lu mock carve`

```bash
lu mock carve <program.cbl> (--trace FILE | --trace-dir DIR) [--boundaries FILE]
    [-o FILE] [--max-inline-rows N] [--copybook-path DIR ...] [--force] [--json]
```

Carves route-minimized standalone `.cut` unit tests (marked `CHARACTERIZATION`)
from a job/app execution trace and optional runtime-broker boundary recording.

| Option | Default | Description |
|---|---|---|
| `program` (positional) | required | COBOL program source file (`.cbl`). |
| `--trace FILE` | none | Statement trace JSON file written by `--trace`. |
| `--trace-dir DIR` | none | Trace directory written by `lu mock app run --trace` or `lu mock job --trace`. |
| `--boundaries FILE` | none | Optional recorded boundary events JSON from the runtime broker. |
| `-o`, `--output FILE` | `<PROGRAM>.carved.cut` | Output `.cut` file path. |
| `--max-inline-rows N` | `10` | Maximum inline `ROWS` entries per mock before spilling to a companion `FROM CSV` file. |
| `--copybook-path DIR` (repeatable) | config | Copybook directories, so paragraphs brought in via `COPY` are found when determining the entry `PERFORM` range. |
| `--force` | off | Overwrite an existing output `.cut` file. |
| `--json` | off | Print the carve summary as JSON. |

## `lu mock runner`

```bash
LEGACYLENS_URL=http://backend:9999 RUNNER_TOKEN=... lu mock runner [--once]
```

Not for interactive use: the LegacyLens change-impact oracle worker. It
claims baseline and compare jobs from the backend, runs each load module's
suites with `run --record-baseline` / `--baseline`, and posts the results.

| Flag | Default | Meaning |
|---|---|---|
| `--url URL` | `$LEGACYLENS_URL` | Backend base URL. |
| `--token-env VAR` | `RUNNER_TOKEN` | Environment variable holding the runner token. |
| `--name NAME` | `lucille-mock@HOST` | Runner name the backend records. |
| `--once` | off | Run the queued jobs, then exit. |
| `--poll-interval S` | 10 | Seconds between claims when the queue is empty. |
| `--suite-timeout S` | 900 | Seconds one `generate` or `run` may take. |
| `--work-dir DIR` | temp folder | Where jobs are unpacked. |
| `--keep` | off | Keep each job's unpacked folder. |
| `--log-file FILE` | stderr | Append the runner's log to this file. |
| `--log-format text\|json` | `text` | `json`: one object per line (job_id, entry, exit_code, duration_ms...). |
| `--log-level LEVEL` | `INFO` | Lowest level logged (DEBUG, INFO, WARNING, ERROR). |

Each job's timeline (environment, download, each generate and run with
its exit code and duration) is also posted with the result, so LegacyLens
shows it as the run's log.

## `lu mock skills install`

```bash
lu mock skills install [--project] [--force] [--skill NAME ...] [--target claude|copilot|all]
```

Installs the packaged skills -- all five (`lucille-mock`, `cobol-analysis`,
`cobol-test`, `lucille-mock-setup`, and `lucille-floorplan`) -- so a Claude
Code or GitHub Copilot session picks them up.
They are plain Agent Skills, so the files are the same for both; only the
directory differs. `--target claude` (default) writes
`~/.claude/skills/<name>`; `--target copilot` writes
`~/.copilot/skills/<name>`; `--target all` writes both. Pass `--project`
to install into the current directory instead (`./.claude/skills/<name>`,
or `./.github/skills/<name>` for Copilot), so a team can commit them for
shared use. `--skill NAME`
(repeatable) installs only the named ones. Refuses to overwrite any
existing install (writing nothing) unless `--force` is given.

## `lu mock skills plugin`

```bash
lu mock skills plugin [DIRECTORY] [--force]
```

Writes the `cobol-testing` plugin (all five skills plus hooks) as a local plugin
marketplace, default `claude-plugin` in the lucille plugins folder (`lu cache info`), and prints the two
Claude Code commands that install it (`/plugin marketplace add <dir>`,
`/plugin install cobol-testing@lucille-local`). For an installed lucille with
no clone and no GitHub access. `--force` replaces an earlier export
(re-run it after upgrading lu mock); a non-empty directory that is not
an earlier export is always refused.

## `lu mock skills mode`

```bash
lu mock skills mode [--set MODE] [--json]
```

Shows which AI assistant mode this project puts you in -- `hands-on`,
`guided` (the default), or `hands-off` -- where that came from (a config
file, or the built-in default), and the contract for it. Run it once at
the start of a session; `lu mock setup --check` reports the same mode on its
`AI assistant mode` line.

`--set MODE` persists the mode as `ai_mode` in the project's
`lucille.toml`, creating that file if there isn't one. A project
configured through `pyproject.toml`'s `[tool.lucille.mock]` gets a refusal
naming the one line to add there instead -- a `lucille.toml` written
beside it would shadow that table wholesale. `--json` prints the active
mode plus every mode's contract.

`reference/modes.md` is what the modes actually mean.

## `lu mock job`

```bash
lu mock job jcl/CUSTJOB.jcl --src src --data data --expected expected [--record]
```

Integration tests level 3: runs a whole JCL job end to end. COBOL steps run
on real files bound through their DDs (DB2, CICS, MQ and calls without
source stay mocked); IEFBR14, IEBGENER / ICEGENER and simple SORTs are
emulated; `COND=` and `IF` use the real return codes. Every dataset the job
wrote is compared with the file of the same name in `--expected`. A step it
cannot run exactly stops the job as a gap. Exit 0 passed / recorded, 1
failed, 3 incomplete.

| Flag | Default | Meaning |
|---|---|---|
| `--src DIR` (repeatable) | the JCL's folder | Where the steps' COBOL sources are. |
| `--data DIR` | required | Input datasets, one file per dataset name. |
| `--expected DIR` | none | Expected datasets. |
| `--record` | off | Write the outputs to `--expected` instead of comparing. |
| `--generate-inputs` | off | Generate a missing input dataset from the reading program's FD layout (written to `--data`). |
| `--rows N` | 10 | Records per generated input. |
| `--copybook-path DIR` (repeatable) | config | Copybook folders. |
| `--proclib DIR` (repeatable) | none | PROC libraries. |
| `--ddl PATH` (repeatable) | none | DB2 DDL file or folder (`.sql`/`.ddl`) for real SQLite-backed DB2 shared across steps (`DB2.<TABLE>.json` snapshots in `--expected`). |
| `--db-seed PATH` (repeatable) | none | Initial DB2 seed file or folder (`.json`/`.csv`) loaded before step 1 (requires `--ddl`). |
| `--dbd PATH` (repeatable) | none | IMS DBD file or folder (`.dbd`) for real DL/I execution in `DFSRRC00` batch steps (`IMS.<DBD>.seg` snapshots in `--expected`). |
| `--psb PATH` (repeatable) | none | IMS PSB file or folder (`.psb`) for real DL/I execution in `DFSRRC00` batch steps. |
| `--ims-data PATH` (repeatable) | none | Initial IMS database segment file or folder (`<DBD>.seg`) loaded before step 1 (requires `--dbd`). |
| `--seed N` | 0 | Seed for generated values. |
| `--timeout S` | 60 | Seconds one step may run. |
| `--json-report FILE` | none | The job report: steps (status, RC), datasets (same / differs / missing / recorded), gaps. |
| `--work-dir DIR` / `--keep` | temp / off | Where the run's datasets and step suites go; keep them. |
| `--trace DIR` | none | Record what executed, as `app run --trace` does for its one job. |
| `--signs native\|mainframe` | `native` | How signed DISPLAY fields keep their sign in the job's data; see `run --signs`. |
| `--allow-degraded` | off | On unsupported SORT/IEBGENER control cards, copy input through instead of refusing, downgrading the run's trust verdict to `degraded` and naming every degraded step. |

## `lu mock app init` / `lu mock app run`

```bash
lu mock app init [ROOT]          # writes ROOT/app.toml
lu mock app run --record         # records every job's datasets
lu mock app run                  # compares a later run
```

A whole batch application module, not one job. `app init` finds every job,
PROC/INCLUDE library, COBOL source and copybook folder under ROOT, reads
each job with lu jcl (PROCs, INCLUDEs, symbols, GDG generations), orders
the jobs so a job runs after every job that writes a dataset it reads (and a
job that deletes one after every job that uses it: lu jcl's lineage
rules), lists the datasets that come from outside the module (and writes each one
that has no file in the inputs folder yet from lu cobol's fixture
scenarios for the program that reads it first: both arms of each IF it
tests on its input, the values either side of each comparison, the
smallest and largest values, plus random records; `generate = "scenarios"`
in `app.toml`), and writes one editable `app.toml`: the jobs in run order, the outside inputs, per program
its DB2 tables and the body of each SQL / CICS / DLI / CALL / MQ / ACCEPT
mock (the generated placeholders; edit them to give DB2 or a called program
the answers you want), and a `[[stub]]` per step program with no source
(each output DD `copy DD [DD ...]`, `empty` or `file PATH`, and an `rc`).
A SORT / IEBGENER step the run cannot emulate (no SYSIN, control cards in a
dataset) gets a `steps_only` stub that copies its input.

`app run` runs the jobs in that order through one catalog of datasets, each
job as `lu mock job` runs it, with the app's mocks and stubs.
`--record` writes each job's datasets to `expected/<JOB>/` and generates
the missing outside inputs into the inputs folder (from the reading
program's layout, or numbered lines for a utility or stub), so later runs
read the same records. A later run compares and names the first job that
did not pass. Exit 0 passed / recorded, 1 failed, 3 incomplete (a gap).

| Flag | Default | Meaning |
|---|---|---|
| `init --jcl DIR` / `--src DIR` / `--copybook-path DIR` / `--proclib DIR` (repeatable) | found under ROOT | Override what the walk finds. A JCL member with no JOB card is a PROC/INCLUDE member: its folder is a PROC library. |
| `init --ddl PATH` / `--db-seed PATH` / `--dbd PATH` / `--psb PATH` / `--ims-data PATH` (repeatable) | DDL/DBD/PSB found under ROOT | Real DB2 DDL/seed and IMS DBD/PSB/segment paths written to `[app]`, enabling persistent SQLite DB2 and DL/I databases carried across jobs and feeding DB2/IMS read-write lineage into job ordering. |
| `init --inputs DIR` | `app/inputs` | The outside datasets, one file per dataset name. |
| `init --expected DIR` | `app/expected` | Where `run --record` writes. |
| `init --rows N` / `--seed N` | 10 / 0 | Generated input records; seed for generated values and mocks. |
| `init --no-mocks` | off | Skip generating each program's mock bodies (the run then uses the generated placeholders) and the scenario inputs. |
| `init --random-inputs` | off | Do not write the outside datasets from lu cobol's scenarios; `run --record` then generates random records from the layout. Run `init` with a change in place so the scenarios cover the changed program's branches. |
| `init --no-probes` | off | Do not write probe records for programs that read a dataset made inside the module (lu cobol scenarios for the program, in `app/probes/`, appended to what it reads in every run so later-stage guards are exercised). |
| `init --order JOB,JOB,...` | job dependency order | Run these jobs in this order (repeatable; a job named twice runs twice, its second run's outputs under `expected/<JOB>.2/`). Written to `[app] order`. |
| `init --scheduler FILE` | none | Read-only batch scheduler export (Control-M XML, CA-7, TWS/IWS) used to derive job run order automatically when `--order` is not given. |
| `init --scheduler-format auto\|controlm\|ca7\|tws` | `auto` | Format of `--scheduler` file (default: auto-detect). |
| `init --data DIR` | none | Folder of real data files, one per dataset name (repeatable). Each outside dataset with a file of its name there is copied into the inputs folder (`generate = "file"`) instead of being generated. With the reading program's record layout, an EBCDIC file is decoded field by field (`COMP-3`, `COMP`, signed zoned) and written for GnuCOBOL; a decode error, trailing bytes or a record with several `REDEFINES` views writes nothing and says why (set `view = "NAME"` on the dataset's `[[input]]` and run `init --force` again with the same `--data` options: without `--data` nothing is brought in). An ASCII text file of lines is kept as it is, with CRLF line ends written as LF. Under `signs = "mainframe"` a file that arrives in GnuCOBOL's sign form is rewritten in the mainframe's. With no layout, an EBCDIC file is converted as text, and one with packed or binary fields does not convert. PII fields found are named in a note. |
| `init --signs native\|mainframe` | `native`, or `mainframe` when the `--data` files are EBCDIC or mainframe-signed | How signed DISPLAY fields keep their sign in the module's data, written to `[app] signs`; every COBOL step runs with `run --signs` of the same. Left out, real mainframe data selects `mainframe` (a note says so, and files copied in GnuCOBOL's form are rewritten to match); `--signs native` keeps `native`. |
| `init --mask-pii` | off | Redact the PII fields found (SSN, card number, email, date of birth, name) in `--data` files and in generated key-linked inputs. A file's `RECORD KEY` and the fields other files look records up by are left as they are, so files still match. A file with no record layout is not brought in at all (it cannot be masked). With `--force`, the files an earlier `init` brought in from `--data` are converted again, masked; a file you put in the inputs folder yourself, or changed after `init` wrote it, is never rewritten or removed (`init` records a `sha256` of each file it writes in app.toml and only touches a file that still matches). An unmasked copy `init` made whose source is no longer in `--data` is removed, with a note. Without `--data`, `init --force --mask-pii` stops with an error while an unmasked copy `init` made remains: repeat the `--data` options so it can be masked. When the inputs folder also holds a file of the same name in another case that `init` did not write, neither file is touched and a note says so. |
| `init --subset N` | all records | Keep at most N records of each `--data` file other files look up, and of a file that looks others up only the records whose keys are still there. Only files this run brought in are cut; records that a file already in the inputs folder looks up are kept beyond N. When the repository scan that finds the links fails, no file is cut and a note says so. |
| `init -o FILE` / `--force` | `ROOT/app.toml` / off | Where to write; replace an existing file. |
| `run --record` | off | Record instead of compare. |
| `run --job NAME` (repeatable) | all | Run only these jobs. |
| `run --json-report FILE` | none | The app report: every job's report, `first_failure`, generated inputs. |
| `run --work-dir DIR` / `--keep` | temp / off | Where the catalog and step suites go; keep them. |
| `run --trace DIR` | none | Record what executed: `DIR/index.html` links each COBOL program's source with the lines that ran marked (like a coverage report), `DIR/path.md` is the path to read (every step in order, then each program's loop routes and how many passes took each), `DIR/path.json` lists the steps, and each COBOL step writes its statement trace and coverage under `DIR/<JOB>/`. |
| `run --allow-degraded` | off | Allow unsupported utility steps (such as unemulated SORT cards) to copy input through instead of failing closed; downgrades `trust_verdict`. |
| `run -q` / `--quiet` | off | Do not print each job as it starts. |

## `lu mock app diff`

```bash
lu mock app diff [ROOT] [--base REF]   # datasets an uncommitted change makes differ
lu mock app diff --hook                # Claude Code UserPromptSubmit hook (stdin event)
```

The `init`, `run --record` without the change, `run` with it recipe as
one command that never touches the work tree: it copies the git work tree
to a scratch folder, maps the module there with the change in place (or
uses the checkout's own `app.toml`), checks the base revision's tracked
files out in a second copy (`app.toml` and the generated inputs are
untracked, so both runs read the same ones), records there and compares
the changed copy against it. It prints each catalogued dataset that
differs (a GDG by its base name) first, then which jobs it ran, then every
step that did not run, marked as failing in both runs or in one. It runs
only the jobs the change can reach: the ones that run, copy or name a
changed member, the jobs that share a dataset one of those writes, and
the jobs that feed them. In a checkout of hundreds of jobs that is
usually a handful; `--all-jobs` runs every job. A dataset differs when the last job
that writes it leaves it different: one that a job changes and a later
job writes back as it was is listed apart, as "not in that list" (JSON:
`restored`). Exit 0 ran, 2 a problem (no git, no change, no job).

As a hook (the cobol-testing plugin's `UserPromptSubmit` entry) it runs
only when the prompt says "dataset" or "DSN" and a tracked COBOL,
copybook or JCL member differs from HEAD, and hands Claude the result; a
comma-separated list of three or more of the checkout's job names in the
prompt (`A, B, C`) sets the run order. The answer is cached under the git
dir by base commit, diff and order, so later prompts on the same change
reuse it. `LUCILLE_MOCK_APP_DIFF_HOOK=off` turns it off. When the run is
not finished after 120 seconds (`LUCILLE_HOOK_BUDGET` sets another number
of seconds, `off` none) the hook says so and names the command to run,
instead of holding the prompt.

| Flag | Default | Meaning |
|---|---|---|
| `ROOT` (positional) | `.` | The module's folder, inside a git work tree. |
| `--base REF` | `HEAD` | The revision to compare with. |
| `--inputs DIR` | first of `app/inputs`, `data`, `inputs` | The outside datasets, when there is no `app.toml`. |
| `--order JOB,JOB,...` | dependency order | Run order, when there is no `app.toml` (repeatable). |
| `--all-jobs` | off | Run every job, not only the jobs the change can reach. |
| `--json` | off | Print the result as JSON. |
| `--hook` | off | Read a UserPromptSubmit event on stdin; print `additionalContext` or nothing. |
| `--work-dir DIR` / `--keep` | temp / off | Where the scratch copies go; keep them. |
| `-q` / `--quiet` | off | No progress lines. |

## `lu mock datasets`

```bash
lu mock datasets jcl/                      # every dataset the jobs read, by DSN
lu mock datasets jcl/NIGHTLY.jcl -o data   # one job
lu mock datasets src/CUSTAMT.cbl           # every file the program reads, by DD
```

Writes the input datasets a JCL job (or a folder of jobs) or a COBOL
program needs, with records built from the copybooks that map each file.
For JCL: every dataset the jobs read and none of them writes, named by its
DSN, from the record layout of the COBOL program that reads it first
(PROCs, INCLUDEs, IMS `DFSRRC00` and TSO launchers followed); numbered
lines when a utility or a program with no source reads it first. For a
program: every sequential file it reads, named by the DD its ASSIGN names.
Records come from lu cobol's fixture scenarios (`generate --scenarios
all --real-files`: both arms of each IF on the input, boundary values, and
random happy-path records). Exit 0 written, 1 nothing written, 2 bad
arguments.

| Flag | Default | Meaning |
|---|---|---|
| `-o DIR` / `--output DIR` | `datasets` | Folder to write into. |
| `--root DIR` | `.` | Where the programs, copybooks and PROCs the JCL needs are found. |
| `--src DIR` / `--copybook-path DIR` / `--proclib DIR` (repeatable) | found under `--root` | Override what the walk finds. |
| `--rows N` / `--seed N` | 10 / 0 | Records per scenario; seed for generated values. |
| `--random` | off | Only random records from the layout, no branch scenarios. |
| `--force` | off | Replace files already there. |

## `lu mock screens`

```bash
lu mock screens signon.screens                 # run the scenario
lu mock screens signon.screens --show-screens  # with the screen of every turn
```

Runs one user session at a CICS or IMS terminal against the real compiled
programs: what the user types, the key pressed, what the screen must show
next. Nothing is mocked; a CICS session answers the programs' `EXEC CICS`
commands and keeps the screen, the COMMAREA and the files across turns,
`XCTL`, `LINK` and `RETURN TRANSID` (an abend or `SYNCPOINT ROLLBACK` backs
out what the CSD makes recoverable). With `MFS`, `PSB` and `DBD` lines the
session is an IMS terminal instead: transactions come from `TRANSACTION`
lines or an IMS system definition (`APPLCTN`/`TRANSACT`), `DATABASE <dbd>
FROM <file>` loads the DL/I databases, the screen follows the MFS MID and
MOD, and `CALL 'CBLTDLI'` is answered by an IMS session that keeps the
databases, the conversation's SPA and the message queue, and backs out an
abended transaction. Use `screens` to check that online programs work
together; use `lu mock run` for one program and one turn.

The `.screens` file: `SCREENS "<name>"`, then setup lines (`PROGRAMS`,
`COPYBOOKS`, `MAPS` folders, `RESOURCES "<csd>"` or `TRANSACTION <t> RUNS
<program>`, `FILE <name> FROM "<path>" RECORD <length> KEY <position>
<length> [FIXED|LINES]`, `TESTDATA "<folder>"` for the folder `lu testdata
--encoding ascii` wrote (every CICS file whose CSD DSNAME is one of its
datasets takes its records from it, an alternate index path read from its base
cluster by the alternate key), or `MFS`/`PSB`/`DBD`/`DATABASE` for IMS, and
`START <transaction>`), then `TURN "<name>"` blocks with
`TYPE "<text>" INTO <field>`, `PRESS <key>` and `EXPECT MAP | FIELD <f> [NOT]
TO BE|CONTAIN "<text>" | SCREEN ... | PROGRAMS ... | NEXT TRANSACTION <t> |
NO NEXT TRANSACTION | ABEND <code> | NO ABEND`. Paths are relative to the file.
An abend no `EXPECT ABEND <code>` line expects fails its turn.

| Option | Default | Meaning |
|---|---|---|
| `--copybook-path DIR` (repeatable) | the file's COPYBOOKS, else config | More copybook folders. |
| `--show-screens` | off | Print the screen at the end of every turn (a failed turn always does). |
| `--signs native\|mainframe` | `native` | `mainframe` when the FILE records are transcoded z/OS data. |
| `--timeout S` | 30 | Seconds one program may run. |
| `--save-data DIR` | off | After the run, write the TESTDATA folder to DIR with the files the scenario changed as it left them (needs a TESTDATA line; not the folder itself). |
| `--keep-sandbox` | off | Keep the instrumented sources and binaries. |
| `--format text\|json` / `--json` | text | The result as JSON: turns, checks, programs, screens. |

Exit 0 every turn passed; 1 a check failed, or something could not run as
CICS/IMS would (listed under `problems:`: a command not emulated, a failure with
no RESP, a file with no FILE line, a program that cannot be built); 2 the
file is missing or cannot be read.

## `lu mcp`

```bash
lu mcp --root .            # stdio MCP server: lu cobol's tools + the runners
lu mcp --root . --no-mock  # lu cobol's tools only
```

One server for every language. With the mock runners on (the default) it
also serves 18 mock tools (`run_tests`, `affected_tests`, `init_tests`,
`run_job`, `app_init`, `app_run`, `generate_datasets`, `lint_tests`,
`generate_tests`, `test_dependencies`, `list_suites`, `mutate_tests`,
`test_report`, `carve_tests`, `explain_code`, `check_setup`, `app_diff`,
`run_screens`), each a child `lu mock` run in `--root`. Needs lucille's
`[mcp]` extra.

| Flag | Default | What it does |
|---|---|---|
| `--root` | `.` | The folder the tools run in; paths outside it are refused. |
| `--tools` | `auto` | Which COBOL tools to serve (`auto`, `all`, groups or names). |
| `--no-mock` | off | Leave out the lu mock runners. |
| `--timeout` | `1800` | Seconds one runner call may run. |

## Options quick-reference table

| Subcommand | Needs GnuCOBOL? | Key options |
|---|---|---|
| `setup` | yes (unless `--check`) | `--rebuild`, `--check`, `--json` |
| `init` | yes (degrades) | `-o`, `--name`, `--seed`, `--scenarios`, `--copybook-path`, `--force` |
| `generate` | no | `-o`, `--name`, `--force`, `--fill`, `--copybook-path`, `--with-data`, `--per-paragraph`, `--fixtures`, `--seed`, `--scenarios`, `--rows`, `--placeholder`, `--real`, `--real-files`, `--real-file`, `--json` |
| `fixtures` | no | `--scenarios`, `--seed`, `--rows`, `--copybook-path` |
| `run` | yes | `--cut`, `--junit-xml`, `--json-report`, `--json`, `--case`, `--tag`, `--copybook-path`, `--keep-sandbox`, `--verbose`, `--coverage[-out\|-json\|-fail-under]`, `--trace[-json]`, `--timeout`, `--record-expectations`, `--record-baseline`, `--baseline[-json]`, `--branch-coverage`, `--boundary-coverage[-fail-under]`, `--signs` |
| `debug` | yes | `--cut`, `--case`, `--copybook-path`, `--dap-stdio` |
| `lint` | no | `--cut`, `--copybook-path`, `--case`, `--tag`, `--json` |
| `mutate` | yes (unless `--list`) | `--cut`, `--copybook-path`, `--list`, `--timeout`, `-j/--jobs`, `--no-coverage-gate`, `--json-report`, `--fail-under` |
| `suites` | no | `--name`, `--cases`, `--json` |
| `affected` | yes (unless `--list`) | `--since`, `--hook`, `--list`, `--run`, `--watch`, `--interval`, `--no-baseline`, `--max-suites`, `--timeout`, `--copybook-path`, `--json` |
| `collect` | no | `--cut`, `--json`, `--boundaries`, `--copybook-path` |
| `dependencies` | no | `--copybook-path`, `--extra-copybook-path`, `--json` |
| `explain` | no | `--list`, `--json` |
| `dashboard` | read-only probe | `--port`, `--no-browser`, `--reports-dir` |
| `doctor` | read-only probe | `--json` |
| `export` | no | `--cut`, `-o`, `--copybook-path`, `--case`, `--tag` |
| `report` | only with `--execute`/`--mutate` | `--cut`, `-o`, `--json-report`, `--execute`, `--mutate`, `--rerun`, `--run-json`, `--coverage-json`, `--mutation-json`, `--journal`, `--scenarios`, `--seed`, `--timeout`, `--mutation-threshold`, `--mainframe-output`, `--copybook-path` |
| `journal` | no | `--cut`, `--file`, `--step`, `--summary`, `--from`, `--status`, `--command`, `--decision` |
| `clean` | no | `--all`, `--cache`, `--dry-run` |
| `carve` | no | `--trace`, `--trace-dir`, `--boundaries`, `-o`, `--max-inline-rows`, `--copybook-path`, `--force`, `--json` |
| `runner` | yes (native GnuCOBOL) | `--url`, `--token-env`, `--name`, `--once`, `--poll-interval`, `--suite-timeout`, `--work-dir`, `--keep`, `--log-file`, `--log-format`, `--log-level` |
| `job` | yes | `--src`, `--data`, `--expected`, `--record`, `--generate-inputs`, `--rows`, `--copybook-path`, `--proclib`, `--seed`, `--timeout`, `--json-report`, `--work-dir`, `--keep`, `--trace`, `--signs`, `--allow-degraded` |
| `app init` | no (generates mocks) | `--jcl`, `--src`, `--copybook-path`, `--proclib`, `--inputs`, `--expected`, `--rows`, `--seed`, `--no-mocks`, `--random-inputs`, `--no-probes`, `--order`, `--scheduler`, `--scheduler-format`, `--data`, `--signs`, `--mask-pii`, `--subset`, `-o`, `--force` |
| `datasets` | no | `-o`, `--root`, `--src`, `--copybook-path`, `--proclib`, `--rows`, `--seed`, `--random`, `--force` |
| `screens` | yes | `--copybook-path`, `--show-screens`, `--signs`, `--timeout`, `--save-data`, `--keep-sandbox`, `--format` |
| `lu mcp` | per tool | `--root`, `--tools`, `--no-mock`, `--timeout` |
| `app run` | yes | `--record`, `--job`, `--json-report`, `--work-dir`, `--keep`, `--trace`, `--allow-degraded`, `--quiet` |
| `app diff` | yes | `--base`, `--inputs`, `--order`, `--all-jobs`, `--json`, `--hook`, `--work-dir`, `--keep`, `--quiet` |
| `skills install` | no | `--project`, `--target`, `--force`, `--skill` |
| `skills plugin` | no | `--force` |
| `skills mode` | no | `--set`, `--json` |
