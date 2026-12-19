# CLAUDE.md

Guidance for Claude Code in the lucille repository.

## What this is

lucille is one Python distribution, `lucille`, for IBM mainframe code: parsers,
static analyzers and a COBOL unit-test runner. The code is organized by
language:

| Subpackage | Language / role | Agent notes | Knowledge bundle |
|---|---|---|---|
| `lucille.cobol` | COBOL parser, analyzers, generators | `packages/lucille/src/lucille/cobol/CLAUDE.md` | `packages/lucille/.okf/cobol/` |
| `lucille.jcl` | z/OS JCL parser, PROC expansion, lint, lineage | `packages/lucille/src/lucille/jcl/CLAUDE.md` | `packages/lucille/.okf/jcl/` |
| `lucille.pl1` | PL/I parser and dependency extraction | `packages/lucille/src/lucille/pl1/CLAUDE.md` | `packages/lucille/.okf/pl1/` |
| `lucille.asm` | HLASM parser, dependency extraction, macros | `packages/lucille/src/lucille/asm/CLAUDE.md` | `packages/lucille/.okf/asm/` |
| `lucille.defs` | CICS CSD and BMS maps, DB2 DDL, IMS DBD/PSB (formerly `lucille.cobol.definitions`) | | `packages/lucille/.okf/defs/` |
| `lucille.scan` | `lu scan`: repository connections (COBOL, JCL, PL/I, HLASM, definitions) into SQLite or PostgreSQL, and what reads it directly: `entry-points`, `call-tree`, `metrics` | | `packages/lucille/.okf/scan/` |
| `lucille.workspace` | Cross-language work over a checkout: the agent tools (`lucille.workspace.agent`), the question subcommands, `ask`, `init`, `defs`, `jcl analyze programs`, `floorplan`, `docs`, `testdata`, `bench` | | `packages/lucille/.okf/workspace/` |
| `lucille.mock` | COBOL unit tests with mocked boundaries (formerly mockymock) | the `lucille-mock-dev` skill (`.claude/skills/`) | `packages/lucille/.okf/mock/` |
| `lucille.mcp` | The MCP server (the only package importing the MCP SDK) | | `packages/lucille/.okf/cobol/mcp.md` |
| `lucille.core` | Code two or more languages share (config, severities, exit codes, discovery, output) | | `packages/lucille/.okf/core/` |

Start at `packages/lucille/.okf/index.md`, then load the bundle for the language
you are touching. Each language's CLAUDE.md sits beside its code and is the
short orientation for that subpackage. Where a language note still says
`pip install -e .`, a per-repo CI job or a per-repo version, this file wins:
those repositories were merged here.

