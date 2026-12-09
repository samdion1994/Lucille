"""The `lu testdata` / `lu cobol convert` findings of the 2026-12-09 bug hunt
(fixtures: the hunt's inputs and small checkouts, fixtures/bug_hunt_1209)."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from lucille.cli import main as lu_main

FIXTURES = Path(__file__).parent / "fixtures" / "bug_hunt_1209"
INPUTS = FIXTURES / "inputs"


def _repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str) -> Path:
    work = tmp_path / "r"
    shutil.copytree(FIXTURES / "repos" / name, work)
    monkeypatch.chdir(work)
    assert lu_main(["init", "."]) == 0
    return work


def _convert(*argv: str) -> int:
    return lu_main(["cobol", "convert", *argv])


def test_redefines_view_of_a_record_type_holds_valid_packed_data(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # 1: BODY PIC X(6) was filled with letters, so AMT (COMP-3, in
    # BODY-A REDEFINES BODY) was invalid packed data in every record.
    work = _repo(tmp_path, monkeypatch, "01-redefines-record-types")
    assert lu_main(["testdata", "--out", "out"]) == 0
    said = " ".join(capsys.readouterr().out.split())
    assert "generated through REC.BODY-A" in said
    report = tmp_path / "rep.json"
    _convert(
        "-c", "cpy/RTREC.cpy", "--from", "record", "--charset", "ebcdic",
        "--view", "BODY-A", "--to", "csv", str(work / "out" / "MY.RT.DATA"),
        "-o", str(tmp_path / "x.csv"), "--report", str(report),
    )  # fmt: skip
    assert json.loads(report.read_text())["error_count"] == 0


def test_a_small_record_with_a_long_field_of_its_own_is_generated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # 2: K-TYPE X(2), K-ID S9(5) COMP-3, K-NAME X(10) was "mostly one field".
    work = _repo(tmp_path, monkeypatch, "02-small-record")
    assert lu_main(["testdata", "--out", "out"]) == 0
    assert "MY.K.PS: 100 records of 15 bytes" in capsys.readouterr().out
    assert (work / "out" / "MY.K.PS").stat().st_size == 1500


def test_a_windows_1252_csv_converts_with_a_note(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # 3: a traceback (UnicodeDecodeError) on Excel's cp1252 CSV.
    rc = _convert(
        "-c", str(INPUTS / "B.cpy"), "--from", "csv", "--to", "record",
        str(INPUTS / "cp1252.csv"), "-o", str(tmp_path / "x.dat"),
    )  # fmt: skip
    assert rc == 0
    assert "read as Windows-1252" in capsys.readouterr().err


def test_a_field_that_does_not_decode_is_left_empty(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # 4: `-12` in PIC S9(3) decoded as 12.
    out = tmp_path / "z.csv"
    _convert("-c", str(INPUTS / "Z.cpy"), "--to", "csv", str(INPUTS / "minus.dat"),
             "-o", str(out))  # fmt: skip
    assert out.read_text().splitlines()[1].startswith(",")


def test_an_rdw_record_shorter_than_its_counter_is_an_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # 5: CNT=3 needs 10 bytes, the RDW body has 6: no error, even --strict.
    rc = _convert(
        "-c", str(INPUTS / "V.cpy"), "--record-format", "variable", "--to", "csv",
        "--strict", str(INPUTS / "v3.dat"), "-o", str(tmp_path / "v.csv"),
    )  # fmt: skip
    assert rc != 0


def test_mask_keeps_digits_where_a_redefines_reads_a_number(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # 6: IDNUM X(9) under CUST-SSN 9(9) was masked as XXXXXXXXX.
    record, masked = tmp_path / "m.dat", tmp_path / "masked.dat"
    _convert("-c", str(INPUTS / "M.cpy"), "--from", "csv", "--to", "record",
             str(INPUTS / "m.csv"), "-o", str(record))  # fmt: skip
    _convert("-c", str(INPUTS / "M.cpy"), "--to", "record", "--mask", str(record),
             "-o", str(masked))  # fmt: skip
    assert masked.read_bytes()[:9].isdigit()
    report = tmp_path / "rep.json"
    _convert("-c", str(INPUTS / "M.cpy"), "--to", "csv", "--view", "SSN-R",
             str(masked), "-o", str(tmp_path / "s.csv"), "--report", str(report))  # fmt: skip
    assert json.loads(report.read_text())["error_count"] == 0


def test_testdata_says_comp2_is_ieee(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # 7: no note that COMP-1/COMP-2 are IEEE 754, not z/OS hex float.
    work = _repo(tmp_path, monkeypatch, "07-comp2")
    assert lu_main(["testdata", "--out", "out"]) == 0
    assert "IEEE 754" in capsys.readouterr().out
    assert "IEEE 754" in (work / "out" / "README.md").read_text()


_DATEPARM_PROGRAM = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. DPREAD.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT DATE-PARMS-FILE ASSIGN TO DATEPARM.
       DATA DIVISION.
       FILE SECTION.
       FD  DATE-PARMS-FILE.
       01  FD-DATEPARM-REC     PIC X(80).
       WORKING-STORAGE SECTION.
       01  WS-DATEPARM-RECORD.
           05  WS-START-DATE   PIC X(10).
           05  FILLER          PIC X(01).
           05  WS-END-DATE     PIC X(10).
       PROCEDURE DIVISION.
           OPEN INPUT DATE-PARMS-FILE
           READ DATE-PARMS-FILE INTO WS-DATEPARM-RECORD
           CLOSE DATE-PARMS-FILE
           GOBACK.
"""
_DATEPARM_JOB = """\
//DPJOB    JOB CLASS=A
//STEP1    EXEC PGM=DPREAD
//DATEPARM DD DSN=APP.DATEPARM,DISP=SHR
"""


