"""Regressions for the masking, date and conversion findings of the
2026-12-14 bug hunt (`lu cobol convert`, `generate data`, masking)."""

from __future__ import annotations

import csv
import io
import json
from typing import Any

import pytest

from lucille.cobol.analysis.pii import PiiCategory, classify_field
from lucille.cobol.generators.data.convert import ConvertFormat, convert_bytes
from lucille.cobol.generators.data.decoding import RecordDecoder
from lucille.cobol.generators.data.encoding import Charset, EncodingOptions
from lucille.cobol.layout.values import _date_format, _render_date

EBCDIC = EncodingOptions(charset=Charset.EBCDIC)
ASCII = EncodingOptions(charset=Charset.ASCII)

SPLIT_CPY = """\
       01  CUST-REC.
           05  CUST-ID         PIC 9(6).
           05  CUST-SSN.
               10  SSN-AREA    PIC 9(3).
               10  SSN-GROUP   PIC 9(2).
               10  SSN-SERIAL  PIC 9(4).
           05  CUST-DOB.
               10  DOB-YYYY    PIC 9(4).
               10  DOB-MM      PIC 9(2).
               10  DOB-DD      PIC 9(2).
           05  CUST-NAME.
               10  FIRST       PIC X(10).
               10  LAST        PIC X(12).
           05  CUST-CARD-NUM.
               10  CARD-PART   PIC 9(4) OCCURS 4.
"""


def _convert(
    cpy: str,
    data: bytes,
    source: ConvertFormat,
    target: ConvertFormat,
    opts: EncodingOptions = EBCDIC,
    **kwargs: Any,
):
    decoder = RecordDecoder.from_copybook_source(cpy, opts=opts)
    return convert_bytes(
        decoder, data, source_format=source, target_format=target, **kwargs
    )


def test_pii_split_into_parts_under_a_pii_group_is_masked() -> None:
    row = {
        "CUST-ID": "1",
        "SSN-AREA": "123",
        "SSN-GROUP": "45",
        "SSN-SERIAL": "6789",
        "DOB-YYYY": "1980",
        "DOB-MM": "07",
        "DOB-DD": "15",
        "FIRST": "DOROTHY",
        "LAST": "WILLIAMS",
        **{f"CARD-PART({i})": "4111" for i in range(1, 5)},
    }
    out, report = _convert(
        SPLIT_CPY,
        (json.dumps(row) + "\n").encode(),
        ConvertFormat.JSONL,
        ConvertFormat.JSONL,
        mask_pii=True,
    )
    masked = json.loads(out.decode())
    assert masked["CUST-ID"] == "1"  # not PII
    assert masked["SSN-AREA"] != "123" and masked["SSN-SERIAL"] != "6789"
    assert masked["FIRST"] != "DOROTHY" and masked["LAST"] != "WILLIAMS"
    assert all(masked[f"CARD-PART({i})"] != "4111" for i in range(1, 5))
    # each part of the date stands for a part of one valid date
    assert (masked["DOB-YYYY"], masked["DOB-MM"], masked["DOB-DD"]) == (
        "1900",
        "1",
        "1",
    ) or (masked["DOB-YYYY"], masked["DOB-MM"], masked["DOB-DD"]) == (
        "1900",
        "01",
        "01",
    )
    assert report.masked_fields["SSN-GROUP"] == PiiCategory.SSN.value


@pytest.mark.parametrize(
    ("name", "width", "category"),
    [
        ("CARD-NBR", 16, PiiCategory.PAYMENT_CARD),
        ("CUST-CARD-NBR", 16, PiiCategory.PAYMENT_CARD),
        ("CC-NUMBER", 16, PiiCategory.PAYMENT_CARD),
        ("CUST-ADDRESS", 40, PiiCategory.ADDRESS),
        ("HOME-ADDRESS", 40, PiiCategory.ADDRESS),
        ("LAST-NM", 20, PiiCategory.PERSON_NAME),
        ("CUST-NM", 30, PiiCategory.PERSON_NAME),
        ("NAME-ON-CARD", 30, PiiCategory.PERSON_NAME),
        ("PAYEE-NAME", 30, PiiCategory.PERSON_NAME),
        ("SS-NBR", 9, PiiCategory.SSN),
        ("BIRTH-YYYYMMDD", 8, PiiCategory.DOB),
        ("CUST-TEL", 12, PiiCategory.PHONE),
        ("TELEPHONE-NBR", 12, PiiCategory.PHONE),
        ("EMAIL1", 40, PiiCategory.EMAIL),
        ("DRV-LIC-NBR", 15, PiiCategory.GOVERNMENT_ID),
        ("CUST-ZIP", 10, PiiCategory.ADDRESS),
    ],
)
def test_common_pii_names_are_classified(
    name: str, width: int, category: PiiCategory
) -> None:
    hit = classify_field(name, size=width)
    assert hit is not None and hit[0] is category


def test_flags_of_new_names_stay_unclassified() -> None:
    assert classify_field("CUST-ZIP-FLAG", size=1) is None
    assert classify_field("CARD-NBR-CNT", size=3) is None


def test_masked_card_in_a_wider_text_field_stays_left_aligned() -> None:
    cpy = "       01  C-REC.\n           05  CARD-NUM  PIC X(20).\n"
    out, _ = _convert(
        cpy,
        b'{"CARD-NUM":"4111111111111111"}\n',
        ConvertFormat.JSONL,
        ConvertFormat.JSONL,
        mask_pii=True,
    )
    masked = json.loads(out.decode())["CARD-NUM"]
    assert masked[:16].isdigit() and masked[:16] != "4111111111111111"


