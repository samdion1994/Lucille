"""
Helper utilities for JCL syntax handling.

Contains utility functions for JCL-specific syntax operations used by the
main parse path: ``read_source``, ``normalize_jcl_line``, ``is_positional_key``.
"""

from __future__ import annotations

import fnmatch
import os
import re
import threading
import time
from collections import OrderedDict
from collections.abc import Mapping, Sequence
from pathlib import Path, PurePath
from typing import Any

# The one record splitter for JCL source and in-stream data (issue #62) and
# the path-traversal guard of the PROC / INCLUDE loaders live in lucille.core;
# they stay importable from here.
from lucille.core.lines import split_source_lines as split_source_lines
from lucille.core.paths import is_within_directory as is_within_directory
from lucille.core.paths import library_dir_within as library_dir_within
from lucille.core.source_io import decode_source as _decode_member
from lucille.core.source_io import read_source as _read_member

#: Prefix used to store positional (keyword-less) JCL parameters in dicts.
POSITIONAL_PARAM_PREFIX: str = "_pos_"


class QuotedValue(str):
    """A parameter value that was coded in apostrophes (``PATH='/u/a,b'``).

    The parse removes the apostrophes; the type remembers them, so a symbol
    substituted into the value is never re-scanned for operands (its commas
    and parentheses are text, #192 follow-up). It is an ordinary ``str`` for
    every other purpose.
    """

    __slots__ = ()


def is_positional_key(key: str) -> bool:
    """Return ``True`` if *key* represents a positional (keyword-less) JCL parameter."""
    return key.startswith(POSITIONAL_PARAM_PREFIX)


def instream_delimiter(parameters: dict[str, Any]) -> tuple[Any, bool] | None:
    """Return ``(delimiter, ends_at_slash)`` if a DD's parameters open in-stream data.

    The one rule both the source pre-scan and the JobBuilder use, so they can
    never disagree about where data starts. In-stream data starts at ``DD *``
    or ``DD DATA`` only; ``DLM=`` changes the delimiter of such a DD and is
    ignored anywhere else. *parameters* are the DD's parsed parameters, so a
    ``DLM=`` inside a quoted value (``PATH='/u/DLM=1'``) is never mistaken for
    the keyword. ``DD *`` without ``DLM=`` also ends at the next ``//``
    record; ``DD DATA`` does not, so ``//`` can be data. The delimiter is
    returned as parsed (a list for a malformed ``DLM=(A,B)``), for the caller
    to validate.
    """
    is_star = bool(parameters.get("*")) or any(
        v == "*" for k, v in parameters.items() if is_positional_key(k)
    )
    if not (is_star or "DATA" in parameters):
        return None
    has_dlm = "DLM" in parameters
    delimiter = _unquote_delimiter(parameters.get("DLM", "/*"))
    if delimiter == "":
        return "/*", is_star
    return delimiter, is_star and not has_dlm


def _unquote_delimiter(delimiter: Any) -> Any:
    """Drop the apostrophes around a quoted ``DLM='$$'`` value."""
    if (
        isinstance(delimiter, str)
        and len(delimiter) >= 2
        and delimiter.startswith("'")
        and delimiter.endswith("'")
    ):
        return delimiter[1:-1]
    return delimiter


def xmit_delimiter(parameters: dict[str, Any]) -> Any:
    """Return the delimiter that ends the records transmitted by ``//X XMIT``.

    Transmitted records are a whole job stream, so ``//`` never ends them --
    only ``/*`` or the ``DLM=`` delimiter does. Like :func:`instream_delimiter`
    the value is returned as parsed (a list for a malformed ``DLM=(A,B)``) for
    the caller to validate.
    """
    delimiter = _unquote_delimiter(parameters.get("DLM", "/*"))
    return "/*" if delimiter == "" else delimiter


_RE_JES_XMIT = re.compile(r"/\*XMIT(?:\s|$)", re.IGNORECASE)
_RE_JES_DLM = re.compile(r"(?:^|[\s,])DLM=([^\s,]+)", re.IGNORECASE)


def is_jes_xmit(line: str) -> bool:
    """Return ``True`` if *line* is a JES2 ``/*XMIT`` control statement."""
    return _RE_JES_XMIT.match(line) is not None


