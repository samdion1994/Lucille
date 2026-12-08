"""Self-contained Python and Java record-codec emitters for COBOL layouts.

Split out of :mod:`.schema` to keep each module focused and concise. The
emitted Python ``@dataclass`` and Java ``record`` carry exact EBCDIC/ASCII,
UTF-16BE (NATIONAL), COMP-3, COMP/COMP-5 (signed/unsigned, endian-aware),
COMP-1/COMP-2, zoned-decimal (overpunched and SIGN SEPARATE, leading/trailing,
BLANK WHEN ZERO), P-scaling, and JUSTIFIED RIGHT codecs with zero runtime
dependencies.
"""

from __future__ import annotations

import keyword
import re
import sys
from collections.abc import Collection, Sequence

from ..._storage import (
    BINARY_NATIVE_USAGES,
    BINARY_USAGES,
    FLOAT_USAGES,
    PACKED_USAGES,
    SINGLE_FLOAT_USAGES,
)
from ...layout.fields import FieldCategory, FieldSpec
from .encoding import Charset, Endian
from .views import PlacedField

_PYTHON_RESERVED: frozenset[str] = frozenset(keyword.kwlist) | frozenset(
    {"decode", "encode", "RECORD_LENGTH", "CHARSET"}
)

_JAVA_RESERVED: frozenset[str] = frozenset(
    {
        "abstract",
        "assert",
        "boolean",
        "break",
        "byte",
        "case",
        "catch",
        "char",
        "class",
        "const",
        "continue",
        "default",
        "do",
        "double",
        "else",
        "enum",
        "extends",
        "false",
        "final",
        "finally",
        "float",
        "for",
        "goto",
        "if",
        "implements",
        "import",
        "instanceof",
        "int",
        "interface",
        "long",
        "native",
        "new",
        "null",
        "package",
        "private",
        "protected",
        "public",
        "record",
        "return",
        "short",
        "static",
        "strictfp",
        "super",
        "switch",
        "synchronized",
        "this",
        "throw",
        "throws",
        "transient",
        "true",
        "try",
        "var",
        "void",
        "volatile",
        "while",
        "yield",
        "decode",
        "encode",
        "RECORD_LENGTH",
        "CHARSET",
        "toString",
        "hashCode",
        "equals",
        "getClass",
        "wait",
        "notify",
        "notifyAll",
        "clone",
        "finalize",
        "java",
    }
)


def _pascal_name(raw: str) -> str:
    parts = [p for p in re.split(r"[^A-Za-z0-9]+", raw) if p]
    if not parts:
        return "CobolRecord"
    name = "".join(p[:1].upper() + p[1:].lower() for p in parts)
    return f"R{name}" if name[0].isdigit() else name


def _snake_name(raw: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9]+", "_", raw).strip("_").lower()
    if not cleaned:
        return "field"
    return f"f_{cleaned}" if cleaned[0].isdigit() else cleaned


def _camel_name(raw: str) -> str:
    pascal = _pascal_name(raw)
    return pascal[:1].lower() + pascal[1:]


def _unique_names(
    placed: Sequence[PlacedField],
    namer: object,
    *,
    reserved: Collection[str] = (),
) -> list[tuple[PlacedField, str]]:
    """Assign collision-free identifier names for every non-filler placed field."""
    seen: dict[str, int] = {}
    taken: set[str] = set()
    blocked = set(reserved)
    out: list[tuple[PlacedField, str]] = []
    fn = namer if callable(namer) else _snake_name
    for pf in placed:
        if pf.spec.is_filler:
            continue
        base = str(fn(pf.spec.column))
        count = seen.get(base, 0)
        if count == 0:
            ident = f"{base}_" if base in blocked else base
        else:
            ident = f"{base}_{count + 1}"
        while ident in taken or ident in blocked:
            count += 1
            ident = f"{base}_{count + 1}"
        seen[base] = count + 1
        taken.add(ident)
        out.append((pf, ident))
    return out


def _field_kind(spec: FieldSpec) -> str:
    usage = (spec.usage or "DISPLAY").upper()
    if usage in PACKED_USAGES:
        return "comp3"
    if usage in BINARY_USAGES or usage in BINARY_NATIVE_USAGES:
        return "binary"
    if usage in FLOAT_USAGES:
        return "float32" if usage in SINGLE_FLOAT_USAGES else "float64"
    if spec.category is FieldCategory.NATIONAL or usage == "NATIONAL":
        return "national"
    if spec.category is FieldCategory.NUMERIC:
        return "zoned"
    return "text"


