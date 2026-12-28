"""
Core copybook expansion engine.

This module implements the main copybook expansion logic, including
recursive resolution of nested copybooks, encoding detection,
source location tracking, content validation, and caching.

Performance features for large batch scenarios (3000+ programs, 50+ copybooks):
- Module-level file content cache to avoid re-reading the same copybook from disk
- O(1) LRU expansion cache using OrderedDict
- O(1) circular reference detection using a set
- Directory index in PathResolver for instant file lookups
"""

import inspect
import os
import re
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any

from lucille.core import preprocessors as _preprocessors
from lucille.core import source_io as _source_io
from lucille.core.lines import split_source_lines

from .._source_directive import free_format_flags
from .._source_text.normalize import (
    CircularReferenceError,
    CopybookNotFoundError,
    EncodingError,
    NestingDepthError,
    TotalExpansionSizeExceededError,
    preprocess_conditional_compilation,
    validate_copybook_content,
    validate_level_numbers,
)
from .._source_text.source_format import (
    debug_line_numbers,
    detect_fixed_format,
    detect_member_fixed_format,
)
from . import _fs_memo
from .copy_statement_parser import (
    CopyStatementLexer,
    _open_literal_quote,
    apply_replacing_clauses,
    is_comment_line,
    normalize_continuation_lines,
    remove_comment_lines,
    strip_sequence_area,
)
from .models import (
    MAX_COPYBOOK_SIZE_BYTES,
    MAX_TOTAL_EXPANSION_BYTES,
    PRECOMPILER_MEMBERS,
    CopybookExpansion,
    CopybookSearchPath,
    ExpansionContext,
    ExpansionStatistics,
    ReplacingClause,
)
from .path_resolver import PathResolver

# Module-level file content cache for batch scenarios.
# When parsing 3000+ programs that reference the same 50+ copybooks,
# this avoids re-reading and re-decoding the same file from disk.
# Uses OrderedDict for O(1) LRU eviction.
#
# Each entry stores ``(content, decode_warnings)`` so cache hits replay any
# lossy-decode diagnostics — without this, only the first reader of a copybook
# would see U+FFFD-replacement warnings; subsequent readers from the same
# process would silently use the replaced text.
#: key -> (content, encoding warnings, stamp at read time: the file's
#: (mtime_ns, size) and the fingerprint of the preprocessors that rewrote it)
_FILE_CONTENT_CACHE: OrderedDict[
    str, tuple[str, tuple[str, ...], tuple[tuple[int, int] | None, str]]
] = OrderedDict()
_FILE_CONTENT_CACHE_MAX = 2048  # Max cached file contents
_FILE_CONTENT_CACHE_LOCK = threading.Lock()

# Cache observability — track hits / misses / evictions across the process so
# operators can spot thrashing on large batches and tune ``set_file_cache_size``.
_FILE_CONTENT_CACHE_HITS = 0
_FILE_CONTENT_CACHE_MISSES = 0
_FILE_CONTENT_CACHE_EVICTIONS = 0


def _store_cached_file(
    cache_key: str,
    content: str,
    fresh_warnings: list[str],
    stamp: tuple[tuple[int, int] | None, str],
) -> None:
    """Insert or refresh *cache_key* under ``_FILE_CONTENT_CACHE_LOCK``."""
    global _FILE_CONTENT_CACHE_EVICTIONS
    with _FILE_CONTENT_CACHE_LOCK:
        # Refreshing an existing key does not count as an eviction; if another
        # thread evicted or cleared it while we were reading disk, insert fresh.
        if cache_key in _FILE_CONTENT_CACHE:
            del _FILE_CONTENT_CACHE[cache_key]
        else:
            while len(_FILE_CONTENT_CACHE) >= _FILE_CONTENT_CACHE_MAX:
                _FILE_CONTENT_CACHE.popitem(last=False)
                _FILE_CONTENT_CACHE_EVICTIONS += 1
        _FILE_CONTENT_CACHE[cache_key] = (content, tuple(fresh_warnings), stamp)


def _cached_read_file(
    file_path: str,
    encoding_override: str | None = None,
    warnings: list[str] | None = None,
    encoding_errors: str = "replace",
) -> str:
    """Read a file with caching to avoid redundant disk I/O.

    The cache key includes the encoding override and the errors policy to
    handle cases where the same file might be read with different settings
    (rare but possible).
    Optional *warnings* receives encoding-loss diagnostics emitted by
    :func:`read_file_with_encoding`; on cache hit, any diagnostics recorded
    on the original read are replayed into *warnings* so downstream
    expansions don't lose visibility into prior lossy decodes.
    """
    global _FILE_CONTENT_CACHE_HITS, _FILE_CONTENT_CACHE_MISSES

    # The file's (mtime_ns, size) is stored beside the content and compared
    # on every hit, so an edit on disk invalidates the entry: the cache is
    # process-wide and never cleared between calls, and a stale hit fed a
    # long-lived process (an editor extension, a batch run) the old member
    # for as long as it lived.
    # The content is the text after the project's preprocessors: an edited
    # hook (or a --no-config run, which turns them off) reads it again.
    stamp = (
        _file_stamp(file_path),
        _preprocessor_fingerprint(file_path),
    )
    cache_key = f"{file_path}::{encoding_override or 'auto'}::{encoding_errors}"
    with _FILE_CONTENT_CACHE_LOCK:
        cached = _FILE_CONTENT_CACHE.get(cache_key)
        if cached is not None and cached[2] == stamp:
            _FILE_CONTENT_CACHE.move_to_end(cache_key)
            _FILE_CONTENT_CACHE_HITS += 1
            content, cached_warnings, _ = cached
            if warnings is not None and cached_warnings:
                warnings.extend(cached_warnings)
            return content
        _FILE_CONTENT_CACHE_MISSES += 1

    fresh_warnings: list[str] = []
    failed = _preprocessors.failures()
    content = read_file_with_encoding(
        file_path,
        encoding_override,
        warnings=fresh_warnings,
        encoding_errors=encoding_errors,
    )
    if warnings is not None and fresh_warnings:
        warnings.extend(fresh_warnings)
    if _preprocessors.failures() != failed:
        # a hook failed: the text is unchanged by it, so it is not kept and
        # the next read runs the hook again
        return content

    _store_cached_file(cache_key, content, fresh_warnings, stamp)
    return content


def _preprocessor_fingerprint(file_path: str) -> str:
    folder = os.path.dirname(os.path.abspath(file_path))
    return _fs_memo.memo(
        ("preprocessor-fingerprint", folder, _preprocessors.disabled()),
        lambda: _preprocessors.fingerprint(folder),
    )


def _file_stamp(file_path: str) -> tuple[int, int] | None:
    """``(st_mtime_ns, st_size)`` of *file_path*, or None when it cannot be
    stat-ed (the read below reports the real error; an unstat-able file is
    simply never served from cache)."""
    try:
        st = os.stat(file_path)
    except OSError:
        return None
    return (st.st_mtime_ns, st.st_size)


def clear_file_cache() -> None:
    """Clear the module-level file content cache and reset its counters.

    Call between independent batch runs if memory reclamation is needed.
    """
    global _FILE_CONTENT_CACHE_HITS, _FILE_CONTENT_CACHE_MISSES
    global _FILE_CONTENT_CACHE_EVICTIONS
    with _FILE_CONTENT_CACHE_LOCK:
        _FILE_CONTENT_CACHE.clear()
        _FILE_CONTENT_CACHE_HITS = 0
        _FILE_CONTENT_CACHE_MISSES = 0
        _FILE_CONTENT_CACHE_EVICTIONS = 0


def set_file_cache_size(max_entries: int) -> None:
    """Configure the maximum entry count of the copybook content cache.

    The default of 2048 fits most batches; raise it when parsing many
    thousands of programs that share copybooks, or lower it to constrain
    memory. Excess entries are evicted in LRU order until the limit is met.

    Args:
        max_entries: Positive integer. Values below 1 raise ``ValueError``.
    """
    global _FILE_CONTENT_CACHE_MAX, _FILE_CONTENT_CACHE_EVICTIONS
    if max_entries < 1:
        raise ValueError(f"File cache size must be at least 1, got {max_entries}")
    with _FILE_CONTENT_CACHE_LOCK:
        _FILE_CONTENT_CACHE_MAX = max_entries
        while len(_FILE_CONTENT_CACHE) > _FILE_CONTENT_CACHE_MAX:
            _FILE_CONTENT_CACHE.popitem(last=False)
            _FILE_CONTENT_CACHE_EVICTIONS += 1


def get_file_cache_stats() -> dict[str, int]:
    """Return a snapshot of file-cache observability counters.

    Keys: ``size``, ``max_size``, ``hits``, ``misses``, ``evictions``.

    A high eviction count relative to ``size`` indicates the cache is too
    small for the working set and should be enlarged via
    :func:`set_file_cache_size`.
    """
    with _FILE_CONTENT_CACHE_LOCK:
        return {
            "size": len(_FILE_CONTENT_CACHE),
            "max_size": _FILE_CONTENT_CACHE_MAX,
            "hits": _FILE_CONTENT_CACHE_HITS,
            "misses": _FILE_CONTENT_CACHE_MISSES,
            "evictions": _FILE_CONTENT_CACHE_EVICTIONS,
        }


#: Number of bytes examined when detecting encoding (see
#: :func:`lucille.core.source_io.detect_encoding`).
_DETECT_PREFIX_BYTES = _source_io.DETECT_PREFIX_BYTES

#: What a lossy-decode warning or a strict-mode error tells a copybook reader.
_COPYBOOK_HINT = "Set CopybookSearchPath.encoding"

#: What the same diagnostics tell the reader of a main program.
_PROGRAM_HINT = "Name the source encoding (--encoding)"


def _check_errors_policy(errors: str) -> None:
    """The preprocessor takes only ``"replace"`` and ``"strict"`` (the core
    reader would pass any other handler, such as ``"ignore"``, through)."""
    if errors not in ("replace", "strict"):
        raise ValueError(
            f"encoding errors policy must be 'replace' or 'strict', got {errors!r}"
        )


#: EBCDIC code page test, shared with the MCP structure tool.
_is_ebcdic_codec = _source_io.is_ebcdic_codec


def detect_encoding(file_path: str) -> str:
    """Detect the character encoding of *file_path*.

    Reads the first 64 KB and applies the shared source-member policy,
    :func:`lucille.core.source_io.detect_encoding`: a byte-order mark, then
    UTF-8, then EBCDIC (``cp037``) when the bytes read as EBCDIC look more
    like COBOL than they do as ASCII, then cp1252 / latin-1. A specific
    EBCDIC variant (cp1047, cp500, cp273) is set through
    ``CopybookSearchPath.encoding``.

    Args:
        file_path: Path to file to detect encoding

    Returns:
        Encoding name string ('utf-8-sig', 'utf-8', 'utf-16', 'cp037' for
        EBCDIC, 'cp1252' / 'latin-1' for 8-bit ASCII-shaped text that is not
        valid UTF-8, or 'ascii')

    Raises:
        EncodingError: If file cannot be read

    Example:
        >>> detect_encoding("employee.cpy")
        'utf-8'
    """
    try:
        with open(file_path, "rb") as f:
            raw_bytes = f.read(_DETECT_PREFIX_BYTES + 1)
    except (OSError, ValueError) as e:
        raise EncodingError(file_path, f"Failed to detect encoding: {str(e)}") from e
    return _source_io.detect_encoding(raw_bytes)


