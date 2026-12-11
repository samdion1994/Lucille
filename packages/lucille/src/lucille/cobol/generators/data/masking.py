"""Format-preserving PII masking and redaction for COBOL record layouts.

Every masked value respects the target :class:`FieldSpec`'s category, byte
width, integer/decimal precision, and sign so masked rows re-encode cleanly
through :mod:`.encoding` (ASCII, EBCDIC cp037, COMP-3, COMP/COMP-5, floats).
"""

from __future__ import annotations

import hashlib
import hmac
import os
import secrets
from collections.abc import Collection, Mapping, Sequence
from dataclasses import replace
from typing import Any

from ..._storage import PACKED_USAGES
from ...analysis.pii import PiiCategory, classify_field
from ...layout.fields import FieldCategory, FieldSpec, LiteralCell


def classify_fields(fields: Sequence[FieldSpec]) -> dict[int, PiiCategory]:
    """Map index -> :class:`PiiCategory` for every sensitive field in *fields*."""
    result: dict[int, PiiCategory] = {}
    for idx, spec in enumerate(fields):
        if spec.is_filler:
            continue
        hit = classify_field(spec.name, picture=spec.picture, size=spec.size)
        if hit is not None:
            result[idx] = hit[0]
    return result


#: Card numbers often key a file or join two: each one gets a stand-in of
#: its own (the same number, the same stand-in), so masked keys stay unique
#: and joins between masked files still hold.
_PSEUDONYMIZED = frozenset(
    {PiiCategory.PAYMENT_CARD, PiiCategory.SSN, PiiCategory.PHONE, PiiCategory.EMAIL}
)

#: The key of the stand-ins: random per run, so a stand-in cannot be
#: traced back by hashing guesses; set LUCILLE_MASK_KEY to keep the same
#: stand-ins across runs (files masked by separate commands that must join).
_MASK_KEY = os.environ.get("LUCILLE_MASK_KEY", "").encode() or secrets.token_bytes(32)


def set_mask_key(key: bytes) -> None:
    """Use *key* for the stand-ins (``lu testdata`` derives one from its
    seed, so the same seed writes the same masked files), unless
    LUCILLE_MASK_KEY names one."""
    global _MASK_KEY
    if not os.environ.get("LUCILLE_MASK_KEY"):
        _MASK_KEY = key


def _pseudonym(value: str, width: int) -> str:
    """*width* digits standing for *value*: the same for the same value.
    A number is the same card with or without its leading zeros (a PIC
    9(16) field decodes 0004111... as 4111..., a PIC X(16) one keeps them),
    so they are not part of what is hashed."""
    plain = value.strip()
    if plain.isdigit():
        plain = plain.lstrip("0") or "0"
    digits = ""
    counter = 0
    while len(digits) < width:
        mac = hmac.new(_MASK_KEY, f"{counter}:{plain}".encode(), hashlib.sha256)
        digits += str(int.from_bytes(mac.digest(), "big"))
        counter += 1
    return digits[:width]


def _mask_numeric(spec: FieldSpec, category: PiiCategory) -> str:
    if category is PiiCategory.DOB and spec.decimal_digits == 0:
        if spec.integer_digits >= 8:
            return "19000101".zfill(spec.integer_digits)
        if spec.integer_digits >= 6:
            return "000101".zfill(spec.integer_digits)
    if spec.decimal_digits > 0:
        return f"0.{'0' * spec.decimal_digits}"
    if spec.integer_digits > 0:
        return "0" * spec.integer_digits
    return "0"


def _mask_text(size: int, category: PiiCategory) -> str:
    if size <= 0:
        return ""
    if category is PiiCategory.SSN:
        return "XXX-XX-XXXX" if size >= 11 else "X" * size
    if category is PiiCategory.PAYMENT_CARD:
        return ("*" * (size - 4) + "0000") if size >= 8 else "X" * size
    if category is PiiCategory.EMAIL:
        token = "redacted@example.invalid"
        return token[:size] if size >= 12 else "X" * size
    if category is PiiCategory.DOB:
        return "1900-01-01" if size >= 10 else "19000101"[:size]
    if category is PiiCategory.PHONE:
        return "555-000-0000"[:size] if size >= 10 else "0" * size
    if size >= 8:
        return "REDACTED"
    return "X" * size


