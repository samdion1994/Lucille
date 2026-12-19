# lu mock

**lu mock** is a unit-test framework for COBOL. Point it at a `.cbl`
program and a `.cut` test file, and it mocks the program's external
boundaries — subprogram `CALL`s (including MQ), file I/O
(`OPEN`/`READ`/`WRITE`/...), `EXEC SQL`, `EXEC CICS`, `EXEC DLI`, and
console `ACCEPT` — compiles the instrumented copy with real GnuCOBOL,
runs it, and reports pass/fail. No mainframe, CICS region, or DB2
instance required.

It exists because static analysis alone can tell you what a COBOL
program *might* do, but not whether it actually behaves correctly.
lu mock closes that gap by compiling and running the real program,
with only its external calls and I/O swapped out for something you
control.

The original concept — mocking a COBOL program's boundaries to unit-test
it in isolation — was taken from [cobol-check](https://github.com/openmainframeproject/cobol-check).
lu mock is a total rebuild from scratch, not a fork or port: different
language (Python, not Java), different architecture (source-to-source
splicing plus a native or containerized GnuCOBOL toolchain, not cobol-check's own
approach), and a different boundary model (file I/O, `EXEC SQL`/`CICS`/`DLI`,
dynamic `CALL`, internal flow targets). Only the general idea carried
over.

For deep internals (DSL grammar, splicer, runtime, refusal rules), see
the [OKF knowledge bundle](../../../.okf/mock/index.md) — start there before making
non-trivial changes. Design records, audits and their current status are
indexed in [design/mock/index.md](../../../design/mock/index.md).

## Installation

### As a CLI tool

lu mock is part of the `lucille` distribution (Python 3.11+, AGPL-3.0-or-later).

1. Install [uv](https://docs.astral.sh/uv/getting-started/installation/).

```bash
uv tool install "lucille[mcp] @ git+https://github.com/samdion1994/Lucille#subdirectory=packages/lucille"
```

Upgrade by running the same command with `--force`; remove with
`uv tool uninstall lucille`. Standalone single-file binaries for Linux,
macOS, and Windows are also attached to
[GitHub Releases](https://github.com/samdion1994/Lucille/releases).

`lu mock run` compiles with GnuCOBOL on your machine. Install
GnuCOBOL 3.2 or later yourself so `cobc` is on PATH (on macOS
`brew install gnucobol` plus Xcode's command line tools; on Linux your
distribution's package if it is 3.2, plus `gcc`), then run
`lu mock setup` once to check it. The download is not available yet:
`lu mock setup` is built to fetch a pinned GnuCOBOL 3.2 on Linux x64/arm64
and Windows into the lucille toolchains folder (`lu cache info` shows
where), but this lucille pins no build yet, so it tells you to install one
instead. Ubuntu 24.04's `gnucobol` package is 3.1 and is refused. The
VS Code extension points the CLI at the GnuCOBOL it bundles with
`LUCILLE_MOCK_GNUCOBOL_HOME`, which wins over a `cobc` on PATH.

`LUCILLE_MOCK_TOOLCHAIN=docker` compiles and runs inside a hardened
GnuCOBOL container instead (needs a running Docker daemon; `lu mock
setup` then builds it), the better choice for CI or for test suites you
did not write. See [runtime](../../../.okf/mock/runtime.md#native-toolchain).

### Contributing (local dev setup)

```bash
uv sync --all-packages     # at the repository root: the workspace venv
cd packages/lucille
lu mock setup              # checks native GnuCOBOL (or builds the Docker container with LUCILLE_MOCK_TOOLCHAIN=docker)
python -m pytest tests/mock/unit -n auto --no-cov
```

`tests/mock/integration/` additionally needs a working GnuCOBOL toolchain
(native GnuCOBOL 3.2+ or a reachable Docker daemon) and is skipped
automatically if neither is available.

## AI assistant skills

For the whole picture (setting up Claude Code with both plugins and their
hooks, Cursor, Copilot and Codex through `lu mcp`, which command an
agent should run for which question, workflows, and benchmark results), see
the guide [Using AI coding agents with lu cobol, lu jcl and
lu mock](../../../design/cobol/ai-agents.md).

lu mock ships five [Claude Code](https://claude.com/claude-code) skills,
also packaged as the `cobol-testing` plugin:

| Skill | What it teaches the assistant |
|---|---|
| `cobol-test` | The whole job: understand the program, plan one test per business-rule arm, write assertions labelled `INTENT` (from a rule) or `CHARACTERIZATION` (from a run), run and mutation-test the suite, and hand over an HTML report. Start here. |
| `lucille-mock` | The `.cut` DSL, every CLI flag, the paragraph-first loop. |
| `cobol-analysis` | Which lu cobol analyzer answers which question. |
| `lucille-mock-setup` | Set a repository and VS Code workspace up for lu mock and its VS Code extension: finds the programs and copybooks, asks for what it cannot work out (copybook folders, source and test folders, toolchain, AI mode), writes `lucille.toml` and `.vscode/settings.json`, and checks every program's copybooks resolve. Ask "set this repo up for lu mock". |
| `lucille-floorplan` | Build and serve the interactive floorplan map of the checkout. |

Install as a plugin (Claude Code), from GitHub:

```
/plugin marketplace add samdion1994/Lucille
/plugin install cobol-testing@lucille
```

from a local clone of this repository (no network needed):

```
/plugin marketplace add /path/to/lucille
/plugin install cobol-testing@lucille
```

or from an installed lucille, with no clone at all:

```bash
lu mock skills plugin            # writes <plugins>/claude-plugin and prints the path
```
```
/plugin marketplace add <plugins>/claude-plugin
/plugin install cobol-testing@lucille-local
```

(`<plugins>` is the plugins folder `lu cache info` lists, for example
`~/.cache/lucille/plugins` on Linux; `claude --plugin-dir
<plugins>/claude-plugin/cobol-testing` loads it
for a single session instead.) Or copy the skills with the CLI:

```bash
lu mock skills install            # all five, into ~/.claude/skills/
lu mock skills install --project  # into ./.claude/skills/ for the team
lu mock skills install --skill cobol-test
lu mock skills install --target copilot  # GitHub Copilot: ~/.copilot/skills/
lu mock skills install --target copilot --project  # ./.github/skills/
```

The skills are standard [Agent Skills](https://github.com/agentskills/agentskills),
so GitHub Copilot (CLI, cloud agent, and agent mode in VS Code and
JetBrains) uses the same files as Claude Code. `lu mock dashboard`
verifies and installs them for either assistant.

Then ask the assistant to "test ORDRPROC.cbl". It finishes with:

```bash
lu mock report ORDRPROC.cbl --cut ORDRPROC.cut --execute --mutate
```

which writes `.lucille/ORDRPROC.report.html`: a summary, what needs attention
(suspected bugs, missing assertions, untested paragraphs, GnuCOBOL vs IBM
dialect risks), every test case with its verification level (L0 static to
L3 dialect-checked), and a numbered account of every step, including the
assistant's own decisions recorded with `lu mock journal`.

### Any MCP client (Cursor, Copilot, Codex)

`lu mcp` serves the runners as MCP tools, on the same server as
lucille cobol's own analysis tools (`value_reach`, `change_scope`,
`check_changes`, `unused_code`, `ask`, ...), so an agent outside Claude Code
can both question the code and prove a change by running it:

```bash
pip install "lucille[mcp] @ git+https://github.com/samdion1994/Lucille#subdirectory=packages/lucille"
```

```json
{"mcpServers": {"lucille": {"command": "lu", "args": ["mcp", "--root", "."]}}}
```

| Tool | Runs |
|---|---|
| `affected_tests` | every `.cut` suite a change can break; only the cases that now fail and did not at `since` (default HEAD) |
| `run_tests` | one suite, or every suite under the root (with optional coverage, branch coverage, trace, signs) |
| `init_tests` | a first suite for a program, with recorded expected values |
| `lint_tests` / `generate_tests` / `list_suites` / `test_dependencies` | static suite checks, scaffolding, suite discovery, and program boundary dependencies |
| `mutate_tests` / `test_report` / `carve_tests` | mutation testing, HTML report generation, and carving standalone `.cut` suites from recorded traces |
| `run_job` | one JCL job end to end, its datasets compared |
| `app_init` / `app_run` / `app_diff` | a whole batch application: map it, record once, compare later runs, or diff working-tree changes against a git base |
| `run_screens` | a CICS or IMS terminal session end to end from a `.screens` file |
| `generate_datasets` | the input datasets a program or job reads, from its copybooks |
| `explain_code` / `check_setup` | refusal-code explanations and toolchain readiness checks |

`--tools none` serves lucille mock's tools alone; `--tools all` offers
every lu cobol tool, and `--no-mock` omits the lucille mock runners. Codex:
the same command and args under `[mcp_servers.lucille]` in
`~/.codex/config.toml`.

**What the agent can run.** The runners compile and execute COBOL, and by
default (`LUCILLE_MOCK_TOOLCHAIN=auto`) they do it with the native GnuCOBOL
toolchain: the compiled tests run as you, on your machine, with your files
and network, and only a timeout as a guard. Serving `lu mcp` in a
checkout therefore lets the agent compile and run that checkout's programs
and `.cut` suites without asking each time. That is deliberate (native is
the default for MCP runs as well as for the CLI) and is the same trust as
running `cobc -x && ./prog` there yourself. For a repository you do not
trust, start the server with `LUCILLE_MOCK_TOOLCHAIN=docker` in its
environment (in the client's `"env"` block), so every run happens in the
hardened container.

### How much it checks in with you

The same skill runs in one of three modes, depending on how closely you
want to be involved while it builds a suite:

```bash
lu mock skills mode                     # which mode this project is in
lu mock skills mode --set hands-off     # persist it as ai_mode in lucille.toml
```

| Mode | What you get |
|---|---|
| `hands-on` | It proposes and waits for a yes before each change. Read-only analysis runs freely; anything that writes a file or runs your program asks first. |
| `guided` | **Default.** It narrates each step and stops at the decisions that matter — overwriting a test file you wrote, picking a `--scenarios` mode, moving to end-to-end cases, parking a failing paragraph. |
| `hands-off` | It runs the whole workflow and reports once at the end: every paragraph's verdict, what it decided alone and why, and what it parked. |

A mode only changes how often it checks in. In every mode, including
`hands-off`, it still never edits the COBOL program under test, never
overwrites a `.cut` file containing cases it didn't write, and never
turns a suspected bug in your program into a passing assertion — that
gets reported with both values, not quietly asserted.

## Example & usage

A `.cut` file mocks a program's boundaries and asserts on the result:

```
TESTSUITE "INVUPDT all boundary categories"

TESTCASE "totals two records then updates and notifies"
    MOCK OPEN INV-FILE
    END-MOCK
    MOCK READ INV-FILE
        IF UT-READ-INV-FILE-TALLY > 2
            MOVE "Y" TO WS-EOF
        ELSE
            MOVE 5 TO INV-QTY
        END-IF
    END-MOCK
    MOCK SQL "UPDATE INVENTORY"
        MOVE 0 TO SQLCODE
    END-MOCK
    PERFORM MAIN-PROCESS
    EXPECT WS-TOTAL-QTY TO BE 10
    VERIFY READ INV-FILE WAS PERFORMED 3 TIMES
```

Run it:

```bash
lu mock generate ORDRPROC.cbl                   # scaffold a starter .cut
lu mock generate ORDRPROC.cbl --with-data --seed 7 --scenarios all
                                                   # scaffold with real generated
                                                   # data + EXPECT/VERIFY per scenario,
                                                   # via lucille cobol's ProgramFixtureGenerator
lu mock run ORDRPROC.cbl --cut ORDRPROC.cut      # compile, run, report
lu mock lint ORDRPROC.cbl --cut ORDRPROC.cut     # static checks only, no GnuCOBOL needed
lu mock run ORDRPROC.cbl --cut ORDRPROC.cut --json  # one JSON document on stdout
                                                   # (lint and generate take --json too)
```

The full DSL — `MOCK CALL`/`PARAGRAPH`/`SECTION`, `VERIFY` (call counts,
and call order with `WAS CALLED BEFORE|AFTER`), `PROVIDER`
data tables, JUnit-style `BEFORE-ALL`/`BEFORE-EACH`/`AFTER-EACH`/`AFTER-ALL`
hooks, `FILE-STATUS IS`, `ROWS` (one response per call for `SQL`/`READ`/`RETURN`/`CALL`/`MQ`/`DLI`,
inline or `FROM CSV "<file>"`) — is documented in [`.okf/mock/dsl.md`](../../../.okf/mock/dsl.md).
`run --boundary-coverage FILE` reports which of the program's boundaries
the suite reached and which a `VERIFY` pins.

For a complete, example-driven walkthrough of every CLI flag and every
`.cut` directive in one place, see the
[options reference](../../../design/mock/options-reference.md).

### Worked examples

Each pairs a `.cbl` with a `.cut` (or scenario/JCL) and its own README. Start with
[`examples/mock/ordrproc/`](../../../examples/mock/ordrproc/) (one static `CALL`) or
[`examples/mock/invupdt/`](../../../examples/mock/invupdt/) (every boundary category); the
rest each add one distinctive feature.

| Example | Demonstrates |
|---------|--------------|
| [`examples/mock/ordrproc/`](../../../examples/mock/ordrproc/) | Smallest possible teaching example: one static `CALL`, `CAPTURE ARG` |
| [`examples/mock/invupdt/`](../../../examples/mock/invupdt/) | Every boundary category in one program (file I/O, `EXEC SQL`, MQ, `ACCEPT`), tally-driven EOF |
| [`examples/mock/custinq/`](../../../examples/mock/custinq/) | `EXEC CICS` (`READ`/`RETURN`), `GOBACK` neutralization |
| [`examples/mock/claimseg/`](../../../examples/mock/claimseg/) | Raw `EXEC DLI` (`GU`/`ISRT`) |
| [`examples/mock/raterte/`](../../../examples/mock/raterte/) | Dynamic `CALL` through an identifier, one mock covering multiple runtime targets |
| [`examples/mock/cpyproc/`](../../../examples/mock/cpyproc/) | Procedure-division `COPY` paragraph tested directly and mocked via `MOCK PARAGRAPH` |
| [`examples/mock/paymod/`](../../../examples/mock/paymod/) | A load module tested as one unit: `USE REAL CALL` links the real subprogram, whose own EXEC SQL the suite mocks |
| [`examples/mock/ordmod/`](../../../examples/mock/ordmod/) | A batch load module with three real subprograms: DB2, MQ and a log file inside them, one subprogram CALLed by another |
| [`examples/mock/imsmod/`](../../../examples/mock/imsmod/) | An IMS transaction (GU/ISRT on the I/O PCB) with two real subprograms: one reads DB2, the other a file |
| [`examples/mock/flowmock/`](../../../examples/mock/flowmock/) | Internal flow-target mocks (`MOCK PARAGRAPH` / `MOCK SECTION`) |
| [`examples/mock/taxfile/`](../../../examples/mock/taxfile/) | `BEFORE-EACH` shared mocks with per-case overrides, `FILE-STATUS IS` |
| [`examples/mock/custprog/`](../../../examples/mock/custprog/) | `MOCK SQL ... ROWS` cursor-fetch sugar, DCLGEN-style copybook includes |
| [`examples/mock/fixtures/`](../../../examples/mock/fixtures/) | Golden `generate --fixtures` workflow consuming a `lucille.cobol` `FixtureBundle` JSON |
| [`examples/mock/statelkup/`](../../../examples/mock/statelkup/) | `PROVIDER`/`HEADER`/`ROW` parameterized test cases |
| [`examples/mock/regnavg/`](../../../examples/mock/regnavg/) | 2-D `OCCURS` tables, `REDEFINES`, `DIVIDE ... GIVING ... ROUNDED`, `run --trace` |
| [`examples/mock/real-world/`](../../../examples/mock/real-world/) | Seventeen business-flavored programs (IMS DL/I, IMS BMP/DBB, IMS MPP, IBM MQ, DB2 batch) plus `--coverage` |
| [`examples/mock/nist-cobol85/`](../../../examples/mock/nist-cobol85/) | Static `CALL` against real, unmodified NIST COBOL-85 validation-suite programs |
| [`examples/mock/appflow/`](../../../examples/mock/appflow/) | A two-job application run with `lu mock app`: jobs ordered by the datasets they hand each other, a DB2 SELECT and a CALL mocked from `app.toml`, a program with no source stubbed, a SORT through a PROC |
| [`examples/mock/jobflow/`](../../../examples/mock/jobflow/) | A whole JCL job run end to end with `lu mock job`: IEFBR14, a COBOL extract on real files with DB2 mocked, a SORT, a report step, `COND=` on the real return code |
| [`examples/mock/screens/`](../../../examples/mock/screens/) | End-to-end CICS terminal session (`lu mock screens`) across two programs (`XCTL`, BMS maps, keyed file) |
| [`examples/mock/ims-screens/`](../../../examples/mock/ims-screens/) | End-to-end IMS terminal session (`lu mock screens`) with MFS screens, DL/I database, alternate-PCB switch, and SPA conversation |
| [`examples/mock/carddemo-screens/`](../../../examples/mock/carddemo-screens/) | Eight `lu mock screens` scenarios covering all 17 online CICS programs of AWS CardDemo |
| [`examples/mock/carddemo-whole-app/`](../../../examples/mock/carddemo-whole-app/) | AWS CardDemo's 20-job daily batch cycle run and traced with `lu mock app run --trace` |
| [`examples/mock/oraclemix/`](../../../examples/mock/oraclemix/) | Multi-module change-impact oracle sample spanning batch, VSAM, DB2, MQ, CICS, and IMS |

### Beyond pass/fail

- `USE REAL CALL "X" FROM "x.cbl"` -- load-module integration: the real subprogram is linked into the test binary and only the boundaries leaving the module are mocked, its own included; `lu mock generate MAIN.cbl --real X.cbl` scaffolds such a suite ([`.okf/mock/dsl.md`](../../../.okf/mock/dsl.md))
- `USE REAL FILE F FROM "data.dat"` / `EXPECT FILE F MATCHES "golden.dat"` -- integration tests level 2: sequential and indexed files are real (indexed files loaded by key; relative files stay mocked), staged per case and compared record by record after the run; `lu mock generate PROG.cbl --real-files` scaffolds such a suite from the generated READ data, and `--record-expectations` records the golden files ([`.okf/mock/dsl.md`](../../../.okf/mock/dsl.md))
- `lu mock job JOB.jcl --src src --data data --expected expected [--record]` -- integration tests level 3: runs a whole JCL job (COBOL steps on real files, IEFBR14 / IEBGENER / SORT emulated, `COND=` and `IF` on the real return codes) and compares every dataset it wrote ([`.okf/mock/cli.md`](../../../.okf/mock/cli.md))
- `lu mock app init [DIR]` then `lu mock app run --record` / `lu mock app run` -- a whole batch application module: finds every job, PROC library, program and copybook folder, orders the jobs by the datasets they hand each other (lucille jcl's lineage rules), lists the datasets from outside, and writes every mock the run needs (DB2 tables and SQL/CICS/CALL/MQ mock bodies per program, a stub per program with no source) into one editable `app.toml`; `app run` runs every job in order through one catalog, records each job's datasets once and compares later runs, naming the first job whose output changed. A program fed by an earlier step or job also gets probe records (its own lu cobol scenarios, appended to what it reads in every run), so a guard several jobs down is exercised even when the module's data never reaches it (`--no-probes` to turn off)
- `lu mock screens FILE.screens` -- end-to-end CICS (BMS) and IMS (MFS/DL/I) terminal sessions against the real compiled programs ([`docs/mock/screens.md`](../../../docs/mock/screens.md))
- `lu mock carve PROG.cbl --trace-dir DIR` -- carves route-minimized standalone `.cut` unit tests from a recorded `lu mock job --trace` or `lu mock app run --trace` run ([`docs/mock/jobs-and-apps.md#lu-mock-carve`](../../../docs/mock/jobs-and-apps.md#lu-mock-carve))
- `lu mock datasets jcl/` (or `JOB.jcl`, or `PROG.cbl`) -- writes every dataset the jobs read (named by DSN) or the program reads (named by DD), with records built from the copybooks that map each file: lucille cobol's fixture scenarios (both arms of each IF on the input, boundary values) plus random records, or `--random` for random records only. `app init` writes a module's outside datasets the same way
- `lu mock run --branch-coverage FILE` — paragraph, IF / EVALUATE outcome and statement coverage of the suite, read from the GnuCOBOL trace (does not need gcov; measures real subprograms too); code no test can ever reach, such as a self-check's FAIL branch, is reported as unreachable rather than as a gap ([`.okf/mock/cli.md`](../../../.okf/mock/cli.md))
- `lu mock run --coverage` — line coverage via GnuCOBOL/gcov ([`.okf/mock/cli.md`](../../../.okf/mock/cli.md))
- `lu mock run --trace` — replay one test case's execution path and mock timeline ([`.okf/mock/cli.md`](../../../.okf/mock/cli.md))
- `lu mock run --record-expectations` — golden/characterization mode: run the suite and turn every `*> STUB EXPECT <name>` comment in the `.cut` file into a real `EXPECT` line, filled in with the value the program actually produced ([`.okf/mock/cli.md`](../../../.okf/mock/cli.md))
- `lu mock run --record-baseline FILE` / `--baseline FILE` — behaviour baselines: record everything each case sends out of the program (every mocked boundary, the bytes passed to it, DISPLAY output, RETURN-CODE), then check a changed program or load module against it; a difference fails the run even when every `EXPECT` passes ([`.okf/mock/cli.md`](../../../.okf/mock/cli.md))
- `lu mock runner` — the worker of the LegacyLens change-impact oracle: claims baseline and compare jobs from the backend, runs each load module's suites with `--record-baseline` / `--baseline`, and reports back; ships as its own container (`docker/mock/runner/Dockerfile`, [`.okf/mock/runtime.md`](../../../.okf/mock/runtime.md))
- `lu mock debug --dap-stdio` — a real [Debug Adapter Protocol](https://microsoft.github.io/debug-adapter-protocol/) session: breakpoints, stepping, and variable inspection on your original `.cbl` ([`.okf/mock/cli.md`](../../../.okf/mock/cli.md))
- `lu mock suites ORDRPROC.cbl --cases [--json]` — list a suite's cases with line numbers and tags, no GnuCOBOL needed
- `lu mock dashboard` — a local page (loopback only) showing at a glance whether Docker and the GnuCOBOL toolchain are up (read-only, it never builds or starts anything), the `lu mock report` HTML test results under the current directory (or `--reports-dir`), and whether the cobol-testing skills are installed for Claude Code and GitHub Copilot, with a button per assistant that installs and verifies them ([details](../../../.okf/mock/dashboard.md))
- `lu mock export` — write the instrumented source to a file, adjusted for a real fixed-format (z/OS) COBOL compile instead of GnuCOBOL-only; validates the computational core against a real IBM compiler, not real I/O ([`.okf/mock/cli.md`](../../../.okf/mock/cli.md))

## Design goals

- **Run the real thing.** No reimplementation of COBOL semantics —
  GnuCOBOL compiles and executes the actual program (natively or inside Docker), so
  behavior matches a real COBOL runtime, not an approximation of one.
- **Fail closed, never silently wrong.** Anything the splicer can't
  soundly rewrite (a `GO TO` into a mock target, `ALTER`, a statement
  sharing a line with other code, a parse that produced a warning) is
  refused with a named error instead of being silently skipped or
  mis-mocked.
- **COBOL-shaped ergonomics.** Mocks, tallies, and file statuses are
  addressed by COBOL names — paragraphs, sections, files, records,
  `FILE-STATUS IS SUCCESS` — so the `.cut` DSL reads like the program
  it's testing, not like generated plumbing.
- **Minimal host footprint and optional container hardening.** Native
  GnuCOBOL 3.2+ is the default for fast local runs; set
  `LUCILLE_MOCK_TOOLCHAIN=docker` to compile and execute inside a hardened
  container (`--network none`, dropped capabilities, memory/PID limits),
  identically on Windows, macOS, and Linux, for CI or untrusted `.cbl` and
  mock bodies. Hardening is not full isolation, though: every Docker run
  shares one long-lived container over one bind mount, so a hostile
  `.cbl` can still read or tamper with another concurrent run's sandbox,
  and the container itself still runs as root inside its own boundary
  (see `.okf/mock/runtime.md`'s Threat model for the full rationale and
  residual risk).

## Credits

lu mock is written and maintained by [Samuel Dion](https://github.com/samdion1994).

It's built on:

- [cobol-check](https://github.com/openmainframeproject/cobol-check) —
  origin of the general concept (unit-testing COBOL by mocking its
  boundaries). lu mock shares no code or architecture with it; it was
  rebuilt from scratch.
- [GnuCOBOL](https://sourceforge.net/projects/gnucobol/) — the COBOL
  compiler and runtime every test actually executes on.
- [lucille.cobol](https://github.com/samdion1994/Lucille) — the COBOL →
  AST library that lucille mock's analysis and splicer are built on.
- [uv](https://docs.astral.sh/uv/) — packaging and installation.
- The [Debug Adapter Protocol](https://microsoft.github.io/debug-adapter-protocol/) —
  the wire protocol behind the interactive debugger.

lu mock is free software, licensed under the GNU Affero General Public
License v3.0 or later (AGPL-3.0-or-later), the same license as its
`lucille.cobol` dependency. See [LICENSE](../../../LICENSE) for the full terms.
