---
okf_version: "0.1"
---

# lucille OKF Bundle

lucille is one Python package with one subpackage per mainframe language. Each
language keeps its own knowledge bundle; load the one for the code you are
touching, then follow its index to the topic page.

| Subpackage | What it is | Bundle |
|---|---|---|
| `lucille.cobol` | COBOL parser, static analyzers, generators, z/OS JCL front end | [cobol/index.md](cobol/index.md) |
| `lucille.jcl` | z/OS JCL parser: Job/Step/DD model, PROC expansion, lint, lineage | [jcl/index.md](jcl/index.md) |
| `lucille.pl1` | PL/I parser with dependency extraction | [pl1/index.md](pl1/index.md) |
| `lucille.asm` | HLASM parser with dependency extraction and macro expansion | [asm/index.md](asm/index.md) |
| `lucille.defs` | CICS CSD and BMS maps, DB2 DDL, IMS DBD and PSB | [defs/index.md](defs/index.md) |
| `lucille.scan` | `lu scan`: one pass over a repository that records its connections (COBOL, JCL, PL/I, HLASM, definitions) in SQLite; `lu entry-points`, `lu call-tree` and `lu metrics` read it | [scan/index.md](scan/index.md) |
| `lucille.workspace` | The cross-language commands over a checkout: the question subcommands, `ask`, `init`, `defs`, `jcl analyze programs`, and `floorplan`, `docs`, `testdata`, `bench` | [workspace/index.md](workspace/index.md) |
| `lucille.mock` | COBOL unit-test runner that mocks a program's external boundaries | [mock/index.md](mock/index.md) |
| `lucille.mcp` | The MCP server: the COBOL questions and the mock runners on one server | [cobol/mcp.md](cobol/mcp.md), [mock/cli.md](mock/cli.md) |
| `lucille.cli` | The `lu` top-level CLI router, lazy language dispatch, retired aliases, and golden command contract | [cli/index.md](cli/index.md) |
| `lucille.core` | Code two or more languages share: config, severities and exit codes, discovery, output, SARIF | [core/index.md](core/index.md) |

## Layers between languages

`lucille.cobol` reads JCL through `lucille.jcl`, PL/I and HLASM through
`lucille.pl1` and `lucille.asm`, and CICS/DB2/IMS definitions through `lucille.defs`; `lucille.scan` reads `lucille.cobol` and the languages below it; `lucille.mock` builds on `lucille.cobol`; `lucille.workspace` composes them all and is independent of `lucille.mock`; `lucille.mcp`
serves both and is the only package that imports the MCP SDK; `lucille.cli`
(the `lu` command) sits on top. Nothing points the other way:
`lucille.jcl`, `lucille.pl1`, `lucille.asm` and `lucille.defs` import no other language. All of
them may use `lucille.core`, which imports none of them.

The order `cli > mcp > (mock | workspace) > scan > cobol > (jcl | pl1 | asm | defs) > core` and the rule
that other packages reach a language only through `lucille.<lang>` and
`lucille.<lang>.api` are import-linter contracts in `.importlinter`
(`lint-imports`, run by the pre-commit hook, CI and
`tests/test_import_contracts.py`). All historical `# baseline` exemptions have
been cleared, so every contract holds without exceptions.
`tests/test_public_imports.py` checks string imports and tests.

## Keeping the bundles current

* **Staleness**: `tools/okf_staleness_check.py` asks for an OKF update when a
  covered source file changes. The per-language maps are in `tools/okf_maps/`
  (mock's is per package, #70). A bundle's `log.md` never stands in for a page.
* **Content**: `tools/okf_check.py` validates relative links on every page
  (including closed archives), validates `from lucille... import ...` statements,
  backticked `lucille.<pkg>....` dotted names, backticked repo paths, and the
  topic-page line budget (`<= 500` lines, ratcheted via `okf-size-baseline.txt`)
  across every live `.okf/` bundle, and additionally checks generated spans,
  bare counts, symbols, and the CLI subcommand table on `.okf/cobol/` and its
  extra docs.

Both run from the pre-commit hook in `.githooks/pre-commit` at the repository
root. Each bundle's `log.md` is a closed archive (2026-11-25): change history
lives in the commit messages and `packages/lucille/CHANGELOG.md`.
