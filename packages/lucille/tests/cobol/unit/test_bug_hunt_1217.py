"""Regression tests for the 2026-12-17 bug hunt (masking REDEFINES keys,
split-PII analysis, float/binary conversion fits, free-format suppressions,
and unsigned COMP-5 schemas)."""

from __future__ import annotations

import json

import pytest

from lucille.cobol import parse_cobol
from lucille.cobol.analysis.lint import (
    LintAnalyzer,
    apply_suppressions,
    parse_suppressions,
)
from lucille.cobol.analysis.pii import PiiAnalyzer, PiiCategory
from lucille.cobol.generators.data.convert import ConvertFormat, convert_bytes
from lucille.cobol.generators.data.decoding import RecordDecoder
from lucille.cobol.generators.data.encoding import (
    Charset,
    EncodingOptions,
    RecordEncodingError,
    encode_record,
)
from lucille.cobol.generators.data.schema import (
    SchemaFormat,
    generate_schema_from_source,
)

ASCII = EncodingOptions(charset=Charset.ASCII)


def _convert(
    cpy: str,
    raw: bytes,
    source: ConvertFormat,
    target: ConvertFormat,
    *,
    view: str | None = None,
    mask_pii: bool = False,
):
    decoder = RecordDecoder.from_copybook_source(cpy, opts=ASCII)
    return convert_bytes(
        decoder,
        raw,
        source_format=source,
        target_format=target,
        view=view,
        mask_pii=mask_pii,
    )


def _json_row(out: bytes) -> dict[str, str]:
    rows = json.loads(out)
    return dict(rows[0] if isinstance(rows, list) else rows)


SSN_VIEW_CPY = """\
       01  REC.
           05  CUST-SSN             PIC X(9).
           05  SSN-NUM REDEFINES CUST-SSN PIC 9(9).
           05  FILL                  PIC X(2).
"""


def test_masking_ssn_text_and_numeric_redefines_views_agree() -> None:
    base = _convert(
        SSN_VIEW_CPY,
        b"123456789  ",
        ConvertFormat.RECORD,
        ConvertFormat.JSON,
        mask_pii=True,
    )
    overlay = _convert(
        SSN_VIEW_CPY,
        b"123456789  ",
        ConvertFormat.RECORD,
        ConvertFormat.JSON,
        view="SSN-NUM",
        mask_pii=True,
    )
    base_value = _json_row(base[0])["CUST-SSN"]
    overlay_value = _json_row(overlay[0])["SSN-NUM"]
    assert base_value == overlay_value
    assert len(base_value) == 9 and base_value.isdigit()
    assert base_value != "123456789"


PHONE_VIEW_CPY = """\
       01  REC.
           05  CUST-PHONE            PIC X(7).
           05  PHONE-NUM REDEFINES CUST-PHONE PIC 9(7).
"""


def test_short_phone_text_redefined_by_number_stays_value_dependent() -> None:
    from lucille.cobol.generators.data import (
        DataGeneratorOptions,
        build_record_views,
        parse_copybook_records,
    )
    from lucille.cobol.generators.data.copybook import first_generatable_record
    from lucille.cobol.generators.data.masking import (
        classify_view_fields,
        digits_only_fields,
        mask_record_dicts,
    )

    record = first_generatable_record(
        parse_copybook_records(PHONE_VIEW_CPY), DataGeneratorOptions()
    )
    views = build_record_views(record)
    specs = [pf.spec for pf in views.base.fields]
    masked, _ = mask_record_dicts(
        specs,
        [{"CUST-PHONE": "1111111"}, {"CUST-PHONE": "2222222"}],
        classified=classify_view_fields(views.base, views),
        digits_only=digits_only_fields(views.base, views),
    )
    first, second = (row["CUST-PHONE"] for row in masked)
    assert first != second
    assert first != "0000000" and second != "0000000"
    assert first.isdigit() and second.isdigit()
    assert len(first) == len(second) == 7


