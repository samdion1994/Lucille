"""Format-preserving PII masking and redaction for COBOL record layouts.

Every masked value respects the target :class:`FieldSpec`'s category, byte
width, integer/decimal precision, and sign so masked rows re-encode cleanly
through :mod:`.encoding` (ASCII, EBCDIC cp037, COMP-3, COMP/COMP-5, floats).
"""

from __future__ import annotations

import hashlib
import hmac
import os
import re
import secrets
from collections.abc import Collection, Mapping, Sequence
from dataclasses import replace
from typing import Any

from ..._storage import PACKED_USAGES
from ...analysis.pii import PiiCategory, classify_field, classify_in_group
from ...layout.fields import FieldCategory, FieldSpec, LiteralCell


def classify_fields(fields: Sequence[FieldSpec]) -> dict[int, PiiCategory]:
    """Map index -> :class:`PiiCategory` for every sensitive field in *fields*."""
    result: dict[int, PiiCategory] = {}
    for idx, spec in enumerate(fields):
        if spec.is_filler:
            continue
        hit = classify_spec(spec)
        if hit is not None:
            result[idx] = hit[0]
    return result


def classify_spec(spec: FieldSpec) -> tuple[PiiCategory, str, str] | None:
    """*spec* classified by its own name, or as part of the nearest group
    above it that names PII (an SSN, date, phone or name split into parts)."""
    return classify_in_group(
        spec.name, spec.path[:-1], picture=spec.picture, size=spec.size
    )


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
    if _all_digits(plain):
        plain = plain.lstrip("0") or "0"
    digits = ""
    counter = 0
    while len(digits) < width:
        mac = hmac.new(_MASK_KEY, f"{counter}:{plain}".encode(), hashlib.sha256)
        digits += str(int.from_bytes(mac.digest(), "big"))
        counter += 1
    return digits[:width]


#: The digits ``int()`` reads: ``str.isdigit`` also takes ``²`` and the like.
_DIGITS = frozenset("0123456789")


def _all_digits(value: str) -> bool:
    return bool(value) and set(value) <= _DIGITS


def _digits_of(value: str) -> str:
    """The digits of *value*, whatever separates them (``123-45-6789`` and
    ``123456789`` are one SSN)."""
    return "".join(ch for ch in value if ch in _DIGITS)


def _permute(digits: str) -> str:
    """A keyed one-to-one shuffle of the numbers of ``len(digits)`` digits
    (a Feistel network over the two halves): two different numbers never
    get one stand-in, so a masked key stays a key, and the same number gets
    the same stand-in in any field."""
    n = len(digits)
    if n == 1:
        # one digit: a keyed rotation of 0-9, one to one like the rest
        mac = hmac.new(_MASK_KEY, b"p1digit", hashlib.sha256)
        shift = int.from_bytes(mac.digest(), "big") % 9 + 1
        return str((int(digits) + shift) % 10)
    if n < 2:
        return ""
    left_size, right_size = n // 2, n - n // 2
    left, right = int(digits[:left_size]), int(digits[left_size:])
    for round_ in range(8):
        size, other = (left_size, right) if round_ % 2 == 0 else (right_size, left)
        mac = hmac.new(_MASK_KEY, f"p{round_}:{n}:{other}".encode(), hashlib.sha256)
        step = int.from_bytes(mac.digest(), "big") % 10**size
        if round_ % 2 == 0:
            left = (left + step) % 10**left_size
        else:
            right = (right + step) % 10**right_size
    return str(left).zfill(left_size) + str(right).zfill(right_size)


def _in_shape(value: str, digits: str) -> str:
    """*digits* written where *value* has its digits, its separators kept
    (``4111-1111-...`` stays dashed)."""
    out, rest = [], iter(digits)
    for ch in value:
        out.append(next(rest, "0") if ch in _DIGITS else ch)
    return "".join(out)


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


