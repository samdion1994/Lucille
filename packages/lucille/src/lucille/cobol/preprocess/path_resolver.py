"""
Path resolution and validation for copybook files.

This module handles locating copybook files in search directories,
normalizing paths for cross-platform compatibility, validating
paths to prevent security vulnerabilities like path traversal attacks,
and providing fuzzy matching suggestions for misspelled copybook names.
"""

import functools
import os
import re
import stat
import sys
from collections.abc import Collection, Sequence
from dataclasses import replace
from difflib import get_close_matches
from pathlib import Path

from lucille.core.paths import is_within_directory

from .._source_text.normalize import (
    CopybookNotFoundError,
    CopybookSizeExceededError,
    PathTraversalError,
)
from .._suffixes import (
    PROGRAM_HEAD_BYTES,
    head_names_program_id,
    head_starts_program,
)
from . import _fs_memo
from .models import CopybookSearchPath


def normalize_path(path: str) -> str:
    """
    Normalize file path to OS-native separator format.

    Converts forward slashes to backslashes on Windows,
    and ensures consistent path representation across platforms.

    Args:
        path: Input path with any separator style

    Returns:
        Normalized path with OS-native separators

    Example:
        >>> normalize_path("copybooks/employee.cpy")  # On Windows
        'copybooks\\employee.cpy'
    """
    # Convert to Path object and back to string for normalization
    return str(Path(path).as_posix() if sys.platform != "win32" else Path(path))


def validate_path_within_directory(file_path: str, base_directory: str) -> bool:
    """
    Validate that a resolved path remains within the base directory.

    Prevents path traversal attacks by rejecting paths containing ".."
    or those that resolve outside the configured search directories.

    Args:
        file_path: The file path to validate
        base_directory: The base directory that must contain the file

    Returns:
        True if path is valid and within base directory

    Raises:
        PathTraversalError: If path attempts to escape base directory

    Example:
        >>> validate_path_within_directory("../etc/passwd", "/home/user/copybooks")
        PathTraversalError: Path traversal attempt detected
    """
    # Check for obvious traversal patterns: a literal ".." *path segment*,
    # not merely the substring "..' anywhere in the path (a filename like
    # "weird..name.cpy" contains the substring but is not a traversal
    # attempt -- audit finding H6 in the CHANGELOG).
    normalized_for_segments = file_path.replace("\\", "/")
    if any(segment == ".." for segment in normalized_for_segments.split("/")):
        raise PathTraversalError(file_path)

    if is_within_directory(Path(file_path), Path(base_directory)):
        return True
    # Outside, or unresolvable: resolve again only to say which.
    try:
        resolved_file = Path(file_path).resolve()
        resolved_base = Path(base_directory).resolve()
    except Exception as e:
        raise PathTraversalError(file_path, f"Path validation failed: {str(e)}") from e
    raise PathTraversalError(
        file_path,
        f"Resolved path '{resolved_file}' is outside search directory '{resolved_base}'",
    )


def get_available_copybooks(search_config: CopybookSearchPath) -> list[str]:
    """
    Get list of all available copybook names in search directories.

    Args:
        search_config: Search configuration with directories and extensions

    Returns:
        List of copybook member names (without extensions)

    Example:
        >>> config = CopybookSearchPath(directories=["/copybooks"])
        >>> get_available_copybooks(config)
        ['EMPLOYEE', 'CUSTOMER', 'ADDRESS']
    """
    # Listed once per program for each copybook it misses (a suggestion and a
    # case-variant check): kept for the scan's length (``_fs_memo``).
    key = (
        "available",
        os.getcwd(),
        tuple(map(str, search_config.directories)),
        tuple(search_config.extensions),
    )
    return list(_fs_memo.memo(key, lambda: _available_copybooks(search_config)))


def _available_in_dir(
    search_dir: str, extensions: Sequence[str], available: set[str]
) -> None:
    """Collect available copybook names from one directory, ignoring OSError."""
    try:
        for ext in extensions:
            if ext:
                for path in Path(search_dir).glob(f"*{ext}"):
                    if path.is_file():
                        available.add(path.stem.upper())
            else:
                # "" means "the member name as-is, no extension appended" --
                # that is exactly what resolution tries for it (see
                # `resolve_copybook_path`), so list only the files that
                # resolution could actually hit through it: those with no
                # extension at all (a PDS member downloaded verbatim). It
                # used to add *every* file's stem, which made "ACCTMNT.cbl"
                # look like an available copybook named ACCTMNT even
                # though `COPY ACCTMNT` could never resolve to it via "".
                for path in Path(search_dir).iterdir():
                    if path.is_file() and not path.suffix:
                        available.add(path.name.upper())
    except OSError:
        return


def _available_copybooks(search_config: CopybookSearchPath) -> tuple[str, ...]:
    available: set[str] = set()

    for search_dir in search_config.directories:
        if not os.path.isdir(search_dir):
            continue
        _available_in_dir(search_dir, search_config.extensions, available)

    return tuple(sorted(available))


# Extensions considered for a did-you-mean suggestion: unambiguous copybook
# shapes only -- ".cpy"/".CPY", plus "" for extensionless members (the
# shape a PDS download has). Deliberately narrower than CopybookSearchPath's
# own `extensions` default (which also includes ".cbl"/".cob" so that a
# copybook stored under a program-source extension still *resolves*). That
# breadth is right for resolution but wrong for a typo suggestion: a
# missing "ACCTMAST" copybook sitting next to "ACCTMNT.cbl" (the program's
# own source file) must never suggest "ACCTMNT" back to the user. See
# design/mock/2026-09-15-copybook-discovery-defaults-design.md (mocky-mock).
_SUGGESTION_EXTENSIONS = (".cpy", ".CPY", "")


