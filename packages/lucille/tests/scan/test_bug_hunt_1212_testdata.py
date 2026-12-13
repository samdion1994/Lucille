"""Regression tests for the 2026-12-12 bug hunt's `lu testdata`, convert
and masking findings: unique alternate keys, READ KEY IS an alternate key,
a numeric field moved into a text key, MOVE CORRESPONDING, a copied
checkout, CSV rows of the wrong width, values past an ODO counter, the
EBCDIC hint, PIC A, the FTP block and masked stand-ins."""

from __future__ import annotations

import csv
import json
import shutil
from pathlib import Path

import pytest

from lucille.cli import main as lu
from lucille.cobol.analysis.pii import PiiCategory, classify_field

FIXTURES = Path(__file__).parent / "fixtures" / "bug_hunt_1212_testdata"


def _checkout(tmp_path: Path, name: str) -> Path:
    root = tmp_path / name
    shutil.copytree(FIXTURES / name, root)
    return root


def _testdata(root: Path, monkeypatch: pytest.MonkeyPatch, *more: str) -> int:
    monkeypatch.chdir(root)
    return lu(["testdata", "--out", "out", *more])


def _column(root: Path, dataset: str, name: str) -> list[str]:
    path = root / "out" / "readable" / f"{dataset}.csv"
    with path.open(newline="", encoding="utf-8") as handle:
        return [row[name] for row in csv.DictReader(handle)]


