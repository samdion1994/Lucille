"""Reading a source member: one decoding policy for every language.

A mainframe source member reaches lucille as UTF-8, as a Windows / Micro
Focus code page (cp1252, ISO-8859-1), or still in EBCDIC (an FTP
``binary`` download, a ``zowe files download --binary``). Every reader of
source text -- a COBOL program or copybook, a JCL deck or PROC, a PL/I or
assembler member -- goes through :func:`read_source` (or
:func:`decode_source` for bytes already in memory), so two commands cannot
disagree about a file's text or its line numbers.

The policy, in order (decided on the first 64 KB, see :func:`detect_encoding`):

1. a byte-order mark: UTF-8 (``utf-8-sig``) or UTF-16;
2. UTF-8 (pure ASCII included);
3. EBCDIC (``cp037``), when the bytes read as EBCDIC look more like
   source text than they do read as ASCII;
4. cp1252, for 8-bit text that is not UTF-8;
5. latin-1, when a byte is one of the five cp1252 leaves undefined.

When the sample said UTF-8 or cp1252 but a byte past it does not decode
that way, the whole member falls through to cp1252, then latin-1 (step 4
and 5 on all of it), rather than turning that byte into U+FFFD.

The decoded text is then normalised: CR LF and a lone CR become LF (as text
mode does), and EBCDIC text has its NL (0x15) record separators turned into
LF, or, when it has no separators at all, is cut into 80-column records.

JSON, TOML and report files are not source members: they stay strict UTF-8
and do not come here.
"""

from __future__ import annotations

import builtins
import codecs
import errno
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

__all__ = [
    "SourceDecodeError",
    "decode_bytes",
    "decode_source",
    "detect_encoding",
    "detect_file_encoding",
    "is_ebcdic_codec",
    "normalize_newlines",
    "read_source",
]

#: Number of bytes examined when detecting encoding. Bounding the sample keeps
#: detection O(1) for very large members while sampling far more context
#: than any realistic member needs to be classified.
DETECT_PREFIX_BYTES = 64 * 1024

#: Characters plausible in mainframe source text. Candidate decodings are
#: scored by the proportion of their characters drawn from this set. Includes
#: tab, LF, CR and NEL (U+0085 -- what cp037 decodes the EBCDIC NL byte 0x15
#: to).
_SOURCE_TEXT_CHARS = frozenset(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    "abcdefghijklmnopqrstuvwxyz"
    "0123456789"
    " .,;:'\"()<>=+-*/$"
    "\t\n\r\x85"
)

#: Byte values of the ASCII subset of _SOURCE_TEXT_CHARS, so the ASCII-side
#: plausibility score can be computed directly from bytes (no trial decode).
_SOURCE_TEXT_BYTES = frozenset(ord(ch) for ch in _SOURCE_TEXT_CHARS if ord(ch) < 0x80)

#: The same set as a ``bytes`` deletion table for :meth:`bytes.translate`.
_SOURCE_BYTES = bytes(sorted(_SOURCE_TEXT_BYTES))

#: Printable ASCII plus tab, LF and CR.
_ASCII_PRINTABLE = bytes(range(0x20, 0x7F)) + b"\t\n\r"

#: High-signal keywords used as a scoring tiebreaker between candidate
#: decodings (searched case-insensitively). They are COBOL's, the language
#: whose members most often arrive still in EBCDIC; other text is decided
#: by its character set alone.
_SOURCE_KEYWORDS = ("DIVISION", "SECTION", "PIC", "COPY", "VALUE", "FILLER")

#: U+FFFD REPLACEMENT CHARACTER -- emitted by Python's ``errors="replace"``
#: decoding when a byte cannot be mapped to the target codec. Scanned for
#: after decoding to detect lossy conversions and surface them as warnings.
_REPLACEMENT_CHARACTER = "�"

#: Record length of a z/OS source member (RECFM=FB, LRECL=80).
SOURCE_RECORD_LENGTH = 80

