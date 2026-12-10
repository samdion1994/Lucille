"""Tests for bidirectional `lu cobol convert`, `--mask`, and `decode --redact`."""

from __future__ import annotations

import json
import re
from pathlib import Path

from lucille.cli import main as lu_main
from lucille.cobol.generators.data.convert import (
    ConvertFormat,
    convert_bytes,
    infer_format,
)
from lucille.cobol.generators.data.decoding import RecordDecoder
from lucille.cobol.generators.data.encoding import Charset, EncodingOptions

PII_CPY = """\
       01  CUST-REC.
           05  CUST-ID             PIC 9(6).
           05  CUST-NAME           PIC X(16).
           05  CUST-SSN            PIC X(11).
           05  CUST-EMAIL          PIC X(24).
           05  CUST-DOB            PIC 9(8).
           05  CUST-BALANCE        PIC S9(7)V99 COMP-3.
"""


def test_infer_format_from_extensions() -> None:
    assert infer_format("a.csv") is ConvertFormat.CSV
    assert infer_format("a.json") is ConvertFormat.JSON
    assert infer_format("a.jsonl") is ConvertFormat.JSONL
    assert infer_format("a.dat") is ConvertFormat.RECORD
    assert infer_format("a.unknown") is None


def test_bidirectional_convert_csv_to_ebcdic_to_jsonl_with_mask(tmp_path: Path) -> None:
    cpy = tmp_path / "CUST.cpy"
    cpy.write_text(PII_CPY, encoding="utf-8")
    csv_in = tmp_path / "in.csv"
    csv_in.write_text(
        "CUST-ID,CUST-NAME,CUST-SSN,CUST-EMAIL,CUST-DOB,CUST-BALANCE\n"
        "000042,ALICE SMITH,123-45-6789,alice@example.com,19850704,1250.75\n"
        "000043,BOB JONES,987-65-4321,bob@example.com,19901231,-50.25\n",
        encoding="utf-8",
    )
    ebcdic_out = tmp_path / "out.dat"
    report_out = tmp_path / "report.json"

    rc = lu_main(
        [
            "cobol",
            "convert",
            str(csv_in),
            "--copybook",
            str(cpy),
            "--charset",
            "ebcdic",
            "-o",
            str(ebcdic_out),
            "--report",
            str(report_out),
            "--strict",
        ]
    )
    assert rc == 0
    rep = json.loads(report_out.read_text(encoding="utf-8"))
    assert rep["records_read"] == 2
    assert rep["records_written"] == 2
    assert rep["error_count"] == 0

    # Round-trip back from EBCDIC binary to masked JSONL
    jsonl_out = tmp_path / "masked.jsonl"
    rc2 = lu_main(
        [
            "cobol",
            "convert",
            str(ebcdic_out),
            "--copybook",
            str(cpy),
            "--charset",
            "ebcdic",
            "--mask",
            "-o",
            str(jsonl_out),
        ]
    )
    assert rc2 == 0
    rows = [json.loads(ln) for ln in jsonl_out.read_text(encoding="utf-8").splitlines()]
    assert len(rows) == 2
    assert rows[0]["CUST-ID"] == "42"
    assert rows[0]["CUST-BALANCE"] == "1250.75"
    # an SSN keeps its shape and a stand-in of its own (bug hunt 2026-12-09)
    assert re.fullmatch(r"\d{3}-\d{2}-\d{4}", rows[0]["CUST-SSN"])
    assert rows[0]["CUST-NAME"] == "REDACTED"
    assert rows[0]["CUST-DOB"] == "19000101"
    assert "alice@" not in rows[0]["CUST-EMAIL"]
    assert rows[1]["CUST-BALANCE"] == "-50.25"