def _sign_flags(spec: FieldSpec) -> tuple[bool, bool]:
    clause = (spec.sign_clause or "").upper()
    return ("SEPARATE" in clause, "LEADING" in clause)


def _trailing_p(spec: FieldSpec) -> int:
    return spec.scaling_positions if spec.scaling_positions > 0 else 0


def _py_type(spec: FieldSpec) -> str:
    kind = _field_kind(spec)
    if kind in ("float32", "float64"):
        return "float"
    if kind in ("comp3", "binary", "zoned"):
        return "_Decimal" if spec.decimal_digits > 0 else "int"
    return "str"


def _java_binary_type(length: int, is_signed: bool, scaling: int) -> str:
    bits = length * 8
    scale = 10**scaling
    lo = (-(1 << (bits - 1)) if is_signed else 0) * scale
    hi = (((1 << (bits - 1)) - 1) if is_signed else ((1 << bits) - 1)) * scale
    if lo >= -(1 << 31) and hi <= (1 << 31) - 1:
        return "int"
    if lo >= -(1 << 63) and hi <= (1 << 63) - 1:
        return "long"
    return "java.math.BigInteger"


def _java_type(pf: PlacedField) -> str:
    spec = pf.spec
    kind = _field_kind(spec)
    if kind == "float32":
        return "float"
    if kind == "float64":
        return "double"
    if kind in ("comp3", "binary", "zoned"):
        if spec.decimal_digits > 0:
            return "java.math.BigDecimal"
        if kind == "binary":
            return _java_binary_type(pf.length, spec.is_signed, _trailing_p(spec))
        total_int = spec.integer_digits + _trailing_p(spec)
        if total_int <= 9:
            return "int"
        if total_int <= 18:
            return "long"
        return "java.math.BigInteger"
    return "String"


def _effective_byteorder(charset: Charset, endian: Endian) -> str:
    if endian is Endian.BIG:
        return "big"
    if endian is Endian.LITTLE:
        return "little"
    if endian is Endian.NATIVE:
        return sys.byteorder
    return "big" if charset is Charset.EBCDIC else sys.byteorder