def suggest_similar_copybooks(
    member_name: str,
    search_config: CopybookSearchPath,
    max_suggestions: int = 3,
    cutoff: float = 0.6,
    suggestion_extensions: Sequence[str] | None = None,
) -> list[str]:
    """
    Find similarly-named copybooks for typo detection.

    Uses fuzzy string matching to suggest alternatives when a
    copybook is not found.

    Args:
        member_name: The copybook name that was not found
        search_config: Search configuration
        max_suggestions: Maximum number of suggestions to return
        cutoff: Minimum similarity ratio (0.0 to 1.0)
        suggestion_extensions: Extensions to consider when building the
            candidate pool (default: `_SUGGESTION_EXTENSIONS`, i.e.
            `.cpy`/`.CPY` only). Pass `search_config.extensions` explicitly
            to restore the old (broader, resolution-shaped) candidate
            pool. This parameter affects only which files are *offered*
            as a suggestion -- actual copybook resolution
            (`PathResolver.resolve`) is unaffected either way.

    Returns:
        List of similar copybook names

    Example:
        >>> suggest_similar_copybooks("EMPLOYE", config)
        ['EMPLOYEE']
    """
    extensions = (
        _SUGGESTION_EXTENSIONS
        if suggestion_extensions is None
        else suggestion_extensions
    )
    suggestion_config = replace(search_config, extensions=list(extensions))
    # Normalize to uppercase for comparison. The name that was just looked
    # up is never offered back: an upper-cased stem equal to it is a file
    # differing only in case, which `CopybookNotFoundError` says instead
    # (#580: "Copybook 'ORDREC' not found ... Did you mean: ORDREC?").
    member_upper = member_name.upper()
    available = [
        name
        for name in get_available_copybooks(suggestion_config)
        if name != member_upper
    ]

    return get_close_matches(member_upper, available, n=max_suggestions, cutoff=cutoff)


def _case_variant_exists(member_name: str, search_config: CopybookSearchPath) -> bool:
    """True when a copybook of *member_name* exists in a different case."""
    suggestion_config = replace(search_config, extensions=list(_SUGGESTION_EXTENSIONS))
    return member_name.upper() in get_available_copybooks(suggestion_config)


def _find_case_variant(
    member_name: str,
    search_config: CopybookSearchPath,
    library_qualifier: str | None,
    excluded: Collection[str] = (),
) -> str | None:
    """The file whose name differs from *member_name* + an extension only in
    letter case, or None.

    The last resort of a case-sensitive search (``case_fallback``): DBB and
    IBM's sample repositories keep member ``LGCMAREA`` as ``lgcmarea.cpy``,
    which Windows and macOS resolve and Linux did not, so the same checkout
    gave different answers by operating system. Directory order decides
    first (the SYSLIB concatenation), then extension order; two files in one
    directory that differ only in case are taken in sorted order, so the
    pick does not depend on ``os.scandir()``. A path literal
    (``COPY "sub/mem.cpy"``) names a file and is never folded. Folders
    named like the library come first (as in the exact search), and a
    program source or an *excluded* file is passed over, not the end of
    the search.
    """
    if not (search_config.case_sensitive and search_config.case_fallback):
        return None
    if _is_path_literal(member_name):
        return None
    wanted = [f"{member_name}{ext}".casefold() for ext in search_config.extensions]
    for configured_dir in _library_first(search_config.directories, library_qualifier):
        search_dir = os.path.abspath(configured_dir)
        candidate_dirs = [search_dir]
        if library_qualifier:
            candidate_dirs[:0] = _library_directories(
                search_dir, library_qualifier, case_sensitive=False
            )
        for actual_dir in candidate_dirs:
            files = _fs_memo.file_names(actual_dir)
            if files is None:
                continue
            by_fold: dict[str, str] = {}
            for entry_name in files:
                by_fold.setdefault(entry_name.casefold(), entry_name)
            for target in wanted:
                hit = by_fold.get(target)
                if hit is None:
                    continue
                file_path = os.path.join(actual_dir, hit)
                if _path_key(file_path) in excluded or is_program_source(file_path):
                    continue
                validate_path_within_directory(file_path, search_dir)
                file_size = os.path.getsize(file_path)
                if file_size > search_config.max_file_size:
                    raise CopybookSizeExceededError(
                        file_path, file_size, search_config.max_file_size
                    )
                return os.path.abspath(file_path)
    return None


def _on_disk_casing(file_path: str) -> str:
    """Return ``file_path`` with its basename replaced by the on-disk casing.

    On case-insensitive filesystems (Windows/macOS) ``os.path.isfile`` matches
    a file whose on-disk casing differs from the probed name (disk: MEM.CPY,
    probe: MEM.cpy). Reported paths must carry the on-disk name so they are
    stable across platforms.
    """
    directory, filename = os.path.split(file_path)
    fallback: str | None = None
    try:
        with os.scandir(directory or os.curdir) as entries:
            for entry in entries:
                if entry.name == filename:
                    return file_path
                if fallback is None and entry.name.casefold() == filename.casefold():
                    fallback = entry.name
    except OSError:
        return file_path
    if fallback is not None:
        return os.path.join(directory, fallback)
    return file_path