#: How a lossy-decode warning or a strict-mode error starts telling the reader
#: to name the encoding ("<hint> explicitly ...", "<hint> to the correct codec").
_DEFAULT_HINT = "Name the source encoding"


class SourceDecodeError(ValueError):
    """A member that cannot be read or decoded under the requested policy.

    Attributes:
        path: The file (or label) that failed.
        details: What went wrong.
    """

    def __init__(self, path: str, details: str) -> None:
        self.path = path
        self.details = details
        super().__init__(f"Encoding error for file '{path}': {details}")


def _score_plausibility(text: str, *, newline_bonus: bool) -> float:
    """Score how plausibly *text* is source text (higher is more plausible).

    Base score is the proportion of characters in the source charset (0..1);
    keyword hits add up to +0.3 and a matching newline convention adds +0.05.
    """
    if not text:
        return 0.0
    in_charset = sum(1 for ch in text if ch in _SOURCE_TEXT_CHARS)
    score = in_charset / len(text)
    upper = text.upper()
    keyword_hits = sum(1 for kw in _SOURCE_KEYWORDS if kw in upper)
    score += 0.1 * min(keyword_hits, 3)
    if newline_bonus:
        score += 0.05
    return score


def _try_strict_utf8(prefix: bytes, truncated: bool) -> str | None:
    """Strict-decode *prefix* as UTF-8, tolerating a truncation-split tail.

    When *truncated* is True the prefix may end mid multi-byte sequence; a
    decode error within the final 4 bytes is retried on the shortened prefix
    so a valid UTF-8 file is not misclassified because of the sample cut.
    Returns the decoded text, or None if the bytes are not valid UTF-8.
    """
    try:
        return prefix.decode("utf-8")
    except UnicodeDecodeError as exc:
        if truncated and exc.start >= len(prefix) - 4:
            try:
                return prefix[: exc.start].decode("utf-8")
            except UnicodeDecodeError:
                return None
        return None


def _single_byte_codec(data: bytes) -> str:
    """The codec for ASCII-shaped text that is *not* valid UTF-8.

    Such a file carries bytes >= 0x80 that are not UTF-8 sequences -- in
    practice a Windows / Micro Focus shop's cp1252 (or ISO-8859-1) member,
    with an accented ``VALUE 'CAFÉ'`` or a ``€`` in a comment. Labelling it
    ``'ascii'`` would turn every accented character into U+FFFD. cp1252 is a
    superset of ISO-8859-1's printable range; the five bytes it leaves
    undefined fall back to latin-1, which maps every byte.
    """
    if data.isascii():
        return "ascii"
    try:
        data.decode("cp1252")
    except UnicodeDecodeError:
        return "latin-1"
    return "cp1252"


def _bom_encoding(prefix: bytes, *, truncated: bool = False) -> str | None:
    """``'utf-8-sig'`` / ``'utf-16'`` for a byte-order mark, else None.

    A UTF-16 "BOM" counts only when the text behind it is plausible source
    text (not binary junk that happens to start with FF FE). When *truncated*
    is True a 4-byte surrogate pair split across the sample boundary is
    dropped before scoring, as :func:`_try_strict_utf8` does for UTF-8.
    """
    if prefix.startswith(b"\xef\xbb\xbf"):
        return "utf-8-sig"
    if prefix.startswith((b"\xff\xfe", b"\xfe\xff")):
        probe = prefix[: len(prefix) - (len(prefix) % 2)]
        try:
            decoded_utf16 = probe.decode("utf-16")
        except UnicodeDecodeError as exc:
            if not (truncated and exc.start >= len(probe) - 2):
                return None
            try:
                decoded_utf16 = probe[: exc.start].decode("utf-16")
            except UnicodeDecodeError:
                return None
        if decoded_utf16 and (
            _score_plausibility(decoded_utf16, newline_bonus=False) >= 0.6
        ):
            return "utf-16"
    return None


