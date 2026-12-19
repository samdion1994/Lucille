"""Bidirectional copybook-driven data conversion (record <-> csv / json / jsonl).

Wraps :class:`RecordDecoder` and :func:`encode_record` into a single
conversion pipeline with optional PII masking and a structured per-field
error report. Pure stdlib, zero runtime dependencies.
"""

from __future__ import annotations

import csv
import dataclasses
import io
import json
import math
import struct
from dataclasses import dataclass, field
from decimal import Context, Decimal, InvalidOperation
from enum import StrEnum
from pathlib import Path
from typing import Any

from lucille.core.lines import split_source_lines

from ..._storage import BINARY_USAGES, PACKED_USAGES, SINGLE_FLOAT_USAGES
from ...layout.errors import CopybookLayoutError
from ...layout.fields import (
    FieldCategory,
    FieldSpec,
    is_initial_value,
    present_indexes,
)
from .decoding import RecordDecoder, RecordDecodingError
from .editing import float_mantissa_digits
from .encoding import (
    EBCDIC_CODEC,
    Charset,
    EncodingOptions,
    RecordEncodingError,
    RecordFormat,
    _normalized_usage,
    encode_record,
    record_length,
)
from .masking import (
    classify_view_fields,
    digits_only_fields,
    mask_record_dicts,
    packed_overlay_fields,
)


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
    #: Fields the input gives no value (no column, a blank number): written
    #: as zero or spaces. Not errors (a partial input is allowed), but
    #: ``--strict`` refuses them: a renamed column would zero every record.
    absent: list[FieldConversionError] = field(default_factory=list)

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
            "absent": [e.to_dict() for e in self.absent],
        }


def _read_csv_rows(
    text: str, errors: list[FieldConversionError] | None = None
) -> list[dict[str, str]]:
    try:
        return _csv_rows(text, errors if errors is not None else [])
    except csv.Error as exc:
        raise ConversionError(f"the CSV cannot be read: {exc}") from exc


_EXTRA = "\x00extra"
#: Ends the error of a CSV row left out, so it still counts as read.
_NOT_WRITTEN = "record not written"
_SHORT = "\x00short"


def _csv_rows(text: str, errors: list[FieldConversionError]) -> list[dict[str, str]]:
    """The CSV's rows by header name. A row with more cells than the header
    (an unquoted comma: ``SMITH, JOHN``) is an error and is not written, so
    no cell is lost unseen; one with fewer is an error too, its missing
    fields written as their defaults."""
    # newline="": the csv module reads CR-only, LF and CRLF line ends itself
    reader = csv.DictReader(
        io.StringIO(text, newline=""), restkey=_EXTRA, restval=_SHORT
    )
    if reader.fieldnames is None:
        return []
    seen: set[str] = set()
    for name in reader.fieldnames:
        if name.upper() in seen:
            raise ConversionError(
                f"column {name!r} appears twice in the CSV header: one value "
                f"would be lost; name each field by its column (qualified "
                f"name)"
            )
        seen.add(name.upper())
    width = len(reader.fieldnames)
    rows: list[dict[str, str]] = []
    for row in reader:
        extra = row.pop(_EXTRA, None)
        index = len(rows)
        if extra:
            errors.append(
                FieldConversionError(
                    record_index=index,
                    field="(row)",
                    message=(
                        f"CSV line {reader.line_num} has {width + len(extra)} "
                        f"cells and the header names {width}: a value holding "
                        f"a comma must be quoted; {_NOT_WRITTEN}"
                    ),
                )
            )
            continue
        missing = [k for k, v in row.items() if v is _SHORT]
        if missing:
            errors.append(
                FieldConversionError(
                    record_index=index,
                    field="(row)",
                    message=(
                        f"CSV line {reader.line_num} has {width - len(missing)} "
                        f"cells and the header names {width}: "
                        f"{', '.join(missing)} written as default values"
                    ),
                )
            )
        rows.append(
            {
                k: ("" if v is None or v is _SHORT else v)
                for k, v in row.items()
                if k is not None
            }
        )
    return rows


def _read_json_rows(text: str) -> list[dict[str, str]]:
    try:
        parsed = json.loads(text, parse_float=str)
    except json.JSONDecodeError as exc:
        raise ConversionError(f"Invalid JSON input: {exc}") from exc
    if isinstance(parsed, dict) and isinstance(parsed.get("records"), list):
        items = parsed["records"]
    elif isinstance(parsed, dict) and isinstance(parsed.get("rows"), list):
        items = parsed["rows"]  # generate data --format json
    elif isinstance(parsed, list):
        items = parsed
    else:
        raise ConversionError(
            "JSON input must be a list of objects or an object with a "
            "'records' (or 'rows') list"
        )
    rows: list[dict[str, str]] = []
    for idx, entry in enumerate(items):
        if not isinstance(entry, dict):
            raise ConversionError(f"JSON record {idx} is not an object")
        rows.append(_json_row(entry, f"JSON record {idx}"))
    return rows


def _json_row(entry: dict[str, Any], where: str) -> dict[str, str]:
    """A JSON object's values as cells: a number is its token as written
    (``parse_float=str``: every digit kept, and an exponent only when the
    file wrote one, so `0.0000001` is no `1E-7`); true/false, a list or an
    object is no field value and is refused."""
    row: dict[str, str] = {}
    for key, value in entry.items():
        if isinstance(value, bool | list | dict):
            kind = "a boolean" if isinstance(value, bool) else type(value).__name__
            raise ConversionError(
                f"{where}: {key!r} holds {kind}, which is no field value "
                f"(give a string or a number; a table's occurrences are "
                f"columns of their own)"
            )
        row[str(key)] = "" if value is None else str(value)
    return row