Imports between subpackages point one way, down
`cli > mcp > (mock | workspace) > scan > cobol > (jcl | pl1 | asm | defs) > core`: `jcl`, `pl1`, `asm` and `defs`
stand alone, `cobol` may read them, `scan` may read those, `mock` and `workspace` may read those
(not each other), `mcp` and the `cli` controller sit on top. Outside its own package a language is reached
only through `lucille.<lang>`, `lucille.<lang>.api` (plus `lucille.cobol.ast`,
`lucille.workspace.agent`, `lucille.mock.agent`). `packages/lucille/.importlinter` states these contracts and `lint-imports`
checks them; all legacy baseline exemptions have been removed, so every
contract holds without exceptions.
`tests/test_public_imports.py` covers what import-linter cannot see (string
imports, and tests importing another language's internals), and
`tests/cobol/contracts/test_cross_language_imports.py` lists the few
`lucille.cobol` modules that may read `jcl`, `defs`, `pl1` or `asm` (a COBOL
feature needing that input; cross-language work goes in `lucille.workspace`). One string import
points up on purpose: `lucille.cobol.cli.parse` loads the `lucille.workspace`
commands by name when its caller passes none (`python -m lucille.cobol`, which
`lu ask` and the agent tools start), until those children run a
`lucille.workspace` entry point. The tools
an agent calls live beside what they read (`lucille.workspace.agent`,
`lucille.mock.agent`) and import no SDK.

## Layout

```
pyproject.toml             uv workspace root (no package of its own)
uv.lock
release-please-config.json one version for the whole distribution
.github/workflows/ci.yml   CI, on push to main, on PRs and on manual dispatch (Actions > CI >
                           Run workflow, or `gh workflow run ci.yml --ref <branch>`):
                           a lint job, pytest split per area, the rest in "root"
                           (--shard=K/N, tests/conftest.py), and a job combining coverage,
                           checking the floors and that every test ran (tools/ci_test_count.py)
.github/workflows/portability.yml   on manual dispatch only: pytest on Windows and
                           macOS (3.11) and Linux (3.14)
.github/workflows/release-please.yml   on push to main: keeps a release PR open
                           (version bump + packages/lucille/CHANGELOG.md from the
                           Conventional Commits); merging it tags vX.Y.Z, publishes
                           to PyPI and builds the binaries
.github/workflows/         the rest: binaries.yml (standalone `lu` executables, called by a
                           release), ghcr.yml (the GnuCOBOL container image), gnucobol-trees.yml
                           (on a `gnucobol-*` tag), pages.yml (site/ and the floorplan demo),
                           codeql.yml, scorecard.yml
.githooks/pre-commit       OKF staleness + OKF content + ruff + lint-imports + the
                           complexity and silent-except ratchets
site/, assets/             the GitHub Pages landing page, logo and benchmark images
.pre-commit-hooks.yaml     cobol-lint, cobol-lint-changed, cobol-check, jcl-lint hooks for other repos
actions/                   cobol-lint and jcl-lint GitHub Actions for other repos
.claude/                   dev-time AI: settings.json (hooks), agents/, skills/
.claude-plugin/            the marketplace: plugins `cobol` and `cobol-testing`
.github/plugin/            GitHub Copilot plugin (`lucille`)
ai/skills/                 the shipped skills, the only copy in git (the wheel
                           build copies them in: packages/lucille/hatch_build.py)
ai/plugins/<name>/hooks/   each plugin's hook scripts
packages/lucille/
  pyproject.toml           the lucille distribution: build, pytest, ruff, mypy, coverage floors
  mypy-baseline.txt        known strict-mypy errors (the ratchet's baseline; empty)
  complexity-baseline.txt  functions over McCabe 12 still allowed (the complexity ratchet's baseline)
  silent-except-baseline.txt  catch-all handlers that swallow the error, still allowed (per function)
  .importlinter            import contracts between subpackages (all zero-baseline)
  src/lucille/<lang>/        code, one subpackage per language
  tests/<lang>/            tests per language; tests/tools/ tests the shared scripts
  .okf/<lang>/             knowledge bundles
  docs/                    CLI command examples per language (docs/README.md is the index)
  design/<lang>/           design notes, audits, plans, changelogs, contracts, guides
  examples/<lang>/, scripts/<lang>/, tools/<lang>/
  tools/                   shared scripts: mypy_ratchet.py, complexity_ratchet.py,
                           silent_except_ratchet.py,
                           okf_staleness_check.py (+ okf_maps/), okf_check.py,
                           coverage_floors.py, lazy_exports_reader.py,
                           mcp_surface.py (the MCP tools/list golden)
  hatch_build.py           copies ai/skills and the cobol-testing hooks into builds
```

`src/lucille/__init__.py` holds `__version__`; every subpackage re-exports it.
release-please bumps it.

## Commands

Run from `packages/lucille/` with the workspace venv (`uv sync --all-packages`
at the repo root creates `.venv`). Python 3.11 or later.

```bash
uv sync --all-packages                     # at the repo root
git config core.hooksPath .githooks        # once per clone

pytest                                     # everything; enforces the global coverage floor
pytest -n auto -q                          # parallel (pytest-xdist)
pytest tests/jcl                           # one language (the global floor will fail; use --no-cov)
LUCILLE_REQUIRE_TOOLCHAIN=1 pytest tests/mock/integration   # fail, not skip, without GnuCOBOL 3.2 or Docker (ci.yml sets it; portability.yml does not)
python tools/coverage_floors.py            # per-language floors, after a full run

ruff check . && ruff format --check .
python tools/mypy_ratchet.py               # strict mypy; fails only on errors not in mypy-baseline.txt
python tools/mypy_ratchet.py --update      # after fixing errors, shrink the baseline
python tools/mypy_ratchet.py --rename OLD NEW   # a moved directory keeps its baselined errors (rewrites the baseline; commit it)
python tools/complexity_ratchet.py         # McCabe > 12 in src; fails on functions not in complexity-baseline.txt or more complex
python tools/complexity_ratchet.py --update   # after splitting a function, shrink the baseline (never grows it without --allow-grow)
python tools/complexity_ratchet.py --rename OLD NEW   # a moved directory keeps its baselined functions (commit the baseline)
python tools/silent_except_ratchet.py      # catch-all `except Exception` that swallows the error; fails beyond silent-except-baseline.txt
python tools/silent_except_ratchet.py --update   # after fixing handlers, shrink the baseline
lint-imports                               # import contracts in .importlinter

python tools/okf_check.py [--write]        # cobol OKF claims vs. code + every bundle's paths/links; --write refreshes generated spans
```

## Rules

- **One ruff config** for everything (`[tool.ruff]`, line length 88, ruff
  0.17.7 as pinned).
- **Complexity**: McCabe 12 everywhere in `src/lucille`, gated by
  `tools/complexity_ratchet.py` (pre-commit and the CI lint job), not by
  `ruff check`. A new function over 12, or a baselined one that grows, fails;
  extract helpers. After splitting one, run `--update` so its line goes.
  `--update --allow-grow` is only for a function that moved; never grow
  `complexity-baseline.txt` by hand, and a `# noqa: C901` hides nothing. On a
  merge conflict in the baseline, re-run `--update` on the merged tree (it
  refuses to grow the file, so a new complex function still fails).
- **No silent catch-all**: an `except Exception` (or `BaseException`) must
  leave a trace: log (at least `logger.debug(..., exc_info=True)`), warn, keep
  the error in the report's caveats, use the exception, or re-raise. ruff's
  BLE001 is run by `tools/silent_except_ratchet.py` (pre-commit and the CI lint
  job), not by `ruff check`, and `# noqa: BLE001` hides nothing. The baseline,
  `silent-except-baseline.txt`, is empty, so any silent one fails; never grow it.
- **mypy strict** over `src/lucille`, gated by the ratchet. `mypy-baseline.txt`
  is empty, so any new error fails; never widen the config or grow the baseline.
- **Coverage**: one global floor (92%) in pytest's `addopts`, plus a floor per
  language in `[tool.lucille.coverage-floors]`. Add tests with any new module.
- **OKF**: a change to covered source must touch its `.okf` topic page. A
  bundle's `log.md` and `history/` are closed archives: add no entries, and
  the hook no longer takes a log entry in place of a page. The hook and the
  Claude Code `PostToolUse` hook both run `tools/okf_staleness_check.py`;
  `tools/okf_check.py` checks the cobol bundle's claims and every bundle's
  repo paths and links.
- **Import contracts**: never add baseline exemptions to `.importlinter` or
  lines to `tests/public_imports_baseline.txt`; delete lines as the imports go
  (a stale `.importlinter` entry fails `tests/test_import_contracts.py`, a stale
  baseline line fails `tests/test_public_imports.py`).
- **The command line is a contract**: `tests/cli/golden_commands.tsv` lists
  every command path the `lucille` controller routes (nested actions that a
  group parses itself are pinned only where `EXTERNAL` names them); change
  it only to add a command, and keep a deprecated alias for anything renamed
  (`add_deprecated_alias`) until the next major release, which turns it into
  a hidden usage error naming the new spelling (`add_removed_alias`).
  A command another command now covers goes in `lucille.cli.RETIRED` (and,
  for cobol, `lucille.cobol.cli.verbs.RETIRED`): it keeps its golden line and
  still runs, no help lists it, and a use names the new spelling on stderr
  (`tests/cli/test_retired_commands.py`).
  `tests/cli/test_e2e_commands.py` runs every one of those paths for real
  through `lucille`; a new command needs a case there too.
- **No runtime dependencies** in the core. Optional extras: `mcp`, `profiling`, `postgres`.
- License AGPL-3.0-or-later. Published to PyPI via Trusted Publishing on release (`.github/workflows/release-please.yml`).
- Commits follow Conventional Commits (release-please reads them).
