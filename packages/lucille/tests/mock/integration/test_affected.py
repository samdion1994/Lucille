"""`lucille mock affected` end to end on the custprog example in a git repo:
an edit that changes a result is reported, a failure that predates the
edit is not blamed on it."""

from __future__ import annotations

import io
import json
import shutil
import subprocess
from pathlib import Path

from lucille.mock.cli.main import main
from tests.mock.integration._docker import requires_docker

EXAMPLE_DIR = Path(__file__).parent.parent.parent.parent / "examples/mock" / "custprog"


def _git(root: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.email=t@t", "-c", "user.name=t", *args],
        cwd=root,
        check=True,
        capture_output=True,
    )


def _repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    shutil.copytree(EXAMPLE_DIR, root)
    _git(root, "init", "-q")
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "init")
    return root


def _edit(path: Path, old: str, new: str) -> None:
    text = path.read_text()
    assert old in text
    path.write_text(text.replace(old, new))


@requires_docker
def test_edit_that_changes_a_result_is_reported(tmp_path, monkeypatch, capsys):
    root = _repo(tmp_path)
    monkeypatch.chdir(root)
    assert main(["affected"]) == 0  # nothing changed yet
    capsys.readouterr()

    _edit(root / "CUSTPROG.cbl", "ADD 1 TO WS-ROW-COUNT", "ADD 2 TO WS-ROW-COUNT")
    event = json.dumps({"tool_input": {"file_path": str(root / "CUSTPROG.cbl")}})
    monkeypatch.setattr("sys.stdin", io.StringIO(event))
    assert main(["affected", "--hook"]) == 2
    err = capsys.readouterr().err
    assert "[FAIL] fetches two customers then exhausts" in err
    assert "expected WS-ROW-COUNT = 2, got 4" in err


@requires_docker
def test_harmless_copybook_edit_passes(tmp_path, monkeypatch, capsys):
    root = _repo(tmp_path)
    monkeypatch.chdir(root)
    copybook = next((root / "copybooks").iterdir())
    copybook.write_text(copybook.read_text() + "      *> a comment\n")
    assert main(["affected"]) == 0
    assert ": all pass" in capsys.readouterr().out


@requires_docker
def test_failure_from_before_the_edit_is_not_blamed(tmp_path, monkeypatch, capsys):
    root = _repo(tmp_path)
    _edit(root / "CUSTPROG.cut", "TO BE 2", "TO BE 9")
    _git(root, "commit", "-qam", "broken expectation")
    monkeypatch.chdir(root)
    _edit(root / "CUSTPROG.cbl", "ADD 1 TO WS-ROW-COUNT", "ADD 1 TO WS-ROW-COUNT ")
    assert main(["affected", "--json"]) == 0
    doc = json.loads(capsys.readouterr().out)
    assert doc["newFailures"] == [] and doc["preExistingFailures"] == 1


@requires_docker
def test_renamed_copybook_keeps_an_old_failure_old(tmp_path, monkeypatch, capsys):
    """#197: the baseline gets the copybook the edit renamed away, so a case
    that failed before the edit is not blamed on it."""
    root = _repo(tmp_path)
    _edit(root / "CUSTPROG.cut", "TO BE 2", "TO BE 9")
    _git(root, "commit", "-qam", "broken expectation")
    monkeypatch.chdir(root)
    (root / "copybooks" / "CUSTREC.CPY").rename(root / "copybooks" / "CUSTRC2.CPY")
    _edit(root / "CUSTPROG.cbl", "INCLUDE CUSTREC ", "INCLUDE CUSTRC2 ")
    assert main(["affected", "--json"]) == 0
    doc = json.loads(capsys.readouterr().out)
    assert doc["newFailures"] == [] and doc["preExistingFailures"] == 1
