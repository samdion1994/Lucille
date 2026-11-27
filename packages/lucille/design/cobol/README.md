# Documentation map

Where each kind of documentation lives, so a fact is written down once.

## User guides (`design/cobol/`)

| Guide | What it covers |
|---|---|
| [public-api.md](public-api.md) | What is public and semver-stable (the facade list, stable subpackages, internals), the `ProgramAnalyzer` interface, and moved names |
| [ai-agents.md](ai-agents.md) | AI coding agents with lucille cobol, lucille jcl and mocky-mock: Claude Code plugins and hooks, MCP for Cursor, Copilot and Codex, which command answers which question, workflows, benchmark results |
| [mcp-server.md](mcp-server.md) | `lucille mcp`: install, connect a client, every tool and prompt, how to read an answer |
| [project-config.md](project-config.md) | `lucille.toml`: where it is looked for, every key and which subcommands it fills |
| [ci-lint.md](ci-lint.md) | Linting in CI: many files, `--changed-since`, GitHub annotations, the `line-length` rule, a workflow and pre-commit hooks |
| [github-action.md](github-action.md) | The COBOL lint GitHub Action (the repository root's `actions/cobol-lint/action.yml`): inputs, new-code vs whole-codebase scope per rule, job summary, SARIF |
| [fixture-bundle-schema.md](fixture-bundle-schema.md) | The JSON bundle `gen-fixtures` writes, field by field |
| [enterprise-program-types.md](enterprise-program-types.md) | The IBM Enterprise COBOL program-type corpus and what each program proves |
| [feature-ideas.md](feature-ideas.md) | The idea backlog, with what has shipped marked |

## Reference (`.okf/cobol/`)

[`.okf/cobol/index.md`](../../.okf/cobol/index.md) is the reference for how the library
works: one topic file per area (lexer, preprocessing, parser, AST models,
analyzers, generators, batch and scan, JCL, CLI, MCP server, tests). It is
written for people and for AI agents, who load only the file a task needs.
The full CLI reference, every subcommand with every flag, is
[`.okf/cobol/cli.md`](../../.okf/cobol/cli.md), generated from the argparse tree.

`tools/okf_check.py` checks what these files say against the code (imports
run, names and paths exist, links resolve, counts match), and the pre-commit
hook blocks a source change whose OKF topic file was not touched. The same
check covers the root `src/lucille/cobol/README.md`, `src/lucille/cobol/CLAUDE.md`, `design/cobol/interface-contract.md` and
the user guides above.

## Contracts

[`design/cobol/interface-contract.md`](interface-contract.md) is what the backend
adapter and lucille mock's fixture generator rely on. Read it before changing a
public API shape.

## History (not kept current)

These record what was planned or found at a point in time. Each design plan
starts with a status line saying whether, and where, it was built.

| Folder | What it holds |
|---|---|
| [plans/](plans/) | Design plans and implementation plans, by date |
| [`.okf/cobol/history/`](../../.okf/cobol/history/) and [`.okf/cobol/log.md`](../../.okf/cobol/log.md) | Dated fix write-ups moved out of the topic files, and the OKF change log |
| [`design/cobol/CHANGELOG.md`](CHANGELOG.md) | What changed in each release (release-please) |