def mask_value(spec: FieldSpec, value: str, category: PiiCategory) -> str:
    """Return a format-preserving masked replacement for *value*."""
    if not value and spec.category not in (FieldCategory.NUMERIC, FieldCategory.FLOAT):
        return ""
    if category in _PSEUDONYMIZED and value.strip():
        stand_in = (
            _pseudonym_for(spec, value)
            if category is PiiCategory.PAYMENT_CARD
            else _keyed_stand_in(spec, value, category)
        )
        if stand_in is not None:
            return stand_in
    if spec.category is FieldCategory.NUMERIC:
        return _mask_numeric(spec, category)
    if spec.category is FieldCategory.FLOAT:
        return "0.0"
    if spec.category is FieldCategory.NUMERIC_EDITED:
        return _mask_numeric(spec, category)
    if spec.category is FieldCategory.ALPHABETIC:
        return "REDACTED"[: spec.size] if spec.size >= 4 else "X" * spec.size
    return _mask_text(spec.size, category)


#: Digits a whole-number SSN or phone field needs for a stand-in of its own.
_MIN_KEY_DIGITS = {PiiCategory.SSN: 9, PiiCategory.PHONE: 7}


def _keyed_stand_in(spec: FieldSpec, value: str, category: PiiCategory) -> str | None:
    """A stand-in for an SSN, phone number or email address that keeps
    distinct values distinct (one is often a key: an AIX, a join), in the
    value's shape; ``None`` when the field is too small for one."""
    if spec.category is FieldCategory.NUMERIC:
        needed = _MIN_KEY_DIGITS.get(category)
        if needed is None or spec.decimal_digits or spec.integer_digits < needed:
            return None
        return _pseudonym(value, spec.integer_digits)
    if spec.category is not FieldCategory.ALPHANUMERIC:
        return None
    size = spec.size
    if category is PiiCategory.SSN:
        if size >= 11 and "-" in value:
            d = _pseudonym(value, 9)
            return f"{d[:3]}-{d[3:5]}-{d[5:]}"
        return _pseudonym(value, 9) if size >= 9 else None
    if category is PiiCategory.PHONE:
        if size >= 12:
            d = _pseudonym(value, 7)
            return f"555-{d[:3]}-{d[3:]}"
        return "555" + _pseudonym(value, 7) if size >= 10 else None
    # email: a reserved domain, the local part standing for the address
    domain = "@ex.invalid"
    room = min(size - len(domain), 12)
    return f"u{_pseudonym(value.lower(), room - 1)}{domain}" if room >= 7 else None


def _pseudonym_for(spec: FieldSpec, value: str) -> str | None:
    """A stand-in for a card number *value* of *spec*: digits in a whole
    number field; in a text field of 12 or more bytes, digits too, up to 16
    of them after asterisks for the rest (a CVV and other short fields keep
    the plain mask). Sixteen digits keep distinct cards distinct keys in
    practice; eight would collide by the ten thousand."""
    if spec.category is FieldCategory.NUMERIC:
        if spec.decimal_digits or spec.integer_digits < 12:
            return None
        # trailing P positions hold zeros: 9(12)P keeps 12 digits, then 0
        zeros = max(spec.scaling_positions, 0)
        return _pseudonym(value, spec.integer_digits - zeros) + "0" * zeros
    if spec.category is not FieldCategory.ALPHANUMERIC or spec.size < 12:
        return None
    width = min(spec.size, 16)
    return "*" * (spec.size - width) + _pseudonym(value, width)