def test_convert_record_to_json_and_back() -> None:
    decoder = RecordDecoder.from_copybook_source(
        PII_CPY, opts=EncodingOptions(charset=Charset.ASCII)
    )
    src_json = json.dumps(
        [
            {
                "CUST-ID": "100",
                "CUST-NAME": "CAROL",
                "CUST-SSN": "111-22-3333",
                "CUST-EMAIL": "carol@test.org",
                "CUST-DOB": "19770101",
                "CUST-BALANCE": "99.95",
            }
        ]
    ).encode("utf-8")
    rec_bytes, rep1 = convert_bytes(
        decoder,
        src_json,
        source_format=ConvertFormat.JSON,
        target_format=ConvertFormat.RECORD,
        mask_pii=True,
    )
    assert rep1.ok
    assert "CUST-SSN" in rep1.masked_fields

    json_bytes, rep2 = convert_bytes(
        decoder,
        rec_bytes,
        source_format=ConvertFormat.RECORD,
        target_format=ConvertFormat.JSON,
    )
    assert rep2.ok
    parsed = json.loads(json_bytes.decode("utf-8"))
    assert re.fullmatch(r"\d{3}-\d{2}-\d{4}", parsed[0]["CUST-SSN"])
    assert parsed[0]["CUST-BALANCE"] == "99.95"


def test_gen_data_mask_and_decode_redact_cli(tmp_path: Path) -> None:
    cpy = tmp_path / "CUST.cpy"
    cpy.write_text(PII_CPY, encoding="utf-8")
    masked_csv = tmp_path / "masked.csv"
    rc = lu_main(
        [
            "cobol",
            "generate",
            "data",
            str(cpy),
            "--rows",
            "2",
            "--seed",
            "5",
            "--mask",
            "-o",
            str(masked_csv),
        ]
    )
    assert rc == 0
    text = masked_csv.read_text(encoding="utf-8")
    assert re.search(r"\b(\d{3}-\d{2}-\d{4}|\d{9})\b", text)
    assert "REDACTED" in text

    rec_bin = tmp_path / "raw.bin"
    rc2 = lu_main(
        [
            "cobol",
            "generate",
            "data",
            str(cpy),
            "--rows",
            "1",
            "--seed",
            "5",
            "--format",
            "record",
            "-o",
            str(rec_bin),
        ]
    )
    assert rc2 == 0
    redacted_json = tmp_path / "redacted.json"
    rc3 = lu_main(
        [
            "cobol",
            "generate",
            "decode",
            str(rec_bin),
            "--copybook",
            str(cpy),
            "--format",
            "json",
            "--redact",
            "-o",
            str(redacted_json),
        ]
    )
    assert rc3 == 0
    decoded = json.loads(redacted_json.read_text(encoding="utf-8"))
    by_field = {f["name"]: f for f in decoded["records"][0]["fields"]}
    assert re.fullmatch(r"\d{3}-\d{2}-\d{4}|\d{9}", by_field["CUST-SSN"]["value"])
    assert by_field["CUST-SSN"]["hex"] == " ".join(["00"] * 11)


