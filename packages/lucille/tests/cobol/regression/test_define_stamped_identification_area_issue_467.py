"""Directives on stamped fixed-format decks ignore columns 73-80 (#467).

A deck that stamps a card id into the identification area (columns 73-80)
had it read into every directive whose columns 1-6 were blank: ``>>IF DEBUG
IS DEFINED   T000040`` failed on the trailing token and its block was
dropped -- with a warning from ``--define``, silently from ``--define
--copybook-path``. The directive pass ran on the raw source, before the
normalization that slices columns 8-72.
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import pytest

from lucille.cobol import expand_copybooks
from lucille.cobol.cli import main
from lucille.cobol.preprocess import preprocess_conditional_compilation


def _deck(*rows: str, numbered: bool = False) -> str:
    """*rows* (written from column 1) with a card id in columns 73-80, and a
    sequence number in columns 1-6 when *numbered*."""
    cards = []
    for n, row in enumerate(rows, start=1):
        if numbered:
            row = f"{n * 100:06d}" + row[6:]
        cards.append(row.ljust(72) + f"T{n * 10:07d}")
    return "\n".join(cards) + "\n"


def _program(*body: str, numbered: bool = False) -> str:
    return _deck(
        "       IDENTIFICATION DIVISION.",
        "       PROGRAM-ID. T.",
        "       PROCEDURE DIVISION.",
        *body,
        "           STOP RUN.",
        numbered=numbered,
    )


_IF_DEBUG = (
    "       >>IF DEBUG IS DEFINED",
    "           DISPLAY 'DEBUG ON'.",
    "       >>END-IF",
)


def _run(source: str, symbols: dict[str, str]) -> tuple[str, list[str]]:
    warnings: list[str] = []
    out = preprocess_conditional_compilation(source, symbols, warnings=warnings)
    return out, warnings


@pytest.mark.parametrize("numbered", [False, True], ids=["blank", "numbered"])
def test_an_if_ignores_the_identification_area(numbered: bool) -> None:
    source = _program(*_IF_DEBUG, numbered=numbered)
    out, warnings = _run(source, {"DEBUG": "TRUE"})
    assert "DISPLAY 'DEBUG ON'" in out
    assert warnings == []
    assert out.count("\n") == source.count("\n") - 1
    out, warnings = _run(source, {})
    assert "DISPLAY" not in out
    assert warnings == []


def test_a_define_value_ignores_the_identification_area() -> None:
    source = _program(
        "       >>DEFINE LVL AS 5",
        "       >>IF LVL = 5",
        "           DISPLAY 'FIVE'.",
        "       >>END-IF",
    )
    out, warnings = _run(source, {})
    assert "DISPLAY 'FIVE'" in out
    assert warnings == []


def test_evaluate_and_when_ignore_the_identification_area() -> None:
    source = _program(
        "       >>EVALUATE LVL",
        "       >>WHEN 1",
        "           DISPLAY 'ONE'.",
        "       >>WHEN 2",
        "           DISPLAY 'TWO'.",
        "       >>WHEN OTHER",
        "           DISPLAY 'OTHER'.",
        "       >>END-EVALUATE",
    )
    out, warnings = _run(source, {"LVL": "2"})
    assert "DISPLAY 'TWO'" in out
    assert "ONE" not in out
    assert "OTHER" not in out
    assert warnings == []


def test_a_stamped_source_format_directive_is_recognised() -> None:
    source = _program("       >>SOURCE FORMAT IS FIXED")
    out, warnings = _run(source, {})
    assert warnings == []
    assert ">>SOURCE" not in out


def test_a_free_format_line_after_source_free_is_read_whole() -> None:
    # Past column 72 on a free-format line is still program text.
    condition = "NOPE IS DEFINED OR " * 4 + "YES IS DEFINED"
    source = (
        _deck(
            "       IDENTIFICATION DIVISION.",
            "       PROGRAM-ID. T.",
            "       PROCEDURE DIVISION.",
            "       >>SOURCE FORMAT IS FREE",
        )
        + f"        >>IF {condition}\n"
        + "DISPLAY 'YES'.\n>>END-IF\nSTOP RUN.\n"
    )
    assert source.split("\n")[4].index("YES") > 72
    out, warnings = _run(source, {"YES": "TRUE"})
    assert "DISPLAY 'YES'" in out
    assert warnings == []


def test_a_free_format_file_reads_a_long_directive_whole() -> None:
    condition = "NOPE IS DEFINED OR " * 4 + "YES IS DEFINED"
    source = (
        "IDENTIFICATION DIVISION.\nPROGRAM-ID. T.\nPROCEDURE DIVISION.\n"
        f"        >>IF {condition}\nDISPLAY 'YES'.\n        >>END-IF\nSTOP RUN.\n"
    )
    out, warnings = _run(source, {"YES": "TRUE"})
    assert "DISPLAY 'YES'" in out
    assert warnings == []


def test_the_expansion_path_ignores_the_identification_area() -> None:
    exp = expand_copybooks(
        _program(*_IF_DEBUG),
        [],
        process_conditionals=True,
        defined_symbols={"DEBUG": "TRUE"},
    )
    assert "DISPLAY 'DEBUG ON'" in exp.expanded_source
    assert exp.statistics.warnings == []


# -- the command line ------------------------------------------------------


def _cli(argv: list[str], capsys: pytest.CaptureFixture[str]) -> tuple[str, str]:
    with patch("sys.argv", ["lucille cobol", "--no-config", *argv]):
        main()
    captured = capsys.readouterr()
    return captured.out, captured.err


@pytest.fixture
def stamped(tmp_path: Path) -> Path:
    program = tmp_path / "stamped.cbl"
    program.write_text(_program(*_IF_DEBUG))
    return program


@pytest.mark.parametrize("copybooks", [False, True], ids=["plain", "copybook-path"])
def test_parse_define_keeps_the_guarded_code(
    stamped: Path, tmp_path: Path, copybooks: bool, capsys: pytest.CaptureFixture[str]
) -> None:
    argv = ["parse", str(stamped), "--define", "DEBUG", "--compact"]
    if copybooks:
        (tmp_path / "cpy").mkdir()
        argv += ["--copybook-path", str(tmp_path / "cpy")]
    out, err = _cli(argv, capsys)
    assert "DEBUG ON" in out
    assert "condition" not in err
    assert json.loads(out)["caveats"] == []


@pytest.mark.parametrize("copybooks", [False, True], ids=["plain", "copybook-path"])
def test_parse_define_of_another_symbol_drops_it(
    stamped: Path, tmp_path: Path, copybooks: bool, capsys: pytest.CaptureFixture[str]
) -> None:
    argv = ["parse", str(stamped), "--define", "OTHER", "--compact"]
    if copybooks:
        (tmp_path / "cpy").mkdir()
        argv += ["--copybook-path", str(tmp_path / "cpy")]
    out, err = _cli(argv, capsys)
    assert "DEBUG ON" not in out
    assert "condition" not in err


def test_preprocess_define_keeps_the_guarded_code(
    stamped: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out, err = _cli(["preprocess", str(stamped), "--define", "DEBUG"], capsys)
    assert "DISPLAY 'DEBUG ON'." in out
    assert "condition" not in err


# -- an explicit --source-format wins over detection -----------------------

#: Free format, but every line is indented 7 columns, so the detector calls it
#: fixed; YES sits past column 72.
_INDENTED_FREE = "".join(
    f"       {row}\n"
    for row in (
        "IDENTIFICATION DIVISION.",
        "PROGRAM-ID. T.",
        "PROCEDURE DIVISION.",
        ">>IF " + "NOP IS DEFINED OR " * 4 + "YES IS DEFINED",
        "DISPLAY 'YES ON'.",
        ">>END-IF",
        "STOP RUN.",
    )
)


def test_the_stated_format_decides_where_a_directive_ends() -> None:
    assert _INDENTED_FREE.split("\n")[3].index("YES") > 72
    for fixed, kept in ((False, True), (True, False), (None, False)):
        out = preprocess_conditional_compilation(
            _INDENTED_FREE, {"YES": "TRUE"}, fixed_format=fixed
        )
        assert ("DISPLAY 'YES ON'" in out) is kept, fixed


@pytest.fixture
def indented_free(tmp_path: Path) -> Path:
    program = tmp_path / "free.cbl"
    program.write_text(_INDENTED_FREE)
    return program


@pytest.mark.parametrize("copybooks", [False, True], ids=["plain", "copybook-path"])
def test_parse_source_format_free_reads_a_long_directive_whole(
    indented_free: Path,
    tmp_path: Path,
    copybooks: bool,
    capsys: pytest.CaptureFixture[str],
) -> None:
    argv = ["parse", str(indented_free), "--define", "YES", "--source-format", "free"]
    if copybooks:
        (tmp_path / "cpy").mkdir()
        argv += ["--copybook-path", str(tmp_path / "cpy")]
    out, err = _cli([*argv, "--compact"], capsys)
    assert "YES ON" in out
    assert "condition" not in err
    assert "condition" not in out
    assert json.loads(out)["caveats"] == []


def test_preprocess_source_format_free_reads_a_long_directive_whole(
    indented_free: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out, err = _cli(
        [
            "preprocess",
            str(indented_free),
            "--define",
            "YES",
            "--source-format",
            "free",
        ],
        capsys,
    )
    assert "DISPLAY 'YES ON'." in out
    assert "condition" not in err