def convert_to_utf8(
    content: bytes,
    detected_encoding: str,
    *,
    source_label: str = "<content>",
    warnings: list[str] | None = None,
    errors: str = "replace",
) -> str:
    """
    Convert file content to UTF-8 string with configurable strictness.

    :func:`lucille.core.source_io.decode_bytes` with the copybook wording.
    With ``errors="replace"`` (default) unmappable bytes become U+FFFD and a
    diagnostic naming the source (with the replacement count) is appended to
    *warnings*; an unknown codec name falls back to ASCII with replacement.
    No multi-codec probe is made: single-byte EBCDIC codecs decode every
    byte sequence, so use ``CopybookSearchPath.encoding`` to supply a
    specific variant. With ``errors="strict"`` any undecodable byte raises
    ``EncodingError`` with the source label and byte offset. EBCDIC NL
    record separators become ``\n`` and separator-less EBCDIC text is cut
    into 80-column records.

    Args:
        content: Raw bytes from file
        detected_encoding: Encoding name from detect_encoding() or caller override
        source_label: Identifier used in warning messages (file path or
            ``"<content>"`` for in-memory data).
        warnings: Optional list that lossy-decode diagnostics are appended to.
        errors: Decode strictness — ``"replace"`` (default) or ``"strict"``.

    Returns:
        UTF-8 string content

    Raises:
        EncodingError: If ``errors="strict"`` and the content contains
            undecodable bytes or the codec is unknown.
        ValueError: If *errors* is not ``"replace"`` or ``"strict"``.
    """
    _check_errors_policy(errors)
    try:
        return _source_io.decode_bytes(
            content,
            detected_encoding,
            source_label=source_label,
            warnings=warnings,
            errors=errors,
            hint=_COPYBOOK_HINT,
        )
    except _source_io.SourceDecodeError as e:
        raise EncodingError(e.path, e.details) from e


def _read_program_source_uncached(
    file_path: str,
    encoding: str | None,
    encoding_errors: str,
) -> tuple[str, tuple[str, ...], bool]:
    fresh: list[str] = []
    failed = _preprocessors.failures()
    text = _source_io.read_source(
        file_path,
        encoding=encoding,
        errors=encoding_errors,
        warnings=fresh,
        hint=_PROGRAM_HINT,
    )
    return text, tuple(fresh), _preprocessors.failures() == failed


def read_program_source(
    file_path: str,
    encoding: str | None = None,
    *,
    warnings: list[str] | None = None,
    encoding_errors: str = "replace",
) -> str:
    """Read a *program* source the way a copybook is read (#522).

    *encoding* None (or ``"auto"``) detects it, so a cp1252 / Latin-1
    program decodes like a cp1252 copybook instead of being refused as "not
    valid UTF-8" by one entry point and silently mangled to U+FFFD by
    another. A named *encoding* is used as given; an unknown name raises
    ``EncodingError``. A lossy decode appends a warning to *warnings*;
    ``encoding_errors="strict"`` raises ``EncodingError`` instead. Every
    entry point that reads a main program (the CLI, ``batch``, ``scan``,
    ``codebase-graph``, the MCP server) goes through here, so they cannot
    disagree about a file's text or lines.

    Inside a scan/batch filesystem memo the decoded text is reused for the
    same file stamp, encoding settings, and preprocessor fingerprint.
    """
    try:
        _check_errors_policy(encoding_errors)
        if not _fs_memo.is_active():
            text, fresh_warnings, _ = _read_program_source_uncached(
                file_path, encoding, encoding_errors
            )
            if warnings is not None and fresh_warnings:
                warnings.extend(fresh_warnings)
            return text
        key = (
            "program-source",
            os.path.abspath(file_path),
            encoding or "auto",
            encoding_errors,
            _file_stamp(file_path),
            _preprocessor_fingerprint(file_path),
        )
        text, cached_warnings, cacheable = _fs_memo.memo(
            key,
            lambda: _read_program_source_uncached(file_path, encoding, encoding_errors),
            cache=lambda value: value[2],
        )
        if not cacheable:
            _fs_memo.drop(key)
        if warnings is not None and cached_warnings:
            warnings.extend(cached_warnings)
        return text
    except _source_io.SourceDecodeError as e:
        raise EncodingError(e.path, e.details) from e
    except Exception as e:
        raise EncodingError(file_path, f"Failed to read file: {str(e)}") from e


def read_file_with_encoding(
    file_path: str,
    encoding_override: str | None = None,
    *,
    warnings: list[str] | None = None,
    encoding_errors: str = "replace",
) -> str:
    """
    Read a file with automatic encoding detection and UTF-8 conversion.

    The shared source-member policy (:func:`lucille.core.source_io.read_source`)
    with the copybook wording in its diagnostics. Line ends come back as LF.

    Args:
        file_path: Path to file to read
        encoding_override: When provided, skip auto-detection and use this
            encoding directly.  Pass via ``CopybookSearchPath.encoding`` to
            force a specific EBCDIC variant for all copybooks in an expansion.
            An unknown codec name reads as ASCII with replacement (strict
            mode raises).
        warnings: Optional list that lossy-decode diagnostics are appended to.
        encoding_errors: Decode strictness — ``"replace"`` (default)
            substitutes undecodable bytes with U+FFFD and warns; ``"strict"``
            raises ``EncodingError`` with file/offset context.

    Returns:
        File content as UTF-8 string

    Raises:
        EncodingError: If file cannot be read or converted, or if
            ``encoding_errors="strict"`` and undecodable bytes are present

    Example:
        >>> content = read_file_with_encoding("employee.cpy")
        >>> print(content)
        01 EMPLOYEE-RECORD.
           05 EMPLOYEE-ID PIC 9(6).
    """
    try:
        _check_errors_policy(encoding_errors)
        if encoding_override is None:
            return _source_io.read_source(
                file_path,
                errors=encoding_errors,
                warnings=warnings,
                hint=_COPYBOOK_HINT,
            )
        with open(file_path, "rb") as f:
            raw_content = f.read()
        text = convert_to_utf8(
            raw_content,
            encoding_override,
            source_label=file_path,
            warnings=warnings,
            errors=encoding_errors,
        )
    except EncodingError:
        raise
    except _source_io.SourceDecodeError as e:
        raise EncodingError(e.path, e.details) from e
    except Exception as e:
        raise EncodingError(file_path, f"Failed to read file: {str(e)}") from e
    # Text mode turns CR LF and a lone CR into LF; do the same, so a
    # Windows-edited program or copybook (``expand``'s ``expanded_source``,
    # a spliced copybook, the MCP parse, a COPY scan) does not carry CRs.
    # Line numbers are unchanged: split_source_lines breaks on all three
    # the same way. An explicit encoding decodes here, not through
    # read_source: the project's preprocessors run on its text too.
    text = _preprocessors.apply(file_path, text)
    return _source_io.normalize_newlines(text)


#: Last column of the fixed-format code area (inclusive, 1-based). Re-padded
#: expansion output must fit within it -- the final parse's fixed-format
#: slice (``normalize_fixed_format``) silently drops anything past it.
_CODE_AREA_WIDTH = 72

#: First 0-based index the squeeze/wrap passes may touch: the re-added
#: 6-character sequence area plus the indicator column (7 chars total) stay
#: untouched so the emitted line keeps valid fixed-format column semantics.
_CONTENT_START_IDX = 7


def _blank_runs_outside_literals(line: str, start: int) -> list[tuple[int, int]]:
    """Scan *line* from *start*, tracking alphanumeric-literal quote state.

    Returns every maximal run of two or more blanks that sits outside any
    quoted literal (as ``(index, length)`` pairs, in order). A doubled quote
    inside a literal toggles the state twice, leaving it open -- exactly
    COBOL's escape convention.
    """
    runs: list[tuple[int, int]] = []
    quote: str | None = None
    i = start
    n = len(line)
    while i < n:
        ch = line[i]
        if quote is not None:
            if ch == quote:
                quote = None
            i += 1
            continue
        if ch in ("'", '"'):
            quote = ch
            i += 1
            continue
        if ch == " ":
            j = i
            while j < n and line[j] == " ":
                j += 1
            if j - i >= 2:
                runs.append((i, j - i))
            i = j
            continue
        i += 1
    return runs


def _rightmost_safe_blank(
    line: str,
    start: int,
    after: int,
    limit: int,
    *,
    resumed_pair: bool = False,
) -> int | None:
    """Rightmost blank index in ``(after, limit]`` outside any quoted literal.

    Same quote-state tracking as :func:`_blank_runs_outside_literals`, but
    scanning stops at *limit*: quote state at an index depends only on the
    characters before it, so nothing past *limit* can change which of the
    candidate blanks are safe. That bound is what keeps the wrap loop in
    :func:`_fit_fixed_format_width` linear -- each iteration scans at most
    ``limit`` characters of the (possibly much longer) remaining tail
    instead of all of it.

    When *resumed_pair* is True, *line* is a ``-`` continuation record whose
    Area-B resumption quote at ``len(_LITERAL_CONTINUATION_PREFIX)`` is
    immediately followed by the twin quote of a doubled-quote escape split
    across column 72. Scanning starts right after that consumed pair with
    the literal still open, so blanks remain protected until the literal
    closes and become eligible break points once it does.
    """
    best: int | None = None
    if resumed_pair:
        prefix_end = len(_LITERAL_CONTINUATION_PREFIX)
        quote: str | None = line[prefix_end]
        i = prefix_end + 2
    else:
        quote = None
        i = start
    n = min(len(line), limit + 1)
    while i < n:
        ch = line[i]
        if quote is not None:
            if ch == quote:
                quote = None
        elif ch in ("'", '"'):
            quote = ch
        elif ch == " " and i > after:
            best = i
        i += 1
    return best