_SEPARATED_DATE = re.compile(r"^(\d{2}|\d{4})([-/.])(\d{2})(?:\2(\d{2}|\d{4}))?$")
_EXPIRY_TOKENS = frozenset({"EXP", "EXPIRY", "EXPIRATION", "EXPIRAION", "CARDEXP"})


def _plausible_year(text: str) -> bool:
    return 1900 <= int(text) <= 2099


def _month(text: str) -> bool:
    return 1 <= int(text) <= 12


def _date_shape(value: str, expiry: bool = False) -> list[tuple[str, str]] | None:
    """*value* (a date) as its parts in order: ``("Y4", "2027")``, ``("-",
    "-")``...; None when it reads as no date shape. Six or four digits are
    read one way for the whole field, not per value: a card expiry
    (*expiry*) as ``YYYYMM`` / ``MMYY``, any other date as ``YYMMDD`` /
    ``YYMM``."""
    match = _SEPARATED_DATE.match(value)
    if match:
        first, sep, second, third = match.groups()
        if third is None:  # MM/YY or YYYY-MM
            parts = (
                [("M", first), ("Y2", second)]
                if len(first) == 2
                else [
                    ("Y4", first),
                    ("M", second),
                ]
            )
            return [parts[0], (sep, sep), parts[1]]
        if len(first) == 4:
            names = [("Y4", first), ("M", second), ("D", third)]
        elif _month(first):
            names = [("M", first), ("D", second), (f"Y{len(third)}", third)]
        else:
            names = [("D", first), ("M", second), (f"Y{len(third)}", third)]
        return [names[0], (sep, sep), names[1], (sep, sep), names[2]]
    if not _all_digits(value):  # ASCII only: str.isdigit takes '²' and '٣'
        return None
    return _digit_date_shape(value, expiry)


def _digit_date_shape(value: str, expiry: bool) -> list[tuple[str, str]] | None:
    size = len(value)
    if size == 8:
        if _plausible_year(value[:4]) and _month(value[4:6]):
            return [("Y4", value[:4]), ("M", value[4:6]), ("D", value[6:])]
        if _month(value[:2]):
            return [("M", value[:2]), ("D", value[2:4]), ("Y4", value[4:])]
        return [("D", value[:2]), ("M", value[2:4]), ("Y4", value[4:])]
    if size == 7:
        if _plausible_year(value[:4]):
            return [("Y4", value[:4]), ("J", value[4:])]
        return [
            ("C", value[:1]),
            ("Y2", value[1:3]),
            ("M", value[3:5]),
            ("D", value[5:]),
        ]
    if size == 6:
        if expiry:
            return [("Y4", value[:4]), ("M", value[4:])]
        return [("Y2", value[:2]), ("M", value[2:4]), ("D", value[4:])]
    if size == 5:
        return [("Y2", value[:2]), ("J", value[2:])]
    if size == 4:
        if expiry:
            return [("M", value[:2]), ("Y2", value[2:])]
        return [("Y2", value[:2]), ("M", value[2:])]
    return None


#: The date a masked value stands at: 1900-01-01 for a birth date, the last
#: day of 2099 for a card expiry (a card that never expires, as the real
#: ones were valid).
_STAND_IN_DATES = {
    False: {"Y4": "1900", "Y2": "00", "M": "01", "D": "01", "J": "001", "C": "0"},
    True: {"Y4": "2099", "Y2": "99", "M": "12", "D": "31", "J": "365", "C": "1"},
}


def _is_expiry(spec: FieldSpec) -> bool:
    """Whether *spec*, or a group above it, names a card expiry
    (``VALUE`` under ``CARD-EXPIRY`` is the expiry, not a birth date)."""
    return any(
        set(re.split(r"[-_]", name.upper())) & _EXPIRY_TOKENS
        for name in (spec.name, *spec.path[:-1])
    )