_PYTHON_CODEC_HELPERS = """\
_EBCDIC = CHARSET == "cp037"


def _from_stored_int(num: int, decimals: int, scaling: int = 0) -> int | _Decimal:
    if scaling > 0:
        num *= 10 ** scaling
    if decimals == 0:
        return num
    neg = num < 0
    digits = str(abs(num)).zfill(decimals + 1)
    return _Decimal(f"{'-' if neg else ''}{digits[:-decimals]}.{digits[-decimals:]}")


def _to_stored_int(value: int | _Decimal, decimals: int, scaling: int = 0) -> int:
    if isinstance(value, int) and not isinstance(value, bool):
        scaled = value * (10 ** decimals)
    else:
        d = _Decimal(value)
        t = d.as_tuple()
        if not isinstance(t.exponent, int):
            raise ValueError(f"Non-finite decimal value: {value}")
        digits = int("".join(str(x) for x in t.digits) or "0")
        shift = t.exponent + decimals
        scaled = digits * (10 ** shift) if shift >= 0 else digits // (10 ** (-shift))
        if t.sign:
            scaled = -scaled
    if scaling > 0:
        div = 10 ** scaling
        scaled = -(abs(scaled) // div) if scaled < 0 else (scaled // div)
    return scaled


def _decode_text(buf: bytes, justified: bool = False) -> str:
    text = buf.decode(CHARSET)
    return text.lstrip(" ") if justified else text.rstrip(" ")


def _encode_text(value: str, width: int, justified: bool = False) -> bytes:
    encoded = value.encode(CHARSET)
    pad = b"\\x40" if _EBCDIC else b" "
    if len(encoded) > width:
        kept = encoded.lstrip(pad) if justified else encoded.rstrip(pad)
        if len(kept) > width:
            raise ValueError(
                f"Text {value!r} is longer than its {width}-byte field"
            )
        encoded = kept
    return encoded.rjust(width, pad) if justified else encoded.ljust(width, pad)


def _decode_national(buf: bytes, justified: bool = False) -> str:
    text = buf.decode("utf-16-be")
    return text.lstrip(" ") if justified else text.rstrip(" ")


def _encode_national(value: str, width: int, justified: bool = False) -> bytes:
    chunks: list[bytes] = []
    used = 0
    for ch in (reversed(value) if justified else value):
        encoded = ch.encode("utf-16-be")
        if used + len(encoded) > width:
            break
        chunks.append(encoded)
        used += len(encoded)
    if justified:
        chunks.reverse()
    body = b"".join(chunks)
    pad = b"\\x00\\x20" * ((width - len(body)) // 2)
    return (pad + body) if justified else (body + pad)


def _decode_comp3(buf: bytes, decimals: int, scaling: int = 0) -> int | _Decimal:
    digits: list[str] = []
    for byte in buf[:-1]:
        digits.append(str((byte >> 4) & 0x0F))
        digits.append(str(byte & 0x0F))
    last = buf[-1]
    digits.append(str((last >> 4) & 0x0F))
    sign_nibble = last & 0x0F
    num = int("".join(digits) or "0")
    if sign_nibble in (0x0B, 0x0D):
        num = -num
    return _from_stored_int(num, decimals, scaling)


def _encode_comp3(
    value: int | _Decimal,
    width: int,
    decimals: int,
    signed: bool,
    scaling: int = 0,
) -> bytes:
    scaled = _to_stored_int(value, decimals, scaling)
    neg = scaled < 0
    total_digits = width * 2 - 1
    digits = str(abs(scaled)).zfill(total_digits)[-total_digits:]
    sign_nibble = 0x0D if neg else (0x0C if signed else 0x0F)
    out = bytearray(width)
    for i in range(width - 1):
        out[i] = (int(digits[2 * i]) << 4) | int(digits[2 * i + 1])
    out[width - 1] = (int(digits[-1]) << 4) | sign_nibble
    return bytes(out)


def _decode_binary(
    buf: bytes, decimals: int, signed: bool, order: str, scaling: int = 0
) -> int | _Decimal:
    num = int.from_bytes(buf, order, signed=signed)
    return _from_stored_int(num, decimals, scaling)


def _encode_binary(
    value: int | _Decimal,
    width: int,
    decimals: int,
    signed: bool,
    order: str,
    scaling: int = 0,
) -> bytes:
    scaled = _to_stored_int(value, decimals, scaling)
    return scaled.to_bytes(width, order, signed=signed)


def _decode_overpunch_byte(byte: int) -> tuple[str, bool]:
    if _EBCDIC:
        return str(byte & 0x0F), (byte & 0xF0) in (0xB0, 0xD0)
    neg = bool(byte & 0x40)
    return chr((byte & ~0x40) if neg else byte), neg


def _encode_overpunch_byte(digit_char: str, neg: bool) -> int:
    if _EBCDIC:
        return (0xD0 if neg else 0xC0) | int(digit_char)
    return ord(digit_char) | (0x40 if neg else 0x00)


def _decode_zoned(
    buf: bytes,
    decimals: int,
    signed: bool,
    sign_separate: bool = False,
    sign_leading: bool = False,
    blank_when_zero: bool = False,
    scaling: int = 0,
) -> int | _Decimal:
    pad = 0x40 if _EBCDIC else 0x20
    if blank_when_zero and all(b == pad for b in buf):
        return _from_stored_int(0, decimals, scaling)
    if not signed:
        num = int(buf.decode(CHARSET).strip() or "0")
    elif sign_separate:
        text = buf.decode(CHARSET).strip()
        if sign_leading:
            num = int(text)
        else:
            sign_ch = text[-1]
            num = -int(text[:-1]) if sign_ch == "-" else int(text[:-1])
    elif sign_leading:
        digit, neg = _decode_overpunch_byte(buf[0])
        rest = buf[1:].decode(CHARSET) if len(buf) > 1 else ""
        num = -int(digit + rest) if neg else int(digit + rest)
    else:
        body = buf[:-1].decode(CHARSET) if len(buf) > 1 else ""
        digit, neg = _decode_overpunch_byte(buf[-1])
        num = -int(body + digit) if neg else int(body + digit)
    return _from_stored_int(num, decimals, scaling)


def _encode_zoned(
    value: int | _Decimal,
    width: int,
    decimals: int,
    signed: bool,
    sign_separate: bool = False,
    sign_leading: bool = False,
    blank_when_zero: bool = False,
    scaling: int = 0,
) -> bytes:
    scaled = _to_stored_int(value, decimals, scaling)
    if blank_when_zero and scaled == 0:
        return (b"\\x40" if _EBCDIC else b" ") * width
    neg = scaled < 0
    if sign_separate:
        digit_w = max(1, width - 1)
        digits = str(abs(scaled)).zfill(digit_w)[-digit_w:]
        sign_ch = "-" if neg else "+"
        text = (sign_ch + digits) if sign_leading else (digits + sign_ch)
        return text.encode(CHARSET)
    digits = str(abs(scaled)).zfill(width)[-width:]
    if not signed:
        return digits.encode(CHARSET)
    if sign_leading:
        first_byte = _encode_overpunch_byte(digits[0], neg)
        return bytes([first_byte]) + digits[1:].encode(CHARSET)
    prefix = digits[:-1].encode(CHARSET)
    return prefix + bytes([_encode_overpunch_byte(digits[-1], neg)])


def _decode_float(buf: bytes, fmt: str) -> float:
    return float(_struct.unpack(fmt, buf)[0])


def _encode_float(value: float, fmt: str) -> bytes:
    return _struct.pack(fmt, float(value))
"""


