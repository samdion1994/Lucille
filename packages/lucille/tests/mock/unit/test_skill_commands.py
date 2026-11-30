"""Every ``lu ...`` command line in a shipped skill's ``bash`` blocks is a
command an assistant will run as written. Each one is checked against the
real ``lu`` command here: the command path has to exist (its own ``--help``
names it) and so does every flag on the line."""

import contextlib
import io
import re

import pytest

from lucille.cli import main as lucille_main
from lucille.mock.project.skills import SKILLS_ROOT

_WORD = re.compile(r"[a-z][a-z0-9-]*")


def _bash_commands() -> list[tuple[str, tuple[str, ...], tuple[str, ...]]]:
    """(skill file, command words, flags) for each ``lu`` line of a bash block."""
    found = []
    for path in sorted(SKILLS_ROOT.rglob("*.md")):
        in_bash = False
        for line in path.read_text(encoding="utf-8").splitlines():
            stripped = line.strip()
            if stripped.startswith("```"):
                in_bash = stripped == "```bash"
                continue
            if not in_bash:
                continue
            for part in stripped.split("#", 1)[0].split("&&"):
                words = part.split()
                if words[:1] != ["lu"]:
                    continue
                verbs = []
                for word in words[1:]:
                    if not _WORD.fullmatch(word):
                        break
                    verbs.append(word)
                flags = tuple(re.findall(r"(?<!\S)--[a-z][a-z0-9-]*", part))
                name = str(path.relative_to(SKILLS_ROOT))
                found.append((name, tuple(verbs), flags))
    return sorted(set(found))


def _help(words: tuple[str, ...]) -> tuple[int, str]:
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        try:
            code = lucille_main([*words, "--help"])
        except SystemExit as exit_:
            code = exit_.code if isinstance(exit_.code, int) else 1
    return code, out.getvalue()


def _resolve(verbs: tuple[str, ...]) -> tuple[tuple[str, ...], str]:
    """The longest prefix of ``verbs`` that is a command of its own (the
    words after it are arguments), and that command's help."""
    for end in range(len(verbs), 0, -1):
        code, text = _help(verbs[:end])
        usage = " ".join(text.split("\n\n", 1)[0].split())
        if code == 0 and f"lu {' '.join(verbs[:end])} " in f"{usage} ":
            return verbs[:end], text
    return (), ""


def test_the_skills_have_bash_commands():
    assert len(_bash_commands()) >= 40


@pytest.mark.parametrize(("skill", "verbs", "flags"), _bash_commands())
def test_every_bash_command_and_flag_exists(skill, verbs, flags):
    command, text = _resolve(verbs)
    assert command, f"{skill}: `lu {' '.join(verbs)}` is not a command"
    # A word left over after a group (`cobol analyze`, `mock skills`) has to
    # be one of its subcommands, or the line fails when it is run.
    rest = verbs[len(command) :]
    if rest and re.search(rf"^\s+{command[-1]} [a-z]", text, re.M):
        names = re.findall(rf"^\s+{command[-1]} ([a-z0-9-]+)", text, re.M)
        assert rest[0] in names, f"{skill}: `lu {' '.join(verbs)}` is not a command"
    for flag in flags:
        if flag in ("--help", "--version"):
            continue
        assert re.search(rf"{flag}\b", text), (
            f"{skill}: `lu {' '.join(command)}` has no {flag}"
        )


# -- the five skills share one shape -----------------------------------------

_SKILLS = sorted(p.parent.name for p in SKILLS_ROOT.glob("*/SKILL.md"))


@pytest.mark.parametrize("skill", _SKILLS)
def test_every_skill_has_the_same_shape(skill):
    text = (SKILLS_ROOT / skill / "SKILL.md").read_text(encoding="utf-8")
    front = text.split("---\n")[1]
    assert front.startswith(f"name: {skill}\ndescription: ")
    # What it does first, then when to use it.
    description = front.split("description: ", 1)[1]
    assert not description.startswith("Use when")
    assert ". Use when " in description
    assert f"Maintainer note: this file is the one source of the `{skill}`" in text
    related = text.split("\n## Related skills\n", 1)
    assert len(related) == 2, "no '## Related skills' section"
    assert not related[1].count("\n## "), "'Related skills' is not the last section"
    for other in _SKILLS:
        if other != skill:
            assert f"- `{other}` -- " in related[1], other


@pytest.mark.parametrize("path", sorted(SKILLS_ROOT.rglob("*.md")), ids=str)
def test_skills_use_the_current_names(path):
    text = path.read_text(encoding="utf-8")
    # The command is `lu`, and a skill is named by its folder.
    for old in ("lucille cobol", "lucille jcl", "lucille mock", "`lu mock` skill"):
        assert old not in " ".join(text.split()), old