def _date_stand_in(spec: FieldSpec, value: str) -> str | None:
    """A birth date or card expiry *value* masked in its own shape
    (``01/15/1980`` -> ``01/01/1900``, ``12/27`` -> ``12/99``), or None
    when it reads as no date."""
    plain = value.strip()
    if spec.category is FieldCategory.NUMERIC:
        if spec.decimal_digits or not plain.lstrip("+-").isdigit():
            return None
        plain = plain.lstrip("+-").zfill(spec.integer_digits)
    expiry = _is_expiry(spec)
    shape = _date_shape(plain, expiry)
    if shape is None:
        return None
    stand_in = _STAND_IN_DATES[expiry]
    return "".join(stand_in.get(kind, text) for kind, text in shape)


_DATE_PART_TOKENS = {
    "Y": frozenset({"YYYY", "CCYY", "YEAR", "YR", "YY"}),
    "M": frozenset({"MM", "MONTH", "MO", "MON"}),
    "D": frozenset({"DD", "DAY"}),
}


def _date_part_stand_in(spec: FieldSpec) -> str | None:
    """The stand-in of one part of a split birth date or expiry
    (``DOB-YYYY``, ``DOB-MM``, ``EXP-YY``): 1900-01-01 or 2099-12-31 cut
    to the part, so the parts still make a valid date. None for a field
    named for no part, or one the part does not fit."""
    tokens = set(re.split(r"[-_]", spec.name.upper()))
    expiry = _is_expiry(spec)
    width = spec.integer_digits if spec.category is FieldCategory.NUMERIC else spec.size
    if spec.category is FieldCategory.NUMERIC and spec.decimal_digits:
        return None
    kinds = [kind for kind, names in _DATE_PART_TOKENS.items() if tokens & names]
    if len(kinds) != 1:  # DOB-DD-MM-YYYY names the whole date
        return None
    for kind in kinds:
        if kind == "Y":
            year = "2099" if expiry else "1900"
            text = year if width >= 4 else year[-width:]
        else:
            text = {"M": ("01", "12"), "D": ("01", "31")}[kind][expiry]
        return text.zfill(width) if len(text) <= width else None
    return None


def mask_value(
    spec: FieldSpec, value: str, category: PiiCategory, *, split_part: bool = False
) -> str:
    """Return a format-preserving masked replacement for *value*; *split_part*:
    *spec* holds one part of a split number another view names
    (:attr:`ViewCategories.parts`)."""
    if not value and spec.category not in (FieldCategory.NUMERIC, FieldCategory.FLOAT):
        return ""
    if category is PiiCategory.DOB and value.strip():
        part = _date_part_stand_in(spec)
        if part is not None:
            return part
        dated = _date_stand_in(spec, value)
        if dated is not None:
            return dated
    if category in _PSEUDONYMIZED and value.strip():
        stand_in = (
            _pseudonym_for(spec, value)
            if category is PiiCategory.PAYMENT_CARD
            else _keyed_stand_in(spec, value, category)
        )
        if stand_in is None and (split_part or _part_of(spec, category)):
            stand_in = _part_stand_in(spec, value)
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


def _part_of(spec: FieldSpec, category: PiiCategory) -> bool:
    """Whether *spec* is one part of a split SSN, card or phone number: a
    group above it names that kind of number (``SSN-AREA`` under
    ``CUST-SSN``), or the category came from elsewhere (a REDEFINES view
    of those bytes) since its own name names no such number. A narrow
    field named as one of its own is masked to zeros instead."""
    if category is PiiCategory.EMAIL:
        return False
    own = classify_field(spec.name)
    if own is None or own[0] is not category:
        return True
    for group in spec.path[:-1]:
        hit = classify_field(group)
        if hit is not None and hit[0] is category:
            return True
    return False


def _part_stand_in(spec: FieldSpec, value: str) -> str | None:
    """A stand-in for a part of a split SSN, card or phone number
    (``SSN-AREA 9(3)``, ``CARD-PART 9(4)``), too narrow for a whole
    number's: its digits shuffled one to one at its width, so two
    different numbers still differ in some part (a masked key stays a
    key). None for a part that holds anything but digits."""
    plain = value.strip()
    if spec.category is FieldCategory.NUMERIC:
        if spec.decimal_digits or not plain.lstrip("+").isdigit():
            return None
        return _permute(plain.lstrip("+").zfill(spec.integer_digits))
    if spec.category is FieldCategory.ALPHANUMERIC and _all_digits(plain):
        return _permute(plain).ljust(spec.size)
    return None