def mask_rows(
    fields: Sequence[FieldSpec],
    rows: list[list[str]],
    *,
    skip_indices: Collection[int] = (),
    categories: Mapping[int, PiiCategory] | None = None,
) -> tuple[list[list[str]], dict[str, str]]:
    """Mask PII columns in positional *rows*, skipping *skip_indices*.

    *categories*: the fields to mask, by index, when the caller already
    classified them (``classify_view_fields``, which also finds a field
    that only another REDEFINES view names as sensitive); by default the
    fields are classified by their own names.

    Returns ``(masked_rows, {column_name: category_value})``.
    """
    skip = set(skip_indices)
    found = classify_fields(fields) if categories is None else categories
    classified = {idx: cat for idx, cat in found.items() if idx not in skip}
    if not classified:
        return [list(r) for r in rows], {}
    out: list[list[str]] = []
    for row in rows:
        copy_row = list(row)
        for idx, cat in classified.items():
            if idx < len(copy_row):
                copy_row[idx] = mask_value(fields[idx], copy_row[idx], cat)
        out.append(copy_row)
    masked_map = {fields[idx].column: cat.value for idx, cat in classified.items()}
    return out, masked_map


def _matching_record_keys(copied: dict[str, str], spec: FieldSpec) -> list[str]:
    """Return all keys in *copied* that resolve to *spec* (exact or alias)."""
    aliases = {
        spec.column.upper(),
        spec.name.upper(),
        spec.qualified_name.upper(),
    }
    return [k for k in copied if k == spec.column or k.upper() in aliases]


def classify_view_fields(
    view: Any,
    all_views: Any | None = None,
    *,
    include_filler: bool = False,
) -> dict[int, PiiCategory]:
    """Classify *view*'s fields, propagating sensitive byte spans across REDEFINES."""
    placed = list(view.fields)
    classified = classify_fields([pf.spec for pf in placed])
    if all_views is None:
        return classified
    sensitive_spans: list[tuple[int, int, PiiCategory]] = []
    other_views = [all_views.base, *getattr(all_views, "overlays", ())]
    for other in other_views:
        for pf in other.fields:
            if pf.spec.is_filler or pf.length <= 0:
                continue
            hit = classify_field(
                pf.spec.name, picture=pf.spec.picture, size=pf.spec.size
            )
            if hit is not None:
                sensitive_spans.append((pf.offset, pf.offset + pf.length, hit[0]))
    if not sensitive_spans:
        return classified
    for idx, pf in enumerate(placed):
        if idx in classified or pf.length <= 0:
            continue
        if pf.spec.is_filler and not include_filler:
            continue
        end = pf.offset + pf.length
        for span_start, span_end, cat in sensitive_spans:
            if pf.offset < span_end and span_start < end:
                classified[idx] = cat
                break
    return classified


def digits_only_fields(view: Any, all_views: Any | None) -> set[int]:
    """*view*'s text fields whose bytes another REDEFINES view reads as a
    number (`IDNUM PIC X(9)` under `CUST-SSN PIC 9(9)`): their mask must be
    digits, or a program reading that view gets a data exception."""
    if all_views is None:
        return set()
    spans = [
        (pf.offset, pf.offset + pf.length)
        for other in (all_views.base, *getattr(all_views, "overlays", ()))
        if other is not view
        for pf in other.fields
        if pf.spec.category is FieldCategory.NUMERIC and pf.length > 0
    ]
    found: set[int] = set()
    for idx, pf in enumerate(view.fields):
        if pf.spec.category not in (
            FieldCategory.ALPHANUMERIC,
            FieldCategory.ALPHABETIC,
        ):
            continue
        end = pf.offset + pf.length
        if any(
            pf.offset < span_end and span_start < end for span_start, span_end in spans
        ):
            found.add(idx)
    return found


def packed_overlay_fields(view: Any, all_views: Any | None) -> set[int]:
    """The :func:`digits_only_fields` whose bytes another view reads as a
    *packed* number (``COMP-3``): digits as characters are no packed data
    there, so their mask is packed bytes."""
    if all_views is None:
        return set()
    spans = [
        (pf.offset, pf.offset + pf.length)
        for other in (all_views.base, *getattr(all_views, "overlays", ()))
        if other is not view
        for pf in other.fields
        if pf.spec.category is FieldCategory.NUMERIC
        and pf.length > 0
        and (pf.spec.usage or "").upper().replace("USAGE ", "") in PACKED_USAGES
    ]
    return {
        idx
        for idx in digits_only_fields(view, all_views)
        if any(
            view.fields[idx].offset < end
            and start < view.fields[idx].offset + view.fields[idx].length
            for start, end in spans
        )
    }