def test_a_unique_alternate_key_gets_one_record_per_value(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("01-lookups", "02-unique-aix"):
        root = _checkout(tmp_path, name)
        assert _testdata(root, monkeypatch, "--rows", "1000") == 0
        emails = _column(root, "MY.CUST.KSDS", "CUST-EMAIL")
        assert len(emails) == len(set(emails)) > 900


def test_alternate_key_numeric_key_and_corresponding_moves_are_linked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _checkout(tmp_path, "01-lookups")
    assert _testdata(root, monkeypatch) == 0
    emails = set(_column(root, "MY.CUST.KSDS", "CUST-EMAIL"))
    products = set(_column(root, "MY.PROD.KSDS", "PROD-CODE"))
    assert all(v in emails for v in _column(root, "MY.TXN.DATA", "TXN-EMAIL"))
    assert all(v in products for v in _column(root, "MY.TXN.DATA", "TXN-PROD"))
    assert all(v.isdigit() for v in products)

    root = _checkout(tmp_path, "05-move-corresponding")
    assert _testdata(root, monkeypatch) == 0
    branches = set(
        zip(
            _column(root, "MY.BRANCH.KSDS", "BR-REGION"),
            _column(root, "MY.BRANCH.KSDS", "BR-NO"),
            strict=True,
        )
    )
    txn = zip(
        _column(root, "MY.TXN.DATA", "BR-REGION"),
        _column(root, "MY.TXN.DATA", "BR-NO"),
        strict=True,
    )
    assert all(pair in branches for pair in txn)


def test_a_copied_checkout_is_scanned_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = _checkout(tmp_path, "01-lookups")
    assert _testdata(original, monkeypatch) == 0
    copy = tmp_path / "copy"
    shutil.copytree(original, copy)
    shutil.rmtree(copy / "out")
    jcl = copy / "jcl" / "POSTJ.jcl"
    jcl.write_text(jcl.read_text().replace("MY.TXN.DATA", "MY.TXN.MOVED"))
    assert _testdata(copy, monkeypatch) == 0
    assert (copy / "out" / "readable" / "MY.TXN.MOVED.csv").is_file()


def test_the_ftp_block_names_a_flat_dataset_per_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _checkout(tmp_path, "01-lookups")
    assert _testdata(root, monkeypatch) == 0
    readme = (root / "out" / "README.md").read_text()
    targets = [
        line.split("'")[1] for line in readme.splitlines() if line.startswith("put ")
    ]
    assert "YOUR.FLAT.DATASET" not in readme
    assert len(targets) == len(set(targets))


def _convert(tmp_path: Path, *args: str) -> int:
    return lu(["cobol", "convert", *args])


def test_convert_refuses_a_csv_row_with_extra_or_missing_cells(tmp_path: Path) -> None:
    data = tmp_path / "rc.csv"
    data.write_text("R-ID,R-AMT,R-NAME\n1,10.00,SMITH, JOHN\n2,20.00,DOE\n")
    out = tmp_path / "rc.dat"
    args = ["-c", str(FIXTURES / "R.cpy"), "--from", "csv", "--to", "record"]
    assert _convert(tmp_path, *args, "--strict", str(data), "-o", str(out)) != 0
    short = tmp_path / "short.csv"
    short.write_text("R-ID,R-AMT,R-NAME\n2,20.00\n")
    assert _convert(tmp_path, *args, "--strict", str(short), "-o", str(out)) != 0


def test_convert_refuses_values_past_the_odo_counter(tmp_path: Path) -> None:
    data = tmp_path / "v.json"
    data.write_text(
        json.dumps(
            [{"V-ID": "DDD", "V-CNT": "1", "V-ITEM(1)": "Z1", "V-ITEM(2)": "Z2"}]
        )
    )
    code = _convert(
        tmp_path,
        "-c",
        str(FIXTURES / "V.cpy"),
        "--from",
        "json",
        "--to",
        "record",
        "--record-format",
        "variable",
        "--strict",
        str(data),
        "-o",
        str(tmp_path / "v.dat"),
    )
    assert code != 0


def test_convert_says_to_try_ebcdic(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    ebc = tmp_path / "b.ebc"
    assert (
        lu(
            [
                "cobol",
                "generate",
                "data",
                str(FIXTURES / "B.cpy"),
                "--rows",
                "3",
                "--format",
                "record",
                "--charset",
                "ebcdic",
                "-o",
                str(ebc),
            ]
        )
        == 0
    )
    capsys.readouterr()
    _convert(
        tmp_path,
        "-c",
        str(FIXTURES / "B.cpy"),
        "--to",
        "csv",
        str(ebc),
        "-o",
        str(tmp_path / "b.csv"),
    )
    assert "--charset ebcdic" in capsys.readouterr().err


def test_pic_a_refuses_a_digit_under_strict(tmp_path: Path) -> None:
    data = tmp_path / "a.csv"
    data.write_text("R-ID,R-AMT,R-NAME\n1,1.00,AB1D\n")
    book = tmp_path / "A.cpy"
    book.write_text(
        "       01 R-REC.\n          05 R-ID PIC 9(4).\n"
        "          05 R-AMT PIC 9(3)V99.\n          05 R-NAME PIC A(4).\n"
    )
    args = ["-c", str(book), "--from", "csv", "--to", "record", "--strict"]
    assert _convert(tmp_path, *args, str(data), "-o", str(tmp_path / "a.dat")) != 0


def _masked(tmp_path: Path, book: str, text: str) -> list[dict[str, str]]:
    data = tmp_path / f"{book}.csv"
    data.write_text(text)
    out = tmp_path / f"{book}.out.csv"
    assert (
        _convert(
            tmp_path,
            "-c",
            str(FIXTURES / f"{book}.cpy"),
            "--from",
            "csv",
            "--to",
            "csv",
            "--mask",
            str(data),
            "-o",
            str(out),
        )
        == 0
    )
    with out.open(newline="", encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


def test_masked_stand_ins_stay_distinct_and_join_across_shapes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LUCILLE_MASK_KEY", "k")
    rows = "".join(f"a{i}@b.com,212{i:07d},{100000000 + i}\n" for i in range(3000))
    masked = _masked(tmp_path, "E", "E-EMAIL,E-PHONE,E-SSN\n" + rows)
    for name in ("E-EMAIL", "E-PHONE", "E-SSN"):
        values = [row[name] for row in masked]
        assert len(set(values)) == len(values)
    one = _masked(
        tmp_path,
        "J1",
        "J1-SSN,J1-CARD,J1-PHONE\n123-45-6789,4111-1111-1111-1111,212-555-0100\n",
    )[0]
    two = _masked(
        tmp_path,
        "J2",
        "J2-SSN,J2-CARD,J2-PHONE\n123456789,4111111111111111,2125550100\n",
    )[0]
    assert one["J1-SSN"].replace("-", "") == two["J2-SSN"]
    assert one["J1-CARD"].replace("-", "") == two["J2-CARD"]
    assert one["J1-PHONE"].replace("-", "") == two["J2-PHONE"]
    assert two["J2-PHONE"].startswith("555")
    assert one["J1-CARD"].count("-") == 3 and "4111" not in one["J1-CARD"]


def test_a_field_named_for_the_card_is_a_card() -> None:
    found = classify_field("CUST-CARD", picture="X(16)", size=16)
    assert found is not None and found[0] is PiiCategory.PAYMENT_CARD
