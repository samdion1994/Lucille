"""Regression tests for the 2026-12-13 bug hunt's `lu testdata`, generate
data, convert and masking findings (fixtures in
``fixtures/bug_hunt_1213_testdata``)."""

from __future__ import annotations

import csv
import io
import json
import shutil
from pathlib import Path

import pytest

from lucille.cli import main as lu

FIXTURES = Path(__file__).parent / "fixtures" / "bug_hunt_1213_testdata"
INPUTS = FIXTURES / "inputs"


def _testdata(tmp_path: Path, name: str, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / name
    shutil.copytree(FIXTURES / name, root)
    monkeypatch.chdir(root)
    assert lu(["testdata", "--out", "out"]) == 0
    return root


def _rows(root: Path, dataset: str) -> list[dict[str, str]]:
    path = root / "out" / "readable" / f"{dataset}.csv"
    with path.open(newline="", encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


def _lu(capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[int, str, str]:
    try:
        code = lu(list(argv))
    except SystemExit as exc:
        code = int(exc.code or 0)
    out = capsys.readouterr()
    return code, out.out, out.err


def test_key_moves_between_sizes_and_usages_are_linked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _testdata(tmp_path, "01-key-sizes", monkeypatch)
    txn = _rows(root, "MY.TXN")
    for dataset, source, key in (
        ("MY.A.KSDS", "TXN-A", "A-ID"),  # 9(9) -> S9(9) COMP-3
        ("MY.B.KSDS", "TXN-B", "B-ID"),  # 9(5) -> 9(9)
        ("MY.D.KSDS", "TXN-D", "D-ID"),  # S9(7) COMP-3 -> 9(7)
    ):
        keys = {int(r[key]) for r in _rows(root, dataset)}
        assert all(int(r[source]) in keys for r in txn), dataset
    keys_c = {r["C-ID"].strip() for r in _rows(root, "MY.C.KSDS")}  # X(5) -> X(8)
    assert all(r["TXN-C"].strip() in keys_c for r in txn)


def test_a_key_changed_on_the_way_is_not_linked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "01-key-sizes"
    shutil.copytree(FIXTURES / "01-key-sizes", root)
    monkeypatch.chdir(root)
    code, out, err = _lu(capsys, "testdata", "--out", "out")
    assert code == 0
    assert "WS-HOLD (ADD) changes the value on the way" in out + err


def test_a_link_keeps_the_source_fields_88_values(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _testdata(tmp_path, "02-88-source", monkeypatch)
    types = {r["TXN-TYPE"] for r in _rows(root, "MY.TXN")}
    assert types and types <= {"DB", "CR", "RF"}


def test_text_dates_times_and_timestamps_keep_their_shape(
    capsys: pytest.CaptureFixture[str],
) -> None:
    code, out, _ = _lu(
        capsys,
        "cobol",
        "generate",
        "data",
        str(INPUTS / "D.cpy"),
        "--rows",
        "20",
        "--seed",
        "2",
        "--format",
        "csv",
    )
    assert code == 0
    for row in csv.DictReader(io.StringIO(out)):
        assert len(row["D-OPEN-DATE"]) == 8 and row["D-OPEN-DATE"].isdigit()
        assert len(row["D-END-DT"]) == 6 and row["D-END-DT"].isdigit()
        stamp = row["D-UPD-TS"]
        assert len(stamp) == 26 and stamp[4] == "-" and stamp[10] == "-"
        assert stamp[13] == "." and stamp[19] == "."
        assert len(row["D-UPD-TIME"]) == 8 and row["D-UPD-TIME"][2] == ":"


def test_masked_dates_keep_their_shape(capsys: pytest.CaptureFixture[str]) -> None:
    code, out, _ = _lu(
        capsys,
        "cobol",
        "convert",
        "-c",
        str(INPUTS / "X.cpy"),
        "--from",
        "csv",
        "--to",
        "csv",
        "--mask",
        str(INPUTS / "x.csv"),
    )
    assert code == 0
    row = next(csv.DictReader(io.StringIO(out)))
    assert row == {
        "X-CARD-EXP-MMYY": "12/99",
        "X-CARD-EXP-N": "1299",
        "X-CARD-EXPIRY-YM": "209912",
        "X-CARD-EXPIRAION-DATE": "2099-12-31",
    }
    code, out, _ = _lu(
        capsys,
        "cobol",
        "convert",
        "-c",
        str(INPUTS / "M.cpy"),
        "--from",
        "csv",
        "--to",
        "json",
        "--mask",
        str(INPUTS / "m.csv"),
    )
    masked = json.loads(out)[0]
    assert masked["M-DOB-TXT"] == "01/01/1900"
    assert masked["M-BIRTH-DATE"] in ("01011900", "1011900")
    assert masked["M-DOB-6"] == "000101"
    assert masked["M-DOB-JUL"] != "80015"


def _luhn(number: str) -> bool:
    total = 0
    for i, ch in enumerate(reversed(number)):
        x = int(ch) * (2 if i % 2 else 1)
        total += x - 9 if x > 9 else x
    return total % 10 == 0


def test_masked_cards_pass_luhn_and_keep_their_brand(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LUCILLE_MASK_KEY", "x")
    code, out, _ = _lu(
        capsys,
        "cobol",
        "convert",
        "-c",
        str(INPUTS / "K.cpy"),
        "--from",
        "csv",
        "--to",
        "csv",
        "--mask",
        str(INPUTS / "k.csv"),
    )
    assert code == 0
    with (INPUTS / "k.csv").open(newline="") as handle:
        source = list(csv.DictReader(handle))
    for before, after in zip(source, csv.DictReader(io.StringIO(out)), strict=True):
        for name in ("K-CARD-NUM", "K-CARD-NO"):
            real = before[name].lstrip("0")
            if not _luhn(real):
                continue
            masked = after[name].lstrip("0")
            assert masked != real and _luhn(masked) and masked[0] == real[0]


def test_record_contains_sets_the_lrecl_and_readers_that_disagree_get_a_note(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "05"
    shutil.copytree(FIXTURES / "05-lrecl-two-layouts", root)
    monkeypatch.chdir(root)
    code, out, err = _lu(capsys, "testdata", "--out", "out", "--format", "json")
    assert code == 0
    report = json.loads(out)
    lengths = {f["dataset"]: f["record_length"] for f in report["files"]}
    assert lengths["MY.A"] == 100
    assert any("MY.SHARED" in note and "PA" in note for note in report["notes"])


def test_a_record_with_several_fields_is_no_block(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _testdata(tmp_path, "11-block-name", monkeypatch)
    assert len(_rows(root, "MY.K.KSDS")) > 0


def test_a_gdg_goes_up_as_a_new_generation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _testdata(tmp_path, "12-gdg-proc-temp", monkeypatch)
    readme = (root / "out" / "README.md").read_text()
    assert "put MY.GDG.BASE 'MY.GDG.BASE(+1)'" in readme


@pytest.mark.parametrize("name", ["mc.csv", "e.csv", "m.json"])
def test_strict_convert_refuses_a_missing_value(
    capsys: pytest.CaptureFixture[str], name: str
) -> None:
    source = "json" if name.endswith(".json") else "csv"
    code, _, err = _lu(
        capsys,
        "cobol",
        "convert",
        "-c",
        str(INPUTS / "R.cpy"),
        "--from",
        source,
        "--to",
        "csv",
        "--strict",
        str(INPUTS / name),
    )
    assert code != 0, err


def test_unique_keeps_a_fields_88_values(capsys: pytest.CaptureFixture[str]) -> None:
    code, out, err = _lu(
        capsys,
        "cobol",
        "generate",
        "data",
        str(INPUTS / "U.cpy"),
        "--rows",
        "5",
        "--unique",
        "U-FLAG",
        "--format",
        "csv",
        "--seed",
        "1",
    )
    assert code == 0
    assert {r["U-FLAG"] for r in csv.DictReader(io.StringIO(out))} <= {"Y", "N"}
    assert "level 88 values" in err


def test_a_spanned_vbs_segment_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    copybook = tmp_path / "c.cpy"
    copybook.write_text("       01 R.\n           05 A PIC X(4).\n")
    data = tmp_path / "f.bin"
    data.write_bytes(
        bytes([0, 8, 1, 0]) + b"\xc1" * 4 + bytes([0, 8, 2, 0]) + b"\xc1" * 4
    )
    code, _, err = _lu(
        capsys,
        "cobol",
        "convert",
        "-c",
        str(copybook),
        "--from",
        "record",
        "--to",
        "csv",
        "--record-format",
        "variable",
        str(data),
    )
    assert code != 0
    assert "RECFM=VBS" in err
