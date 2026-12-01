<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/logo/lucille-banner-dark.svg">
    <img src="assets/logo/lucille-banner.svg" alt="Lucille, a black-and-white shaggy dog in a sage-green circle, beside the name Lucille" width="420">
  </picture>
</p>

# Lucille

Need to parse a COBOL program, maybe check if a variable is used, or need to see if your changes might break something? **Lucille will always be willing to help.**

Lucille is a command-line tool for COBOL, JCL, PL/I and Assembler. It can parse, lint, analyze and check programs, generate test data from copybooks, mock dependencies and run tests. Everything runs purely on your own system—no external servers, cloud services, or data leaving your machine.

**No AI inside.** Lucille reads your code with parsers, not a model, so the same code always gives the same answer. AI agents can use what it prints, but it never needs one. The only place a model can appear is the optional Ask bar of `lu floorplan serve`, which passes your question to the Claude Code or Copilot CLI if you have one.

But mostly, **it is a passion project**.

## What you can ask it

| You are wondering | Run | You get |
| --- | --- | --- |
| **What breaks if I widen this field?** | `lu cobol analyze change-scope OUT-AMT --to "9(9)V99" --root .` | Every record, file and program that has to change with it |
| **What does this job touch?** | `lu call-tree FEEJOB` | The programs it runs and calls, and the datasets, files and tables they use |
| **Nobody remembers how this app works.** | `lu docs` and `lu floorplan build .` | A page per program and job, and an interactive map of the checkout |
| **Is this code still used?** | `lu cobol analyze unused .` | Programs nothing calls and copybooks nothing copies |
| **Can I test this without a mainframe?** | `lu mock init PROG.cbl`, then `lu mock run` | Unit tests with calls, files and SQL replaced by test data, run under GnuCOBOL |
| **What actually runs when the whole batch runs?** | `lu mock app init`, then `lu mock app run --record --trace out` | Every job run off the mainframe, and the path it took: each step in order and each statement the COBOL programs executed ([CardDemo walk-through](packages/lucille/docs/mock/whole-app.md)) |
| **My AI agent keeps guessing.** | `lu init` | The agent runs Lucille for the facts instead of reading code by eye |

### If I change a shared routine, what do I impact?

`CSUTLDTC` is the date check that AWS CardDemo's screens share. Ask who calls it:

```console
$ lu cobol analyze callers-of CSUTLDTC --root . --format text
caller_count: 5
calling_programs: COACTUPC, CORPT00C, COTRN02C
callers:
  - copy/CSUTLDPY.cpy:293  COACTUPC
    via: CALL
    copied_at: src/COACTUPC.cbl:4232
    from: EDIT-DATE-LE
    runs_as: online (CICS)
  - src/CORPT00C.cbl:392  CORPT00C
    via: CALL
    from: PROCESS-ENTER-KEY
    runs_as: online (CICS)
  ...
```

Three programs and five call sites to retest, all online (output shortened). Searching the programs for `CSUTLDTC` finds only two of them: `COACTUPC` never names it, because its call sits in a copybook it copies. Lucille follows the `COPY` and gives you both lines.

## Install

Install the latest version of Lucille and run it:

```bash
uv tool install "lucille @ git+https://github.com/Landparty/lucille#subdirectory=packages/lucille"
lu --help
```

## Getting started

Lucille has a command-line interface, a Python API and can assist your favorite AI agent through MCP. Add a `lucille.toml` if your copybooks live elsewhere, or let your AI set it up via included skills.

```bash
lu cobol analyze tests/cobol/samples/lineage/WRITER.cbl
```

See [Getting started](packages/lucille/docs/getting-started.md) for the command line, the Python API, MCP setup and configuring your environment examples.

## Languages

Each page has every command with a short example, a sample input and its real output.

| Language | What you can do | Examples |
| --- | --- | --- |
| COBOL | parse, lint, analyze, check, generate test data | [docs/cobol](packages/lucille/docs/cobol/README.md) |
| JCL | parse, lint, analyze jobs and their run order | [docs/jcl](packages/lucille/docs/jcl/README.md) |
| PL/I | parse, list dependencies | [docs/pl1](packages/lucille/docs/pl1/README.md) |
| Assembler (HLASM) | parse, list dependencies | [docs/asm](packages/lucille/docs/asm/README.md) |
| COBOL unit tests | write and run tests with mocked calls, files and SQL | [docs/mock](packages/lucille/docs/mock/README.md) |
| A whole checkout | `scan` (connections into SQLite), `floorplan` (an interactive map), `entry-points`, `call-tree`, `metrics` (risk, blast radius, size, tests), `docs` (a Markdown page per program and job) | [docs/general](packages/lucille/docs/general/README.md) |
| Utilities | `init`, `config`, `defs`, `ask`, `mcp` | [docs/general](packages/lucille/docs/general/README.md) |

The full index is [packages/lucille/docs/README.md](packages/lucille/docs/README.md).

## Documentation

`lu docs` writes a page for every program and job of a checkout, with diagrams, straight from the scan and without AI: what each one is for, what starts it, what it calls, the data it reads and writes, and its business rules.

```bash
lu scan . && lu docs
```