def _read_jsonl_rows(text: str) -> list[dict[str, str]]:
    rows: list[dict[str, str]] = []
    for line_no, line in enumerate(split_source_lines(text), start=1):
        stripped = line.strip()
        if not stripped:
            continue
        try:
            obj = json.loads(stripped, parse_float=str)
        except json.JSONDecodeError as exc:
            raise ConversionError(f"Invalid JSONL on line {line_no}: {exc}") from exc
        if not isinstance(obj, dict):
            raise ConversionError(f"JSONL line {line_no} is not an object")
        rows.append(_json_row(obj, f"JSONL line {line_no}"))
    return rows


def _read_record_rows(
    decoder: RecordDecoder,
    raw: bytes,
    *,
    view: str | None,
    in_opts: EncodingOptions,
    errors: list[FieldConversionError],
    caveats: list[str],
    masked_cols: dict[str, str],
    kept: list[dict[str, _Kept]] | None = None,
) -> tuple[list[dict[str, str]], list[int | None], int]:
    decoded = decoder.decode_bytes(raw, view=view, opts=in_opts)
    caveats.extend(decoded.caveats)
    rows: list[dict[str, str]] = []
    lengths: list[int | None] = []
    placed = decoder.resolve_view(view).fields
    fillers = {pf.spec.column for pf in placed if pf.spec.is_filler}
    static = {pf.spec.column: pf.offset for pf in placed}
    lost: dict[str, int] = {}
    for rec in decoded.records:
        row: dict[str, str] = {}
        undecoded: dict[str, _Kept] = {}
        for fld in rec.fields:
            _count_lost_bytes(fld, fld.name in fillers, in_opts, lost)
            row[fld.name] = fld.value
            if fld.error and fld.raw and not fld.value:
                undecoded[fld.name] = _Kept(
                    fld.offset,
                    bytes(fld.raw),
                    fld.usage == "DISPLAY",
                    static.get(fld.name),
                )
            if fld.error:
                cat = masked_cols.get(fld.name)
                msg = f"redacted decode error ({cat})" if cat else fld.error
                errors.append(
                    FieldConversionError(
                        record_index=rec.index,
                        field=fld.name,
                        message=msg,
                    )
                )
        for rec_err in rec.record_errors:
            errors.append(
                FieldConversionError(
                    record_index=rec.index,
                    field="(record)",
                    message=rec_err,
                )
            )
        rows.append(row)
        if kept is not None:
            kept.append(undecoded)
        if rec.rdw is not None or decoder.varying is not None:
            lengths.append(len(rec.raw))
        else:
            lengths.append(None)
    caveats.extend(_lost_caveats(lost))
    if decoded.trailing:
        size = decoder.record_length
        caveats.append(
            f"{len(decoded.trailing)} byte(s) after the last whole record were "
            f"not converted"
            + (f" (a record is {size} bytes)" if size else "")
            + ": is the copybook or the record length (LRECL) right?"
        )
    return rows, lengths, len(decoded.trailing)


@dataclass(frozen=True)
class _Kept:
    """A number a record-to-record conversion could not decode: its bytes,
    copied into the output record as they are (DISPLAY ones in the output
    code page), not the zero an empty cell would write."""

    offset: int
    raw: bytes
    display: bool
    # the view's static offset: where a FIXED output record (every ODO
    # occurrence present) puts the field; ``offset`` is where it was read
    static_offset: int | None = None

    def output_offset(self, varying: bool) -> int:
        """Where the field sits in the output record: as read for a
        VARIABLE record (the same occurrences), the static place for FIXED."""
        if varying or self.static_offset is None:
            return self.offset
        return self.static_offset

    def output_bytes(
        self, in_opts: EncodingOptions, out_opts: EncodingOptions
    ) -> bytes:
        if not self.display or in_opts.charset is out_opts.charset:
            return self.raw
        codecs = {Charset.EBCDIC: EBCDIC_CODEC}
        text = self.raw.decode(codecs.get(in_opts.charset, "latin-1"))
        return text.encode(codecs.get(out_opts.charset, "latin-1"), errors="replace")


def _splice_kept(
    chunk: bytes,
    kept: dict[str, _Kept],
    prefix: int,
    in_opts: EncodingOptions,
    out_opts: EncodingOptions,
    *,
    varying: bool,
) -> bytes:
    """*chunk* (one encoded record, *prefix* bytes of RDW first) with each
    undecodable number's own bytes put back at the field's output place
    (*varying*: the output drops unused ODO occurrences, with an RDW or
    without one)."""
    out = bytearray(chunk)
    for item in kept.values():
        data = item.output_bytes(in_opts, out_opts)
        start = prefix + item.output_offset(varying=varying)
        if start + len(data) <= len(out):
            out[start : start + len(data)] = data
    return bytes(out)


