"""GitHub workflow hygiene: a third-party action runs from a commit SHA,
never a moving ref (#24), and release-please is wired up (#68)."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[4]
WORKFLOWS = REPO / ".github" / "workflows"

_USES = re.compile(r"^\s*-?\s*uses:\s*(\S+)(.*)$", re.MULTILINE)


def _workflows() -> list[Path]:
    return sorted(WORKFLOWS.glob("*.yml")) + sorted(
        (REPO / "actions").glob("*/action.yml")
    )


@pytest.mark.parametrize(
    "path", _workflows(), ids=lambda p: p.parent.name + "/" + p.name
)
def test_every_action_is_pinned_to_a_commit(path: Path) -> None:
    """A tag can be moved to other code after review; a commit cannot. Every
    action, GitHub's own included, is pinned to a SHA with its version in a
    comment (`uses: owner/repo@<sha> # vX.Y.Z`) so Dependabot can bump it."""
    for ref, rest in _USES.findall(path.read_text(encoding="utf-8")):
        if ref.startswith(("./", "docker://")):
            continue
        assert re.search(r"@[0-9a-f]{40}$", ref), f"{path.name}: {ref} is not a SHA"
        assert re.match(r"\s*# v\d", rest), f"{path.name}: {ref} names no version"


def test_the_droid_review_workflow_is_gone() -> None:
    # #24: it ran an unpinned third-party action with a write token.
    assert not (WORKFLOWS / "droid-review.yml").exists()


def test_release_please_is_wired() -> None:
    workflow = (WORKFLOWS / "release-please.yml").read_text(encoding="utf-8")
    assert "googleapis/release-please-action@" in workflow
    assert "release-please-config.json" in workflow
    assert "branches: [main]" in workflow
    config = json.loads((REPO / "release-please-config.json").read_text())
    package = config["packages"]["packages/lucille"]
    # A release-as pin would propose the same version after every release.
    assert "release-as" not in package
    manifest = json.loads((REPO / ".release-please-manifest.json").read_text())
    # release-please bumps the manifest and the package together: a fixed
    # number here failed after every release (it said 1.0.0 at 2.0.0).
    init = REPO / "packages" / "lucille" / "src" / "lucille" / "__init__.py"
    released = re.search(r'__version__ = "([^"]+)"', init.read_text(encoding="utf-8"))
    assert released is not None
    assert manifest["packages/lucille"] == released.group(1)
    changelog = REPO / "packages" / "lucille" / package["changelog-path"]
    assert changelog.is_file()


def test_release_jobs_read_the_package_path_outputs() -> None:
    # 2026-12-08 hunt: the action prefixes outputs with the package path, so
    # `outputs.release_created` was never set and no release built anything.
    workflow = (WORKFLOWS / "release-please.yml").read_text(encoding="utf-8")
    config = json.loads((REPO / "release-please-config.json").read_text())
    for path in config["packages"]:
        if path == ".":
            continue
        assert f"outputs['{path}--release_created']" in workflow
        assert f"outputs['{path}--tag_name']" in workflow
    assert "steps.release.outputs.release_created" not in workflow
    assert "steps.release.outputs.tag_name" not in workflow


def test_the_portability_workflow_covers_the_declared_platforms() -> None:
    # #64: Windows, macOS and the newest declared Python, on manual dispatch.
    workflow = (WORKFLOWS / "portability.yml").read_text(encoding="utf-8")
    on = workflow[workflow.index("\non:") : workflow.index("\npermissions:")]
    assert "workflow_dispatch" in on
    assert "push" not in on and "pull_request" not in on
    for os_name in ("windows-latest", "macos-latest", "ubuntu-latest"):
        assert f"os: {os_name}" in workflow
    pyproject = (REPO / "packages" / "lucille" / "pyproject.toml").read_text()
    newest = max(
        re.findall(r"Programming Language :: Python :: 3\.(\d+)", pyproject),
        key=int,
    )
    assert f'python: "3.{newest}"' in workflow
