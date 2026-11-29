<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/logo/lucille-banner-dark.svg">
    <img src="assets/logo/lucille-banner.svg" alt="Lucille, a black-and-white shaggy dog in a sage-green circle, beside the name Lucille" width="420">
  </picture>
</p>

# Lucille

Need to parse a COBOL program, maybe check if a variable is used, or need to see if your changes might break something? **Lucille will always be willing to help.**

Lucille is a command-line tool for COBOL, JCL, PL/I and Assembler. It can parse, lint, analyze and check programs, generate test data from copybooks, mock dependencies and run tests. Everything runs purely on your own system—no external servers, cloud services, or data leaving your machine.

But mostly, **it is a passion project**.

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
| A whole checkout | `scan` (connections into SQLite), `floorplan` (an interactive map), `entry-points`, `call-tree`, `metrics` (risk, blast radius, size, tests) | [docs/general](packages/lucille/docs/general/README.md) |
| Utilities | `init`, `config`, `defs`, `ask`, `mcp` | [docs/general](packages/lucille/docs/general/README.md) |

The full index is [packages/lucille/docs/README.md](packages/lucille/docs/README.md).

## Mocks

Lucille's most involved feature: write and run COBOL unit tests with calls, files and SQL replaced by test data. It has its own docs, commands and examples.

- [Write and inspect tests](packages/lucille/docs/mock/author-tests.md)
- [Run, debug and report](packages/lucille/docs/mock/run-and-debug.md)
- [Project setup and housekeeping](packages/lucille/docs/mock/project.md)
- [Jobs and applications](packages/lucille/docs/mock/jobs-and-apps.md)

## AI agents

Run `lu init` in a COBOL checkout. It writes the question-to-command block into `AGENTS.md` and `CLAUDE.md` and adds the Claude Code hooks to `.claude/settings.json`, so Lucille runs for the agent before a prompt and after an edit instead of waiting to be called. See [Using AI coding agents](packages/lucille/design/cobol/ai-agents.md).

### Benchmark

The same agent on 60 tasks, with no Lucille and in a checkout where `lu init` was run (Claude Sonnet, one repeat, 2026-11-28):

| Task | Tasks | Without Lucille | After `lu init` |
| --- | --- | --- | --- |
| Trace a field through a job stream | 18 | 17 exact, $0.199, 68 s | 17 exact, $0.036, 13 s |
| Make an edit without breaking shared code | 12 | 11 exact, $0.070, 20 s | 12 exact, $0.079, 26 s |
| Say which datasets a change alters, hard synthetic modules | 12 | 8 exact, $0.265, 68 s | 12 exact, $0.071, 52 s |
| Say which datasets a change alters, AWS CardDemo | 12 | 8 exact, $0.129, 35 s | 12 exact, $0.036, 36 s |
| Say what a field change touches, AWS CardDemo | 6 | 6 exact, $0.050, 15 s | 6 exact, $0.031, 15 s |
| **All** | **60** | **50 exact, $0.158, 46 s** | **59 exact, $0.051, 28 s** |

Cost and time are per run. Lucille on `PATH` alone, with no `lu init`, gained nothing in an earlier run: the agent rarely called it. What this does not show yet: one repeat only, one model, and questions that name fields and datasets exactly. The [full results](packages/lucille/design/cobol/ai-agents.md#evidence-what-the-benchmarks-show) have the method and the limits.

### In a large checkout

The same questions asked again with 500 and 5,000 unrelated programs laid over the workspace, half of them real open-source mainframe code, so the agent can no longer read everything (19 questions a size, 17 at the smallest; Claude Sonnet, one repeat, 2026-11-29):

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/bench/scale-benchmark-dark.svg">
    <img src="assets/bench/scale-benchmark-light.svg" alt="Three bar charts comparing the agent without Lucille and with Lucille at 6 to 50, about 530 and about 5,030 programs. Exact answers: 14 of 17, 15 of 19, 16 of 19 without; 17 of 17, 19 of 19, 18 of 19 with. Cost per question: $0.24, $0.30, $0.25 without; $0.06, $0.05, $0.05 with. Time per question: 72, 83, 72 seconds without; 19, 20, 30 seconds with." width="900">
  </picture>
</p>

| Programs in the checkout | Without Lucille | After `lu init` |
| --- | --- | --- |
| 6 to 50 | 14 of 17 exact, $0.244, 72 s | 17 of 17 exact, $0.055, 19 s |
| About 530 | 15 of 19 exact, $0.295, 83 s | 19 of 19 exact, $0.052, 20 s |
| About 5,030 | 16 of 19 exact, $0.252, 72 s | 18 of 19 exact, $0.046, 30 s |

Size alone did not break the agent without Lucille; it stayed at about four answers in five. With Lucille the answers stayed right, at about a fifth of the cost and under half the time, at every size. The runs without Lucille are from 2026-11-28. Half or more of the added code is generated, and most of the real code is parser test programs, not applications.

The parsers have their own benchmark, recorded per release: [COBOL](packages/lucille/tools/cobol/corpus/BENCH.md) (2,412 corpus files, no crashes, 217 hand-checked cases) and [JCL](packages/lucille/tools/jcl/corpus/BENCH.md) (329 files, no crashes, 146 cases).

## Plugins

The plugins add the skills and the MCP server.

- Claude Code: `/plugin marketplace add Landparty/lucille`, then `/plugin install cobol@lucille` or `cobol-testing@lucille`.
- GitHub Copilot: `copilot plugin marketplace add Landparty/lucille`, then `copilot plugin install lucille@lucille`. VS Code setup, MCP config examples and what differs from Claude Code: [Using AI coding agents](packages/lucille/design/cobol/ai-agents.md#set-up-github-copilot).

### Skills

Five skills ship with Lucille. Each one tells the agent when to reach for Lucille and how to read what it prints.

| Skill | Ask the agent to | What it does | Plugin |
| --- | --- | --- | --- |
| [`cobol-analysis`](ai/skills/cobol-analysis/SKILL.md) | explain a program, find what uses a field, see what a change breaks, decode a record | Runs the right `lu cobol` or `lu jcl` command instead of reading the source by eye, and checks COBOL edits afterwards | `cobol`, `cobol-testing` |
| [`lucille-floorplan`](ai/skills/lucille-floorplan/SKILL.md) | map or give an overview of a codebase | Draws an interactive map of the checkout, with every program, copybook, job and CICS transaction named and described in a line | `cobol`, `cobol-testing` |
| [`cobol-test`](ai/skills/cobol-test/SKILL.md) | test a program end to end, or say whether a change is safe | Reads the program with `lu cobol`, then builds and runs a `lu mock` suite under GnuCOBOL, with subprograms mocked or run for real | `cobol-testing` |
| [`lucille-mock`](ai/skills/lucille-mock/SKILL.md) | write or fix a `.cut` test file, or explain a failed run | The reference for `lu mock`: mocking calls, files, SQL, CICS and IMS, and reading a failure or a refusal | `cobol-testing` |
| [`lucille-mock-setup`](ai/skills/lucille-mock-setup/SKILL.md) | set up a repository for COBOL unit tests | Inspects the repo, asks for what it cannot work out, writes `lucille.toml` and the VS Code settings, and proves the setup works | `cobol-testing` |

Without a plugin, `lu mock skills install --project --target claude` copies all five into the checkout.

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