def _fit_fixed_format_width(line: str) -> list[str]:
    """Fit a re-padded expansion line back inside the 72-column code area.

    A ``COPY ... REPLACING`` whose replacement text is longer than what it
    replaces (e.g. ``==:LKPCB:== BY ==LKPCB-PCB1==``, +3 characters per
    occurrence) lengthens the line it lands on; once this module re-pads the
    normalized text with a 6-character sequence area, that overflow sits
    past column 72 -- where ``normalize_fixed_format`` in the final parse
    silently drops it. The classic casualty is a data item's terminating
    period, whose loss merges the item into its neighbor.

    Two passes, both quote-aware (never touching the inside of an
    alphanumeric literal) and both leaving the 7-column sequence/indicator
    prefix intact:

    1. **Squeeze** -- shrink interior multi-blank runs, rightmost first,
       each down to no less than a single blank, until the line fits.
       Blanks are only separators in COBOL, and the alignment padding
       between a data name and its PIC clause almost always has enough
       slack, so this usually suffices -- and it keeps the line count (and
       with it every following line's number) unchanged.
    2. **Wrap** -- if squeezing alone cannot fit the line, break it at the
       rightmost safe blank within the width and continue on a fresh
       Area-B line (a new physical line, so later line numbers shift by
       one -- the cost of not corrupting the statement).

    3. **Continue a literal** -- when the only way to fit is inside an
       alphanumeric literal still open at column 72 (a long ``VALUE`` that
       arrived as one logical line, since the expander merges continuation
       records before splicing), the literal is split the way it would be
       written by hand: the head runs to column 72 with the literal left
       open, and the rest resumes on a continuation line (``-`` in column 7)
       whose Area-B text starts with the literal's quote. The wrap in pass 2
       is skipped in favour of this when its tail would not fit anyway.

    A line with no break point at all (a single 65+-character token outside
    any literal) is returned unchanged; the final parse's existing column-72
    overflow warning then reports the drop.
    """
    stripped = line.rstrip()
    if len(stripped) <= _CODE_AREA_WIDTH:
        return [line]

    runs = _blank_runs_outside_literals(stripped, _CONTENT_START_IDX)
    excess = len(stripped) - _CODE_AREA_WIDTH
    # Shrink rightmost runs first: trailing alignment padding (before a
    # PIC clause, a VALUE literal, ...) is the least meaningful layout.
    # Editing right-to-left keeps every earlier run's indices valid, so
    # the string can be cut in place per run.
    for idx, length in reversed(runs):
        if excess <= 0:
            break
        take = min(length - 1, excess)
        stripped = stripped[: idx + length - take] + stripped[idx + length :]
        excess -= take

    if len(stripped) <= _CODE_AREA_WIDTH:
        return [stripped]

    # Wrap: break at the rightmost safe blank that keeps the head within
    # the code area, and continue on a fresh Area-B line. Loop for the
    # (pathological) case of a tail that is itself still too long.
    out: list[str] = []
    resumed_pair = False
    while len(stripped) > _CODE_AREA_WIDTH:
        # The break point must fall *after* the line's first non-blank
        # character, so the head always carries real content -- a break
        # inside the leading pad (which a wrapped tail's own fresh 11-space
        # prefix re-creates every iteration) would emit an empty head and
        # loop forever on the same tail.
        content_start = len(stripped) - len(stripped.lstrip())
        # ``head = stripped[:break_at]`` has length ``break_at``, so a break
        # at index ``_CODE_AREA_WIDTH`` (72) yields a head of exactly 72
        # characters -- still fully inside the code area. Capping one lower
        # left a token ending exactly at column 72 unsplittable, silently
        # dropping its tail past the slice -- the very defect this helper
        # exists to prevent.
        break_at = _rightmost_safe_blank(
            stripped,
            _CONTENT_START_IDX,
            content_start,
            _CODE_AREA_WIDTH,
            resumed_pair=resumed_pair,
        )
        literal_split = _split_open_literal(
            stripped, content_start, resumed_pair=resumed_pair
        )
        if break_at is None:
            if literal_split is not None:
                out.append(literal_split[0])
                stripped = literal_split[1]
                resumed_pair = literal_split[2]
                continue
            # No safe break point: emit as-is and let the final parse's
            # column-overflow warning report the drop.
            out.append(stripped)
            return out
        head = stripped[:break_at].rstrip()
        tail = stripped[break_at:].lstrip()
        # 6-char sequence area + blank indicator + 4-space indent: the
        # continuation content starts at column 12, safely inside Area B.
        # (head is never empty: the content_start filter above guarantees
        # the break lands after the first non-blank character.)
        next_line = " " * 11 + tail
        if literal_split is not None and len(next_line) > _CODE_AREA_WIDTH:
            # The wrapped tail would still need its literal continued, so
            # continue it here instead and spend one line fewer.
            out.append(literal_split[0])
            stripped = literal_split[1]
            resumed_pair = literal_split[2]
            continue
        if len(next_line) >= len(stripped):
            # No forward progress possible (e.g. the tail is a single
            # unbreakable 62+-character token): emit as-is rather than
            # loop, same escape hatch as the no-break-point case above.
            out.append(stripped)
            return out
        out.append(head)
        stripped = next_line
        resumed_pair = False
    out.append(stripped)
    return out


#: Sequence area, ``-`` continuation indicator and a 4-blank indent: the
#: continued literal resumes at column 12, inside Area B.
_LITERAL_CONTINUATION_PREFIX = " " * 6 + "-" + " " * 4


def _open_quote_at_cut(line: str, cut: int, resumed_pair: bool) -> str | None:
    """Return the open literal quote at *cut*, accounting for a split pair."""
    if resumed_pair:
        prefix_end = len(_LITERAL_CONTINUATION_PREFIX)
        return _open_literal_quote(line[prefix_end] + line[prefix_end + 2 : cut])
    return _open_literal_quote(line[_CONTENT_START_IDX:cut])


def _split_open_literal(
    line: str, content_start: int, *, resumed_pair: bool = False
) -> tuple[str, str, bool] | None:
    """Split *line* inside the alphanumeric literal open at column 72.

    Returns ``(head, continuation, split_at_pair)``: *head* is the line
    through column 72 with the literal left open (its trailing blanks are
    literal content and are kept), *continuation* a ``-`` continuation record
    resuming the literal with its opening quote, and *split_at_pair* is True
    when column 72 holds the first quote of a doubled-quote escape whose twin
    starts *continuation* right after the resumption quote. ``None`` when no
    literal is open at column 72.
    """
    if _CODE_AREA_WIDTH <= content_start:
        return None
    quote = _open_quote_at_cut(line, _CODE_AREA_WIDTH, resumed_pair)
    if quote is not None:
        return (
            line[:_CODE_AREA_WIDTH],
            _LITERAL_CONTINUATION_PREFIX + quote + line[_CODE_AREA_WIDTH:],
            False,
        )
    if _CODE_AREA_WIDTH - 1 > content_start:
        quote = _open_quote_at_cut(line, _CODE_AREA_WIDTH - 1, resumed_pair)
        if (
            quote is not None
            and line[_CODE_AREA_WIDTH - 1] == quote
            and len(line) > _CODE_AREA_WIDTH
            and line[_CODE_AREA_WIDTH] == quote
        ):
            return (
                line[:_CODE_AREA_WIDTH],
                _LITERAL_CONTINUATION_PREFIX + quote + line[_CODE_AREA_WIDTH:],
                True,
            )
    return None


# --- Source map -------------------------------------------------------------
#
# Every step between the program on disk and the expanded text either
# preserves line numbers (comment blanking, sequence-area strip), merges lines
# (continuation joining), inserts them (the COPY splice) or splits one into
# several (the re-pad's width wrap). A ``LineOrigin`` per expanded line rides
# through all four, so a consumer handed the expansion can move a line number
# reported against it back onto the file a human actually edits -- previously
# impossible, which is why every downstream tool re-anchored findings by
# searching for the name they were about.
#
# It is computed unconditionally (one tuple per line, negligible beside the
# expansion itself) and surfaced only when the caller passes
# ``preserve_source_locations=True``.

LineOrigin = tuple[str, int]


def _looks_fixed_format(text: str, default: bool = True) -> bool:
    """Whether *text* uses the fixed-format column layout.

    The single member detector,
    :func:`~.._source_text.source_format.detect_member_fixed_format`: every
    non-blank line votes, a valid column-7 indicator counts as fixed whatever
    columns 1-6 hold, and a tie goes to *default* (the including program's
    format; fixed when there is none). Tabs are expanded first, as every
    column-sensitive step here does.
    """

    return detect_member_fixed_format(text.expandtabs(8), default=default)


def _looks_program_fixed(text: str) -> bool:
    """Whether a *program* uses the fixed-format column layout.

    The verdict the final parse reaches (:func:`detect_fixed_format`, given
    the same unexpanded text, since it reads tabs itself), so expansion and
    parse agree; that sampler declines to judge fewer than three non-blank
    lines, which are left to the member detector instead.
    """

    if sum(1 for line in split_source_lines(text) if line.strip()) >= 3:
        return detect_fixed_format(text)
    return _looks_fixed_format(text)


def _identity_origins(source_file: str, text: str) -> list[LineOrigin]:
    """One origin per line of *text*, each naming its own line in *source_file*."""
    return [(source_file, n) for n in range(1, text.count("\n") + 2)]


def _fit_origins(
    origins: list[LineOrigin], line_count: int, fallback: LineOrigin
) -> list[LineOrigin]:
    """Force *origins* to exactly *line_count* entries.

    Defensive: every producer below keeps the two in step, but a map that has
    drifted must not be able to mis-attribute a line (or raise). Extra entries
    are dropped; missing ones repeat the last known origin, or *fallback* when
    there is none.
    """
    if len(origins) == line_count:
        return origins
    if len(origins) > line_count:
        return origins[:line_count]
    tail = origins[-1] if origins else fallback
    return origins + [tail] * (line_count - len(origins))


def _wrapped_origins(
    origin: LineOrigin, next_origin: LineOrigin | None, count: int
) -> list[LineOrigin]:
    """Origins for the *count* pieces one expanded line was wrapped into.

    A logical line merged from continuation records starts at *origin* and
    absorbed every physical line before the next line's origin (comment and
    blank lines are blanked in place, never removed, so they keep origins of
    their own). Piece k is attributed to record ``origin + k``, capped at the
    last absorbed one; with nothing absorbed every piece shares *origin*.
    """
    file_name, first = origin
    last = first
    if next_origin is not None and next_origin[0] == file_name:
        last = max(first, next_origin[1] - 1)
    return [(file_name, min(first + k, last)) for k in range(count)]


def _restore_comment_lines(
    lines: list[str],
    origins: list[LineOrigin],
    sources: dict[str, list[str]],
) -> list[str]:
    """Put each blanked comment line's original text back, in place.

    Expansion blanks every comment line before it starts, and it has to: the
    COPY scanner works on the program-text stream, and a ``COPY`` written
    inside a comment must not be expanded. The line survives as spaces, so
    numbering holds -- but the text is gone, which for a *listing* (as opposed
    to input for the lexer) throws away exactly what a reader most wants to
    keep.

    The source map is what makes putting it back possible: each output line
    names the file and line it came from, so the original text can be read
    back out of that file. Only a line that is now blank AND whose origin
    really is a comment line is restored, so nothing this pass does can
    change a line of code.
    """
    restored: list[str] = []
    # strict=False deliberately: _fit_origins keeps the two in step, and a
    # map that somehow drifted must lose a comment, not raise mid-expansion.
    for line, origin in zip(lines, origins, strict=False):
        if line.strip():
            restored.append(line)
            continue
        origin_lines = sources.get(origin[0])
        if origin_lines is None or not 0 < origin[1] <= len(origin_lines):
            restored.append(line)
            continue
        original = origin_lines[origin[1] - 1]
        restored.append(original if is_comment_line(original) else line)
    return restored


