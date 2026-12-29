"""
INCLUDE member loader for JCL parsing.

Provides an abstract interface and a filesystem-based implementation for
loading JCL library members referenced by ``// INCLUDE MEMBER=name``
statements.

The resolution order mirrors how JCLLIB is searched for PROCs:
  1. Members found in explicitly listed JCLLIB libraries take precedence.
  2. If not found there, the default base path is searched using the same
     ``<base_path>/<LIBNAME>/<MEMBER>.jcl`` convention used by
     :class:`~lucille.jcl.proc_loader.JCLLIBProcedureLoader`.

Usage::

    from lucille.jcl.include_loader import JCLLIBMemberLoader

    loader = JCLLIBMemberLoader(base_path="/opt/jcllib")
    content = loader.load_member("COMMON", ["SYS1.JCLLIB"])
    # Returns the raw JCL text of the member, or None if not found.
"""

from __future__ import annotations

import errno
import logging
from abc import ABC, abstractmethod
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import NamedTuple

from .errors import JCLStructureError
from .utils import (
    MAX_LIBRARY_MEMBER_BYTES,
    ProcBasePath,
    _read_file_with_fallback,
    is_within_directory,
    library_dirs,
    library_member_paths,
    proc_base_paths,
    split_source_lines,
)

logger = logging.getLogger(__name__)


class IncludeMemberLoader(ABC):
    """
    Abstract base class for loading JCL INCLUDE members.

    Implement this interface to supply member content from any backing
    store (filesystem, database, in-memory dict for tests, etc.).
    """

    @abstractmethod
    def load_member(
        self,
        member_name: str,
        libraries: list[str] | None = None,
    ) -> str | None:
        """
        Return the raw JCL text of *member_name*, or ``None`` if not found.

        Args:
            member_name: Name of the INCLUDE member (e.g. ``"COMMON"``).
            libraries: Ordered list of library names / paths to search.
                       Entries are tried in order; the first match wins.

        Returns:
            Member content as a string, or ``None`` if the member cannot
            be located in any of the specified libraries.
        """


class DictMemberLoader(IncludeMemberLoader):
    """
    In-memory member loader backed by a plain dictionary.

    Primarily intended for unit tests where real files are not available.

    Example::

        loader = DictMemberLoader({
            "COMMON": "//COMMSTEP EXEC PGM=IEFBR14\\n",
            "SYSIN":  "//SYSIN DD *\\nSELECT * FROM T\\n",
        })
    """

    def __init__(self, members: dict[str, str]) -> None:
        self._members: dict[str, str] = {k.upper(): v for k, v in members.items()}

    def load_member(
        self,
        member_name: str,
        libraries: list[str] | None = None,
    ) -> str | None:
        return self._members.get(member_name.upper())