def test_pii_analyzer_classifies_split_ssn_group_and_exposes_it() -> None:
    source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SPLITPII.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  CUST-REC.
           05  CUST-SSN.
               10  SSN-AREA PIC 9(3).
               10  SSN-GRP  PIC 9(2).
               10  SSN-SER  PIC 9(4).
       PROCEDURE DIVISION.
       MAIN-PARA.
           DISPLAY CUST-SSN
           STOP RUN.
"""
    ast = parse_cobol(source).ast
    assert ast is not None
    report = PiiAnalyzer().analyze(ast)
    fields = {item.field_name: item.category for item in report.classified_fields}
    assert fields["SSN-AREA"] is PiiCategory.SSN
    assert fields["SSN-GRP"] is PiiCategory.SSN
    assert fields["SSN-SER"] is PiiCategory.SSN
    sinks = {(exp.field_name, exp.sink) for exp in report.exposures}
    assert ("SSN-AREA", "DISPLAY") in sinks
    assert ("SSN-SER", "DISPLAY") in sinks


FLOAT_CPY = """\
       01  F-REC.
           05  F1 USAGE COMP-1.
           05  F2 USAGE COMP-2.
"""


def test_convert_refuses_non_numeric_comp1_comp2_cells() -> None:
    csv_in = b"F1,F2\nabc,notanumber\n"
    out, report = _convert(FLOAT_CPY, csv_in, ConvertFormat.CSV, ConvertFormat.RECORD)
    found = {(e.record_index, e.field): e.message for e in report.errors}
    assert set(found) == {(0, "F1"), (0, "F2")}
    assert all("is not a number" in msg for msg in found.values())
    assert report.records_written == 0
    assert out == b""

    out_csv, report_csv = _convert(
        FLOAT_CPY, csv_in, ConvertFormat.CSV, ConvertFormat.CSV
    )
    found_csv = {(e.record_index, e.field): e.message for e in report_csv.errors}
    assert set(found_csv) == {(0, "F1"), (0, "F2")}
    assert all("is not a number" in msg for msg in found_csv.values())
    assert report_csv.records_written == 0
    assert out_csv == b"F1,F2\n"

    out_ok, report_ok = _convert(
        FLOAT_CPY, b"F1,F2\n1.5,2.5e-3\n", ConvertFormat.CSV, ConvertFormat.RECORD
    )
    assert report_ok.ok
    assert len(out_ok) == 12


def test_encoder_refuses_a_non_numeric_float_instead_of_writing_zero() -> None:
    decoder = RecordDecoder.from_copybook_source(FLOAT_CPY, opts=ASCII)
    specs = [pf.spec for pf in decoder.resolve_view(None).fields]
    for bad in ("abc", "1_000.5", "١.5"):
        with pytest.raises(RecordEncodingError, match="not a number"):
            encode_record(specs, [bad, "1.0"], ASCII)


COMP5_CPY = """\
       01  REC.
           05  B1 PIC S9(9) COMP-5.
           05  X1 PIC X(4).
"""


def test_csv_to_csv_refuses_binary_storage_overflow() -> None:
    csv_in = b"B1,X1\n9999999999,AB\n"
    out, report = _convert(COMP5_CPY, csv_in, ConvertFormat.CSV, ConvertFormat.CSV)
    found = {(e.record_index, e.field): e.message for e in report.errors}
    assert set(found) == {(0, "B1")}
    assert "does not fit 4 bytes of COMP-5" in found[(0, "B1")]
    assert report.records_written == 0
    assert out == b"B1,X1\n"

    _, record_report = _convert(
        COMP5_CPY, csv_in, ConvertFormat.CSV, ConvertFormat.RECORD
    )
    assert not record_report.ok
    assert record_report.records_written == 0

    out_ok, report_ok = _convert(
        COMP5_CPY,
        b"B1,X1\n2147483647,AB\n",
        ConvertFormat.CSV,
        ConvertFormat.CSV,
    )
    assert report_ok.ok
    assert out_ok.splitlines()[1] == b"2147483647,AB"


def test_free_format_column_one_star_comment_suppresses_lint(tmp_path) -> None:
    source = """\