def jes_xmit_delimiter(operands: str) -> str:
    """Return the delimiter ending the data of a JES2 ``/*XMIT`` statement.

    *operands* is the statement text after ``/*XMIT`` (``NODE2 DLM=$$``); its
    ``DLM=`` keyword is blank-delimited free text, not a tokenized operand.
    """
    match = _RE_JES_DLM.search(operands)
    if match is None:
        return "/*"
    delimiter = _unquote_delimiter(match.group(1))
    return delimiter if isinstance(delimiter, str) and delimiter else "/*"


def jcl_value_text(value: Any) -> str:
    """Render a tokenized operand value back as JCL text.

    The statement tokenizer stores a parenthesised operand as a list --
    ``DISP=(NEW,CATLG)`` becomes ``["NEW", "CATLG"]`` -- and a bare flag as
    ``True``. Wherever such a value is used as text (a symbol's value, a SET
    value) it must read ``(NEW,CATLG)``, never the Python repr.
    """
    if isinstance(value, (list, tuple)):
        return "(" + ",".join(jcl_value_text(v) for v in value) + ")"
    if value is True or value is None:
        return ""
    return str(value)


def dd_dataset_name(params: Mapping[str, Any]) -> str | None:
    """A DD's dataset name from its operands: ``DSN=``, else ``DSNAME=``.

    ``DSN=(A.B)`` tokenizes to a list; the name is always text, so it is kept
    as coded ("(A.B)") for validate_jcl() to report as an invalid dataset
    name instead of crashing on it (#121). A plain DD and a PROC override
    both go through here (#72).
    """
    value = params.get("DSN")
    if value is None:
        value = params.get("DSNAME")
    if isinstance(value, list):
        return jcl_value_text(value)
    return value


def _continues_on_next_record(line: str) -> bool:
    """True if a 72-character ``//`` statement record leaves its operand open
    at column 71: a trailing comma, or an unclosed quoted string."""
    if not line.startswith("//") or line.startswith("//*"):
        return False
    return line[70] == "," or line[:71].count("'") % 2 == 1


def _comma_in_column_72(line: str) -> bool:
    """True if a 72-character ``//`` statement record has a comma in column 72."""
    return line[71] == "," and line.startswith("//") and not line.startswith("//*")


def _is_continuation_record(line: str) -> bool:
    """True if *line* is a ``//`` record with a blank name field and operands."""
    return line.startswith("// ") and bool(line[3:].strip())


def _has_column_72_indicator(line: str, next_line: str | None) -> bool:
    """True if column 72 of a 72-character record is a continuation indicator.

    Such a record is a fixed-format card whose sequence field was trimmed.
    A blank column 71 says so on its own. With column 71 non-blank, the
    record could equally be an editor line whose last character is content,
    so column 72 counts as the indicator only when the next record,
    *next_line*, is a continuation *and* either the operand is left open at
    column 71 (trailing comma or unclosed quote, issue #80) or column 72 is a
    comma. A comma there is what an 80-column card carries as its
    continuation indicator too; reading it as operand text instead would
    merge the next record into a statement that, as a card, is complete, so
    the same JCL would parse differently with and without its sequence field.
    """
    if len(line) != 72 or line[71].isspace():
        return False
    if line[70] == " ":
        return True
    return (
        next_line is not None
        and (_continues_on_next_record(line) or _comma_in_column_72(line))
        and _is_continuation_record(next_line)
    )


def is_continued_card_image(line: str, next_line: str | None = None) -> bool:
    """Return ``True`` if raw record *line* is a card image continued in column 72.

    Exactly the records :func:`normalize_jcl_line` takes a non-blank column-72
    continuation indicator off (*next_line* is the raw record after *line*,
    as there). For such a record the statement text fills columns 1-71, so
    blanks up to column 71 are known to be coded -- which matters when a
    quoted string is continued: it runs through column 71 and its trailing
    blanks are part of the value (issue #65).
    """
    if is_fixed_format_record(line):
        return not line[71].isspace()
    if is_overlong_record(line):
        return False
    return _has_column_72_indicator(line, next_line)


#: Length of a card-image record: columns 1-71 text, 72 continuation,
#: 73-80 sequence field.
CARD_IMAGE_LENGTH = 80


def is_overlong_record(line: str) -> bool:
    """Whether *line* has text past column 80, so it cannot be a card image.

    JCL records are 80 columns. A longer record (from an editor that does not
    wrap) is read whole: cutting it at column 71 like a card image would
    silently drop the operands past column 71. The parse reports it.
    """
    return len(line.rstrip()) > CARD_IMAGE_LENGTH


