"""Copies the packaged end-user Claude Code skills to a target directory.

lucille mock ships four skills (``ai/skills/`` in the repository, copied into
the package at build time):
`lucille mock` (a SKILL.md plus reference/ files teaching an AI assistant how
to scaffold and run .cut tests), `cobol-test` (the end-to-end job:
understand, plan, intent assertions, report), `lucille-mock-setup` (sets a
repository / VS Code workspace up for lucille mock and its extension: asks
for copybook folders etc., writes lucille.toml and .vscode/settings.json) and
`cobol-analysis` (the lucille cobol analysis skill; this is its one
source). A build puts them, with the plugin hooks, under ``lucille/_data/``
(no __init__.py: a data folder, not a package). This
module is the implementation behind `lucille mock skills install`; kept
separate from cli/commands/skills.py so that module's _cmd_skills_install can
defer-import it like every other subcommand's dependencies.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

from lucille.core.output import render
from lucille.mock._state import ensure_migrated, plugins_dir

_HERE = Path(__file__).resolve().parent
#: The repository root of a checkout (``src/lucille/mock/cli`` -> up six).
_REPO = _HERE.parents[5] if len(_HERE.parents) > 5 else _HERE
#: ``lucille/_data`` in a wheel, sdist or the Nuitka binary.
_DATA = _HERE.parents[1] / "_data"


def _ai_path(packaged: str, in_repo: str) -> Path:
    """The packaged copy (wheel, sdist), else the repository's ``ai/`` copy
    (an editable install or a checkout): ``hatch_build.py`` copies one into
    the other at build time, so git holds only ``ai/``."""
    here = _DATA / packaged
    return here if here.is_dir() else _REPO / in_repo


SKILLS_ROOT = _ai_path("skills", "ai/skills")
SOURCE_DIR = SKILLS_ROOT / "lucille-mock"
# Install order: the orchestrator's two dependencies first, so a partial
# install (an unexpected copy error) never leaves cobol-test pointing at
# skills that are not there. lucille-mock-setup stands alone.
SKILL_NAMES = (
    "lucille-mock",
    "cobol-analysis",
    "cobol-test",
    "lucille-mock-setup",
    "lucille-floorplan",
)


class SkillTargetExistsError(Exception):
    """Raised when the install target exists and --force wasn't given."""

    def __init__(self, target: Path) -> None:
        self.target = target
        super().__init__(f"{target} already exists; use --force to overwrite")


# Which assistant a skill install is for. The skills are plain Agent Skills
# (a directory holding SKILL.md with `name`/`description` frontmatter plus
# reference files -- the open format at github.com/agentskills/agentskills),
# so the same files serve both; only the directory each assistant scans
# differs. GitHub Copilot (cloud agent, CLI, VS Code and JetBrains agent
# mode) reads personal skills from ~/.copilot/skills and project skills
# from .github/skills, .claude/skills or .agents/skills (GitHub Docs,
# "About agent skills", checked 2026-10-04).
CLAUDE = "claude"
COPILOT = "copilot"
TARGETS = (CLAUDE, COPILOT)
TARGET_LABELS = {CLAUDE: "Claude Code", COPILOT: "GitHub Copilot"}
# (user-level directory under ~, project-level directory under cwd)
_TARGET_DIRS = {
    CLAUDE: (".claude", ".claude"),
    COPILOT: (".copilot", ".github"),
}


def skills_dir(project: bool, target: str = CLAUDE) -> Path:
    """The directory `target` scans for skills: under the home directory,
    or under the current directory for --project."""
    user_dir, project_dir = _TARGET_DIRS[target]
    if project:
        return Path.cwd() / project_dir / "skills"
    return Path.home() / user_dir / "skills"


def resolve_target(
    project: bool, name: str = "lucille-mock", target: str = CLAUDE
) -> Path:
    """Where `lucille mock skills install` writes skill `name` to: the user's
    home directory by default (the skill's content isn't project-specific,
    so a global install works across every COBOL repo tested with
    lucille mock), the current directory with --project. `target` picks the
    assistant: ~/.claude/skills (./.claude/skills) for Claude Code,
    ~/.copilot/skills (./.github/skills) for GitHub Copilot."""
    return skills_dir(project, target) / name


def install_skill(
    target: Path, *, force: bool = False, name: str = "lucille-mock"
) -> None:
    """Copy the packaged skill directory `name` to `target`.

    Fail-closed: refuses (raises SkillTargetExistsError, leaving `target`
    untouched) if it already exists and `force` is False, so a user's
    local edits to a previously installed copy are never silently
    clobbered.
    """
    # is_symlink() is checked alongside exists() because exists() follows
    # symlinks: a dangling symlink target (its referent gone) is still an
    # occupied directory entry that copytree would crash on, and still the
    # user's setup to protect (2026-08-12 audit Finding 5).
    occupied = target.exists() or target.is_symlink()
    if occupied and not force:
        raise SkillTargetExistsError(target)
    if occupied:
        # rmtree refuses a non-directory (a plain file, or a symlink even
        # when it points at a directory) -- unlink removes just the path
        # entry in both cases, without following a symlink into deleting
        # whatever it points at.
        if target.is_dir() and not target.is_symlink():
            shutil.rmtree(target)
        else:
            target.unlink()
    shutil.copytree(SKILLS_ROOT / name, target)


