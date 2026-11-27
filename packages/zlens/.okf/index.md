---
okf_version: "0.1"
---

# zlens OKF Bundle

zlens is one Python package with one subpackage per mainframe language. Each
language keeps its own knowledge bundle; load the one for the code you are
touching, then follow its index to the topic page.

| Subpackage | What it is | Bundle |
|---|---|---|
| `zlens.cobol` | COBOL parser, static analyzers, generators, z/OS JCL front end | [cobol/index.md](cobol/index.md) |
| `zlens.jcl` | z/OS JCL parser: Job/Step/DD model, PROC expansion, lint, lineage | [jcl/index.md](jcl/index.md) |
| `zlens.pl1` | PL/I parser with dependency extraction | [pl1/index.md](pl1/index.md) |
| `zlens.asm` | HLASM parser with dependency extraction and macro expansion | [asm/index.md](asm/index.md) |
| `zlens.defs` | CICS CSD and BMS maps, DB2 DDL, IMS DBD and PSB | [defs/index.md](defs/index.md) |
| `zlens.scan` | `zlens scan`: one pass over a repository that records its COBOL/JCL connections in SQLite | [scan/index.md](scan/index.md) |
| `zlens.workspace` | The cross-language commands over a checkout: the question subcommands, `ask`, `init`, `defs`, `jcl analyze programs` | [workspace/index.md](workspace/index.md) |
| `zlens.mock` | COBOL unit-test runner that mocks a program's external boundaries | [mock/index.md](mock/index.md) |
| `zlens.mcp` | The MCP server: the COBOL questions and the mock runners on one server | [cobol/mcp.md](cobol/mcp.md), [mock/cli.md](mock/cli.md) |
| `zlens.core` | Code two or more languages share: config, severities and exit codes, discovery, output, SARIF | [core/index.md](core/index.md) |

## Layers between languages

`zlens.cobol` reads JCL through `zlens.jcl`, PL/I and HLASM through
`zlens.pl1` and `zlens.asm`, and CICS/DB2/IMS definitions through `zlens.defs`; `zlens.scan` reads `zlens.cobol` and `zlens.jcl`; `zlens.mock` builds on `zlens.cobol`; `zlens.workspace` composes them all and is independent of `zlens.mock`; `zlens.mcp`
serves both and is the only package that imports the MCP SDK; `zlens.cli`
(the `zlens` command) sits on top. Nothing points the other way:
`zlens.jcl`, `zlens.pl1`, `zlens.asm` and `zlens.defs` import no other language. All of
them may use `zlens.core`, which imports none of them.

The order `cli > mcp > (mock | workspace) > scan > cobol > (jcl | pl1 | asm | defs) > core` and the rule
that other packages reach a language only through `zlens.<lang>` and
`zlens.<lang>.api` are import-linter contracts in `.importlinter`
(`lint-imports`, run by the pre-commit hook, CI and
`tests/test_import_contracts.py`). The imports that predate the contracts
are listed in its `# baseline` blocks; they may only shrink.
`tests/test_public_imports.py` checks string imports and tests.

## Keeping the bundles current

* **Staleness**: `tools/okf_staleness_check.py` asks for an OKF update when a
  covered source file changes. The per-language maps are in `tools/okf_maps/`
  (mock's is per package, #70). A bundle's `log.md` never stands in for a page.
* **Content**: `tools/okf_check.py` tests what the cobol bundle says against the
  code (imports, names, paths, links, generated spans), and every other
  bundle's backticked repo paths and relative links.

Both run from the pre-commit hook in `.githooks/pre-commit` at the repository
root. Each bundle's `log.md` is a closed archive (2026-11-25): change history
lives in the commit messages and `packages/zlens/CHANGELOG.md`.
