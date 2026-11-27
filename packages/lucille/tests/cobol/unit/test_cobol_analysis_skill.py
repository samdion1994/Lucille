"""The `cobol-analysis` agent skill tells an AI assistant which command
answers which question. A stale command or flag there sends the assistant
to a command that fails, so every one it names is checked against the real
``lucille`` command here (its ``--help``, through the router)."""

import contextlib
import io
import re
from pathlib import Path

import pytest

from lucille.cli import main as lucille_main
from lucille.cobol.analysis.lint import RULES

SKILL_PATH = Path(__file__).resolve().parents[5] / "ai/skills/cobol-analysis/SKILL.md"


def _skill_text() -> str:
    return SKILL_PATH.read_text(encoding="utf-8")


def _table_commands() -> list[tuple[tuple[str, ...], list[str]]]:
    """(command words, flags) for every ``lucille ...`` snippet in the command
    column of the question table."""
    commands = []
    for line in _skill_text().splitlines():
        if not line.startswith("|") or "`" not in line:
            continue
        cell = line.rstrip("|").rsplit("|", 1)[-1]
        for snippet in re.findall(r"`([^`]+)`", cell):
            words = snippet.split()
            if words[:1] != ["lucille"]:
                continue
            verbs = []
            for word in words[1:]:
                if not re.fullmatch(r"[a-z][a-z0-9-]*", word):
                    break
                verbs.append(word)
            commands.append((tuple(verbs), re.findall(r"--[a-z][a-z0-9-]*", snippet)))
    return commands


def _help(words: tuple[str, ...]) -> str:
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = lucille_main([*words, "--help"])
    assert code == 0, f"`lucille {' '.join(words)} --help` failed"
    return out.getvalue()


def test_skill_frontmatter_names_the_skill():
    text = _skill_text()
    assert text.startswith("---\nname: cobol-analysis\ndescription: ")


def test_question_table_is_not_empty():
    assert len(_table_commands()) >= 20


@pytest.mark.parametrize(("words", "flags"), _table_commands())
def test_every_table_command_and_flag_exists(words, flags):
    # `analyze --tree` is the router's own form: it runs the tree scan.
    text = _help((*words, "--tree") if "--tree" in flags else words)
    for flag in flags:
        if flag == "--tree":
            continue
        assert re.search(rf"{flag}\b", text), (
            f"`lucille {' '.join(words)}` has no {flag}"
        )


def test_lint_rule_list_matches_the_analyzer():
    text = " ".join(_skill_text().split())
    words = {
        9: "nine",
        10: "ten",
        11: "eleven",
        12: "twelve",
        16: "sixteen",
        17: "seventeen",
        18: "eighteen",
        26: "twenty-six",
        27: "twenty-seven",
        28: "twenty-eight",
    }
    # Any other count is written in digits.
    assert f"`lint` runs {words.get(len(RULES), str(len(RULES)))} rules" in text
    for rule in RULES:
        assert f"`{rule}`" in text
