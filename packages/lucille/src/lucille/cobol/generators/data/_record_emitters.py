"""Typed Python and Java record-class emitters with exact COBOL byte codecs.

Emits self-contained, zero-dependency record classes that decode and encode
real COBOL record bytes (ASCII / EBCDIC cp037 DISPLAY, signed zoned decimal,
COMP-3 packed decimal, COMP/COMP-4/COMP-5 binary, COMP-1/COMP-2 IEEE floats)
at the exact offsets computed by :mod:`lucille.cobol.generators.data.views`.
"""

from __future__ import annotations

import re
import sys
from collections.abc import Sequence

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
    placed: Sequence[PlacedField], namer: object
) -> list[tuple[PlacedField, str]]:
    """Assign collision-free identifier names for every non-filler placed field."""
    seen: dict[str, int] = {}
    out: list[tuple[PlacedField, str]] = []
    fn = namer if callable(namer) else _snake_name
    for pf in placed:
        if pf.spec.is_filler:
            continue
        base = str(fn(pf.spec.column))
        count = seen.get(base, 0)
        seen[base] = count + 1
        ident = base if count == 0 else f"{base}_{count + 1}"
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
    if spec.category is FieldCategory.NUMERIC:
        return "zoned"
    return "text"


def _py_type(spec: FieldSpec) -> str:
    kind = _field_kind(spec)
    if kind in ("float32", "float64"):
        return "float"
    if kind in ("comp3", "binary", "zoned"):
        return "Decimal" if spec.decimal_digits > 0 else "int"
    return "str"


def _java_type(spec: FieldSpec) -> str:
    kind = _field_kind(spec)
    if kind == "float32":
        return "float"
    if kind == "float64":
        return "double"
    if kind in ("comp3", "binary", "zoned"):
        if spec.decimal_digits > 0:
            return "BigDecimal"
        return "int" if spec.integer_digits <= 9 else "long"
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


def _decode_text(buf: bytes) -> str:
    return buf.decode(CHARSET).rstrip(" ")


def _encode_text(value: str, width: int) -> bytes:
    encoded = value.encode(CHARSET)[:width]
    pad = b"\\x40" if _EBCDIC else b" "
    return encoded.ljust(width, pad)


def _decode_comp3(buf: bytes, decimals: int) -> int | Decimal:
    nibbles = buf.hex().upper()
    digits, sign = nibbles[:-1], nibbles[-1]
    neg = sign in ("B", "D")
    num = int(digits) if digits else 0
    if neg:
        num = -num
    if decimals > 0:
        return Decimal(num) / (Decimal(10) ** decimals)
    return num


def _encode_comp3(
    value: int | Decimal, width: int, decimals: int, signed: bool
) -> bytes:
    scaled = int(Decimal(value) * (Decimal(10) ** decimals))
    neg = scaled < 0
    digits = str(abs(scaled)).zfill(width * 2 - 1)[-(width * 2 - 1) :]
    sign = ("D" if neg else "C") if signed else "F"
    return bytes.fromhex(digits + sign)


def _decode_binary(buf: bytes, decimals: int, signed: bool, order: str) -> int | Decimal:
    num = int.from_bytes(buf, order, signed=signed)  # type: ignore[arg-type]
    if decimals > 0:
        return Decimal(num) / (Decimal(10) ** decimals)
    return num


def _encode_binary(
    value: int | Decimal, width: int, decimals: int, signed: bool, order: str
) -> bytes:
    scaled = int(Decimal(value) * (Decimal(10) ** decimals))
    return scaled.to_bytes(width, order, signed=signed)  # type: ignore[arg-type]


def _decode_zoned(buf: bytes, decimals: int, signed: bool) -> int | Decimal:
    if not signed:
        text = buf.decode(CHARSET).strip() or "0"
        num = int(text)
    elif _EBCDIC:
        body = buf[:-1].decode(CHARSET) if len(buf) > 1 else ""
        last = buf[-1]
        neg = (last & 0xF0) in (0xB0, 0xD0)
        num = int(body + str(last & 0x0F))
        if neg:
            num = -num
    else:
        body = buf[:-1].decode("ascii") if len(buf) > 1 else ""
        last = buf[-1]
        neg = bool(last & 0x40)
        num = int(body + chr((last & ~0x40) if neg else last))
        if neg:
            num = -num
    if decimals > 0:
        return Decimal(num) / (Decimal(10) ** decimals)
    return num