def _origin_sources(
    source_file: str,
    source_code: str,
    included_copybooks: list[str],
    search_config: CopybookSearchPath,
    warnings: list[str],
) -> dict[str, list[str]]:
    """Every file the source map can name, as its own lines.

    The copybooks come back through the same content cache the expansion just
    read them from, so this costs no disk I/O in the normal case, and reads
    them exactly as the expansion did (same encoding detection, same errors
    policy) -- a comment restored from a differently-decoded read would be a
    different string. A file that has become unreadable since is skipped: a
    listing missing one member's comments beats an expansion that fails.
    """
    # split_source_lines, not split("\n"): the source map numbers lines the
    # same way, so a CR-only file must not read back as one line, and a CRLF
    # file must not hand back each comment with a stray "\r" (#581).
    sources: dict[str, list[str]] = {source_file: split_source_lines(source_code)}
    for path in included_copybooks:
        try:
            content = _cached_read_file(
                path,
                encoding_override=search_config.encoding,
                warnings=warnings,
                encoding_errors=search_config.encoding_errors,
            )
        except (OSError, EncodingError):
            continue
        sources[path] = split_source_lines(content)
    return sources


def expand_copybooks(
    source_code: str,
    copybook_paths: list[str],
    max_nesting_depth: int = 100,
    preserve_source_locations: bool = False,
    validate_content: bool = True,
    validate_levels: bool = False,
    process_conditionals: bool = False,
    defined_symbols: dict[str, str] | None = None,
    max_file_size: int = MAX_COPYBOOK_SIZE_BYTES,
    max_total_size: int = MAX_TOTAL_EXPANSION_BYTES,
    path_resolver: "PathResolver | None" = None,
    encoding: str | None = None,
    encoding_errors: str = "replace",
    source_file: str = "<main>",
    preserve_comments: bool = False,
    debug_lines: bool = False,
    skip_missing_copybooks: bool = False,
    source_format: str = "auto",
) -> CopybookExpansion:
    """
    Expand all COPY statements in COBOL source code by inlining copybook content.

    This is the main entry point for copybook expansion. It recursively resolves
    nested COPY statements, detects circular references, validates content,
    and optionally preserves source location metadata for error tracing.

    Args:
        source_code: COBOL source code containing COPY statements
        copybook_paths: List of directory paths to search for copybooks
        max_nesting_depth: Maximum allowed nesting depth (default: 100)
        preserve_source_locations: Whether to track source locations (default: False)
        validate_content: Whether to validate copybook content (default: True)
        validate_levels: Whether to validate level number alignment (default: False)
        process_conditionals: Whether to process >>IF/>>DEFINE directives (default: False)
        defined_symbols: Pre-defined symbols for conditional compilation
        max_file_size: Maximum size per copybook file in bytes
        max_total_size: Maximum total expanded content size in bytes
        encoding: Optional explicit encoding for all copybook files (skips
            auto-detection; e.g. 'cp1047' or 'cp500' for a specific EBCDIC
            variant). When None (default), encoding is auto-detected per file.
        source_file: Name recorded for the main program's own lines in the
            source map (default "<main>"). Pass the real path when the caller
            has one, so a mapped line names a file a reader can open.
        preserve_comments: Put each comment line's original text back into the
            expanded output (default False). Expansion always blanks comments
            first -- a ``COPY`` written inside one must not be expanded -- and
            without this the listing keeps their line numbers but not their
            text. Restoration happens after every substitution, so it changes
            no line of code; it is for output meant to be *read*, and the
            parse pipeline (which drops comments again) is unaffected.
        debug_lines: Keep debugging lines (``D`` in column 7) as code
            (default False), for a parse with ``debug_lines=True``: expansion
            otherwise blanks them with the comments, and the parser never
            sees them. While False, the ones blanked are listed in
            ``CopybookExpansion.dropped_debug_lines`` so the parse can still
            warn about them under ``WITH DEBUGGING MODE``.
        skip_missing_copybooks: Leave a COPY whose member cannot be found as
            written, with a warning in ``statistics.warnings``, instead of
            raising ``CopybookNotFoundError`` (default False). Every member
            that *can* be found is still expanded; the parser then reports
            the one left behind as not expanded.
        source_format: ``"auto"`` (default) detects the format of the
            program and of each member on its own; ``"fixed"`` reads them
            all as fixed format, whatever their columns 1-6 hold -- the
            ``--source-format fixed`` / lucille.toml ``source_format: fixed``
            setting, which used to reach the main program only; ``"free"``
            (``--source-format free``) reads the program's ``>>`` directives
            whole, past column 72, and otherwise detects like ``"auto"``.
        encoding_errors: Decode strictness for copybook files — "replace"
            (default, backward compatible) substitutes undecodable bytes with
            U+FFFD and records a lossy-decode warning in
            ``statistics.warnings``; "strict" raises ``EncodingError`` with
            file/offset context instead.

    Returns:
        CopybookExpansion object containing expanded source and metadata

    Raises:
        CircularReferenceError: If circular copybook dependency detected
        CopybookNotFoundError: If referenced copybook file not found
        PathTraversalError: If path validation fails
        NestingDepthError: If nesting depth exceeds maximum
        EncodingError: If file encoding cannot be detected or converted, or
            if ``encoding_errors="strict"`` and a copybook contains
            undecodable bytes
        ValueError: If ``encoding_errors`` is not "replace" or "strict"
        CopybookSizeExceededError: If a copybook exceeds the size limit
        TotalExpansionSizeExceededError: If total expanded size exceeds limit
        CopybookSyntaxError: If copybook content validation fails

    Example:
        >>> result = expand_copybooks(
        ...     source_code="COPY EMPLOYEE.",
        ...     copybook_paths=["/copybooks"]
        ... )
        >>> print(result.expanded_source)
        01 EMPLOYEE-RECORD.
           05 EMPLOYEE-ID PIC 9(6).
    """
    start_time = time.time()

    # Pre-process conditional compilation if requested
    conditional_warnings: list[str] = []
    # The symbol table after each >>DEFINE in the program, so every COPY is
    # expanded with the symbols defined above it (see _symbols_at_line).
    define_log: list[tuple[int, dict[str, str]]] | None = None
    if process_conditionals:
        define_log = []
        source_code = preprocess_conditional_compilation(
            source_code,
            defined_symbols or {},
            warnings=conditional_warnings,
            keep_source_format_directives=True,
            define_log=define_log,
            fixed_format={"fixed": True, "free": False}.get(source_format),
        )

    # Create search configuration
    search_config = CopybookSearchPath(
        directories=copybook_paths,
        max_nesting_depth=max_nesting_depth,
        max_file_size=max_file_size,
        max_total_size=max_total_size,
        encoding=encoding,
        encoding_errors=encoding_errors,
    )

    # Create path resolver -- but honor a caller-supplied one (its warm
    # resolution/directory-index caches are the whole point of passing it).
    if path_resolver is None:
        path_resolver = PathResolver(search_config)

    # Create expansion context
    context = ExpansionContext(
        current_file=source_file,
        expansion_stack=[],
        current_depth=0,
        defined_symbols=dict(defined_symbols) if defined_symbols else {},
        debug_lines=debug_lines,
        skip_missing=skip_missing_copybooks,
        source_format=source_format,
    )

    # Initialize LRU size from search config
    context.max_cache_size = search_config.max_cache_entries

    # Initialize statistics
    stats = ExpansionStatistics()
    stats.file_count = 1  # Count main program
    stats.total_bytes_processed = len(source_code.encode("utf-8"))
    if conditional_warnings:
        stats.warnings.extend(conditional_warnings)

    # Track included copybooks
    included_copybooks: list[str] = []

    # Perform recursive expansion
    expanded_source, max_depth, is_normalized, origins = _expand_source_recursive(
        source_code,
        source_file,
        path_resolver,
        context,
        preserve_source_locations,
        included_copybooks,
        validate_content,
        validate_levels,
        process_conditionals,
        stats,
        define_log=define_log,
    )

    # Calculate statistics
    elapsed_ms = (time.time() - start_time) * 1000
    stats.parse_time_ms = elapsed_ms

    # Scan expanded lines to count them
    expanded_lines = split_source_lines(expanded_source)
    stats.total_lines = len(expanded_lines)
    stats.file_count = 1 + len(included_copybooks)  # Main + copybooks

    # If the result is normalized (stripped of sequence numbers), we must re-pad it
    # to ensure it is valid fixed-format COBOL for the parser/compiler.
    # If is_normalized is False, it means no changes were made (passthrough), so we return as-is.
    final_source = expanded_source
    dropped_debug_lines: list[LineOrigin] = []
    line_origins = _fit_origins(origins, len(expanded_lines), (source_file, 1))
    if is_normalized:
        final_lines: list[str] = []
        final_origins: list[LineOrigin] = []
        # A line after ``>>SOURCE FORMAT IS FREE`` is free format: it was
        # never cut to the code area (strip_sequence_area), so it is not
        # re-padded or wrapped either -- the final parse reads it whole.
        free_flags = (
            free_format_flags(expanded_lines, indicator_position=0)
            if ">>" in expanded_source
            else None
        )
        # Length-matched by _fit_origins just above; see _restore_comment_lines
        # for why this stays non-strict.
        for index, (line, origin) in enumerate(
            zip(expanded_lines, line_origins, strict=False)
        ):
            if not line or (free_flags is not None and free_flags[index]):
                final_lines.append(line)
                final_origins.append(origin)
                continue
            # Prepend 6 spaces for sequence area. A REPLACING clause
            # that lengthens its replaced text (e.g. ==:LKPCB:== BY
            # ==LKPCB-PCB1==, +3 chars) can push a line's tail -- often
            # a data item's terminating period -- past column 72, where
            # the final parse's fixed-format slice silently drops it.
            # _fit_fixed_format_width squeezes/wraps such a line back
            # within the 72-column code area (see its docstring). The
            # length guard keeps the overwhelmingly common in-width case
            # a plain append -- no helper call, no rstrip copy, no
            # throwaway single-element list per line.
            padded = " " * 6 + line
            if len(padded) <= _CODE_AREA_WIDTH:
                final_lines.append(padded)
                final_origins.append(origin)
            else:
                # A wrap turns one line into several; every piece came from the
                # same place, so they share its origin -- unless the line was
                # merged from continuation records, in which case piece k
                # maps to the k-th of those records (never past the last).
                wrapped = _fit_fixed_format_width(padded)
                final_lines.extend(wrapped)
                final_origins.extend(
                    _wrapped_origins(
                        origin,
                        (
                            line_origins[index + 1]
                            if index + 1 < len(line_origins)
                            else None
                        ),
                        len(wrapped),
                    )
                )
        line_origins = final_origins
        if not debug_lines:
            dropped_debug_lines = _blanked_debug_lines(
                final_lines,
                line_origins,
                source_file,
                source_code,
                included_copybooks,
                search_config,
                stats.warnings,
            )
        if preserve_comments:
            final_lines = _restore_comment_lines(
                final_lines,
                line_origins,
                _origin_sources(
                    source_file,
                    source_code,
                    included_copybooks,
                    search_config,
                    stats.warnings,
                ),
            )
        final_source = "\n".join(final_lines)
        if expanded_source.endswith("\n"):
            final_source += "\n"
        # The wrap fallback can add lines after the count above was taken;
        # keep the documented "total lines in the expanded output" invariant
        # true against the source actually returned.
        stats.total_lines = len(final_lines)

    # `source_maps` is the context's own accumulator; filling it from the
    # per-line origins is what finally makes `preserve_source_locations` mean
    # something -- until now the flag returned an always-empty dict.
    if preserve_source_locations:
        context.source_maps = {
            index + 1: origin for index, origin in enumerate(line_origins)
        }

    return CopybookExpansion(
        expanded_source=final_source,
        included_copybooks=included_copybooks,
        max_depth_reached=max_depth,
        source_location_map=context.source_maps if preserve_source_locations else None,
        statistics=stats,
        dropped_debug_lines=dropped_debug_lines,
        replaced_names={
            word: sorted(words)
            for word, words in sorted(context.replaced_names.items())
        },
        conditional_warnings=conditional_warnings + context.conditional_warnings,
    )


