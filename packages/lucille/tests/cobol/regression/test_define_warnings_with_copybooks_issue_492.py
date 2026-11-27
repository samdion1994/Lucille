"""``--define`` warnings are printed when copybooks are expanded (#492).

An unsupported ``>>IF`` condition is treated as FALSE and its lines are
dropped. Without ``--copybook-path`` the CLI said so on stderr; with one the
directives are handled during copybook expansion, which kept the warning in
its statistics and printed nothing, so the one sign that code the user asked
for was dropped went away in nearly every real run.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from unittest.mock import patch

import pytest

from lucille.cobol import expand_copybooks, parse_cobol_with_expansion
from lucille.cobol.cli import main

PROGRAM = (
    "       IDENTIFICATION DIVISION.\n"
    "       PROGRAM-ID. C492.\n"
    "       PROCEDURE DIVISION.\n"
    "       >>IF DEBUG IS DEFINED AND\n"
    "           DISPLAY 'DBG'\n"
    "       >>END-IF\n"
    "           GOBACK.\n"
)
WARNING = (
    "warning: Line 4: unsupported >>IF condition 'DEBUG IS DEFINED AND' "
    "(unexpected end of condition)"
)
MEMBER = (
    "       >>IF DEBUG IS DEFINED AND\n       01 DBG-FLAG PIC X.\n       >>END-IF\n"
)
COPYING = (
    "       IDENTIFICATION DIVISION.\n"
    "       PROGRAM-ID. C492.\n"
    "       DATA DIVISION.\n"
    "       WORKING-STORAGE SECTION.\n"
    "{copies}"
    "       PROCEDURE DIVISION.\n"
    "           GOBACK.\n"
)
MEMBER_WARNING = re.compile(
    r"^warning: \S*DBG\.cpy: Line 1: unsupported >>IF condition "
    r"'DEBUG IS DEFINED AND'",
    re.MULTILINE,
)


def _cli(argv: list[str], capsys: pytest.CaptureFixture[str]) -> tuple[str, str]:
    with patch("sys.argv", ["lucille cobol", "--no-config", *argv]):
        main()
    captured = capsys.readouterr()
    return captured.out, captured.err


@pytest.fixture
def program(tmp_path: Path) -> Path:
    (tmp_path / "cpy").mkdir()
    file = tmp_path / "c.cbl"
    file.write_text(PROGRAM)
    return file


def _copying(tmp_path: Path, copies: int = 1) -> Path:
    cpy = tmp_path / "cpy"
    cpy.mkdir()
    (cpy / "DBG.cpy").write_text(MEMBER)
    file = tmp_path / "c.cbl"
    file.write_text(COPYING.format(copies="       COPY DBG.\n" * copies))
    return file


@pytest.mark.parametrize("copybooks", [False, True], ids=["plain", "copybook-path"])
@pytest.mark.parametrize(
    "command",
    [["parse"], ["analyze"], ["unused-variables"]],
    ids=["parse", "analyze", "unused-variables"],
)
def test_the_warning_is_printed_once(
    program: Path,
    command: list[str],
    copybooks: bool,
    capsys: pytest.CaptureFixture[str],
) -> None:
    argv = [*command, str(program), "--define", "DEBUG"]
    if copybooks:
        argv += ["--copybook-path", str(program.parent / "cpy")]
    _, err = _cli(argv, capsys)
    assert err.count(WARNING) == 1, err


@pytest.mark.parametrize("copybooks", [False, True], ids=["plain", "copybook-path"])
def test_no_define_prints_nothing_either_way(
    program: Path, copybooks: bool, capsys: pytest.CaptureFixture[str]
) -> None:
    """Without ``--define`` neither path prints the directive pass's
    warnings (they stay in the parse's ``warnings``, as before)."""
    argv = ["parse", str(program)]
    if copybooks:
        argv += ["--copybook-path", str(program.parent / "cpy")]
    _, err = _cli(argv, capsys)
    assert "unsupported >>IF" not in err


def test_a_members_warning_names_the_member(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    file = _copying(tmp_path)
    argv = ["parse", str(file), "--define", "DEBUG", "--copybook-path"]
    _, err = _cli([*argv, str(tmp_path / "cpy")], capsys)
    assert len(MEMBER_WARNING.findall(err)) == 1, err
    # never as a bare "Line 1", which would point into the program
    assert "warning: Line 1:" not in err


def test_a_member_copied_twice_warns_once(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    file = _copying(tmp_path, copies=2)
    argv = ["parse", str(file), "--define", "DEBUG", "--copybook-path"]
    _, err = _cli([*argv, str(tmp_path / "cpy")], capsys)
    assert len(MEMBER_WARNING.findall(err)) == 1, err


def test_the_json_output_is_unchanged(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """``parse --errors`` keeps its keys and its ``warnings`` text: the
    member's warning there stays without the path."""
    file = _copying(tmp_path)
    argv = ["parse", str(file), "--define", "DEBUG", "--errors", "--compact"]
    out, _ = _cli([*argv, "--copybook-path", str(tmp_path / "cpy")], capsys)
    output = json.loads(out)
    assert "conditional_warnings" not in out
    assert any(
        w.startswith("Line 1: unsupported >>IF condition") for w in output["warnings"]
    )


def test_the_expansion_keeps_them_apart(tmp_path: Path) -> None:
    file = _copying(tmp_path)
    source = file.read_text().replace(
        "       PROCEDURE DIVISION.\n",
        "       PROCEDURE DIVISION.\n       >>END-IF\n",
    )
    cpy = str(tmp_path / "cpy")
    expansion = expand_copybooks(
        source,
        [cpy],
        process_conditionals=True,
        defined_symbols={"DEBUG": "TRUE"},
    )
    program_warning = "Line 7: >>END-IF without a matching >>IF ignored"
    assert expansion.conditional_warnings[0] == program_warning
    assert len(expansion.conditional_warnings) == 2
    member = expansion.conditional_warnings[1]
    assert member.endswith(
        ": Line 1: unsupported >>IF condition 'DEBUG IS DEFINED AND' "
        "(unexpected end of condition) — condition treated as FALSE "
        "(guarded lines blanked out)"
    )
    assert "DBG.cpy" in member.split(": Line 1:")[0]
    # still in the statistics, unprefixed, and not a new JSON key
    assert program_warning in expansion.statistics.warnings
    assert member.split(": ", 1)[1] in expansion.statistics.warnings
    assert "conditional_warnings" not in json.dumps(expansion.to_dict())

    result = parse_cobol_with_expansion(
        source, str(file), [cpy], defined_symbols={"DEBUG": "TRUE"}
    )
    assert result.expansion_conditional_warnings == expansion.conditional_warnings