class JCLLIBMemberLoader(IncludeMemberLoader):
    """
    Filesystem-based INCLUDE member loader.

    Searches for members in directories that follow the same naming
    convention used by :class:`~lucille.jcl.proc_loader.JCLLIBProcedureLoader`:

    ::

        <base_path>/<LIBRARY_NAME>/<MEMBER_NAME>[.jcl|.prc|.proc]

    where ``<LIBRARY_NAME>`` is the JCLLIB dataset name as one folder
    (``SYS1.JCLLIB``) or, failing that, one folder per qualifier
    (``SYS1/JCLLIB``), each also in any case (``sys1.jcllib``), as for PROCs
    (:func:`~lucille.jcl.utils.library_dirs`),
    and the member file is looked up the way the PROC loader looks up a PROC
    (:func:`~lucille.jcl.utils.library_member_paths`).

    The base path defaults to the ``JCL_PROCLIB_PATH`` environment variable.
    With neither, no member is ever read: the process's working directory is
    not searched implicitly, since the member and library names come from the
    JCL being parsed.

    With several base paths each library is looked up under every base in
    order before the next library, then each base's own directory.

    Args:
        base_path: Root directory to search for library subdirectories, or
            several searched in order.
        contained: Bases (among *base_path*) whose members must resolve
            inside the base itself, not only inside their library folder:
            a checkout searched because it was analysed, not because the
            operator chose it, so a library link committed to it cannot
            reach a file outside it.
    """

    def __init__(
        self, base_path: ProcBasePath = None, contained: Sequence[Path] = ()
    ) -> None:
        self._bases: tuple[Path, ...] = proc_base_paths(base_path)
        self._contained: tuple[Path, ...] = tuple(Path(b) for b in contained)
        #: The files :meth:`load_member` returned, resolved: which file
        #: an INCLUDE read, when several share its member name.
        self.loaded: set[Path] = set()

    def load_member(
        self,
        member_name: str,
        libraries: list[str] | None = None,
    ) -> str | None:
        """Search libraries in order and return the first matching member."""
        candidates = self._candidate_paths(member_name, libraries)
        for directory, path in candidates:
            # The member name comes from the JCL: the file (after symlinks)
            # must stay inside the directory it was looked up in.
            if not is_within_directory(path, directory) or self._escapes(
                directory, path
            ):
                continue
            try:
                resolved = path.resolve()
                if resolved.is_file():
                    text = _read_file_with_fallback(
                        resolved, max_bytes=MAX_LIBRARY_MEMBER_BYTES
                    )
                    self.loaded.add(resolved)
                    return text
            except OSError as exc:
                if exc.errno == errno.EFBIG:
                    logger.warning("INCLUDE member %r not read: %s", member_name, exc)
                continue
        return None

    def _escapes(self, directory: Path, path: Path) -> bool:
        """True when *directory* lies in a contained base and *path* (after
        symlinks) does not."""
        return any(
            directory.is_relative_to(base) and not is_within_directory(path, base)
            for base in self._contained
        )

    def _candidate_paths(
        self,
        member_name: str,
        libraries: list[str] | None,
    ) -> list[tuple[Path, Path]]:
        """Build an ordered list of (directory, filesystem path) to try.

        Each library's folders come from :func:`~lucille.jcl.utils.library_dirs`
        (``MY.PROCLIB/``, then ``MY/PROCLIB/``), as for
        :class:`~lucille.jcl.proc_loader.JCLLIBProcedureLoader`. A folder is
        kept only when it lies lexically inside its base: JCLLIB ORDER comes
        from the JCL, so an absolute or ``..`` library (or one with a ``..``
        segment, see :func:`~lucille.core.paths.library_dir_within`) is
        refused, while one the operator symlinked into the base is searched.
        """
        paths: list[tuple[Path, Path]] = []
        for lib in libraries or []:
            for base in self._bases:
                for directory in library_dirs(base, lib):
                    paths += [
                        (directory, path)
                        for path in library_member_paths(directory, member_name)
                    ]

        # Fallback: flat search directly under each base path
        for base in self._bases:
            paths += [(base, path) for path in library_member_paths(base, member_name)]

        return paths


class LineOrigin(NamedTuple):
    """Where one line of INCLUDE-expanded JCL came from.

    Attributes:
        member: The INCLUDE member the line was read from -- the innermost
            one for a nested INCLUDE -- or ``None`` for a line of the main
            source.
        line: 1-based line number in the main source: the line itself for a
            main-source line, else the line of the (outermost) ``// INCLUDE``
            statement in the main source that brought it in.
        member_line: 1-based line number within *member* (``None`` for a
            main-source line).
    """

    member: str | None
    line: int
    member_line: int | None = None


#: One line of expanded text (line end included) and where it came from.
_Entry = tuple[str, LineOrigin]


#: z/OS nests INCLUDE groups up to 15 levels (JCL Reference, INCLUDE statement).
MAX_INCLUDE_DEPTH = 15


