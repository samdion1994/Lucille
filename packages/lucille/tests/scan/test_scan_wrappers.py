"""Wrapper programs declared in lucille.toml: a CALL to one is scanned like
the DL/I interface it wraps."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from lucille.cobol.api import IMSSegmentAnalyzer, parse_cobol
from lucille.core.wrappers import load_wrappers
from lucille.scan import api
from lucille.scan.cli import format_summary

TOML = """\
[wrappers.DBIO]
wraps = "dli"

[wrappers.DBACCESS]
wraps = "dli"
function_arg = 2
pcb_arg = 1
ssa_arg = 4

[wrappers.GETCUST]
wraps = "dli"
function = "GU"
segments = ["CUSTOMER"]
"""

ORDPGM = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. ORDPGM.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-GU            PIC X(4) VALUE 'GU  '.
       01  WS-ISRT          PIC X(4) VALUE 'ISRT'.
       01  WS-DBPGM         PIC X(8) VALUE 'DBIO'.
       01  ORDER-SSA.
           05  FILLER       PIC X(8) VALUE 'ORDER   '.
           05  FILLER       PIC X(1) VALUE ' '.
       01  ITEM-SSA.
           05  FILLER       PIC X(8) VALUE 'ORDITEM '.
           05  FILLER       PIC X(1) VALUE ' '.
       01  IO-AREA          PIC X(200).
       LINKAGE SECTION.
       01  DB-PCB           PIC X(60).
       PROCEDURE DIVISION USING DB-PCB.
       MAIN-PARA.
           CALL 'DBIO' USING WS-GU DB-PCB IO-AREA ORDER-SSA ITEM-SSA.
           CALL 'DBACCESS' USING DB-PCB WS-ISRT IO-AREA ORDER-SSA.
           CALL 'GETCUST' USING DB-PCB IO-AREA.
           CALL WS-DBPGM USING WS-GU DB-PCB IO-AREA ITEM-SSA.
           CALL 'OTHER' USING WS-GU DB-PCB IO-AREA ORDER-SSA.
           GOBACK.
"""


def _repo(tmp_path: Path, toml: str | None = TOML) -> Path:
    root = tmp_path / "repo"
    (root / "src").mkdir(parents=True)
    (root / "src" / "ORDPGM.cbl").write_text(ORDPGM, encoding="utf-8")
    if toml is not None:
        (root / "lucille.toml").write_text(toml, encoding="utf-8")
    return root


def _rows(db: Path, kind: str) -> list[tuple[str, int, str, dict[str, Any]]]:
    with sqlite3.connect(db) as conn:
        found = conn.execute(
            "SELECT target_name, line, resolution, detail_json FROM connections "
            "WHERE type = ? ORDER BY line, target_name",
            (kind,),
        ).fetchall()
    return [(name, line, res, json.loads(detail)) for name, line, res, detail in found]


def test_analyzer_reads_a_wrapper_like_cbltdli(tmp_path: Path) -> None:
    wrappers = load_wrappers(_repo(tmp_path))
    ast = parse_cobol(ORDPGM).ast
    assert IMSSegmentAnalyzer().analyze(ast) == []
    report = IMSSegmentAnalyzer(wrappers).report(ast)
    assert report.is_ims_program
    found = [
        (c.interface, c.function_code, c.pcb_name, c.io_area_name, c.segment_names)
        for c in report.calls
    ]
    assert found == [
        ("DBIO", "GU", "DB-PCB", "IO-AREA", ["ORDER", "ORDITEM"]),
        ("DBACCESS", "ISRT", "DB-PCB", None, ["ORDER"]),
        ("GETCUST", "GU", None, None, ["CUSTOMER"]),
        ("DBIO", "GU", "DB-PCB", "IO-AREA", ["ORDITEM"]),  # CALL WS-DBPGM
    ]


