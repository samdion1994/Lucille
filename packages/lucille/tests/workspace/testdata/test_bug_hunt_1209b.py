"""The `lu testdata` / `lu cobol convert` / generate data findings of the
second 2026-12-09 bug hunt (fixtures: fixtures/bug_hunt_1209b)."""

from __future__ import annotations

import csv
import io
import json
import shutil
from pathlib import Path

import pytest

from lucille.cli import main as lu_main
from lucille.cobol.layout.fields import expand_condition_values

FIXTURES = Path(__file__).parent / "fixtures" / "bug_hunt_1209b"
INPUTS = FIXTURES / "inputs"


def _repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str) -> Path:
    work = tmp_path / "r"
    shutil.copytree(FIXTURES / "repos" / name, work)
    monkeypatch.chdir(work)
    assert lu_main(["init", "."]) == 0
    return work


def _convert(*argv: str) -> int:
    return lu_main(["cobol", "convert", *argv])


def _report(tmp_path: Path, *argv: str) -> tuple[int, dict]:
    path = tmp_path / "report.json"
    rc = _convert(*argv, "--report", str(path))
    return rc, json.loads(path.read_text())


def _csv_rows(path: Path) -> list[dict[str, str]]:
    return list(csv.DictReader(io.StringIO(path.read_text())))


def test_header_and_detail_fd_generates_the_detail_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """#1: the detail 01 the program uses, not the header 01, is generated."""
    work = _repo(tmp_path, monkeypatch, "01-header-detail")
    assert lu_main(["testdata", "--out", "out"]) == 0
    assert "from V-DTL in VARRD" in capsys.readouterr().out
    rc, report = _report(
        tmp_path, "-c", str(work / "cbl" / "VARRD.cbl"), "--record", "V-DTL",
        "--from", "record", "--charset", "ebcdic", "--to", "csv",
        str(work / "out" / "MY.V.DATA"), "-o", str(tmp_path / "d.csv"),
    )  # fmt: skip
    assert report["error_count"] == 0


