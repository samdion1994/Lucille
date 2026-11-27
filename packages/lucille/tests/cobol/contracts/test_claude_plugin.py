"""The ``cobol`` Claude Code plugin in the repository's marketplace
(``.claude-plugin/marketplace.json``) points at things that exist and carries
the package version (release-please bumps it)."""

from __future__ import annotations

import json
import subprocess
import tomllib
from pathlib import Path

import pytest

pytestmark = pytest.mark.contract

ROOT = Path(__file__).resolve().parents[3]


REPO = ROOT.parents[1]
MARKET = REPO / ".claude-plugin" / "marketplace.json"


def _version() -> str:
    data = tomllib.loads((ROOT / "pyproject.toml").read_text())
    return str(data["project"]["version"])


def _entry(name: str) -> dict[str, object]:
    market = json.loads(MARKET.read_text())
    (entry,) = [p for p in market["plugins"] if p["name"] == name]
    return dict(entry)


def test_cobol_plugin_points_at_the_skill_and_the_server() -> None:
    plugin = _entry("cobol")
    assert plugin["source"] == "./"
    assert plugin["version"] == _version()
    assert plugin["skills"] == [
        "./ai/skills/cobol-analysis",
        "./ai/skills/lucille-floorplan",
    ]
    assert (REPO / "ai/skills/cobol-analysis/SKILL.md").is_file()
    server = plugin["mcpServers"]["lucille"]  # type: ignore[index]
    assert server["command"] == "uvx"
    args = server["args"]
    assert args[0] == "--from"
    # The plugin's own copy of lucille, never the default branch (#85).
    assert args[1] == "${CLAUDE_PLUGIN_ROOT}/packages/lucille[mcp]"
    assert args[2:4] == ["lu", "mcp"]


def test_release_please_bumps_every_plugin_version() -> None:
    config = json.loads((REPO / "release-please-config.json").read_text())
    extra = config["packages"]["packages/lucille"]["extra-files"]
    paths = {(f["path"], f.get("jsonpath")) for f in extra if isinstance(f, dict)}
    market = json.loads(MARKET.read_text())
    for i, _ in enumerate(market["plugins"]):
        assert ("/.claude-plugin/marketplace.json", f"$.plugins[{i}].version") in paths


def test_cobol_plugin_hooks_are_the_hooks_file() -> None:
    hooks = json.loads((REPO / "ai/plugins/cobol/hooks/hooks.json").read_text())
    inline = _entry("cobol")["hooks"]
    # The marketplace entry is the manifest, and an entry's hooks must be
    # inline; the file is the same hooks with paths from the plugin folder.
    text = json.dumps(hooks["hooks"]).replace(
        "${CLAUDE_PLUGIN_ROOT}/hooks/", "${CLAUDE_PLUGIN_ROOT}/ai/plugins/cobol/hooks/"
    )
    assert json.loads(text) == inline


def _executable_in_git(path: Path) -> bool:
    """The file's mode in git's index (100755), what a clone on any OS gets;
    Windows has no executable bit to stat. Falls back to the mode on disk
    outside a git checkout."""
    try:
        out = subprocess.run(
            ["git", "ls-files", "-s", "--", path.name],
            cwd=path.parent,
            capture_output=True,
            text=True,
            check=True,
        ).stdout
    except (OSError, subprocess.CalledProcessError):
        out = ""
    if out:
        return out.split()[0] == "100755"
    return bool(path.stat().st_mode & 0o111)


def test_plugin_hook_runs_check_after_edits() -> None:
    hooks = {"hooks": _entry("cobol")["hooks"]}
    (entry,) = hooks["hooks"]["PostToolUse"]
    assert set(entry["matcher"].split("|")) == {"Edit", "Write", "MultiEdit"}
    (hook,) = entry["hooks"]
    assert hook["type"] == "command"
    assert (
        "${CLAUDE_PLUGIN_ROOT}/ai/plugins/cobol/hooks/check-edit.sh" in hook["command"]
    )
    script = REPO / "ai/plugins/cobol/hooks" / "check-edit.sh"
    assert _executable_in_git(script), "the hook script must be executable"
    text = script.read_text()
    assert "cobol check edits --hook" in text
    assert "git+https://" not in text
    assert "/packages/lucille" in text
    # Only the check's own findings may block the agent (exit 2).
    assert "^lu cobol check edits:" in text


def test_plugin_hook_script_end_to_end(tmp_path: Path) -> None:
    import os
    import shutil
    import subprocess
    import sys

    if shutil.which("sh") is None:  # pragma: no cover - Windows without sh
        pytest.skip("no POSIX shell")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    shim = bin_dir / "lu"
    shim.write_text(f'#!/bin/sh\nexec "{sys.executable}" -m lucille "$@"\n')
    shim.chmod(0o755)
    env = {**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}"}
    script = str(REPO / "ai/plugins/cobol/hooks" / "check-edit.sh")

    def run(event: dict[str, object], **extra: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["sh", script],
            input=json.dumps(event),
            capture_output=True,
            text=True,
            env={**env, **extra},
            check=False,
        )

    other = run({"tool_input": {"file_path": str(tmp_path / "notes.md")}})
    assert other.returncode == 0 and other.stderr == ""

    program = tmp_path / "BAD.cbl"
    program.write_text(
        "       IDENTIFICATION DIVISION.\n       PROGRAM-ID. BAD.\n"
        "       PROCEDURE DIVISION.\n           PERFORM NOWHERE\n           STOP RUN.\n"
    )
    event = {"tool_input": {"file_path": str(program)}, "cwd": str(tmp_path)}
    broken = run(event)
    assert broken.returncode == 2, broken.stderr
    assert "lu cobol check edits: this edit broke" in broken.stderr
    assert "NOWHERE" in broken.stderr
    assert run(event, COBOL_CHECK_HOOK="off").returncode == 0


