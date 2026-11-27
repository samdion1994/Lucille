"""#375: a broken pyproject.toml with no [tool.lucille] in a parent folder is
not a lucille config, so it must not make COBOL commands exit 2."""

import subprocess
import sys
from pathlib import Path

import pytest

HELLO = (
    "       IDENTIFICATION DIVISION.\n"
    "       PROGRAM-ID. HELLO.\n"
    "       PROCEDURE DIVISION.\n"
    "           STOP RUN.\n"
)


@pytest.mark.parametrize("command", [["lint"], ["parse"]])
def test_cobol_commands_ignore_a_broken_unrelated_parent_pyproject(
    tmp_path: Path, command: list[str]
) -> None:
    (tmp_path / "pyproject.toml").write_text("[project\nname='x'\n")
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "HELLO.cbl").write_text(HELLO)
    result = subprocess.run(
        [sys.executable, "-m", "lucille", "cobol", *command, "HELLO.cbl"],
        cwd=repo,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert "pyproject.toml" not in result.stderr
    assert result.returncode == 0, result.stderr
