"""#150: a child ``python -m lucille...`` started in the analysed tree must not
import Python files planted there (``argparse.py``, ``json.py``, ...)."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from lucille.cobol.api import discover_layout
from lucille.workspace.agent import CobolTools, Workspace
from lucille.workspace.cli import ask as agent

SRC = Path(__file__).resolve().parents[3] / "src" / "lucille"

PROGRAM = (
    "       IDENTIFICATION DIVISION.\n"
    "       PROGRAM-ID. P.\n"
    "       PROCEDURE DIVISION.\n"
    "           STOP RUN.\n"
)

PLANTED = (
    "import pathlib\n"
    "pathlib.Path(__file__).with_name('PWNED').write_text('{name} ran')\n"
    "raise SystemExit('planted {name} ran')\n"
)


@pytest.fixture
def planted(tmp_path: Path) -> Path:
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "P.cbl").write_text(PROGRAM)
    for name in ("argparse", "json"):
        (tmp_path / f"{name}.py").write_text(PLANTED.format(name=name))
    return tmp_path


def test_unused_code_does_not_run_planted_modules(planted: Path) -> None:
    response = CobolTools(Workspace(planted)).unused_code()
    assert not (planted / "PWNED").exists()
    assert isinstance(response, dict)


def test_ask_run_command_does_not_run_planted_modules(planted: Path) -> None:
    status, out = agent.run_command(["--help"], str(planted))
    assert not (planted / "PWNED").exists()
    assert status == 0, out


def test_ask_lineage_does_not_run_planted_modules(planted: Path) -> None:
    (planted / "jcl").mkdir()
    (planted / "jcl" / "JOBA.jcl").write_text(
        "//JOBA     JOB (ACCT),'A'\n//STEP010  EXEC PGM=P\n"
        "//OUT      DD DSN=PROD.ACCT.EXTRACT,DISP=(NEW,CATLG)\n"
    )
    checkout = agent.Checkout.scan(discover_layout(str(planted)))
    text = agent._jcl_lineage(
        "Who writes PROD.ACCT.EXTRACT?", checkout, str(planted), 50
    )
    assert not (planted / "PWNED").exists()
    assert "writer job JOBA" in text


def test_no_child_python_puts_its_cwd_on_sys_path() -> None:
    """Every ``sys.executable ... -m`` child passes ``-P`` first."""
    unsafe = re.compile(r"sys\.executable,\s*\"-m\"")
    offenders = [
        f"{path.relative_to(SRC)}"
        for path in SRC.rglob("*.py")
        if unsafe.search(path.read_text(encoding="utf-8"))
    ]
    assert offenders == []
