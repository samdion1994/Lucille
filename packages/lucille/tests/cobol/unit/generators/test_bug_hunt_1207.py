"""Regressions for the test data and conversion findings of the 2026-12-07
bug hunt (`lu cobol convert`, masking, the generated Python codec)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from lucille.cli import main as lu_main
from lucille.cobol.analysis.pii import PiiCategory, classify_field
from lucille.cobol.generators.data.convert import ConvertFormat, convert_bytes
from lucille.cobol.generators.data.decoding import RecordDecoder
from lucille.cobol.generators.data.encoding import Charset, EncodingOptions
from lucille.cobol.generators.data.schema import (
    SchemaFormat,
    generate_schema_from_source,
)

T4_CPY = """\
       01  T4-REC.
           05  K   PIC X(2).
           05  P   PIC S9(3)V99 COMP-3.
           05  U   PIC 9(3).
           05  Z   PIC S9(3)V9.
           05  B   PIC S9(4) COMP.
           05  T   PIC X(4).
"""
T8_CPY = """\
       01  T8-REC.
           05  S1  PIC 9(3)PP.
           05  S2  PIC SVPP9(3) COMP-3.
           05  S3  PIC 9(3)PP COMP-3.
"""
T11_CPY = """\
       01  T11-REC.
           05  K     PIC X(2).
           05  CNT   PIC S9(4) COMP.
           05  TAB   OCCURS 0 TO 4 DEPENDING ON CNT.
               10  TV  PIC S9(3) COMP-3.
               10  TX  PIC X(1).
"""
EBCDIC = EncodingOptions(charset=Charset.EBCDIC)


def _convert(cpy: str, jsonl: str, target=ConvertFormat.RECORD, **kwargs: Any):
    decoder = RecordDecoder.from_copybook_source(cpy, opts=EBCDIC)
    return convert_bytes(
        decoder,
        jsonl.encode("utf-8"),
        source_format=ConvertFormat.JSONL,
        target_format=target,
        **kwargs,
    )


def _errors(report) -> dict[tuple[int, str], str]:
    return {(e.record_index, e.field): e.message for e in report.errors}


def test_text_too_long_is_refused_not_truncated():
    # T2: "toolong" in X(4) was written as "tool", key "11x" in X(2) as "11".
    _, report = _convert(
        T4_CPY,
        '{"K":"10","T":"toolong"}\n{"K":"11x","T":"ok"}\n{"K":"12","T":"ok  "}\n',
    )
    found = _errors(report)
    assert "7 characters long and the field holds 4" in found[(0, "T")]
    assert "3 characters long and the field holds 2" in found[(1, "K")]
    assert report.records_written == 1  # trailing blanks still fit


def test_a_character_outside_the_code_page_is_refused():
    # T4: "€ab" became "?ab" with no error.
    _, report = _convert(T4_CPY, '{"K":"01","T":"€ab"}\n')
    assert "has no byte for" in _errors(report)[(0, "T")]


def test_an_unknown_column_is_an_error():
    # T5: a misspelt column was ignored and its field written blank.
    _, report = _convert(T4_CPY, '{"K":"01","TT":"abcd"}\n')
    assert "names no field" in _errors(report)[(0, "TT")]
    _, fine = _convert(T4_CPY, '{"k":"01","t":"abcd"}\n')
    assert fine.ok, fine.errors


def test_p_scaled_values_that_do_not_fit_are_refused():
    # T6: 12345 in 9(3)PP became 12300, 0.5 in SVPP9(3) became 0.
    _, report = _convert(
        T8_CPY,
        '{"S1":"12345","S2":"0.5","S3":"99999999"}\n'
        '{"S1":"12300","S2":"0.00123","S3":"12300"}\n',
    )
    found = _errors(report)
    assert "multiple of 100" in found[(0, "S1")]
    assert "always zero" in found[(0, "S2")]
    assert (0, "S3") in found
    assert not any(index == 1 for index, _ in found)
    assert report.records_written == 1


def test_an_odo_counter_above_its_maximum_is_refused():
    # T7: CNT=7 for OCCURS 0 TO 4 was written.
    _, report = _convert(T11_CPY, '{"K":"04","CNT":"7"}\n{"K":"02","CNT":"0"}\n')
    assert "outside OCCURS 0 TO 4" in _errors(report)[(0, "CNT")]
    assert report.records_written == 1


def test_digits_of_other_scripts_are_not_numbers():
    # T11d: Arabic-Indic digits were read as 123.
    _, report = _convert(T4_CPY, '{"K":"01","U":"١٢٣"}\n')
    assert "not a number" in _errors(report)[(0, "U")]


def test_record_to_text_warns_about_bytes_it_cannot_give_back():
    # T8: FILLER bytes and LOW-VALUES were lost on a round trip, silently.
    cpy = """\
       01  F-REC.
           05  A       PIC X(2).
           05  FILLER  PIC X(2).
"""
    decoder = RecordDecoder.from_copybook_source(cpy, opts=EBCDIC)
    raw = b"\xc1\x00\xf0\xf0"
    _, report = convert_bytes(
        decoder,
        raw,
        source_format=ConvertFormat.RECORD,
        target_format=ConvertFormat.JSONL,
    )
    text = "\n".join(report.caveats)
    assert "FILLER value(s) are not spaces" in text
    assert "LOW-VALUES" in text


def test_convert_without_strict_exits_1_when_it_leaves_records_out(tmp_path: Path):
    # T11a: four of nine records left out, exit 0.
    cpy = tmp_path / "t4.cpy"
    cpy.write_text(T4_CPY)
    src = tmp_path / "in.jsonl"
    src.write_text('{"K":"01"}\n{"K":"toolong"}\n')
    out = tmp_path / "out.bin"
    args = ["cobol", "convert", str(src), "-c", str(cpy), "--to", "record"]
    assert lu_main([*args, "--charset", "ebcdic", "--output", str(out)]) == 1
    assert out.stat().st_size > 0


def test_unsigned_zoned_sign_zone_message_names_the_missing_sign():
    # T11c: the error said "outside the sign position".
    cpy = """\
       01  U-REC.
           05  U  PIC 9(3).