def test_convert_jsonl_csv_errors_and_strict_cli(tmp_path: Path) -> None:
    import pytest

    from lucille.cobol.generators.data.convert import ConversionError, infer_format
    from lucille.cobol.generators.data.encoding import RecordFormat

    assert infer_format("data.csv") is ConvertFormat.CSV
    assert infer_format("data.jsonl") is ConvertFormat.JSONL
    assert infer_format("data.dat") is ConvertFormat.RECORD
    assert infer_format("data.unknown") is None

    decoder = RecordDecoder.from_copybook_source(
        PII_CPY, opts=EncodingOptions(charset=Charset.ASCII)
    )
    jsonl_in = (
        b'\n{"CUST-ID":"1","CUST-NAME":"ALICE","CUST-SSN":"123-45-6789",'
        b'"CUST-EMAIL":"a@b.co","CUST-DOB":"19900101","CUST-BALANCE":"12.34"}\n'
        b'{"cust-id":"2","CUST-NAME":"BOB"}\n'
    )
    rec_bytes, rep_enc = convert_bytes(
        decoder,
        jsonl_in,
        source_format=ConvertFormat.JSONL,
        target_format=ConvertFormat.RECORD,
        out_opts=EncodingOptions(
            charset=Charset.EBCDIC,
            record_format=RecordFormat.FIXED,
            record_separator=b"\n",
        ),
    )
    assert rep_enc.ok and rep_enc.records_written == 2
    assert rep_enc.to_dict()["error_count"] == 0

    csv_out, rep_csv = convert_bytes(
        decoder,
        rec_bytes,
        source_format=ConvertFormat.RECORD,
        target_format=ConvertFormat.CSV,
        in_opts=EncodingOptions(
            charset=Charset.EBCDIC,
            record_format=RecordFormat.FIXED,
            record_separator=b"\n",
        ),
    )
    assert rep_csv.ok and b"CUST-ID" in csv_out

    # Wrapped JSON {"records": [...]} and empty CSV
    wrapped = json.dumps(
        {"records": [{"CUST-ID": "9", "CUST-BALANCE": "1.00"}]}
    ).encode("utf-8")
    out_j, rep_j = convert_bytes(
        decoder,
        wrapped,
        source_format=ConvertFormat.JSON,
        target_format=ConvertFormat.JSON,
    )
    assert rep_j.ok and json.loads(out_j.decode("utf-8"))[0]["CUST-ID"] == "9"

    empty_out, empty_rep = convert_bytes(
        decoder, b"", source_format=ConvertFormat.CSV, target_format=ConvertFormat.JSONL
    )
    assert empty_out == b"" and empty_rep.records_read == 0

    # Invalid JSON / JSONL shapes raise ConversionError
    with pytest.raises(ConversionError):
        convert_bytes(
            decoder,
            b"{bad",
            source_format=ConvertFormat.JSON,
            target_format=ConvertFormat.CSV,
        )
    with pytest.raises(ConversionError):
        convert_bytes(
            decoder,
            b"123",
            source_format=ConvertFormat.JSON,
            target_format=ConvertFormat.CSV,
        )
    with pytest.raises(ConversionError):
        convert_bytes(
            decoder,
            b"[1]",
            source_format=ConvertFormat.JSON,
            target_format=ConvertFormat.CSV,
        )
    with pytest.raises(ConversionError):
        convert_bytes(
            decoder,
            b"{bad\n",
            source_format=ConvertFormat.JSONL,
            target_format=ConvertFormat.CSV,
        )
    with pytest.raises(ConversionError):
        convert_bytes(
            decoder,
            b"42\n",
            source_format=ConvertFormat.JSONL,
            target_format=ConvertFormat.CSV,
        )

    # Encode error & decode error are captured in ConversionReport.errors
    bad_json = json.dumps([{"CUST-ID": "1", "CUST-BALANCE": "9" * 1005}]).encode(
        "utf-8"
    )
    _, err_rep = convert_bytes(
        decoder,
        bad_json,
        source_format=ConvertFormat.JSON,
        target_format=ConvertFormat.RECORD,
    )
    assert not err_rep.ok and len(err_rep.errors) == 1
    assert err_rep.to_dict()["errors"][0]["field"] == "CUST-BALANCE"

    # Corrupted packed bytes produce decode FieldConversionError + trailing bytes
    _, dec_err = convert_bytes(
        decoder,
        b"X" * 73,
        source_format=ConvertFormat.RECORD,
        target_format=ConvertFormat.JSON,
    )
    assert not dec_err.ok and dec_err.trailing_bytes == 3 and dec_err.errors

    # CLI --strict exits 1 on error and writes --report
    cpy = tmp_path / "CUST.cpy"
    cpy.write_text(PII_CPY, encoding="utf-8")
    bad_dat = tmp_path / "bad.dat"
    bad_dat.write_bytes(b"X" * 73)
    rep_file = tmp_path / "report.json"
    out_file = tmp_path / "out.json"
    rc = lu_main(
        [
            "cobol",
            "convert",
            str(bad_dat),
            "--copybook",
            str(cpy),
            "--to",
            "json",
            "--strict",
            "--report",
            str(rep_file),
            "-o",
            str(out_file),
        ]
    )
    assert rc == 1
    assert not out_file.exists()
    rep_data = json.loads(rep_file.read_text(encoding="utf-8"))
    assert rep_data["trailing_bytes"] == 3
    assert rep_data["records_written"] == 0

    # Same --output and --report path is refused before touching the file.
    rc_same = lu_main(
        [
            "cobol",
            "convert",
            str(bad_dat),
            "--copybook",
            str(cpy),
            "--to",
            "json",
            "--report",
            str(out_file),
            "-o",
            str(out_file),
        ]
    )
    assert rc_same != 0
    assert not out_file.exists()