def is_fixed_format_record(line: str) -> bool:
    """Whether *line* is an 80-column record whose columns 72-80 are not text.

    At least 80 characters, with nothing but blanks past column 80.
    """
    return len(line) >= CARD_IMAGE_LENGTH and not is_overlong_record(line)


def reaches_column_71(record: str) -> bool:
    """Whether statement *record* is written out through column 71.

    An 80-column record is (:func:`is_fixed_format_record`), and so is a
    shorter one with text or blanks in column 71 and nothing after it. A
    quoted string continued from such a record runs through column 71 and
    resumes in column 16 of the next record, so the blanks on both sides of
    the break are part of it (z/OS MVS JCL Reference, "Continuing JCL
    statements"; META-J5, GEN-J2). Only a record that stops short of column
    71 keeps the lenient join of other editor records.
    """
    return is_fixed_format_record(record) or (
        len(record) >= 71 and not record[71:].strip()
    )


def is_card_image(record: str) -> bool:
    """Whether in-stream *record* is an 80-column card image.

    In-stream data keeps a card image whole and trims the trailing blanks of
    any other record (issue #115), so exactly 80 columns is what tells a card
    -- whose columns 72-80 are not statement text -- from an editor line of
    72-79 characters, which is text to its last column.
    """
    return len(record) == CARD_IMAGE_LENGTH


def control_card_text(text: str) -> str:
    """In-stream control statements as a utility reads them.

    A card image (:func:`is_card_image`) is cut to columns 1-71, so a
    numbered deck does not leak its continuation column and sequence field
    into the statements; any other record is taken whole.
    """
    return "\n".join(
        record[:71].rstrip() if is_card_image(record) else record
        for record in split_source_lines(text)
    )


def normalize_jcl_line(line: str, next_line: str | None = None) -> str:
    """
    Normalize JCL line by removing extra whitespace and handling continuations.

    Strips mainframe sequence numbers from columns 73-80 and the column-72
    continuation indicator.  In the standard 80-column JCL record format
    columns 1-71 hold the statement, column 72 holds a non-blank character
    when the statement continues on the next record, and columns 73-80 are
    identifier/sequence fields.  None of those must be interpreted as JCL
    content.

    Truncation is only applied when the raw line is at least 80 characters,
    indicating a true mainframe fixed-width record.  Lines shorter than 80
    characters are assumed to come from a modern text editor where all
    characters are actual JCL content and must not be truncated — with one
    exception: a record of exactly 72 characters whose column 72 is a
    continuation indicator is a fixed-format record that had its trailing
    sequence field trimmed. That is the case when column 71 is blank, or when
    column 71 leaves the operand open (a trailing comma or an unclosed quoted
    string) and *next_line*, the raw record after *line*, is a continuation
    record (``//`` and a blank name field). Without *next_line* only the
    blank-column-71 case applies. Use :func:`normalize_jcl_lines` for a whole
    source.

    Args:
        line: Raw JCL line
        next_line: The raw record after *line*, if any

    Returns:
        Normalized line
    """
    # Strip mainframe sequence numbers (cols 73-80, 0-indexed 72-79) and the
    # column-72 continuation indicator (0-indexed 71).  Only do this for full
    # 80-column mainframe records; shorter lines are modern text-editor JCL
    # where every character is content.
    if is_fixed_format_record(line) or _has_column_72_indicator(line, next_line):
        line = line[:71]

    # Remove trailing whitespace but preserve leading spaces for continuation detection
    line = line.rstrip()

    # Convert tabs to spaces
    line = line.expandtabs(4)

    return line


def normalize_jcl_lines(raw_lines: Sequence[str]) -> list[str]:
    """:func:`normalize_jcl_line` every record of *raw_lines*, with lookahead."""
    return [
        normalize_jcl_line(line, raw_lines[i + 1] if i + 1 < len(raw_lines) else None)
        for i, line in enumerate(raw_lines)
    ]


#: Longest value a symbol substitution may produce: a resolved SET value, a
#: pre-resolved SET table entry, or the characters one ``substitute_symbols()``
#: call splices in. A safety limit against chained symbols that double at each
#: step (``SET A2='&A1&A1'`` ...), deliberately far above the z/OS 255-character
#: symbol limit so every currently accepted job still parses. Past it the text
#: is left unresolved with a warning, or the strict paths raise.
MAX_SYMBOL_VALUE_LENGTH: int = 65536