# --- Local plugin export (`lucille mock skills plugin`) ----------------------
#
# The repository root is itself a plugin marketplace (.claude-plugin/), but
# a pip install has no repository: the wheel only carries the skills and
# the hooks. This
# writes a self-contained local marketplace from the packaged copy, so
# `/plugin marketplace add <dir>` works with no clone and no network.

PLUGIN_NAME = "cobol-testing"
LOCAL_MARKETPLACE_NAME = "lucille-local"
# The same fields as the cobol-testing entry of the repository's
# .claude-plugin/marketplace.json, minus `skills` (the export puts them in
# the plugin's default skills/ folder), `hooks` (hooks/hooks.json) and
# `version` (taken from the installed package).
# tests/mock/unit/test_cobol_testing_plugin.py keeps the two in step.
#: The plugin's hooks (`lucille mock affected --hook` after an edit).
PLUGIN_HOOKS_ROOT = _ai_path("plugin_hooks", "ai/plugins/cobol-testing/hooks")

PLUGIN_MANIFEST: dict[str, Any] = {
    "name": PLUGIN_NAME,
    "description": (
        "Test COBOL programs with AI: understand a program with lucille cobol, "
        "build and run a lucille mock suite under GnuCOBOL with assertions "
        "grounded in its business rules, and get an HTML report of every "
        "step and what each test proves."
    ),
    "author": {"name": "Samuel Dion"},
    "homepage": "https://github.com/Landparty/lucille",
    "license": "AGPL-3.0-or-later",
    "keywords": ["cobol", "mainframe", "testing", "gnucobol", "mocking"],
}


MARKETPLACE_DESCRIPTION = (
    "lucille's Claude Code plugins: AI-assisted COBOL testing with "
    "lucille cobol and GnuCOBOL."
)


class PluginTargetError(Exception):
    """The export directory exists and may not be replaced."""


def default_plugin_dir() -> Path:
    ensure_migrated()
    return plugins_dir() / "claude-plugin"


def _is_previous_export(target: Path) -> bool:
    manifest = target / ".claude-plugin" / "marketplace.json"
    try:
        data = json.loads(manifest.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return isinstance(data, dict) and data.get("name") == LOCAL_MARKETPLACE_NAME


def export_plugin(target: Path, *, version: str, force: bool = False) -> Path:
    """Write a local marketplace holding the cobol-testing plugin to `target`
    and return the plugin's own directory.

    Layout::

        target/.claude-plugin/marketplace.json
        target/cobol-testing/.claude-plugin/plugin.json
        target/cobol-testing/skills/<each of SKILL_NAMES>/
        target/cobol-testing/hooks/hooks.json

    Fail-closed: an existing `target` is replaced only with `force`, and
    only when it is an earlier export (its marketplace.json names
    LOCAL_MARKETPLACE_NAME). An empty directory is fine. Anything else is
    refused even with `force`, so a mistyped path never deletes a
    user's directory.
    """
    if target.exists() and not target.is_dir():
        raise PluginTargetError(f"{target} exists and is not a directory")
    occupied = target.is_symlink() or (target.exists() and any(target.iterdir()))
    if occupied:
        if not _is_previous_export(target):
            raise PluginTargetError(
                f"{target} is not empty and is not an earlier lucille mock plugin "
                "export; choose another directory"
            )
        if not force:
            raise PluginTargetError(
                f"{target} already holds a plugin export; use --force to replace it"
            )
        shutil.rmtree(target)

    plugin_dir = target / PLUGIN_NAME
    (target / ".claude-plugin").mkdir(parents=True, exist_ok=True)
    (plugin_dir / ".claude-plugin").mkdir(parents=True)
    for name in SKILL_NAMES:
        shutil.copytree(SKILLS_ROOT / name, plugin_dir / "skills" / name)
    # hooks/hooks.json is where Claude Code looks by default, so the
    # exported manifest needs no "hooks" key.
    shutil.copytree(PLUGIN_HOOKS_ROOT, plugin_dir / "hooks")
    manifest = {**PLUGIN_MANIFEST, "version": version}
    (plugin_dir / ".claude-plugin" / "plugin.json").write_text(
        render(manifest), encoding="utf-8"
    )
    marketplace = {
        "name": LOCAL_MARKETPLACE_NAME,
        "owner": PLUGIN_MANIFEST["author"],
        "metadata": {"description": MARKETPLACE_DESCRIPTION},
        "plugins": [
            {
                "name": PLUGIN_NAME,
                "source": f"./{PLUGIN_NAME}",
                "description": PLUGIN_MANIFEST["description"],
                "version": version,
            }
        ],
    }
    (target / ".claude-plugin" / "marketplace.json").write_text(
        render(marketplace), encoding="utf-8"
    )
    return plugin_dir