@dataclass(frozen=True)
class _ByteStats:
    """One pass over the sample: printability, charset and newlines."""

    ascii_printable: int
    ascii_source_chars: int
    has_ascii_newline: bool
    has_ebcdic_newline: bool

    @classmethod
    def of(cls, prefix: bytes) -> _ByteStats:
        # Counted with bytes.translate (C speed), not a Python byte loop:
        # every search-style tool decodes each member it scans.
        size = len(prefix)
        return cls(
            ascii_printable=size - len(prefix.translate(None, _ASCII_PRINTABLE)),
            ascii_source_chars=size - len(prefix.translate(None, _SOURCE_BYTES)),
            has_ascii_newline=b"\n" in prefix or b"\r" in prefix,
            has_ebcdic_newline=b"\x15" in prefix or b"\x25" in prefix,
        )


def detect_encoding(data: bytes) -> str:
    """Detect the character encoding of *data* using pure-Python heuristics.

    Applied to a bounded prefix (first 64 KB) with a single byte pass plus at
    most two trial decodes:

    1. Byte-order marks are decisive: UTF-8 BOM -> ``'utf-8-sig'``; a UTF-16
       BOM whose decoded text is plausible source text -> ``'utf-16'``.
    2. ASCII/UTF-8 line endings (0x0A/0x0D) with >=95% ASCII printables are
       decisive for ASCII/UTF-8.
    3. Strict UTF-8 trial decode: success with multi-byte characters present
       is decisive for UTF-8.
    4. Otherwise, compare plausibility scores of the bytes read as ASCII
       versus decoded as EBCDIC (proportion of characters in the source
       charset, EBCDIC newline bytes 0x15 NL / 0x25 LF vs ASCII 0x0A/0x0D,
       and COBOL keyword hits as a tiebreaker).

    Single-byte EBCDIC codecs (cp037, cp500, ...) decode every byte sequence
    without error and agree on the entire source character set (letters,
    digits, space, common punctuation), so variants cannot be distinguished
    by content. cp037 (the most common IBM mainframe EBCDIC encoding) is
    returned as the canonical EBCDIC label; a caller needing a specific
    variant (cp1047, cp500, cp273) names it as the encoding instead.

    Args:
        data: The member's bytes (only the first 64 KB are examined).

    Returns:
        ``'utf-8-sig'``, ``'utf-8'``, ``'utf-16'``, ``'cp037'`` for EBCDIC,
        ``'cp1252'`` / ``'latin-1'`` for 8-bit ASCII-shaped text that is not
        valid UTF-8, or ``'ascii'``.
    """
    truncated = len(data) > DETECT_PREFIX_BYTES
    prefix = data[:DETECT_PREFIX_BYTES]

    if not prefix:
        return "utf-8"

    # --- Decisive check 1: byte-order marks -------------------------------
    bom = _bom_encoding(prefix, truncated=truncated)
    if bom is not None:
        return bom

    # --- Single byte pass: printability, charset and newline conventions ---
    stats = _ByteStats.of(prefix)
    printable_ratio = stats.ascii_printable / len(prefix)

    # Trial decode 1: strict UTF-8 on the bounded prefix.
    utf8_text = _try_strict_utf8(prefix, truncated)

    # --- Decisive check 2: ASCII line endings + overwhelmingly printable ---
    if stats.has_ascii_newline and printable_ratio >= 0.95:
        return "utf-8" if utf8_text is not None else _single_byte_codec(prefix)

    # --- Decisive check 3: valid UTF-8 with real multi-byte characters -----
    if utf8_text is not None and any(ord(ch) > 0x7F for ch in utf8_text):
        return "utf-8"

    # --- Comparative scoring: ASCII vs EBCDIC plausibility -----------------
    # ASCII side is scored straight from the byte pass (keywords searched on
    # the raw bytes); EBCDIC side uses trial decode 2 (cp037 -- cp500 scores
    # identically on the source charset, see docstring).
    ascii_score = stats.ascii_source_chars / len(prefix)
    upper_bytes = prefix.upper()
    ascii_keyword_hits = sum(
        1 for kw in _SOURCE_KEYWORDS if kw.encode("ascii") in upper_bytes
    )
    ascii_score += 0.1 * min(ascii_keyword_hits, 3)
    if stats.has_ascii_newline:
        ascii_score += 0.05

    ebcdic_text = prefix.decode("cp037")
    ebcdic_score = _score_plausibility(
        ebcdic_text, newline_bonus=stats.has_ebcdic_newline
    )

    if ebcdic_score > ascii_score:
        return "cp037"

    return "utf-8" if utf8_text is not None else _single_byte_codec(prefix)


