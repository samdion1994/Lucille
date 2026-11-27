"""How many bytes a COBOL data item actually occupies.

Split out from both :mod:`lucille.cobol.layout.fields` (which knows a
field's PICTURE and category) and :mod:`lucille.cobol.generators.data.encoding`
(which turns a value into those bytes) so the two cannot drift: a record image
whose field widths disagreed with the offsets ``data-items`` reports would be
wrong in a way neither module could detect on its own.
:mod:`lucille.cobol.layout.offsets` defers here too, as does
:meth:`lucille.cobol.models.data_items.CobolDataItem.calculate_size`, so every
surface answers this question the same way.

Lives at the package root, beside :mod:`lucille.cobol._errors`, because the
models (layer 2) need it as well as :mod:`lucille.cobol.layout` and the record
encoders above it.

Zero dependencies beyond the standard library, deliberately -- it is imported
by modules on both sides of the layout/encoding split, and by the models.
"""

from __future__ import annotations

#: ``USAGE INDEX`` occupies a fullword.  It carries no PICTURE, so nothing
#: in the layout can derive this -- before this constant existed an INDEX
#: item was sized from its (absent) picture and came out as zero bytes,
#: silently collapsing every following offset in the record.
INDEX_BYTES = 4
#: ``USAGE POINTER``, ``FUNCTION-POINTER`` and ``OBJECT REFERENCE``: one
#: 31-bit address.
POINTER_BYTES = 4
#: ``USAGE PROCEDURE-POINTER`` is *two* words on IBM Enterprise COBOL (the
#: entry address plus a second word the runtime uses), so 8 bytes -- sizing
#: it as a fullword shifted every offset after it by four.
PROCEDURE_POINTER_BYTES = 8
#: ``USAGE POINTER-64`` (Enterprise COBOL 6.x): a 64-bit address, a
#: doubleword.  ``POINTER-32`` is the explicitly 31-bit form, a fullword.
#: Neither spelling was known here, so both were sized from their (absent)
#: PICTURE as zero bytes and every later offset in the record collapsed.
POINTER_64_BYTES = 8

#: Usages that hold an address rather than data.  ``OBJECT REFERENCE`` (OO
#: COBOL) is one too; with no PICTURE it used to be sized as zero bytes,
#: collapsing every following offset in the record.
POINTER_USAGES = frozenset(
    {
        "POINTER",
        "POINTER-32",
        "POINTER-64",
        "PROCEDURE-POINTER",
        "FUNCTION-POINTER",
        "OBJECT REFERENCE",
    }
)
PACKED_USAGES = frozenset({"COMP-3", "COMPUTATIONAL-3", "PACKED-DECIMAL"})
#: Binary usages whose byte order is fixed big-endian, per IBM Enterprise
#: COBOL and GnuCOBOL's default ``binary-byteorder``.
BINARY_FIXED_USAGES = frozenset(
    {"COMP", "COMPUTATIONAL", "COMP-4", "COMPUTATIONAL-4", "BINARY"}
)
#: ``COMP-5``: "native" binary, so its byte order is a choice rather than a
#: fixed property.  Sized identically to ``COMP``.
BINARY_NATIVE_USAGES = frozenset({"COMP-5", "COMPUTATIONAL-5"})
BINARY_USAGES = BINARY_FIXED_USAGES | BINARY_NATIVE_USAGES
#: ``FLOAT-SHORT`` / ``FLOAT-LONG`` are the COBOL 2002 names of the same
#: single / double floats (#524).
SINGLE_FLOAT_USAGES = frozenset({"COMP-1", "COMPUTATIONAL-1", "FLOAT-SHORT"})
DOUBLE_FLOAT_USAGES = frozenset({"COMP-2", "COMPUTATIONAL-2", "FLOAT-LONG"})
FLOAT_USAGES = SINGLE_FLOAT_USAGES | DOUBLE_FLOAT_USAGES
#: COBOL 2002 usages whose width is fixed by the usage word alone, but whose
#: bytes the record-image encoder does not model (#524): sized exactly, so
#: every later offset is right, and reported as unmodelled.
FIXED_SIZE_USAGES: dict[str, int] = {
    "FLOAT-EXTENDED": 16,
    "BINARY-CHAR": 1,
    "BINARY-SHORT": 2,
    "BINARY-LONG": 4,
    "BINARY-DOUBLE": 8,
}
#: Usages whose items never carry a PICTURE: their width comes from the
#: usage alone, so a childless item with one of them is elementary.
PICTURELESS_USAGES = (
    FLOAT_USAGES | POINTER_USAGES | frozenset({"INDEX"}) | frozenset(FIXED_SIZE_USAGES)
)
#: Every USAGE word this package knows.  Anything else (``USAGE IS COMPX``, a
#: vendor extension) gets a parse warning and an ``unresolved`` /
#: caveat line from the layout paths instead of a silent guess (#524).
KNOWN_USAGES = (
    PICTURELESS_USAGES
    | PACKED_USAGES
    | BINARY_USAGES
    | frozenset({"DISPLAY", "DISPLAY-1", "NATIONAL", "UTF-8"})
)


