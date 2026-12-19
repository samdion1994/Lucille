"""Emit modern schemas and typed record codecs from a COBOL copybook layout.

Serializes a resolved :class:`RecordView` (from :mod:`.views`) into:

* ``json-schema`` — JSON Schema Draft 2020-12 with ``x-cobol`` byte/PIC metadata
* ``avro`` — Apache Avro record schema (``.avsc``) with decimal logical types
* ``protobuf`` — Protocol Buffers ``proto3`` message definition
* ``sql`` — ANSI/DB2 ``CREATE TABLE`` DDL
* ``python`` — self-contained Python ``@dataclass`` with EBCDIC/ASCII/COMP-3/COMP codecs
* ``java`` — self-contained Java ``record`` with EBCDIC/ASCII/COMP-3/COMP codecs
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from enum import StrEnum
from typing import Any

from ..._storage import BINARY_NATIVE_USAGES, FLOAT_USAGES, SINGLE_FLOAT_USAGES
from ...analysis.pii import classify_in_group
from ...layout.errors import CopybookLayoutError
from ...layout.fields import FieldCategory, FieldSpec
from ...layout.options import DataGeneratorOptions
from ._record_emitters import (
    _pascal_name,
    _snake_name,
    _unique_names,
    emit_java_record,
    emit_python_record,
)
from .copybook import first_generatable_record, parse_copybook_records, select_record
from .encoding import Charset, Endian
from .views import PlacedField, RecordView, build_record_views


class SchemaFormat(StrEnum):
    """Supported target schema and record-codec formats."""

    JSON_SCHEMA = "json-schema"
    AVRO = "avro"
    PROTOBUF = "protobuf"
    SQL = "sql"
    PYTHON = "python"
    JAVA = "java"


def _sql_identifier(raw: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9]+", "_", raw).strip("_").upper()
    if not cleaned:
        return "COBOL_RECORD"
    return f"F_{cleaned}" if cleaned[0].isdigit() else cleaned


def _avro_name(raw: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_]+", "_", raw).strip("_")
    if not cleaned:
        return "field"
    return f"f_{cleaned}" if cleaned[0].isdigit() else cleaned


def _json_int_bounds(spec: FieldSpec) -> tuple[int, int]:
    scale = 10 ** (spec.scaling_positions if spec.scaling_positions > 0 else 0)
    usage = (spec.usage or "").upper()
    if usage in BINARY_NATIVE_USAGES and spec.storage_size > 0:
        bits = spec.storage_size * 8
        if spec.is_signed:
            return (-(1 << (bits - 1)) * scale, ((1 << (bits - 1)) - 1) * scale)
        return (0, ((1 << bits) - 1) * scale)
    digits = spec.stored_digits if spec.stored_digits > 0 else spec.integer_digits
    limit = (10**digits - 1) * scale
    return (-limit if spec.is_signed else 0, limit)


def _int_precision(lo: int, hi: int) -> int:
    return max(1, len(str(abs(lo))), len(str(abs(hi))))


def _json_schema_property(pf: PlacedField) -> dict[str, Any]:
    spec = pf.spec
    prop: dict[str, Any] = {}
    if spec.category is FieldCategory.FLOAT:
        prop["type"] = "number"
    elif spec.category is FieldCategory.NUMERIC:
        if spec.decimal_digits == 0:
            prop["type"] = "integer"
            lo, hi = _json_int_bounds(spec)
            prop["minimum"] = lo
            prop["maximum"] = hi
        else:
            prop["type"] = "number"
            prop["multipleOf"] = float(f"1e-{spec.decimal_digits}")
    else:
        prop["type"] = "string"
        if spec.size > 0:
            prop["maxLength"] = spec.size

    meta: dict[str, Any] = {
        "name": spec.name,
        "qualified_name": spec.qualified_name,
        "picture": spec.picture,
        "usage": spec.usage or "DISPLAY",
        "offset": pf.offset,
        "length": pf.length,
    }
    if spec.condition_values:
        meta["condition_values"] = list(spec.condition_values)
    pii = classify_in_group(
        spec.name, spec.path[:-1], picture=spec.picture, size=spec.size
    )
    if pii is not None:
        meta["pii_category"] = pii[0].value
    prop["x-cobol"] = meta
    return prop


def _emit_json_schema(
    record_name: str,
    placed: Sequence[PlacedField],
    record_size: int,
    *,
    compact: bool = False,
) -> str:
    properties: dict[str, Any] = {}
    required: list[str] = []
    for pf, _ in _unique_names(placed, lambda x: x):
        key = pf.spec.column
        properties[key] = _json_schema_property(pf)
        required.append(key)
    doc: dict[str, Any] = {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": record_name,
        "type": "object",
        "properties": properties,
        "required": required,
        "additionalProperties": False,
        "x-cobol": {
            "record_name": record_name,
            "record_length": record_size,
        },
    }
    return json.dumps(doc, indent=None if compact else 2) + "\n"


def _avro_type(spec: FieldSpec) -> Any:
    usage = (spec.usage or "DISPLAY").upper()
    if usage in FLOAT_USAGES:
        return "float" if usage in SINGLE_FLOAT_USAGES else "double"
    if spec.category is FieldCategory.NUMERIC:
        if spec.decimal_digits > 0 or spec.integer_digits > 18:
            precision = max(1, spec.integer_digits + spec.decimal_digits)
            return {
                "type": "bytes",
                "logicalType": "decimal",
                "precision": precision,
                "scale": spec.decimal_digits,
            }
        lo, hi = _json_int_bounds(spec)
        if -(1 << 31) <= lo and hi <= (1 << 31) - 1:
            return "int"
        if -(1 << 63) <= lo and hi <= (1 << 63) - 1:
            return "long"
        return {
            "type": "bytes",
            "logicalType": "decimal",
            "precision": _int_precision(lo, hi),
            "scale": 0,
        }
    return "string"


def _emit_avro(
    record_name: str,
    placed: Sequence[PlacedField],
    record_size: int,
    *,
    compact: bool = False,
) -> str:
    fields: list[dict[str, Any]] = []
    for pf, ident in _unique_names(placed, _avro_name):
        s = pf.spec
        fields.append(
            {
                "name": ident,
                "type": _avro_type(s),
                "doc": (
                    f"COBOL {s.name} PIC {s.picture or '-'} "
                    f"USAGE {s.usage or 'DISPLAY'} "
                    f"offset={pf.offset} length={pf.length}"
                ),
            }
        )
    doc: dict[str, Any] = {
        "type": "record",
        "name": _pascal_name(record_name),
        "namespace": "cobol.records",
        "doc": f"Generated from COBOL 01 {record_name} (LRECL={record_size})",
        "fields": fields,
    }
    return json.dumps(doc, indent=None if compact else 2) + "\n"


def _proto_type(spec: FieldSpec) -> str:
    usage = (spec.usage or "DISPLAY").upper()
    if usage in FLOAT_USAGES:
        return "float" if usage in SINGLE_FLOAT_USAGES else "double"
    if spec.category is FieldCategory.NUMERIC and spec.decimal_digits == 0:
        if usage in BINARY_NATIVE_USAGES and spec.storage_size > 0:
            lo, hi = _json_int_bounds(spec)
            if spec.is_signed:
                if -(1 << 31) <= lo and hi <= (1 << 31) - 1:
                    return "sint32"
                if -(1 << 63) <= lo and hi <= (1 << 63) - 1:
                    return "sint64"
                return "string"
            if hi <= (1 << 31) - 1:
                return "int32"
            if hi <= (1 << 63) - 1:
                return "int64"
            if hi <= (1 << 64) - 1:
                return "uint64"
            return "string"
        if spec.integer_digits <= 9:
            return "sint32" if spec.is_signed else "int32"
        if spec.integer_digits <= 18:
            return "sint64" if spec.is_signed else "int64"
    return "string"


def _emit_protobuf(
    record_name: str, placed: Sequence[PlacedField], record_size: int
) -> str:
    msg_name = _pascal_name(record_name)
    lines = [
        'syntax = "proto3";',
        "",
        "package cobol.records;",
        "",
        f"// Generated from COBOL 01 {record_name} (LRECL={record_size})",
        f"message {msg_name} {{",
    ]
    for field_no, (pf, ident) in enumerate(_unique_names(placed, _snake_name), start=1):
        s = pf.spec
        ptype = _proto_type(s)
        dec_note = (
            f" [decimal({s.integer_digits + s.decimal_digits},{s.decimal_digits})]"
            if s.category is FieldCategory.NUMERIC and s.decimal_digits > 0
            else ""
        )
        lines.append(
            f"  {ptype} {ident} = {field_no}; "
            f"// {s.name} PIC {s.picture or '-'} ({s.usage or 'DISPLAY'}) "
            f"offset={pf.offset} len={pf.length}{dec_note}"
        )
    lines.append("}")
    return "\n".join(lines) + "\n"


def _sql_type(spec: FieldSpec) -> str:
    usage = (spec.usage or "DISPLAY").upper()
    if usage in FLOAT_USAGES:
        return "REAL" if usage in SINGLE_FLOAT_USAGES else "DOUBLE PRECISION"
    if spec.category is FieldCategory.NUMERIC:
        if spec.decimal_digits > 0:
            precision = max(1, spec.integer_digits + spec.decimal_digits)
            return f"DECIMAL({precision}, {spec.decimal_digits})"
        lo, hi = _json_int_bounds(spec)
        if -(1 << 15) <= lo and hi <= (1 << 15) - 1:
            return "SMALLINT"
        if -(1 << 31) <= lo and hi <= (1 << 31) - 1:
            return "INTEGER"
        if -(1 << 63) <= lo and hi <= (1 << 63) - 1:
            return "BIGINT"
        return f"DECIMAL({_int_precision(lo, hi)}, 0)"
    width = max(1, spec.size)
    return f"CHAR({width})" if width <= 8 else f"VARCHAR({width})"


def _emit_sql(
    record_name: str,
    placed: Sequence[PlacedField],
    record_size: int,
    *,
    table_name: str | None = None,
) -> str:
    tbl = _sql_identifier(table_name or record_name)
    entries = _unique_names(placed, _sql_identifier)
    lines = [
        f"-- Generated from COBOL 01 {record_name} (LRECL={record_size})",
        f"CREATE TABLE {tbl} (",
    ]
    for idx, (pf, col) in enumerate(entries):
        comma = "," if idx < len(entries) - 1 else ""
        s = pf.spec
        lines.append(
            f"    {col} {_sql_type(s)} NOT NULL{comma} "
            f"-- {s.name} PIC {s.picture or '-'} offset={pf.offset} len={pf.length}"
        )
    lines.append(");")
    return "\n".join(lines) + "\n"


def generate_schema_from_view(
    view: RecordView,
    *,
    fmt: SchemaFormat,
    charset: Charset = Charset.ASCII,
    endian: Endian = Endian.AUTO,
    table_name: str | None = None,
    compact: bool = False,
) -> str:
    """Serialize a resolved :class:`RecordView` into *fmt*."""
    record_name = view.name
    placed = view.fields
    record_size = view.length
    if fmt is SchemaFormat.JSON_SCHEMA:
        return _emit_json_schema(record_name, placed, record_size, compact=compact)
    if fmt is SchemaFormat.AVRO:
        return _emit_avro(record_name, placed, record_size, compact=compact)
    if fmt is SchemaFormat.PROTOBUF:
        return _emit_protobuf(record_name, placed, record_size)
    if fmt is SchemaFormat.SQL:
        return _emit_sql(record_name, placed, record_size, table_name=table_name)
    if fmt in (SchemaFormat.PYTHON, SchemaFormat.JAVA):
        if view.offset_ambiguous:
            raise CopybookLayoutError(
                f"Cannot emit fixed-offset {fmt.value} codec for variable-offset "
                f"view {record_name} (contains OCCURS ... DEPENDING ON)"
            )
        sync_unmodelled = sorted(
            {pf.spec.qualified_name for pf in placed if pf.spec.sync_unmodelled}
        )
        if sync_unmodelled:
            raise CopybookLayoutError(
                f"Cannot emit fixed-offset {fmt.value} codec for {record_name}: "
                "SYNCHRONIZED slack bytes in or next to a REDEFINES or an OCCURS "
                "group are not modelled -- these items may sit at a higher offset "
                "under a real compiler, shifting everything after them: "
                f"{', '.join(sync_unmodelled)}"
            )
    if fmt is SchemaFormat.PYTHON:
        return emit_python_record(
            record_name, placed, record_size, charset=charset, endian=endian
        )
    return emit_java_record(
        record_name, placed, record_size, charset=charset, endian=endian
    )


def generate_schema_from_source(
    source: str,
    *,
    fmt: SchemaFormat,
    record: str | None = None,
    view: str | None = None,
    charset: Charset = Charset.ASCII,
    endian: Endian = Endian.AUTO,
    table_name: str | None = None,
    compact: bool = False,
    copybook_paths: list[str] | None = None,
    warnings_out: list[str] | None = None,
) -> str:
    """Parse a copybook (or COBOL source) and emit *fmt* for *record* / *view*."""
    records = parse_copybook_records(
        source, copybook_paths=copybook_paths, warnings=warnings_out
    )
    chosen = (
        select_record(records, record)
        if record is not None
        else first_generatable_record(records, DataGeneratorOptions())
    )
    views = build_record_views(chosen)
    selected_view = views.get(view)
    if selected_view is None:
        available = ", ".join(views.names)
        raise CopybookLayoutError(
            f"Unknown view {view!r} for record {views.record_name} (available: {available})"
        )
    return generate_schema_from_view(
        selected_view,
        fmt=fmt,
        charset=charset,
        endian=endian,
        table_name=table_name,
        compact=compact,
    )