def test_masking_all_categories_and_storage_shapes() -> None:
    from lucille.cobol.analysis.pii import PiiCategory
    from lucille.cobol.generators.data.masking import (
        mask_record_dicts,
        mask_rows,
        mask_value,
        redact_decode_result,
    )
    from lucille.cobol.layout.fields import FieldCategory, FieldSpec

    def _spec(
        name: str,
        cat: FieldCategory,
        size: int,
        *,
        int_digits: int = 0,
        dec_digits: int = 0,
        is_filler: bool = False,
    ) -> FieldSpec:
        return FieldSpec(
            name=name,
            path=("REC", name),
            column=name,
            level=5,
            picture=None,
            usage="DISPLAY",
            category=cat,
            size=size,
            integer_digits=int_digits,
            decimal_digits=dec_digits,
            is_signed=False,
            is_filler=is_filler,
        )

    # A card number gets a stand-in of its own: masked keys stay unique and
    # the same number masks the same way (bug hunt 2026-12-07).
    card = _spec("WS-CARD-NUM", FieldCategory.ALPHANUMERIC, 16)
    masked = mask_value(card, "4111111111111234", PiiCategory.PAYMENT_CARD)
    assert len(masked) == 16 and masked.isdigit()
    assert masked == mask_value(card, "4111111111111234", PiiCategory.PAYMENT_CARD)
    assert masked != mask_value(card, "4111111111115678", PiiCategory.PAYMENT_CARD)
    assert mask_value(
        _spec("WS-PHONE", FieldCategory.ALPHANUMERIC, 12),
        "555-123-4567",
        PiiCategory.PHONE,
    ) != mask_value(
        _spec("WS-PHONE", FieldCategory.ALPHANUMERIC, 12),
        "555-123-9999",
        PiiCategory.PHONE,
    )
    assert (
        mask_value(
            _spec("WS-PHONE-S", FieldCategory.ALPHANUMERIC, 7),
            "1234567",
            PiiCategory.PHONE,
        )
        == "0000000"
    )
    assert (
        mask_value(
            _spec("WS-DOB-TXT", FieldCategory.ALPHANUMERIC, 10),
            "1980-05-05",
            PiiCategory.DOB,
        )
        == "1900-01-01"
    )
    assert (
        mask_value(
            _spec("WS-DOB-6", FieldCategory.NUMERIC, 6, int_digits=6),
            "800505",
            PiiCategory.DOB,
        )
        == "000101"
    )
    assert (
        mask_value(
            _spec("WS-SAL", FieldCategory.NUMERIC, 7, int_digits=5, dec_digits=2),
            "50000.00",
            PiiCategory.SALARY,
        )
        == "0.00"
    )
    assert (
        mask_value(
            _spec("WS-SAL-INT", FieldCategory.NUMERIC, 6, int_digits=6),
            "50000",
            PiiCategory.SALARY,
        )
        == "000000"
    )
    assert (
        mask_value(
            _spec("WS-SAL-ZERO", FieldCategory.NUMERIC, 0), "0", PiiCategory.SALARY
        )
        == "0"
    )
    assert (
        mask_value(
            _spec("WS-SAL-FLT", FieldCategory.FLOAT, 8), "123.45", PiiCategory.SALARY
        )
        == "0.0"
    )
    assert (
        mask_value(
            _spec(
                "WS-SAL-ED", FieldCategory.NUMERIC_EDITED, 8, int_digits=5, dec_digits=2
            ),
            "1,234.56",
            PiiCategory.SALARY,
        )
        == "0.00"
    )
    assert (
        mask_value(
            _spec("WS-NAME-A", FieldCategory.ALPHABETIC, 10),
            "JOHN",
            PiiCategory.PERSON_NAME,
        )
        == "REDACTED"
    )
    assert (
        mask_value(
            _spec("WS-SHORT", FieldCategory.ALPHANUMERIC, 4),
            "ABCD",
            PiiCategory.PERSON_NAME,
        )
        == "XXXX"
    )
    assert (
        mask_value(
            _spec("WS-EMPTY", FieldCategory.ALPHANUMERIC, 0),
            "X",
            PiiCategory.PERSON_NAME,
        )
        == ""
    )
    assert (
        mask_value(
            _spec("WS-BLANK", FieldCategory.ALPHANUMERIC, 10),
            "",
            PiiCategory.PERSON_NAME,
        )
        == ""
    )

    # No-PII early returns & skip_columns / filler
    plain = [
        _spec("FILLER", FieldCategory.ALPHANUMERIC, 3, is_filler=True),
        _spec("WS-AMT", FieldCategory.NUMERIC, 5, int_digits=5),
    ]
    rows_out, m1 = mask_rows(plain, [["", "10"]])
    assert rows_out == [["", "10"]] and m1 == {}
    dicts_out, m2 = mask_record_dicts(plain, [{"WS-AMT": "10"}])
    assert dicts_out == [{"WS-AMT": "10"}] and m2 == {}
    assert redact_decode_result(object(), plain) == {}

    ssn_spec = [_spec("CUST-SSN", FieldCategory.ALPHANUMERIC, 11)]
    dicts_skip, m3 = mask_record_dicts(
        ssn_spec, [{"CUST-SSN": "123-45-6789"}], skip_columns={"CUST-SSN"}
    )
    assert dicts_skip == [{"CUST-SSN": "123-45-6789"}] and m3 == {}