def test_scan_stores_the_segments_a_wrapper_call_names(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    db = tmp_path / "scan.db"
    summary = api.scan_repository(root, db, jobs=1)
    segments = [
        (name, line, d["dli_function_code"], d["via_routine"])
        for name, line, _res, d in _rows(db, "uses_ims_segment")
    ]
    assert segments == [
        ("ORDER", 19, "GU", "DBIO"),
        ("ORDITEM", 19, "GU", "DBIO"),
        ("ORDER", 20, "ISRT", "DBACCESS"),
        ("CUSTOMER", 21, "GU", "GETCUST"),
        ("ORDITEM", 22, "GU", "DBIO"),
    ]
    calls = {name: (res, d) for name, _line, res, d in _rows(db, "calls")}
    # A wrapper the repository does not hold is the IMS interface, not a
    # missing program; an undeclared one stays unresolved.
    assert calls["DBIO"][0] == "system"
    assert calls["DBIO"][1]["wraps"] == "dli"
    assert calls["DBIO"][1]["system_type"] == "IMS"
    assert calls["OTHER"][0] == "unresolved"
    assert "wraps" not in calls["OTHER"][1]
    assert "wrappers: DBACCESS, DBIO, GETCUST" in format_summary(summary)


def test_no_declaration_no_segments(tmp_path: Path) -> None:
    db = tmp_path / "scan.db"
    api.scan_repository(_repo(tmp_path, None), db, jobs=1)
    assert _rows(db, "uses_ims_segment") == []
    assert {res for _n, _l, res, _d in _rows(db, "calls")} == {"unresolved"}


def test_incremental_scan_reads_programs_again_when_wrappers_change(
    tmp_path: Path,
) -> None:
    root = _repo(tmp_path, None)
    db = tmp_path / "scan.db"
    api.scan_repository(root, db, jobs=1)
    (root / "lucille.toml").write_text(TOML, encoding="utf-8")
    summary = api.scan_repository(root, db, incremental=True, jobs=1)
    assert summary.detail["extracted"] == 1
    assert len(_rows(db, "uses_ims_segment")) == 5
    again = api.scan_repository(root, db, incremental=True, jobs=1)
    assert again.detail["extracted"] == 0
    (root / "lucille.toml").write_text("", encoding="utf-8")
    api.scan_repository(root, db, incremental=True, jobs=1)
    assert _rows(db, "uses_ims_segment") == []


def test_a_bad_table_costs_only_the_wrappers(tmp_path: Path) -> None:
    root = _repo(tmp_path, '[wrappers.DBIO]\nwraps = "vsam"\n')
    db = tmp_path / "scan.db"
    summary = api.scan_repository(root, db, jobs=1)
    assert len(summary.files) == 1
    assert "wraps must be one of" in summary.detail["wrappers_error"]
    assert "wrappers: not read (" in format_summary(summary)


def test_ims_dli_command_reads_the_wrappers(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from lucille.cli import main

    root = _repo(tmp_path)
    assert main(["cobol", "analyze", "ims-dli", str(root / "src" / "ORDPGM.cbl")]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["is_ims_program"] is True
    assert report["all_segments"] == ["CUSTOMER", "ORDER", "ORDITEM"]
    assert [c["interface"] for c in report["dli_calls"]] == [
        "DBIO",
        "DBACCESS",
        "GETCUST",
        "DBIO",
    ]


def test_ims_dli_command_reports_a_bad_table(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from lucille.cli import main

    root = _repo(tmp_path, "[wrappers.DBIO]\nfunction_arg = 1\n")
    code = main(["cobol", "analyze", "ims-dli", str(root / "src" / "ORDPGM.cbl")])
    assert code == 2
    assert "[wrappers.DBIO]" in capsys.readouterr().err


def test_ims_dli_command_keeps_to_the_program_s_own_config(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from lucille.cli import main

    root = _repo(tmp_path, "[cobol.project]\n")  # a config, no wrappers
    other = tmp_path / "other"
    other.mkdir()
    (other / "lucille.toml").write_text(TOML, encoding="utf-8")
    monkeypatch.chdir(other)
    assert main(["cobol", "analyze", "ims-dli", str(root / "src" / "ORDPGM.cbl")]) == 0
    assert json.loads(capsys.readouterr().out)["dli_calls"] == []


def test_an_ssa_before_the_function_code_names_one_segment(tmp_path: Path) -> None:
    """With `ssa_arg` first, the function code, PCB and I/O area that
    follow are not SSAs: `GU` is not a segment (issue 90)."""
    root = tmp_path / "repo"
    (root / "src").mkdir(parents=True)
    (root / "lucille.toml").write_text(
        '[wrappers.READSEG]\nwraps = "dli"\nssa_arg = 1\nfunction_arg = 2\n'
        "pcb_arg = 3\nio_area_arg = 4\n",
        encoding="utf-8",
    )
    program = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. PROG2.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-GU            PIC X(4) VALUE 'GU  '.
       01  IO-AREA          PIC X(100).
       01  CUST-SSA         PIC X(9) VALUE 'CUSTOMER '.
       LINKAGE SECTION.
       01  DB-PCB           PIC X(8).
       PROCEDURE DIVISION USING DB-PCB.
           CALL 'READSEG' USING CUST-SSA WS-GU DB-PCB IO-AREA.
           GOBACK.
"""
    (root / "src" / "PROG2.cbl").write_text(program, encoding="utf-8")
    report = IMSSegmentAnalyzer(load_wrappers(root)).report(parse_cobol(program).ast)
    (call,) = report.calls
    assert (call.function_code, call.pcb_name, call.io_area_name) == (
        "GU",
        "DB-PCB",
        "IO-AREA",
    )
    assert call.ssa_names == ["CUST-SSA"]
    assert call.segment_names == ["CUSTOMER"]

    db = tmp_path / "c.db"
    api.scan_repository(root, db, jobs=1)
    assert [row[0] for row in _rows(db, "uses_ims_segment")] == ["CUSTOMER"]