#: Largest PROC / INCLUDE library member the loaders will read. Members are
#: named by the JCL being parsed, so an oversized file is refused (read as
#: missing, with a warning) rather than pulled into memory whole.
MAX_LIBRARY_MEMBER_BYTES: int = 4 * 1024 * 1024

#: File extensions a PROC or INCLUDE member may have in a library directory,
#: in search order (any case); a member with no extension is tried last.
LIBRARY_MEMBER_EXTENSIONS: tuple[str, ...] = (".jcl", ".prc", ".proc")


def library_member_paths(directory: Path, name: str) -> list[Path]:
    """The files that may hold member *name* in *directory*, in search order.

    Source trees exported from a mainframe are often lowercase, and many keep
    every member as ``NAME.prc`` (AWS CardDemo), so the name is tried
    upper-case, as coded and lower-case with each of
    :data:`LIBRARY_MEMBER_EXTENSIONS` in either case, then with no extension.
    The caller still checks each path stays inside *directory*.
    """
    upper, lower = name.upper(), name.lower()
    paths = [
        directory / f"{stem}{suffix}"
        for ext in LIBRARY_MEMBER_EXTENSIONS
        for stem in (upper, name, lower)
        for suffix in (ext, ext.upper())
    ]
    return [*paths, directory / lower, directory / upper]


#: Whether a folder name differing only in case is a different folder, so a
#: library folder named in another case than the JCL codes must be found by
#: listing its parent. On Windows the name as coded already opens any
#: spelling, so :func:`library_dirs` never lists a folder there.
_CASE_SENSITIVE_NAMES: bool = os.name != "nt"

#: Folder listings kept across loaders and jobs: folder -> (its
#: ``(st_ino, st_mtime_ns, st_ctime_ns)`` when listed, its subfolders by
#: lower-case name). A listing is used while that key is unchanged (adding,
#: removing or renaming an entry changes the mtime), so a long-lived process
#: sees new folders.
_LISTINGS: OrderedDict[Path, tuple[tuple[int, int, int], dict[str, list[str]]]] = (
    OrderedDict()
)
_LISTINGS_MAX = 1024
_LISTINGS_LOCK = threading.Lock()
#: A listing is kept only when its folder last changed at least this long
#: before it was read: a change within the file system's timestamp
#: granularity (2 s on FAT, 1 s on ext3 / HFS+) may leave the mtime as it was.
_RACY_SECONDS = 2.0


def _subfolders_by_name(folder: Path) -> dict[str, list[str]] | None:
    """The subfolders of *folder* by lower-case name; ``None`` when *folder*
    cannot be read."""
    found: dict[str, list[str]] = {}
    try:
        with os.scandir(folder) as entries:
            for entry in entries:
                if entry.is_dir():
                    found.setdefault(entry.name.lower(), []).append(entry.name)
    except OSError:
        return None
    return found


def _kept_subfolders(folder: Path) -> dict[str, list[str]]:
    """:func:`_subfolders_by_name`, read once while *folder* is unchanged
    (:data:`_LISTINGS`): one ``stat`` when it is kept. A folder that cannot
    be read is empty, and that is not kept. Callers must not change the
    result."""
    try:
        st = os.stat(folder)
    except OSError:
        return {}
    # A folder replaced by another (a new inode) or changed without a new
    # mtime (a rename, a copy keeping times) has a different key.
    stamp = (st.st_ino, st.st_mtime_ns, st.st_ctime_ns)
    with _LISTINGS_LOCK:
        kept = _LISTINGS.get(folder)
        if kept is not None and kept[0] == stamp:
            _LISTINGS.move_to_end(folder)
            return kept[1]
    now = time.time_ns()
    listing = _subfolders_by_name(folder)
    if listing is None:
        return {}
    if now - st.st_mtime_ns >= _RACY_SECONDS * 1e9:
        with _LISTINGS_LOCK:
            _LISTINGS[folder] = (stamp, listing)
            _LISTINGS.move_to_end(folder)
            while len(_LISTINGS) > _LISTINGS_MAX:
                _LISTINGS.popitem(last=False)
    return listing


