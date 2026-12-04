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
    assert "enum" not in js["properties"]["CUST-STATUS"]
    assert js["properties"]["CUST-STATUS"]["x-cobol"]["condition_values"] == ["A", "C"]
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
    assert "decodeComp3" in java_text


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


def test_python_and_java_codecs_edge_cases_and_odo_rejection(tmp_path: Path) -> None:
    import decimal
    import shutil
    import subprocess

    import pytest

    from lucille.cobol.generators.data.encoding import Endian
    from lucille.cobol.layout.errors import CopybookLayoutError

    edge_cpy = """\
       01  EDGE-REC.
           05  DEF                 PIC X(4).
           05  ENCODE              PIC X(4).
           05  A-B                 PIC X(3).
           05  A--B                PIC X(3).
           05  A-B-2               PIC X(3).
           05  RIGHT-TXT           PIC X(6) JUSTIFIED RIGHT.
           05  NAT-TXT             PIC N(4) USAGE NATIONAL.
           05  SCALED-Z            PIC 9(3)PP.
           05  SCALED-P            PIC S9(3)PP COMP-3.
           05  BWZ-NUM             PIC 9(4) BLANK WHEN ZERO.
           05  SIGN-TS             PIC S9(4) SIGN TRAILING SEPARATE.
           05  SIGN-LD             PIC S9(4) SIGN LEADING.
           05  WIDE-P              PIC S9(17)V99 COMP-3.
           05  U-COMP5             PIC 9(9) COMP-5.
           05  F32-VAL             USAGE COMP-1.
    """
    py_code = generate_schema_from_source(
        edge_cpy,
        fmt=SchemaFormat.PYTHON,
        charset=Charset.EBCDIC,
        endian=Endian.LITTLE,
    )
    ns: dict[str, Any] = {}
    exec(compile(py_code, "<edge>", "exec"), ns)  # noqa: S102
    cls = ns["EdgeRec"]

    records = parse_copybook_records(edge_cpy)
    view = build_record_views(
        first_generatable_record(records, DataGeneratorOptions())
    ).base
    specs = [pf.spec for pf in view.fields]
    opts = EncodingOptions(charset=Charset.EBCDIC, endian=Endian.LITTLE)
    row = [
        "D1",
        "E1",
        "ONE",
        "TWO",
        "THR",
        "HI",
        "ABCD",
        "12300",
        "-45600",
        "0",
        "-123",
        "-456",
        "-12345678901234567.89",
        "4000000000",
        "1.5",
    ]
    raw_ba = bytearray(encode_record(specs, row, opts))
    # Generated codecs use true UTF-16BE for NATIONAL (unlike encode_record's
    # single-byte fallback); populate NAT-TXT with genuine UTF-16BE bytes.
    nat_pf = next(pf for pf in view.fields if pf.spec.name == "NAT-TXT")
    raw_ba[nat_pf.offset : nat_pf.offset + nat_pf.length] = "ABCD".encode("utf-16-be")
    raw = bytes(raw_ba)

    # Low ambient decimal precision must not round WIDE-P.
    with decimal.localcontext() as ctx:
        ctx.prec = 6
        obj = cls.decode(raw)
        assert obj.def_ == "D1"
        assert obj.encode_ == "E1"
        assert obj.a_b == "ONE"
        assert obj.a_b_2 == "TWO"
        assert obj.a_b_2_2 == "THR"
        assert obj.right_txt == "HI"
        assert obj.nat_txt == "ABCD"
        assert obj.scaled_z == 12300
        assert obj.scaled_p == -45600
        assert obj.bwz_num == 0
        assert obj.sign_ts == -123
        assert obj.sign_ld == -456
        assert obj.wide_p == Decimal("-12345678901234567.89")
        assert obj.u_comp5 == 4000000000
        assert abs(obj.f32_val - 1.5) < 1e-5
        assert obj.encode() == raw

    java_code = generate_schema_from_source(
        edge_cpy,
        fmt=SchemaFormat.JAVA,
        charset=Charset.EBCDIC,
        endian=Endian.LITTLE,
    )
    assert "ByteOrder.LITTLE_ENDIAN" in java_code
    assert "BigInteger" in java_code
    assert "decodeNational" in java_code
    assert "encodeNational" in java_code
    assert "decodeBinaryBigInt(" in java_code
    assert ", false, true, 0)" in java_code
    if shutil.which("javac"):
        java_file = tmp_path / "EdgeRec.java"
        java_file.write_text(java_code, encoding="utf-8")
        proc = subprocess.run(
            ["javac", str(java_file)],
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, proc.stderr

    odo_cpy = """\
       01  ODO-REC.
           05  CNT                 PIC 9(2).
           05  ITEMS               PIC X(4) OCCURS 1 TO 5 DEPENDING ON CNT.
           05  TAIL                PIC X(4).
    """
    for fmt in (SchemaFormat.PYTHON, SchemaFormat.JAVA):
        with pytest.raises(CopybookLayoutError, match="OCCURS.*DEPENDING ON"):
            generate_schema_from_source(odo_cpy, fmt=fmt)

    # JSON Schema uses native storage bounds for COMP-5 and stored_digits for trailing P.
    edge_js = json.loads(
        generate_schema_from_source(edge_cpy, fmt=SchemaFormat.JSON_SCHEMA)
    )
    assert edge_js["properties"]["U-COMP5"]["maximum"] == (1 << 32) - 1
    assert edge_js["properties"]["SCALED-Z"]["maximum"] == 99900

    # Record named DECIMAL must not shadow decimal.Decimal; UTF-16 supplementary char
    # in NATIONAL JUSTIFIED RIGHT must not split surrogate pair.
    shadow_cpy = """\
       01  DECIMAL.
           05  AMT                 PIC 9V9.
           05  EMOJI               PIC N(4) USAGE NATIONAL JUSTIFIED RIGHT.
    """
    shadow_py = generate_schema_from_source(shadow_cpy, fmt=SchemaFormat.PYTHON)
    ns_s: dict[str, Any] = {}
    exec(compile(shadow_py, "<shadow>", "exec"), ns_s)  # noqa: S102
    dec_cls = ns_s["Decimal"]
    inst = dec_cls(amt=Decimal("1.2"), emoji="\U0001f600")
    roundtrip = dec_cls.decode(inst.encode())
    assert roundtrip.amt == Decimal("1.2")
    assert isinstance(roundtrip.amt, Decimal)
    assert roundtrip.emoji == "\U0001f600"

    # Record named BYTE-ORDER with scaled 8-byte binary, tab-bearing text, and a
    # component named JAVA compiles cleanly without shadowing java.* packages.
    java_edge_cpy = """\
       01  BYTE-ORDER.
           05  SCALED-BIG          PIC S9(18)P COMP-5.
           05  RAW-TXT             PIC X(2).
           05  JAVA                PIC X(2).
    """
    bo_java = generate_schema_from_source(
        java_edge_cpy, fmt=SchemaFormat.JAVA, charset=Charset.ASCII
    )
    assert "public record ByteOrder(" in bo_java
    assert "java.math.BigInteger scaledBig" in bo_java
    assert "String java_" in bo_java
    assert "stripSpacePadding" in bo_java
    if shutil.which("javac"):
        bo_file = tmp_path / "ByteOrder.java"
        bo_file.write_text(bo_java, encoding="utf-8")
        proc_bo = subprocess.run(
            ["javac", str(bo_file)],
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc_bo.returncode == 0, proc_bo.stderr

    # Unmodelled SYNCHRONIZED slack inside fixed OCCURS must be refused for codecs.
    sync_cpy = """\
       01  SYNC-REC.
           05  GRP OCCURS 2 TIMES.
               10  FLAG            PIC X.
               10  NUM             PIC S9(9) COMP SYNC.
    """
    for fmt in (SchemaFormat.PYTHON, SchemaFormat.JAVA):
        with pytest.raises(CopybookLayoutError, match="SYNCHRONIZED"):
            generate_schema_from_source(sync_cpy, fmt=fmt)


_LATIN_CPY = """\
       01  NAME-REC.
           05  NAME-ID        PIC 9(3).
           05  NAME-TEXT      PIC X(8).
"""


def test_generated_codecs_read_non_ascii_text_as_convert_does() -> None:
    """`--charset ascii` is Latin-1 in Lucille's own encoder and decoder,
    so the generated codecs use it too (issue 83)."""
    records = parse_copybook_records(_LATIN_CPY)
    view = build_record_views(
        first_generatable_record(records, DataGeneratorOptions())
    ).base
    raw = encode_record(
        [pf.spec for pf in view.fields],
        ["7", "ÉLODIE"],
        EncodingOptions(charset=Charset.ASCII),
    )
    assert raw == b"007\xc9LODIE  "

    py_code = generate_schema_from_source(
        _LATIN_CPY, fmt=SchemaFormat.PYTHON, charset=Charset.ASCII
    )
    ns: dict[str, Any] = {}
    exec(compile(py_code, "<latin>", "exec"), ns)  # noqa: S102
    decoded = ns["NameRec"].decode(raw)
    assert decoded.name_text == "ÉLODIE"
    assert decoded.encode() == raw

    java_text = generate_schema_from_source(
        _LATIN_CPY, fmt=SchemaFormat.JAVA, charset=Charset.ASCII
    )
    assert 'Charset.forName("ISO-8859-1")' in java_text