def resolve_includes(
    content: str,
    loader: IncludeMemberLoader,
    libraries: list[str] | None = None,
    max_depth: int = MAX_INCLUDE_DEPTH,
    _depth: int = 0,
    _collected: list[str] | None = None,
    max_lines: int = 1_000_000,
    _active: frozenset[str] = frozenset(),
    _budget: list[int] | None = None,
    _symbols: dict[str, str] | None = None,
    _locked_symbols: Mapping[str, str] | None = None,
) -> str:
    """
    Expand ``// INCLUDE MEMBER=name`` statements by inlining member content.

    Processes the JCL text line by line.  Each INCLUDE statement is replaced
    by the content of the referenced member (loaded via *loader*).  If the
    member itself contains INCLUDE statements they are expanded recursively,
    up to *max_depth* levels deep.

    Unresolvable members (loader returns ``None``) are left as-is so that
    the caller can decide how to handle them (e.g. log a warning).

    :func:`resolve_includes_with_origins` does the same and also returns
    where each line of the result came from.

    Args:
        content: Raw JCL text to process.
        loader: Member loader used to fetch included content.
        libraries: JCLLIB library names passed to the loader.
        max_depth: Maximum recursion depth for nested INCLUDEs.
            Expansion stops when ``_depth >= max_depth``.
        _depth: Current recursion depth (internal — do not pass).
        _collected: If provided, member names that were successfully
            expanded are appended to this list (internal — callers may
            pass an empty list to collect all resolved member names).
        max_lines: Maximum number of member lines inlined in total. Fan-out
            (a member including another several times, at every level)
            grows exponentially with depth, so depth alone is no bound.
        _active: Members being expanded above this level (internal). An
            INCLUDE of one of them is recursive and is left intact.
        _budget: Remaining line budget shared across levels (internal).
        _symbols: SET symbols seen so far, shared across levels (internal).
            ``// INCLUDE MEMBER=&M`` after ``// SET M=MEMA`` includes MEMA.
        _locked_symbols: Higher-precedence symbols (PROC defaults and EXEC
            overrides) shared across levels (internal). They take precedence
            over ``_symbols`` and cannot be overwritten by ``// SET``.

    Returns:
        JCL text with all resolvable INCLUDE statements expanded.

    Raises:
        JCLStructureError: If expansion would inline more than *max_lines*.
    """
    expander = _IncludeExpander(
        loader,
        libraries,
        max_depth,
        max_lines,
        _collected,
        [max_lines] if _budget is None else _budget,
        {} if _symbols is None else _symbols,
        locked_symbols=_locked_symbols,
    )
    return "".join(text for text, _ in expander.expand(content, _depth, _active))


def resolve_includes_with_origins(
    content: str,
    loader: IncludeMemberLoader,
    libraries: list[str] | None = None,
    max_depth: int = MAX_INCLUDE_DEPTH,
    max_lines: int = 1_000_000,
    collected: list[str] | None = None,
    recursive: set[str] | None = None,
    too_deep: set[str] | None = None,
) -> tuple[str, list[LineOrigin]]:
    """Expand INCLUDEs like :func:`resolve_includes`; also map lines to origins.

    Returns:
        ``(text, origins)``: the expanded text, and one :class:`LineOrigin`
        per line of it (``origins[n - 1]`` is where line *n* came from), so
        a line number in the expanded text can be reported against the main
        source -- and the member -- it was read from.  *collected*, when
        given, receives the name of every member expanded, and *recursive*
        the name of every member an INCLUDE was left intact for because it
        includes itself (directly or through other members), and
        *too_deep* the name of every member left unexpanded because its
        INCLUDE is nested deeper than *max_depth*.

    Raises:
        JCLStructureError: If expansion would inline more than *max_lines*.
    """
    expander = _IncludeExpander(
        loader, libraries, max_depth, max_lines, collected, [max_lines], {}
    )
    if recursive is not None:
        expander.recursive = recursive
    if too_deep is not None:
        expander.too_deep = too_deep
    entries = expander.expand(content, 0, frozenset())
    return "".join(text for text, _ in entries), [origin for _, origin in entries]