#: Digits a whole-number SSN or phone field needs for a stand-in of its own.
_MIN_KEY_DIGITS = {PiiCategory.SSN: 9, PiiCategory.PHONE: 7}


def _keyed_stand_in(spec: FieldSpec, value: str, category: PiiCategory) -> str | None:
    """A stand-in for an SSN, phone number or email address that keeps
    distinct values distinct (one is often a key: an AIX, a join), in the
    value's shape; ``None`` when the field is too small for one. An SSN or
    phone is read for its digits, so ``123-45-6789`` in an X(11) and
    ``123456789`` in a 9(9) get one stand-in."""
    if category is PiiCategory.EMAIL:
        return _email_stand_in(spec, value)
    digits = _digits_of(value)
    if not digits:
        return None
    if category is PiiCategory.SSN:
        ssn = _permute(digits[-9:].zfill(9))
        if spec.category is FieldCategory.NUMERIC:
            if spec.decimal_digits or spec.integer_digits < 9:
                return None
            return ssn.zfill(spec.integer_digits)
        if spec.category is not FieldCategory.ALPHANUMERIC or spec.size < 9:
            return None
        return (
            f"{ssn[:3]}-{ssn[3:5]}-{ssn[5:]}"
            if spec.size >= 11 and "-" in value
            else ssn
        )
    # a phone: all its significant digits (ten at least, the area code too;
    # a country code as well, as many as the field holds) shuffled one to
    # one, so two numbers differing in any digit never share a stand-in.
    # Leading zeros are padding (a 9(12) holds 012125551234 as
    # 12125551234): the same number in an X and a 9 field gets one stand-in
    significant = digits.lstrip("0")
    wanted = max(10, len(significant))
    if spec.category is FieldCategory.NUMERIC:
        width = min(spec.integer_digits, wanted)
        if spec.decimal_digits or width < 7:
            return None
        return _phone_digits(digits, width).zfill(spec.integer_digits)
    if spec.category is not FieldCategory.ALPHANUMERIC or spec.size < 10:
        return None
    width = min(spec.size, wanted)
    number = _phone_digits(digits, width)
    if width == 10 and spec.size >= 12 and "-" in value:
        return f"{number[:3]}-{number[3:6]}-{number[6:]}"
    return number


def _phone_digits(digits: str, width: int) -> str:
    """The last *width* digits of *digits* shuffled one to one within the
    numbers of exactly *width* significant digits (any of ten or fewer for
    a width of ten), by walking the shuffle's cycle until it lands there.
    Numbers of different widths so never share a stand-in, even zero-filled
    into one field."""
    start = digits[-width:].zfill(width)
    walk = width > 10 and start[0] != "0"
    number = _permute(start)
    for _ in range(_CYCLE_WALK):
        if not walk or number[0] != "0":
            break
        number = _permute(number)
    return number


#: The most steps a cycle walk takes (one in ten lands outside, so about
#: 1.1 on average; the cap only guards against a key gone wrong).
_CYCLE_WALK = 10_000


_BASE36 = "0123456789abcdefghijklmnopqrstuvwxyz"


def _email_stand_in(spec: FieldSpec, value: str) -> str | None:
    """A reserved domain, the local part (letters and digits, up to 12)
    standing for the address: an X(18) has room for six, 36**6 values."""
    if spec.category is not FieldCategory.ALPHANUMERIC:
        return None
    domain = "@ex.invalid"
    room = min(spec.size - len(domain), 13) - 1
    if room < 6:
        return None
    mac = hmac.new(_MASK_KEY, f"e:{value.strip().lower()}".encode(), hashlib.sha256)
    number = int.from_bytes(mac.digest(), "big")
    local = ""
    for _ in range(room):
        number, digit = divmod(number, 36)
        local += _BASE36[digit]
    return f"u{local}{domain}"


