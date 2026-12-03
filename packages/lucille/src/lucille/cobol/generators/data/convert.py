"""Bidirectional copybook-driven data conversion (record <-> csv / json / jsonl).

Wraps :class:`RecordDecoder` and :func:`encode_record` into a single
conversion pipeline with optional PII masking and a structured per-field
error report. Pure stdlib, zero runtime dependencies.
"""

from __future__ import annotations

import csv
import io
import json
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any

from ...layout.errors import CopybookLayoutError
from ...layout.fields import FieldCategory, FieldSpec
from .decoding import RecordDecoder, RecordDecodingError
from .encoding import EncodingOptions, RecordEncodingError, encode_record
from .masking import mask_record_dicts


class ConvertFormat(StrEnum):
    """Supported input and output data formats for ``lu cobol convert``."""

    RECORD = "record"
    CSV = "csv"
    JSON = "json"
    JSONL = "jsonl"


class ConversionError(CopybookLayoutError):
    """Raised when input cannot be parsed as the requested format."""


_EXTENSION_MAP: dict[str, ConvertFormat] = {
    ".csv": ConvertFormat.CSV,
    ".json": ConvertFormat.JSON,
    ".jsonl": ConvertFormat.JSONL,
    ".ndjson": ConvertFormat.JSONL,
    ".dat": ConvertFormat.RECORD,
    ".bin": ConvertFormat.RECORD,
    ".rec": ConvertFormat.RECORD,
    ".ebcdic": ConvertFormat.RECORD,
    ".ebc": ConvertFormat.RECORD,
    ".fb": ConvertFormat.RECORD,
    ".vb": ConvertFormat.RECORD,
}


def infer_format(path: str | Path) -> ConvertFormat | None:
    """Infer :class:`ConvertFormat` from *path*'s suffix, or ``None``."""
    return _EXTENSION_MAP.get(Path(path).suffix.lower())


@dataclass(frozen=True)
class FieldConversionError:
    """One decode or encode failure recorded during conversion."""

    record_index: int
    field: str
    message: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "record_index": self.record_index,
            "field": self.field,
            "message": self.message,
        }


@dataclass
class ConversionReport:
    """Structured summary of a conversion run."""

    source_format: str
    target_format: str
    record_name: str
    view: str
    records_read: int = 0
    records_written: int = 0
    trailing_bytes: int = 0
    masked_fields: dict[str, str] = field(default_factory=dict)
    errors: list[FieldConversionError] = field(default_factory=list)
    caveats: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors and self.trailing_bytes == 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "source_format": self.source_format,
            "target_format": self.target_format,
            "record_name": self.record_name,
            "view": self.view,
            "records_read": self.records_read,
            "records_written": self.records_written,
            "trailing_bytes": self.trailing_bytes,
            "masked_fields": dict(self.masked_fields),
            "error_count": len(self.errors),
            "errors": [e.to_dict() for e in self.errors],
            "caveats": list(self.caveats),
        }


def _read_csv_rows(raw: bytes) -> list[dict[str, str]]:
    text = raw.decode("utf-8-sig")
    reader = csv.DictReader(io.StringIO(text))
    if reader.fieldnames is None:
        return []
    return [
        {k: (v if v is not None else "") for k, v in row.items() if k is not None}
        for row in reader
    ]


def _read_json_rows(raw: bytes) -> list[dict[str, str]]:
    try:
        parsed = json.loads(raw.decode("utf-8-sig"))
    except json.JSONDecodeError as exc:
        raise ConversionError(f"Invalid JSON input: {exc}") from exc
    if isinstance(parsed, dict) and isinstance(parsed.get("records"), list):
        items = parsed["records"]
    elif isinstance(parsed, list):
        items = parsed
    else:
        raise ConversionError(
            "JSON input must be a list of objects or an object with a 'records' list"
        )
    rows: list[dict[str, str]] = []
    for idx, entry in enumerate(items):
        if not isinstance(entry, dict):
            raise ConversionError(f"JSON record {idx} is not an object")
        rows.append({str(k): "" if v is None else str(v) for k, v in entry.items()})
    return rows


def _read_jsonl_rows(raw: bytes) -> list[dict[str, str]]:
    text = raw.decode("utf-8-sig")
    rows: list[dict[str, str]] = []
    for line_no, line in enumerate(text.splitlines(), start=1):
        stripped = line.strip()
        if not stripped:
            continue
        try:
            obj = json.loads(stripped)
        except json.JSONDecodeError as exc:
            raise ConversionError(f"Invalid JSONL on line {line_no}: {exc}") from exc
        if not isinstance(obj, dict):
            raise ConversionError(f"JSONL line {line_no} is not an object")
        rows.append({str(k): "" if v is None else str(v) for k, v in obj.items()})
    return rows


def _read_record_rows(
    decoder: RecordDecoder,
    raw: bytes,
    *,
    view: str | None,
    in_opts: EncodingOptions,
    errors: list[FieldConversionError],
    caveats: list[str],
) -> tuple[list[dict[str, str]], int]:
    decoded = decoder.decode_bytes(raw, view=view, opts=in_opts)
    caveats.extend(decoded.caveats)
    rows: list[dict[str, str]] = []
    for rec in decoded.records:
        row: dict[str, str] = {}
        for fld in rec.fields:
            row[fld.name] = fld.value
            if fld.error:
                errors.append(
                    FieldConversionError(
                        record_index=rec.index,
                        field=fld.name,
                        message=fld.error,
                    )
                )
        rows.append(row)
    return rows, len(decoded.trailing)


