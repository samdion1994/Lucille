"""Tests for copybook -> JSON Schema, Avro, Protobuf, SQL DDL, Python, and Java."""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path
from typing import Any

from lucille.cli import main as lu_main
from lucille.cobol.generators.data.copybook import (
    first_generatable_record,
    parse_copybook_records,
)
from lucille.cobol.generators.data.encoding import (
    Charset,
    EncodingOptions,
    encode_record,
)
from lucille.cobol.generators.data.schema import (
    SchemaFormat,
    generate_schema_from_source,
)
from lucille.cobol.generators.data.views import build_record_views
from lucille.cobol.layout.options import DataGeneratorOptions

SAMPLE_CPY = """\
       01  CUSTOMER-REC.
           05  CUST-ID             PIC 9(6).
           05  CUST-NAME           PIC X(20).
           05  CUST-SSN            PIC X(11).
           05  CUST-BALANCE        PIC S9(7)V99 COMP-3.
           05  CUST-POINTS         PIC S9(9) COMP.
           05  CUST-RATE           PIC S9(3)V99.
           05  CUST-STATUS         PIC X.
               88  CUST-ACTIVE     VALUE 'A'.
               88  CUST-CLOSED     VALUE 'C'.
           05  FILLER              PIC X(3).
"""


def test_json_schema_avro_protobuf_sql_java_generation() -> None:
    js_text = generate_schema_from_source(SAMPLE_CPY, fmt=SchemaFormat.JSON_SCHEMA)
    js = json.loads(js_text)
    assert js["$schema"] == "https://json-schema.org/draft/2020-12/schema"
    assert js["title"] == "CUSTOMER-REC"
    assert js["properties"]["CUST-ID"]["type"] == "integer"
    assert js["properties"]["CUST-SSN"]["x-cobol"]["pii_category"] == "ssn"
    assert js["properties"]["CUST-STATUS"]["enum"] == ["A", "C"]
    assert "FILLER" not in js["properties"]

    avro_text = generate_schema_from_source(SAMPLE_CPY, fmt=SchemaFormat.AVRO)
    avro = json.loads(avro_text)
    assert avro["type"] == "record"
    assert avro["name"] == "CustomerRec"
    by_name = {f["name"]: f["type"] for f in avro["fields"]}
    assert by_name["CUST_ID"] == "int"
    assert by_name["CUST_BALANCE"]["logicalType"] == "decimal"
    assert by_name["CUST_BALANCE"]["scale"] == 2

    proto_text = generate_schema_from_source(SAMPLE_CPY, fmt=SchemaFormat.PROTOBUF)
    assert 'syntax = "proto3";' in proto_text
    assert "message CustomerRec {" in proto_text
    assert "int32 cust_id = 1;" in proto_text

    sql_text = generate_schema_from_source(
        SAMPLE_CPY, fmt=SchemaFormat.SQL, table_name="CUSTOMERS"
    )
    assert "CREATE TABLE CUSTOMERS (" in sql_text
    assert "CUST_BALANCE DECIMAL(9, 2) NOT NULL" in sql_text
    assert "CUST_POINTS INTEGER NOT NULL" in sql_text

    java_text = generate_schema_from_source(
        SAMPLE_CPY, fmt=SchemaFormat.JAVA, charset=Charset.EBCDIC
    )
    assert "public record CustomerRec(" in java_text
    assert 'Charset.forName("IBM037")' in java_text
    assert "decodeComp3Decimal" in java_text


def test_generated_python_codec_round_trips_real_ebcdic_bytes() -> None:
    py_code = generate_schema_from_source(
        SAMPLE_CPY, fmt=SchemaFormat.PYTHON, charset=Charset.EBCDIC
    )
    ns: dict[str, Any] = {}
    exec(compile(py_code, "<generated>", "exec"), ns)  # noqa: S102
    cls = ns["CustomerRec"]

    records = parse_copybook_records(SAMPLE_CPY)
    view = build_record_views(
        first_generatable_record(records, DataGeneratorOptions())
    ).base
    specs = [pf.spec for pf in view.fields]
    opts = EncodingOptions(charset=Charset.EBCDIC)
    row = ["123456", "JANE DOE", "123-45-6789", "-4321.50", "98765", "-12.34", "A", ""]
    raw = encode_record(specs, row, opts)

    decoded = cls.decode(raw)
    assert decoded.cust_id == 123456
    assert decoded.cust_name == "JANE DOE"
    assert decoded.cust_ssn == "123-45-6789"
    assert decoded.cust_balance == Decimal("-4321.50")
    assert decoded.cust_points == 98765
    assert decoded.cust_rate == Decimal("-12.34")
    assert decoded.cust_status == "A"

    reencoded = decoded.encode()
    assert reencoded == raw


def test_cli_generate_schema_writes_output(tmp_path: Path) -> None:
    cpy = tmp_path / "CUST.cpy"
    cpy.write_text(SAMPLE_CPY, encoding="utf-8")
    out = tmp_path / "cust.sql"
    rc = lu_main(
        ["cobol", "generate", "schema", str(cpy), "--to", "sql", "-o", str(out)]
    )
    assert rc == 0
    assert "CREATE TABLE CUSTOMER_REC" in out.read_text(encoding="utf-8")


def test_schema_handles_floats_comp5_and_unknown_view_error() -> None:
    import pytest

    from lucille.cobol.layout.errors import CopybookLayoutError

    float_cpy = """\
       01  METRIC-REC.
           05  METRIC-ID           PIC 9(4) COMP.
           05  METRIC-BIG          PIC S9(12) COMP-5.
           05  METRIC-F32          USAGE COMP-1.
           05  METRIC-F64          USAGE COMP-2.
           05  METRIC-CODE         PIC A(4).
           05  METRIC-RATE-S       PIC 9(3)V99.
           05  METRIC-PACK-U       PIC 9(5) COMP-3.
           05  METRIC-SIGN-SEP     PIC S9(4) SIGN LEADING SEPARATE.
    """
    for fmt in SchemaFormat:
        rendered = generate_schema_from_source(
            float_cpy, fmt=fmt, charset=Charset.ASCII
        )
        assert rendered.strip()

    py_code = generate_schema_from_source(
        float_cpy, fmt=SchemaFormat.PYTHON, charset=Charset.ASCII
    )
    ns: dict[str, Any] = {}
    exec(compile(py_code, "<generated>", "exec"), ns)  # noqa: S102
    cls = ns["MetricRec"]
    records = parse_copybook_records(float_cpy)
    view = build_record_views(
        first_generatable_record(records, DataGeneratorOptions())
    ).base
    specs = [pf.spec for pf in view.fields]
    opts = EncodingOptions(charset=Charset.ASCII)
    raw = encode_record(
        specs,
        ["42", "-9876543210", "1.5", "3.25", "ABCD", "12.34", "54321", "-123"],
        opts,
    )
    obj = cls.decode(raw)
    assert obj.metric_id == 42
    assert obj.metric_big == -9876543210
    assert abs(obj.metric_f32 - 1.5) < 1e-5
    assert abs(obj.metric_f64 - 3.25) < 1e-9
    assert obj.metric_code == "ABCD"
    assert obj.metric_rate_s == Decimal("12.34")
    assert obj.metric_pack_u == 54321
    assert obj.metric_sign_sep == -123
    assert obj.encode() == raw

    with pytest.raises(ValueError):
        cls.decode(b"\x00")

    with pytest.raises(CopybookLayoutError):
        generate_schema_from_source(
            float_cpy, fmt=SchemaFormat.JSON_SCHEMA, view="NO-SUCH-VIEW"
        )