class _IncludeExpander:
    """The state shared by every level of one INCLUDE expansion."""

    def __init__(
        self,
        loader: IncludeMemberLoader,
        libraries: list[str] | None,
        max_depth: int,
        max_lines: int,
        collected: list[str] | None,
        budget: list[int],
        symbols: dict[str, str],
        locked_symbols: Mapping[str, str] | None = None,
    ) -> None:
        self.loader = loader
        self.libraries = libraries
        self.max_depth = max_depth
        self.max_lines = max_lines
        self.collected = collected
        self.budget = budget
        self.symbols = symbols
        self.locked_symbols: dict[str, str] = (
            {k.upper(): v for k, v in locked_symbols.items()} if locked_symbols else {}
        )
        #: Members an INCLUDE was left intact for because it is recursive.
        self.recursive: set[str] = set()
        #: Members an INCLUDE was left intact for because it is nested
        #: deeper than max_depth.
        self.too_deep: set[str] = set()
        #: Cached excluded-record indices per member text to avoid repeated
        #: source pre-scans when the same member is included multiple times.
        self._excluded_cache: dict[str, set[int]] = {}

    def _excluded_indices(self, content: str) -> set[int]:
        cached = self._excluded_cache.get(content)
        if cached is None:
            cached = _excluded_record_indices(content)
            self._excluded_cache[content] = cached
        return cached

    def expand(self, content: str, depth: int, active: frozenset[str]) -> list[_Entry]:
        """Expand the INCLUDEs of *content*; one entry per resulting line.

        Line origins are relative to *content*: its own lines map to
        themselves, a member's lines to the INCLUDE line that brought them.
        """
        lines = split_source_lines(content, keepends=True)
        upper = content.upper()
        if "INCLUDE" not in upper and "SET" not in upper:
            return [(line, LineOrigin(None, i + 1)) for i, line in enumerate(lines)]
        data_indices = self._excluded_indices(content)
        if depth >= self.max_depth:
            self._record_too_deep_includes(lines, data_indices)
            return [(line, LineOrigin(None, i + 1)) for i, line in enumerate(lines)]

        result: list[_Entry] = []
        index = 0
        saved_symbols: dict[str, str] | None = None
        while index < len(lines):
            expanded: tuple[list[_Entry], int] | None = None
            if index not in data_indices:
                saved_symbols = self._track_proc_scope(lines[index], saved_symbols)
                expanded = self._expand_statement(lines, index, depth, active)
            if expanded is None:
                result.append((lines[index], LineOrigin(None, index + 1)))
                index += 1
            else:
                entries, next_index = expanded
                result.extend(entries)
                index = next_index
        if saved_symbols is not None:
            self.symbols = saved_symbols
        return result

    def _record_too_deep_includes(
        self, lines: list[str], data_indices: set[int]
    ) -> None:
        """Record SET symbols and resolve any INCLUDE member names at max_depth."""
        saved_symbols: dict[str, str] | None = None
        for index, line in enumerate(lines):
            if index in data_indices:
                continue
            saved_symbols = self._track_proc_scope(line, saved_symbols)
            statement_line = line.rstrip("\r\n")
            _record_set_symbols(
                statement_line,
                self.symbols,
                lines,
                index + 1,
                locked_symbols=self.locked_symbols,
            )
            member = _extract_include_member(statement_line, lines, index + 1)
            if member is not None:
                self.too_deep.add(
                    _substitute_member_symbols(
                        member, self.symbols, self.locked_symbols
                    )
                    if "&" in member
                    else member
                )
        if saved_symbols is not None:
            self.symbols = saved_symbols

    def _track_proc_scope(
        self, line: str, saved_symbols: dict[str, str] | None
    ) -> dict[str, str] | None:
        """Keep SETs coded inside an in-stream PROC...PEND local to that PROC."""
        from ._statement_parser import statement_operation

        op = statement_operation(line.rstrip("\r\n"))
        if op == "PROC" and saved_symbols is None:
            saved_symbols = self.symbols
            self.symbols = dict(self.symbols)
        elif op == "PEND" and saved_symbols is not None:
            self.symbols = saved_symbols
            saved_symbols = None
        return saved_symbols

    def _expand_statement(
        self, lines: list[str], index: int, depth: int, active: frozenset[str]
    ) -> tuple[list[_Entry], int] | None:
        """The expansion and next line index of ``lines[index]`` if it is a resolvable INCLUDE."""
        line_number = index + 1
        # Preserve leading whitespace: only strip the line terminator so that
        # in-stream data lines (which may contain '//' after leading spaces)
        # are never mistaken for JCL statements.
        statement_line = lines[index].rstrip("\r\n")
        _record_set_symbols(
            statement_line,
            self.symbols,
            lines,
            index + 1,
            locked_symbols=self.locked_symbols,
        )
        extracted = _extract_include_with_span(statement_line, lines, index + 1)
        if extracted is None:
            return None
        member, next_index = extracted
        if "&" in member:
            member = _substitute_member_symbols(
                member, self.symbols, self.locked_symbols
            )
        if member in active:
            logger.warning(
                "INCLUDE member %r is recursive; leaving statement intact", member
            )
            self.recursive.add(member)
            return None
        expanded = self._expand_member(member, depth, active)
        if expanded is None:
            # Member not found — leave the INCLUDE line intact
            logger.debug(
                "INCLUDE member %r not found; leaving statement intact", member
            )
            return None
        return (
            [
                (text, _member_origin(origin, member, line_number))
                for text, origin in expanded
            ],
            next_index,
        )

    def _expand_member(
        self, member: str, depth: int, active: frozenset[str]
    ) -> list[_Entry] | None:
        """Load *member* and return its recursively expanded lines.

        Returns ``None`` if the loader cannot find the member. Charges the
        member's lines against the shared budget (see :func:`resolve_includes`).
        The last line always ends with a newline.

        Raises:
            JCLStructureError: If the expansion exceeds *max_lines*.
        """
        member_content = self.loader.load_member(member, self.libraries)
        if member_content is None:
            return None
        self.budget[0] -= member_content.count("\n") + 1
        if self.budget[0] < 0:
            raise JCLStructureError(
                f"INCLUDE expansion exceeds {self.max_lines:,} lines "
                f"(at member {member})"
            )
        if self.collected is not None:
            self.collected.append(member)
        logger.debug("resolved INCLUDE member %r (depth %d)", member, depth)
        entries = self.expand(member_content, depth + 1, active | {member})
        # Ensure the inlined content ends with a newline
        if not entries:
            return [("\n", LineOrigin(None, 1))]
        text, origin = entries[-1]
        if not text.endswith("\n"):
            entries[-1] = (text + "\n", origin)
        return entries


