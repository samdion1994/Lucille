<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/logo/lucille-banner-dark.svg">
    <img src="assets/logo/lucille-banner.svg" alt="Lucille, a black-and-white shaggy dog in a sage-green circle, beside the name Lucille" width="420">
  </picture>
</p>

# lucille

lucille reads IBM mainframe code (COBOL, JCL, PL/I and assembler) and tells you
what it does: what calls what, where a value comes from, what would break if
you change it. It can also run COBOL unit tests with the files, SQL and calls
replaced by test data. It is one Python package with a `lucille` command.

## Install

The repository is private, so this needs GitHub access. Python 3.11 or later.

```bash
uv tool install "lucille @ git+https://github.com/Landparty/lucille#subdirectory=packages/lucille"
lucille --help
```

## Quick start

```bash
lucille cobol lint packages/lucille/tests/cobol/samples/lineage/WRITER.cbl
lucille cobol analyze brief packages/lucille/tests/cobol/samples/lineage/WRITER.cbl
lucille jcl show packages/lucille/examples/jcl/lineage/FEEJOB.jcl
lucille ask where does WS-FEE come from --root packages/lucille/tests/cobol/samples/lineage
```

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
| Everything else | `init`, `config`, `defs`, `ask`, `mcp` | [docs/general](packages/lucille/docs/general/README.md) |

The full index is [packages/lucille/docs/README.md](packages/lucille/docs/README.md).

## More

- [Design notes](packages/lucille/design/): why things work the way they do, audits, plans, changelogs and guides (MCP server, GitHub Action, CI lint, project config).
- [Contributing and repository layout](CLAUDE.md): how the code is organised and which checks to run.
- Claude Code plugins: `/plugin marketplace add Landparty/lucille`, then `/plugin install cobol@lucille` or `cobol-testing@lucille`.
- GitHub Copilot plugin: `copilot plugin marketplace add Landparty/lucille`, then `copilot plugin install lucille@lucille`. VS Code setup, MCP config examples and what differs from Claude Code: [Using AI coding agents](packages/lucille/design/cobol/ai-agents.md#set-up-github-copilot).

Licensed under the GNU AGPL v3.0 or later ([LICENSE](LICENSE)).