def _py_decode_expr(pf: PlacedField, byteorder: str) -> str:
    s = pf.spec
    sl = f"data[{pf.offset}:{pf.offset + pf.length}]"
    kind = _field_kind(s)
    scale_p = _trailing_p(s)
    if kind == "comp3":
        return f"_decode_comp3({sl}, {s.decimal_digits}, {scale_p})"
    if kind == "binary":
        order = byteorder if (s.usage or "").upper() in BINARY_NATIVE_USAGES else "big"
        return f"_decode_binary({sl}, {s.decimal_digits}, {s.is_signed!r}, {order!r}, {scale_p})"
    if kind in ("float32", "float64"):
        prefix = ">" if byteorder == "big" else "<"
        code = "f" if kind == "float32" else "d"
        return f"_decode_float({sl}, {prefix + code!r})"
    if kind == "zoned":
        sep, lead = _sign_flags(s)
        return (
            f"_decode_zoned({sl}, {s.decimal_digits}, {s.is_signed!r}, "
            f"{sep!r}, {lead!r}, {s.blank_when_zero!r}, {scale_p})"
        )
    if kind == "national":
        return f"_decode_national({sl}, {s.justified!r})"
    return f"_decode_text({sl}, {s.justified!r})"


def _py_encode_stmt(pf: PlacedField, ident: str, byteorder: str) -> str:
    s = pf.spec
    end = pf.offset + pf.length
    kind = _field_kind(s)
    scale_p = _trailing_p(s)
    if kind == "comp3":
        expr = f"_encode_comp3(self.{ident}, {pf.length}, {s.decimal_digits}, {s.is_signed!r}, {scale_p})"
    elif kind == "binary":
        order = byteorder if (s.usage or "").upper() in BINARY_NATIVE_USAGES else "big"
        expr = f"_encode_binary(self.{ident}, {pf.length}, {s.decimal_digits}, {s.is_signed!r}, {order!r}, {scale_p})"
    elif kind in ("float32", "float64"):
        prefix = ">" if byteorder == "big" else "<"
        code = "f" if kind == "float32" else "d"
        expr = f"_encode_float(self.{ident}, {prefix + code!r})"
    elif kind == "zoned":
        sep, lead = _sign_flags(s)
        expr = (
            f"_encode_zoned(self.{ident}, {pf.length}, {s.decimal_digits}, "
            f"{s.is_signed!r}, {sep!r}, {lead!r}, {s.blank_when_zero!r}, {scale_p})"
        )
    elif kind == "national":
        expr = f"_encode_national(self.{ident}, {pf.length}, {s.justified!r})"
    else:
        expr = f"_encode_text(self.{ident}, {pf.length}, {s.justified!r})"
    return f"        buf[{pf.offset}:{end}] = {expr}"


def emit_python_record(
    record_name: str,
    placed: Sequence[PlacedField],
    record_size: int,
    *,
    charset: Charset = Charset.ASCII,
    endian: Endian = Endian.AUTO,
) -> str:
    """Emit a self-contained Python ``@dataclass`` with exact COBOL codecs."""
    cls_name = _pascal_name(record_name)
    py_charset = "cp037" if charset is Charset.EBCDIC else "latin-1"
    byteorder = _effective_byteorder(charset, endian)
    entries = _unique_names(placed, _snake_name, reserved=_PYTHON_RESERVED)
    pad_byte = "0x40" if charset is Charset.EBCDIC else "0x20"

    lines: list[str] = [
        f'"""Generated COBOL record codec for {record_name} (LRECL={record_size})."""',
        "",
        "from __future__ import annotations",
        "",
        "import struct as _struct",
        "from dataclasses import dataclass as _dataclass",
        "from decimal import Decimal as _Decimal",
        "",
        f"RECORD_LENGTH = {record_size}",
        f'CHARSET = "{py_charset}"',
        "",
        _PYTHON_CODEC_HELPERS,
        "",
        "@_dataclass",
        f"class {cls_name}:",
        f'    """Typed representation of COBOL record ``{record_name}``."""',
        "",
    ]
    for pf, ident in entries:
        s = pf.spec
        lines.append(
            f"    {ident}: {_py_type(s)}  # {s.name} PIC {s.picture or '-'} [{pf.offset}:{pf.offset + pf.length}]"
        )
    lines.extend(
        [
            "",
            "    @classmethod",
            f"    def decode(cls, data: bytes) -> {cls_name}:",
            "        if len(data) < RECORD_LENGTH:",
            '            raise ValueError(f"Expected at least {RECORD_LENGTH} bytes, got {len(data)}")',
            "        return cls(",
        ]
    )
    for pf, ident in entries:
        lines.append(f"            {ident}={_py_decode_expr(pf, byteorder)},")
    lines.extend(
        [
            "        )",
            "",
            "    def encode(self) -> bytes:",
            f"        buf = bytearray([{pad_byte}] * RECORD_LENGTH)",
        ]
    )
    for pf, ident in entries:
        lines.append(_py_encode_stmt(pf, ident, byteorder))
    lines.append("        return bytes(buf)")
    return "\n".join(lines).rstrip() + "\n"


