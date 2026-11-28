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
| A whole checkout | `scan` (connections into SQLite), `floorplan` (an interactive map), `entry-points`, `call-tree` | [docs/general](packages/lucille/docs/general/README.md) |
| Utilities | `init`, `config`, `defs`, `ask`, `mcp` | [docs/general](packages/lucille/docs/general/README.md) |

The full index is [packages/lucille/docs/README.md](packages/lucille/docs/README.md).

## Mocks

Lucille's most involved feature: write and run COBOL unit tests with calls, files and SQL replaced by test data. It has its own docs, commands and examples.

- [Write and inspect tests](packages/lucille/docs/mock/author-tests.md)
- [Run, debug and report](packages/lucille/docs/mock/run-and-debug.md)
- [Project setup and housekeeping](packages/lucille/docs/mock/project.md)
- [Jobs and applications](packages/lucille/docs/mock/jobs-and-apps.md)

## AI agents

Run `lu init` in a COBOL checkout. It writes the question-to-command block into `AGENTS.md` and `CLAUDE.md` and adds the Claude Code hooks to `.claude/settings.json`, so Lucille runs for the agent before a prompt and after an edit instead of waiting to be called. In the benchmarks that is what cut cost about ninefold; `lu` on `PATH` alone gained nothing. See [Using AI coding agents](packages/lucille/design/cobol/ai-agents.md).

## Plugins

The plugins add the skills and the MCP server.

- Claude Code: `/plugin marketplace add Landparty/lucille`, then `/plugin install cobol@lucille` or `cobol-testing@lucille`.
- GitHub Copilot: `copilot plugin marketplace add Landparty/lucille`, then `copilot plugin install lucille@lucille`. VS Code setup, MCP config examples and what differs from Claude Code: [Using AI coding agents](packages/lucille/design/cobol/ai-agents.md#set-up-github-copilot).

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
