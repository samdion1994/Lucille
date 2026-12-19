# CLAUDE.md

Guidance for Claude Code in the **lucille** repository.

Read [`AGENTS.md`](AGENTS.md) first — it is the single source of truth for
repository architecture, import layers, commands, ratchets, OKF rules, and CLI
contracts. Before editing a subpackage, read its `AGENTS.md`
(`packages/lucille/src/lucille/<pkg>/AGENTS.md`) and load the matching
knowledge bundle (`packages/lucille/.okf/<pkg>/index.md`).

## Claude Code–specific setup

- **Hooks (`.claude/settings.json`)**:
  - `PreToolUse` blocks direct edits to generated coverage artifacts (`.coverage`, `coverage.xml`, `htmlcov/`).
  - `PostToolUse` runs `.venv/bin/ruff format` + `ruff check --fix` on edited `.py` files and runs `packages/lucille/tools/okf_staleness_check.py` to remind you when a source edit requires an `.okf/` topic page update.
- **Dev-time agents & skills (`.claude/`)**:
  - `.claude/agents/regression-detector.md`
  - `.claude/skills/coverage-gap/`, `.claude/skills/gen-test/`, `.claude/skills/lucille-mock-dev/`
- **Shipped Claude Code plugins (`.claude-plugin/marketplace.json`)**:
  - Defines the `cobol` and `cobol-testing` plugins, whose hook scripts live in `ai/plugins/<name>/hooks/` and whose shipped skills live only in `ai/skills/` (copied into builds by `packages/lucille/hatch_build.py`).
  - Keep in step with the GitHub Copilot plugin (`.github/plugin/`); verify with `pytest tests/cobol/contracts/test_claude_plugin.py tests/cobol/contracts/test_copilot_plugin.py --no-cov`.