def _java_bigint_cast(expr: str, jtype: str, decimals: int) -> str:
    if jtype == "java.math.BigDecimal":
        return f"new java.math.BigDecimal({expr}, {decimals})"
    if jtype == "int":
        return f"({expr}).intValueExact()"
    if jtype == "long":
        return f"({expr}).longValueExact()"
    return expr


def _java_to_bigint(ident: str, jtype: str, decimals: int) -> str:
    if jtype == "java.math.BigDecimal":
        return f"this.{ident}.movePointRight({decimals}).toBigInteger()"
    if jtype == "java.math.BigInteger":
        return f"this.{ident}"
    return f"java.math.BigInteger.valueOf(this.{ident})"


def _java_decode_expr(pf: PlacedField, byteorder: str) -> str:
    s = pf.spec
    kind = _field_kind(s)
    jtype = _java_type(pf)
    scale_p = _trailing_p(s)
    little = byteorder == "little" and (s.usage or "").upper() in (
        BINARY_NATIVE_USAGES | FLOAT_USAGES
    )
    order_lit = (
        "java.nio.ByteOrder.LITTLE_ENDIAN"
        if little
        else "java.nio.ByteOrder.BIG_ENDIAN"
    )
    if kind == "comp3":
        raw_expr = f"decodeComp3BigInt(data, {pf.offset}, {pf.length}, {scale_p})"
        return _java_bigint_cast(raw_expr, jtype, s.decimal_digits)
    if kind == "binary":
        raw_expr = (
            f"decodeBinaryBigInt(data, {pf.offset}, {pf.length}, "
            f"{str(s.is_signed).lower()}, {str(little).lower()}, {scale_p})"
        )
        return _java_bigint_cast(raw_expr, jtype, s.decimal_digits)
    if kind == "float32":
        return f"java.nio.ByteBuffer.wrap(data, {pf.offset}, {pf.length}).order({order_lit}).getFloat()"
    if kind == "float64":
        return f"java.nio.ByteBuffer.wrap(data, {pf.offset}, {pf.length}).order({order_lit}).getDouble()"
    if kind == "zoned":
        sep, lead = _sign_flags(s)
        raw_expr = (
            f"decodeZonedBigInt(data, {pf.offset}, {pf.length}, "
            f"{str(s.is_signed).lower()}, {str(sep).lower()}, {str(lead).lower()}, "
            f"{str(s.blank_when_zero).lower()}, {scale_p})"
        )
        return _java_bigint_cast(raw_expr, jtype, s.decimal_digits)
    if kind == "national":
        return f"decodeNational(data, {pf.offset}, {pf.length}, {str(s.justified).lower()})"
    return f"decodeText(data, {pf.offset}, {pf.length}, {str(s.justified).lower()})"


