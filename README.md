# zlens

zlens reads IBM mainframe code (COBOL, JCL, PL/I and assembler) and tells you
what it does: what calls what, where a value comes from, what would break if
you change it. It can also run COBOL unit tests with the files, SQL and calls
replaced by test data. It is one Python package with a `zlens` command.

## Install

The repository is private, so this needs GitHub access. Python 3.11 or later.

```bash
uv tool install "zlens @ git+https://github.com/Landparty/zlens#subdirectory=packages/zlens"
zlens --help
```

## Quick start

```bash
zlens cobol lint packages/zlens/tests/cobol/samples/lineage/WRITER.cbl
zlens cobol analyze brief packages/zlens/tests/cobol/samples/lineage/WRITER.cbl
zlens jcl show packages/zlens/examples/jcl/lineage/FEEJOB.jcl
zlens ask where does WS-FEE come from --root packages/zlens/tests/cobol/samples/lineage
```

## Languages

Each page has every command with a short example, a sample input and its real output.

| Language | What you can do | Examples |
| --- | --- | --- |
| COBOL | parse, lint, analyze, check, generate test data | [docs/cobol](packages/zlens/docs/cobol/README.md) |
| JCL | parse, lint, analyze jobs and their run order | [docs/jcl](packages/zlens/docs/jcl/README.md) |
| PL/I | parse, list dependencies | [docs/pl1](packages/zlens/docs/pl1/README.md) |
| Assembler (HLASM) | parse, list dependencies | [docs/asm](packages/zlens/docs/asm/README.md) |
| COBOL unit tests | write and run tests with mocked calls, files and SQL | [docs/mock](packages/zlens/docs/mock/README.md) |
| A whole checkout | `scan` (connections into SQLite), `floorplan` (an interactive map), `entry-points`, `call-tree` | [docs/general](packages/zlens/docs/general/README.md) |
| Everything else | `init`, `config`, `defs`, `ask`, `mcp` | [docs/general](packages/zlens/docs/general/README.md) |

The full index is [packages/zlens/docs/README.md](packages/zlens/docs/README.md).

## More

- [Design notes](packages/zlens/design/): why things work the way they do, audits, plans, changelogs and guides (MCP server, GitHub Action, CI lint, project config).
- [Contributing and repository layout](CLAUDE.md): how the code is organised and which checks to run.
- Claude Code plugins: `/plugin marketplace add Landparty/zlens`, then `/plugin install cobol@zlens` or `cobol-testing@zlens`.
- GitHub Copilot plugin: `copilot plugin marketplace add Landparty/zlens`, then `copilot plugin install zlens@zlens`. VS Code setup, MCP config examples and what differs from Claude Code: [Using AI coding agents](packages/zlens/design/cobol/ai-agents.md#set-up-github-copilot).

Licensed under the GNU AGPL v3.0 or later ([LICENSE](LICENSE)).
