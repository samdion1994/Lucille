"""Regression tests for the COBOL command findings of the 2026-12-09 install,
release and CLI bug hunt (bug-hunt-1209/install-release-cli): change-scope
--to, the first-commit hooks, lint's copybook folders, the coverage module.
The rest: tests/mock/unit/test_bug_hunt_1209_app_diff.py and
tests/scan/test_bug_hunt_1209_install.py."""

from __future__ import annotations

import argparse
import shutil
import subprocess
from pathlib import Path

import pytest

from lucille.cli import main as lucille_main
from lucille.cobol.analysis.field_widening import (
    _changes,
    _overlay_words,
    picture_problem,
)
from lucille.cobol.cli import coverage
from lucille.cobol.cli._changed_files import ChangedFilesError, _git, unborn_head_base
from lucille.cobol.cli.commands.lint import _discover_copybook_path
from lucille.cobol.layout.fields import expand_condition_values

P_CBL = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. P.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  REC.
           05  AMT        PIC S9(5)V99.
           05  REST       PIC X(10).
       01  OUT-AMT        PIC S9(5)V99.
       PROCEDURE DIVISION.
           MOVE AMT TO OUT-AMT.
           GOBACK.
"""


def _lu(argv: list[str], monkeypatch: pytest.MonkeyPatch, cwd: Path) -> int:
    monkeypatch.chdir(cwd)
    try:
        return int(lucille_main(argv) or 0)
    except SystemExit as exc:
        return exc.code if isinstance(exc.code, int) else 1


# -- 2: app diff with no step run is a problem; a bad --order a usage error --


# -- 3: a few big changed files are extracted in workers ---------------------


# -- 4: change-scope --to exits 1 on a finding and refuses a bad PICTURE -----


def test_change_scope_to_exits_one_on_a_finding(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "P.cbl").write_text(P_CBL)
    argv = ["cobol", "analyze", "change-scope", "AMT", "--root", "."]
    assert _lu([*argv, "--to", "S9(9)V99"], monkeypatch, tmp_path) == 1
    assert _lu([*argv, "--to", "GARBAGE"], monkeypatch, tmp_path) == 2
    assert _lu([*argv, "--to", "9()"], monkeypatch, tmp_path) == 2


def test_picture_problem() -> None:
    assert picture_problem("S9(7)V99") is None
    assert picture_problem("X(10)") is None
    assert picture_problem("ZZ,ZZ9.99CR") is None
    assert picture_problem("GARBAGE")
    assert picture_problem("9()")
    assert picture_problem("SV")
    # CodeRabbit on PR 140: DBCS and UTF-8 positions are PICTURE symbols
    assert picture_problem("G(10)") is None
    assert picture_problem("U(10)") is None


def test_the_same_picture_recompiles_nothing() -> None:
    same = {"old_picture": "S9(5)V99", "new_picture": "S9(5)V99"}
    assert not _changes({**same, "old_usage": "DISPLAY", "new_usage": "DISPLAY"})
    assert _changes({**same, "new_picture": "S9(7)V99"})


def test_read_into_is_worded_as_the_code() -> None:
    words = _overlay_words("READ INTO", "FD-ACCTFILE-REC", "ACCOUNT-RECORD")
    assert words == "READ ... INTO ACCOUNT-RECORD (from the record FD-ACCTFILE-REC)"
    assert _overlay_words("WRITE FROM", "WS-REC", "FD-REC") == (
        "WRITE FD-REC FROM WS-REC"
    )


# -- 5 and 7: entry points and metrics of jobs -------------------------------


# -- 6: the pre-commit hooks take a repository's first commit ----------------


@pytest.mark.skipif(shutil.which("git") is None, reason="needs git")
def test_head_with_no_commit_is_the_empty_tree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    (tmp_path / "P.cbl").write_text(P_CBL)
    subprocess.run(["git", "add", "-A"], cwd=tmp_path, check=True)
    base = unborn_head_base(
        "HEAD", lambda args: _git(args, cwd=str(tmp_path)), ChangedFilesError
    )
    assert base == "4b825dc642cb6eb9a060e54bf8d69288fbee4904"
    assert unborn_head_base("main", lambda args: "", ChangedFilesError) is None
    argv = ["cobol", "lint", "--format", "text", "--changed-since", "HEAD"]
    assert _lu(argv, monkeypatch, tmp_path) == 0
    assert (
        _lu(["cobol", "check", "edits", "--fail-on", "error"], monkeypatch, tmp_path)
        == 0
    )


# -- 8: a mistyped --db is not created ---------------------------------------


# -- 9: lint finds the conventional copybook folders -------------------------


def test_lint_finds_a_cpy_folder_beside_the_program(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "app" / "cbl").mkdir(parents=True)
    (tmp_path / "app" / "cpy").mkdir()
    monkeypatch.chdir(tmp_path)
    args = argparse.Namespace(copybook_path=[], files=["app/cbl/P.cbl"])
    _discover_copybook_path(args)
    assert args.copybook_path == [str(tmp_path / "app" / "cpy")]
    given = argparse.Namespace(copybook_path=["mine"], files=[])
    _discover_copybook_path(given)
    assert given.copybook_path == ["mine"]


# -- 10: smaller ones --------------------------------------------------------


def test_coverage_validate_says_it_needs_a_checkout(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert not coverage._in_source_checkout(tmp_path / "scripts" / "cobol")
    assert "source checkout" in capsys.readouterr().err


# -- 9 (testdata hunt): 88 THRU ranges -----------------------------------


def test_decimal_and_text_thru_ranges_give_inside_values() -> None:
    # 9: only the two end points were ever drawn.
    decimals = expand_condition_values(["-5.5", "THROUGH:5.5"])
    assert "0.1" in decimals or "-0.1" in decimals
    assert all(-5.5 <= float(v) <= 5.5 for v in decimals)
    assert expand_condition_values(["'AA'", "THROUGH:'AD'"]) == ["AA", "AD", "AB", "AC"]
    # a range whose inside depends on the collating sequence gives none
    assert expand_condition_values(["'A1'", "THROUGH:'AZ'"]) == ["A1", "AZ"]


def test_discovered_copybook_folders_put_the_programs_own_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CodeRabbit on PR 140: with two applications' cpy folders, the one
    beside the named program comes first (sorted order picked aaa/cpy)."""
    for app in ("aaa", "zzz"):
        (tmp_path / app / "cbl").mkdir(parents=True)
        (tmp_path / app / "cpy").mkdir()
    monkeypatch.chdir(tmp_path)
    args = argparse.Namespace(copybook_path=[], files=["zzz/cbl/P.cbl"])
    _discover_copybook_path(args)
    assert args.copybook_path[0] == str(tmp_path / "zzz" / "cpy")
    assert str(tmp_path / "aaa" / "cpy") in args.copybook_path