def is_known_usage(usage: str | None) -> bool:
    """Whether *usage* (``None`` meaning the DISPLAY default) is a USAGE
    this package can size."""
    return usage is None or usage.upper() in KNOWN_USAGES


def binary_byte_length(digits: int) -> int:
    """Bytes a binary (``COMP``/``COMP-4``/``COMP-5``) field of *digits* takes.

    The IBM Enterprise COBOL table: halfword through 4 digits, fullword
    through 9, doubleword through 18, and the extended 16-byte form beyond.
    """
    if digits <= 4:
        return 2
    if digits <= 9:
        return 4
    if digits <= 18:
        return 8
    return 16


def packed_byte_length(digits: int) -> int:
    """Bytes a ``COMP-3`` field of *digits* takes: *digits* digit nibbles
    plus one sign nibble, rounded up to a whole byte."""
    return (digits + 2) // 2


def storage_size(
    usage: str | None,
    *,
    picture_size: int | None,
    total_digits: int | None,
    sign_clause: str | None = None,
    is_signed: bool = False,
    national_picture: bool = False,
) -> int:
    """One occurrence's real storage byte length.

    *picture_size* is the PICTURE's character-position count (``None`` for a
    PICTURE-less item) and *total_digits* its digit count; both come
    straight off a :class:`~.layout.FieldSpec` or a
    :class:`~...models.data_items.PictureClause`.

    Two cases that the per-module copies of this arithmetic used to get
    wrong, and the reason it now lives in one place: ``USAGE INDEX`` has no
    PICTURE to take a size from but still occupies a fullword, and a DISPLAY
    field with ``SIGN IS SEPARATE`` spends a whole byte on the sign that its
    PICTURE's character count does not include.

    ``USAGE NATIONAL`` stores every character position as a two-byte UTF-16
    unit.  An ``N`` picture's size already counts bytes
    (*national_picture*); a numeric or numeric-edited picture's counts
    positions, so ``PIC 9(5) USAGE NATIONAL`` is ten bytes, and a separate
    sign is one more national character (two bytes), not one byte.
    """
    normalized = (usage or "DISPLAY").upper()
    if normalized == "PROCEDURE-POINTER":
        return PROCEDURE_POINTER_BYTES
    if normalized == "POINTER-64":
        return POINTER_64_BYTES
    if normalized in POINTER_USAGES:
        return POINTER_BYTES
    if normalized == "INDEX":
        return INDEX_BYTES
    if normalized in SINGLE_FLOAT_USAGES:
        return 4
    if normalized in DOUBLE_FLOAT_USAGES:
        return 8
    if normalized in FIXED_SIZE_USAGES:
        return FIXED_SIZE_USAGES[normalized]
    if normalized in PACKED_USAGES:
        return packed_byte_length(total_digits) if total_digits else 0
    if normalized in BINARY_USAGES:
        return binary_byte_length(total_digits) if total_digits else 0
    size = picture_size or 0
    if normalized == "NATIONAL" and not national_picture:
        # A national decimal item cannot carry an overpunched sign: when
        # the SIGN clause is omitted, IBM assumes SIGN IS TRAILING SEPARATE
        # CHARACTER, so ``S`` always costs one national character (2 bytes).
        # It used to count only an explicit SEPARATE, leaving ``PIC S9(5)
        # USAGE NATIONAL`` 2 bytes short and every later offset shifted.
        if size and is_signed:
            size += 1
        return 2 * size
    # DISPLAY only: SIGN IS SEPARATE spends a byte the PICTURE does not
    # count.  A COMP-3/COMP field's sign lives inside its own encoding, so
    # the clause (which COBOL permits but ignores there) adds nothing.
    if size and is_signed and "SEPARATE" in (sign_clause or "").upper():
        size += 1
    return size


def sync_boundary(usage: str | None, total_digits: int | None) -> int:
    """The boundary *m* a ``SYNCHRONIZED`` elementary item of *usage* is
    aligned on, or 0 when SYNCHRONIZED has no effect on it.

    The IBM Enterprise COBOL table ("Slack bytes within records"): 2 for a
    binary item of up to 4 digits; 4 for a binary item of 5 digits or more,
    ``INDEX``, the pointer usages and ``COMP-1``; 8 for ``COMP-2`` (and a
    ``POINTER-64``, a doubleword).  Note that an 8-byte binary item
    (10 to 18 digits) aligns on a fullword, not on its own width.  DISPLAY,
    NATIONAL and packed-decimal items are not aligned: SYNCHRONIZED is
    documentation there.  So are the COBOL 2002 fixed-size usages, which are
    outside the IBM target.
    """
    normalized = (usage or "DISPLAY").upper()
    if normalized in BINARY_USAGES:
        if not total_digits:
            return 0  # no PICTURE: a zero-byte item, nothing to align
        return 2 if total_digits <= 4 else 4
    if normalized in DOUBLE_FLOAT_USAGES or normalized == "POINTER-64":
        return 8
    if (
        normalized in SINGLE_FLOAT_USAGES
        or normalized in POINTER_USAGES
        or normalized == "INDEX"
    ):
        return 4
    return 0