def _default_cell(spec: FieldSpec) -> str:
    if spec.is_filler:
        return ""
    if spec.category in (FieldCategory.NUMERIC, FieldCategory.FLOAT):
        return "0"
    return ""


def _lookup_cell(
    row: dict[str, str], upper_map: dict[str, str], spec: FieldSpec
) -> str:
    if spec.column in row:
        return row[spec.column]
    for candidate in (spec.column, spec.name, spec.qualified_name):
        key = candidate.upper()
        if key in upper_map:
            return upper_map[key]
    return _default_cell(spec)


def _encode_rows(
    specs: list[FieldSpec],
    rows: list[dict[str, str]],
    out_opts: EncodingOptions,
    *,
    pad_to: int | None,
    errors: list[FieldConversionError],
) -> tuple[bytes, int]:
    chunks: list[bytes] = []
    written = 0
    for idx, row in enumerate(rows):
        upper_map = {k.upper(): v for k, v in row.items()}
        cells = [_lookup_cell(row, upper_map, spec) for spec in specs]
        try:
            chunks.append(encode_record(specs, cells, out_opts, pad_to=pad_to))
            written += 1
        except RecordEncodingError as exc:
            errors.append(
                FieldConversionError(
                    record_index=idx,
                    field="(record)",
                    message=str(exc),
                )
            )
    sep = out_opts.record_separator
    if sep and chunks:
        return sep.join(chunks) + sep, written
    return b"".join(chunks), written


def _serialize_csv(columns: list[str], rows: list[dict[str, str]]) -> bytes:
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=columns, extrasaction="ignore")
    writer.writeheader()
    for row in rows:
        writer.writerow({col: row.get(col, "") for col in columns})
    return buf.getvalue().encode("utf-8")


def _serialize_json(
    columns: list[str], rows: list[dict[str, str]], *, compact: bool
) -> bytes:
    ordered = [{col: row.get(col, "") for col in columns} for row in rows]
    text = json.dumps(ordered, indent=None if compact else 2) + "\n"
    return text.encode("utf-8")


def _serialize_jsonl(columns: list[str], rows: list[dict[str, str]]) -> bytes:
    lines = [
        json.dumps({col: row.get(col, "") for col in columns}, separators=(",", ":"))
        for row in rows
    ]
    return ("\n".join(lines) + ("\n" if lines else "")).encode("utf-8")


def _read_input_rows(
    decoder: RecordDecoder,
    raw: bytes,
    source_format: ConvertFormat,
    *,
    view: str | None,
    in_opts: EncodingOptions,
    errors: list[FieldConversionError],
    caveats: list[str],
) -> tuple[list[dict[str, str]], int]:
    if source_format is ConvertFormat.RECORD:
        return _read_record_rows(
            decoder, raw, view=view, in_opts=in_opts, errors=errors, caveats=caveats
        )
    if source_format is ConvertFormat.CSV:
        return _read_csv_rows(raw), 0
    if source_format is ConvertFormat.JSON:
        return _read_json_rows(raw), 0
    return _read_jsonl_rows(raw), 0


def convert_bytes(
    decoder: RecordDecoder,
    raw: bytes,
    *,
    source_format: ConvertFormat,
    target_format: ConvertFormat,
    view: str | None = None,
    in_opts: EncodingOptions | None = None,
    out_opts: EncodingOptions | None = None,
    mask_pii: bool = False,
    compact: bool = False,
) -> tuple[bytes, ConversionReport]:
    """Convert *raw* bytes from *source_format* to *target_format*."""
    chosen = decoder.resolve_view(view)
    specs = [pf.spec for pf in chosen.fields]
    columns = [spec.column for spec in specs if not spec.is_filler]
    effective_in = in_opts or decoder.options
    effective_out = out_opts or decoder.options
    errors: list[FieldConversionError] = []
    caveats: list[str] = []

    try:
        rows, trailing = _read_input_rows(
            decoder,
            raw,
            source_format,
            view=view,
            in_opts=effective_in,
            errors=errors,
            caveats=caveats,
        )
    except RecordDecodingError as exc:
        raise ConversionError(str(exc)) from exc

    masked_map: dict[str, str] = {}
    if mask_pii:
        rows, masked_map = mask_record_dicts(specs, rows)

    if target_format is ConvertFormat.RECORD:
        out_bytes, written = _encode_rows(
            specs, rows, effective_out, pad_to=decoder.record_length, errors=errors
        )
    elif target_format is ConvertFormat.CSV:
        out_bytes, written = _serialize_csv(columns, rows), len(rows)
    elif target_format is ConvertFormat.JSON:
        out_bytes, written = (
            _serialize_json(columns, rows, compact=compact),
            len(rows),
        )
    else:
        out_bytes, written = _serialize_jsonl(columns, rows), len(rows)

    report = ConversionReport(
        source_format=source_format.value,
        target_format=target_format.value,
        record_name=decoder.views.record_name,
        view=chosen.name,
        records_read=len(rows),
        records_written=written,
        trailing_bytes=trailing,
        masked_fields=masked_map,
        errors=errors,
        caveats=caveats,
    )
    return out_bytes, report
