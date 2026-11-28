"""``lucille.cobol.api.main``: the shared verb words, run without ``sys.argv``,
module globals or ``SystemExit`` (the ``lucille`` controller calls it)."""

from __future__ import annotations

import contextlib
import io
import json
import sys
from pathlib import Path

import pytest

from lucille.cobol import api
from lucille.cobol.cli import parse as cobol_cli
from lucille.cobol.cli import verbs
from lucille.cobol.cli.parse import _build_parser

GOLDEN = Path(__file__).resolve().parents[3] / "cli" / "golden_commands.tsv"

SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. MAINPGM.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-PGM PIC X(8) VALUE 'DYNPGM'.
       COPY CUSTREC.
       PROCEDURE DIVISION.
           CALL 'SUBPGM'.
           CALL WS-PGM.
           STOP RUN.
"""


@pytest.fixture(autouse=True)
def _private_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))


@pytest.fixture
def program(tmp_path: Path) -> Path:
    path = tmp_path / "MAINPGM.cbl"
    path.write_text(SOURCE)
    return path


def _run(argv: list[str], prog: str = "lu cobol") -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = api.main(argv, prog)
    return code, out.getvalue(), err.getvalue()


def _usage_prog(text: str) -> str:
    for line in text.splitlines():
        if line.startswith("usage:"):
            words = []
            for word in line.split():
                if word.startswith(("[", "<", "{", "-")) or word.isupper():
                    break
                words.append(word)
            return " ".join(words)
    return ""


def _golden_rows() -> list[tuple[list[str], str, int, str]]:
    """The golden file's cobol rows as ``(argv, prog, code, usage)``."""
    rows = []
    top = {" ".join(v.words) for v in verbs.VERBS if v.top_level}
    for line in GOLDEN.read_text(encoding="utf-8").splitlines():
        if not line or line.startswith("#"):
            continue
        path, code, usage = line.split("\t")
        words = path.split()
        if words[0] == "cobol":
            rows.append((words[1:], "lu cobol", int(code), usage))
        elif path in top:
            rows.append((words, "lu", int(code), usage))
    return rows


@pytest.mark.parametrize(("argv", "prog", "code", "usage"), _golden_rows(), ids=str)
def test_help_matches_the_golden_command_list(
    argv: list[str], prog: str, code: int, usage: str
) -> None:
    got, out, _ = _run([*argv, "--help"], prog)
    assert (got, _usage_prog(out)) == (code, usage)


def test_golden_rows_cover_every_verb() -> None:
    covered = {tuple(argv) for argv, *_ in _golden_rows()}
    missing = [v.words for v in verbs.VERBS if not v.hidden and v.words not in covered]
    assert not missing


ROWS: list[tuple[list[str], list[str]]] = [
    (["parse", "a.cbl"], ["parse", "a.cbl"]),
    (["preprocess", "a.cbl"], ["preprocess", "a.cbl"]),
    (["preprocess", "a.cbl", "--expand"], ["expand", "a.cbl"]),
    (["tokenize", "a.cbl"], ["tokenize", "a.cbl"]),
    (["lint", "a.cbl"], ["lint", "a.cbl"]),
    (["analyze", "a.cbl"], ["health", "a.cbl"]),
    (["analyze", "--tree", "src"], ["scan", "src"]),
    (
        ["analyze", "dead-code", "--tree", "src"],
        ["scan", "src", "--analyzer", "dead-code"],
    ),
    (["generate", "data", "c.cpy"], ["gen-data", "c.cpy"]),
    (["generate", "decode", "c.cpy"], ["decode", "c.cpy"]),
    (["generate", "fixtures", "a.cbl"], ["gen-fixtures", "a.cbl"]),
    (["parse", "a.cbl", "b.cbl"], ["batch", "a.cbl", "b.cbl"]),
    (["parse", "a.cbl", "--jobs", "4"], ["batch", "a.cbl", "--workers", "4"]),
    (["parse", "a.cbl", "--jobs=4"], ["batch", "a.cbl", "--workers=4"]),
    # A flag's value is not a second file.
    (
        ["parse", "a.cbl", "--find-type", "CallStatement"],
        ["parse", "a.cbl", "--find-type", "CallStatement"],
    ),
    (["config", "--json"], ["config", "--json"]),
    (["jcl", "j.jcl"], ["jcl", "j.jcl"]),
    *(
        (["analyze", new, "a.cbl"], [old, "a.cbl"])
        for new, old in verbs.ANALYZE.items()
    ),
    *((["check", new, "a.cbl"], [old, "a.cbl"]) for new, old in verbs.CHECK.items()),
]


