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


# ---- CodeRabbit review of PR 192 ----

TINY_CPY = """\
       01  T-REC.
           05  T-RATE  PIC 9V9(8).
           05  T-NAME  PIC X(4).
"""


def test_csv_to_csv_writes_small_numbers_in_fixed_point() -> None:
    out, report = _convert(
        TINY_CPY,
        b"T-RATE,T-NAME\n0.00000001,AB\n0,CD\n",
        ConvertFormat.CSV,
        ConvertFormat.CSV,
    )
    assert not report.errors
    assert out.decode().splitlines()[1:] == ["0.00000001,AB", "0.00000000,CD"]


def test_bytes_keep_their_value_within_one_charset() -> None:
    name = b"\xdf" + b"\x40" * 7  # an EBCDIC 'ÿ', no HIGH-VALUES
    record = b"\xf0\xf0\xf1\xf4" + bytes.fromhex("0000350c") + name
    out, _ = _convert(
        R_CPY, record, ConvertFormat.RECORD, ConvertFormat.RECORD, out_opts=EBCDIC
    )
    assert out[8:16] == name
    ascii_record = b"0014" + bytes.fromhex("0000350c") + b"\x9f" + b" " * 7
    out, _ = _convert(
        R_CPY,
        ascii_record,
        ConvertFormat.RECORD,
        ConvertFormat.RECORD,
        ASCII,
        in_opts=ASCII,
        out_opts=ASCII,
    )
    assert out[8:9] == b"\x9f"


def _part(name: str, digits: int, group: str) -> Any:
    from lucille.cobol.layout.fields import FieldCategory, FieldSpec

    return FieldSpec(
        name=name,
        path=("REC", group, name),
        column=name,
        level=10,
        picture=None,
        usage="DISPLAY",
        category=FieldCategory.NUMERIC,
        size=digits,
        integer_digits=digits,
        decimal_digits=0,
        is_signed=False,
        is_filler=False,
    )


def test_split_ssn_parts_keep_distinct_ssns_distinct() -> None:
    from lucille.cobol.generators.data.masking import mask_value

    parts = [_part("SSN-AREA", 3, "CUST-SSN"), _part("SSN-GROUP", 2, "CUST-SSN")]
    parts.append(_part("SSN-SERIAL", 4, "CUST-SSN"))

    def masked(values: tuple[str, ...]) -> tuple[str, ...]:
        return tuple(
            mask_value(spec, value, PiiCategory.SSN)
            for spec, value in zip(parts, values, strict=True)
        )

    one, two = masked(("123", "45", "6789")), masked(("987", "65", "4321"))
    assert one != two
    assert one == masked(("123", "45", "6789"))
    assert one != ("123", "45", "6789")


def test_a_whole_date_under_an_expiry_group_gets_the_expiry_stand_in() -> None:
    from lucille.cobol.generators.data.masking import mask_value

    value = _part("VALUE", 6, "CARD-EXPIRY")
    assert mask_value(value, "202712", PiiCategory.DOB) == "209912"


def test_split_parts_take_the_nearest_date_or_time_group(
    capsys: pytest.CaptureFixture[str],
) -> None:
    import tempfile
    from pathlib import Path

    from lucille.cli import main as lu_main

    cpy = """\
       01  R.
           05  CUST-DOB.
               10  DOB-YYYY    PIC 9(4).
               10  DOB-MM      PIC 9(2).
               10  DOB-DD      PIC 9(2).
           05  EVENT-TIMESTAMP.
               10  EVENT-DATE.
                   15  EVENT-MM  PIC 9(2).
"""
    with tempfile.TemporaryDirectory() as tmp:
        book = Path(tmp, "R.cpy")
        book.write_text(cpy)
        assert lu_main(["cobol", "generate", "data", str(book), "--rows", "40",
                        "--seed", "7", "--format", "csv"]) == 0  # fmt: skip
    rows = list(csv.DictReader(io.StringIO(capsys.readouterr().out)))
    assert rows
    for row in rows:
        assert 1970 <= int(row["DOB-YYYY"]) <= 2030
        assert 1 <= int(row["DOB-MM"]) <= 12
        assert 1 <= int(row["DOB-DD"]) <= 28
        assert 1 <= int(row["EVENT-MM"]) <= 12


