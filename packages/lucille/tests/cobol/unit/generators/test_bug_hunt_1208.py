"""Regressions for the conversion, codec and PII findings of the 2026-12-08
bug hunt (`lu cobol convert`, masking names)."""

from __future__ import annotations

from typing import Any

import pytest

from lucille.cobol import api as cobol_api
from lucille.cobol.analysis.pii import PiiCategory, classify_field
from lucille.cobol.generators.data import masking
from lucille.cobol.generators.data.convert import (
    ConversionError,
    ConvertFormat,
    convert_bytes,
)
from lucille.cobol.generators.data.decoding import RecordDecoder
from lucille.cobol.generators.data.encoding import Charset, EncodingOptions

ASCII = EncodingOptions(charset=Charset.ASCII)


def _convert(
    cpy: str, text: str, source=ConvertFormat.CSV, target=ConvertFormat.RECORD
):
    decoder = RecordDecoder.from_copybook_source(cpy, opts=ASCII)
    return convert_bytes(
        decoder, text.encode("utf-8"), source_format=source, target_format=target
    )


def _errors(report: Any) -> dict[tuple[int, str], str]:
    return {(e.record_index, e.field): e.message for e in report.errors}


EDITED = """\
       01  R.
           05  E1  PIC ZZ9.99.
           05  E2  PIC $$$9.
           05  E3  PIC 99/99/99.
           05  E4  PIC -9(3).
"""


@pytest.mark.parametrize(
    ("row", "field", "why"),
    [
        ("123456.78,1,1,1", "E1", "digit(s) before the point"),
        ("-5,1,1,1", "E1", "no sign symbol"),
        ("1.234,1,1,1", "E1", "decimal place"),
        ("1,99999,1,1", "E2", "digit(s) before the point"),
        ("1,1,abc,1", "E3", "is not a number"),
        ("1,1,1,-12345", "E4", "digit(s) before the point"),
    ],
)
def test_numeric_edited_values_that_do_not_fit_are_refused(
    row: str, field: str, why: str
) -> None:
    # 2: these were written truncated, with the sign dropped, exit 0.
    _, report = _convert(EDITED, f"E1,E2,E3,E4\n{row}\n")
    assert why in _errors(report)[(0, field)]
    assert report.records_written == 0


def test_a_fitting_edited_value_is_written() -> None:
    out, report = _convert(EDITED, "E1,E2,E3,E4\n12.5,99,123456,-7\n")
    assert report.errors == [] and out.startswith(b" 12.50")


def test_json_numbers_keep_every_digit() -> None:
    # 3: json.loads read 1234567890123456.78 as a float (...456.80).
    cpy = "       01  R.\n           05  BIG  PIC S9(16)V99 COMP-3.\n"
    out, _ = _convert(cpy, '[{"BIG": 1234567890123456.78}]', source=ConvertFormat.JSON)
    text, _ = _convert(
        cpy, '[{"BIG": 1234567890123456.78}]', ConvertFormat.JSON, ConvertFormat.CSV
    )
    assert b"1234567890123456.78" in text
    assert out == bytes.fromhex("0123456789012345678c")


def test_json_booleans_and_lists_are_refused() -> None:
    # 12: they were written as Python text (True, ['aa', 'bb']).
    cpy = "       01  R.\n           05  V  PIC X(8).\n"
    with pytest.raises(ConversionError, match="boolean"):
        _convert(cpy, '[{"V": true}]', source=ConvertFormat.JSON)
    with pytest.raises(ConversionError, match="list"):
        _convert(cpy, '[{"V": ["aa", "bb"]}]', source=ConvertFormat.JSON)


SHARED = """\
       01  R.
           05  HOME.
               10  PHONE  PIC X(4).
           05  WORK.
               10  PHONE  PIC X(4).
"""


def test_a_short_name_two_fields_share_is_refused() -> None:
    # 5: PHONE filled both HOME.PHONE and WORK.PHONE.
    out, report = _convert(SHARED, "PHONE\n1111\n")
    assert "could be any of" in _errors(report)[(0, "PHONE")]
    assert b"1111" not in out
    with pytest.raises(ConversionError, match="appears twice"):
        _convert(SHARED, "PHONE,PHONE\n1111,2222\n")


def test_a_leading_p_field_refuses_digits_past_its_last_place() -> None:
    # 6: VPP9 holds 0.00X; 0.0012 was written as 0.001.
    cpy = "       01  R.\n           05  LEADP  PIC VPP9.\n"
    _, report = _convert(cpy, "LEADP\n0.0012\n0.001\n")
    found = _errors(report)
    assert "decimal place" in found[(0, "LEADP")]
    assert (1, "LEADP") not in found


def test_national_text_outside_the_code_page_is_refused() -> None:
    # 9: Ab€ into PIC N(3) was written Ab? silently.
    cpy = "       01  R.\n           05  NAT  PIC N(3).\n"
    decoder = RecordDecoder.from_copybook_source(
        cpy, opts=EncodingOptions(charset=Charset.EBCDIC)
    )
    _, report = convert_bytes(
        decoder,
        "NAT\nAb€\n".encode(),
        source_format=ConvertFormat.CSV,
        target_format=ConvertFormat.RECORD,
    )
    assert "no byte for" in _errors(report)[(0, "NAT")]


