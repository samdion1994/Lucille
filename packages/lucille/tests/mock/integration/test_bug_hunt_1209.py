"""The `lu mock` batch repros of the 2026-12-09 bug hunt, compiled and run
(fixtures: tests/mock/fixtures/bug_hunt_1209, the hunt's folders)."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from lucille.mock.cli.main import main
from tests.mock.integration._docker import requires_docker

FIXTURES = Path(__file__).parent.parent / "fixtures" / "bug_hunt_1209"


def _run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, folder: str, *argv: str
) -> int:
    work = tmp_path / "w"
    shutil.copytree(FIXTURES / folder, work)
    monkeypatch.chdir(work)
    return main(list(argv))


@requires_docker
@pytest.mark.parametrize(
    ("folder", "program", "cut", "count"),
    [
        ("01-sql-host-structure", "SQ3.cbl", "SQ3.cut", 3),
        ("02-dialect-not-applied", "DL.cbl", "DL.cut", 1),
        ("02-dialect-not-applied", "SQ2.cbl", "SQ2.cut", 2),
        ("03-read-into-fd-record", "BATCH2.cbl", "T.cut", 4),
        ("04-profile-csv-and-paths", "BATCH2.cbl", "tests/BATCH2.cut", 1),
        ("04-profile-csv-and-paths/real-call", "MAINP.cbl", "tests/MAINP.cut", 1),
        ("05-round-trip-extend", "RF2.cbl", "T2.cut", 1),
        ("08-10-real-indexed", "BATCH2.cbl", "BE.cut", 2),
        ("08-10-real-indexed", "RF.cbl", "T3.cut", 2),
        ("11-provider-count", "PV.cbl", "PV.cut", 3),
    ],
)
def test_repro_passes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    folder: str,
    program: str,
    cut: str,
    count: int,
) -> None:
    rc = _run(tmp_path, monkeypatch, folder, "run", program, "--cut", cut)
    out = capsys.readouterr().out
    assert rc == 0, out
    assert f"{count} run, 0 failed" in out
    if folder == "11-provider-count":
        assert "assertions: 6 total" in out
    if cut == "T3.cut":
        assert "repeats the primary key" in out


@requires_docker
def test_round_trip_case_of_an_extend_file_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    rc = _run(
        tmp_path,
        monkeypatch,
        "05-round-trip-extend",
        "run",
        "RTX.cbl",
        "--cut",
        "I.cut",
        "--case",
        "round trip: LOG-FILE real",
    )
    out = capsys.readouterr().out
    assert rc == 0, out
    assert "status 35" not in out


@requires_docker
def test_branch_behind_invalid_key_is_reached(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    rc = _run(
        tmp_path,
        monkeypatch,
        "07-branch-behind-invalid-key",
        "init",
        "BATCH1.cbl",
        "-o",
        "X.cut",
        "--seed",
        "3",
        "--scenarios",
        "all",
    )
    out = capsys.readouterr().out
    assert rc == 0, out
    text = (tmp_path / "w" / "X.cut").read_text()
    for arm in ("THEN", "ELSE"):
        assert f'VERIFY BRANCH "3100-ADD@79:5/{arm}" WAS TAKEN' in text
    assert "never reached" not in text
    # the suite runs, so both arms were really taken (not only written down)
    assert main(["run", "BATCH1.cbl", "--cut", "X.cut"]) == 0
    out = capsys.readouterr().out
    assert " 0 failed" in out, out


def test_wrappers_table_makes_the_dli_aware_mock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _run(
        tmp_path,
        monkeypatch,
        "06-wrappers-ignored",
        "generate",
        "CUSTDL.cbl",
        "-o",
        "G.cut",
        "--seed",
        "1",
    )
    capsys.readouterr()
    text = (tmp_path / "w" / "G.cut").read_text()
    assert "each DL/I call gets the row generated for it" in text


# -- `lu mock screens` (CICS and IMS) -----------------------------------------


@requires_docker
@pytest.mark.parametrize(
    ("folder", "scenario", "turns"),
    [
        # HANDLE AID, unknown map, WRITE/REWRITE length, browse INVREQs,
        # GET CONTAINER LENGERR, INVOKINGPROG after XCTL, CLEAR, DATAONLY
        ("screens-cics", "hunt.screens", 11),
        # IGNORE CONDITION lets a READ with no RESP go on
        ("screens-cics", "ignore.screens", 2),
        # MFS output system literal takes no bytes of the program's segment
        ("screens-ims-system-literal", "syslit.screens", None),
        # MFS input FILL=NULL compresses an empty field out
        ("screens-ims-fill-null", "fillnull.screens", None),
    ],
)
def test_screens_repro_passes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    folder: str,
    scenario: str,
    turns: int | None,
) -> None:
    rc = _run(tmp_path, monkeypatch, folder, "screens", scenario)
    out = capsys.readouterr().out
    # hunt.screens sends an unknown map on purpose: that problem exits 1
    assert rc == (1 if scenario == "hunt.screens" else 0), out
    assert " 0 failed" in out, out
    if turns is not None:
        assert f"{turns} turns, {turns} passed, 0 failed" in out
    if scenario == "hunt.screens":
        assert "NOSET(NOMAP), which no BMS source in MAPS defines" in out
    if scenario == "ignore.screens":
        assert "problems:" not in out