See [what it writes for AWS CardDemo](packages/lucille/examples/docs/carddemo/README.md), 46 programs and 46 jobs. This is the diagram on the page of its `INTCALC` job, which computes interest:

```mermaid
flowchart LR
    n0["STEP15<br/>CBACT04C"]
    n1[("AWS.M2.CARDDEMO.TCATBALF.VSAM.KSDS")]
    n2[("AWS.M2.CARDDEMO.CARDXREF.VSAM.KSDS")]
    n3[("AWS.M2.CARDDEMO.CARDXREF.VSAM.AIX.PATH")]
    n4[("AWS.M2.CARDDEMO.ACCTDATA.VSAM.KSDS")]
    n5[("AWS.M2.CARDDEMO.DISCGRP.VSAM.KSDS")]
    n6[("AWS.M2.CARDDEMO.SYSTRAN(+1)")]
    n1 --> n0
    n2 --> n0
    n3 --> n0
    n0 <--> n4
    n5 --> n0
    n0 --> n6
```

## Mocks

Lucille's most involved feature: write and run COBOL unit tests with calls, files and SQL replaced by test data. It has its own docs, commands and examples.

- [Write and inspect tests](packages/lucille/docs/mock/author-tests.md)
- [Run, debug and report](packages/lucille/docs/mock/run-and-debug.md)
- [Project setup and housekeeping](packages/lucille/docs/mock/project.md)
- [Jobs and applications](packages/lucille/docs/mock/jobs-and-apps.md)
- [Use case: run a whole application and record what executed](packages/lucille/docs/mock/whole-app.md)

## AI agents

Run this once in a COBOL checkout:

```bash
lu init
```

The agent then uses Lucille on its own:

- `AGENTS.md` and `CLAUDE.md` get a short table of which `lu` command answers which question.
- Claude Code gets hooks in `.claude/settings.json` that run Lucille before a prompt and after an edit.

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
    <img src="assets/bench/scale-benchmark-hydrogen-light.svg" alt="Two bar charts comparing Gemini 4 Hydrogen (Medium) without Lucille and with Lucille at 6 to 50, about 530 and about 5,030 programs on Windows. Exact answers: 15 of 17, 18 of 19, 18 of 19 without; 17 of 17, 19 of 19, 18 of 19 with. Time per question: 72, 99, 132 seconds without; 49, 71, 237 seconds with." width="640">
  </picture>
</p>

Setup was one `lu init` per checkout, run before the clock started: about 4 minutes the first time at 5,000 programs on Linux (about 5 seconds after that), or ~9 minutes on Windows (`49c2708`, before the Windows/hook speedups). Without Lucille there is no setup. Antigravity subagent runs do not record token cost, so Hydrogen shows accuracy and time only.

[Full results and method](packages/lucille/design/cobol/ai-agents.md#evidence-what-the-benchmarks-show). Parser benchmarks: [COBOL](packages/lucille/tools/cobol/corpus/BENCH.md), [JCL](packages/lucille/tools/jcl/corpus/BENCH.md).

## Plugins

Optional. The plugins add five skills and the MCP server.

- Claude Code: `/plugin marketplace add Landparty/lucille`, then `/plugin install cobol@lucille` or `cobol-testing@lucille`.
- GitHub Copilot: `copilot plugin marketplace add Landparty/lucille`, then `copilot plugin install lucille@lucille`. More in the [Copilot setup](packages/lucille/design/cobol/ai-agents.md#set-up-github-copilot).
- No plugin: `lu mock skills install --project --target claude` copies the skills into the checkout.

### Skills

| Skill | Ask the agent to | Plugin |
| --- | --- | --- |
| [`cobol-analysis`](ai/skills/cobol-analysis/SKILL.md) | explain a program, find what uses a field, see what a change breaks | `cobol`, `cobol-testing` |
| [`lucille-floorplan`](ai/skills/lucille-floorplan/SKILL.md) | draw an interactive map of the codebase | `cobol`, `cobol-testing` |
| [`cobol-test`](ai/skills/cobol-test/SKILL.md) | test a program end to end, or say whether a change is safe | `cobol-testing` |
| [`lucille-mock`](ai/skills/lucille-mock/SKILL.md) | write or fix a `.cut` test file, or explain a failed run | `cobol-testing` |
| [`lucille-mock-setup`](ai/skills/lucille-mock-setup/SKILL.md) | set up a repository for COBOL unit tests | `cobol-testing` |

## Contributing

- [Design notes](packages/lucille/design/): why things work the way they do, audits, plans, changelogs and guides (MCP server, GitHub Action, CI lint, project config).
- [Repository layout and checks](CLAUDE.md): how the code is organised and which checks to run.

Licensed under the GNU AGPL v3.0 or later ([LICENSE](LICENSE)).

## See Lucille!

I probably like her a little too much...

<p align="center">
  <img src="assets/lucille/lucille-1-sitting.jpg" alt="Lucille sitting, a black-and-white curly-coated dog with a white chest and white socks" width="32%">
  <img src="assets/lucille/lucille-2-close-up.jpg" alt="Close-up of Lucille's face, with her white beard and black nose" width="32%">
  <img src="assets/lucille/lucille-3-lying-down.jpg" alt="Lucille lying down and looking at the camera" width="32%">
</p>