def test_a_partial_record_is_reported() -> None:
    # 10: 1.5 records gave one row and no message.
    cpy = "       01  R.\n           05  A  PIC X(4).\n"
    _, report = _convert(cpy, "AAAABB", ConvertFormat.RECORD, ConvertFormat.CSV)
    assert report.trailing_bytes == 2
    assert any("2 byte(s) after the last whole record" in c for c in report.caveats)


@pytest.mark.parametrize(
    ("name", "category"),
    [
        ("DRIVERS-LICENSE", PiiCategory.GOVERNMENT_ID),
        ("DL-NUM", PiiCategory.GOVERNMENT_ID),
        ("MOTHERS-MAIDEN-NAME", PiiCategory.PERSON_NAME),
        ("CC-NUM", PiiCategory.PAYMENT_CARD),
        ("FNAME", PiiCategory.PERSON_NAME),
        ("LNAME", PiiCategory.PERSON_NAME),
        ("CUSTNAME", PiiCategory.PERSON_NAME),
        ("CUSTSSN", PiiCategory.SSN),
        ("EMPSSN", PiiCategory.SSN),
        ("CARD-EXP-DATE", PiiCategory.DOB),
        ("CUST-FICO-CREDIT-SCORE", PiiCategory.SALARY),
    ],
)
def test_pii_names_the_classifier_missed(name: str, category: PiiCategory) -> None:
    # 11
    size = 3 if "SCORE" in name else 20
    hit = classify_field(name, picture=f"X({size})", size=size)
    assert hit is not None and hit[0] is category


def test_the_same_seed_masks_card_numbers_the_same_way(monkeypatch: Any) -> None:
    # 4 and 7: the stand-in key comes from the seed, and leading zeros do
    # not change a card number's stand-in.
    monkeypatch.delenv("LUCILLE_MASK_KEY", raising=False)
    monkeypatch.setattr(masking, "_MASK_KEY", b"x")
    cobol_api.set_mask_key(b"seed-1")
    first = masking._pseudonym("0004111222233334444", 16)
    assert masking._pseudonym("4111222233334444", 16) == first
    cobol_api.set_mask_key(b"seed-1")
    assert masking._pseudonym("0004111222233334444", 16) == first
    cobol_api.set_mask_key(b"seed-2")
    assert masking._pseudonym("0004111222233334444", 16) != first


# -- review of PR 138 ---------------------------------------------------------


def test_the_columns_own_spelling_wins_over_another_case() -> None:
    cpy = "       01  R.\n           05  V  PIC X(1).\n"
    for text in ('[{"V": "A", "v": "B"}]', '[{"v": "B", "V": "A"}]'):
        out, _ = _convert(cpy, text, source=ConvertFormat.JSON)
        assert out == b"A"


def test_decimal_places_past_28_digits_are_counted_not_rounded() -> None:
    cpy = "       01  R.\n           05  LEADP  PIC VPP9.\n"
    _, report = _convert(
        cpy, '[{"LEADP": 0.00999999999999999999999999999999}]', ConvertFormat.JSON
    )
    assert "decimal place" in _errors(report)[(0, "LEADP")]


def test_an_external_floating_point_picture_takes_a_large_value() -> None:
    cpy = "       01  R.\n           05  FL  PIC -9.9(5)E-99.\n"
    out, report = _convert(cpy, "FL\n123000\n")
    assert report.errors == [] and out.strip() == b"1.23000E 05"


def test_a_nan_odo_counter_is_a_field_error() -> None:
    cpy = (
        "       01  R.\n           05  N   PIC 9.\n"
        "           05  T   OCCURS 1 TO 3 DEPENDING ON N PIC X.\n"
    )
    _, report = _convert(cpy, "N,T(1)\nNaN,A\n", target=ConvertFormat.CSV)
    assert "outside OCCURS 1 TO 3" in _errors(report)[(0, "N")]


def test_an_external_float_rejects_digits_the_mantissa_cannot_hold() -> None:
    # review of PR 138: 1.234567 was written as 1.23456E 00, a digit lost.
    cpy = "       01  R.\n           05  FL  PIC -9.9(5)E-99.\n"
    _, report = _convert(cpy, "FL\n1.234567\n")
    assert "significant digit" in _errors(report)[(0, "FL")]


def test_an_external_float_counts_mantissa_digits_past_28_unrounded() -> None:
    # review of PR 138: normalize() rounded 1.00000000000000000000000000001
    # to 1 under the 28-digit context, so it passed and lost its last digit.
    cpy = "       01  R.\n           05  FL  PIC -9.9(5)E-99.\n"
    _, report = _convert(cpy, "FL\n1.00000000000000000000000000001\n")
    assert "significant digit" in _errors(report)[(0, "FL")]
    _, report = _convert(cpy, "FL\n0.00012300000000000000000000000000\n")
    assert report.errors == []


COMMA_PROGRAM = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. CP.
       ENVIRONMENT DIVISION.
       CONFIGURATION SECTION.
       SPECIAL-NAMES.
           DECIMAL-POINT IS COMMA.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  R.
           05  FL  PIC -9,9(5)E-99.
       PROCEDURE DIVISION.
           GOBACK.
"""


def test_an_external_float_with_a_decimal_comma_takes_a_large_value() -> None:
    # review of PR 138: the comma spelling was no float picture, so 123000
    # failed the fixed-point check.
    _, report = _convert(COMMA_PROGRAM, "FL\n123000\n")
    assert report.errors == []