def _packed_mask(spec: FieldSpec, value: str) -> str:
    """Packed-decimal bytes as wide as text field *spec*, standing for
    *value* (the same for the same value), positive sign: what a view
    reading the bytes as ``COMP-3`` decodes as a number."""
    width = spec.size
    if width <= 0:
        return ""
    digits = (
        _pseudonym(value, width * 2 - 1) if value.strip() else "0" * (width * 2 - 1)
    )
    nibbles = digits + "C"
    return LiteralCell(bytes.fromhex(nibbles))


def _digit_mask(spec: FieldSpec, value: str) -> str:
    """A text field another view reads as a number: digits standing for
    *value* (the same for the same value), as wide as the field."""
    return _pseudonym(value, spec.size) if value.strip() else "0" * spec.size


def mask_record_dicts(
    fields: Sequence[FieldSpec],
    records: list[dict[str, str]],
    *,
    skip_columns: Collection[str] = (),
    classified: dict[int, PiiCategory] | None = None,
    digits_only: Collection[int] = (),
    packed: Collection[int] = (),
) -> tuple[list[dict[str, str]], dict[str, str]]:
    """Mask PII keys in dict-shaped *records*, returning ``(records, masked_map)``.
    A field in *digits_only* (``digits_only_fields``) is masked with digits,
    one in *packed* (``packed_overlay_fields``) with packed-decimal bytes."""
    skip = {c.upper() for c in skip_columns}
    effective = classify_fields(fields) if classified is None else classified
    by_col: dict[str, tuple[FieldSpec, PiiCategory, str]] = {}
    for idx, cat in effective.items():
        spec = fields[idx]
        if spec.column.upper() in skip or spec.name.upper() in skip:
            continue
        how = "packed" if idx in packed else "digits" if idx in digits_only else ""
        by_col[spec.column] = (spec, cat, how)
    if not by_col:
        return [dict(rec) for rec in records], {}
    actually_masked: dict[str, str] = {}
    out: list[dict[str, str]] = []
    for rec in records:
        copied = dict(rec)
        for col, (spec, cat, how) in by_col.items():
            matched_keys = _matching_record_keys(copied, spec)
            for key in matched_keys:
                value = str(copied[key])
                if how == "packed":
                    copied[key] = _packed_mask(spec, value)
                elif how == "digits":
                    copied[key] = _digit_mask(spec, value)
                else:
                    copied[key] = mask_value(spec, value, cat)
                actually_masked[col] = cat.value
        out.append(copied)
    return out, actually_masked


def redact_decode_result(
    result: Any,
    specs: Sequence[FieldSpec],
    *,
    classified: dict[int, PiiCategory] | None = None,
) -> dict[str, str]:
    """Redact PII fields in-place on a :class:`DecodeResult` (value, raw bytes, and error text).

    Returns ``{column_name: category_value}`` for the redacted fields.
    """
    effective = classify_fields(specs) if classified is None else classified
    if not effective:
        return {}
    by_col = {specs[idx].column: (specs[idx], cat) for idx, cat in effective.items()}
    new_records = []
    for record in result.records:
        raw_buf = bytearray(record.raw)
        new_fields = []
        for fld in record.fields:
            hit = by_col.get(fld.name)
            if hit is not None:
                spec, cat = hit
                masked = mask_value(spec, fld.value, cat)
                sanitized_error = (
                    f"redacted decode error ({cat.value})"
                    if fld.error is not None
                    else None
                )
                if fld.present and fld.length > 0:
                    end = min(fld.offset + fld.length, len(raw_buf))
                    if fld.offset < end:
                        raw_buf[fld.offset : end] = bytes(end - fld.offset)
                new_fields.append(
                    replace(
                        fld,
                        value=masked,
                        raw=b"\x00" * len(fld.raw),
                        error=sanitized_error,
                    )
                )
            else:
                new_fields.append(fld)
        new_records.append(replace(record, fields=new_fields, raw=bytes(raw_buf)))
    result.records = new_records
    return {col: cat.value for col, (_, cat) in by_col.items()}