"""
    decoder = RecordDecoder.from_copybook_source(cpy, opts=EBCDIC)
    result = decoder.decode_bytes(b"\xf1\xf2\xc3", opts=EBCDIC)
    error = result.records[0].fields[0].error or ""
    assert "the field is unsigned" in error


@pytest.mark.parametrize(
    ("name", "category"),
    [
        ("CUST-GOVT-ISSUED-ID", PiiCategory.GOVERNMENT_ID),
        ("CUST-EFT-ACCOUNT-ID", PiiCategory.BANK_ACCOUNT),
        ("CARD-CVV-CD", PiiCategory.PAYMENT_CARD),
        ("CARD-EMBOSSED-NAME", PiiCategory.PERSON_NAME),
    ],
)
def test_mask_classifies_the_carddemo_pii_it_missed(name, category):
    # T3: these were left in clear by --mask.
    picture = "9(3)" if "CVV" in name else "X(20)"
    hit = classify_field(name, picture=picture)
    assert hit is not None and hit[0] is category


def test_masked_card_numbers_stay_unique_and_consistent():
    # T3: every card number masked to "************0000": 50 equal keys.
    cpy = """\
       01  C-REC.
           05  CARD-NUM  PIC X(16).
"""
    rows = (
        '{"CARD-NUM":"4111111111111111"}\n'
        '{"CARD-NUM":"4222222222222222"}\n'
        '{"CARD-NUM":"4111111111111111"}\n'
    )
    out, _ = _convert(cpy, rows, target=ConvertFormat.JSONL, mask_pii=True)
    masked = out.decode().splitlines()
    assert masked[0] == masked[2] != masked[1]
    assert "4111111111111111" not in out.decode()


def test_generated_python_codec_refuses_text_too_long():
    # T2: the generated codec's _encode_text truncated the same way.
    py_code = generate_schema_from_source(T4_CPY, fmt=SchemaFormat.PYTHON)
    ns: dict[str, Any] = {}
    exec(compile(py_code, "<t4>", "exec"), ns)  # noqa: S102
    with pytest.raises(ValueError, match="longer than"):
        ns["_encode_text"]("toolong", 4)
    assert ns["_encode_text"]("ok  ", 2) == "ok".encode(ns["CHARSET"])


# -- CodeRabbit review on PR 133 ---------------------------------------------


def test_a_long_value_in_a_p_scaled_field_is_checked_not_raised():
    cpy = """\
       01  W-REC.
           05  W1  PIC 9(29)PP.
           05  W2  PIC 9(3)PP.
"""
    out, report = _convert(
        cpy,
        '{"W1":"1234567890123456789012345678900","W2":"12300"}\n'
        '{"W1":"1234567890123456789012345678901","W2":"12345"}\n',
    )
    found = _errors(report)
    assert (0, "W1") not in found and (0, "W2") not in found
    assert "multiple of 100" in found[(1, "W1")]
    assert "multiple of 100" in found[(1, "W2")]
    assert report.records_written == 1


def test_justified_right_text_drops_its_left_padding():
    cpy = """\
       01  J-REC.
           05  JR  PIC X(3) JUSTIFIED RIGHT.
"""
    _, report = _convert(cpy, '{"JR":"   ABC"}\n')
    assert report.ok, report.errors
    _, long = _convert(cpy, '{"JR":"ABCD"}\n')
    assert "is 4 characters long" in _errors(long)[(0, "JR")]


def test_a_masked_card_number_keeps_its_trailing_p_zero():
    cpy = """\
       01  C-REC.
           05  CARD-NUM  PIC 9(12)P.
"""
    out, report = _convert(
        cpy, '{"CARD-NUM":"4111111111110"}\n', target=ConvertFormat.JSONL, mask_pii=True
    )
    assert report.ok, report.errors
    masked = out.decode()
    assert "4111111111110" not in masked
    assert '0"' in masked  # the P position stays zero, so the record fits


# -- CodeRabbit review round 2 on PR 133 -------------------------------------


def test_an_unencodable_character_after_padding_is_the_one_named():
    cpy = """\
       01  J-REC.
           05  JR  PIC X(3) JUSTIFIED RIGHT.
"""
    _, report = _convert(cpy, '{"JR":"  \\u20acA"}\n')
    assert "holds '\u20ac'" in _errors(report)[(0, "JR")]


def test_a_masked_text_card_number_has_sixteen_digits():
    # eight digits collide by the ten thousand cards
    cpy = """\
       01  C-REC.
           05  CARD-NUM  PIC X(20).
"""
    out, _ = _convert(
        cpy,
        '{"CARD-NUM":"4111111111111111"}\n',
        target=ConvertFormat.JSONL,
        mask_pii=True,
    )
    masked = json.loads(out.decode())["CARD-NUM"]
    # left-aligned where the card stood (bug hunt 1214 #9), not behind ****
    assert masked.rstrip().isdigit() and len(masked.rstrip()) == 16