def _encode_zoned(
    value: int | Decimal,
    width: int,
    decimals: int,
    signed: bool,
    sign_separate: bool = False,
    sign_leading: bool = False,
) -> bytes:
    scaled = int(Decimal(value) * (Decimal(10) ** decimals))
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
    prefix = digits[:-1].encode(CHARSET)
    last_digit = int(digits[-1])
    if _EBCDIC:
        zone = 0xD0 if neg else 0xC0
        return prefix + bytes([zone | last_digit])
    last_byte = ord(digits[-1]) | (0x40 if neg else 0x00)
    return prefix + bytes([last_byte])


def _decode_float(buf: bytes, fmt: str) -> float:
    return float(struct.unpack(fmt, buf)[0])


def _encode_float(value: float, fmt: str) -> bytes:
    return struct.pack(fmt, float(value))
"""


def _py_decode_expr(pf: PlacedField, byteorder: str) -> str:
    s = pf.spec
    sl = f"data[{pf.offset}:{pf.offset + pf.length}]"
    kind = _field_kind(s)
    if kind == "comp3":
        return f"_decode_comp3({sl}, {s.decimal_digits})"
    if kind == "binary":
        order = byteorder if (s.usage or "").upper() in BINARY_NATIVE_USAGES else "big"
        return f"_decode_binary({sl}, {s.decimal_digits}, {s.is_signed!r}, {order!r})"
    if kind == "float32":
        prefix = ">" if byteorder == "big" else "<"
        return f"_decode_float({sl}, {prefix + 'f'!r})"
    if kind == "float64":
        prefix = ">" if byteorder == "big" else "<"
        return f"_decode_float({sl}, {prefix + 'd'!r})"
    if kind == "zoned":
        return f"_decode_zoned({sl}, {s.decimal_digits}, {s.is_signed!r})"
    return f"_decode_text({sl})"


def _py_encode_stmt(pf: PlacedField, ident: str, byteorder: str) -> str:
    s = pf.spec
    end = pf.offset + pf.length
    kind = _field_kind(s)
    if kind == "comp3":
        expr = f"_encode_comp3(self.{ident}, {pf.length}, {s.decimal_digits}, {s.is_signed!r})"
    elif kind == "binary":
        order = byteorder if (s.usage or "").upper() in BINARY_NATIVE_USAGES else "big"
        expr = f"_encode_binary(self.{ident}, {pf.length}, {s.decimal_digits}, {s.is_signed!r}, {order!r})"
    elif kind == "float32":
        prefix = ">" if byteorder == "big" else "<"
        expr = f"_encode_float(self.{ident}, {prefix + 'f'!r})"
    elif kind == "float64":
        prefix = ">" if byteorder == "big" else "<"
        expr = f"_encode_float(self.{ident}, {prefix + 'd'!r})"
    elif kind == "zoned":
        sign_clause = (s.sign_clause or "").upper()
        if "SEPARATE" in sign_clause:
            lead = "LEADING" in sign_clause
            expr = f"_encode_zoned(self.{ident}, {pf.length}, {s.decimal_digits}, {s.is_signed!r}, True, {lead!r})"
        else:
            expr = f"_encode_zoned(self.{ident}, {pf.length}, {s.decimal_digits}, {s.is_signed!r})"
    else:
        expr = f"_encode_text(self.{ident}, {pf.length})"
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
    py_charset = "cp037" if charset is Charset.EBCDIC else "ascii"
    byteorder = _effective_byteorder(charset, endian)
    entries = _unique_names(placed, _snake_name)
    needs_decimal = any(_py_type(pf.spec) == "Decimal" for pf, _ in entries)
    pad_byte = "0x40" if charset is Charset.EBCDIC else "0x20"

    lines: list[str] = [
        f'"""Generated COBOL record codec for {record_name} (LRECL={record_size})."""',
        "",
        "from __future__ import annotations",
        "",
        "import struct",
        "from dataclasses import dataclass",
        "from decimal import Decimal",
        "",
        f"RECORD_LENGTH: int = {record_size}",
        f'CHARSET: str = "{py_charset}"',
        "",
        _PYTHON_CODEC_HELPERS.rstrip(),
        "",
        "",
        "@dataclass",
        f"class {cls_name}:",
        f'    """Typed record class for COBOL 01 {record_name}."""',
        "",
    ]
    if not entries:
        lines.append("    pass")
    else:
        for pf, ident in entries:
            s = pf.spec
            comment = f"  # {s.name} PIC {s.picture or '-'} ({s.usage or 'DISPLAY'}) [{pf.offset}:{pf.offset + pf.length}]"
            lines.append(f"    {ident}: {_py_type(s)}{comment}")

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
    if not needs_decimal:
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def _java_decode_expr(pf: PlacedField) -> str:
    s = pf.spec
    kind = _field_kind(s)
    jtype = _java_type(s)
    if kind == "comp3":
        if jtype == "BigDecimal":
            return f"decodeComp3Decimal(data, {pf.offset}, {pf.length}, {s.decimal_digits})"
        cast = "(int) " if jtype == "int" else ""
        return f"{cast}decodeComp3Long(data, {pf.offset}, {pf.length})"
    if kind == "binary":
        if jtype == "BigDecimal":
            return f"BigDecimal.valueOf(decodeBinary(data, {pf.offset}, {pf.length}), {s.decimal_digits})"
        cast = "(int) " if jtype == "int" else ""
        return f"{cast}decodeBinary(data, {pf.offset}, {pf.length})"
    if kind == "float32":
        return f"ByteBuffer.wrap(data, {pf.offset}, {pf.length}).getFloat()"
    if kind == "float64":
        return f"ByteBuffer.wrap(data, {pf.offset}, {pf.length}).getDouble()"
    if kind == "zoned":
        if jtype == "BigDecimal":
            return f"new BigDecimal(decodeText(data, {pf.offset}, {pf.length})).movePointLeft({s.decimal_digits})"
        parse_fn = "Integer.parseInt" if jtype == "int" else "Long.parseLong"
        return f"{parse_fn}(decodeText(data, {pf.offset}, {pf.length}))"
    return f"decodeText(data, {pf.offset}, {pf.length})"


def _java_encode_stmt(pf: PlacedField, ident: str) -> str:
    s = pf.spec
    kind = _field_kind(s)
    jtype = _java_type(s)
    if kind == "comp3":
        if jtype == "BigDecimal":
            return f"        encodeComp3(buf, {pf.offset}, {pf.length}, this.{ident}.movePointRight({s.decimal_digits}).longValue(), {str(s.is_signed).lower()});"
        return f"        encodeComp3(buf, {pf.offset}, {pf.length}, this.{ident}, {str(s.is_signed).lower()});"
    if kind == "binary":
        if jtype == "BigDecimal":
            return f"        encodeBinary(buf, {pf.offset}, {pf.length}, this.{ident}.movePointRight({s.decimal_digits}).longValue());"
        return f"        encodeBinary(buf, {pf.offset}, {pf.length}, this.{ident});"
    if kind == "float32":
        return f"        ByteBuffer.wrap(buf, {pf.offset}, {pf.length}).putFloat(this.{ident});"
    if kind == "float64":
        return f"        ByteBuffer.wrap(buf, {pf.offset}, {pf.length}).putDouble(this.{ident});"
    if kind == "zoned":
        if jtype == "BigDecimal":
            return f"        encodeZoned(buf, {pf.offset}, {pf.length}, this.{ident}.movePointRight({s.decimal_digits}).longValue());"
        return f"        encodeZoned(buf, {pf.offset}, {pf.length}, this.{ident});"
    return f"        encodeText(buf, {pf.offset}, {pf.length}, this.{ident});"


_JAVA_CODEC_HELPERS = """\
    private static String decodeText(byte[] data, int offset, int length) {
        return new String(data, offset, length, CHARSET).stripTrailing();
    }

    private static void encodeText(byte[] buf, int offset, int length, String value) {
        byte[] src = (value == null ? "" : value).getBytes(CHARSET);
        int n = Math.min(src.length, length);
        System.arraycopy(src, 0, buf, offset, n);
    }

    private static long decodeComp3Long(byte[] data, int offset, int length) {
        long acc = 0;
        for (int i = 0; i < length; i++) {
            int b = data[offset + i] & 0xFF;
            int hi = (b >>> 4) & 0x0F;
            int lo = b & 0x0F;
            acc = acc * 10 + hi;
            if (i < length - 1) {
                acc = acc * 10 + lo;
            } else if (lo == 0x0B || lo == 0x0D) {
                acc = -acc;
            }
        }
        return acc;
    }

    private static BigDecimal decodeComp3Decimal(byte[] data, int offset, int length, int scale) {
        return BigDecimal.valueOf(decodeComp3Long(data, offset, length), scale);
    }

    private static void encodeComp3(byte[] buf, int offset, int length, long value, boolean signed) {
        boolean neg = value < 0;
        long absVal = Math.abs(value);
        int signNibble = signed ? (neg ? 0x0D : 0x0C) : 0x0F;
        int pos = offset + length - 1;
        buf[pos] = (byte) (((absVal % 10) << 4) | signNibble);
        absVal /= 10;
        for (int i = length - 2; i >= 0; i--) {
            int lo = (int) (absVal % 10);
            absVal /= 10;
            int hi = (int) (absVal % 10);
            absVal /= 10;
            buf[offset + i] = (byte) ((hi << 4) | lo);
        }
    }

    private static long decodeBinary(byte[] data, int offset, int length) {
        long acc = (data[offset] < 0) ? -1L : 0L;
        for (int i = 0; i < length; i++) {
            acc = (acc << 8) | (data[offset + i] & 0xFFL);
        }
        return acc;
    }

    private static void encodeBinary(byte[] buf, int offset, int length, long value) {
        for (int i = length - 1; i >= 0; i--) {
            buf[offset + i] = (byte) (value & 0xFFL);
            value >>>= 8;
        }
    }

    private static void encodeZoned(byte[] buf, int offset, int length, long value) {
        String digits = String.format("%0" + length + "d", Math.abs(value));
        encodeText(buf, offset, length, digits.substring(digits.length() - length));
    }"""


def emit_java_record(
    record_name: str,
    placed: Sequence[PlacedField],
    record_size: int,
    *,
    charset: Charset = Charset.ASCII,
) -> str:
    """Emit a self-contained Java record class with COBOL byte codecs."""
    cls_name = _pascal_name(record_name)
    java_charset = "IBM037" if charset is Charset.EBCDIC else "US-ASCII"
    pad_byte = "0x40" if charset is Charset.EBCDIC else "0x20"
    entries = _unique_names(placed, _camel_name)

    lines: list[str] = [
        f"// Generated COBOL record codec for {record_name} (LRECL={record_size})",
        "import java.math.BigDecimal;",
        "import java.nio.ByteBuffer;",
        "import java.nio.charset.Charset;",
        "import java.util.Arrays;",
        "",
        f"public record {cls_name}(",
    ]
    for idx, (pf, ident) in enumerate(entries):
        comma = "," if idx < len(entries) - 1 else ""
        s = pf.spec
        lines.append(
            f"    {_java_type(s)} {ident}{comma} // {s.name} PIC {s.picture or '-'} [{pf.offset}:{pf.offset + pf.length}]"
        )
    lines.extend(
        [
            ") {",
            f"    public static final int RECORD_LENGTH = {record_size};",
            f'    public static final Charset CHARSET = Charset.forName("{java_charset}");',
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
        lines.append(f"            {_java_decode_expr(pf)}{comma}")
    lines.extend(
        [
            "        );",
            "    }",
            "",
            "    public byte[] encode() {",
            "        byte[] buf = new byte[RECORD_LENGTH];",
            f"        Arrays.fill(buf, (byte) {pad_byte});",
        ]
    )
    for pf, ident in entries:
        lines.append(_java_encode_stmt(pf, ident))
    lines.extend(["        return buf;", "    }", "", _JAVA_CODEC_HELPERS, "}"])
    return "\n".join(lines) + "\n"
