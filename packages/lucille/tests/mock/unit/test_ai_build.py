"""``ai/`` holds the only copy of the shipped skills and plugin hooks in git.
A built wheel carries them inside the package (``hatch_build.py``), and a
checkout or editable install reads them from ``ai/`` directly."""

from __future__ import annotations

import zipfile
from pathlib import Path

import pytest

from lucille.mock.project.skills import PLUGIN_HOOKS_ROOT, SKILL_NAMES, SKILLS_ROOT

PACKAGE = Path(__file__).resolve().parents[3]
REPO = PACKAGE.parents[1]


def test_a_checkout_reads_the_repository_copies() -> None:
    assert SKILLS_ROOT.resolve() == (REPO / "ai" / "skills").resolve()
    assert (
        PLUGIN_HOOKS_ROOT.resolve()
        == (REPO / "ai" / "plugins" / "cobol-testing" / "hooks").resolve()
    )


def test_nothing_is_copied_into_the_source_tree() -> None:
    assert not (PACKAGE / "src" / "lucille" / "_data").exists()
    cli = PACKAGE / "src" / "lucille" / "mock" / "cli"
    assert not (cli / "skills").exists()
    assert not (cli / "plugin_hooks").exists()


@pytest.mark.slow
def test_the_wheel_carries_the_skills_and_hooks(tmp_path: Path) -> None:
    builder_module = pytest.importorskip("hatchling.builders.wheel")
    builder = builder_module.WheelBuilder(str(PACKAGE))
    (wheel,) = builder.build(directory=str(tmp_path), versions=["standard"])
    names = set(zipfile.ZipFile(wheel).namelist())
    for name in SKILL_NAMES:
        assert f"lucille/_data/skills/{name}/SKILL.md" in names
    assert "lucille/_data/plugin_hooks/hooks.json" in names
    assert not any(n.startswith(("ai/", "lucille/mock/cli/skills/")) for n in names)
    assert not any(n.startswith("lucille/mock/cli/plugin_hooks/") for n in names)