_WORD_RE = re.compile(r"[A-Za-z0-9:#@$_-]+")


def record_replaced_names(
    written: str, replaced: str, names: dict[str, set[str]]
) -> None:
    """Add to *names* each word REPLACING changed between a member's text as
    *written* and as *replaced*, word for word. When the two hold different
    numbers of words (a BY text of more or fewer words than its operand)
    the words no longer pair up, and nothing is added rather than a guess."""
    before = _WORD_RE.findall(written)
    after = _WORD_RE.findall(replaced)
    if len(before) != len(after):
        return
    for old, new in zip(before, after, strict=True):
        if old != new:
            names.setdefault(old.upper(), set()).add(new.upper())


def _blanked_debug_lines(
    lines: list[str],
    origins: list[LineOrigin],
    source_file: str,
    source_code: str,
    included_copybooks: list[str],
    search_config: CopybookSearchPath,
    warnings: list[str],
) -> list[LineOrigin]:
    """Origins of the debugging lines expansion blanked as comments.

    Read off the output rather than counted while expanding, so a member
    included twice (a content-cache hit) counts twice, as it compiles. A
    line counts when it is blank now and its origin is a ``D`` line. Only
    looked for when a ``DEBUGGING`` clause is anywhere in the expanded
    text: without one, the parse has nothing to warn about.
    """
    if not _DEBUGGING_RE.search("\n".join(lines)):
        return []

    debug_lines: dict[str, set[int]] = {}
    sources = _origin_sources(
        source_file, source_code, included_copybooks, search_config, warnings
    )
    for name, text in sources.items():
        numbers = debug_line_numbers(text)
        if numbers:
            debug_lines[name] = set(numbers)
    if not debug_lines:
        return []
    return [
        origin
        for line, origin in zip(lines, origins, strict=False)
        if not line.strip() and origin[1] in debug_lines.get(origin[0], ())
    ]


#: Whether a text can hold ``WITH DEBUGGING MODE`` at all.
_DEBUGGING_RE = re.compile(r"\bDEBUGGING\b", re.IGNORECASE)


def _symbols_at_line(
    define_log: list[tuple[int, dict[str, str]]], line: int
) -> dict[str, str]:
    """The conditional-compilation symbols in effect on *line*: the last
    ``define_log`` snapshot taken on an earlier line (see
    ``preprocess_conditional_compilation(define_log=...)``)."""
    current = define_log[0][1]
    for logged_line, symbols in define_log:
        if logged_line >= line:
            break
        current = symbols
    return current


def _member_conditionals(
    content: str,
    symbols: dict[str, str],
    copybook_path: str,
    context: ExpansionContext,
    stats: ExpansionStatistics | None,
    define_log: list[tuple[int, dict[str, str]]],
) -> str:
    """*content* (a member's text) through the conditional-compilation pass.
    Its warnings go to *stats* as worded and to the context's
    ``conditional_warnings`` led by *copybook_path*: their line numbers count
    the member's lines, not the program's."""
    warnings: list[str] = []
    content = preprocess_conditional_compilation(
        content,
        symbols,
        warnings=warnings,
        keep_source_format_directives=True,
        define_log=define_log,
    )
    if stats is not None:
        stats.warnings.extend(warnings)
    context.conditional_warnings.extend(f"{copybook_path}: {w}" for w in warnings)
    return content


def _resolve_member(path_resolver: PathResolver, statement: Any, expanding: Any) -> str:
    """Resolve *statement*'s member, skipping the files being expanded.

    A caller-supplied resolver whose ``resolve`` predates the ``exclude``
    argument (CORPUS-C7) is called without it."""
    if _accepts_exclude(type(path_resolver).resolve):
        return path_resolver.resolve(
            statement.member_name, statement.library_qualifier, exclude=expanding
        )
    return path_resolver.resolve(statement.member_name, statement.library_qualifier)


def _accepts_exclude(resolve: Any) -> bool:
    try:
        parameters = inspect.signature(resolve).parameters
    except (TypeError, ValueError):
        return False
    return "exclude" in parameters or any(
        p.kind is inspect.Parameter.VAR_KEYWORD for p in parameters.values()
    )


@dataclass(frozen=True)
class _ExpandOptions:
    """The settings one expansion hands, unchanged, to every nested member."""

    path_resolver: PathResolver
    context: ExpansionContext
    preserve_locations: bool
    included_copybooks: list[str]
    validate_content: bool
    validate_levels: bool
    process_conditionals: bool
    stats: ExpansionStatistics | None
    member_paths: list[str]

    def recurse(
        self, source_code: str, source_file: str, **kwargs: Any
    ) -> tuple[str, int, bool, list[LineOrigin]]:
        return _expand_source_recursive(
            source_code,
            source_file,
            self.path_resolver,
            self.context,
            self.preserve_locations,
            self.included_copybooks,
            self.validate_content,
            self.validate_levels,
            self.process_conditionals,
            self.stats,
            member_paths=self.member_paths,
            **kwargs,
        )


def _expand_source_recursive(
    source_code: str,
    source_file: str,
    path_resolver: PathResolver,
    context: ExpansionContext,
    preserve_locations: bool,
    included_copybooks: list[str],
    validate_content: bool = True,
    validate_levels: bool = False,
    process_conditionals: bool = False,
    stats: ExpansionStatistics | None = None,
    already_stripped: bool = False,
    free_form: bool | None = None,
    define_log: list[tuple[int, dict[str, str]]] | None = None,
    initial_origins: list[LineOrigin] | None = None,
    inherited_replacing: tuple[list[ReplacingClause], ...] = (),
    member_paths: list[str] | None = None,
) -> tuple[str, int, bool, list[LineOrigin]]:
    """
    Recursively expand COPY statements in source code.

    Args:
        source_code: Source code to expand
        source_file: Name of current file (for location tracking)
        path_resolver: Path resolver for finding copybooks
        context: Expansion context for tracking state
        preserve_locations: Whether to preserve source locations
        included_copybooks: Accumulated list of included copybook paths
        validate_content: Whether to validate copybook content
        validate_levels: Whether to validate level number alignment
        process_conditionals: Whether to process conditional directives
        stats: Statistics object to update
        already_stripped: True when the caller has already run
            ``remove_comment_lines``/``strip_sequence_area`` on
            *source_code* (e.g. copybook content, normalized up front so
            REPLACING/conditional-compilation/validation never see the raw
            sequence-number or identification columns). Skips the redundant
            internal strip, which would otherwise double-strip and corrupt
            already-normalized text.
        free_form: True when *source_code* is free-form (no sequence,
            indicator or identification columns): nothing is stripped or
            merged, and the result is never re-padded. None (the default)
            detects it from the text; the copybook branch passes each
            member's own verdict down.
        define_log: The ``define_log`` that conditional-compilation
            processing of *source_code* produced (``process_conditionals``
            only): each COPY's member is processed with the symbols in effect
            on the COPY's own line, not the ones the caller started with.
        initial_origins: Where each line of *source_code* really came from,
            when that is not simply its own line of *source_file* -- a
            copybook rewritten by a REPLACING whose BY text added or removed
            lines (#561). None means identity origins.
        inherited_replacing: The REPLACING clauses of the COPY statements
            this text is nested under, innermost first (#116): IBM applies
            a COPY's REPLACING to every member nested under it, so each
            member found here gets them after its own.

    Returns:
        Tuple of (expanded_source, max_depth_reached, is_normalized, origins)
        is_normalized indicates if the returned source has had sequence numbers stripped.
        origins holds one ``(file, original line)`` pair per line of
        expanded_source -- see the ``LineOrigin`` note above.


    Raises:
        CircularReferenceError: If circular dependency detected
        NestingDepthError: If max nesting depth exceeded
        TotalExpansionSizeExceededError: If total size exceeds limit
    """
    source_origins: list[LineOrigin] = _fit_origins(
        (
            list(initial_origins)
            if initial_origins is not None
            else _identity_origins(source_file, source_code)
        ),
        source_code.count("\n") + 1,
        (source_file, 1),
    )
    _check_can_enter(source_file, path_resolver, context)

    normalized_source, merged_from, free_form = _normalize_for_copy_scan(
        source_code, context, free_form, already_stripped
    )
    copy_statements = _scan_copy_statements(
        normalized_source, source_file, merged_from, stats
    )
    # If no COPY statements, return source unchanged to preserve full fidelity.
    # is_normalized mirrors already_stripped here: if the caller already
    # stripped this content, it stays normalized even on this passthrough.
    if not copy_statements:
        return (
            source_code,
            context.current_depth,
            already_stripped and not free_form,
            source_origins,
        )

    if member_paths is None:
        member_paths = []
    opts = _ExpandOptions(
        path_resolver,
        context,
        preserve_locations,
        included_copybooks,
        validate_content,
        validate_levels,
        process_conditionals,
        stats,
        member_paths,
    )
    context.stack_push(source_file)
    max_depth = context.current_depth

    # Process COPY statements in reverse order to maintain positions
    # We use the NORMALIZED source as the base for expansion because we need valid indices
    expanded_source = normalized_source
    origins: list[LineOrigin] = _fit_origins(
        [
            source_origins[n - 1] if 0 < n <= len(source_origins) else (source_file, n)
            for n in merged_from
        ],
        normalized_source.count("\n") + 1,
        (source_file, 1),
    )
    for statement in reversed(copy_statements):
        copybook_path = _resolve_or_skip(path_resolver, statement, context, stats)
        if copybook_path is None:
            continue
        member_paths.append(copybook_path)
        member_path_start = len(member_paths) - 1
        if context.stack_contains(copybook_path):
            raise CircularReferenceError(context.expansion_stack + [copybook_path])
        member_symbols = _member_symbols(
            opts, define_log, expanded_source, origins, statement
        )
        cache_key = _member_cache_key(
            opts, copybook_path, statement, inherited_replacing, member_symbols
        )
        _warn_nested_replacing(opts, statement, inherited_replacing, source_file)
        member = _cached_member(opts, cache_key, copybook_path)
        if member is None:
            member = _shared_member(
                opts,
                cache_key,
                statement,
                copybook_path,
                expanded_source,
                member_symbols,
                free_form,
                inherited_replacing,
                source_file,
            )
            # Cache the fully expanded result using LRU-aware method
            context.cache_put(
                cache_key,
                member[0],
                member[2],
                tuple(member_paths[member_path_start:]),
            )
        expanded_copybook, nested_depth, copybook_origins = member
        max_depth = max(max_depth, nested_depth)
        expanded_source, origins = _splice_member(
            expanded_source,
            origins,
            statement,
            expanded_copybook,
            copybook_origins,
            copybook_path,
        )

    context.stack_pop()

    # Return normalized source (we don't pad here to avoid double-padding
    # during recursion). Free-form output was never stripped, so it must not
    # be re-padded either.
    return (
        expanded_source,
        max_depth,
        not free_form,
        _fit_origins(origins, expanded_source.count("\n") + 1, (source_file, 1)),
    )