def _count_lost_bytes(
    fld: Any, filler: bool, opts: EncodingOptions, lost: dict[str, int]
) -> None:
    """Count a field whose bytes the text output cannot give back: a FILLER
    that is not spaces (FILLER is no column) or text ending in LOW-VALUES
    (read as blanks, written back as spaces; a X'00' inside a value stays a
    NUL character and comes back as it was)."""
    raw = bytes(getattr(fld, "raw", b"") or b"")
    if not raw:
        return
    if filler:
        if raw.count(opts.space) != len(raw):
            lost["filler"] = lost.get("filler", 0) + 1
        return
    category = getattr(fld, "category", None)
    text = category in (FieldCategory.ALPHANUMERIC, FieldCategory.ALPHABETIC)
    # the decoder strips the trailing blanks and NULs together: a NUL there
    # (A, NUL, space) comes back a space; one inside the value stays
    padding = raw[len(raw.rstrip(bytes((0, opts.space)))) :]
    if text and b"\x00" in padding:
        lost["low-values"] = lost.get("low-values", 0) + 1


def _lost_caveats(lost: dict[str, int]) -> list[str]:
    out: list[str] = []
    if lost.get("filler"):
        out.append(
            f"{lost['filler']} FILLER value(s) are not spaces: FILLER is not a "
            f"column, so converting the output back to a record writes spaces "
            f"there"
        )
    if lost.get("low-values"):
        out.append(
            f"{lost['low-values']} text value(s) end in LOW-VALUES (X'00'), read "
            f"as blanks: converting the output back to a record writes spaces "
            f"there (a X'00' inside a value is kept as a NUL character)"
        )
    return out


def _default_cell(spec: FieldSpec) -> str:
    if spec.is_filler:
        return ""
    if spec.category in (FieldCategory.NUMERIC, FieldCategory.FLOAT):
        return "0"
    return ""


def _lookup_cell(
    row: dict[str, str],
    upper_map: dict[str, str],
    spec: FieldSpec,
    *,
    default: str | None = None,
) -> str:
    if spec.column in row:
        return row[spec.column]
    for candidate in (spec.column, spec.name, spec.qualified_name, _path_column(spec)):
        key = candidate.upper()
        if key in upper_map:
            return upper_map[key]
    return _default_cell(spec) if default is None else default


def _canonicalize_rows(
    specs: list[FieldSpec], rows: list[dict[str, str]]
) -> list[dict[str, str]]:
    """Resolve input field aliases into canonical ``spec.column`` keys once.

    Exact-column keys win over case-insensitive / short-name / qualified-name
    aliases so masking, record encoding, and text serialization all see the
    exact same values.
    """
    targets = _column_targets([spec for spec in specs if not spec.is_filler])
    out: list[dict[str, str]] = []
    for row in rows:
        canonical: dict[str, str] = {}
        ranks: dict[str, int] = {}
        for key, value in row.items():
            column, is_exact = targets.get(key.upper(), (None, False))
            if column is None:
                continue
            # the column's own spelling wins, then it in another case, then
            # an alias of it, whatever order the input gives them in
            rank = (2 if key == column else 1) if is_exact else 0
            if rank < ranks.get(column, -1):
                continue
            ranks[column] = rank
            canonical[column] = value
        out.append(canonical)
    return out


def _path_column(spec: FieldSpec) -> str:
    """*spec*'s column as ``generate data --header-style path`` names it:
    the qualified name with the occurrence (``O-REC.O-TAB.O-CODE(1)``)."""
    suffix = spec.column[len(spec.name) :] if spec.column.startswith(spec.name) else ""
    return f"{spec.qualified_name}{suffix}"


def _column_targets(specs: list[FieldSpec]) -> dict[str, tuple[str, bool]]:
    """Input column (upper case) -> (the field column it fills, whether it
    is that column's own name). An alias (a field's short or qualified
    name) counts only when one field has it."""
    exact = {spec.column.upper(): spec.column for spec in specs}
    aliases: dict[str, set[str]] = {}
    for spec in specs:
        for name in (spec.name, spec.qualified_name, _path_column(spec)):
            aliases.setdefault(name.upper(), set()).add(spec.column)
    out = {
        name: (next(iter(columns)), False)
        for name, columns in aliases.items()
        if len(columns) == 1
    }
    out.update({name: (column, True) for name, column in exact.items()})
    return out


def _ambiguous_columns(
    specs: list[FieldSpec], rows: list[dict[str, str]]
) -> list[tuple[int, str, list[str]]]:
    """(first record, column, fields) for each input column that is a short
    name several fields share and no field's own column: it would fill one
    of them by chance."""
    fields = [spec for spec in specs if not spec.is_filler]
    exact = {spec.column.upper() for spec in fields}
    found: dict[str, tuple[int, list[str]]] = {}
    checked: set[str] = set()  # each column looked up once, not once a row
    for idx, row in enumerate(rows):
        for key in row:
            if key in checked:
                continue
            checked.add(key)
            upper = key.upper()
            if upper in exact:
                continue
            named = [
                s.column
                for s in fields
                if upper in (s.name.upper(), s.qualified_name.upper())
            ]
            if len(named) > 1:
                found[key] = (idx, named)
    return [(idx, key, named) for key, (idx, named) in found.items()]


def _unknown_columns(
    specs: list[FieldSpec], rows: list[dict[str, str]]
) -> list[tuple[int, str]]:
    """(first record, column) for each input column that names no field:
    its values would be dropped and the field written blank."""
    known: set[str] = set()
    for spec in specs:
        known.update(
            name.upper()
            for name in (
                spec.column,
                spec.name,
                spec.qualified_name,
                _path_column(spec),
            )
        )
    found: dict[str, int] = {}
    for idx, row in enumerate(rows):
        for key in row:
            if key.upper() not in known and key not in found:
                found[key] = idx
    return [(idx, key) for key, idx in found.items()]