def is_ebcdic_codec(encoding: str) -> bool:
    """True when *encoding* names an EBCDIC code page (cp037, cp500,
    cp1047, cp273, cp1140, ...). Decided by what the codec does to the
    bytes of ``ABC`` rather than by a list of names, so a variant this
    module never heard of is classified correctly too."""
    try:
        return b"\xc1\xc2\xc3".decode(encoding) == "ABC"
    except (LookupError, UnicodeDecodeError):
        return False


def _normalize_record_separators(text: str, encoding: str) -> str:
    """Turn the EBCDIC NL record separator into ``\\n``.

    On z/OS a text member's records end in NL (0x15), which every EBCDIC
    codec decodes to U+0085 -- a character no line splitter downstream
    treats as a line break, so the whole member would read as ONE line.
    :func:`detect_encoding` already scores 0x15 as the EBCDIC newline; this
    makes the decoded text agree with it. LF (0x25 -> ``\\n``) and CR LF
    (0x0D 0x25) records are untouched; a CR NL pair collapses to one break.
    ASCII/UTF-8 text is never rewritten: U+0085 there is ordinary (if odd)
    text, not a record boundary.
    """
    if "\x85" not in text or not is_ebcdic_codec(encoding):
        return text
    return text.replace("\r\x85", "\n").replace("\x85", "\n")


def _frame_unseparated_records(
    text: str,
    encoding: str,
    source_label: str,
    warnings: list[str] | None,
) -> str:
    """Split EBCDIC text with no record separators into 80-column records.

    A member downloaded in binary from a RECFM=FB LRECL=80 dataset (FTP
    ``binary``, ``zowe files download --binary``) is a run of 80-byte records
    with no NL or LF between them. Read as one line, a fixed-format pass
    keeps columns 8-72 of it and silently drops every later record. Such
    text whose length is a multiple of 80 is split into records (a single
    trailing separator is allowed); other lengths are left as one line with
    a warning, since no record length can be inferred. ASCII/UTF-8 text is
    never split.
    """
    body = text[:-1] if text.endswith("\n") else text
    if (
        len(body) <= SOURCE_RECORD_LENGTH
        or "\n" in body
        or "\r" in body
        or not is_ebcdic_codec(encoding)
    ):
        return text
    if len(body) % SOURCE_RECORD_LENGTH == 0:
        records = [
            body[start : start + SOURCE_RECORD_LENGTH]
            for start in range(0, len(body), SOURCE_RECORD_LENGTH)
        ]
        return "\n".join(records) + text[len(body) :]
    if warnings is not None:
        warnings.append(
            f"'{source_label}' has no record separators and is one line of "
            f"{len(body)} characters: it looks like fixed-length records, but "
            f"{len(body)} is not a multiple of {SOURCE_RECORD_LENGTH}, so it "
            "was read as one line and fixed-format columns past 72 are lost"
        )
    return text