def library_dirs(base: Path, library: str) -> list[Path]:
    """The folders under *base* that may hold the library *library*, in
    search order: the name as one folder (``MY.PROCLIB``), then one folder
    per qualifier (``MY/PROCLIB``).

    When either folder exists as coded, those two are the answer and nothing
    is listed. Otherwise, on a case-sensitive file system, each name is
    matched in any case against its parent's listing (as coded when that
    folder exists, else upper-case first, then lower-case, then other
    spellings sorted): JCL names libraries in upper case and exported source
    trees are often lower case (``my.proclib``, ``my/proclib``, #530), and
    :meth:`~lucille.jcl.proc_loader.JCLLIBProcedureLoader.list_all_procedures`
    lists folders in any case too. With no match the names as coded are
    kept. Listings are shared by every lookup while the folder is unchanged
    (:func:`_kept_subfolders`), so a missing library (often the default
    ``SYS1.PROCLIB``) costs a few ``stat`` calls, not a listing per job.

    The PROC and INCLUDE loaders both look libraries up through this, so a
    layout that works for one works for the other. The library is named by
    the JCL, so a folder that would leave *base* is dropped
    (:func:`library_dir_within`) before anything is read.
    """
    exact = [base / library]
    if "." in library:
        exact.append(base / library.replace(".", "/"))
    exact = [d for d in exact if library_dir_within(d, base)]
    if not _CASE_SENSITIVE_NAMES or any(d.is_dir() for d in exact):
        return exact
    candidates = _named_path(base, [library])
    if "." in library:
        candidates += _named_path(base, library.split("."))
    return list(dict.fromkeys(candidates)) or exact


def _named_path(base: Path, parts: Sequence[str]) -> list[Path]:
    """The folders ``base/parts[0]/parts[1]/...`` with each part matched by
    :func:`_named`, in search order."""
    level = [base]
    for part in parts:
        level = [found for f in level for found in _named(f, part, base)]
    return level


def _named(folder: Path, name: str, base: Path) -> list[Path]:
    """The subfolders of *folder* named *name*: as coded when it exists,
    else in any case (upper-case, lower-case, then other spellings sorted)."""
    exact = folder / name
    if not library_dir_within(exact, base):
        return []
    if exact.is_dir():
        return [exact]
    listing = _kept_subfolders(folder)
    rank = {name.upper(): 0, name.lower(): 1}
    spellings = sorted(listing.get(name.lower(), []), key=lambda n: (rank.get(n, 2), n))
    return [folder / n for n in spellings]


def _read_file_with_fallback(path: Path | str, max_bytes: int | None = None) -> str:
    """
    Read a JCL, PROC or INCLUDE member under the shared source policy.

    :func:`lucille.core.source_io.read_source`: a byte-order mark, UTF-8,
    EBCDIC, cp1252, then latin-1 (cp1252 before latin-1, so a Windows-1252
    ``\\x85`` reads as an ellipsis, not NEL; the five bytes cp1252 leaves
    undefined fall through to latin-1). Line ends come back as LF.

    Args:
        path: Existing file path (caller must verify existence).
        max_bytes: When set, refuse a file larger than this many bytes with
            :class:`OSError` (``EFBIG``) before reading any of it.

    Returns:
        File content as a string.
    """
    return _read_member(path, max_bytes=max_bytes)


def _decode_with_fallback(data: bytes) -> str:
    """Decode *data* under the same policy as files, newlines normalised
    as text-mode ``open()`` does, so a binary file object reads exactly
    like the same file opened as text (issue #125)."""
    return _decode_member(data)


def _require_file(path: Path) -> str:
    """Raise ``FileNotFoundError`` if *path* does not exist, otherwise return its content."""
    if not path.exists():
        raise FileNotFoundError(f"JCL file not found: {path}")
    return _read_file_with_fallback(path)


#: UTF-8 byte-order mark some editors put at the start of a text file.
_BOM = "\ufeff"


def read_source(source: str | Path | Any) -> str:
    """
    Resolve a JCL source (string content, file path, or file-like object) into a
    string of JCL content.

    A ``str`` is always treated as JCL content. To read a file, pass a
    :class:`pathlib.Path` (or an open file object).

    Runtime-critical — used by the main parse path.

    Args:
        source: JCL content as a string, a :class:`pathlib.Path` naming a file,
                or any file-like object with a ``read()`` method.

    Returns:
        String of JCL content.

    Raises:
        FileNotFoundError: If *source* is a :class:`pathlib.Path` to a file that
            does not exist.
    """
    content = _read_source_raw(source)
    # A byte-order mark is not JCL; left in place it hides the first "//".
    if isinstance(content, str):
        content = content.removeprefix(_BOM)
    return content