#: One expanded member: its text, the nesting depth reached, its line origins.
_ExpandedMember = tuple[str, int, list[LineOrigin]]


@dataclass(frozen=True)
class _SharedMember:
    member: _ExpandedMember
    depth_delta: int
    byte_cost: int
    warnings: tuple[str, ...]
    conditional_warnings: tuple[str, ...]
    included_copybooks: tuple[str, ...]
    replaced_names: tuple[tuple[str, tuple[str, ...]], ...]
    dependency_stamps: tuple[tuple[str, tuple[int, int] | None], ...]

    @property
    def size_bytes(self) -> int:
        text, _, origins = self.member
        return (
            len(text.encode("utf-8"))
            + len(origins) * 32
            + sum(len(path.encode("utf-8")) for path, _ in self.dependency_stamps)
        )


def _shared_member(
    opts: _ExpandOptions,
    cache_key: str,
    statement: Any,
    copybook_path: str,
    expanded_source: str,
    member_symbols: dict[str, str] | None,
    free_form: bool,
    inherited_replacing: tuple[list[ReplacingClause], ...],
    source_file: str,
) -> _ExpandedMember:
    """Expand a member, reusing a bounded scan-scoped result when possible."""
    if opts.validate_levels:
        return _expand_member(
            opts,
            statement,
            copybook_path,
            expanded_source,
            member_symbols,
            free_form,
            inherited_replacing,
            source_file,
        )

    config = opts.path_resolver.search_config
    context = opts.context
    nearest = os.environ.get("LUCILLE_COPYBOOK_ORDER", "")
    root_directory = (
        os.path.dirname(os.path.abspath(context.expansion_stack[0]))
        if nearest == "nearest" and context.expansion_stack
        else None
    )
    key = (
        cache_key,
        bool(statement.sql_include),
        free_form,
        context.source_format,
        context.debug_lines,
        context.skip_missing,
        opts.process_conditionals,
        opts.validate_content,
        config.max_file_size,
        config.encoding,
        config.encoding_errors,
        tuple(map(os.path.abspath, config.directories)),
        tuple(config.extensions),
        config.case_sensitive,
        config.case_fallback,
        nearest,
        root_directory,
        _file_stamp(copybook_path),
        _preprocessor_fingerprint(copybook_path),
    )
    entry = _fs_memo.memo_expansion(
        ("expanded-member", key),
        lambda: _compute_shared_member(
            opts,
            statement,
            copybook_path,
            expanded_source,
            member_symbols,
            free_form,
            inherited_replacing,
            source_file,
        ),
        size=lambda result: result.size_bytes,
        valid=_shared_member_is_current,
    )
    if context.stack_contains(copybook_path):
        raise CircularReferenceError(context.expansion_stack + [copybook_path])
    depth = context.current_depth + entry.depth_delta
    max_nesting = config.max_nesting_depth
    if depth > max_nesting:
        raise NestingDepthError(depth, max_nesting)
    _replay_shared_member(opts, entry)
    return entry.member[0], depth, list(entry.member[2])


def _compute_shared_member(
    opts: _ExpandOptions,
    statement: Any,
    copybook_path: str,
    expanded_source: str,
    member_symbols: dict[str, str] | None,
    free_form: bool,
    inherited_replacing: tuple[list[ReplacingClause], ...],
    source_file: str,
) -> _SharedMember:
    context = opts.context
    stats = opts.stats
    starting_depth = context.current_depth
    starting_bytes = context.total_bytes
    warning_count = len(stats.warnings) if stats else 0
    conditional_count = len(context.conditional_warnings)
    member_path_count = len(opts.member_paths)
    included_count = len(opts.included_copybooks)
    replaced_before = context.replaced_names
    context.replaced_names = {}
    try:
        member = _expand_member(
            opts,
            statement,
            copybook_path,
            expanded_source,
            member_symbols,
            free_form,
            inherited_replacing,
            source_file,
        )
        replacements = tuple(
            (word, tuple(sorted(values)))
            for word, values in sorted(context.replaced_names.items())
        )
    finally:
        context.replaced_names = replaced_before
    warnings = tuple(stats.warnings[warning_count:]) if stats else ()
    conditional_warnings = tuple(context.conditional_warnings[conditional_count:])
    included = tuple(
        dict.fromkeys((copybook_path, *opts.member_paths[member_path_count:]))
    )
    result = _SharedMember(
        member=(member[0], member[1] - starting_depth, member[2]),
        depth_delta=member[1] - starting_depth,
        byte_cost=context.total_bytes - starting_bytes,
        warnings=warnings,
        conditional_warnings=conditional_warnings,
        included_copybooks=included,
        replaced_names=replacements,
        dependency_stamps=tuple((path, _file_stamp(path)) for path in included),
    )

    if stats:
        del stats.warnings[warning_count:]
    del context.conditional_warnings[conditional_count:]
    del opts.member_paths[member_path_count:]
    del opts.included_copybooks[included_count:]
    context.total_bytes = starting_bytes
    if stats:
        stats.total_bytes_processed = starting_bytes
    return result


def _shared_member_is_current(entry: _SharedMember) -> bool:
    return all(_file_stamp(path) == stamp for path, stamp in entry.dependency_stamps)


def _replay_shared_member(opts: _ExpandOptions, entry: _SharedMember) -> None:
    context = opts.context
    context.total_bytes += entry.byte_cost
    limit = opts.path_resolver.search_config.max_total_size
    if context.total_bytes > limit:
        raise TotalExpansionSizeExceededError(context.total_bytes, limit)
    if opts.stats:
        opts.stats.total_bytes_processed = context.total_bytes
        opts.stats.warnings.extend(entry.warnings)
    context.conditional_warnings.extend(entry.conditional_warnings)
    for path in entry.included_copybooks:
        if path not in opts.included_copybooks:
            opts.included_copybooks.append(path)
    opts.member_paths.extend(entry.included_copybooks)
    for word, replacements in entry.replaced_names:
        context.replaced_names.setdefault(word, set()).update(replacements)


def _check_can_enter(
    source_file: str, path_resolver: PathResolver, context: ExpansionContext
) -> None:
    """Refuse to expand *source_file* too deep, or inside its own expansion."""
    max_nesting = path_resolver.search_config.max_nesting_depth
    if context.current_depth > max_nesting:
        raise NestingDepthError(context.current_depth, max_nesting)
    if context.stack_contains(source_file):
        raise CircularReferenceError(context.expansion_stack + [source_file])


def _normalize_for_copy_scan(
    source_code: str,
    context: ExpansionContext,
    free_form: bool | None,
    already_stripped: bool,
) -> tuple[str, list[int], bool]:
    """Return the text the COPY scanner reads, its line origins, and the format.

    Normalize source for robust matching and expansion. We strip sequence
    areas and comments to ensure the lexer works consistently. Skipped when
    the caller (the copybook-content branch) already did this, since
    re-running strip_sequence_area on already-stripped text would eat 6
    more real characters off the front of every line.

    The returned ``merged_from`` holds, per normalized line, the physical
    line of *source_code* it started on -- the one step here that changes
    the line count, and so the one the source map cannot infer afterwards.
    The comment-blanking and sequence-area strips are line-preserving by
    construction (both blank in place), so nothing else has to be tracked.
    """
    merged_from: list[int] = []
    if free_form is None:
        free_form = context.source_format != "fixed" and not _looks_program_fixed(
            source_code
        )
    if free_form:
        # Free-form source has no sequence/indicator/identification columns
        # to strip and no column-7 continuation records to merge; slicing
        # it at column 7 (the previous unconditional path) cut the first
        # six characters off every line. Its `*>` comments are skipped by
        # the COPY scanner itself.
        return source_code, list(range(1, source_code.count("\n") + 2)), True
    if not already_stripped:
        source_code = strip_sequence_area(
            remove_comment_lines(source_code, keep_debug_lines=context.debug_lines)
        )
    # We must merge continuation lines to find statements split across lines
    normalized_source = normalize_continuation_lines(
        source_code, indicator_position=0, line_origins=merged_from
    )
    return normalized_source, merged_from, False


def _scan_copy_statements(
    normalized_source: str,
    source_file: str,
    merged_from: list[int],
    stats: ExpansionStatistics | None,
) -> list[Any]:
    """The COPY statements of *normalized_source*, found by the COPY lexer."""
    lexer = CopyStatementLexer(
        normalized_source, source_file, sql_include=True, line_origins=merged_from
    )
    copy_statements = lexer.tokenize_copy_statements()
    # Surface COPY statements the lexer recognized but had to drop (missing
    # terminating period, unterminated pseudo-text) — they are never expanded
    # and used to vanish silently (audit 2026-07-07 H6a/H6c).
    if stats is not None and lexer.warnings:
        stats.warnings.extend(lexer.warnings)
    return copy_statements