def test_a_file_read_into_a_shorter_record_is_generated_padded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # 8: CBTRN03C's DATEPARM (21-byte INTO record, 80-byte FD) was left out.
    (tmp_path / "DPREAD.cbl").write_text(_DATEPARM_PROGRAM)
    (tmp_path / "DPJOB.jcl").write_text(_DATEPARM_JOB)
    monkeypatch.chdir(tmp_path)
    assert lu_main(["init", "."]) == 0
    assert lu_main(["testdata", "--out", "out"]) == 0
    said = capsys.readouterr().out
    assert "APP.DATEPARM: 100 records of 80 bytes" in said
    assert "WS-DATEPARM-RECORD" in said
    data = (tmp_path / "out" / "APP.DATEPARM").read_bytes()
    assert len(data) == 8000
    assert data[21:80] == b"\x40" * 59


def test_a_number_with_an_underscore_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # 10: `1_0` was written as 10.00.
    csv = tmp_path / "u.csv"
    csv.write_text("NM,AM\nab,1_0\n")
    rc = _convert("-c", str(INPUTS / "B.cpy"), "--from", "csv", "--to", "record",
                  str(csv), "-o", str(tmp_path / "u.dat"))  # fmt: skip
    assert rc != 0


def test_generate_data_csv_keeps_the_record_columns(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """CodeRabbit on PR 140: generate data's CSV kept the overlay's columns,
    which convert and decode do not read back; the overlay is now only for
    byte output (record, hex) and lu testdata."""
    csv_out = tmp_path / "g.csv"
    assert lu_main(
        ["cobol", "generate", "data", str(INPUTS / "RT.cpy"), "--rows", "3",
         "--seed", "1", "-o", str(csv_out)]
    ) == 0  # fmt: skip
    header = csv_out.read_text().splitlines()[0]
    assert "BODY" in header and "AMT" not in header
    back = tmp_path / "g.dat"
    assert _convert(
        "-c", str(INPUTS / "RT.cpy"), "--from", "csv", "--to", "record",
        str(csv_out), "-o", str(back),
    ) == 0  # fmt: skip
    rec = tmp_path / "g.rec"
    assert lu_main(
        ["cobol", "generate", "data", str(INPUTS / "RT.cpy"), "--rows", "3",
         "--seed", "1", "--format", "record", "-o", str(rec)]
    ) == 0  # fmt: skip
    report = tmp_path / "rep.json"
    _convert(
        "-c", str(INPUTS / "RT.cpy"), "--from", "record", "--view", "BODY-A",
        "--to", "csv", str(rec), "-o", str(tmp_path / "v.csv"),
        "--report", str(report),
    )  # fmt: skip
    assert json.loads(report.read_text())["error_count"] == 0
    capsys.readouterr()


def test_a_read_into_part_of_a_record_is_not_the_files_layout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """CodeRabbit on PR 140: READ INTO a 05 under a working-storage record
    made the whole record the file's layout, its bytes at the wrong place."""
    program = _DATEPARM_PROGRAM.replace(
        "       01  WS-DATEPARM-RECORD.\n"
        "           05  WS-START-DATE   PIC X(10).\n"
        "           05  FILLER          PIC X(01).\n"
        "           05  WS-END-DATE     PIC X(10).\n",
        "       01  WS-HOLDER.\n"
        "           05  WS-PREFIX       PIC X(30).\n"
        "           05  WS-DATEPARM-RECORD.\n"
        "               10  WS-START-DATE   PIC X(10).\n"
        "               10  FILLER          PIC X(01).\n"
        "               10  WS-END-DATE     PIC X(10).\n",
    )
    assert "WS-HOLDER" in program
    (tmp_path / "DPREAD.cbl").write_text(program)
    (tmp_path / "DPJOB.jcl").write_text(_DATEPARM_JOB)
    monkeypatch.chdir(tmp_path)
    assert lu_main(["init", "."]) == 0
    lu_main(["testdata", "--out", "out"])
    said = capsys.readouterr().out
    assert "WS-HOLDER" not in said