def decode_bytes(
    content: bytes,
    encoding: str,
    *,
    source_label: str = "<content>",
    warnings: list[str] | None = None,
    errors: str = "replace",
    hint: str = _DEFAULT_HINT,
) -> str:
    """Decode *content* as *encoding*, then frame EBCDIC records.

    With ``errors="replace"`` unmappable bytes become U+FFFD and a warning
    (with the count, naming *source_label*, ending in *hint*) is appended
    to *warnings*; an unknown codec name falls back to ASCII with
    replacement. With ``errors="strict"`` any undecodable byte, or an
    unknown codec, raises :class:`SourceDecodeError` with the byte offset.
    Any other registered handler (``"ignore"``, ``"surrogateescape"``, ...)
    is passed to :meth:`bytes.decode` as is, with no warning.
    Newlines are not normalised here (see :func:`decode_source`).

    Raises:
        SourceDecodeError: As above.
        ValueError: If *errors* names no registered error handler.
    """
    try:
        codecs.lookup_error(errors)
    except LookupError as exc:
        raise ValueError(f"unknown encoding errors handler {errors!r}") from exc

    if errors == "strict":
        try:
            text = _normalize_record_separators(
                content.decode(encoding, errors="strict"), encoding
            )
        except UnicodeDecodeError as e:
            raise SourceDecodeError(
                source_label,
                f"Cannot decode byte 0x{content[e.start]:02x} at offset "
                f"{e.start} as {encoding}: {e.reason} "
                f"(encoding_errors='strict'). {hint} to the correct "
                f"codec, or use encoding_errors='replace' to substitute U+FFFD.",
            ) from e
        except LookupError as e:
            raise SourceDecodeError(
                source_label,
                f"Unknown encoding {encoding!r} (encoding_errors='strict'): {e}",
            ) from e
        return _frame_unseparated_records(text, encoding, source_label, warnings)

    try:
        text = content.decode(encoding, errors=errors)
    except LookupError:
        text = content.decode("ascii", errors=errors)
        encoding = "ascii"

    if errors == "replace" and warnings is not None and _REPLACEMENT_CHARACTER in text:
        replacement_count = text.count(_REPLACEMENT_CHARACTER)
        warnings.append(
            f"Lossy decode of '{source_label}' as {encoding}: "
            f"{replacement_count} byte(s) could not be mapped and were "
            f"replaced with U+FFFD. {hint} explicitly to silence this warning."
        )

    text = _normalize_record_separators(text, encoding)
    return _frame_unseparated_records(text, encoding, source_label, warnings)


def _refine_detected(content: bytes, detected: str) -> str:
    """The codec for all of *content*, given what its sample suggested.

    The sample is the first 64 KB: an ASCII-family member whose first
    non-UTF-8 (or undefined cp1252) byte sits past it falls through to
    cp1252 / latin-1 here, as the policy says, instead of decoding lossily.
    """
    if detected not in _ASCII_FAMILY:
        return detected
    try:
        content.decode("utf-8" if detected == "ascii" else detected)
    except UnicodeDecodeError:
        return _single_byte_codec(content)
    return detected


#: Codecs whose sampled verdict :func:`detect_file_encoding` and
#: :func:`decode_source` check against the whole member.
_ASCII_FAMILY = ("utf-8", "ascii", "cp1252")


def _streams_cleanly(handle: BinaryIO, codec: str) -> bool:
    """Whether all of *handle* strict-decodes as *codec*, read in chunks."""
    handle.seek(0)
    decoder = codecs.getincrementaldecoder(codec)("strict")
    try:
        while chunk := handle.read(1 << 20):
            decoder.decode(chunk)
        decoder.decode(b"", final=True)
    except UnicodeDecodeError:
        return False
    return True


def detect_file_encoding(path: str | Path) -> str:
    """The codec :func:`read_source` would decode *path* with, found
    without holding the file in memory: the 64 KiB sample decides, and an
    ASCII-family verdict is checked against the rest of the file in chunks
    (falling through to cp1252, then latin-1), as :func:`decode_source`
    does on bytes. For a reader that streams a file line by line.

    Raises:
        OSError: The file cannot be read.
    """
    with builtins.open(path, "rb") as fh:
        detected = detect_encoding(fh.read(DETECT_PREFIX_BYTES + 1))
        if detected not in _ASCII_FAMILY:
            return detected
        if detected != "cp1252" and _streams_cleanly(fh, "utf-8"):
            return detected
        return "cp1252" if _streams_cleanly(fh, "cp1252") else "latin-1"