def _java_encode_stmt(pf: PlacedField, ident: str, byteorder: str) -> str:
    s = pf.spec
    kind = _field_kind(s)
    jtype = _java_type(pf)
    scale_p = _trailing_p(s)
    little = byteorder == "little" and (s.usage or "").upper() in (
        BINARY_NATIVE_USAGES | FLOAT_USAGES
    )
    order_lit = (
        "java.nio.ByteOrder.LITTLE_ENDIAN"
        if little
        else "java.nio.ByteOrder.BIG_ENDIAN"
    )
    if kind == "comp3":
        bi = _java_to_bigint(ident, jtype, s.decimal_digits)
        return f"        encodeComp3(buf, {pf.offset}, {pf.length}, {bi}, {str(s.is_signed).lower()}, {scale_p});"
    if kind == "binary":
        bi = _java_to_bigint(ident, jtype, s.decimal_digits)
        return f"        encodeBinary(buf, {pf.offset}, {pf.length}, {bi}, {str(little).lower()}, {scale_p});"
    if kind == "float32":
        return f"        java.nio.ByteBuffer.wrap(buf, {pf.offset}, {pf.length}).order({order_lit}).putFloat(this.{ident});"
    if kind == "float64":
        return f"        java.nio.ByteBuffer.wrap(buf, {pf.offset}, {pf.length}).order({order_lit}).putDouble(this.{ident});"
    if kind == "zoned":
        sep, lead = _sign_flags(s)
        bi = _java_to_bigint(ident, jtype, s.decimal_digits)
        return (
            f"        encodeZoned(buf, {pf.offset}, {pf.length}, {bi}, "
            f"{str(s.is_signed).lower()}, {str(sep).lower()}, {str(lead).lower()}, "
            f"{str(s.blank_when_zero).lower()}, {scale_p});"
        )
    if kind == "national":
        return f"        encodeNational(buf, {pf.offset}, {pf.length}, this.{ident}, {str(s.justified).lower()});"
    return f"        encodeText(buf, {pf.offset}, {pf.length}, this.{ident}, {str(s.justified).lower()});"


