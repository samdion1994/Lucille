"""Copybook-aware field-level diffs for fixed and line-sequential records.

When a real-file comparison (`EXPECT FILE ... MATCHES` or `lu mock job` /
`lu mock app` output comparison) finds a differing record and the file's
byte-complete :class:`~lucille.cobol.api.FieldSpec` layout is known, this
module decodes each differing field through :func:`lucille.cobol.api.decode_field`
so packed (`COMP-3`), binary (`COMP`), and signed zoned-decimal differences
read as named fields and values instead of opaque byte strings.

The values of a field whose name marks it as personal data (`CUST-SSN`,
`EMAIL-ADDR`; `lucille.cobol.api.classify_fields`) are not printed: the
field is named, with its PICTURE and bytes, and said to differ. Console
output and reports travel further than the data files do. Setting
``LUCILLE_MOCK_SHOW_PII=1`` prints them.
"""

from __future__ import annotations

import os
from collections.abc import Sequence
from typing import Any

from lucille.cobol import api as cobol_api

#: Differing fields named per record before summarizing the rest.
MAX_SHOWN_FIELDS = 3

#: Set to 1 to print the values of fields named as personal data.
SHOW_PII_ENV = "LUCILLE_MOCK_SHOW_PII"


def _hidden_fields(specs: Sequence[Any]) -> set[int]:
    """Indexes of the fields whose values are not printed (module doc)."""
    if os.environ.get(SHOW_PII_ENV, "").strip() in ("1", "true", "yes"):
        return set()
    return set(cobol_api.classify_fields(list(specs)))


def _layout_length(specs: Sequence[Any]) -> int:
    return sum(int(getattr(spec, "storage_size", 0) or 0) for spec in specs)


def _normalize_record(
    record: bytes, length: int, *, line_sequential: bool
) -> bytes | None:
    if len(record) == length:
        return record
    if line_sequential and len(record) < length:
        return record.ljust(length, b" ")
    return None


def _field_label(spec: Any, offset: int, width: int) -> str:
    name = "FILLER" if getattr(spec, "is_filler", False) else str(spec.name)
    parts: list[str] = []
    picture = getattr(spec, "picture", None)
    if picture:
        parts.append(f"PIC {picture}")
    usage = str(getattr(spec, "usage", "") or "DISPLAY").upper()
    if usage != "DISPLAY":
        parts.append(usage)
    span = (
        f"byte {offset + 1}" if width == 1 else f"bytes {offset + 1}..{offset + width}"
    )
    parts.append(span)
    return f"{name} ({', '.join(parts)})"


def _format_value(spec: Any, offset: int, raw: bytes) -> str:
    opts = cobol_api.EncodingOptions(charset=cobol_api.Charset.ASCII)
    placed = cobol_api.PlacedField(spec=spec, offset=offset)
    decoded = cobol_api.decode_field(placed, raw, opts)
    if decoded.error:
        return f"0x{raw.hex().upper()}"
    if spec.category in (
        cobol_api.FieldCategory.ALPHANUMERIC,
        cobol_api.FieldCategory.ALPHABETIC,
    ):
        return f'"{decoded.value}"'
    return decoded.value


def format_record_diff(
    actual: bytes,
    expected: bytes,
    specs: Sequence[Any],
    *,
    line_sequential: bool = False,
) -> str | None:
    """Field-level description of what differs between *actual* and *expected*,
    or ``None`` when *specs* cannot map both records cleanly."""
    if not specs:
        return None
    length = _layout_length(specs)
    if length <= 0:
        return None
    got = _normalize_record(actual, length, line_sequential=line_sequential)
    want = _normalize_record(expected, length, line_sequential=line_sequential)
    if got is None or want is None:
        return None
    diffs: list[str] = []
    hidden = _hidden_fields(specs)
    offset = 0
    for index, spec in enumerate(specs):
        width = int(getattr(spec, "storage_size", 0) or 0)
        if width <= 0:
            continue
        end = offset + width
        got_slice = got[offset:end]
        want_slice = want[offset:end]
        if got_slice != want_slice:
            label = _field_label(spec, offset, width)
            if index in hidden:
                diffs.append(
                    f"{label}: differs (values hidden, personal data; "
                    f"{SHOW_PII_ENV}=1 shows them)"
                )
                offset = end
                continue
            want_val = _format_value(spec, offset, want_slice)
            got_val = _format_value(spec, offset, got_slice)
            if want_val == got_val:
                # Different bytes that decode alike (a trailing NUL and a
                # space): the values would read as equal, so show the bytes.
                want_val = f"{want_val} (bytes {want_slice!r})"
                got_val = f"{got_val} (bytes {got_slice!r})"
            diffs.append(f"{label}: expected {want_val}, got {got_val}")
        offset = end
    if not diffs:
        return None
    shown = "; ".join(diffs[:MAX_SHOWN_FIELDS])
    extra = len(diffs) - MAX_SHOWN_FIELDS
    return f"{shown} (+{extra} more field(s))" if extra > 0 else shown
