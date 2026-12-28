# AGENTS.md

Single source of truth for coding agents working in the **lucille** repository.
Tool-specific wrappers (`CLAUDE.md`, `.github/copilot-instructions.md`) defer to
this file.

## What this is

`lucille` is one Python distribution for IBM mainframe code: parsers, static
analyzers, a repository scanner, cross-language workspace tools, an MCP server,
and a COBOL unit-test runner. Code is organized into 11 subpackages under
`packages/lucille/src/lucille/`:

| Subpackage | Language / role | Agent orientation | Knowledge bundle |
|---|---|---|---|
| `lucille.cobol` | COBOL parser, analyzers, generators | `packages/lucille/src/lucille/cobol/AGENTS.md` | `packages/lucille/.okf/cobol/` |
| `lucille.jcl` | z/OS JCL parser, PROC expansion, lint, lineage | `packages/lucille/src/lucille/jcl/AGENTS.md` | `packages/lucille/.okf/jcl/` |
| `lucille.pl1` | PL/I parser and dependency extraction | `packages/lucille/src/lucille/pl1/AGENTS.md` | `packages/lucille/.okf/pl1/` |
| `lucille.asm` | HLASM parser, dependency extraction, macros | `packages/lucille/src/lucille/asm/AGENTS.md` | `packages/lucille/.okf/asm/` |
| `lucille.defs` | CICS CSD and BMS maps, DB2 DDL, IMS DBD/PSB/ACBGEN/MFS | `packages/lucille/src/lucille/defs/AGENTS.md` | `packages/lucille/.okf/defs/` |
| `lucille.scan` | `lu scan` connections DB (SQLite/PostgreSQL), `entry-points`, `call-tree`, `metrics`, shared `testdata` | `packages/lucille/src/lucille/scan/AGENTS.md` | `packages/lucille/.okf/scan/` |
| `lucille.workspace` | Cross-language commands (`ask`, `init`, `defs`, questions, `jcl analyze programs`, `floorplan`, `docs`, `testdata`, `bench`) and SDK-free `agent` tools | `packages/lucille/src/lucille/workspace/AGENTS.md` | `packages/lucille/.okf/workspace/` |
| `lucille.mock` | COBOL unit tests with mocked boundaries | `packages/lucille/src/lucille/mock/AGENTS.md` | `packages/lucille/.okf/mock/` |
| `lucille.mcp` | The stdio MCP server (only package importing the MCP SDK) | `packages/lucille/src/lucille/mcp/AGENTS.md` | `packages/lucille/.okf/cobol/mcp.md`, `packages/lucille/.okf/mock/cli.md` |
| `lucille.core` | Code shared by two or more languages (config, severities, exit codes, discovery, output, SARIF) | `packages/lucille/src/lucille/core/AGENTS.md` | `packages/lucille/.okf/core/` |
| `lucille.cli` | Top-level `lu` CLI controller, help routing, retired aliases | `packages/lucille/src/lucille/cli/AGENTS.md` | `packages/lucille/.okf/cli/` |

Start at `packages/lucille/.okf/index.md` and the subpackage's `AGENTS.md`, then
load the specific `.okf/<lang>/` topic page(s) for what you are touching.

## Import Layers & Contracts

Imports between subpackages point strictly one way:

```text
cli > mcp > (mock | workspace) > scan > cobol > (jcl | pl1 | asm | defs) > core
```

- `jcl`, `pl1`, `asm`, and `defs` stand alone (import only `core`).
- `cobol` may read `jcl`, `pl1`, `asm`, `defs`, and `core`.
- `scan` may read `cobol` and below.
- `mock` and `workspace` may read `scan` and below, and are independent of each other.
- `mcp` sits above `mock` and `workspace` and is the **only** package allowed to import the MCP SDK (`[mcp]` extra).
- `cli` sits on top and dispatches lazily to each subpackage's `api` module.
- Outside its own subpackage, a package is reached only through `lucille.<lang>` and `lucille.<lang>.api` (plus `lucille.cobol.ast`, `lucille.workspace.agent`, `lucille.mock.agent`).
- `packages/lucille/.importlinter` enforces these contracts with zero baseline exemptions (`lint-imports --no-cache`).
- `tests/test_public_imports.py` covers what import-linter cannot see (string imports and cross-language test imports), and `tests/cobol/contracts/test_cross_language_imports.py` lists the few `lucille.cobol` modules allowed to read `jcl`, `defs`, `pl1`, or `asm` (cross-language workflows belong in `lucille.workspace`).
- One intentional upward string import exists: `lucille.cobol.cli.parse` loads `lucille.workspace` commands by name when invoked directly (`python -m lucille.cobol`, used by `lu ask` and agent tools).
- Agent tool implementations live beside what they read (`lucille.workspace.agent`, `lucille.mock.agent`) and never import the MCP SDK.