#: The default `_absent_values` gives `_lookup_cell`: no cell at all.
_NO_CELL = "\x00absent"


def _absent_values(
    specs: list[FieldSpec], rows: list[dict[str, str]]
) -> list[tuple[int, str, str]]:
    """(first record, field, why) for each field the input gives no value
    in a record: no column (key) for it, or for a number a blank cell or a
    JSON null. It is written as zero or spaces, which a column renamed in
    the spreadsheet would make of every record; ``--strict`` refuses it.
    The records are still written. An occurrence of an OCCURS DEPENDING ON
    table past the count its counter holds is left out: the input gives
    only the occurrences the record has."""
    found: dict[str, tuple[int, str, str]] = {}
    odo = any(spec.odo_controls for spec in specs)
    for idx, row in enumerate(rows):
        upper = {key.upper(): value for key, value in row.items()}
        present = (
            set(present_indexes(specs, [_lookup_cell(row, upper, s) for s in specs]))
            if odo
            else None
        )
        for index, spec in enumerate(specs):
            if spec.is_filler or spec.column in found:
                continue
            if present is not None and index not in present:
                continue
            # the cell conversion takes (`_lookup_cell`: the exact column
            # first), None when the input has none
            cell = _lookup_cell(row, upper, spec, default=_NO_CELL)
            if cell is _NO_CELL:
                why = f"no column {spec.column!r}: written as {_blank_word(spec)}"
            elif (cell is None or not str(cell).strip()) and (
                _is_fixed_point(spec) or spec.category is FieldCategory.FLOAT
            ):
                why = f"no number for {spec.column!r}: written as zero"
            else:
                continue
            found[spec.column] = (idx, spec.column, why)
    return sorted(found.values())


def _blank_word(spec: FieldSpec) -> str:
    return "zero" if _default_cell(spec) == "0" else "spaces"


def _odo_errors(
    specs: list[FieldSpec], rows: list[dict[str, str]]
) -> list[FieldConversionError]:
    """An OCCURS DEPENDING ON counter outside its table's bounds, for a
    text-to-text conversion (a record would refuse it)."""
    out = []
    for idx, row in enumerate(rows):
        for spec in specs:
            bounds = spec.odo_counter_bounds
            cell = row.get(spec.column, "").strip()
            if bounds is None or not cell:
                continue
            try:
                value = Decimal(cell)
            except (InvalidOperation, ValueError):
                continue
            if not value.is_finite() or not bounds[0] <= value <= bounds[1]:
                out.append(
                    FieldConversionError(
                        record_index=idx,
                        field=spec.column,
                        message=(
                            f"value {cell!r} is outside OCCURS {bounds[0]} TO "
                            f"{bounds[1]}, the table this field counts"
                        ),
                    )
                )
    return out


def _is_fixed_point(spec: FieldSpec) -> bool:
    """Zoned, packed or binary: a field whose bytes are digits of a number."""
    if spec.is_filler or spec.category is not FieldCategory.NUMERIC:
        return False
    usage = _normalized_usage(spec)
    return usage in PACKED_USAGES or usage in BINARY_USAGES or usage == "DISPLAY"


def _cell_number(text: str) -> Decimal | str:
    """The number a non-blank cell holds, or why it holds none."""
    if not text.isascii():
        # Decimal reads any script's digits (Arabic-Indic ١٢٣ is 123): in a
        # file meant for a mainframe that is a mistake, not a number.
        return "is not a number (it holds characters other than ASCII)"
    if "_" in text:
        # Python's Decimal reads `1_0` as 10; no COBOL number has one.
        return "is not a number (it holds an underscore)"
    if "e" in text.lower():
        # Decimal reads `4.11111E+15`: a spreadsheet's display of a number
        # it has already rounded (a card number's last digits are gone).
        return (
            "is in scientific notation (a spreadsheet shows a long number so "
            "once it has rounded it); write the digits out"
        )
    try:
        value = Decimal(text)
    except (InvalidOperation, ValueError):
        return "is not a number"
    return value if value.is_finite() else "is not a number"


def _numeric_misfit(spec: FieldSpec, cell: str) -> str | None:
    """Why *cell* cannot be stored in *spec* as the number it says, or None.

    `encode_record` follows a COBOL MOVE (a non-number becomes zero, extra
    high-order digits and the sign of an unsigned field are dropped), which
    suits generated data. A file someone converts must hold the values of
    its input, so `convert` refuses the record. A blank cell is zero, as
    it is for a field the input leaves out.
    """
    if is_initial_value(cell) or not _is_fixed_point(spec):
        return None
    text = (cell or "").strip()
    if not text:
        return None
    value = _cell_number(text)
    if isinstance(value, str):
        return value
    if value < 0 and not spec.is_signed:
        return "is negative and the field is unsigned"
    bounds = spec.odo_counter_bounds
    if bounds is not None and not bounds[0] <= value <= bounds[1]:
        return (
            f"is outside OCCURS {bounds[0]} TO {bounds[1]}, the table this field counts"
        )
    if spec.scaling_positions:
        # copy_abs: abs() rounds to the decimal context (28 digits)
        return _scaled_misfit(spec, value.copy_abs())
    # A binary field holds what its bytes hold (S9(4) COMP takes -32768);
    # `encode_record` refuses a value past them.
    binary = _normalized_usage(spec) in BINARY_USAGES
    if not binary and value != 0 and value.adjusted() >= spec.integer_digits:
        return f"has more than {spec.integer_digits} digit(s) before the point"
    # Read off the digits themselves: arithmetic would round a long cell
    # to the decimal context and hide what does not fit.
    _, digits, exponent = value.as_tuple()
    significant = len(digits)
    while significant and digits[significant - 1] == 0:
        significant -= 1
    places = -(int(exponent) + len(digits) - significant)
    if significant and places > spec.decimal_digits:
        return f"has more than {spec.decimal_digits} decimal place(s)"
    if binary:
        return _binary_misfit(spec, value)
    return None