def test_one_digit_parts_mask_one_to_one() -> None:
    # CodeRabbit on PR 192: a PIC 9 part used a truncated hash (2 and 9 met)
    from lucille.cobol.generators.data.masking import _permute

    assert sorted(_permute(d) for d in "0123456789") == list("0123456789")
    assert all(_permute(d) != d for d in "0123456789")


def test_a_redefines_view_of_a_split_ssn_keeps_distinct_ssns_distinct() -> None:
    # CodeRabbit on PR 192: the category came from the other view's bytes,
    # the part's own ancestors name no SSN
    from lucille.cobol.generators.data.masking import mask_value

    parts = [_part("PART-A", 3, "WS-KEY"), _part("PART-B", 2, "WS-KEY")]
    parts.append(_part("PART-C", 4, "WS-KEY"))

    def masked(values: tuple[str, ...]) -> tuple[str, ...]:
        return tuple(
            mask_value(spec, value, PiiCategory.SSN)
            for spec, value in zip(parts, values, strict=True)
        )

    # only the first part differs: zeros for both would meet (a keyed
    # permutation may give 000 for one of them, which is fine)
    one, two = masked(("123", "45", "6789")), masked(("987", "45", "6789"))
    assert one[0] != two[0]


def test_an_ssn_named_part_in_a_redefines_view_keeps_distinct_ssns_distinct() -> None:
    # CodeRabbit on PR 192: SSN-AREA under WS-KEY names an SSN of its own,
    # its group does not; the other view splits CUST-SSN into parts
    from lucille.cobol.generators.data.masking import classify_view_fields

    source = """\
       01  CUST-REC.
           05  CUST-SSN.
               10  CUST-SSN-1      PIC 9(3).
               10  CUST-SSN-2      PIC 9(2).
               10  CUST-SSN-3      PIC 9(4).
           05  WS-KEY REDEFINES CUST-SSN.
               10  SSN-AREA        PIC 9(3).
               10  KEY-REST        PIC 9(6).
    """
    dec = RecordDecoder.from_copybook_source(
        source, opts=EncodingOptions(charset=Charset.ASCII)
    )
    view = dec.resolve_view("WS-KEY")
    names = [pf.spec.name for pf in view.fields]
    classified = classify_view_fields(view, dec.views)
    assert names.index("SSN-AREA") in getattr(classified, "parts", ())

    def masked(raw: bytes) -> dict[str, Any]:
        out, report = convert_bytes(
            dec,
            raw,
            source_format=ConvertFormat.RECORD,
            target_format=ConvertFormat.JSON,
            view="WS-KEY",
            mask_pii=True,
        )
        assert report.ok
        rows = json.loads(out)
        return dict(rows[0] if isinstance(rows, list) else rows)

    one, two = masked(b"123456789"), masked(b"987456789")
    assert one["SSN-AREA"] != two["SSN-AREA"]


def test_a_text_ssn_part_over_a_number_keeps_distinct_ssns_distinct() -> None:
    # CodeRabbit on PR 192: an X(3) part another view reads as a number took
    # the digit mask, a truncated hash where two areas could meet
    from lucille.cobol.generators.data.masking import (
        classify_view_fields,
        digits_only_fields,
        mask_record_dicts,
    )

    source = """\
       01  CUST-REC.
           05  CUST-SSN.
               10  CUST-SSN-1      PIC 9(3).
               10  CUST-SSN-2      PIC 9(6).
           05  WS-KEY REDEFINES CUST-SSN.
               10  SSN-AREA        PIC X(3).
               10  KEY-REST        PIC X(6).
    """
    dec = RecordDecoder.from_copybook_source(
        source, opts=EncodingOptions(charset=Charset.ASCII)
    )
    view = dec.resolve_view("WS-KEY")
    specs = [pf.spec for pf in view.fields]
    classified = classify_view_fields(view, dec.views)
    digits = digits_only_fields(view, dec.views)
    area = [s.name for s in specs].index("SSN-AREA")
    assert area in digits and area in getattr(classified, "parts", ())
    rows = [{"SSN-AREA": f"{n:03d}", "KEY-REST": "456789"} for n in range(1000)]
    masked, _ = mask_record_dicts(
        specs, rows, classified=classified, digits_only=digits
    )
    areas = [row["SSN-AREA"] for row in masked]
    assert len(set(areas)) == 1000 and all(a.isdigit() for a in areas)