def _excluded_record_indices(content: str) -> set[int]:
    """Return 0-based indices of non-JCL payload records in *content*.

    Records of in-stream data (``DD *`` / ``DD DATA,DLM=``), CNTL blocks, and
    JES3 data are not JCL: a ``// INCLUDE`` or ``// SET`` among them is data
    and must stay as-is. They are located with the same scan the parser uses.
    """
    from ._source_scanner import merge_source_lines

    scanned = merge_source_lines(content)
    return (
        scanned.inline_data_indices
        | scanned.control_data_indices
        | scanned.jes3_data_indices
    )


def _member_origin(origin: LineOrigin, member: str, include_line: int) -> LineOrigin:
    """Re-base *origin*, relative to *member*, on the INCLUDE line that read it."""
    if origin.member is None:
        return LineOrigin(member, include_line, origin.line)
    return LineOrigin(origin.member, include_line, origin.member_line)


def _record_set_symbols(
    line: str,
    symbols: dict[str, str],
    lines: Sequence[str] = (),
    follow: int = 0,
    locked_symbols: Mapping[str, str] | None = None,
) -> None:
    """Record the assignments of a ``// SET`` statement *line* into *symbols*.

    Values are resolved against the symbols already recorded (with any
    *locked_symbols* taking precedence and remaining protected from
    redefinition), mirroring the parser's left-to-right SET evaluation. Lines
    that are not a SET statement are ignored. A SET whose operand field ends
    in a comma is continued on the following ``//`` records: *lines* from
    index *follow* on (the record after *line*) are read for its remaining
    assignments (#180).
    """
    if not line.startswith("//") or line.startswith("//*"):
        return
    tokens = line[2:].split(None, 2)
    if not tokens:
        return
    # The operation is the first token (no label) or the second (labelled).
    if tokens[0].upper() != "SET" and (
        line[2:3].isspace() or len(tokens) < 2 or tokens[1].upper() != "SET"
    ):
        return

    from ._model_factories import _resolve_set_value
    from ._statement_parser import parse_statement, split_comment_field
    from .utils import is_positional_key, jcl_value_text, normalize_jcl_line

    next_raw = lines[follow].rstrip("\r\n") if follow < len(lines) else None
    statement, _ = split_comment_field(normalize_jcl_line(line, next_raw))
    statement, _ = _continue_operands_with_span(
        statement, lines, follow, raw_first=line
    )
    stmt = parse_statement(statement)
    if stmt is None or stmt.type != "SET":
        return
    locked = (
        {k.upper(): v for k, v in locked_symbols.items()} if locked_symbols else None
    )
    lookup = {**symbols, **locked} if locked else symbols
    for key, value in stmt.parameters.items():
        if value is True or is_positional_key(key):
            continue
        upper_key = key.upper()
        resolved = _resolve_set_value(jcl_value_text(value), lookup)
        symbols[upper_key] = resolved
        if locked and upper_key not in locked:
            lookup[upper_key] = resolved