def _spelled_as_on_disk(path: str, base: str) -> bool:
    """True when every name of *path* below *base* is spelled as on disk.

    A case-sensitive search must not take ``FOO`` for ``foo`` or ``MYLIB/``
    for ``mylib/``; on Linux ``os.path.isfile`` already guarantees that, but
    Windows and macOS match any casing. Checked only for a hit, so it costs
    a directory listing per path component once per resolved member.
    """
    rel = os.path.relpath(path, base)
    current = base
    for part in rel.split(os.sep):
        if part in ("", os.curdir):
            continue
        if part == os.pardir:
            current = os.path.join(current, part)
            continue
        try:
            names = os.listdir(current)
        except OSError:
            return False
        if part not in names:
            return False
        current = os.path.join(current, part)
    return True


def _entry_is_file(entry: os.DirEntry[str]) -> bool:
    """True when *entry* is a regular file (or symlink to one), False on OSError
    such as a symlink loop (``ELOOP``) or permission error."""
    try:
        return entry.is_file()
    except OSError:
        return False


def _entry_is_dir(entry: os.DirEntry[str]) -> bool:
    """True when *entry* is a directory (or symlink to one), False on OSError
    such as a symlink loop (``ELOOP``) or permission error."""
    try:
        return entry.is_dir()
    except OSError:
        return False


def _library_directories(
    search_dir: str, library: str, case_sensitive: bool
) -> list[str]:
    """The subdirectories of *search_dir* that ``COPY member OF library``
    names, in the order to search them.

    Matched the way the member name itself is: when the search is
    case-sensitive, the uppercased name first (Enterprise COBOL folds the
    library-name as it does the text-name, so ``OF mylib`` finds ``MYLIB/``)
    and then the name as written -- both, so an unrelated ``MYLIB/`` never
    hides the member in ``mylib/``. Otherwise in any casing (``OF MYLIB``
    finds ``mylib/``), so a case-insensitive search does not find
    ``MEM.cpy`` but miss the library directory holding it.
    """
    exact = os.path.join(search_dir, library)
    if case_sensitive:
        folded = os.path.join(search_dir, library.upper())
        return [folded, exact] if folded != exact else [exact]
    # Listed rather than probed with isdir: on a case-insensitive filesystem
    # isdir("MYLIB") is true for mylib/, and the path must carry the name on
    # disk.
    try:
        with os.scandir(search_dir) as entries:
            matches = sorted(
                entry.name
                for entry in entries
                if entry.name.casefold() == library.casefold() and _entry_is_dir(entry)
            )
    except OSError:
        return [exact]
    if library in matches:
        return [exact]
    return [os.path.join(search_dir, matches[0]) if matches else exact]


def _is_path_literal(member_name: str) -> bool:
    """True when *member_name* holds a character no COBOL word can."""
    return any(ch in member_name for ch in "./\\")


def _member_probe_names(member_name: str, extensions: Sequence[str]) -> list[str]:
    """The filenames to probe for *member_name*, in order.

    Enterprise COBOL folds a COPY text-name to uppercase, so ``copy errorcd.``
    names member ``ERRORCD`` (issue #289). The name exactly as written comes
    first (``COPY "sub/mem.cpy"`` names a file), then each configured
    extension in order -- the extension order decides first, so ``COPY Foo``
    still prefers ``Foo.cpy`` to ``FOO.cbl`` -- and within an extension the
    uppercased name before the name as written, so ``ERRORCD.cpy`` wins over
    ``errorcd.cpy`` when a case-sensitive filesystem holds both. The bare
    uppercased name sits where the ``""`` extension does (last by default),
    so an extensionless ``FOO`` never shadows ``foo.cpy``.

    A name holding ``.``, ``/`` or ``\\`` cannot be a COBOL word, so it came
    from a literal (``COPY "sub/mem"``) naming a file path; it is used as
    written and not folded.
    """
    folded = member_name if _is_path_literal(member_name) else member_name.upper()
    slots = list(extensions) if "" in extensions else [*extensions, ""]
    names = [member_name]
    for ext in slots:
        for base in (folded, member_name):
            name = f"{base}{ext}"
            if name not in names:
                names.append(name)
    return names


def _path_key(path: str) -> str:
    """One spelling per file, to compare paths from different callers."""
    return os.path.normcase(os.path.realpath(path))


def _excluded_keys(exclude: Collection[str]) -> set[str]:
    return {_path_key(p) for p in exclude if p and not p.startswith("<")}


@functools.lru_cache(maxsize=4096)
def _program_head_cached(path: str, mtime_ns: int, size: int) -> bool:
    try:
        with open(path, "rb") as handle:
            head = handle.read(PROGRAM_HEAD_BYTES)
    except OSError:
        return False
    return head_starts_program(head)


def _is_program_source(path: str) -> bool:
    """Whether *path* holds a program: an ``IDENTIFICATION DIVISION`` header
    in its first lines (a copybook holds data or procedure text). Memoized
    on the file stamp, as ``is_program_source`` below: a search that keeps
    meeting the same ``.cbl`` candidate must not re-read its head."""
    try:
        st = os.stat(path)
    except OSError:
        return False
    return _program_head_cached(path, st.st_mtime_ns, st.st_size)


_PROGRAM_ID_RE = re.compile(r"\bPROGRAM-ID\b", re.IGNORECASE)