def test_quoted_thru_range_is_text_and_wide_decimals_are_exact() -> None:
    """CodeRabbit on PR 140: '01.0' THRU '02.0' is a text range (its
    endpoints only), and a wide decimal range no longer raises."""
    assert expand_condition_values(["'01.0'", "THROUGH:'02.0'"]) == ["01.0", "02.0"]
    wide = expand_condition_values(
        ["-9999999999999999999999999999.99", "THROUGH:9999999999999999999999999999.99"]
    )
    assert wide[:2] == [
        "-9999999999999999999999999999.99",
        "9999999999999999999999999999.99",
    ]
    assert len(wide) > 2


def test_quoted_thru_range_is_never_exhaustive() -> None:
    """CodeRabbit on PR 140 (second review): ``'09' THRU '11'`` lists its
    end points only, so ``IF NOT`` over it must not exclude just those."""
    from lucille.cobol.layout.fields import condition_values_exhaustive

    assert expand_condition_values(["'09'", "THROUGH:'11'"]) == ["09", "11"]
    assert not condition_values_exhaustive(["'09'", "THROUGH:'11'"], 0)
    assert not condition_values_exhaustive(["'AA'", "THROUGH:'AD'"], 0)
    assert condition_values_exhaustive(["9", "THROUGH:11"], 0)