def normalize_newlines(text: str) -> str:
    """CR LF and a lone CR become LF, as text-mode ``open()`` does."""
    if "\r" in text:
        text = text.replace("\r\n", "\n").replace("\r", "\n")
    return text


def decode_source(
    content: bytes,
    *,
    encoding: str | None = None,
    errors: str = "replace",
    source_label: str = "<content>",
    warnings: list[str] | None = None,
    hint: str = _DEFAULT_HINT,
) -> str:
    """Decode a source member's bytes under the policy (module docstring).

    Args:
        content: The member's bytes.
        encoding: A codec to use instead of detecting one (``None`` or
            ``"auto"`` detects). An unknown name raises
            :class:`SourceDecodeError` rather than silently reading ASCII.
        errors: ``"replace"`` (default: unmappable bytes become U+FFFD and
            a warning is appended to *warnings*) or ``"strict"`` (raise
            :class:`SourceDecodeError` with the byte offset).
        source_label: Names the member in warnings and errors.
        warnings: Optional list that decode diagnostics are appended to.
        hint: How a warning tells the reader to name the encoding.

    Returns:
        The text, with LF line ends.
    """
    if not encoding or encoding == "auto":
        codec = _refine_detected(content, detect_encoding(content))
    else:
        try:
            codecs.lookup(encoding)
        except LookupError as exc:
            raise SourceDecodeError(
                source_label, f"unknown encoding {encoding!r}"
            ) from exc
        codec = encoding
    text = decode_bytes(
        content,
        codec,
        source_label=source_label,
        warnings=warnings,
        errors=errors,
        hint=hint,
    )
    return normalize_newlines(text)


def read_source(
    path: str | Path,
    *,
    encoding: str | None = None,
    errors: str = "replace",
    max_bytes: int | None = None,
    warnings: list[str] | None = None,
    hint: str = _DEFAULT_HINT,
) -> str:
    """Read a source member from disk under the policy (module docstring).

    Args:
        path: The file to read.
        encoding: A codec to use instead of detecting one (``None`` or
            ``"auto"`` detects).
        errors: ``"replace"`` (default) or ``"strict"``; see
            :func:`decode_source`.
        max_bytes: When set, refuse a file larger than this many bytes with
            :class:`OSError` (``EFBIG``) before reading any of it.
        warnings: Optional list that decode diagnostics are appended to.
        hint: How a warning tells the reader to name the encoding.

    Returns:
        The text, with LF line ends, after the preprocessors the project's
        ``lucille.toml`` names (:mod:`lucille.core.preprocessors`).

    Raises:
        OSError: The file cannot be read (missing, a directory, too large).
        SourceDecodeError: ``errors="strict"`` and a byte does not decode,
            or *encoding* names no codec.
    """
    path = Path(path)
    if max_bytes is not None:
        size = path.stat().st_size
        if size > max_bytes:
            raise OSError(
                errno.EFBIG,
                f"{path.name} is {size} bytes, over the {max_bytes}-byte limit",
            )
    # Via the `builtins` module rather than Path.read_bytes() (which calls
    # io.open), so a `unittest.mock.patch("builtins.open")` in a caller's
    # test is honoured.
    with builtins.open(path, "rb") as fh:
        content = fh.read()
    text = decode_source(
        content,
        encoding=encoding,
        errors=errors,
        source_label=str(path),
        warnings=warnings,
        hint=hint,
    )
    # the project's own preprocessors, if its lucille.toml names any
    from lucille.core import preprocessors

    return preprocessors.apply(path, text)