def _luhn_digit(body: str) -> str:
    """The check digit that makes *body* + it pass the Luhn check."""
    total = 0
    for i, ch in enumerate(reversed(body)):
        x = int(ch) * (2 if i % 2 == 0 else 1)
        total += x - 9 if x > 9 else x
    return str((10 - total % 10) % 10)


def _passes_luhn(number: str) -> bool:
    """*number* is a card number (12 digits or more past its leading zeros)
    whose check digit passes the Luhn check."""
    plain = number.lstrip("0")
    return len(plain) >= 12 and _luhn_digit(plain[:-1]) == plain[-1]


def _card_stand_in(number: str) -> str:
    """*number*'s stand-in: a card that passes the Luhn check keeps its
    first digit (the brand: 4 Visa, 5 Mastercard) and gets a check digit
    that passes, its other digits shuffled one to one (`_permute`), so a
    program checking either still takes it; any other number is shuffled
    whole onto another that fails, so the two kinds never share a stand-in."""
    if not _passes_luhn(number):
        # cycle walking: shuffle again until the result fails the check too,
        # so no number that fails maps onto a stand-in of one that passes
        # (the walk ends: *number* itself is on the cycle)
        masked = _permute(number)
        while _passes_luhn(masked):
            masked = _permute(masked)
        return masked
    plain = number.lstrip("0")
    body = plain[0] + _permute(plain[1:-1])
    return (body + _luhn_digit(body)).zfill(len(number))


#: What a card number written as text may hold besides digits: only these
#: separators are kept; any other text (a name after the number) is not.
_CARD_CHARACTERS = frozenset("0123456789 -./")


def _pseudonym_for(spec: FieldSpec, value: str) -> str | None:
    """A stand-in for a card number *value* of *spec*: its digits shuffled
    one to one (`_permute`: two cards never share one), the same card the
    same stand-in with or without dashes or leading zeros. A whole number
    field gets digits; a text field of 12 or more bytes digits in the
    value's own shape, separators kept (a CVV and other short fields keep
    the plain mask). Text other than separators is never copied through."""
    digits = _digits_of(value).lstrip("0")
    if not digits:
        return None
    card = _card_stand_in(digits.zfill(16) if len(digits) <= 16 else digits)
    if spec.category is FieldCategory.NUMERIC:
        if spec.decimal_digits or spec.integer_digits < 12:
            return None
        # trailing P positions hold zeros: 9(12)P keeps 12 digits, then 0
        zeros = max(spec.scaling_positions, 0)
        width = spec.integer_digits - zeros
        return card.zfill(width)[-width:] + "0" * zeros
    if spec.category is not FieldCategory.ALPHANUMERIC or spec.size < 12:
        return None
    plain = value.strip()
    if (
        not _all_digits(plain)
        and len(_digits_of(plain)) >= 12
        and set(plain) <= _CARD_CHARACTERS
    ):
        shaped = _in_shape(plain, card[-len(_digits_of(plain)) :])
        return shaped.ljust(spec.size)[: spec.size]
    width = min(spec.size, 16)
    # where the number stood: X(20) holding a 16-digit card left-aligned
    # keeps it left-aligned, so CARD-NUM(1:16) is still the whole number
    start = max(value.find(plain), 0) if plain else 0
    start = min(start, spec.size - width)
    return (" " * start + card[-width:]).ljust(spec.size)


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
    parts = _parts_of(found)
    classified = {idx: cat for idx, cat in found.items() if idx not in skip}
    if not classified:
        return [list(r) for r in rows], {}
    out: list[list[str]] = []
    for row in rows:
        copy_row = list(row)
        for idx, cat in classified.items():
            if idx < len(copy_row):
                copy_row[idx] = mask_value(
                    fields[idx], copy_row[idx], cat, split_part=idx in parts
                )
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