def test_each_linted_file_puts_its_own_copybook_folder_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CodeRabbit on PR 140 (second review): in ``lint zzz/cbl/Q.cbl
    aaa/cbl/P.cbl`` P still takes aaa/cpy first; a given list is kept."""
    from lucille.cobol.cli.commands.lint import _own_copybook_order

    for app in ("aaa", "zzz"):
        (tmp_path / app / "cbl").mkdir(parents=True)
        (tmp_path / app / "cpy").mkdir()
    monkeypatch.chdir(tmp_path)
    args = argparse.Namespace(
        copybook_path=[], files=["zzz/cbl/Q.cbl", "aaa/cbl/P.cbl"]
    )
    _discover_copybook_path(args)
    assert args.copybook_path[0] == str(tmp_path / "zzz" / "cpy")
    order = _own_copybook_order(args, "aaa/cbl/P.cbl")
    assert order[0] == str(tmp_path / "aaa" / "cpy")
    assert sorted(order) == sorted(args.copybook_path)
    given = argparse.Namespace(copybook_path=["zzz/cpy", "aaa/cpy"])
    assert _own_copybook_order(given, "aaa/cbl/P.cbl") == ["zzz/cpy", "aaa/cpy"]


def test_parsed_quoted_thru_range_stays_text() -> None:
    """CodeRabbit on PR 140 (third review): the parser drops the quotes, so
    the range's ``value_kinds`` say it is text: no 1.1 to 1.9 from
    ``'01.0' THRU '02.0'``, and an incomplete text range."""
    from lucille.cobol import ErrorRecoveryMode, parse_cobol
    from lucille.cobol.layout.program import ProgramLayoutIndex

    source = (
        "       IDENTIFICATION DIVISION.\n       PROGRAM-ID. T.\n"
        "       DATA DIVISION.\n       WORKING-STORAGE SECTION.\n"
        "       01 F PIC X(4).\n           88 MID VALUE '01.0' THRU '02.0'.\n"
        "       01 N PIC 99.\n           88 LOW-N VALUE 1 THRU 3.\n"
        "       PROCEDURE DIVISION.\n           GOBACK.\n"
    )
    result = parse_cobol(source, error_recovery=ErrorRecoveryMode.FAIL_FAST)
    index = ProgramLayoutIndex.build(result.ast)
    assert index.condition_raw_values("MID") == ("01.0", "THROUGH:02.0")
    assert index.condition_values("MID") == ("01.0", "02.0")
    kinds = index.condition_raw_kinds("MID")
    assert kinds == ("string", "string")
    from lucille.cobol.layout.fields import condition_values_exhaustive

    assert not condition_values_exhaustive(["01", "THROUGH:03"], 0, list(kinds))
    assert index.condition_values("LOW-N") == ("1", "2", "3")


def test_a_globbed_file_still_finds_its_own_copybook_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CodeRabbit on PR 140 (third review): with nothing found up front
    (``--glob`` names no file), each file still finds the cpy beside it."""
    from lucille.cobol.cli.commands.lint import _own_copybook_order

    (tmp_path / "apps" / "aaa" / "cbl").mkdir(parents=True)
    (tmp_path / "apps" / "aaa" / "cpy").mkdir()
    monkeypatch.chdir(tmp_path)
    args = argparse.Namespace(copybook_path=[], files=[])
    _discover_copybook_path(args)
    assert args.copybook_path == []
    order = _own_copybook_order(args, "apps/aaa/cbl/P.cbl")
    assert order == [str(tmp_path / "apps" / "aaa" / "cpy")]


def test_hex_thru_range_keeps_its_bytes() -> None:
    """CodeRabbit on PR 140 (fourth review): ``X'4141' THRU X'4144'`` names
    bytes, so the end point and the values inside stay hex cells instead of
    turning into text an EBCDIC record would re-encode (end points only,
    as a hex range gave before)."""
    from lucille.cobol.layout.fields import LiteralCell

    values = expand_condition_values(["X'4141'", "THROUGH:X'4144'"], 2)
    assert all(isinstance(value, LiteralCell) for value in values)
    assert [value.data for value in values if isinstance(value, LiteralCell)] == [
        b"AA",
        b"AD",
    ]
    # a text range still expands as text
    text = expand_condition_values(["'AA'", "THROUGH:'AD'"], 2)
    assert not any(isinstance(value, LiteralCell) for value in text)
