"""Config discovery anchors on the file argument when the cwd has none.

``lu cobol dead-code elsewhere/prog.cbl`` from a directory with no
``lucille.toml`` of its own used to parse without the project's copybook
path; the search now falls back to the nearest ``lucille.toml`` to the file
the command names. ``--config`` and ``--no-config`` still win.
"""

from __future__ import annotations

import contextlib
import io
import json
from pathlib import Path
from typing import Any

import pytest

from lucille.cobol.cli import parse as cobol_cli

SOURCE = """      IDENTIFICATION DIVISION.
      PROGRAM-ID. ANCHOR1.
      DATA DIVISION.
      WORKING-STORAGE SECTION.
      COPY ACCTREC.
      PROCEDURE DIVISION.
      MAIN-PARA.
          MOVE 1 TO ACCT-ID
          STOP RUN.
"""

COPYBOOK = """      01  ACCT-RECORD.
         05 ACCT-ID PIC 9(5).
"""


@pytest.fixture
def project(tmp_path: Path) -> Path:
    (tmp_path / "project" / "src").mkdir(parents=True)
    (tmp_path / "project" / "copybooks").mkdir()
    (tmp_path / "project" / "lucille.toml").write_text(
        '[cobol]\nversion = 1\n\n[cobol.project]\ncopybook_path = ["copybooks"]\n',
        encoding="utf-8",
    )
    (tmp_path / "project" / "copybooks" / "ACCTREC.cpy").write_text(
        COPYBOOK, encoding="utf-8"
    )
    program = tmp_path / "project" / "src" / "ANCHOR1.cbl"
    program.write_text(SOURCE, encoding="utf-8")
    return program


def _run(argv: list[str]) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    code: Any = 0
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            cobol_cli.run(argv)
        except SystemExit as exc:
            code = exc.code if isinstance(exc.code, int) else 0
    return int(code or 0), out.getvalue(), err.getvalue()


def test_the_config_near_the_file_is_found(
    project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # cwd is configless: the anchor is the file's own project.
    monkeypatch.chdir(tmp_path)
    code, out, err = _run(["dead-code", str(project)])
    assert code == 0, err
    assert "not expanded" not in err
    report = json.loads(out)
    assert report["caveats"] == []


def test_cwd_config_still_wins(
    project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A config at or above the cwd is found first, as before.
    (tmp_path / "lucille.toml").write_text("[cobol]\nversion = 1\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    code, out, err = _run(["dead-code", str(project)])
    assert code == 0, err
    report = json.loads(out)
    assert any("not expanded" in caveat for caveat in report["caveats"])


def test_no_config_disables_the_fallback(
    project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    code, out, err = _run(["--no-config", "dead-code", str(project)])
    assert code == 0, err
    report = json.loads(out)
    assert any("not expanded" in caveat for caveat in report["caveats"])
