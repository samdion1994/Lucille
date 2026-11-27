"""The `lucille-floorplan` skill names only commands and flags that exist."""

from __future__ import annotations

import contextlib
import io
import re
from pathlib import Path

from lucille.cli import main as lucille_main

SKILL = Path(__file__).resolve().parents[5] / "ai/skills/lucille-floorplan/SKILL.md"


def _help(words: list[str]) -> str:
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        assert lucille_main([*words, "--help"]) == 0
    return out.getvalue()


def test_frontmatter_names_the_skill() -> None:
    assert SKILL.read_text("utf-8").startswith("---\nname: lucille-floorplan\n")


def test_every_command_and_flag_exists() -> None:
    text = SKILL.read_text("utf-8")
    verbs = set(re.findall(r"`lucille floorplan (\w+)", text))
    assert verbs == {"build", "describe", "serve", "query"}
    flags = set(re.findall(r"`(--[a-z-]+)", text))
    assert flags
    pages = {verb: _help(["floorplan", verb]) for verb in verbs}
    for flag in flags:
        assert any(flag in page for page in pages.values()), flag
    assert "--lint" in pages["build"]


def test_the_example_architecture_is_valid() -> None:
    import json

    from lucille.workspace.floorplan.architecture import parse_architecture

    block = SKILL.read_text("utf-8").split("```json", 1)[1].split("```", 1)[0]
    arch = parse_architecture(json.loads(block))
    assert [n.id for n in arch.nodes][:2] == ["rating", "rating.rules"]