#: Any division header: a program whose IDENTIFICATION DIVISION and
#: PROGRAM-ID come from a COPY still names its own PROCEDURE DIVISION.
ANY_DIVISION_RE = re.compile(
    # a fixed-format comment (``*`` or ``/`` in column 7) or a ``*>`` comment
    # holds no header
    r"^(?![^\n]{6}[*/])[^*\n]{0,7}?[ \t]*"
    r"(?:IDENTIFICATION|ID|ENVIRONMENT|DATA|PROCEDURE)[ \t]+DIVISION\b",
    re.IGNORECASE | re.MULTILINE,
)


_DATA_ENTRY_RE = re.compile(
    r"^[^*\n]{0,7}\s*(?:0?[1-9]|[1-4][0-9]|66|77|88)\s+[A-Z0-9][A-Z0-9-]*[\s.]",
    re.IGNORECASE | re.MULTILINE,
)


#: A JOB or PROC statement. Its name is any word, not only a valid
#: one-to-eight character name: a templated member (``//@jobname@ JOB``)
#: is still JCL, and read as a COBOL program it cost the scan's analysis
#: commands time and memory for nothing (#197). A name holds no ``*`` and the
#: verb ends at a blank or the line's end: ``//0001* JOB`` is a COBOL comment
#: and ``//0001 PROC.`` a COBOL paragraph (sequence area ``//0001``).
_MEMBER_JOB = re.compile(r"^//[^\s*]+\s+JOB(?:\s|$)", re.M)
_MEMBER_PROC = re.compile(r"^//(?:[^\s*]+)?\s+PROC(?:\s|$)", re.M)
_MEMBER_PROGRAM_ID = re.compile(r"\bPROGRAM-ID\s*\.?\s*['\"]?[A-Z0-9]", re.I)
#: A COBOL comment line: ``*`` or ``/`` in column 7 (fixed format), or
#: a line opening with ``*>`` (free format).
_MEMBER_COMMENT = re.compile(r"^(?:[^\n]{6}[*/]|\s*\*>).*$", re.M)


def sniff_member(path: str) -> str | None:
    """``program``, ``copybook``, ``jcl`` or ``proc`` for a member saved
    without a suffix (a PDS download: ``COBOL/PAYCALC``), by its first 64
    KiB; None for anything else (a README, a Makefile)."""
    try:
        if not stat.S_ISREG(os.stat(path).st_mode):
            return None  # a FIFO or device would block the read
        with open(path, "rb") as handle:
            head = handle.read(65536)
    except OSError:
        return None
    if b"\0" in head[:1024]:
        return None  # binary
    text = head.decode("latin-1")
    if _MEMBER_JOB.search(text):
        return "jcl"
    if _MEMBER_PROC.search(text) and text.lstrip().startswith("//"):
        return "proc"
    code = _MEMBER_COMMENT.sub("", text)  # `* PROGRAM-ID. OLD` names none
    if _MEMBER_PROGRAM_ID.search(code):
        return "program"
    if _DATA_ENTRY_RE.search(code):  # fixed or free format
        return "copybook"
    return None


def may_be_program(path: str) -> bool:
    """Whether a member found by a directory walk may be a program: it has
    a division header or a ``PROGRAM-ID`` in its first 4 MiB (or is longer,
    so one may come later). A member with neither, holding data entries, is
    a copybook saved under a program suffix (exports often give every member
    ``.cbl``): parsing it as a program only fails. A program whose header
    comes from a COPY keeps its own PROCEDURE DIVISION, so it stays."""
    try:
        with open(path, encoding="latin-1") as handle:
            head = handle.read(_WHOLE_MEMBER)
    except OSError:
        return True  # the parse says what is wrong
    if len(head) >= _WHOLE_MEMBER or not head.strip():
        return True
    if ANY_DIVISION_RE.search(head) or _PROGRAM_ID_RE.search(head):
        return True
    # no program header: a copybook when it holds data entries (01 X ...)
    # or only paragraphs (a PROCEDURE DIVISION copybook); anything else is
    # left to the parse, which reports what it is. Paragraphs after a COPY
    # may be a program whose division headers that COPY brings in: the
    # expansion decides.
    if _DATA_ENTRY_RE.search(head):
        return False
    return not _PARAGRAPH_RE.search(head) or _COPY_RE.search(head) is not None


#: A member is read whole up to this size: a 22 KB record layout saved as
#: ``.cbl`` has no PROGRAM-ID past 64 KB either.
_WHOLE_MEMBER = 4 * 1024 * 1024
_COPY_RE = re.compile(
    r"^(?![^\n]{6}[*/])[^*\n]*?(?<![\w-])COPY\s+\S", re.IGNORECASE | re.MULTILINE
)
_PARAGRAPH_RE = re.compile(
    r"^(?:[\d ]{6} )?\s{0,3}[A-Z0-9][A-Z0-9-]*\.\s*$", re.IGNORECASE | re.MULTILINE
)


_PROGRAM_ID_RE = re.compile(r"(?<![\w-])PROGRAM-ID(?![\w-])", re.IGNORECASE)
_PROGRAM_SUFFIXES = (".cbl", ".cob", ".cobol")


@functools.lru_cache(maxsize=4096)
def _program_source_cached(path: str, mtime_ns: int) -> bool:
    try:
        with open(path, "rb") as handle:
            head = handle.read(65536)
    except OSError:
        return False
    return head_names_program_id(head)


def is_program_source(path: str) -> bool:
    """True when *path*, a ``.cbl`` / ``.cob`` file, is a program (it has a
    PROGRAM-ID), not a copybook stored under a program suffix. ``COPY X``
    with no copybook X used to inline the program ``X.cbl`` whole."""
    if not path.lower().endswith(_PROGRAM_SUFFIXES):
        return False
    try:
        mtime = os.stat(path).st_mtime_ns
    except OSError:
        return False
    return _program_source_cached(path, mtime)