def _append_continuation_line(
    statement: str,
    previous: str,
    raw_cont: str,
    next_cont: str | None,
    quoted: bool,
) -> str:
    """Join one continuation record *raw_cont* onto *statement*."""
    from ._statement_parser import split_comment_field
    from .utils import normalize_jcl_line, reaches_column_71

    norm_cont = normalize_jcl_line(raw_cont, next_cont)
    if quoted:
        if reaches_column_71(previous):
            statement += " " * (71 - len(previous[:71].rstrip()))
        text = norm_cont[15:] if not norm_cont[2:15].strip() else norm_cont[2:].lstrip()
        return statement + text.rstrip()
    operands, _ = split_comment_field("//  " + norm_cont[2:].lstrip())
    return statement + operands[2:].strip()


def _continue_operands_with_span(
    statement: str,
    lines: Sequence[str],
    follow: int,
    raw_first: str | None = None,
) -> tuple[str, int]:
    """Append continuation records of *statement* and return ``(text, next_index)``.

    A statement whose operand field ends in a comma continues on the next
    ``//`` record that has a blank in column 3; its operand field (up to the
    first blank) is appended. ``//*`` comment records in between are skipped.
    A quoted string left open runs through column 71 of its record and
    resumes in column 16 of the next one, the way the parser merges it
    (META-J5).
    """
    from ._statement_parser import split_comment_field

    statement = statement.rstrip()
    previous = (
        raw_first
        if raw_first is not None
        else (lines[follow - 1].rstrip("\r\n") if 0 < follow <= len(lines) else "")
    )
    end_index = follow
    quoted_join = False
    while follow < len(lines):
        quoted = statement.count("'") % 2 == 1
        if not (quoted or statement.endswith(",")):
            break
        raw_cont = lines[follow].rstrip("\r\n")
        follow += 1
        if raw_cont.startswith("//*") and not quoted:
            continue
        if not raw_cont.startswith("// ") or not raw_cont[2:].strip():
            break
        next_cont = lines[follow].rstrip("\r\n") if follow < len(lines) else None
        statement = _append_continuation_line(
            statement, previous, raw_cont, next_cont, quoted
        )
        quoted_join = quoted_join or quoted
        previous = raw_cont
        end_index = follow
    if quoted_join:
        statement, _ = split_comment_field(statement)
    return statement, end_index