class ViewCategories(dict[int, PiiCategory]):
    """:func:`classify_view_fields`' answer: PII category by field index,
    and in :attr:`parts` the fields that hold one part of a split SSN,
    card or phone number another REDEFINES view names (``SSN-AREA`` under
    ``WS-KEY`` over ``CUST-SSN``), masked one to one like a part."""

    parts: frozenset[int] = frozenset()


def _parts_of(categories: Mapping[int, PiiCategory] | None) -> frozenset[int]:
    return getattr(categories, "parts", frozenset())


def _sensitive_spans(
    view: Any, all_views: Any
) -> list[tuple[int, int, PiiCategory, bool]]:
    """The PII byte spans of every view: (start, end, category, split),
    split when another view holds the number in parts (``CUST-SSN-1``
    under ``CUST-SSN``)."""
    spans: list[tuple[int, int, PiiCategory, bool]] = []
    for other in (all_views.base, *getattr(all_views, "overlays", ())):
        for pf in other.fields:
            if pf.spec.is_filler or pf.length <= 0:
                continue
            hit = classify_spec(pf.spec)
            if hit is not None:
                split = other is not view and _part_of(pf.spec, hit[0])
                spans.append((pf.offset, pf.offset + pf.length, hit[0], split))
    return spans


def classify_view_fields(
    view: Any,
    all_views: Any | None = None,
    *,
    include_filler: bool = False,
) -> ViewCategories:
    """Classify *view*'s fields, propagating sensitive byte spans across REDEFINES."""
    placed = list(view.fields)
    classified = ViewCategories(classify_fields([pf.spec for pf in placed]))
    if all_views is None:
        return classified
    sensitive_spans = _sensitive_spans(view, all_views)
    if not sensitive_spans:
        return classified
    parts: set[int] = set()
    for idx, pf in enumerate(placed):
        if pf.length <= 0 or (pf.spec.is_filler and not include_filler):
            continue
        end = pf.offset + pf.length
        for span_start, span_end, cat, split in sensitive_spans:
            if not (pf.offset < span_end and span_start < end):
                continue
            if idx not in classified:
                classified[idx] = cat
            if classified[idx] is cat and (split or span_end - span_start > pf.length):
                parts.add(idx)
    classified.parts = frozenset(parts)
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


def _digits_mask(spec: FieldSpec, value: str, category: PiiCategory) -> str:
    """A text field another view reads as a number: the keyed stand-in's
    digits when the category has one at the field's width (so the same value
    in a text and a numeric REDEFINES view gets one stand-in), else the hash."""
    if category in _PSEUDONYMIZED and value.strip():
        stand_in = (
            _pseudonym_for(spec, value)
            if category is PiiCategory.PAYMENT_CARD
            else _keyed_stand_in(spec, value, category)
        )
        if stand_in is None and _part_of(spec, category):
            stand_in = _part_stand_in(spec, value)
        if (
            stand_in is not None
            and len(stand_in) == spec.size
            and _all_digits(stand_in)
        ):
            return stand_in
    return _digit_mask(spec, value)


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
        if idx in _parts_of(effective) and how != "packed":
            # a split part keeps distinct values distinct (its digits
            # permuted); "digits+part" falls back to digits for a non-digit
            how = "digits+part" if how else "part"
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
                elif how == "digits+part" and _all_digits(value.strip()):
                    copied[key] = mask_value(spec, value, cat, split_part=True)
                elif how == "digits":
                    copied[key] = _digits_mask(spec, value, cat)
                elif how == "digits+part":
                    copied[key] = _digit_mask(spec, value)
                else:
                    copied[key] = mask_value(spec, value, cat, split_part=how == "part")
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
    parts = _parts_of(effective)
    by_col = {
        specs[idx].column: (specs[idx], cat, idx in parts)
        for idx, cat in effective.items()
    }
    new_records = []
    for record in result.records:
        raw_buf = bytearray(record.raw)
        new_fields = []
        for fld in record.fields:
            hit = by_col.get(fld.name)
            if hit is not None:
                spec, cat, part = hit
                masked = mask_value(spec, fld.value, cat, split_part=part)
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
    return {col: cat.value for col, (_, cat, _) in by_col.items()}