@pytest.mark.parametrize(
    ("tokens", "digits", "fmt"),
    [
        ({"RUN", "DATE", "MMDDYY"}, 6, "MMDDYY"),
        ({"DATE", "DDMMYYYY"}, 8, "DDMMYYYY"),
        ({"JUL", "DATE"}, 5, "YYDDD"),
        ({"TXN", "DATE", "JUL"}, 7, "YYYYDDD"),
        ({"EXP", "DATE", "MMYY"}, 4, "MMYY"),
        ({"EXP", "DATE"}, 4, "MMYY"),
        ({"BAL", "DATE"}, 8, "YYYYMMDD"),
        ({"POST", "DATE", "CYMD"}, 7, "CYYMMDD"),
    ],
)
def test_dates_follow_the_order_the_name_states(
    tokens: set[str], digits: int, fmt: str
) -> None:
    assert _date_format(tokens, digits) == fmt


def test_rendered_dates_are_valid() -> None:
    assert _render_date("MMDDYY", 2026, 1, 31) == "013126"
    assert _render_date("YYDDD", 2026, 2, 1) == "26032"
    assert _render_date("CYYMMDD", 2026, 2, 1) == "1260201"


def test_split_dates_and_times_get_valid_parts(
    capsys: pytest.CaptureFixture[str],
) -> None:
    from lucille.cli import main as lu_main

    cpy = """\
       01  D-REC.
           05  TXN-DATE.
               10  TXN-YYYY  PIC 9(4).
               10  TXN-MM    PIC 9(2).
               10  TXN-DD    PIC 9(2).
           05  OPEN-DT.
               10  OPEN-YEAR  PIC 9(4).
               10  OPEN-MONTH PIC 9(2).
               10  OPEN-DAY   PIC 9(2).
           05  TXN-TIME.
               10  TXN-HH    PIC 9(2).
               10  TXN-MIN   PIC 9(2).
               10  TXN-SS    PIC 9(2).
           05  JUL-DATE      PIC 9(5).
"""
    import tempfile
    from pathlib import Path

    with tempfile.TemporaryDirectory() as tmp:
        book = Path(tmp, "D.cpy")
        book.write_text(cpy)
        assert lu_main(["cobol", "generate", "data", str(book), "--rows", "30",
                        "--seed", "4", "--format", "csv"]) == 0  # fmt: skip
    rows = list(csv.DictReader(io.StringIO(capsys.readouterr().out)))
    assert rows
    for row in rows:
        assert 1 <= int(row["TXN-MM"]) <= 12 and 1 <= int(row["TXN-DD"]) <= 28
        assert 1970 <= int(row["OPEN-YEAR"]) <= 2030
        assert 1 <= int(row["OPEN-MONTH"]) <= 12 and 1 <= int(row["OPEN-DAY"]) <= 28
        assert int(row["TXN-HH"]) <= 23 and int(row["TXN-MIN"]) <= 59
        assert int(row["TXN-SS"]) <= 59
        assert 1 <= int(row["JUL-DATE"]) % 1000 <= 366


R_CPY = """\
       01  R-REC.
           05  R-ID    PIC 9(4).
           05  R-AMT   PIC S9(5)V99 COMP-3.
           05  R-NAME  PIC X(8).
"""


def test_high_values_stay_x_ff_across_charsets() -> None:
    record = b"\xf0\xf0\xf1\xf4" + bytes.fromhex("0000350c") + b"\xff" * 8
    out, _ = _convert(
        R_CPY,
        record,
        ConvertFormat.RECORD,
        ConvertFormat.RECORD,
        out_opts=ASCII,
    )
    assert out.endswith(b"\xff" * 8)
    csv_in = "R-ID,R-AMT,R-NAME\n1,1,ÿÿ\n".encode()
    out, _ = _convert(R_CPY, csv_in, ConvertFormat.CSV, ConvertFormat.RECORD)
    assert out[8:10] == b"\xff\xff"


OCC_CPY = """\
       01  O-REC.
           05  O-ID    PIC 9(4).
           05  O-TAB OCCURS 2.
               10  O-CODE  PIC X(2).
"""


def test_convert_reads_generate_datas_own_json_and_path_headers() -> None:
    doc = {"fields": [], "rows": [{"O-ID": "7", "O-CODE(1)": "AB", "O-CODE(2)": "CD"}]}
    out, report = _convert(
        OCC_CPY, json.dumps(doc).encode(), ConvertFormat.JSON, ConvertFormat.CSV
    )
    assert "7,AB,CD" in out.decode()
    path_csv = b"O-REC.O-ID,O-REC.O-TAB.O-CODE(1),O-REC.O-TAB.O-CODE(2)\n7,AB,CD\n"
    out, report = _convert(OCC_CPY, path_csv, ConvertFormat.CSV, ConvertFormat.CSV)
    assert "7,AB,CD" in out.decode()
    assert not report.errors


def test_csv_output_uses_lf_and_normalised_numbers() -> None:
    out, _ = _convert(
        R_CPY,
        b"R-ID,R-AMT,R-NAME\n+12, 3.5 ,AB\n",
        ConvertFormat.CSV,
        ConvertFormat.CSV,
    )
    text = out.decode()
    assert "\r\n" not in text
    assert text.splitlines()[1] == "12,3.50,AB"
