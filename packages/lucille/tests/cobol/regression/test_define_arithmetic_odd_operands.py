"""Regression (#434): >>DEFINE / >>IF arithmetic never crashes on an odd
operand value.

``_eval_define_arithmetic`` checked operands with ``str.isdigit()`` (true for
a superscript ``²``) and ``lstrip("+-")`` (which drops ``--``), then called
``int()``, which rejects both. The ValueError escaped, so one directive line
failed parse, lint and every analyzer for the program. Such an operand is
not an exact integer: the raw text is kept, as for any other.
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import pytest

from lucille.cobol.cli import main
from lucille.cobol.preprocess import preprocess_conditional_compilation
from tests.cobol._builders import FAIL_FAST, parse

_ODD_VALUES = ["--5", "+-5", "\u00b2", "5\u00b2"]


def _kept(source: str, defined=None) -> tuple[list[str], list[str]]:
    warnings: list[str] = []
    out = preprocess_conditional_compilation(source, defined, warnings=warnings)
    return [line.strip() for line in out.splitlines() if line.strip()], warnings


@pytest.mark.parametrize("value", _ODD_VALUES)
def test_define_from_an_odd_define_keeps_the_raw_text(value):
    kept, warnings = _kept(
        f">>DEFINE A AS '{value}'\n>>DEFINE B AS A + 1\n"
        ">>IF B = 'A + 1'\nRAW\n>>END-IF\n"
    )
    assert kept == ["RAW"]
    assert warnings == []


@pytest.mark.parametrize("value", _ODD_VALUES)
def test_define_from_an_odd_caller_symbol_keeps_the_raw_text(value):
    kept, warnings = _kept(
        ">>DEFINE B AS A + 1\n>>IF B = 'A + 1'\nRAW\n>>END-IF\n", {"A": value}
    )
    assert kept == ["RAW"]
    assert warnings == []


@pytest.mark.parametrize("value", _ODD_VALUES)
def test_if_arithmetic_on_an_odd_symbol_is_false_with_a_warning(value):
    kept, warnings = _kept(">>IF A + 1 = 6\nSIX\n>>END-IF\n", {"A": value})
    assert kept == []
    assert any("not an exact integer expression" in w for w in warnings)


def test_superscript_literal_in_an_expression_keeps_the_raw_text():
    kept, warnings = _kept(
        ">>DEFINE B AS 1\u00b2 + 1\n>>IF B = 2\nTWO\n>>ELSE\nRAW\n>>END-IF\n"
    )
    assert kept == ["RAW"]
    assert warnings == []


def test_signed_integers_still_evaluate():
    kept, warnings = _kept(
        ">>DEFINE B AS A + 1\n>>IF B = -4\nMINUS-FOUR\n>>END-IF\n", {"A": "-5"}
    )
    assert kept == ["MINUS-FOUR"]
    assert warnings == []


_PROGRAM = (
    "       >>DEFINE A AS '--5'\n"
    "       >>DEFINE B AS A + 1\n"
    "       IDENTIFICATION DIVISION.\n"
    "       PROGRAM-ID. T.\n"
    "       PROCEDURE DIVISION.\n"
    "           STOP RUN.\n"
)


def test_full_parse_succeeds():
    result = parse(_PROGRAM, recovery=FAIL_FAST)
    assert result.ast is not None
    assert result.warnings == []


def test_cli_parse_with_an_odd_define(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    program = tmp_path / "d.cbl"
    program.write_text(_PROGRAM.replace("       >>DEFINE A AS '--5'\n", ""))
    argv = ["lucille cobol", "--no-config", "parse", str(program), "--define", "A=--5"]
    with patch("sys.argv", argv):
        try:
            main()
        except SystemExit as exc:
            assert exc.code in (0, None)
    data = json.loads(capsys.readouterr().out)
    assert data.get("errors", []) == []