def _read_source_raw(source: str | Path | Any) -> str:
    """:func:`read_source` without the byte-order-mark cleanup."""
    if isinstance(source, Path):
        return _require_file(source)
    if isinstance(source, str):
        # A string is always JCL content, never a file name: pass a
        # pathlib.Path to read a file. Guessing ("one line ending in .jcl",
        # "contains a slash", "names an existing file") let a one-line upload
        # such as "/etc/passwd" read an arbitrary server file and echo its
        # first line back in the parse error.
        return source
    # File-like object
    if not hasattr(source, "read"):
        raise TypeError(
            f"Invalid source type: {type(source)}. Expected str, Path, or file-like object."
        )
    content: str | bytes | bytearray = source.read()
    if isinstance(content, (bytes, bytearray)):
        # A binary file object (io.BytesIO, open(..., "rb")).
        content = _decode_with_fallback(bytes(content))
    if hasattr(source, "seek"):
        try:
            source.seek(0)
        except OSError:
            pass  # Non-seekable streams are fine; seek is best-effort only
    return content


class GlobPatternError(ValueError):
    """A ``--glob`` pattern :meth:`pathlib.Path.glob` cannot take: an empty
    one, or one with a root or drive (it picks files under a directory)."""


def glob_pattern_error(patterns: str | Sequence[str] | None) -> str | None:
    """Why one of *patterns* cannot be a :func:`glob_files` pattern, or
    ``None`` when all of them can."""
    pats = [patterns] if isinstance(patterns, str) else list(patterns or ())
    for pattern in pats:
        if not pattern.strip():
            return "--glob pattern is empty: " + repr(pattern)
        if PurePath(pattern).anchor:
            return (
                f"--glob pattern {pattern!r} is absolute; it picks files under "
                "the directory given as PATH, so make it relative to that"
            )
    return None


def glob_files(
    root: Path,
    patterns: str | Sequence[str] = "*",
    *,
    exclude: Sequence[str] = (),
    extensions: Sequence[str] | None = None,
) -> list[Path]:
    """The files under the directory *root* that one of the
    :meth:`pathlib.Path.glob` *patterns* matches (``"**/*.jcl"`` recurses; no
    pattern means ``"*"``), sorted.

    Hidden files and files in hidden directories are skipped, and so is a
    file whose path relative to *root*, or name, matches an *exclude*
    :func:`fnmatch.fnmatchcase` pattern. *extensions* (``[".jcl", ...]``,
    any case) keeps only files with one of those suffixes.

    Raises:
        GlobPatternError: a pattern is empty or absolute (see
            :func:`glob_pattern_error`).
    """
    pats = [patterns] if isinstance(patterns, str) else list(patterns) or ["*"]
    error = glob_pattern_error(pats)
    if error is not None:
        raise GlobPatternError(error)
    wanted = None if extensions is None else {e.lower() for e in extensions}
    found: set[Path] = set()
    for pattern in pats:
        for path in root.glob(pattern):
            rel = path.relative_to(root)
            if not path.is_file() or any(p.startswith(".") for p in rel.parts):
                continue
            if wanted is not None and path.suffix.lower() not in wanted:
                continue
            relative = rel.as_posix()
            if any(
                fnmatch.fnmatchcase(relative, e) or fnmatch.fnmatchcase(path.name, e)
                for e in exclude
            ):
                continue
            found.add(path)
    return sorted(found)


#: Where external PROC libraries and INCLUDE members live: one base
#: directory, or several searched in order (the first match wins).
ProcBasePath = str | os.PathLike[str] | Sequence[str | os.PathLike[str]] | None


def proc_base_paths(value: ProcBasePath) -> tuple[Path, ...]:
    """*value* as base directories in search order. ``None`` falls back to
    the ``JCL_PROCLIB_PATH`` environment variable; with neither (or an empty
    sequence) there is none, so no library is read."""
    if value is None:
        env_path = os.environ.get("JCL_PROCLIB_PATH")
        return (Path(env_path),) if env_path else ()
    if isinstance(value, (str, os.PathLike)):
        return (Path(value),)
    return tuple(Path(v) for v in value)