def shadows_namesakes(member_name: str, path: str) -> bool:
    """Whether ``COPY member_name`` (no library, in the program itself) is
    certain to take *path* when the search meets *path*'s folder before any
    other folder holding a namesake: a farther namesake is then never read.

    True only for a file the directory index takes as soon as it meets it
    (:meth:`PathResolver.resolve`, Tier 2, with the default extensions): one
    named as a probe spells the member, neither a ``.cbl`` / ``.cob`` file
    nor one that opens as a program, both of which the search may pass over.
    False when ``LUCILLE_COPYBOOK_ORDER=nearest`` reorders the folders.
    ``lu scan`` leaves the farther namesakes out of a program's context.
    """
    if os.environ.get("LUCILLE_COPYBOOK_ORDER", "") == "nearest":
        return False
    if not member_name or _is_path_literal(member_name):
        return False
    if path.lower().endswith(_PROGRAM_SUFFIXES):
        return False
    probes = _member_probe_names(member_name, CopybookSearchPath().extensions)
    name = os.path.normcase(os.path.basename(path))
    if name not in {os.path.normcase(p) for p in probes}:
        return False
    return os.path.isfile(path) and not _is_program_source(path)


def _library_first(dirs: Sequence[str], library: str | None) -> list[str]:
    """*dirs* with the folders named like *library* first (``COPY X OF
    LIBB`` takes ``LIBB/X.cpy`` over ``LIBA/X.cpy``)."""
    if not library:
        return list(dirs)
    wanted = library.strip("'\"").upper()
    named = [d for d in dirs if os.path.basename(os.path.normpath(d)).upper() == wanted]
    return named + [d for d in dirs if d not in named]


def _extend_case_insensitive_names(
    member_name: str, extensions: Sequence[str], possible_names: list[str]
) -> None:
    """Append case-variant filenames to *possible_names* for case-insensitive search."""
    case_variants = [
        member_name.upper(),
        member_name.lower(),
        member_name.capitalize(),
    ]
    for variant in case_variants:
        if variant not in possible_names:
            possible_names.append(variant)
        for ext in extensions:
            if ext:
                name_with_ext = f"{variant}{ext}"
                if name_with_ext not in possible_names:
                    possible_names.append(name_with_ext)


def _probe_copybook_dir(
    actual_search_dir: str,
    search_dir: str,
    possible_names: Sequence[str],
    excluded: set[str],
    search_config: CopybookSearchPath,
) -> str | None:
    """Probe *possible_names* inside *actual_search_dir*, returning the first match."""
    for filename in possible_names:
        file_path = normalize_path(os.path.join(actual_search_dir, filename))

        # Check if file exists (spelled exactly so, when the search
        # is case-sensitive, even on a case-insensitive filesystem)
        if not (
            _fs_memo.isfile(file_path)
            and _path_key(file_path) not in excluded
            and not is_program_source(file_path)
            and (
                not search_config.case_sensitive
                or _spelled_as_on_disk(file_path, search_dir)
            )
        ):
            continue

        # Validate path is within search directory
        validate_path_within_directory(file_path, search_dir)

        # Check file size
        file_size = os.path.getsize(file_path)
        if file_size > search_config.max_file_size:
            raise CopybookSizeExceededError(
                file_path, file_size, search_config.max_file_size
            )

        return _on_disk_casing(os.path.abspath(file_path))
    return None


def find_copybook_file(
    member_name: str,
    search_config: CopybookSearchPath,
    library_qualifier: str | None = None,
    exclude: Collection[str] = (),
    *,
    diagnose: bool = True,
) -> str:
    """
    Locate a copybook file in the configured search paths.

    Searches for the member name with various extensions (.cpy, .CPY, .cbl, etc.)
    in the configured search directories. If library_qualifier is provided,
    searches in subdirectories matching the library name.

    Args:
        member_name: Name of the copybook member to find
        search_config: Search configuration with directories and extensions
        library_qualifier: Optional library name for subdirectory search
        exclude: Files never taken as the member (see
            :meth:`PathResolver.resolve`); the search goes on past them
        diagnose: False for a probe whose miss the caller handles: the
            error then carries no fuzzy suggestions (their cost grows with
            the size of the copybook folders)

    Returns:
        Absolute path to the found copybook file

    Raises:
        CopybookNotFoundError: If copybook cannot be found in any search path
        PathTraversalError: If path validation fails
        CopybookSizeExceededError: If file exceeds size limit

    Example:
        >>> config = CopybookSearchPath(directories=["/copybooks"])
        >>> find_copybook_file("EMPLOYEE", config)
        '/copybooks/EMPLOYEE.cpy'
    """
    search_dirs = search_config.directories
    extensions = search_config.extensions
    excluded = _excluded_keys(exclude)

    possible_names = _member_probe_names(member_name, extensions)

    # If not case-sensitive, also try case variations
    if not search_config.case_sensitive:
        _extend_case_insensitive_names(member_name, extensions, possible_names)

    # Search in each directory (a folder named like the library first)
    for configured_dir in _library_first(search_dirs, library_qualifier):
        # Joined and validated in absolute form: a *configured* directory
        # may legitimately be spelled with ".." (`--copybook-path
        # ../copybooks`, or a lucille.toml entry resolved against the config
        # file's own directory), and the traversal check below must judge
        # only what the COPY statement contributed -- the member and library
        # names -- not the search directory the user chose.
        search_dir = os.path.abspath(configured_dir)
        # A library qualifier (COPY member OF library) maps to a
        # subdirectory named after the library, but falls back to the plain
        # search directory when no such subdirectory layout exists — on a
        # filesystem the qualifier often has no directory equivalent.
        candidate_dirs = [search_dir]
        if library_qualifier:
            candidate_dirs[:0] = _library_directories(
                search_dir, library_qualifier, search_config.case_sensitive
            )

        for actual_search_dir in candidate_dirs:
            hit = _probe_copybook_dir(
                actual_search_dir, search_dir, possible_names, excluded, search_config
            )
            if hit is not None:
                return hit

    folded_hit = _find_case_variant(
        member_name, search_config, library_qualifier, excluded
    )
    if folded_hit is not None:
        return folded_hit

    raise _not_found(member_name, search_config, diagnose=diagnose)


