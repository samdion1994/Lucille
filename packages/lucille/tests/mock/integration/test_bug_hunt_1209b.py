"""The `lu mock` batch repros of the second 2026-12-09 bug hunt, compiled
and run (fixtures: tests/mock/fixtures/bug_hunt_1209b, the hunt's folders;
cases whose expectation was itself wrong were left out)."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from lucille.mock.cli.main import main
from tests.mock.integration._docker import requires_docker

FIXTURES = Path(__file__).parent.parent / "fixtures" / "bug_hunt_1209b"


def _work(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, folder: str) -> Path:
    work = tmp_path / "w"
    shutil.copytree(FIXTURES / folder, work)
    monkeypatch.chdir(work)
    return work


@requires_docker
@pytest.mark.parametrize(
    ("folder", "program", "cut", "count"),
    [
        ("01-sql-insert-host-structure", "S2.cbl", "S2.cut", 2),
        ("02-sql-ebcdic-lost-in-expressions", "S3.cbl", "S3.cut", 4),
        ("03-sql-char-blank-padding", "S1.cbl", "S1.cut", 10),
        ("04-sort-never-real", "SRT.cbl", "R.cut", 1),
        ("04-sort-never-real", "SRT2.cbl", "R2.cut", 1),
        ("06-real-file-record-varying", "VR.cbl", "VR.cut", 3),
        ("06-real-file-record-varying", "WF2.cbl", "T3.cut", 2),
        ("08-sql-like-case-insensitive", "S4.cbl", "S4.cut", 10),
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
    work = _work(tmp_path, monkeypatch, folder)
    rc = main(["run", program, "--cut", cut])
    out = capsys.readouterr().out
    assert rc == 0, out
    assert f"{count} run, 0 failed" in out
    if cut == "VR.cut":
        # SAVE FILE of a VB file: RDW records, not GnuCOBOL's headers
        assert (work / "saved.dat").read_bytes() == b"\x00\x09\x00\x00HELLO"


@requires_docker
@pytest.mark.parametrize(
    ("folder", "program", "results"),
    [
        # the GN + GNP loop: the child loop runs, no error branch
        (
            "05-dli-gnp-end-reply",
            "DL1.cbl",
            {"WS-ERR": '"N"', "WS-CUSTS": "001", "WS-ORDS": "001"},
        ),
        # a pure-procedure SORT runs for real: every record is written
        ("04-sort-never-real", "SRT.cbl", {"WS-COUNT": "00010"}),
        # a [wrappers] DL/I wrapper with its own argument order
        ("10-wrapper-own-arg-order", "CUSTDL.cbl", {"WS-COUNT": "001"}),
    ],
)
def test_generated_suite_runs_the_program_logic(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    folder: str,
    program: str,
    results: dict[str, str],
) -> None:
    work = _work(tmp_path, monkeypatch, folder)
    assert main(["generate", program, "-o", "G.cut", "--seed", "1"]) == 0
    rc = main(["run", program, "--cut", "G.cut", "--record-expectations"])
    out = capsys.readouterr().out
    assert rc == 0, out
    cut = (work / "G.cut").read_text(encoding="utf-8")
    for name, value in results.items():
        assert f"EXPECT {name} TO BE {value}" in cut, cut
    if folder == "04-sort-never-real":
        assert "MOCK RETURN" not in cut


@requires_docker
def test_gdg_zero_after_plus_one_reads_the_job_start_generation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    work = _work(tmp_path, monkeypatch, "07-job-gdg-zero-after-plus-one")
    argv = ["job", "GDGJ.jcl", "--data", "data", "--src", "src"]
    # 3: "incomplete" (no expected datasets given), not a failure
    assert main([*argv, "--work-dir", "out", "--keep"]) in (0, 3)
    copies = list((work / "out").glob("*/datasets/MY.PREV.COPY"))
    assert copies
    assert copies[0].read_bytes().startswith(b"OLD0000001")


SCREENS = FIXTURES / "screens"


@requires_docker
@pytest.mark.parametrize(
    ("folder", "scenario", "turns"),
    [
        # MDT after DATAONLY, channels end with their task, RESP2, no-ERASE
        ("cics", "zb.screens", 12),
        # READ SET(pointer) and SET(ADDRESS OF item)
        ("cics/set", "set.screens", 2),
        ("cics/set-address", "set.screens", 2),
        # JUSTIFY=(RIGHT,ZERO) on RECEIVE MAP
        ("cics-justify", "justify.screens", 2),
    ],
)
def test_screens_repro_passes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    folder: str,
    scenario: str,
    turns: int,
) -> None:
    work = tmp_path / "w"
    shutil.copytree(SCREENS, work)
    monkeypatch.chdir(work / folder)
    rc = main(["screens", scenario])
    out = capsys.readouterr().out
    # zb.screens types into a protected field and past a field's end on
    # purpose: those problems make the run fail
    assert rc == (1 if scenario == "zb.screens" else 0), out
    assert f"{turns} turns, {turns} passed, 0 failed" in out
    if scenario == "zb.screens":
        # a scenario a terminal could not send is named, not taken silently
        assert "types into MSG, a protected field" in out
        assert "types 12 characters into USERID, which holds 8" in out