def _continue_operands(statement: str, lines: Sequence[str], follow: int) -> str:
    """Append the operands of the continuation records of *statement*."""
    joined, _ = _continue_operands_with_span(statement, lines, follow)
    return joined


def _substitute_member_symbols(
    member: str,
    symbols: dict[str, str],
    locked_symbols: Mapping[str, str] | None = None,
) -> str:
    """Resolve ``&SYMBOL`` references in an INCLUDE member name.

    Symbols with no recorded value are left as written. Higher-precedence
    *locked_symbols* (such as PROC defaults and EXEC overrides) take
    precedence over SET *symbols*.
    """
    from .explosion import SymbolScope, substitute_symbols

    overrides = (
        {k.upper(): v for k, v in locked_symbols.items()} if locked_symbols else {}
    )
    return substitute_symbols(
        member,
        SymbolScope(set_symbols=symbols, exec_overrides=overrides),
        allow_undefined=True,
    ).upper()


def _parse_member_operand(params_part: str) -> str | None:
    """Extract the ``MEMBER=`` value from an INCLUDE statement's operands."""
    upper_params = params_part.upper()
    member_idx = upper_params.find("MEMBER=")
    if member_idx == -1:
        return None
    name_part = params_part[member_idx + 7 :].strip().removeprefix("(")
    name: list[str] = []
    for ch in name_part:
        if ch in " \t,)":
            break
        name.append(ch)
    member = "".join(name)
    if len(member) >= 2 and member[0] == "'" and member[-1] == "'":
        member = member[1:-1]
    return member.upper() if member else None


def _extract_include_with_span(
    line: str, lines: Sequence[str] = (), follow: int = 0
) -> tuple[str, int] | None:
    """Return ``(member, next_index)`` for a single-line or continued INCLUDE."""
    from ._statement_parser import _extract_operation_operands, split_comment_field
    from .utils import normalize_jcl_line

    next_raw = lines[follow].rstrip("\r\n") if follow < len(lines) else None
    norm_line = normalize_jcl_line(line, next_raw)
    params_part = _extract_operation_operands(norm_line, "INCLUDE")
    if params_part is None:
        return None
    statement, _ = split_comment_field("// INCLUDE " + params_part)
    joined, end_index = _continue_operands_with_span(
        statement, lines, follow, raw_first=line
    )
    joined_params = _extract_operation_operands(joined, "INCLUDE")
    if joined_params is None:
        return None
    member = _parse_member_operand(joined_params)
    if member is None:
        return None
    return member, end_index


def _extract_include_member(
    line: str, lines: Sequence[str] = (), follow: int = 0
) -> str | None:
    """
    Return the member name from a JCL INCLUDE statement, or ``None``.

    Recognises all syntactic forms accepted by the JCL parser
    (case-insensitive)::

        //          INCLUDE MEMBER=MYMEMBER    — no label, leading spaces
        //INCLUDE   MEMBER=MYMEMBER            — no label, no space after //
        //LABEL     INCLUDE MEMBER=MYMEMBER    — explicit label
        //LABEL     INCLUDE MEMBER=(MYMEMBER)  — parenthesised member name
        //LABEL     INCLUDE ,                  — continued onto next record

    Detection is token-based: the INCLUDE keyword is identified as the
    operation field rather than by substring search, so lines where
    "INCLUDE" appears only in a dataset name, step name (``//INCLUDE EXEC``),
    or comment are not matched.

    Args:
        line: A single JCL source line (stripped or unstripped).
        lines: Optional full list of source lines for resolving continuations.
        follow: Index in *lines* of the record immediately following *line*.

    Returns:
        Upper-cased member name, or ``None`` if not an INCLUDE statement.
    """
    extracted = _extract_include_with_span(line, lines, follow)
    return extracted[0] if extracted is not None else None