def _not_found(
    member_name: str, search_config: CopybookSearchPath, *, diagnose: bool
) -> CopybookNotFoundError:
    """The miss error, with fuzzy suggestions only when *diagnose*."""
    if not diagnose:
        return CopybookNotFoundError(member_name, search_config.directories)
    suggestions = suggest_similar_copybooks(member_name, search_config)
    return CopybookNotFoundError(
        member_name,
        search_config.directories,
        suggestions,
        case_variant_exists=_case_variant_exists(member_name, search_config),
    )


#: Where lucille's own stand-in copybooks live (cobol's and mock's): ranked
#: after every real copybook folder in nearest-first order.
_BUNDLED_COPYBOOK_ROOT = os.path.normcase(
    os.path.join(
        os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), ""
    )
)


def _is_bundled(path: str) -> bool:
    """Whether *path* (a file or folder) is inside the installed lucille
    package, where its stand-in copybooks live."""
    full = os.path.normcase(os.path.join(os.path.abspath(path), ""))
    return full.startswith(_BUNDLED_COPYBOOK_ROOT)


def _dir_parts(directory: str) -> tuple[str, ...]:
    return tuple(
        p for p in os.path.normcase(directory).replace("\\", "/").split("/") if p
    )


class PathResolver:
    """
    Wrapper class for path resolution functionality.

    Provides a unified interface for resolving copybook file paths
    with integrated validation, size checking, and fuzzy matching.

    Uses a directory index cache to avoid repeated filesystem traversals.
    The index is built once on first resolution and maps normalized names
    to their absolute paths, reducing 3000+ program × 50+ copybook
    scenarios from O(dirs × extensions × stat) to O(1) dict lookup.

    Attributes:
        search_config: Configuration for copybook search paths and extensions
    """

    def __init__(self, search_config: CopybookSearchPath):
        """
        Initialize path resolver with search configuration.

        Args:
            search_config: Search path configuration
        """
        self.search_config = search_config
        # Resolution cache: member_name -> absolute path (avoids re-scanning)
        self._resolution_cache: dict[str, str] = {}
        # Directory index: normalized_name -> absolute_path (built lazily)
        self._dir_index: dict[str, list[str]] | None = None
        # Canonical (realpath) spelling of each path seen, and the indexed
        # results already found inside a search directory. realpath is costly
        # on Windows, and each resolve used to canonicalize the excluded
        # program, the candidate and its search directory again. Kept for the
        # resolver's lifetime, like the caches above.
        self._real_paths: dict[str, str] = {}
        #: (number of directories, first rank of each absolute directory)
        self._directory_ranks: tuple[int, dict[str, int]] | None = None
        self._contained: set[str] = set()
        self._nearest = os.environ.get("LUCILLE_COPYBOOK_ORDER", "") == "nearest"

    def _build_directory_index(self) -> dict[str, list[str]]:
        """Build an index of all copybook files across search directories.

        Returns a dict mapping each file's full filename (uppercased when
        the search is case-insensitive) to its absolute path. This turns
        per-lookup filesystem traversal into a one-time scan + O(1) dict
        lookups.

        Only the *full* filename is a key. The index used to carry a
        bare-stem key as well (``MEM`` for ``MEM.bak``), which let
        ``COPY MEM`` resolve to a file of ANY extension -- ``MEM.bak``,
        ``MEM.txt``, the program's own ``MEM.cbl`` -- picked by whichever
        one ``os.scandir()`` happened to list first, instead of walking
        ``CopybookSearchPath.extensions`` in order the way Tier 3 does.
        The member name plus each configured extension is looked up
        explicitly in :meth:`resolve` instead.

        Every program's expansion makes a resolver over the same folders: the
        index is built once for the scan's length (``_fs_memo``) and shared,
        read only.
        """
        key = (
            "index",
            os.getcwd(),
            tuple(map(str, self.search_config.directories)),
            self.search_config.case_sensitive,
        )
        return _fs_memo.memo(key, self._index_directories)

    def _index_directories(self) -> dict[str, list[str]]:
        index: dict[str, list[str]] = {}
        for search_dir in self.search_config.directories:
            if not os.path.isdir(search_dir):
                continue
            try:
                entries = os.scandir(search_dir)
            except OSError:
                continue
            with entries:
                for entry in entries:
                    if not _entry_is_file(entry):
                        continue
                    abs_path = os.path.abspath(entry.path)
                    # Every directory's file, in configured-directory order:
                    # when the first one is excluded, the next directory's
                    # same-named file is the hit, as in Tier 3's
                    # ``find_copybook_file`` (#86).
                    key = (
                        entry.name
                        if self.search_config.case_sensitive
                        else entry.name.upper()
                    )
                    paths = index.setdefault(key, [])
                    if abs_path not in paths:
                        paths.append(abs_path)
        return index

    def _directory_rank(self, path: str) -> int:
        """Position of *path*'s directory in the configured search order
        (``len(directories)`` when it is in none of them)."""
        directories = self.search_config.directories
        ranks = self._directory_ranks
        if ranks is None or ranks[0] != len(directories):
            table: dict[str, int] = {}
            for rank, search_dir in enumerate(directories):
                table.setdefault(os.path.abspath(search_dir), rank)
            ranks = self._directory_ranks = (len(directories), table)
        return ranks[1].get(os.path.dirname(path), len(directories))

    def _nearness(self, hit: str, exclude: Collection[str]) -> tuple[int, int]:
        """How far *hit*'s directory is from the program being expanded
        (the first file of *exclude*, the expansion stack), smaller is
        nearer, when ``LUCILLE_COPYBOOK_ORDER=nearest``; ``(0, 0)`` (no
        effect: configured order) otherwise. The scan sets it, because it
        passes every copybook folder it found, in no meaningful order, and
        a program's member is the one nearest it, as its ``includes`` row
        says, not the first folder's namesake."""
        if not self._nearest or not isinstance(exclude, Sequence) or not exclude:
            return (0, 0)
        origin = exclude[0]
        if not isinstance(origin, str) or origin.startswith("<"):
            return (0, 0)
        if _is_bundled(hit):
            # A stand-in shipped inside lucille (DFHAID, CMQV, ...) is a
            # fallback: behind every real member, however near the install
            # (a `.venv` inside the checkout) sits to the program.
            return (1, 0)
        origin_parts = _dir_parts(os.path.dirname(os.path.abspath(origin)))
        hit_parts = _dir_parts(os.path.dirname(hit))
        depth = 0
        for a, b in zip(origin_parts, hit_parts, strict=False):
            if a != b:
                break
            depth += 1
        return (-depth, len(hit_parts) - depth)

    def _real_path(self, path: str) -> str:
        real = self._real_paths.get(path)
        if real is None:
            real = self._real_paths[path] = os.path.realpath(path)
        return real

    def _key(self, path: str) -> str:
        """:func:`_path_key`, canonicalizing each path once."""
        return os.path.normcase(self._real_path(path))

    def _excluded(self, exclude: Collection[str]) -> set[str]:
        return {self._key(p) for p in exclude if p and not p.startswith("<")}

    def _validate_indexed_result(self, result: str) -> None:
        """Containment check for a Tier-2 (directory-index) resolution.

        The directory index is built via ``os.scandir()`` + ``entry.is_file()``,
        which follows symlinks: a symlink inside a search directory that
        points outside it would otherwise be served with no containment
        check at all -- only the Tier-3 full-filesystem-search path
        (:func:`find_copybook_file`) called ``validate_path_within_directory``.
        See audit finding H6 in the CHANGELOG.

        The index is flattened across every configured search directory, so
        containment is checked against the whole set: the resolved path must
        land within *some* configured directory, not necessarily the one it
        happened to be enumerated from.
        """
        if result in self._contained:
            return
        if not any(segment == ".." for segment in result.replace("\\", "/").split("/")):
            try:
                real = Path(self._real_path(result))
                if any(
                    real.is_relative_to(self._real_path(search_dir))
                    for search_dir in self.search_config.directories
                ):
                    self._contained.add(result)
                    return
            except (OSError, RuntimeError, ValueError):
                pass
        # Outside every directory (or unresolvable): the full check raises
        # with the reason.
        last_error: PathTraversalError | None = None
        for search_dir in self.search_config.directories:
            try:
                validate_path_within_directory(result, search_dir)
                return
            except PathTraversalError as exc:
                last_error = exc
        raise last_error or PathTraversalError(
            result, "not within any configured search directory"
        )

    def resolve(
        self,
        member_name: str,
        library_qualifier: str | None = None,
        exclude: Collection[str] = (),
    ) -> str:
        """
        Resolve a copybook member name to an absolute file path.

        Uses a multi-tier caching strategy:
        1. Exact resolution cache (member already resolved before)
        2. Directory index (O(1) lookup by normalized name)
        3. Fallback to full filesystem search

        Args:
            member_name: Copybook member name
            library_qualifier: Optional library name
            exclude: Files that are never the member: the files being
                expanded (the program and the copybooks that led here).
                The file being compiled is not a member of the COPY
                library, so ``COPY INQACC`` inside ``INQACC.cbl`` goes on to
                ``INQACC.cpy`` in a later directory instead of copying the
                program into itself (CORPUS-C7). A COPY that can only reach
                a file already being expanded still finds it, and the
                expander reports the circular reference.

        Returns:
            Absolute path to copybook file

        Raises:
            CopybookNotFoundError: If copybook not found (with suggestions)
            PathTraversalError: If path validation fails
            CopybookSizeExceededError: If file exceeds size limit
        """
        # Tier 1: Resolution cache (exact match from prior call)
        cache_key = f"{member_name}::{library_qualifier or ''}"
        if self._nearest and isinstance(exclude, Sequence) and exclude:
            cache_key += "::" + os.path.dirname(os.path.abspath(str(exclude[0])))
        excluded = self._excluded(exclude)
        cached = self._resolution_cache.get(cache_key)
        if cached is not None and self._key(cached) not in excluded:
            return cached
        if excluded:
            try:
                return self._prefer_member_file(
                    member_name,
                    library_qualifier,
                    exclude,
                    self._resolve_uncached(member_name, library_qualifier, exclude),
                )
            except CopybookNotFoundError:
                if cached is not None:
                    return cached  # only an excluded file: a real circular COPY
                pass
        result = self._prefer_member_file(
            member_name,
            library_qualifier,
            (),
            self._resolve_uncached(member_name, library_qualifier),
        )
        self._resolution_cache[cache_key] = result
        return result

    def _prefer_member_file(
        self,
        member_name: str,
        library_qualifier: str | None,
        exclude: Collection[str],
        found: str,
    ) -> str:
        """*found*, or a later match when *found* is a whole program.

        ``.cbl`` and ``.cob`` are copybook extensions too, so with a
        program directory on the search path ``COPY INQACCCU`` in
        ``BNK1CCA.cbl`` found the program ``INQACCCU.cbl`` before the
        copybook ``INQACCCU.cpy`` in the copybook directory, and pasted the
        whole program into WORKING-STORAGE (CORPUS-C7). A file that opens
        with a division header is taken only when nothing else matches.
        """
        skipped = list(exclude)
        candidate = found
        for _ in range(4):  # a few program files at most, then give up
            if not _is_program_source(candidate):
                return candidate
            skipped.append(candidate)
            try:
                candidate = self._resolve_uncached(
                    member_name, library_qualifier, skipped
                )
            except CopybookNotFoundError:
                break
        return found

    def _resolve_uncached(
        self,
        member_name: str,
        library_qualifier: str | None,
        exclude: Collection[str] = (),
    ) -> str:
        excluded = self._excluded(exclude)

        # Tier 2: Directory index lookup (no library qualifier, fast path)
        if library_qualifier is None:
            if self._dir_index is None:
                self._dir_index = self._build_directory_index()

            # Candidates in Tier-3 probe order (`_member_probe_names`). The
            # winner is the first *directory* that holds any candidate
            # (directory order is the SYSLIB concatenation order), and within
            # that directory the first candidate in probe order.
            candidates: list[str] = []
            for name in _member_probe_names(member_name, self.search_config.extensions):
                key = name if self.search_config.case_sensitive else name.upper()
                if key not in candidates:
                    candidates.append(key)
            best: tuple[int, int, int, int, str] | None = None
            for order, key in enumerate(candidates):
                for hit in self._dir_index.get(key, ()):
                    if self._key(hit) in excluded or is_program_source(hit):
                        continue
                    ranked = (
                        *self._nearness(hit, exclude),
                        self._directory_rank(hit),
                        order,
                        hit,
                    )
                    if best is None or ranked < best:
                        best = ranked
            if best is not None and _is_bundled(best[-1]):
                # A stand-in hit by exact name: a real member that only a
                # case variant matches (`cmqmdv.cpy` on a case-sensitive
                # disk) still wins over it.
                return self._search_filesystem(member_name, library_qualifier, exclude)
            if best is not None:
                result = best[-1]
                self._validate_indexed_result(result)
                file_size = os.path.getsize(result)
                if file_size > self.search_config.max_file_size:
                    raise CopybookSizeExceededError(
                        result, file_size, self.search_config.max_file_size
                    )
                return result

        # Tier 3: Full filesystem search (handles library qualifiers and edge
        # cases), in the nearest-first order too when that is asked for
        return self._search_filesystem(member_name, library_qualifier, exclude)

    def _search_filesystem(
        self,
        member_name: str,
        library_qualifier: str | None,
        exclude: Collection[str],
    ) -> str:
        """Tier 3 over the real folders first, case variants included, and
        lucille's bundled stand-ins only when no real folder has the member."""
        config = self._ordered_config(exclude)
        real = [d for d in config.directories if not _is_bundled(d)]
        if real and len(real) != len(config.directories):
            try:
                return find_copybook_file(
                    member_name,
                    replace(config, directories=real),
                    library_qualifier,
                    exclude,
                    diagnose=False,
                )
            except CopybookNotFoundError:
                pass
        return find_copybook_file(member_name, config, library_qualifier, exclude)

    def _ordered_config(self, exclude: Collection[str]) -> CopybookSearchPath:
        """The search configuration with its directories nearest the program
        first (``LUCILLE_COPYBOOK_ORDER=nearest``, stable for ties), so the
        case-variant and ``COPY X OF LIB`` searches pick the same namesake
        as the index; the configured order otherwise."""
        config = self.search_config
        origin = exclude[0] if isinstance(exclude, Sequence) and exclude else None
        if not self._nearest or not isinstance(origin, str) or origin[:1] == "<":
            return config
        ordered = sorted(
            config.directories,
            key=lambda d: self._nearness(
                os.path.join(os.path.abspath(d), "_"), exclude
            ),
        )
        return replace(config, directories=ordered)

    def normalize(self, path: str) -> str:
        """
        Normalize a file path to OS-native format.

        Args:
            path: Input path

        Returns:
            Normalized path
        """
        return normalize_path(path)

    def validate(self, file_path: str, base_directory: str) -> bool:
        """
        Validate that a file path is within a base directory.

        Args:
            file_path: Path to validate
            base_directory: Base directory

        Returns:
            True if valid

        Raises:
            PathTraversalError: If validation fails
        """
        return validate_path_within_directory(file_path, base_directory)


__all__ = [
    "normalize_path",
    "validate_path_within_directory",
    "find_copybook_file",
    "get_available_copybooks",
    "suggest_similar_copybooks",
    "PathResolver",
]