## Repository Layout

```text
AGENTS.md                      single source of truth for all coding agents (this file)
CLAUDE.md                      thin Claude Code wrapper pointing here + .claude/ hooks/plugins
.github/copilot-instructions.md  thin GitHub Copilot wrapper pointing here + .github/plugin/
pyproject.toml                 uv workspace root (no package of its own)
uv.lock
release-please-config.json     one version for the whole distribution
.github/workflows/ci.yml       CI on push/PR/dispatch: lint job, per-area pytest shards
                               (--shard=K/N, tests/conftest.py), coverage combine + floors +
                               test count check (tools/ci_test_count.py)
.github/workflows/portability.yml  manual dispatch: pytest on Windows, macOS (3.11), Linux (3.14)
.github/workflows/release-please.yml  version bump + packages/lucille/CHANGELOG.md from
                               Conventional Commits; merging tags vX.Y.Z, publishes to PyPI,
                               and triggers binaries.yml
.github/workflows/             binaries.yml (standalone `lu` executables), ghcr.yml (GnuCOBOL
                               container), gnucobol-trees.yml, pages.yml, codeql.yml, scorecard.yml
.githooks/pre-commit           OKF staleness + OKF content + ruff + lint-imports + complexity
                               and silent-except ratchets
site/, assets/                 GitHub Pages landing page, logo, benchmark images
.pre-commit-hooks.yaml         cobol-lint, cobol-lint-changed, cobol-check, jcl-lint hooks
actions/                       cobol-lint and jcl-lint GitHub Actions for external repos
.claude/                       dev-time Claude Code config: settings.json (hooks), agents/, skills/
.claude-plugin/                Claude Code marketplace: plugins `cobol` and `cobol-testing`
.github/plugin/                GitHub Copilot plugin (`lucille`)
ai/skills/                     shipped skills — only copy in git (copied into wheel by hatch_build.py)
ai/plugins/<name>/hooks/       each shipped plugin's hook scripts
packages/lucille/
  pyproject.toml               distribution config: build, pytest, ruff, mypy, coverage floors
  mypy-baseline.txt            strict-mypy ratchet baseline (empty)
  complexity-baseline.txt      McCabe > 12 ratchet baseline
  silent-except-baseline.txt   silent catch-all ratchet baseline (empty)
  .importlinter                import contracts between subpackages (zero-baseline)
  src/lucille/<pkg>/           subpackage code + AGENTS.md orientation
  tests/<pkg>/                 subpackage tests; tests/tools/ tests shared scripts
  .okf/<pkg>/                  OKF knowledge bundles (index.md + topic pages; log.md/history/ archived)
  docs/                        CLI command examples per language (docs/README.md is the index)
  design/<pkg>/                design notes, audits, plans, contracts, guides
  examples/<pkg>/, scripts/<pkg>/, tools/<pkg>/
  tools/                       shared scripts: mypy_ratchet.py, complexity_ratchet.py,
                               silent_except_ratchet.py, okf_staleness_check.py (+ okf_maps/),
                               okf_check.py, coverage_floors.py, lazy_exports_reader.py,
                               mcp_surface.py (MCP tools/list golden), ci_test_count.py
  hatch_build.py               copies ai/skills and cobol-testing hooks into builds
```

`packages/lucille/src/lucille/__init__.py` holds `__version__`; every subpackage
re-exports it and `release-please` bumps it.

## Commands

Run from `packages/lucille/` with the workspace venv (`uv sync --all-packages`
at the repo root creates `.venv`). Python 3.11 or later.

```bash
# One-time setup (at repository root)
uv sync --all-packages
git config core.hooksPath .githooks

# Tests (from packages/lucille/)
pytest                                     # full suite; enforces 92% global coverage floor
pytest -n auto -q                          # parallel (pytest-xdist)
pytest tests/jcl --no-cov                  # one subpackage (--no-cov skips global floor)
LUCILLE_REQUIRE_TOOLCHAIN=1 pytest tests/mock/integration --no-cov  # fail (don't skip) without GnuCOBOL 3.2/Docker
python tools/coverage_floors.py            # per-language coverage floors after a full run

# Lint, types, ratchets, contracts, OKF (from packages/lucille/)
ruff check . && ruff format --check .
python tools/mypy_ratchet.py               # strict mypy against mypy-baseline.txt
python tools/mypy_ratchet.py --update      # shrink baseline after fixing errors
python tools/mypy_ratchet.py --rename OLD NEW  # preserve baseline across directory move
python tools/complexity_ratchet.py         # McCabe <= 12 in src against complexity-baseline.txt
python tools/complexity_ratchet.py --update    # shrink baseline after splitting a function
python tools/complexity_ratchet.py --rename OLD NEW
python tools/silent_except_ratchet.py      # catch-all except Exception swallowing errors (BLE001)
python tools/silent_except_ratchet.py --update
lint-imports --no-cache                    # import contracts in .importlinter
python tools/okf_check.py [--write]        # OKF claims, imports, symbols, paths, links, generated spans
python tools/okf_staleness_check.py        # verify changed source files have matching OKF updates

# Profiling (Python 3.15+; use Tachyon, not cProfile)
python -m profiling.sampling run --pstats --sort cumtime -l 40 -m lucille ...
python -m profiling.sampling run --flamegraph -o profile.html script.py
python -m profiling.sampling replay profile.bin --pstats
```

