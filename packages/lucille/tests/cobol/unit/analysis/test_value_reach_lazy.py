"""``reach`` reads only the programs the flow gets to: the names a start can
be found under are known without the tree (``start_names``, ``may_start``),
``reach_across_jobs`` takes its programs one at a time (``LazyPrograms``,
``declaring``), and the command keeps each file's row between runs."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from lucille.cobol.analysis.lineage_graph import DatasetBinding
from lucille.cobol.analysis.value_reach import (
    ValueReachAnalyzer,
    may_start,
    start_names,
)
from lucille.cobol.analysis.value_reach_jobs import LazyPrograms, reach_across_jobs
from tests.cobol._builders import FAIL_FAST, parse


def _stage(name: str, procedure: str, prefix: str = "I") -> str:
    return (
        "       IDENTIFICATION DIVISION.\n"
        f"       PROGRAM-ID. {name}.\n"
        "       ENVIRONMENT DIVISION.\n"
        "       INPUT-OUTPUT SECTION.\n"
        "       FILE-CONTROL.\n"
        f"           SELECT {prefix} ASSIGN TO INFILE.\n"
        "           SELECT O ASSIGN TO OUTFILE.\n"
        "       DATA DIVISION.\n"
        "       FILE SECTION.\n"
        f"       FD {prefix}.\n"
        f"       01 {prefix}-REC.\n"
        f"          05 {prefix}-ONE PIC X(4).\n"
        f"             88 {prefix}-BLANK VALUE SPACES.\n"
        f"          05 {prefix}-TWO PIC X(4).\n"
        "       FD O.\n"
        "       01 O-REC.\n"
        "          05 O-ONE PIC X(4).\n"
        "          05 O-TWO PIC X(4).\n"
        "       PROCEDURE DIVISION.\n"
        f"           OPEN INPUT {prefix} OUTPUT O\n"
        f"           READ {prefix}\n"
        f"{procedure}"
        "           WRITE O-REC\n"
        "           GOBACK.\n"
    )


FIRST = _stage("FIRST", "           MOVE I-ONE TO O-TWO\n")
SECOND = _stage("SECOND", "           MOVE X-TWO TO O-ONE\n", prefix="X")
THIRD = _stage("THIRD", "           MOVE Y-ONE TO O-ONE\n", prefix="Y")

STARTS = [
    "I-ONE",
    "i-one",
    "I-ONE OF I-REC",
    "I-ONE IN I-REC",
    "I-ONE (1:2)",
    "I-BLANK",
    "I-REC",
    "I",
    "O-TWO",
    "X-TWO",
    "NOPE",
    "I-ONE OF NOPE",
    "NOPE OF I-REC",
    "FILLER",
    "",
    "1",
]


def _ast(source: str) -> Any:
    return parse(source, recovery=FAIL_FAST).ast


@pytest.mark.parametrize("source", [FIRST, SECOND])
@pytest.mark.parametrize("start", STARTS)
def test_a_start_that_is_found_is_one_may_start_lets_through(
    source: str, start: str
) -> None:
    ast = _ast(source)
    names = start_names(ast)
    found = ValueReachAnalyzer().analyze(ast, start).start_found
    assert may_start(names, start) or not found


def test_start_names_are_the_programs_own_names() -> None:
    names = start_names(_ast(FIRST))
    assert {"I-ONE", "I-TWO", "I-REC", "I-BLANK", "O-REC", "O-ONE"} <= names
    assert may_start(names, "I-ONE") and may_start(names, "i-blank")
    assert not may_start(names, "X-TWO") and not may_start(names, "NOPE")
    assert all(isinstance(name, str) for name in names)


def _lazy(sources: dict[str, str]) -> tuple[LazyPrograms, list[str]]:
    loaded: list[str] = []

    def load(name: str) -> Any:
        loaded.append(name)
        return _ast(sources[name])

    return LazyPrograms(sources, load), loaded


SOURCES = {"FIRST": FIRST, "SECOND": SECOND, "THIRD": THIRD}
BINDINGS = [
    DatasetBinding("FIRST", "INFILE", "P.IN", "J", "S1"),
    DatasetBinding("FIRST", "OUTFILE", "P.MID", "J", "S1"),
    DatasetBinding("SECOND", "INFILE", "P.MID", "J", "S2"),
    DatasetBinding("SECOND", "OUTFILE", "P.OUT", "J", "S2"),
    DatasetBinding("THIRD", "INFILE", "P.OTHER", "K", "S1"),
]


def _eager(start: str, **kw: Any) -> dict[str, Any]:
    asts = {name: _ast(source) for name, source in SOURCES.items()}
    return reach_across_jobs(asts, start, bindings=BINDINGS, **kw).to_dict()


def _declaring(start: str) -> set[str]:
    return {
        name
        for name, source in SOURCES.items()
        if may_start(start_names(_ast(source)), start)
    }


@pytest.mark.parametrize("start", ["I-ONE", "I-TWO", "X-TWO", "O-ONE", "NOPE"])
def test_lazy_programs_give_the_eager_answer(start: str) -> None:
    programs, _loaded = _lazy(SOURCES)
    report = reach_across_jobs(
        programs, start, bindings=BINDINGS, declaring=_declaring(start)
    )
    assert report.to_dict() == _eager(start)


def test_only_the_programs_the_flow_gets_to_are_loaded() -> None:
    programs, loaded = _lazy(SOURCES)
    report = reach_across_jobs(
        programs, "I-ONE", bindings=BINDINGS, declaring=_declaring("I-ONE")
    )
    # FIRST declares I-ONE; its output dataset is read by SECOND; nothing
    # leads to THIRD.
    assert [run.program for run in report.runs] == ["FIRST", "SECOND"]
    assert loaded == ["FIRST", "SECOND"]


def test_a_named_program_and_a_dataset_start_load_what_they_name() -> None:
    programs, loaded = _lazy(SOURCES)
    report = reach_across_jobs(programs, "Y-ONE", program="THIRD", bindings=BINDINGS)
    assert report.start_found and loaded == ["THIRD"]
    assert report.to_dict() == _eager("Y-ONE", program="THIRD")
    programs, loaded = _lazy(SOURCES)
    report = reach_across_jobs(programs, "X-TWO", bindings=BINDINGS, dataset="P.MID")
    # Every program bound to the dataset is asked whether it reads it.
    assert report.start_found and loaded == ["FIRST", "SECOND"]
    assert report.to_dict() == _eager("X-TWO", dataset="P.MID")


def test_lazy_programs_is_a_mapping_of_what_was_named() -> None:
    programs, loaded = _lazy({"FIRST": FIRST})
    assert list(programs) == ["FIRST"] and len(programs) == 1
    assert "FIRST" in programs and "OTHER" not in programs
    assert loaded == []
    assert programs.get("OTHER") is None
    assert programs["FIRST"] is programs["FIRST"]
    assert loaded == ["FIRST"]
    gone = LazyPrograms(["GONE"], lambda name: None)
    assert gone.get("GONE") is None
    with pytest.raises(KeyError):
        gone["GONE"]


# -- the command --------------------------------------------------------------


@pytest.fixture
def shop(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "shop"
    root.mkdir()
    for name, source in SOURCES.items():
        (root / f"{name}.cbl").write_text(source)
    monkeypatch.chdir(root)
    return root


def _reach(
    capsys: pytest.CaptureFixture[str], *argv: str
) -> tuple[int, dict[str, Any]]:
    from unittest.mock import patch

    from lucille.cobol.cli import main as cli_main

    code = 0
    with patch("sys.argv", ["lu cobol", "reach", *argv, "--compact"]):
        try:
            cli_main()
        except SystemExit as exit_:
            code = int(exit_.code or 0)
    return code, json.loads(capsys.readouterr().out)


def _parsed(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    from lucille.cobol.cli import _common

    seen: list[str] = []
    real = _common._do_parse

    def recording(args: Any) -> Any:
        seen.append(Path(args.file).name)
        return real(args)

    monkeypatch.setattr(_common, "_do_parse", recording)
    return seen


@pytest.mark.parametrize("start", ["I-ONE", "X-TWO", "O-ONE", "NOPE"])
def test_the_command_answers_the_same_from_kept_rows(
    shop: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    start: str,
) -> None:
    cache = str(tmp_path / "cache")
    plain = _reach(capsys, start, ".", "--no-disk-cache")
    assert _reach(capsys, start, ".", "--cache-dir", cache) == plain
    seen = _parsed(monkeypatch)
    assert _reach(capsys, start, ".", "--cache-dir", cache) == plain
    assert sorted(seen) == sorted(f"{name}.cbl" for name in _declaring(start))


def test_no_disk_cache_keeps_nothing(
    shop: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _reach(capsys, "I-ONE", ".", "--no-disk-cache")
    seen = _parsed(monkeypatch)
    _reach(capsys, "I-ONE", ".", "--no-disk-cache")
    assert sorted(seen) == ["FIRST.cbl", "SECOND.cbl", "THIRD.cbl"]


def test_a_changed_program_is_read_again(
    shop: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cache = str(tmp_path / "cache")
    code, before = _reach(capsys, "Y-ONE", ".", "--cache-dir", cache)
    assert code == 0 and [run["program"] for run in before["runs"]] == ["THIRD"]
    # SECOND now declares Y-ONE too.
    (shop / "SECOND.cbl").write_text(
        _stage("SECOND", "           MOVE Y-ONE TO O-ONE\n", prefix="Y")
    )
    seen = _parsed(monkeypatch)
    code, after = _reach(capsys, "Y-ONE", ".", "--cache-dir", cache)
    assert [run["program"] for run in after["runs"]] == ["SECOND", "THIRD"]
    assert seen.count("SECOND.cbl") == 1 and "FIRST.cbl" not in seen


def test_what_a_parse_lost_and_a_repeated_program_id_are_told_from_kept_rows(
    shop: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    (shop / "AGAIN.cbl").write_text(THIRD)
    (shop / "LOSSY.cbl").write_text(
        _stage("LOSSY", "           COPY NOSUCH.\n", prefix="L")
    )
    cache = str(tmp_path / "cache")
    args = ("I-ONE", ".", "--copybook-path", str(shop), "--cache-dir", cache)
    code, first = _reach(capsys, *args)
    assert code == 0
    assert any("THIRD already read" in problem for problem in first["problems"])
    assert any(caveat.startswith("LOSSY.cbl: ") for caveat in first["caveats"])
    seen = _parsed(monkeypatch)
    assert _reach(capsys, *args) == (code, first)
    assert seen == ["FIRST.cbl"]