def test_convert_alias_masking_jsonl_u2028_redacted_errors_and_rdw() -> None:
    from lucille.cobol.generators.data.encoding import RecordFormat
    from lucille.cobol.generators.data.masking import redact_decode_result

    decoder = RecordDecoder.from_copybook_source(
        PII_CPY, opts=EncodingOptions(charset=Charset.ASCII)
    )
    # Lowercase alias keys must be canonicalized, masked, and emitted cleanly.
    alias_json = json.dumps(
        [{"cust-id": "7", "cust-ssn": "123-45-6789", "cust-name": "ALICE\u2028SMITH"}]
    ).encode("utf-8")
    csv_out, rep = convert_bytes(
        decoder,
        alias_json,
        source_format=ConvertFormat.JSON,
        target_format=ConvertFormat.CSV,
        mask_pii=True,
    )
    assert rep.ok
    assert "CUST-SSN" in rep.masked_fields
    assert re.search(rb"\d{3}-\d{2}-\d{4}", csv_out)
    assert b"123-45-6789" not in csv_out
    assert b"\n7," in csv_out

    # JSONL with literal U+2028 inside a string must not split the line.
    jsonl_u2028 = '{"CUST-ID":"9","CUST-NAME":"A\u2028B"}\n'.encode("utf-8")
    json_out, rep_u = convert_bytes(
        decoder,
        jsonl_u2028,
        source_format=ConvertFormat.JSONL,
        target_format=ConvertFormat.JSON,
    )
    assert rep_u.ok and rep_u.records_read == 1
    assert json.loads(json_out.decode("utf-8"))[0]["CUST-NAME"] == "A\u2028B"

    # Decode errors on PII fields must be sanitized under --redact and --mask.
    bad_ssn_cpy = """\
       01  CARD-REC.
           05  CUST-CARD-NUM       PIC 9(16) COMP-3.
    """
    card_dec = RecordDecoder.from_copybook_source(
        bad_ssn_cpy, opts=EncodingOptions(charset=Charset.ASCII)
    )
    bad_raw = b"\xab" * card_dec.views.base.length
    decoded = card_dec.decode_bytes(bad_raw)
    redact_decode_result(decoded, [pf.spec for pf in card_dec.views.base.fields])
    assert decoded.records[0].fields[0].error is not None
    assert "ab" not in decoded.records[0].fields[0].error.lower()
    assert "redacted" in decoded.records[0].fields[0].error

    _, masked_err_rep = convert_bytes(
        card_dec,
        bad_raw,
        source_format=ConvertFormat.RECORD,
        target_format=ConvertFormat.JSON,
        mask_pii=True,
    )
    assert masked_err_rep.errors
    assert "ab" not in masked_err_rep.errors[0].message.lower()
    assert "redacted" in masked_err_rep.errors[0].message

    # FD RECORD VARYING without ODO preserves RDW framing under AUTO.
    var_fd = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. VARFD.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT VFILE ASSIGN TO VDD.
       DATA DIVISION.
       FILE SECTION.
       FD  VFILE RECORD IS VARYING IN SIZE FROM 4 TO 10 CHARACTERS.
       01  VREC.
           05  V-ID                PIC X(4).
           05  V-EXTRA             PIC X(6).
       PROCEDURE DIVISION.
           STOP RUN.
    """
    var_dec = RecordDecoder.from_copybook_source(
        var_fd,
        opts=EncodingOptions(charset=Charset.ASCII, record_format=RecordFormat.AUTO),
    )
    assert var_dec.varying
    rdw_full = b"\x00\x0e\x00\x00ABCD123456"  # RDW len=14 -> 10 body bytes
    rdw_out, rdw_rep = convert_bytes(
        var_dec,
        rdw_full,
        source_format=ConvertFormat.RECORD,
        target_format=ConvertFormat.RECORD,
        in_opts=EncodingOptions(charset=Charset.ASCII, record_format=RecordFormat.AUTO),
        out_opts=EncodingOptions(
            charset=Charset.ASCII, record_format=RecordFormat.AUTO
        ),
    )
    assert rdw_rep.ok
    assert rdw_out == rdw_full

    # Short RDW record (4 body bytes) also preserves its 8-byte framed length.
    rdw_short = b"\x00\x08\x00\x00ABCD"
    short_out, _ = convert_bytes(
        var_dec,
        rdw_short,
        source_format=ConvertFormat.RECORD,
        target_format=ConvertFormat.RECORD,
        in_opts=EncodingOptions(charset=Charset.ASCII, record_format=RecordFormat.AUTO),
        out_opts=EncodingOptions(
            charset=Charset.ASCII, record_format=RecordFormat.AUTO
        ),
    )
    assert short_out == rdw_short

    # Short RDW record followed by newline separator must preserve 4-byte body (len(rec.raw)).
    sep_opts = EncodingOptions(
        charset=Charset.ASCII,
        record_format=RecordFormat.AUTO,
        record_separator=b"\n",
    )
    sep_out, _ = convert_bytes(
        var_dec,
        rdw_short + b"\n",
        source_format=ConvertFormat.RECORD,
        target_format=ConvertFormat.RECORD,
        in_opts=sep_opts,
        out_opts=sep_opts,
    )
    assert sep_out == rdw_short + b"\n"

    # Extra RDW body bytes beyond layout must propagate rec.record_errors.
    rdw_over = b"\x00\x10\x00\x00ABCD123456XX"  # RDW len=16 -> 12 body bytes (>10)
    _, over_rep = convert_bytes(
        var_dec,
        rdw_over,
        source_format=ConvertFormat.RECORD,
        target_format=ConvertFormat.JSON,
        in_opts=EncodingOptions(charset=Charset.ASCII, record_format=RecordFormat.AUTO),
    )
    assert not over_rep.ok
    assert any(err.field == "(record)" for err in over_rep.errors)

    # Masking & redaction must propagate across REDEFINES byte spans.
    redef_cpy = """\
       01  REDEF-REC.
           05  CUST-SSN            PIC X(11).
           05  RAW-VIEW REDEFINES CUST-SSN PIC X(11).
    """
    redef_dec = RecordDecoder.from_copybook_source(
        redef_cpy, opts=EncodingOptions(charset=Charset.ASCII)
    )
    redef_json, redef_rep = convert_bytes(
        redef_dec,
        b"123-45-6789",
        source_format=ConvertFormat.RECORD,
        target_format=ConvertFormat.JSON,
        view="RAW-VIEW",
        mask_pii=True,
    )
    assert redef_rep.ok
    assert b"123-45-6789" not in redef_json
    assert "RAW-VIEW" in redef_rep.masked_fields

    # Shorter REDEFINES overlay generates padding FILLER overlapping CUST-SSN;
    # decode --redact must redact that FILLER too.
    short_redef_cpy = """\
       01  SHORT-REDEF-REC.
           05  CUST-SSN            PIC X(11).
           05  SHORT-VIEW REDEFINES CUST-SSN PIC X(4).
    """
    from lucille.cobol.generators.data.masking import (
        classify_view_fields,
    )

    short_dec = RecordDecoder.from_copybook_source(
        short_redef_cpy, opts=EncodingOptions(charset=Charset.ASCII)
    )
    short_view = short_dec.resolve_view("SHORT-VIEW")
    short_res = short_dec.decode_bytes(b"123-45-6789", view="SHORT-VIEW")
    classified_all = classify_view_fields(
        short_view, short_dec.views, include_filler=True
    )
    redact_decode_result(
        short_res, [pf.spec for pf in short_view.fields], classified=classified_all
    )
    for fld in short_res.records[0].fields:
        assert "6789" not in fld.value
        assert fld.raw == b"\x00" * len(fld.raw)


_FIT_CPY = """\
       01  CUST-REC.
           05  CUST-ID        PIC 9(5).
           05  CUST-NAME      PIC X(12).
           05  CUST-BAL       PIC S9(5)V99 COMP-3.
           05  CUST-DELTA     PIC S9(3)V9.
           05  CUST-CNT       PIC S9(4) COMP.