def _resolve_or_skip(
    path_resolver: PathResolver,
    statement: Any,
    context: ExpansionContext,
    stats: ExpansionStatistics | None,
) -> str | None:
    """The member's path, or None when a missing member is left as written."""
    try:
        return _resolve_member(path_resolver, statement, context.expansion_stack)
    except CopybookNotFoundError as exc:
        if statement.sql_include:
            # EXEC SQL INCLUDE of a member the precompiler supplies
            # (SQLCA, SQLDA) or one the shop keeps elsewhere: leave the
            # statement as written -- the parser handles it as the EXEC
            # SQL statement it is -- rather than failing the expansion.
            # Only the precompiler's own members are expected to be
            # missing; any other name (a DCLGEN, a shared COMMAREA) was
            # left out silently before, and every analyzer then read a
            # program without its declarations with nothing to say so.
            if (
                stats is not None
                and statement.member_name.upper() not in PRECOMPILER_MEMBERS
            ):
                stats.warnings.append(
                    f"EXEC SQL INCLUDE {statement.member_name} was not "
                    f"expanded: {exc}; the statement was left as written"
                )
            return None
        if context.skip_missing:
            # One missing member must not cost every other one its
            # expansion. The COPY stays as written; the parser then
            # reports it as not expanded, like any unexpanded COPY.
            if stats is not None:
                stats.warnings.append(f"{exc}; the COPY was left as written")
            return None
        raise


def _member_symbols(
    opts: _ExpandOptions,
    define_log: list[tuple[int, dict[str, str]]] | None,
    expanded_source: str,
    origins: list[LineOrigin],
    statement: Any,
) -> dict[str, str] | None:
    """The conditional-compilation symbols in effect on the COPY's line.

    A >>DEFINE above this COPY is in effect inside the member (IBM
    processes compiler directives and COPY in one sequential pass).
    The member's conditional compilation therefore depends on where
    the COPY sits, so those symbols are part of the cache key.
    """
    if not opts.process_conditionals:
        return None
    member_symbols = opts.context.defined_symbols
    if define_log:
        copy_line = expanded_source.count("\n", 0, statement.start_index)
        if copy_line < len(origins):
            member_symbols = _symbols_at_line(define_log, origins[copy_line][1])
    return member_symbols


def _member_cache_key(
    opts: _ExpandOptions,
    copybook_path: str,
    statement: Any,
    inherited_replacing: tuple[list[ReplacingClause], ...],
    member_symbols: dict[str, str] | None,
) -> str:
    """The cache key of one member's expansion.

    We can only reuse an expansion for the same file + same replacements
    (and, under conditional compilation, the same symbols).
    """
    context = opts.context
    key = context.get_cache_key(copybook_path, statement.replacing_clauses)
    if inherited_replacing:
        # The member's text depends on the REPLACING it is nested under.
        key += "::under=" + "|".join(
            context.get_cache_key("", clauses) for clauses in inherited_replacing
        )
    if member_symbols is not None:
        key += "::" + repr(sorted(member_symbols.items()))
    return key


def _warn_nested_replacing(
    opts: _ExpandOptions,
    statement: Any,
    inherited_replacing: tuple[list[ReplacingClause], ...],
    source_file: str,
) -> None:
    if statement.replacing_clauses and inherited_replacing and opts.stats:
        opts.stats.warnings.append(
            f"{source_file}: COPY {statement.member_name} REPLACING is "
            "nested under another COPY ... REPLACING; IBM allows only one "
            "REPLACING in a chain of nested COPY statements (both were "
            "applied, the inner one first)"
        )


def _charge_bytes(opts: _ExpandOptions, content: str) -> None:
    """Count *content* toward the expansion's total size, and enforce the limit."""
    context = opts.context
    context.total_bytes += len(content.encode("utf-8"))
    if opts.stats:
        opts.stats.total_bytes_processed = context.total_bytes
    limit = opts.path_resolver.search_config.max_total_size
    if context.total_bytes > limit:
        raise TotalExpansionSizeExceededError(context.total_bytes, limit)


def _cached_member(
    opts: _ExpandOptions, cache_key: str, copybook_path: str
) -> _ExpandedMember | None:
    """The member's expansion from the cache, or None on a miss."""
    expanded_copybook = opts.context.cache_get(cache_key)
    if expanded_copybook is None:
        return None
    copybook_origins = opts.context.cache_get_origins(cache_key) or _identity_origins(
        copybook_path, expanded_copybook
    )
    opts.member_paths.extend(
        opts.context.cache_get_dependencies(cache_key) or (copybook_path,)
    )
    # A cache hit still inserts real content into the expansion
    # (diamond dependency: same member COPYd multiple times) -- it
    # must count toward total_bytes the same as a miss does, or
    # max_total_size silently under-enforces (M14).
    _charge_bytes(opts, expanded_copybook)
    return expanded_copybook, opts.context.current_depth + 1, copybook_origins


def _read_member(
    opts: _ExpandOptions, statement: Any, copybook_path: str, free_form: bool
) -> tuple[str, str, bool]:
    """Read a member and give it the parent's stripped shape.

    Returns (stripped content, raw content, whether the member is free-form).
    """
    context = opts.context
    stats = opts.stats
    config = opts.path_resolver.search_config
    # Read copybook content with encoding detection (or forced override).
    # Lossy decodes are recorded in ExpansionStatistics.warnings so
    # callers see when bytes were silently replaced with U+FFFD.
    raw_content = _cached_read_file(
        copybook_path,
        encoding_override=config.encoding,
        warnings=stats.warnings if stats else [],
        encoding_errors=config.encoding_errors,
    )
    # Measured on the raw file content (matching the on-disk size) before
    # the strip below.
    _charge_bytes(opts, raw_content)

    # Strip the sequence-number (columns 1-6) and identification
    # (columns 73-80) areas, and blank comment lines, before anything
    # below inspects or rewrites this content. REPLACING/>>IF/
    # validation all operate on the program-text stream, which by
    # definition excludes those administrative columns. Doing this
    # *after* REPLACING (the previous order) let a length-changing
    # REPLACING move the column-72 boundary relative to the
    # original line: a shrinking replacement pulled identification
    # text into the kept window, and a growing one silently
    # truncated real code (including its terminating period).
    member_free_form = context.source_format != "fixed" and not (
        _looks_fixed_format(raw_content, default=not free_form)
    )
    if member_free_form and not free_form and stats is not None:
        stats.warnings.append(
            f"Copybook {statement.member_name} was read as free-form although "
            f"the program that copies it is fixed-format: most of its "
            f"lines have no valid column-7 indicator. If it is fixed "
            f"format, pass --source-format fixed (lucille.toml: "
            f"source_format: fixed)"
        )
    content = raw_content
    if not member_free_form:
        content = strip_sequence_area(
            remove_comment_lines(content, keep_debug_lines=context.debug_lines)
        )
    elif not free_form:
        # A free-form member spliced into a fixed-format parent: the
        # stripped shape (and the final 6-column re-pad) expect each
        # line to begin with its indicator column, so give the
        # member one -- otherwise its first character would land in
        # column 7 and be read as the indicator.
        content = "\n".join(
            (" " + line) if line.strip() else line for line in content.split("\n")
        )
    return content, raw_content, member_free_form


def _validate_member(
    opts: _ExpandOptions,
    copybook_path: str,
    content: str,
    raw_content: str,
    member_free_form: bool,
    statement: Any,
    expanded_source: str,
) -> None:
    """Run the content and level-number checks the caller asked for."""
    stats = opts.stats
    if opts.validate_content:
        warnings = validate_copybook_content(
            content,
            copybook_path,
            raw_content=raw_content,
            # The content validated here is the STRIPPED one: its
            # indicator sits at index 0, not 6. Validating with the
            # raw-source default made the continued-literal quote
            # discount never fire, so every copybook with a
            # continued literal drew a false "unbalanced quotes".
            indicator_position=None if member_free_form else 0,
        )
        if stats and warnings:
            stats.warnings.extend(warnings)
    if opts.validate_levels:
        # Get context before the COPY statement
        statement_start = expanded_source.find(statement.original_text)
        if statement_start != -1:
            level_warnings = validate_level_numbers(
                expanded_source[:statement_start], content, copybook_path
            )
            if stats and level_warnings:
                stats.warnings.extend(level_warnings)


def _replacing_chain(
    statement: Any, inherited_replacing: tuple[list[ReplacingClause], ...]
) -> list[list[ReplacingClause]]:
    """The COPY's REPLACING, then the ones it is nested under (#116).

    An EXEC SQL INCLUDE is the precompiler's, not COPY's: no REPLACING
    reaches it (a DCLGEN's host variables must keep the names of their
    DB2 columns).
    """
    if statement.sql_include:
        return []
    own = [statement.replacing_clauses] if statement.replacing_clauses else []
    return [*own, *inherited_replacing]


def _expand_member(
    opts: _ExpandOptions,
    statement: Any,
    copybook_path: str,
    expanded_source: str,
    member_symbols: dict[str, str] | None,
    free_form: bool,
    inherited_replacing: tuple[list[ReplacingClause], ...],
    source_file: str,
) -> _ExpandedMember:
    """Read, check, rewrite and recursively expand one member (a cache miss)."""
    context = opts.context
    content, raw_content, member_free_form = _read_member(
        opts, statement, copybook_path, free_form
    )
    _validate_member(
        opts,
        copybook_path,
        content,
        raw_content,
        member_free_form,
        statement,
        expanded_source,
    )

    # Process conditional compilation directives if requested
    member_define_log: list[tuple[int, dict[str, str]]] | None = None
    if opts.process_conditionals:
        member_define_log = []
        content = _member_conditionals(
            content,
            member_symbols if member_symbols is not None else context.defined_symbols,
            copybook_path,
            context,
            opts.stats,
            member_define_log,
        )

    if copybook_path not in opts.included_copybooks:
        opts.included_copybooks.append(copybook_path)

    # content is already stripped (indicator at 0).
    replacing_chain = _replacing_chain(statement, inherited_replacing)
    replaced_origins: list[LineOrigin] | None = None
    if replacing_chain:
        content, replaced_origins = _replace_member_text(
            content,
            replacing_chain,
            copybook_path,
            context,
            opts.path_resolver,
            opts.stats,
        )

    # A SUPPRESS clause only controls the compiler listing: the content is
    # included all the same.
    context.current_depth += 1
    context.current_file = copybook_path
    nested_free_form = member_free_form and free_form
    expanded, nested_depth, nested_normalized, copybook_origins = opts.recurse(
        content,
        copybook_path,
        already_stripped=True,
        # A free-form member under a fixed-format parent was just given
        # the stripped fixed shape above.
        free_form=nested_free_form,
        define_log=member_define_log,
        initial_origins=replaced_origins,
        inherited_replacing=tuple(replacing_chain),
    )
    # content was already stripped above, so nested_normalized is always
    # True here; this fixup is kept as a defensive no-op in case that
    # invariant ever changes.
    if not nested_normalized and not nested_free_form:
        expanded, copybook_origins = _renormalize_nested(
            expanded, copybook_origins, copybook_path, context
        )
    context.current_depth -= 1
    context.current_file = source_file
    return expanded, nested_depth, copybook_origins