@pytest.mark.parametrize(("argv", "expected"), ROWS, ids=str)
def test_verbs_map_to_cobol_commands(argv: list[str], expected: list[str]) -> None:
    found = verbs.match(argv)
    assert found is not None
    verb, rest = found
    assert verbs.command_argv(verb, rest, _build_parser) == expected


def test_parse_of_a_directory_is_batch(tmp_path: Path) -> None:
    verb, rest = verbs.match(["parse", str(tmp_path)])  # type: ignore[misc]
    assert verbs.command_argv(verb, rest, _build_parser) == ["batch", str(tmp_path)]


def test_every_verb_names_a_cobol_command() -> None:
    commands = set(cobol_cli._SUBCOMMANDS) | {verbs.DEPS}
    assert {v.command for v in verbs.VERBS} <= commands


def test_group_help_and_bare_call() -> None:
    code, out, _ = _run(["--help"])
    assert code == 0
    assert out.startswith("usage: lu cobol <verb> [options]")
    for words, text in api.command_help().items():
        assert f"  {words}" in out
        assert text
    assert "tokenize" not in api.command_help()
    assert "config" not in api.command_help()
    assert _run([])[0] == 2


def test_command_help_takes_an_analyzer_help_from_its_command() -> None:
    helps = api.command_help()
    assert helps["analyze complexity"]
    assert helps["analyze complexity"] != "cobol analyzer complexity"
    # A retired verb still runs but is not listed.
    assert "analyze dead-code" not in helps


def test_unknown_verb(capsys: pytest.CaptureFixture[str]) -> None:
    code, _, err = _run(["scan", "x"])
    assert code == 2
    assert "lu cobol: unknown verb 'scan'" in err


def test_a_run_leaves_argv_and_prog_names_alone(program: Path) -> None:
    saved = list(sys.argv)
    code, out, _ = _run(["analyze", "dead-code", str(program), "--no-config"])
    assert code == 0, out
    assert sys.argv == saved
    assert cobol_cli.PROG_NAMES == {}


def test_usage_errors_are_returned_not_raised() -> None:
    code, _, err = _run(["analyze", "dead-code", "--no-such-flag"])
    assert code == 2
    assert "usage: lu cobol analyze dead-code" in err


def test_parse_of_two_files_runs_batch(program: Path, tmp_path: Path) -> None:
    other = tmp_path / "OTHER.cbl"
    other.write_text(SOURCE.replace("MAINPGM", "OTHER"))
    code, out, _ = _run(["parse", str(program), str(other), "--no-config"])
    assert code in (0, 2)
    assert "MAINPGM" in out and "OTHER" in out


def test_config_as_a_lucille_verb(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    code, out, _ = _run(["config", "--help"], "lu")
    assert code == 0
    assert "usage: lu config" in out


def test_deps(program: Path) -> None:
    code, out, _ = _run(["deps", str(program)])
    assert code == 0
    entry = json.loads(out)
    assert entry["calls"] == ["SUBPGM"]
    assert entry["dynamic_calls"] == ["WS-PGM"]
    assert entry["copybooks"] == ["CUSTREC"]
    assert entry["parsed"] is True


def test_deps_of_two_files_is_a_list(program: Path) -> None:
    code, out, _ = _run(["deps", str(program), str(program), "--indent", "0"])
    assert code == 0
    assert len(out.strip().splitlines()) == 1
    assert [e["file"] for e in json.loads(out)] == [str(program)] * 2


def test_deps_of_a_missing_file(tmp_path: Path) -> None:
    code, out, err = _run(["deps", str(tmp_path / "nope.cbl")])
    assert (code, out) == (2, "")
    assert "file not found" in err


def test_deps_library_call(program: Path, tmp_path: Path) -> None:
    assert api.deps([program])[0]["copybooks"] == ["CUSTREC"]
    with pytest.raises(FileNotFoundError):
        api.deps([tmp_path / "nope.cbl"])
