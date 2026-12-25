"""`lu mock app diff` on a real compiler: examples/appflow in a git work
tree, a program edited and not committed. The command names the one dataset
the edit changes and leaves the work tree as it was; the hook hands the same
answer to Claude."""

from __future__ import annotations

import io
import json
import shutil
import subprocess
from pathlib import Path

from lucille.mock.cli.main import main
from lucille.mock.engine.suite_engine import ENGINE
from lucille.mock.jobstream.app_diff import app_diff
from tests.mock.integration._docker import requires_docker

APPFLOW = Path(__file__).parent.parent.parent.parent / "examples/mock" / "appflow"


def _edited_appflow(tmp_path: Path) -> Path:
    root = tmp_path / "appflow"
    shutil.copytree(APPFLOW, root)
    for argv in (
        ["init", "-q"],
        ["add", "."],
        ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "base"],
    ):
        subprocess.run(["git", *argv], cwd=root, check=True)
    program = root / "src" / "CUSTRPT.cbl"
    text = program.read_text()
    assert "MOVE WS-TOTAL TO WT-TOTAL" in text
    program.write_text(text.replace("MOVE WS-TOTAL TO WT-TOTAL", "MOVE 0 TO WT-TOTAL"))
    return root


@requires_docker
def test_app_diff_names_the_dataset_the_edit_changes(tmp_path: Path):
    root = _edited_appflow(tmp_path)
    status = subprocess.run(
        ["git", "status", "--porcelain"], cwd=root, capture_output=True, text=True
    ).stdout
    diff = app_diff(root, engine=ENGINE)
    assert diff.problem is None, diff.problem
    assert diff.changed_files == ["src/CUSTRPT.cbl"]
    assert diff.differs == ["PROD.CUST.REPORT"]
    assert diff.gaps == []
    # The runs happen in scratch copies: the work tree is untouched.
    after = subprocess.run(
        ["git", "status", "--porcelain"], cwd=root, capture_output=True, text=True
    ).stdout
    assert after == status


@requires_docker
def test_app_diff_hook_hands_the_answer_to_claude(tmp_path, monkeypatch, capsys):
    root = _edited_appflow(tmp_path)
    event = {
        "prompt": "I changed CUSTRPT. Which datasets come out different?",
        "cwd": str(root),
    }
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(event)))
    assert main(["app", "diff", "--hook"]) == 0
    out = json.loads(capsys.readouterr().out)["hookSpecificOutput"]
    assert out["hookEventName"] == "UserPromptSubmit"
    assert "1 catalogued dataset comes out different:" in out["additionalContext"]
    assert "  PROD.CUST.REPORT (differs in job DAYRPT" in out["additionalContext"]


@requires_docker
def test_app_diff_hook_reuses_its_answer_until_the_change_moves(
    tmp_path, monkeypatch, capsys
):
    root = _edited_appflow(tmp_path)
    event = json.dumps({"prompt": "Which datasets differ?", "cwd": str(root)})

    def ask() -> str:
        monkeypatch.setattr("sys.stdin", io.StringIO(event))
        assert main(["app", "diff", "--hook"]) == 0
        return capsys.readouterr().out

    first = ask()
    calls = []

    def run_again(*_args, **_kwargs):
        calls.append(1)
        raise RuntimeError("ran the module again")

    monkeypatch.setattr("lucille.mock.jobstream.app_diff.app_diff", run_again)
    assert ask() == first and calls == []  # same change: the cached answer
    program = root / "src" / "CUSTRPT.cbl"
    program.write_text(program.read_text() + "      *> moved\n")
    assert ask() == ""  # a new change runs it again (here: the stand-in raises)
    assert calls == [1]