def _renormalize_nested(
    expanded: str,
    copybook_origins: list[LineOrigin],
    copybook_path: str,
    context: ExpansionContext,
) -> tuple[str, list[LineOrigin]]:
    """Strip and merge a nested expansion that came back un-normalized."""
    nested_merged_from: list[int] = []
    expanded = normalize_continuation_lines(
        strip_sequence_area(
            remove_comment_lines(expanded, keep_debug_lines=context.debug_lines)
        ),
        indicator_position=0,
        line_origins=nested_merged_from,
    )
    # This merges lines, so the origins from the recursion no longer line up
    # one-to-one; re-index them through the merge.
    return expanded, [
        (
            copybook_origins[n - 1]
            if 0 < n <= len(copybook_origins)
            else (copybook_path, n)
        )
        for n in nested_merged_from
    ]


def _splice_member(
    expanded_source: str,
    origins: list[LineOrigin],
    statement: Any,
    expanded_copybook: str,
    copybook_origins: list[LineOrigin],
    copybook_path: str,
) -> tuple[str, list[LineOrigin]]:
    """Put a member's expansion where its COPY statement stood, text and origins.

    The caller goes through the COPY statements in reverse, so the lexer's
    indices of the ones still to come stay valid.
    """
    # `expanded_copybook` (fresh or cached) still carries the copybook's
    # own trailing "\n" -- the terminator of its last real line, not a
    # blank line of content. The splice below inserts it into a span
    # that already ends in the COPY statement's own line terminator
    # (`expanded_source[statement_end:]` starts right after the
    # statement, keeping the newline that closed its line), so leaving
    # both in doubles that boundary: one phantom blank physical line per
    # COPY statement, compounding with nesting. It also over-counts
    # `copybook_line_count` below by one, which pads the spliced-in
    # origins to match -- so the fix has to happen before that count is
    # taken, not just in the text splice. Stripping exactly one trailing
    # newline here (never more, so a copybook with a genuine blank final
    # line keeps it) lets `expanded_source[statement_end:]` supply the
    # single boundary the un-expanded source already had.
    if expanded_copybook.endswith("\n"):
        expanded_copybook = expanded_copybook[:-1]

    statement_start = statement.start_index
    statement_end = statement.end_index

    # Splice the source map exactly as the text is spliced. The COPY
    # statement occupies the lines [start_line, end_line] of the text as it
    # stands now (a COPY with a REPLACING clause legally spans several);
    # the copybook's own lines replace them. The first spliced line is
    # credited to the *parent* only when the parent had real text before
    # the COPY on that line (`COPY X.` on a line of its own, the normal
    # case, credits it to the copybook). Text AFTER the COPY's period on
    # its last line is moved onto a physical line of its own, in its own
    # columns, credited to that parent line: appended to the copybook's
    # last line it inherited the copybook's origin, so lint blamed the
    # member for a parent item (#355, option (b)).
    start_line = expanded_source.count("\n", 0, statement_start)
    end_line = expanded_source.count("\n", 0, statement_end)
    head_start = expanded_source.rfind("\n", 0, statement_start) + 1
    head_has_text = bool(expanded_source[head_start:statement_start].strip())
    tail_end = expanded_source.find("\n", statement_end)
    if tail_end == -1:
        tail_end = len(expanded_source)
    tail_has_text = bool(expanded_source[statement_end:tail_end].strip())

    copybook_line_count = expanded_copybook.count("\n") + 1
    spliced = _fit_origins(
        list(copybook_origins), copybook_line_count, (copybook_path, 1)
    )
    if head_has_text and start_line < len(origins):
        spliced[0] = origins[start_line]
    if tail_has_text and end_line < len(origins):
        spliced.append(origins[end_line])
        tail_column = statement_end - (
            expanded_source.rfind("\n", 0, statement_end) + 1
        )
        expanded_copybook += "\n" + " " * tail_column
    origins = origins[:start_line] + spliced + origins[end_line + 1 :]

    # `COPY X.` on a line of its own: the blanks before it are the COPY
    # statement's OWN indentation, not the copied text's. Splicing at
    # `statement_start` would prepend them to the member's first line,
    # which is that line's columns as its author wrote them -- so a `01`
    # copied from a member that puts it in Area A lands in Area B, and a
    # far-right `COPY` pushes the line past column 72, where
    # `_fit_fixed_format_width` then squeezes its blanks out or wraps it
    # onto an extra physical line (shifting every following line number).
    # A member's lines are inserted as whole source records, in their own
    # columns, so the splice starts at the beginning of the record. When
    # the parent DOES have text before the COPY on that line, those
    # characters are program text and must survive -- hence the guard.
    text_start = statement_start if head_has_text else head_start

    return (
        expanded_source[:text_start]
        + expanded_copybook
        + expanded_source[statement_end:]
    ), origins


__all__ = [
    "detect_encoding",
    "convert_to_utf8",
    "read_file_with_encoding",
    "expand_copybooks",
    "clear_file_cache",
    "set_file_cache_size",
    "get_file_cache_stats",
]


#: A COPY diagnostic from the parser's own un-expanded-COPY strip pass
#: (``CopyStatementLexer(source, "<main>")`` over the EXPANDED text).
_STRIP_PASS_COPY_WARNING_RE = re.compile(
    r"<main>: ((?:COPY|EXEC SQL INCLUDE)\b.*?\bline )(\d+)\b"
)


def _replacing_keyword_at(text: str, start: int, end: int) -> int:
    """Where the REPLACING keyword of the COPY in ``text[start:end]`` starts
    (outside a quoted member name), or *start* when it is not found."""
    quote = ""
    i = start
    while i < end:
        char = text[i]
        if quote:
            if char == quote:
                quote = ""
        elif char in "'\"":
            quote = char
        elif (
            text[i : i + 9].upper() == "REPLACING"
            and (i == 0 or not (text[i - 1].isalnum() or text[i - 1] in "-_:"))
            and not (text[i + 9 : i + 10].isalnum() or text[i + 9 : i + 10] in "-_")
        ):
            return i
        i += 1
    return start


def _protected_statements(text: str, path: str) -> list[tuple[int, int]]:
    """The spans of *text* that REPLACING must not touch (#116): the
    REPLACING phrase of a nested COPY (an outer clause would rewrite its
    operands, so neither substitution reached its member) and a whole EXEC
    SQL INCLUDE (left as written for SQLCA / SQLDA). The nested COPY's
    member name and library are replaced as before, so a name the clauses
    supply (``COPY :M:-REC.``, with or without its own REPLACING) still
    resolves."""
    lexer = CopyStatementLexer(text, path, sql_include=True)
    spans: list[tuple[int, int]] = []
    for s in lexer.tokenize_copy_statements():
        if s.sql_include:
            spans.append((s.start_index, s.end_index))
        elif s.replacing_clauses:
            at = _replacing_keyword_at(text, s.start_index, s.end_index)
            spans.append((at, s.end_index))
    return spans


def _replace_around(
    text: str, spans: list[tuple[int, int]], clauses: list[ReplacingClause]
) -> tuple[str, list[int]]:
    """Apply *clauses* to *text* outside *spans*, each stretch between two
    spans on its own (a pattern never reaches into or across a protected
    statement, and nothing stands in for one that a clause could match):
    the result, and the 1-based line of *text* each of its lines came from."""
    pieces: list[tuple[str, list[int]]] = []
    cursor = 0
    for start, end in [*spans, (len(text), len(text))]:
        first = text.count("\n", 0, cursor) + 1
        stretch = text[cursor:start]
        step: list[int] = []
        replaced = apply_replacing_clauses(
            stretch, clauses, indicator_position=0, line_origins=step
        )
        pieces.append((replaced, [first + n - 1 for n in step]))
        if end > start:
            kept = text[start:end]
            top = text.count("\n", 0, start) + 1
            pieces.append((kept, [top + n for n in range(kept.count("\n") + 1)]))
        cursor = end
    out = ""
    lines_from: list[int] = []
    for piece, origins in pieces:
        origins = _fit_line_numbers(origins, piece.count("\n") + 1)
        if lines_from:
            # The piece goes on where the last one stopped: its first line
            # is that line's continuation, credited to where it started.
            origins = origins[1:]
        out += piece
        lines_from += origins
    return out, lines_from


def _fit_line_numbers(numbers: list[int], count: int) -> list[int]:
    """*numbers* cut or padded (with its last) to *count* entries."""
    if len(numbers) >= count:
        return numbers[:count]
    return numbers + [numbers[-1] if numbers else 1] * (count - len(numbers))


def _replace_member_text(
    content: str,
    chain: list[list[ReplacingClause]],
    copybook_path: str,
    context: ExpansionContext,
    path_resolver: PathResolver,
    stats: ExpansionStatistics | None,
) -> tuple[str, list[LineOrigin]]:
    """Apply each clause list of *chain* in turn to one member's own text
    (never across members, #116), its protected nested statements kept as
    written: the replaced text, and where each of its lines came from
    (#561). The growth is charged to the size limit."""
    before = len(content.encode("utf-8"))
    written = content
    lines_from = list(range(1, content.count("\n") + 2))
    for clauses in chain:
        # Re-found each time: an earlier list may have moved the statements.
        spans = _protected_statements(content, copybook_path)
        content, step = _replace_around(content, spans, clauses)
        lines_from = [
            lines_from[n - 1] if 0 < n <= len(lines_from) else n for n in step
        ]
    record_replaced_names(written, content, context.replaced_names)
    # The recursion numbers its input from line 1; after a BY text that
    # added or removed lines that numbering is not the copybook's (#561).
    origins = [(copybook_path, n) for n in lines_from]
    # The raw-content charge is taken before REPLACING, and a BY text longer
    # than its operand multiplies the member: a 48 KB copybook grew to
    # 5.5 MB under a 1 MB max_total_size. Charge the growth too.
    growth = len(content.encode("utf-8")) - before
    if growth > 0:
        context.total_bytes += growth
        if stats:
            stats.total_bytes_processed = context.total_bytes
        if context.total_bytes > path_resolver.search_config.max_total_size:
            raise TotalExpansionSizeExceededError(
                context.total_bytes, path_resolver.search_config.max_total_size
            )
    return content, origins


def _locate_strip_pass_warning(
    warning: str, source_map: dict[int, tuple[str, int]] | None
) -> str:
    """*warning* re-stated in the coordinates of the file a human edits.

    The parser's strip pass runs over the expanded text, so its COPY
    diagnostics count expanded lines and are labelled ``<main>``; the
    expander reports the same COPY in the original file's lines (#256).
    Translating through the expansion source map makes the two agree, so
    the caller sees one diagnostic, at the right line.
    """
    match = _STRIP_PASS_COPY_WARNING_RE.match(warning) if source_map else None
    if match is None or source_map is None:
        return warning
    origin = source_map.get(int(match.group(2)))
    if origin is None:
        return warning
    origin_file, origin_line = origin
    return f"{origin_file}: {match.group(1)}{origin_line}{warning[match.end() :]}"
