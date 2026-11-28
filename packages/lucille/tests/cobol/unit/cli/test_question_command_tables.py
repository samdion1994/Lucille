"""The question commands lucille.workspace adds to ``lu cobol``: cobol's
tables that name them (subcommands, help groups, the lucille.toml rules) stay
in step with ``lucille.workspace.api.QUESTION_COMMANDS``, and the envelope
text renderer they print with."""

from __future__ import annotations

import pytest

from lucille.cobol.cli._help import COMMAND_GROUPS
from lucille.cobol.cli._project_config import WORKSPACE_COMMANDS
from lucille.cobol.cli._render import render_text
from lucille.cobol.cli.parse import _SUBCOMMANDS, run
from lucille.workspace.agent import ALL_TOOLS
from lucille.workspace.api import QUESTION_COMMANDS


class TestRegistration:
    def test_every_command_is_a_subcommand_of_an_mcp_tool(self) -> None:
        assert set(QUESTION_COMMANDS) <= _SUBCOMMANDS
        assert set(QUESTION_COMMANDS.values()) <= set(ALL_TOOLS)

    def test_every_command_is_in_the_help_overview(self) -> None:
        listed = {name for _, rows in COMMAND_GROUPS for name, _ in rows}
        assert set(QUESTION_COMMANDS) <= listed

    def test_config_merge_knows_every_command(self) -> None:
        assert set(QUESTION_COMMANDS) == WORKSPACE_COMMANDS


class TestTopLevelHelp:
    """``python -m lucille.cobol --help`` (cobol's own command names, the
    workspace commands loaded by name) lists the questions first."""

    def test_questions_come_first(self, capsys: pytest.CaptureFixture[str]) -> None:
        with pytest.raises(SystemExit) as exc:
            run(["--help"])
        assert exc.value.code == 0
        out = capsys.readouterr().out
        assert out.index("Which command answers your question:") < out.index(
            "Commands:"
        )
        assert "lu cobol analyze reach X src/ --jcl jcl/ --dataset INPUT.DSN" in out
        assert "lu cobol analyze change-scope X" in out


def test_every_command_in_the_question_table_runs_under_lu() -> None:
    """The table is what an agent copies: each command it names is a verb
    path ``lu`` accepts, not a ``python -m lucille.cobol`` command name."""
    import re
    import subprocess
    import sys

    from lucille.cobol.cli._help import QUESTIONS

    paths = re.findall(
        r"\blu ((?:cobol (?:analyze|check) [a-z-]+)|jcl analyze|ask)\b", QUESTIONS
    )
    assert len(paths) >= 10
    for words in paths:
        done = subprocess.run(
            [sys.executable, "-m", "lucille", *words.split(), "--help"],
            capture_output=True,
            text=True,
        )
        assert done.returncode == 0, (words, done.stderr[-300:])
    commands = [ln.strip() for ln in QUESTIONS.splitlines() if ln.startswith("      ")]
    bare = [c for c in commands if not c.startswith(("lu ", "(or "))]
    assert not bare, bare


class TestRenderText:
    def test_empty_lists_and_none_and_bools(self) -> None:
        text = render_text(
            "t",
            {
                "answer": {
                    "a": [],
                    "b": None,
                    "c": True,
                    "d": [{"x": 1}],
                    "e": [[1, 2]],
                    "f": [{}],
                },
                "caveats": [{"kind": "partial-parse", "detail": "d", "effect": "e"}],
                "truncated": [],
            },
        )
        assert "a:" not in text
        assert "b: -" in text
        assert "c: yes" in text
        assert "- x: 1" in text
        assert "[partial-parse] d -- e" in text

    def test_long_scalar_lists_go_one_per_line(self) -> None:
        names = [f"NAME-{n:03}-WITH-A-LONG-SUFFIX" for n in range(6)]
        text = render_text("t", {"answer": {"names": names}})
        assert "names:\n  - NAME-000" in text


def test_a_commands_mapping_must_fill_every_slot() -> None:
    import pytest

    from lucille.cobol.api import COMMAND_SLOTS, main
    from lucille.workspace.api import cobol_commands

    partial = {k: v for k, v in cobol_commands().items() if k != "defs"}
    with pytest.raises(ValueError, match="defs"):
        main(["defs", "X.csd"], commands=partial)
    assert set(cobol_commands()) == set(COMMAND_SLOTS)
