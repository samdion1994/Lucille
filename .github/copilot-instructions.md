# Copilot instructions for lucille

Instructions for GitHub Copilot working on the **lucille** repository.

Read [`AGENTS.md`](../AGENTS.md) first — it is the single source of truth for
repository architecture, import layers, commands, ratchets, OKF rules, and CLI
contracts. Before editing a subpackage, read its `AGENTS.md`
(`packages/lucille/src/lucille/<pkg>/AGENTS.md`) and load the matching
knowledge bundle (`packages/lucille/.okf/<pkg>/index.md`).

## GitHub Copilot–specific setup

- **Shipped Copilot plugin (`.github/plugin/`)**:
  - `.github/plugin/marketplace.json` and `.github/plugin/plugin.json` define the `lucille` Copilot plugin.
  - `.github/plugin/plugin.json` must remain the only Copilot plugin manifest at the repository root (do not add `plugin.json`, `.plugin/plugin.json`, or `.claude-plugin/plugin.json`).
  - Keep it in step with the Claude Code plugins (`.claude-plugin/marketplace.json`): identical skills from `ai/skills/` and the same `lu mcp` stdio server invoked via `uvx --from ${PLUGIN_ROOT}/packages/lucille[mcp] lu mcp` (never an unpinned git URL).
  - Verify changes with `pytest tests/cobol/contracts/test_copilot_plugin.py --no-cov` from `packages/lucille/`.