* cobol-lint: disable-file=unused-variables
IDENTIFICATION DIVISION.
PROGRAM-ID. STAR.
DATA DIVISION.
WORKING-STORAGE SECTION.
01 WS-UNUSED PIC X.
PROCEDURE DIVISION.
MAIN-PARA.
    DISPLAY "HI".
    STOP RUN.
"""
    ast = parse_cobol(source).ast
    assert ast is not None
    report = LintAnalyzer(rules=["unused-variables"]).analyze(ast)
    assert report.findings
    apply_suppressions(report, str(tmp_path / "STAR.cbl"), read_text=lambda _p: source)
    assert report.findings == []
    assert report.suppressed >= 1


def test_free_format_column_one_star_disable_next_line_attaches_to_code() -> None:
    from lucille.cobol.analysis.lint import LintFinding
    from lucille.cobol.models.ast_base import SourceLocation

    def finding(line: int) -> LintFinding:
        return LintFinding(
            rule="dead-code",
            severity="warning",
            message="unreachable",
            location=SourceLocation(line, 1),
            symbol="P1",
            kind="PARAGRAPH",
        )

    text = (
        "* cobol-lint: disable-next-line=dead-code\n"
        "* a second comment line\n"
        "MAIN-PARA.\n"
    )
    directives = parse_suppressions(text)
    assert not directives.covers(2, finding(2))
    assert directives.covers(3, finding(3))


def test_fixed_format_column_one_star_code_is_not_a_comment() -> None:
    from lucille.cobol.analysis.lint import LintFinding
    from lucille.cobol.models.ast_base import SourceLocation

    def finding(line: int) -> LintFinding:
        return LintFinding(
            rule="dead-code",
            severity="warning",
            message="unreachable",
            location=SourceLocation(line, 1),
            symbol="P1",
            kind="PARAGRAPH",
        )

    text = (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. FIXED.\n"
        "       PROCEDURE DIVISION.\n"
        "      * cobol-lint: disable-next-line=dead-code\n"
        "*      MAIN-PARA.\n"
        "*      DISPLAY 'cobol-lint: disable-file=dead-code'.\n"
    )
    directives = parse_suppressions(text)
    assert directives.covers(5, finding(5))
    assert not directives.covers(4, finding(4))
    assert not directives.whole_file


UNSIGNED_CPY = """\
       01  U-REC.
           05  U4 PIC 9(4) COMP-5.
           05  U9 PIC 9(9) COMP-5.
           05  S4 PIC S9(4) COMP-5.
           05  S9 PIC S9(9) COMP-5.
"""


def test_unsigned_comp5_schema_types_cover_native_storage_bounds() -> None:
    js = json.loads(
        generate_schema_from_source(UNSIGNED_CPY, fmt=SchemaFormat.JSON_SCHEMA)
    )
    assert js["properties"]["U4"]["maximum"] == (1 << 16) - 1
    assert js["properties"]["U9"]["maximum"] == (1 << 32) - 1

    sql = generate_schema_from_source(UNSIGNED_CPY, fmt=SchemaFormat.SQL)
    assert "U4 INTEGER NOT NULL" in sql
    assert "U9 BIGINT NOT NULL" in sql
    assert "S4 SMALLINT NOT NULL" in sql
    assert "S9 INTEGER NOT NULL" in sql

    avro = json.loads(generate_schema_from_source(UNSIGNED_CPY, fmt=SchemaFormat.AVRO))
    avro_types = {f["name"]: f["type"] for f in avro["fields"]}
    assert avro_types["U4"] == "int"
    assert avro_types["U9"] == "long"
    assert avro_types["S4"] == "int"
    assert avro_types["S9"] == "int"

    proto = generate_schema_from_source(UNSIGNED_CPY, fmt=SchemaFormat.PROTOBUF)
    assert "int32 u4 = 1;" in proto
    assert "int64 u9 = 2;" in proto
    assert "sint32 s4 = 3;" in proto
    assert "sint32 s9 = 4;" in proto