## Rules

- **Ruff**: one config for everything (`[tool.ruff]`, target `py311`, line length 88, ruff `0.17.7` pinned).
- **Complexity**: McCabe <= 12 everywhere in `src/lucille`, gated by `tools/complexity_ratchet.py` (pre-commit and CI lint), not `ruff check`. Any new function over 12, or any baselined function that grows, fails; extract helpers. Run `--update` after splitting to shrink the baseline. `--update --allow-grow` is only for moved functions; never edit `complexity-baseline.txt` by hand, and `# noqa: C901` hides nothing. On a merge conflict in the baseline, re-run `--update` on the merged tree.
- **No silent catch-all**: every `except Exception` (or `BaseException`) must leave a trace — log (at least `logger.debug(..., exc_info=True)`), warn, record in report caveats, use the exception, or re-raise. `tools/silent_except_ratchet.py` enforces BLE001 in pre-commit and CI, ignoring `# noqa: BLE001`. `silent-except-baseline.txt` is empty; never grow it.
- **mypy strict**: enforced over `src/lucille` by `tools/mypy_ratchet.py`. `mypy-baseline.txt` is empty, so any new error fails; add type annotations to everything you touch and never widen mypy config or grow the baseline.
- **Coverage**: 92% global branch-coverage floor in pytest's `addopts`, plus per-language floors in `[tool.lucille.coverage-floors]` (`tools/coverage_floors.py`). Add tests with any new module.
- **OKF knowledge bundles**: any change to covered source must update its `.okf/<lang>/` topic page. A bundle's `log.md` and `history/` are **closed archives**: never add entries or edit them, and the hook will not accept a log entry in place of a topic page. Pre-commit and the Claude Code `PostToolUse` hook run `tools/okf_staleness_check.py`; `tools/okf_check.py` verifies claims, paths, links, and generated spans.
- **Import contracts**: never add baseline exemptions to `.importlinter` or lines to `tests/public_imports_baseline.txt`; remove lines as legacy test imports go (`tests/test_import_contracts.py` and `tests/test_public_imports.py` fail on stale entries).
- **CLI contract**: `tests/cli/golden_commands.tsv` pins every command path routed by `lucille.cli` (`tests/cli/test_command_golden.py`). Edit it only when adding a command, and add a real execution case in `tests/cli/test_e2e_commands.py`. Renamed commands must keep a deprecated alias (`add_deprecated_alias`) until the next major release, which turns it into a hidden usage error (`add_removed_alias`). Superseded commands go in `lucille.cli.RETIRED` (and `lucille.cobol.cli.verbs.RETIRED` for COBOL): still runnable, hidden from help, warning on stderr (`tests/cli/test_retired_commands.py`).
- **AI plugins & skills**: shipped skills live only in `ai/skills/`. Keep the Claude Code plugins (`.claude-plugin/marketplace.json`, hooks in `ai/plugins/<name>/hooks/`) and the GitHub Copilot plugin (`.github/plugin/marketplace.json`, `.github/plugin/plugin.json`) in step: identical skills and MCP server invoked via `uvx` from the plugin's own `packages/lucille` (never an unpinned git URL). Checked by `tests/cobol/contracts/test_claude_plugin.py` and `tests/cobol/contracts/test_copilot_plugin.py`.
- **Zero core runtime dependencies**: `dependencies = []` in `packages/lucille/pyproject.toml`. Optional extras are `mcp`, `profiling`, and `postgres`.
- **Profiling**: use Python 3.15's Tachyon statistical profiler (`python -m profiling.sampling`), not `cProfile`. The workspace venv is on Python 3.15.3. `cProfile` inflates wall time and distorts call counts; Tachyon samples stacks at low overhead. `tools/scan_bench.py --profile` still writes cProfile files for compatibility, but prefer running the scan under `python -m profiling.sampling run` for new profiling work.
- **Line splitting**: always split source text with `lucille.core.lines.split_source_lines()`, never `str.splitlines()` (which splits on `\f` / `U+2028` and shifts line numbers).
- **License & commits**: AGPL-3.0-or-later (`LICENSE`). Published to PyPI via Trusted Publishing (`.github/workflows/release-please.yml`). Use Conventional Commits so `release-please` tracks versions and `CHANGELOG.md`.
