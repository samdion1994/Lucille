"""The ``lucille`` GitHub Copilot plugin (``.github/plugin/``) points at things
that exist, runs the plugin's own copy of lucille, matches the Claude Code
plugins' skills and server, and carries the package version (release-please
bumps it)."""

from __future__ import annotations

import json
import tomllib
from pathlib import Path

import pytest

pytestmark = pytest.mark.contract

ROOT = Path(__file__).resolve().parents[3]
REPO = ROOT.parents[1]
COPILOT = REPO / ".github" / "plugin"
CLAUDE_MARKET = REPO / ".claude-plugin" / "marketplace.json"


def _json(path: Path) -> dict[str, object]:
    return dict(json.loads(path.read_text(encoding="utf-8")))


def _version() -> str:
    data = tomllib.loads((ROOT / "pyproject.toml").read_text())
    return str(data["project"]["version"])


def _claude_entries() -> dict[str, dict[str, object]]:
    market = _json(CLAUDE_MARKET)
    return {p["name"]: p for p in market["plugins"]}  # type: ignore[attr-defined]


def test_marketplace_lists_the_plugin_at_the_repository_root() -> None:
    market = _json(COPILOT / "marketplace.json")
    assert market["name"] == "lucille"
    (entry,) = market["plugins"]  # type: ignore[misc]
    assert entry["name"] == "lucille"
    # Relative to the repository root, so the plugin's manifest is
    # .github/plugin/plugin.json and packages/lucille ships with the plugin.
    assert entry["source"] == "./"
    assert entry["version"] == _version()


def test_plugin_manifest_is_the_only_one_copilot_finds_at_the_root() -> None:
    # Copilot reads the first of these it finds; only .github/plugin/plugin.json
    # may exist, or another manifest would shadow it.
    for name in (".plugin/plugin.json", "plugin.json", ".claude-plugin/plugin.json"):
        assert not (REPO / name).exists(), name
    plugin = _json(COPILOT / "plugin.json")
    assert plugin["name"] == "lucille"
    assert plugin["version"] == _version()


def test_plugin_brings_every_skill_the_claude_plugins_bring() -> None:
    plugin = _json(COPILOT / "plugin.json")
    skills = plugin["skills"]
    assert isinstance(skills, list)
    for skill in skills:
        assert (REPO / skill / "SKILL.md").is_file(), skill
    claude = {
        skill
        for entry in _claude_entries().values()
        for skill in entry["skills"]  # type: ignore[attr-defined]
    }
    assert set(skills) == claude


def test_plugin_server_is_the_claude_plugins_server() -> None:
    server = _json(COPILOT / "plugin.json")["mcpServers"]["lucille"]  # type: ignore[index]
    claude = _claude_entries()["cobol"]["mcpServers"]["lucille"]  # type: ignore[index]
    assert server["type"] == "stdio"
    assert server["command"] == claude["command"] == "uvx"
    # The plugin's own copy of lucille, never the default branch (#85);
    # Copilot expands PLUGIN_ROOT where Claude Code expands CLAUDE_PLUGIN_ROOT.
    assert server["args"][1] == "${PLUGIN_ROOT}/packages/lucille[mcp]"
    assert [server["args"][0], *server["args"][2:]] == [
        claude["args"][0],
        *claude["args"][2:],
    ]
    assert (REPO / "packages/lucille/pyproject.toml").is_file()


def test_release_please_bumps_the_copilot_versions() -> None:
    config = _json(REPO / "release-please-config.json")
    extra = config["packages"]["packages/lucille"]["extra-files"]  # type: ignore[index]
    paths = {(f["path"], f.get("jsonpath")) for f in extra if isinstance(f, dict)}
    assert ("/.github/plugin/marketplace.json", "$.plugins[0].version") in paths
    assert ("/.github/plugin/plugin.json", "$.version") in paths