_JAVA_CODEC_HELPERS = """\
    private static final boolean IS_EBCDIC = "IBM037".equals(CHARSET.name());

    private static java.math.BigInteger applyTrailingPDecode(java.math.BigInteger value, int scalingP) {
        return scalingP > 0 ? value.multiply(java.math.BigInteger.TEN.pow(scalingP)) : value;
    }

    private static java.math.BigInteger applyTrailingPEncode(java.math.BigInteger value, int scalingP) {
        return scalingP > 0 ? value.divide(java.math.BigInteger.TEN.pow(scalingP)) : value;
    }

    private static String stripSpacePadding(String s, boolean leading) {
        if (leading) {
            int i = 0;
            while (i < s.length() && s.charAt(i) == ' ') {
                i++;
            }
            return s.substring(i);
        }
        int end = s.length();
        while (end > 0 && s.charAt(end - 1) == ' ') {
            end--;
        }
        return s.substring(0, end);
    }

    private static String decodeText(byte[] data, int offset, int length, boolean justified) {
        String s = new String(data, offset, length, CHARSET);
        return stripSpacePadding(s, justified);
    }

    private static void encodeText(byte[] buf, int offset, int length, String value, boolean justified) {
        byte[] src = (value == null ? "" : value).getBytes(CHARSET);
        byte pad = (byte) (IS_EBCDIC ? 0x40 : 0x20);
        java.util.Arrays.fill(buf, offset, offset + length, pad);
        if (src.length >= length) {
            int srcPos = justified ? (src.length - length) : 0;
            System.arraycopy(src, srcPos, buf, offset, length);
        } else {
            int dstPos = justified ? (offset + length - src.length) : offset;
            System.arraycopy(src, 0, buf, dstPos, src.length);
        }
    }

    private static String decodeNational(byte[] data, int offset, int length, boolean justified) {
        String s = new String(data, offset, length, java.nio.charset.StandardCharsets.UTF_16BE);
        return stripSpacePadding(s, justified);
    }

    private static void encodeNational(byte[] buf, int offset, int length, String value, boolean justified) {
        int units = length / 2;
        String text = value == null ? "" : value;
        if (text.length() > units) {
            if (justified) {
                int idx = text.length();
                int kept = 0;
                while (idx > 0) {
                    int cp = text.codePointBefore(idx);
                    int w = Character.charCount(cp);
                    if (kept + w > units) {
                        break;
                    }
                    kept += w;
                    idx -= w;
                }
                text = text.substring(idx);
            } else {
                int idx = 0;
                while (idx < text.length()) {
                    int cp = text.codePointAt(idx);
                    int w = Character.charCount(cp);
                    if (idx + w > units) {
                        break;
                    }
                    idx += w;
                }
                text = text.substring(0, idx);
            }
        }
        if (text.length() < units) {
            String spaces = " ".repeat(units - text.length());
            text = justified ? (spaces + text) : (text + spaces);
        }
        byte[] src = text.getBytes(java.nio.charset.StandardCharsets.UTF_16BE);
        System.arraycopy(src, 0, buf, offset, Math.min(src.length, length));
    }

    private static java.math.BigInteger decodeComp3BigInt(byte[] data, int offset, int length, int scalingP) {
        StringBuilder sb = new StringBuilder(length * 2);
        boolean neg = false;
        for (int i = 0; i < length; i++) {
            int b = data[offset + i] & 0xFF;
            sb.append((b >>> 4) & 0x0F);
            int lo = b & 0x0F;
            if (i < length - 1) {
                sb.append(lo);
            } else if (lo == 0x0B || lo == 0x0D) {
                neg = true;
            }
        }
        java.math.BigInteger val = new java.math.BigInteger(sb.length() == 0 ? "0" : sb.toString());
        if (neg) {
            val = val.negate();
        }
        return applyTrailingPDecode(val, scalingP);
    }

    private static void encodeComp3(byte[] buf, int offset, int length, java.math.BigInteger value, boolean signed, int scalingP) {
        java.math.BigInteger scaled = applyTrailingPEncode(value, scalingP);
        boolean neg = scaled.signum() < 0;
        String raw = scaled.abs().toString();
        int totalDigits = length * 2 - 1;
        String digits = raw.length() >= totalDigits
            ? raw.substring(raw.length() - totalDigits)
            : "0".repeat(totalDigits - raw.length()) + raw;
        int signNibble = signed ? (neg ? 0x0D : 0x0C) : 0x0F;
        for (int i = 0; i < length - 1; i++) {
            int hi = digits.charAt(2 * i) - '0';
            int lo = digits.charAt(2 * i + 1) - '0';
            buf[offset + i] = (byte) ((hi << 4) | lo);
        }
        int last = digits.charAt(totalDigits - 1) - '0';
        buf[offset + length - 1] = (byte) ((last << 4) | signNibble);
    }

    private static java.math.BigInteger decodeBinaryBigInt(
        byte[] data, int offset, int length, boolean signed, boolean littleEndian, int scalingP
    ) {
        byte[] slice = new byte[length];
        for (int i = 0; i < length; i++) {
            slice[i] = littleEndian ? data[offset + length - 1 - i] : data[offset + i];
        }
        java.math.BigInteger val = signed ? new java.math.BigInteger(slice) : new java.math.BigInteger(1, slice);
        return applyTrailingPDecode(val, scalingP);
    }

    private static void encodeBinary(
        byte[] buf, int offset, int length, java.math.BigInteger value, boolean littleEndian, int scalingP
    ) {
        java.math.BigInteger scaled = applyTrailingPEncode(value, scalingP);
        byte[] raw = scaled.toByteArray();
        byte fill = (byte) (scaled.signum() < 0 ? 0xFF : 0x00);
        byte[] big = new byte[length];
        java.util.Arrays.fill(big, fill);
        int copyLen = Math.min(raw.length, length);
        System.arraycopy(raw, raw.length - copyLen, big, length - copyLen, copyLen);
        for (int i = 0; i < length; i++) {
            buf[offset + i] = littleEndian ? big[length - 1 - i] : big[i];
        }
    }

    private static java.math.BigInteger decodeZonedBigInt(
        byte[] data, int offset, int length, boolean signed,
        boolean signSeparate, boolean signLeading, boolean blankWhenZero, int scalingP
    ) {
        byte pad = (byte) (IS_EBCDIC ? 0x40 : 0x20);
        boolean allPad = true;
        for (int i = 0; i < length; i++) {
            if (data[offset + i] != pad) {
                allPad = false;
                break;
            }
        }
        if (blankWhenZero && allPad) {
            return java.math.BigInteger.ZERO;
        }
        if (!signed) {
            String t = new String(data, offset, length, CHARSET).trim();
            return applyTrailingPDecode(new java.math.BigInteger(t.isEmpty() ? "0" : t), scalingP);
        }
        if (signSeparate) {
            String t = new String(data, offset, length, CHARSET).trim();
            if (signLeading) {
                return applyTrailingPDecode(new java.math.BigInteger(t), scalingP);
            }
            char signCh = t.charAt(t.length() - 1);
            java.math.BigInteger v = new java.math.BigInteger(t.substring(0, t.length() - 1));
            return applyTrailingPDecode(signCh == '-' ? v.negate() : v, scalingP);
        }
        int signIdx = signLeading ? offset : (offset + length - 1);
        int signByte = data[signIdx] & 0xFF;
        boolean neg = IS_EBCDIC
            ? ((signByte & 0xF0) == 0xB0 || (signByte & 0xF0) == 0xD0)
            : ((signByte & 0x40) != 0);
        char signDigit = IS_EBCDIC
            ? (char) ('0' + (signByte & 0x0F))
            : (char) (neg ? (signByte & ~0x40) : signByte);
        String digits = signLeading
            ? (signDigit + new String(data, offset + 1, length - 1, CHARSET))
            : (new String(data, offset, length - 1, CHARSET) + signDigit);
        java.math.BigInteger val = new java.math.BigInteger(digits.trim());
        return applyTrailingPDecode(neg ? val.negate() : val, scalingP);
    }

    private static void encodeZoned(
        byte[] buf, int offset, int length, java.math.BigInteger value, boolean signed,
        boolean signSeparate, boolean signLeading, boolean blankWhenZero, int scalingP
    ) {
        java.math.BigInteger scaled = applyTrailingPEncode(value, scalingP);
        byte pad = (byte) (IS_EBCDIC ? 0x40 : 0x20);
        if (blankWhenZero && scaled.signum() == 0) {
            java.util.Arrays.fill(buf, offset, offset + length, pad);
            return;
        }
        boolean neg = scaled.signum() < 0;
        String raw = scaled.abs().toString();
        if (signSeparate) {
            int digitW = Math.max(1, length - 1);
            String digits = raw.length() >= digitW
                ? raw.substring(raw.length() - digitW)
                : "0".repeat(digitW - raw.length()) + raw;
            String text = signLeading ? ((neg ? "-" : "+") + digits) : (digits + (neg ? "-" : "+"));
            byte[] encoded = text.getBytes(CHARSET);
            System.arraycopy(encoded, 0, buf, offset, Math.min(encoded.length, length));
            return;
        }
        String digits = raw.length() >= length
            ? raw.substring(raw.length() - length)
            : "0".repeat(length - raw.length()) + raw;
        byte[] encoded = digits.getBytes(CHARSET);
        System.arraycopy(encoded, 0, buf, offset, length);
        if (signed) {
            int idx = signLeading ? 0 : (length - 1);
            int d = digits.charAt(idx) - '0';
            buf[offset + idx] = IS_EBCDIC
                ? (byte) ((neg ? 0xD0 : 0xC0) | d)
                : (byte) (('0' + d) | (neg ? 0x40 : 0x00));
        }
    }"""