def test_two_record_types_tie_the_type_to_the_view(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """#2: records generated through BODY-A all say type 'A'."""
    work = _repo(tmp_path, monkeypatch, "02-two-record-types")
    assert lu_main(["testdata", "--out", "out"]) == 0
    assert "every record is REC-TYPE 'A'" in " ".join(capsys.readouterr().out.split())
    out = tmp_path / "a.csv"
    _convert(
        "-c", "cpy/RTREC.cpy", "--from", "record", "--charset", "ebcdic",
        "--view", "BODY-A", "--to", "csv", str(work / "out" / "MY.RT.DATA"),
        "-o", str(out),
    )  # fmt: skip
    assert {r["REC-TYPE"] for r in _csv_rows(out)} == {"A"}


def test_scientific_notation_is_refused(tmp_path: Path) -> None:
    """#3: `4.11111E+15` is a rounded spreadsheet display, not a number."""
    rc, report = _report(
        tmp_path, "-c", str(INPUTS / "C.cpy"), "--from", "csv", "--to", "record",
        "--strict", str(INPUTS / "e.csv"), "-o", str(tmp_path / "e.dat"),
    )  # fmt: skip
    assert rc == 1
    assert "scientific notation" in report["errors"][0]["message"]


def test_mask_writes_packed_bytes_under_a_packed_view(tmp_path: Path) -> None:
    """#4: a text field a COMP-3 view reads is masked with packed bytes."""
    masked = tmp_path / "masked.dat"
    _convert(
        "-c", str(INPUTS / "M2.cpy"), "--to", "record", "--mask",
        str(INPUTS / "m2.dat"), "-o", str(masked),
    )  # fmt: skip
    rc, report = _report(
        tmp_path, "-c", str(INPUTS / "M2.cpy"), "--view", "SSN-R", "--to", "csv",
        str(masked), "-o", str(tmp_path / "v.csv"),
    )  # fmt: skip
    assert report["error_count"] == 0
    assert _csv_rows(tmp_path / "v.csv")[0]["CUST-SSN"] != "123456789"


def test_mask_keeps_ssn_email_phone_keys_distinct(tmp_path: Path) -> None:
    """#5: each SSN, email and phone gets a stand-in of its own."""
    out = tmp_path / "s.csv"
    _convert(
        "-c", str(INPUTS / "S.cpy"), "--from", "csv", "--to", "csv", "--mask",
        str(INPUTS / "s.csv"), "-o", str(out),
    )  # fmt: skip
    rows = _csv_rows(out)
    for column in ("EMP-SSN", "EMP-EMAIL", "EMP-PHONE"):
        assert len({r[column] for r in rows}) == len(rows), column


def test_mask_alternate_key_stays_unique(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#5: lu testdata --mask keeps an ALTERNATE KEY's values distinct."""
    work = _repo(tmp_path, monkeypatch, "05-mask-alternate-key")
    assert lu_main(["testdata", "--out", "out", "--mask"]) == 0
    rows = _csv_rows(work / "out" / "readable" / "MY.EMP.KSDS.csv")
    assert len({r["EMP-SSN"] for r in rows}) == len(rows)


def test_thru_ranges_keep_their_end_points_and_scale() -> None:
    """#6: the upper end point, the field's decimal places, zero."""
    assert expand_condition_values(["1", "THROUGH:99999"])[-1] == "99999"
    assert "1.000" in expand_condition_values(["0", "THROUGH:1"], scale=3)
    assert "0.0" in expand_condition_values(["-5.5", "THROUGH:5.5"])


def test_record_to_record_keeps_undecodable_number_bytes(tmp_path: Path) -> None:
    """#7: LOW-VALUES in a COMP-3 field and `1 2` in a zoned one are copied,
    not written over with zero."""
    out = tmp_path / "la.dat"
    _convert(
        "-c", str(INPUTS / "L.cpy"), "--charset", "ebcdic", "--out-charset",
        "ascii", "--to", "record", str(INPUTS / "l.dat"), "-o", str(out),
    )  # fmt: skip
    assert out.read_bytes()[:10] == b"ABCD\x00\x00\x001 2"


def test_csv_to_json_is_checked_against_the_layout(tmp_path: Path) -> None:
    """#8: --strict checks CSV/JSON to CSV/JSON too."""
    rc, report = _report(
        tmp_path, "-c", str(INPUTS / "C.cpy"), "--from", "csv", "--to", "json",
        "--strict", str(INPUTS / "bad.csv"), "-o", str(tmp_path / "b.json"),
    )  # fmt: skip
    assert rc == 1 and report["error_count"] >= 3


@pytest.mark.parametrize("name", ["u16.csv", "cr.csv", "u16.json"])
def test_utf16_and_cr_only_inputs_convert(tmp_path: Path, name: str) -> None:
    """#9: UTF-16 (with a BOM) and CR-only CSV read cleanly."""
    source = "json" if name.endswith(".json") else "csv"
    rc = _convert(
        "-c", str(INPUTS / "C.cpy"), "--from", source, "--to", "record",
        str(INPUTS / name), "-o", str(tmp_path / "x.dat"),
    )  # fmt: skip
    assert rc == 0
    assert (tmp_path / "x.dat").stat().st_size > 0


def test_read_into_a_group_at_offset_zero_is_generated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """#10: READ INF INTO WS-IN, WS-IN the first 05 of a longer record."""
    _repo(tmp_path, monkeypatch, "10-into-part")
    assert lu_main(["testdata", "--out", "out"]) == 0
    assert "from WS-AREA.WS-IN in PART" in capsys.readouterr().out


def test_key_past_a_short_into_record_is_filled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """#10: a KSDS read INTO a record ending before the key: the key goes
    in the padding, one per record."""
    work = _repo(tmp_path, monkeypatch, "10-short-into-key")
    assert lu_main(["testdata", "--out", "out"]) == 0
    assert "MY.S.KSDS: 100 records of 28 bytes" in capsys.readouterr().out
    data = (work / "out" / "MY.S.KSDS").read_bytes()
    keys = {data[i + 20 : i + 28] for i in range(0, len(data), 28)}
    assert len(keys) == 100


def test_a_line_break_in_a_csv_value_is_refused(tmp_path: Path) -> None:
    """#11: a quoted CSV value holding CR LF is not written into a record."""
    rc, report = _report(
        tmp_path, "-c", str(INPUTS / "N.cpy"), "--from", "csv", "--to", "record",
        "--strict", str(INPUTS / "ml.csv"), "-o", str(tmp_path / "ml.dat"),
    )  # fmt: skip
    assert rc == 1 and "line break" in report["errors"][0]["message"]