@pytest.mark.parametrize("name", ["check-edit.sh", "ask-prompt.sh"])
def test_plugin_hooks_run_the_plugins_own_lucille(tmp_path: Path, name: str) -> None:
    """#85: without lucille on PATH the hooks run the lucille source shipped
    with the plugin through uvx, not the repository's default branch."""
    import os
    import shutil
    import subprocess

    if shutil.which("sh") is None:  # pragma: no cover - Windows without sh
        pytest.skip("no POSIX shell")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    record = tmp_path / "uvx-args"
    shim = bin_dir / "uvx"
    shim.write_text(f'#!/bin/sh\nprintf "%s\\n" "$@" > "{record}"\nexit 0\n')
    shim.chmod(0o755)
    # Only the tools the hooks use, so no lucille on the machine is found.
    for tool in ("sh", "cat", "dirname", "grep", "mktemp", "rm"):
        found = shutil.which(tool)
        if found:
            (bin_dir / tool).symlink_to(found)
    path = str(bin_dir)
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith("COBOL_") and k != "CLAUDE_PLUGIN_ROOT"
    }
    program = tmp_path / "A.cbl"
    program.write_text("       IDENTIFICATION DIVISION.\n")
    subprocess.run(
        ["sh", str(REPO / "ai/plugins/cobol/hooks" / name)],
        input=json.dumps({"tool_input": {"file_path": str(program)}}),
        capture_output=True,
        text=True,
        env={**env, "PATH": path},
        check=False,
    )
    assert record.exists(), "the hook did not run uvx"
    args = record.read_text().splitlines()
    source = Path(args[args.index("--from") + 1])
    assert source.resolve() == (REPO / "packages/lucille").resolve()


@pytest.mark.parametrize("name", ["check-edit.sh", "ask-prompt.sh"])
def test_plugin_hooks_fall_back_to_lu_on_path(tmp_path: Path, name: str) -> None:
    """Without uvx the hooks run ``lu`` from PATH (the command was renamed from
    ``lucille``; a fallback that still ran ``lucille`` checked nothing)."""
    import os
    import shutil
    import subprocess

    if shutil.which("sh") is None:  # pragma: no cover - Windows without sh
        pytest.skip("no POSIX shell")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    record = tmp_path / "lu-args"
    shim = bin_dir / "lu"
    shim.write_text(f'#!/bin/sh\nprintf "%s\\n" "$@" > "{record}"\nexit 0\n')
    shim.chmod(0o755)
    # No uvx: only the tools the hooks use.
    for tool in ("sh", "cat", "dirname", "grep", "mktemp", "rm"):
        found = shutil.which(tool)
        if found:
            (bin_dir / tool).symlink_to(found)
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith("COBOL_") and k != "CLAUDE_PLUGIN_ROOT"
    }
    program = tmp_path / "A.cbl"
    program.write_text("       IDENTIFICATION DIVISION.\n")
    result = subprocess.run(
        ["sh", str(REPO / "ai/plugins/cobol/hooks" / name)],
        input=json.dumps({"tool_input": {"file_path": str(program)}}),
        capture_output=True,
        text=True,
        env={**env, "PATH": str(bin_dir)},
        check=False,
    )
    assert "lucille: not found" not in result.stderr
    assert record.exists(), "the hook did not run lu"
    expected = "cobol" if name == "check-edit.sh" else "ask"
    assert record.read_text().splitlines()[0] == expected


def _cache_key_globs() -> list[str]:
    data = tomllib.loads((ROOT / "pyproject.toml").read_text())
    keys = data.get("tool", {}).get("uv", {}).get("cache-keys", [])
    return [k["file"] for k in keys if isinstance(k, dict) and "file" in k]


def _ai_sources() -> list[str]:
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "hatch_build", ROOT / "hatch_build.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return list(module.AI_FILES)


def test_uvx_rebuilds_when_the_shipped_files_change() -> None:
    """#184: uv caches the wheel it builds from ``packages/lucille`` and, by
    default, rebuilds only when ``pyproject.toml`` changes, so the plugin's
    uvx hooks and server would keep running the first lucille they built.
    Every file that goes into the wheel must be a cache key."""
    globs = _cache_key_globs()
    for needed in ("pyproject.toml", "hatch_build.py", "src/**/*"):
        assert needed in globs
    for source in _ai_sources():
        assert f"../../{source}/**/*" in globs