def _binary_misfit(spec: FieldSpec, value: Decimal) -> str | None:
    """Why *value* does not fit the native storage width of a binary field
    (COMP/COMP-4/COMP-5): its two's-complement bytes are the bound."""
    usage = _normalized_usage(spec)
    if usage not in BINARY_USAGES or spec.storage_size <= 0:
        return None
    bits = spec.storage_size * 8
    if spec.is_signed:
        low, high = -(1 << (bits - 1)), (1 << (bits - 1)) - 1
    else:
        low, high = 0, (1 << bits) - 1
    scale = spec.decimal_digits
    low_value = Decimal(f"{low}e-{scale}") if scale else Decimal(low)
    high_value = Decimal(f"{high}e-{scale}") if scale else Decimal(high)
    if low_value <= value <= high_value:
        return None
    return f"does not fit {spec.storage_size} bytes of {usage}"


def _float_misfit(spec: FieldSpec, cell: str) -> str | None:
    """Why *cell* cannot be stored in COMP-1/COMP-2 *spec*, or None: a blank
    cell is zero, scientific notation is a float's own rendering."""
    if spec.is_filler or spec.category is not FieldCategory.FLOAT:
        return None
    if is_initial_value(cell):
        return None
    text = (cell or "").strip()
    if not text:
        return None
    if not text.isascii():
        return "is not a number (it holds characters other than ASCII)"
    if "_" in text:
        return "is not a number (it holds an underscore)"
    try:
        value = float(text)
    except ValueError:
        return "is not a number"
    if not math.isfinite(value):
        return "is not a finite number"
    usage = _normalized_usage(spec)
    if usage in SINGLE_FLOAT_USAGES:
        try:
            struct.pack("<f", value)
        except OverflowError:
            return f"is out of range for {usage}"
    return None


def _scaled_misfit(spec: FieldSpec, magnitude: Decimal) -> str | None:
    """Why a value cannot sit in a field with P positions (trailing ones
    drop low-order digits, leading ones keep the first places zero)."""
    if spec.scaling_positions > 0:
        return _trailing_p_misfit(spec, magnitude)
    if magnitude >= Decimal(10) ** spec.scaling_positions:
        return (
            f"is not below {Decimal(10) ** spec.scaling_positions}: the field's "
            f"first {-spec.scaling_positions} decimal place(s) are always zero"
        )
    places = -spec.scaling_positions + spec.stored_digits
    if magnitude and _decimal_places(magnitude) > places:
        return f"has more than {places} decimal place(s)"
    return None


def _decimal_places(value: Decimal) -> int:
    """How many decimal places *value* has, trailing zeros left out, read
    off its digits (``normalize`` would round past 28 digits)."""
    _, digits, exponent = value.as_tuple()
    significant = len(digits)
    while significant and digits[significant - 1] == 0:
        significant -= 1
    return max(0, -(int(exponent) + len(digits) - significant))


def _significant_digits(value: Decimal) -> int:
    """How many digits *value* has from its first non-zero digit to its last,
    read off its digits (``normalize`` would round past 28 digits)."""
    digits = value.as_tuple().digits
    first = next((i for i, d in enumerate(digits) if d), len(digits))
    last = len(digits)
    while last > first and digits[last - 1] == 0:
        last -= 1
    return last - first


def _trailing_p_misfit(spec: FieldSpec, magnitude: Decimal) -> str | None:
    """Why a value cannot sit in a field with trailing P positions, which
    stores only its high-order digits (``9(3)PP`` holds 12300, not 12345)."""
    # Read off the digits, not % and /: those round past 28 digits and
    # raise InvalidOperation on a long value.
    unit = Decimal(10) ** spec.scaling_positions
    if not magnitude:
        return None
    exact = Context(prec=len(magnitude.as_tuple().digits) + 1)
    _, digits, exponent = magnitude.normalize(exact).as_tuple()
    if int(exponent) < spec.scaling_positions:
        return f"is not a whole multiple of {unit}, which the field's P positions need"
    if len(digits) + int(exponent) - spec.scaling_positions > spec.stored_digits:
        return f"has more than {spec.stored_digits} digit(s) before the P positions"
    return None


def _edited_misfit(spec: FieldSpec, cell: str) -> str | None:
    """Why *cell* cannot be shown by numeric-edited field *spec* as the
    number it says (an edited MOVE drops high-order digits, decimals and,
    with no sign symbol, the sign), or None."""
    if spec.is_filler or spec.category is not FieldCategory.NUMERIC_EDITED:
        return None
    text = (cell or "").strip()
    if not text or is_initial_value(cell):
        return None
    value = _cell_number(text)
    if isinstance(value, str):
        return value
    if value < 0 and not spec.is_signed:
        return "is negative and the picture has no sign symbol"
    if spec.scaling_positions:
        return _scaled_misfit(spec, value.copy_abs())
    mantissa = float_mantissa_digits(
        spec.picture, decimal_point_is_comma=spec.decimal_point_is_comma
    )
    if mantissa is not None:  # external floating point: the encoder checks
        # the exponent, but cuts mantissa digits it has no room for
        if value and _significant_digits(value) > mantissa:
            return f"has more than {mantissa} significant digit(s)"
        return None
    if value != 0 and value.adjusted() >= spec.integer_digits:
        return f"has more than {spec.integer_digits} digit(s) before the point"
    if value and _decimal_places(value) > spec.decimal_digits:
        return f"has more than {spec.decimal_digits} decimal place(s)"
    return None