def emit_java_record(
    record_name: str,
    placed: Sequence[PlacedField],
    record_size: int,
    *,
    charset: Charset = Charset.ASCII,
    endian: Endian = Endian.AUTO,
) -> str:
    """Emit a self-contained Java record class with COBOL byte codecs."""
    cls_name = _pascal_name(record_name)
    java_charset = "IBM037" if charset is Charset.EBCDIC else "ISO-8859-1"
    pad_byte = "0x40" if charset is Charset.EBCDIC else "0x20"
    byteorder = _effective_byteorder(charset, endian)
    entries = _unique_names(placed, _camel_name, reserved=_JAVA_RESERVED)

    lines: list[str] = [
        f"// Generated COBOL record codec for {record_name} (LRECL={record_size})",
        "",
        f"public record {cls_name}(",
    ]
    for idx, (pf, ident) in enumerate(entries):
        comma = "," if idx < len(entries) - 1 else ""
        s = pf.spec
        lines.append(
            f"    {_java_type(pf)} {ident}{comma} // {s.name} PIC {s.picture or '-'} [{pf.offset}:{pf.offset + pf.length}]"
        )
    lines.extend(
        [
            ") {",
            f"    public static final int RECORD_LENGTH = {record_size};",
            f'    public static final java.nio.charset.Charset CHARSET = java.nio.charset.Charset.forName("{java_charset}");',
            "",
            f"    public static {cls_name} decode(byte[] data) {{",
            "        if (data.length < RECORD_LENGTH) {",
            '            throw new IllegalArgumentException("Expected at least " + RECORD_LENGTH + " bytes");',
            "        }",
            f"        return new {cls_name}(",
        ]
    )
    for idx, (pf, _) in enumerate(entries):
        comma = "," if idx < len(entries) - 1 else ""
        lines.append(f"            {_java_decode_expr(pf, byteorder)}{comma}")
    lines.extend(
        [
            "        );",
            "    }",
            "",
            "    public byte[] encode() {",
            "        byte[] buf = new byte[RECORD_LENGTH];",
            f"        java.util.Arrays.fill(buf, (byte) {pad_byte});",
        ]
    )
    for pf, ident in entries:
        lines.append(_java_encode_stmt(pf, ident, byteorder))
    lines.extend(["        return buf;", "    }", "", _JAVA_CODEC_HELPERS, "}"])
    return "\n".join(lines) + "\n"
