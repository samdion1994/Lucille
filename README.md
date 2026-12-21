<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/logo/lucille-banner-dark.svg">
    <img src="assets/logo/lucille-banner.svg" alt="Lucille, a black-and-white shaggy dog in a sage-green circle, beside the name Lucille" width="420">
  </picture>
</p>

# Lucille

[![CI](https://github.com/samdion1994/Lucille/actions/workflows/ci.yml/badge.svg)](https://github.com/samdion1994/Lucille/actions/workflows/ci.yml)
[![OpenSSF Scorecard](https://api.scorecard.dev/projects/github.com/samdion1994/Lucille/badge)](https://scorecard.dev/viewer/?uri=github.com/samdion1994/Lucille)
[![License: AGPL v3](https://img.shields.io/badge/License-AGPL_v3-blue.svg)](LICENSE)
[![Live Demo](https://img.shields.io/badge/Live_Demo-AWS_CardDemo_Floorplan-3d7a52)](https://samdion1994.github.io/Lucille/demo/)

**100% local CLI for COBOL, JCL, PL/I, and Assembler.** Parse, lint, map checkouts (`lu floorplan`), generate EBCDIC test data, and run COBOL tests (`lu mock`) under GnuCOBOL. No external servers, no AI inside.

**See it run without a mainframe, CICS, or DB2:** [Interactive E2E Batch Trace](https://samdion1994.github.io/Lucille/#e2e-demo) · [Live AWS CardDemo Floorplan](https://samdion1994.github.io/Lucille/demo/)

**AI agents:** `lu init` raises exact answers from **45/55 → 54/55** while running **4× faster** and **80% cheaper** ([50–5,000 program benchmarks](#benchmark)).

```bash
uv tool install "lucille[mcp] @ git+https://github.com/samdion1994/Lucille#subdirectory=packages/lucille"
git clone https://github.com/aws-samples/aws-mainframe-modernization-carddemo && cd aws-mainframe-modernization-carddemo
lu floorplan serve
```

## Use cases

Each one has its own page: the question, the command, and the output of a real run, on AWS CardDemo (31 programs, 38 jobs) unless the page says otherwise.

| Use case | You get |
| --- | --- |
| [If I change a shared routine, what do I impact?](packages/lucille/docs/use-cases/shared-routine.md) | Who calls a routine, through copybooks too: the programs and call sites to retest |
| [What does this job touch?](packages/lucille/docs/use-cases/job-reach.md) | The programs a job runs and calls, the copybooks, and every dataset read or written |
| [Nobody remembers how this app works](packages/lucille/docs/use-cases/documentation.md) | A page per program and job with diagrams, and a map of the checkout to click through |
| [What actually runs when the whole batch runs?](packages/lucille/docs/use-cases/whole-app-run.md) | Every job run off the mainframe, with the path each program took and the lines that ran |
| [Can you generate some data so I can test this app on the mainframe?](packages/lucille/docs/use-cases/test-data.md) | A file per input dataset, ready to upload: EBCDIC, keys in order, and fields that match across files |
| [How big and risky is this program?](packages/lucille/docs/use-cases/metrics.md) | Size, complexity, dead code, what a change reaches, tests and a risk score, in a few lines |
| [Is this code still used?](packages/lucille/docs/use-cases/unused-code.md) | The copybooks nothing copies and the programs nothing calls or runs, with what could not be checked |
| [Can I test this without a mainframe?](packages/lucille/docs/use-cases/unit-test.md) | A unit test with calls, files and SQL replaced by test data, run under GnuCOBOL |
| [My AI agent keeps guessing](packages/lucille/docs/use-cases/agent-setup.md) | One command, and the agent runs Lucille for the facts instead of reading code by eye |
| [What breaks if I widen this field?](packages/lucille/docs/use-cases/widen-field.md) | Before any edit: programs to change and recompile, records and files that change size, jobs to rerun |
| [Who writes and reads this dataset?](packages/lucille/docs/use-cases/dataset-users.md) | Every job step and program that writes or reads a dataset, split into jobs that change it and jobs that only read it |
| [If this input value changes, which outputs change?](packages/lucille/docs/use-cases/value-reach.md) | A value followed through every job that reads the dataset, with the line of each step |
| [Which paragraphs can never run?](packages/lucille/docs/use-cases/dead-paragraphs.md) | The paragraphs nothing reaches in a program |
| [Where does each field sit in the record?](packages/lucille/docs/use-cases/record-offsets.md) | The byte offset and length of every field |
| [Did the agent's edit break something?](packages/lucille/docs/use-cases/edit-check.md) | After each agent edit: every reference it broke, here and in the programs that reach it |
| [Which programs are low-hanging fruit to migrate first?](packages/lucille/docs/use-cases/migration-candidates.md) | Programs ranked by risk, blast radius, and mocks needed—so you migrate isolated leaves first and retire dead code |

## Install

Install the latest version of Lucille and run it:

```bash
uv tool install "lucille[mcp] @ git+https://github.com/samdion1994/Lucille#subdirectory=packages/lucille"
lu --help
```

Standalone single-file binaries for Linux, macOS, and Windows (no Python required) are also attached to [GitHub Releases](https://github.com/samdion1994/Lucille/releases). They hold every command except the MCP server (`lu mcp`): for that, install with the `[mcp]` extra as above.

Running COBOL unit tests (`lu mock run` and the other commands that compile) also needs GnuCOBOL 3.2 or later, which Lucille does not download:

- Windows: install the [GnuCOBOL 4.0 All-in-One for Windows](https://superbol.eu/en/resources/windows-aio-40/) (one `.msi`, C compiler included).
- macOS: `brew install gnucobol`.
- Linux: `sudo apt install gnucobol3 gcc` (Debian 13 or later) or `sudo dnf install gnucobol gcc` (Fedora). Ubuntu 24.04's package is too old; [build 3.2 from source](packages/lucille/docs/mock/install-gnucobol.md#linux).

`lu mock setup --check` says whether it was found. More in [Install GnuCOBOL](packages/lucille/docs/mock/install-gnucobol.md).

## Getting started

Lucille has a command-line interface, a Python API and can assist your favorite AI agent through MCP. Add a `lucille.toml` if your copybooks live elsewhere, or let your AI set it up via included skills.

```bash
lu cobol analyze packages/lucille/tests/cobol/samples/lineage/WRITER.cbl
```

See [Getting started](packages/lucille/docs/getting-started.md) for the command line, the Python API, MCP setup and configuring your environment examples.

### Your own wrapper programs

Many shops never `CALL 'CBLTDLI'` directly: every program calls a home-grown front end instead, so the source no longer says which IMS segments it touches. Name those programs in `lucille.toml` and Lucille reads a call to one like the real DL/I call, in the [scan database](packages/lucille/docs/general/scan-database.md), the map and the AI answers:

```toml
[wrappers.DBIO]          # CALL 'DBIO' USING function, pcb, io-area, ssa...
wraps = "dli"            # same argument order as CBLTDLI: nothing else to say

[wrappers.DBACCESS]      # your arguments are in another order
wraps = "dli"
function_arg = 2         # 1 is the first CALL argument
pcb_arg = 1
ssa_arg = 4              # the first SSA; every later argument is one too

[wrappers.GETCUST]       # a wrapper that always makes the same call
wraps = "dli"
function = "GU"
segments = ["CUSTOMER"]
```

Run `lu scan` again and it lists the wrappers it read. More in [Wrapper programs](packages/lucille/docs/getting-started.md#wrapper-programs).

## Languages

Each page has every command with a short example, a sample input and its real output.

| Language | What you can do | Examples |
| --- | --- | --- |
| COBOL | parse, lint, analyze, check, convert, generate test data and schemas | [docs/cobol](packages/lucille/docs/cobol/README.md) |
| JCL | parse, lint, analyze jobs and their run order | [docs/jcl](packages/lucille/docs/jcl/README.md) |
| PL/I | parse, list dependencies | [docs/pl1](packages/lucille/docs/pl1/README.md) |
| Assembler (HLASM) | parse, list dependencies | [docs/asm](packages/lucille/docs/asm/README.md) |
| COBOL unit tests | write and run tests with mocked calls, files and SQL | [docs/mock](packages/lucille/docs/mock/README.md) |
| A whole checkout | `scan` (structured [SQLite or PostgreSQL database](packages/lucille/docs/general/scan-database.md) of files, connections, flows, metrics, and COBOL analysis), `floorplan` (an interactive map), `entry-points`, `call-tree`, `metrics` (risk, blast radius, size, tests), `docs` (a Markdown page per program and job), `testdata` (EBCDIC/ASCII test datasets), `bench` (offline self-benchmark) | [docs/general](packages/lucille/docs/general/README.md) |
| Utilities | `init`, `config`, `cache`, `defs`, `ask`, `mcp` | [docs/general](packages/lucille/docs/general/README.md) |

The full index is [packages/lucille/docs/README.md](packages/lucille/docs/README.md).

## Mocks

Lucille's most involved feature: write and run COBOL unit tests with calls, files and SQL replaced by test data. It has its own docs, commands and examples.

- [Write and inspect tests](packages/lucille/docs/mock/author-tests.md)
- [Run, debug and report](packages/lucille/docs/mock/run-and-debug.md)
- [Install GnuCOBOL](packages/lucille/docs/mock/install-gnucobol.md)
- [Project setup and housekeeping](packages/lucille/docs/mock/project.md)
- [Jobs and applications](packages/lucille/docs/mock/jobs-and-apps.md)
- [Test CICS and IMS screens end to end](packages/lucille/docs/mock/screens.md)
- [Use case: run a whole application and record what executed](packages/lucille/docs/mock/whole-app.md)

## AI agents

Run this once in a COBOL checkout:

```bash
lu init
```

The agent then uses Lucille on its own:

- `AGENTS.md` and `CLAUDE.md` get a short table of which `lu` command answers which question.
- Claude Code gets hooks in `.claude/settings.json` that run Lucille before a prompt and after an edit.

Examples of what to ask, with what the agent gets back, are in the [use cases](#use-cases).

`lu init --dry-run` shows what it would write, and `--no-hooks` leaves the hooks out. For Copilot, Cursor and Codex, see [Using AI coding agents](packages/lucille/design/cobol/ai-agents.md).

### Benchmark

The same agent on the same questions, without Lucille and after `lu init`, in checkouts of 50, 500 and 5,000 programs:

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/bench/scale-benchmark-dark.svg">
    <img src="assets/bench/scale-benchmark-light.svg" alt="Three bar charts comparing the agent without Lucille and with Lucille at 6 to 50, about 530 and about 5,030 programs. Exact answers: 14 of 17, 15 of 19, 16 of 19 without; 17 of 17, 19 of 19, 18 of 19 with. Cost per question: $0.24, $0.30, $0.25 without; $0.06, $0.05, $0.05 with. Time per question: 72, 83, 72 seconds without; 19, 20, 30 seconds with. Model: Claude Sonnet 5.5, in Claude Code." width="900">
  </picture>
</p>

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/bench/scale-benchmark-hydrogen-dark.svg">
    <img src="assets/bench/scale-benchmark-hydrogen-light.svg" alt="Three bar charts comparing Gemini 4 Hydrogen (Medium) without Lucille and with Lucille at 6 to 50, about 530 and about 5,030 programs on Windows. Exact answers: 15 of 17, 18 of 19, 18 of 19 without; 17 of 17, 19 of 19, 19 of 19 with. Inferred cost per question (Sonnet 5.5 equivalent): ~$0.23, ~$0.27, ~$0.25 without; ~$0.07, ~$0.08, ~$0.07 with. Time per question: 72, 99, 132 seconds without; 49, 71, 156 seconds with." width="900">
  </picture>
</p>

Setup was one `lu init` per checkout, run before the clock started: about 4 minutes the first time at 5,000 programs on Linux (about 5 seconds after that), or ~8 minutes on Windows. Without Lucille there is no setup. Antigravity subagent runs do not report token counts, so Hydrogen's cost panel is an inferred Sonnet 5.5-equivalent estimate.

[Full results and method](packages/lucille/design/cobol/ai-agents.md#evidence-what-the-benchmarks-show). Parser benchmarks: [COBOL](packages/lucille/tools/cobol/corpus/BENCH.md), [JCL](packages/lucille/tools/jcl/corpus/BENCH.md).

## Plugins

Optional. The plugins add five skills and the MCP server.

- Claude Code: `/plugin marketplace add samdion1994/Lucille`, then `/plugin install cobol@lucille` or `cobol-testing@lucille`.
- GitHub Copilot: `copilot plugin marketplace add samdion1994/Lucille`, then `copilot plugin install lucille@lucille`. More in the [Copilot setup](packages/lucille/design/cobol/ai-agents.md#set-up-github-copilot).
- No plugin: `lu mock skills install --project --target claude` copies the skills into the checkout.

### Skills

| Skill | Ask the agent to | For example | Plugin |
| --- | --- | --- | --- |
| [`cobol-analysis`](ai/skills/cobol-analysis/SKILL.md) | explain a program, find what uses a field, see what a change breaks | "What does widening ACCT-ID touch?" | `cobol`, `cobol-testing` |
| [`lucille-floorplan`](ai/skills/lucille-floorplan/SKILL.md) | draw an interactive map of the codebase | "Draw a map of this codebase" | `cobol`, `cobol-testing` |
| [`cobol-test`](ai/skills/cobol-test/SKILL.md) | test a program end to end, or say whether a change is safe | "Test CBACT04C.cbl" | `cobol-testing` |
| [`lucille-mock`](ai/skills/lucille-mock/SKILL.md) | write or fix a `.cut` test file, or explain a failed run | "Why does this test case fail?" | `cobol-testing` |
| [`lucille-mock-setup`](ai/skills/lucille-mock-setup/SKILL.md) | set up a repository for COBOL unit tests | "Set up this repository for COBOL unit tests" | `cobol-testing` |

## Contributing

Contributions, bug reports and parser edge cases are welcome!

- [Contributing guide](CONTRIBUTING.md): local setup, checks and pull request workflow.
- [Repository layout and checks](AGENTS.md): how the code is organised and which gates CI runs.
- [Design notes](packages/lucille/design/): why things work the way they do, audits, plans, changelogs and guides (MCP server, GitHub Action, CI lint, project config).
- [Code of Conduct](CODE_OF_CONDUCT.md) and [Security Policy](SECURITY.md).

## License

Licensed under the **GNU Affero General Public License v3.0 or later** ([LICENSE](LICENSE)). Running `lu` locally or in CI to analyze, lint, document or test your own COBOL, JCL, PL/I or Assembler codebase does **not** relicense your source code or its outputs.

Third-party test corpora and optional toolchain notices are documented in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

## See Lucille!

I probably like her a little too much...

<p align="center">
  <img src="assets/lucille/lucille-1-sitting.jpg" alt="Lucille sitting, a black-and-white curly-coated dog with a white chest and white socks" width="32%">
  <img src="assets/lucille/lucille-2-close-up.jpg" alt="Close-up of Lucille's face, with her white beard and black nose" width="32%">
  <img src="assets/lucille/lucille-3-lying-down.jpg" alt="Lucille lying down and looking at the camera" width="32%">
</p>