_TEXT_CATEGORIES = (FieldCategory.ALPHANUMERIC, FieldCategory.ALPHABETIC)


def _text_misfit(
    spec: FieldSpec, cell: str, opts: EncodingOptions, *, to_record: bool = True
) -> str | None:
    """Why *cell* cannot be stored in text field *spec* as it is, or None:
    a character the code page has no byte for, or more bytes than the
    field holds (a COBOL MOVE truncates; a converted file must not)."""
    national = spec.category is FieldCategory.NATIONAL
    if (
        spec.is_filler
        or (spec.category not in _TEXT_CATEGORIES and not national)
        or (_normalized_usage(spec) != "DISPLAY" and not national)
        or is_initial_value(cell)
        or type(cell) is not str  # a hex literal names bytes, not text
    ):
        return None
    framed_by_lines = bool(opts.record_separator) or opts.charset is not Charset.EBCDIC
    if to_record and framed_by_lines and ("\n" in cell or "\r" in cell):
        # a quoted CSV value may hold one; a line-sequential reader (or a
        # text-mode transfer of an ASCII file) splits the record there. An
        # EBCDIC record with no separator is moved as binary and keeps it.
        return "holds a line break"
    codec = EBCDIC_CODEC if opts.charset is Charset.EBCDIC else "latin-1"
    # padding is dropped on the side the field pads (JUSTIFIED RIGHT: left)
    text = cell.lstrip(" ") if spec.justified else cell.rstrip(" ")
    if spec.category is FieldCategory.ALPHABETIC and not all(
        ch.isalpha() or ch == " " for ch in text
    ):
        # PIC A holds letters and spaces only: IF ... IS ALPHABETIC fails
        return "holds a character that is not a letter or a space"
    if not to_record:
        # CSV / JSON output is UTF-8: only the length is the layout's
        room = spec.character_positions if national else spec.storage_size
        if len(text) > room:
            return f"is {len(text)} characters long and the field holds {room}"
        return None
    try:
        data = text.encode(codec)
    except UnicodeEncodeError as exc:
        return f"holds {text[exc.start]!r}, which code page {codec} has no byte for"
    # national text is written a byte a character (see `encoding`)
    room = spec.character_positions if national else spec.storage_size
    if len(data) > room:
        return f"is {len(data)} characters long and the field holds {room}"
    return None


def _row_misfits(
    specs: list[FieldSpec],
    cells: list[str],
    *,
    show_values: bool,
    opts: EncodingOptions,
    to_record: bool = True,
) -> list[tuple[str, str]]:
    """(field, message) for every cell of a row that does not fit."""
    out: list[tuple[str, str]] = []
    for spec, cell in zip(specs, cells, strict=True):
        reason = (
            _numeric_misfit(spec, cell)
            or _float_misfit(spec, cell)
            or _edited_misfit(spec, cell)
            or _text_misfit(spec, cell, opts, to_record=to_record)
        )
        if reason is None:
            continue
        shown = str(cell).strip()
        shown = shown if len(shown) <= 40 else shown[:37] + "..."
        value = f"value {shown!r} " if show_values else "value "
        out.append(
            (spec.column, f"{value}{reason} ({spec.picture}); record not written")
        )
    return out


def _encode_rows(
    specs: list[FieldSpec],
    rows: list[dict[str, str]],
    out_opts: EncodingOptions,
    *,
    pad_to: int | None,
    data_lengths: list[int | None],
    varying: Any | None,
    sanitize_errors: bool,
    errors: list[FieldConversionError],
    kept: list[dict[str, _Kept]] | None = None,
    in_opts: EncodingOptions | None = None,
) -> tuple[bytes, int]:
    chunks: list[bytes] = []
    written = 0
    default_varying_len = record_length(specs) if varying is not None else None
    for idx, row in enumerate(rows):
        upper_map = {k.upper(): v for k, v in row.items()}
        cells = [_lookup_cell(row, upper_map, spec) for spec in specs]
        rec_len = data_lengths[idx] if idx < len(data_lengths) else None
        effective_len = rec_len if rec_len is not None else default_varying_len
        misfits = _row_misfits(
            specs, cells, show_values=not sanitize_errors, opts=out_opts
        )
        if misfits:
            errors.extend(
                FieldConversionError(record_index=idx, field=name, message=msg)
                for name, msg in misfits
            )
            continue
        if (
            out_opts.resolved_format(specs, varying=effective_len is not None)
            is not RecordFormat.FIXED
        ):
            errors.extend(_past_counter(specs, cells, idx, row))
        try:
            chunk = encode_record(
                specs, cells, out_opts, data_length=effective_len, pad_to=pad_to
            )
            if kept and idx < len(kept) and kept[idx]:
                fmt = out_opts.resolved_format(specs, varying=effective_len is not None)
                prefix = 4 if fmt is RecordFormat.VARIABLE else 0
                chunk = _splice_kept(
                    chunk,
                    kept[idx],
                    prefix,
                    in_opts or out_opts,
                    out_opts,
                    varying=fmt is not RecordFormat.FIXED,
                )
            chunks.append(chunk)
            written += 1
        except RecordEncodingError as exc:
            msg = "redacted record encoding error" if sanitize_errors else str(exc)
            errors.append(
                FieldConversionError(
                    record_index=idx,
                    field="(record)",
                    message=msg,
                )
            )
    sep = out_opts.record_separator
    if sep and chunks:
        return sep.join(chunks) + sep, written
    return b"".join(chunks), written


