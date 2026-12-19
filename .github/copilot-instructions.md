# Copilot instructions for lucille

These are the instructions for GitHub Copilot working on the lucille
repository itself. The full contributor guide is the root `CLAUDE.md`; read
it before changing code, and read the `CLAUDE.md` beside the language you
touch (`packages/lucille/src/lucille/<lang>/CLAUDE.md`). Where this file and
`CLAUDE.md` differ, `CLAUDE.md` wins.

## What this is

One Python distribution, `lucille`, for IBM mainframe code: parsers, static
analyzers and a COBOL unit-test runner, one subpackage per language/role under
`packages/lucille/src/lucille/` (`cobol`, `jcl`, `pl1`, `asm`, `defs`, `scan`,
`workspace`, `mock`, `mcp`, `core`, plus the `cli` controller). Start at
`packages/lucille/.okf/index.md`, then load the knowledge bundle
(`packages/lucille/.okf/<lang>/`) for the language you are touching.

## Commands

Run from `packages/lucille/` with the workspace venv (`uv sync --all-packages`
at the repository root creates `.venv`). Python 3.11 or later.

```bash
pytest -n auto -q                          # everything, with the coverage floor
pytest tests/jcl --no-cov                  # one language
ruff check . && ruff format --check .
python tools/mypy_ratchet.py               # strict mypy against mypy-baseline.txt
python tools/complexity_ratchet.py         # McCabe > 12 against complexity-baseline.txt
python tools/silent_except_ratchet.py      # silent catch-all handlers against silent-except-baseline.txt
lint-imports --no-cache                    # import contracts in .importlinter
python tools/okf_check.py                  # cobol OKF claims vs. code + bundle paths/links
```

## Rules that a change most often breaks

- Imports between subpackages point one way:
  `cli > mcp > (mock | workspace) > scan > cobol > (jcl | pl1 | asm | defs) > core`.
  Never add baseline exemptions to `.importlinter` or lines to
  `tests/public_imports_baseline.txt`.
- A change to OKF-covered source must touch its `.okf` page (a bundle's
  `log.md` is a closed archive and does not count); the pre-commit hook checks it
  (`git config core.hooksPath .githooks`).
- The command line is a contract: `tests/cli/golden_commands.tsv` lists every
  command path; add to it only for a new command, with a case in
  `tests/cli/test_e2e_commands.py`.
- No runtime dependencies in the core. Only `lucille.mcp` imports the MCP SDK.
- Add type annotations to what you touch (mypy strict, gated by the ratchet);
  never grow `mypy-baseline.txt` by hand. Add tests with any new module.
- McCabe complexity 12 is enforced in all of `src/lucille` by
  `tools/complexity_ratchet.py`: a new function over 12, or a baselined one in
  `complexity-baseline.txt` that grows, fails. Extract helpers; never grow the
  baseline by hand.
- No silent catch-all: `tools/silent_except_ratchet.py` runs ruff's BLE001 and
  fails on an `except Exception` that swallows the error (no log, warning,
  re-raise or use of the exception) beyond `silent-except-baseline.txt`. Log at
  least at debug (`logger.debug(..., exc_info=True)`); `# noqa: BLE001` hides
  nothing.
- Commits follow Conventional Commits (release-please reads them).

## The AI integration

The shipped skills live only in `ai/skills/`. The Claude Code plugins are
`.claude-plugin/marketplace.json` (hooks in `ai/plugins/<name>/hooks/`); the
Copilot plugin is `.github/plugin/marketplace.json` and
`.github/plugin/plugin.json`. Keep the two in step: the same skills and the
same MCP server, run through `uvx` from the plugin's own `packages/lucille`, never
an unpinned git URL. `tests/cobol/contracts/test_claude_plugin.py` checks the
Claude plugins; `test_copilot_plugin.py` checks the Copilot plugin and that it
matches them.