"""
_FIT_HEADER = b"CUST-ID,CUST-NAME,CUST-BAL,CUST-DELTA,CUST-CNT\n"


def _to_record(csv_rows: bytes, **kwargs: bool):
    decoder = RecordDecoder.from_copybook_source(
        _FIT_CPY, opts=EncodingOptions(charset=Charset.ASCII)
    )
    return convert_bytes(
        decoder,
        _FIT_HEADER + csv_rows,
        source_format=ConvertFormat.CSV,
        target_format=ConvertFormat.RECORD,
        **kwargs,
    )


def test_convert_refuses_a_number_that_does_not_fit() -> None:
    """A value the field cannot hold is an error and its record is left
    out, not written as a different number (issue 82)."""
    out, report = _to_record(
        b"123456,a,1234567.89,abc,0\n"
        b"-5,b,0,0,0\n"
        b"8,c,1.239,,\n"
        b"77,d,-99999.99,-1.5,-32768\n"
    )
    found = {(e.record_index, e.field): e.message for e in report.errors}
    assert set(found) == {
        (0, "CUST-ID"),
        (0, "CUST-BAL"),
        (0, "CUST-DELTA"),
        (1, "CUST-ID"),
        (2, "CUST-BAL"),
    }
    assert "'123456' has more than 5 digit(s)" in found[(0, "CUST-ID")]
    assert "'abc' is not a number" in found[(0, "CUST-DELTA")]
    assert "is negative and the field is unsigned" in found[(1, "CUST-ID")]
    assert "more than 2 decimal place(s)" in found[(2, "CUST-BAL")]
    assert not report.ok
    assert (report.records_read, report.records_written) == (4, 1)

    decoder = RecordDecoder.from_copybook_source(
        _FIT_CPY, opts=EncodingOptions(charset=Charset.ASCII)
    )
    back, _ = convert_bytes(
        decoder,
        out,
        source_format=ConvertFormat.RECORD,
        target_format=ConvertFormat.CSV,
    )
    assert back.decode().splitlines()[1:] == ["77,d,-99999.99,-1.5,-32768"]


def test_convert_keeps_values_that_fit() -> None:
    _, report = _to_record(
        b"99999,a,99999.99,999.9,9999\n0,b,-0.5,+1,-1\n 12 ,c,1.50,0.0,\n,d,,,\n"
    )
    assert report.ok, report.errors
    assert report.records_written == 4


def test_convert_misfit_message_hides_the_value_when_masking() -> None:
    _, report = _to_record(b"123456,a,0,0,0\n", mask_pii=True)
    if report.masked_fields:
        assert all("123456" not in e.message for e in report.errors)
    assert report.errors


def test_convert_strict_exits_1_on_a_misfit(tmp_path: Path) -> None:
    cpy = tmp_path / "rec.cpy"
    cpy.write_text(_FIT_CPY, encoding="utf-8")
    src = tmp_path / "in.csv"
    src.write_bytes(_FIT_HEADER + b"123456,a,0,0,0\n")
    args = ["cobol", "convert", str(src), "-c", str(cpy), "--to", "record"]
    out = ["--output", str(tmp_path / "out.dat")]
    assert lu_main([*args, "--strict", *out]) == 1
    # Without --strict the other records are written, but leaving one out
    # is still a failure (bug hunt 2026-12-07).
    assert lu_main([*args, *out]) == 1
    assert (tmp_path / "out.dat").exists()


def test_convert_refuses_a_huge_exponent_and_hidden_decimals() -> None:
    """`1E101` does not fit PIC 9(5), and a 30-digit fraction is not `1.00`."""
    _, report = _to_record(b"1E101,a,0,0,0\n2,b,1.00000000000000000000000000001,0,0\n")
    found = {(e.record_index, e.field): e.message for e in report.errors}
    assert "scientific notation" in found[(0, "CUST-ID")]
    assert "more than 2 decimal place(s)" in found[(1, "CUST-BAL")]
    assert report.records_written == 0

    _, fine = _to_record(b"100,a,1.000000000000000000000000000000,1.50,0\n")
    assert fine.ok, fine.errors