def _past_counter(
    specs: list[FieldSpec], cells: list[str], idx: int, row: dict[str, str]
) -> list[FieldConversionError]:
    """A value the input gave (*row*, not a default filled in for an
    occurrence it left out) to an occurrence past its table's OCCURS
    DEPENDING ON counter: a variable-length record has no room for it, so
    it is lost."""
    if not any(spec.odo_controls for spec in specs):
        return []
    present = set(present_indexes(specs, cells))
    return [
        FieldConversionError(
            record_index=idx,
            field=spec.column,
            message=(
                f"value {str(cell).strip()!r} is past the count its table's "
                f"DEPENDING ON {spec.odo_controls[0].depending_on} holds; it "
                "was not written"
            ),
        )
        for index, (spec, cell) in enumerate(zip(specs, cells, strict=True))
        if spec.odo_controls
        and index not in present
        and str(row.get(spec.column, "")).strip()
    ]


def _checked_rows(
    specs: list[FieldSpec],
    rows: list[dict[str, str]],
    opts: EncodingOptions,
    *,
    sanitize_errors: bool,
    errors: list[FieldConversionError],
) -> list[dict[str, str]]:
    """The *rows* of a CSV/JSON to CSV/JSON conversion whose cells fit the
    layout, as ``--to record`` checks them; each misfit is an error and its
    row is left out, so ``--strict`` checks a hand-made file before upload."""
    kept: list[dict[str, str]] = []
    known = {(e.record_index, e.field) for e in errors}
    for idx, row in enumerate(rows):
        upper_map = {k.upper(): v for k, v in row.items()}
        cells = [_lookup_cell(row, upper_map, spec) for spec in specs]
        misfits = [
            (name, msg)
            for name, msg in _row_misfits(
                specs,
                cells,
                show_values=not sanitize_errors,
                opts=opts,
                to_record=False,
            )
            if (idx, name) not in known  # already reported (an ODO counter)
        ]
        errors.extend(
            FieldConversionError(record_index=idx, field=name, message=msg)
            for name, msg in misfits
        )
        if not misfits:
            kept.append(_normalised_row(row, specs, cells))
    return kept


def _normalised_row(
    row: dict[str, str], specs: list[FieldSpec], cells: list[str]
) -> dict[str, str]:
    """*row* with each number written as the field holds it (``+12`` is
    ``12``, `` 3.5 `` in a 9V99 is ``3.50``), as a CSV decoded from a
    record shows it; text is left as typed."""
    out = dict(row)
    for spec, cell in zip(specs, cells, strict=True):
        if spec.category is not FieldCategory.NUMERIC or not isinstance(cell, str):
            continue
        text = cell.strip()
        if not text:
            continue
        places = Decimal(1).scaleb(-spec.decimal_digits)
        try:
            number = Decimal(text).quantize(places, context=Context(prec=64))
        except InvalidOperation:
            continue  # not a number: a misfit, already reported
        # fixed point: str() gives 1E-8 for a 9V9(8), which convert refuses
        out[spec.column] = format(number, "f")
    return out


def _serialize_csv(columns: list[str], rows: list[dict[str, str]]) -> bytes:
    buf = io.StringIO()
    # LF, as generate data and decode write it (csv's default is CRLF)
    writer = csv.DictWriter(
        buf, fieldnames=columns, extrasaction="ignore", lineterminator="\n"
    )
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
    masked_cols: dict[str, str],
    kept: list[dict[str, _Kept]] | None = None,
) -> tuple[list[dict[str, str]], list[int | None], int]:
    if source_format is ConvertFormat.RECORD:
        return _read_record_rows(
            decoder,
            raw,
            view=view,
            in_opts=in_opts,
            errors=errors,
            caveats=caveats,
            masked_cols=masked_cols,
            kept=kept,
        )
    text = _input_text(raw, caveats)
    if source_format is ConvertFormat.CSV:
        return _read_csv_rows(text, errors), [], 0
    if source_format is ConvertFormat.JSON:
        return _read_json_rows(text), [], 0
    return _read_jsonl_rows(text), [], 0


def _input_text(raw: bytes, caveats: list[str]) -> str:
    """A CSV or JSON file's text: UTF-8 (a BOM allowed), else Windows-1252,
    what Excel on Windows saves (`café` as one byte E9), with a caveat
    saying so. Neither reads it: a clean error, not a traceback. A UTF-16
    file with its byte order mark (Excel's "Unicode Text", PowerShell 5's
    ``>``) is read as UTF-16."""
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        try:
            return raw.decode("utf-16")
        except UnicodeDecodeError as exc:
            raise ConversionError(f"the input is not valid UTF-16: {exc}") from exc
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        first = exc
    try:
        text = raw.decode("cp1252")
    except UnicodeDecodeError:
        raise ConversionError(
            f"the input is neither UTF-8 nor Windows-1252 text (byte "
            f"{raw[first.start]:#04x} at offset {first.start}): save it as UTF-8"
        ) from first
    caveats.append(
        "the input is not UTF-8: it was read as Windows-1252 (as Excel saves "
        f"a CSV); the first such byte is {raw[first.start]:#04x} at offset "
        f"{first.start}"
    )
    return text


def _looks_ebcdic(raw: bytes, opts: EncodingOptions) -> bool:
    """An input read as ASCII whose text bytes are EBCDIC ones (X'40' for a
    space, X'C1'.. for letters, X'F0'.. for digits) far more than ASCII
    ones: `lu testdata`'s output or a z/OS download read without
    ``--charset ebcdic``."""
    if opts.charset is Charset.EBCDIC or not raw:
        return False
    sample = raw[:65536]
    ebcdic = sum(1 for b in sample if b in _EBCDIC_TEXT)
    ascii_ = sum(1 for b in sample if b in _ASCII_TEXT)
    return ebcdic * 3 > len(sample) and ebcdic > 2 * ascii_


_EBCDIC_TEXT = frozenset(
    [
        0x40,
        *range(0xC1, 0xCA),
        *range(0xD1, 0xDA),
        *range(0xE2, 0xEA),
        *range(0xF0, 0xFA),
    ]
)
_ASCII_TEXT = frozenset(
    [0x20, *range(0x30, 0x3A), *range(0x41, 0x5B), *range(0x61, 0x7B)]
)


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
    if (
        source_format is not ConvertFormat.RECORD
        or effective_in.charset is not effective_out.charset
    ):
        # HIGH-VALUES read in one charset (or typed as ÿ in a cell) is
        # X'FF' in the other too; within one charset bytes keep their value
        effective_out = dataclasses.replace(effective_out, map_high_values=True)
    errors: list[FieldConversionError] = []
    caveats: list[str] = []
    classified = classify_view_fields(chosen, decoder.views) if mask_pii else {}
    masked_cols = {specs[idx].column: cat.value for idx, cat in classified.items()}
    record_to_record = source_format is target_format is ConvertFormat.RECORD
    # an undecodable number keeps its bytes when no masking changes the record
    kept: list[dict[str, _Kept]] | None = (
        [] if record_to_record and not mask_pii else None
    )

    if source_format is ConvertFormat.RECORD and _looks_ebcdic(raw, effective_in):
        caveats.append(
            "the input looks like EBCDIC (its text bytes are EBCDIC letters, "
            "digits and spaces) but was read as ASCII: try --charset ebcdic"
        )
    try:
        rows, data_lengths, trailing = _read_input_rows(
            decoder,
            raw,
            source_format,
            view=view,
            in_opts=effective_in,
            errors=errors,
            caveats=caveats,
            masked_cols=masked_cols,
            kept=kept,
        )
    except RecordDecodingError as exc:
        raise ConversionError(str(exc)) from exc

    absent: list[FieldConversionError] = []
    if source_format is not ConvertFormat.RECORD:
        errors.extend(
            FieldConversionError(
                record_index=idx,
                field=key,
                message=(
                    f"column {key!r} names no field of {decoder.views.record_name}; "
                    f"its values were not written"
                ),
            )
            for idx, key in _unknown_columns(specs, rows)
        )
        errors.extend(
            FieldConversionError(
                record_index=idx,
                field=key,
                message=(
                    f"column {key!r} could be any of {', '.join(named)}; its "
                    f"values were not written: name the column as the field's "
                    f"column"
                ),
            )
            for idx, key, named in _ambiguous_columns(specs, rows)
        )
        absent = [
            FieldConversionError(record_index=idx, field=name, message=message)
            for idx, name, message in _absent_values(specs, rows)
        ]
    rows = _canonicalize_rows(specs, rows)
    # a CSV row refused for extra cells was read too: the CLI fails on the
    # difference between read and written
    records_read = len(rows) + sum(
        e.field == "(row)" and e.message.endswith(_NOT_WRITTEN) for e in errors
    )

    if ConvertFormat.RECORD not in (source_format, target_format):
        errors.extend(_odo_errors(specs, rows))  # --to record checks its own
        rows = _checked_rows(
            specs,
            rows,
            effective_out,
            sanitize_errors=bool(masked_cols),
            errors=errors,
        )
    masked_map: dict[str, str] = {}
    if mask_pii:
        rows, masked_map = mask_record_dicts(
            specs,
            rows,
            classified=classified,
            digits_only=digits_only_fields(chosen, decoder.views),
            # packed bytes survive only in a record: CSV/JSON keeps text
            packed=(
                packed_overlay_fields(chosen, decoder.views)
                if target_format is ConvertFormat.RECORD
                else set()
            ),
        )

    if target_format is ConvertFormat.RECORD:
        out_bytes, written = _encode_rows(
            specs,
            rows,
            effective_out,
            pad_to=decoder.record_length,
            data_lengths=data_lengths,
            varying=decoder.varying,
            sanitize_errors=bool(masked_cols),
            errors=errors,
            kept=kept,
            in_opts=effective_in,
        )
        if kept and any(kept):
            caveats.append(
                f"{sum(len(k) for k in kept)} number(s) could not be decoded: "
                "their bytes were copied into the output record as they were"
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
        records_read=records_read,
        records_written=written,
        trailing_bytes=trailing,
        masked_fields=masked_map,
        errors=errors,
        caveats=caveats,
        absent=absent,
    )
    return out_bytes, report
