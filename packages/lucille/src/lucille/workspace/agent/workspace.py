"""The directory an MCP server answers about, and its parsed programs.

Three jobs, each the reason a tool can stay a thin question over an analyzer:

* **The guard.** Every path a client names is resolved (symlinks included)
  and refused unless it lies under the workspace root or one of the
  ``lucille.toml`` copybook directories. A model passing ``../../etc/passwd``
  gets an error, not a file. Since ``lucille.toml`` may come from the analysed
  tree itself, a copybook directory outside the root opens only copybook
  members (:data:`COPYBOOK_MEMBER_SUFFIXES`, no dot-named file or
  subdirectory), and a directory that could only be a trick -- ``/``, the
  home directory, an ancestor of either or of the root, a hidden directory,
  a system directory (:data:`REFUSED_SYSTEM_DIRS`) -- is refused outright:
  neither searched nor readable, and named
  (:attr:`Workspace.refused_copybook_dirs`).
* **The config.** ``lucille.toml`` (or ``lucille.toml``) is read from the root
  itself -- never from a directory above it, as the CLI's walk-up would --
  so copybook paths, source format and ``>>DEFINE`` symbols are the ones
  every other tool in the family already uses. No tool takes a copybook
  path argument: one config, one answer. A found file is re-read when it
  changes (or appears, or goes away), and the cache is dropped with it.
* **The cache.** A program is parsed once and kept, keyed by its path and
  program unit, and re-parsed only when it -- or a copybook it expanded --
  changes on disk. The cross-program indexes (:mod:`.codebase_index`) are
  kept the same way: built over every program under the root on first use,
  and rebuilt once any file one of them read changes, or a program file is
  added or removed.

Parsing always recovers (``COLLECT_ALL``), as the CLI does, so a program with
one bad statement still answers; the recovery is a caveat, not a failure. A
COPY whose member cannot be found is left as written and named in a caveat,
while every other member is still expanded.
"""

from __future__ import annotations

import contextlib
import logging
import os
import re
import stat as stat_module
import sys
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

from lucille.cobol import CopybookSearchPath
from lucille.cobol.api import (
    CONFIG_FILE_NAMES,
    ConfigError,
    ProjectConfig,
    code_area,
    facts_stamp,
    is_fixed_comment_line,
    load_project_config,
)
from lucille.cobol.ast import CobolProgram
from lucille.core.config import find_config
from lucille.core.lines import split_source_lines

from .envelope import Caveat, Response, ToolError

if TYPE_CHECKING:
    from lucille.cobol import ProgramFlowReport
    from lucille.cobol.api import ProgramContext, XrefReport

logger = logging.getLogger(__name__)

#: Programs kept parsed at once. A 20,000-line program's AST is tens of MB,
#: so the bound is on entries, and small.
DEFAULT_CACHE_SIZE = 32

#: What counts as a COBOL program under the root when ``lucille.toml`` names no
#: ``extensions``: the ``codebase-graph`` subcommand's own default.
DEFAULT_PROGRAM_EXTENSIONS: tuple[str, ...] = (".cbl", ".cob", ".cobol")

Stamp = tuple[int, int] | None

#: Suffixes (lower-cased) a file in a copybook directory outside the root
#: must have to be readable: the ones COPY resolution itself tries
#: (``CopybookSearchPath.extensions``), so every member the parse could have
#: expanded can be cited, and nothing else. ``""`` is among them, because
#: mainframe members are often downloaded without a suffix.
COPYBOOK_MEMBER_SUFFIXES: frozenset[str] = frozenset(
    e.lower() for e in CopybookSearchPath().extensions
)

#: Directories never accepted as copybook directories (nor anything under
#: them): system configuration and process state, where extensionless files
#: such as ``/etc/shadow`` or ``/proc/self/environ`` are secrets.
REFUSED_SYSTEM_DIRS: tuple[str, ...] = (
    "/etc",
    "/proc",
    "/sys",
    "/dev",
    "/boot",
    "/run",
    "/var/run",
)


def _refused_system_dir(directory: Path) -> str | None:
    """The refused system directory *directory* sits under, or None.

    Checks both the literal path and its resolved target so symlinked system
    directories (such as ``/etc`` -> ``/private/etc`` on macOS) cannot bypass
    the guard.
    """
    for system in REFUSED_SYSTEM_DIRS:
        sys_path = Path(system)
        if _under(directory, sys_path):
            return system
        try:
            resolved = sys_path.resolve()
        except (OSError, RuntimeError):
            continue
        if resolved != sys_path and _under(directory, resolved):
            return system
    return None


@contextlib.contextmanager
def stdout_to_stderr() -> Iterator[None]:
    """Route stray ``print()`` output to stderr while a tool runs.

    Over stdio, stdout *is* the protocol channel: one diagnostic line printed
    there by a library call corrupts the stream the client is reading.
    """
    with contextlib.redirect_stdout(sys.stderr):
        yield


#: A directory modified less than this long ago may change again within the
#: same mtime tick (coarse file systems tick every 2 s): its listing is not
#: kept.
_SETTLED_NS = 3_000_000_000


_PROGRAM_ID = re.compile(rb"\bPROGRAM-ID\b", re.IGNORECASE)
#: A JOB or PROC statement (any name: ``//@jobname@ JOB`` too; not a COBOL
#: record with ``//0001`` in its sequence area: ``//0001* JOB`` a comment,
#: ``//0001 PROC.`` a paragraph).
_JCL_STATEMENT = re.compile(rb"^//(?:[^\s*]+)?\s+(?:JOB|PROC)(?:\s|$)", re.M)


def _has_program_id(path: Path) -> bool:
    """True when the first 64 KiB of *path* name a PROGRAM-ID and hold no
    JOB or PROC statement: a JCL member that compiles a program carries
    its PROGRAM-ID in in-stream data, and is no COBOL program (#197)."""
    try:
        with path.open("rb") as handle:
            head = handle.read(65536)
    except OSError:
        return False
    return _PROGRAM_ID.search(head) is not None and not _JCL_STATEMENT.search(head)


_MEMBER_JOB = re.compile(rb"^//[^\s*]+\s+JOB(?:\s|$)", re.M)


def _is_member_job(path: Path) -> bool:
    """Whether a member saved without a suffix is a JCL job (``//NAME JOB``
    in its first 4 KiB)."""
    try:
        if not stat_module.S_ISREG(path.stat().st_mode):
            return False  # a FIFO or device would block the read
        with path.open("rb") as handle:
            return _MEMBER_JOB.search(handle.read(4096)) is not None
    except OSError:
        return False


def _stat_stamp(path: str) -> Stamp:
    """``(mtime_ns, size)`` of *path*, None when missing: what a file sniffed
    for a PROGRAM-ID is checked with (reading no more than the sniff does,
    however large the file)."""
    try:
        info = os.stat(path)
    except OSError:
        return None
    return (info.st_mtime_ns, info.st_size)


def _stamp(path: str) -> Stamp:
    """A file's ``(content digest, size)`` (the stamp the COBOL facts cache
    keeps, so a part kept here is valid there), a directory's listing stamp
    (a digest of the names in it, hidden ones included, and how many), None
    for a missing path. A directory is stamped by its names, not its mtime:
    a file replaced under its own name (an editor's or ``sed -i``'s atomic
    save) moves the mtime of its folder, and every program whose parse
    stamped that folder as a copybook folder would be read again."""
    try:
        info = os.stat(path)
    except OSError:
        return None
    if stat_module.S_ISDIR(info.st_mode):
        return facts_stamp(path, hidden=True)
    if not stat_module.S_ISREG(info.st_mode):
        return (info.st_mtime_ns, info.st_size)
    return facts_stamp(path)


def _under(path: Path, base: Path) -> bool:
    return path == base or base in path.parents


def _home() -> Path | None:
    try:
        return Path.home().resolve()
    except (OSError, RuntimeError, KeyError):
        return None


def _hidden_part(path: Path, base: Path) -> bool:
    """Whether any component of *path* below *base* is dot-named."""
    return any(part.startswith(".") for part in path.relative_to(base).parts)


def _root_config_file(root: Path) -> Path | None:
    """``lucille.toml`` (or a ``pyproject.toml`` with ``[tool.lucille]``) in
    *root* itself, or None.

    Unlike the CLI's :func:`~lucille.cobol.config.project.find_config_file`,
    this never looks above the root: a server pinned to a root answers
    from that root's config, not from one some parent directory holds.
    """
    for name in CONFIG_FILE_NAMES:
        candidate = root / name
        if candidate.is_file():
            return candidate
    found = find_config(root)
    if found is not None and found.parent == root.resolve():
        return found
    return None


def _defined_symbols(defines: tuple[str, ...]) -> dict[str, str] | None:
    """``lucille.toml``'s ``define`` entries (``SYMBOL=VALUE``) as a dict, read
    as the CLI's ``--define`` reads them: ``SYMBOL`` alone is ``TRUE``, and
    ``SYMBOL=`` is the empty value, not ``TRUE``."""
    if not defines:
        return None
    symbols: dict[str, str] = {}
    for entry in defines:
        key, equals, value = entry.partition("=")
        symbols[key.strip()] = value.strip() if equals else "TRUE"
    return symbols


def _unwrap_source_map(
    source_map: dict[int, tuple[str, int]] | None,
    filename: str,
    head_lines: int,
    fragment_lines: int,
) -> dict[int, tuple[str, int]]:
    """A wrapped copybook's lines back to the file's own.

    The skeleton's head moves every line of *filename* down by *head_lines*;
    the head and the tail after the fragment's *fragment_lines* are not in
    the file at all, so they map to nothing.  Lines from expanded members
    keep their own origins.
    """
    if source_map is None:
        source_map = {
            line: (filename, line) for line in range(1, head_lines + fragment_lines + 1)
        }
    unwrapped: dict[int, tuple[str, int]] = {}
    for line, (file, file_line) in source_map.items():
        if file != filename:
            unwrapped[line] = (file, file_line)
        elif head_lines < file_line <= head_lines + fragment_lines:
            unwrapped[line] = (file, file_line - head_lines)
    return unwrapped


#: "line N" in a lexer or parser message: a line of the expanded text.
_MESSAGE_LINE_RE = re.compile(r"\bline (\d+)\b")

#: A data entry's level number and name, at the start of a line.
_DECLARED_NAME_RE = re.compile(
    r"^\s*(0?[1-9]|[1-4][0-9]|66|77|88)\s+([A-Za-z0-9][A-Za-z0-9-]*)"
)


def _cite_expanded_lines(
    text: str,
    source_map: dict[int, tuple[str, int]] | None,
    display: Callable[[str], str],
) -> str:
    """*text* with each "line N" of the expanded text cited as the file and
    line on disk: a member's error otherwise names a line past the end of
    the program that COPYs it."""
    if not source_map:
        return text

    def cite(match: re.Match[str]) -> str:
        origin = source_map.get(int(match.group(1)))
        if origin is None:
            return match.group(0)
        return f"{display(origin[0])}:{origin[1]}"

    return _MESSAGE_LINE_RE.sub(cite, text)


def _describe_error(
    error: Any,
    source_map: dict[int, tuple[str, int]] | None,
    display: Callable[[str], str],
) -> str:
    """A parse error cited on disk (see :func:`_cite_expanded_lines`)."""
    line = getattr(error, "line_number", None)
    message = getattr(error, "message", None)
    if source_map and isinstance(line, int) and message is not None:
        origin = source_map.get(line)
        if origin is not None:
            return f"{display(origin[0])}:{origin[1]}: {message}"
    return _cite_expanded_lines(str(error), source_map, display)


def _bundled_members(source_map: dict[int, tuple[str, int]] | None) -> list[str]:
    """The COPY members `source_map` expanded from a bundled stand-in."""
    if not source_map:
        return []
    from lucille.cobol.api import SYSTEM_COPYBOOK_DIR

    folder = os.path.normcase(str(SYSTEM_COPYBOOK_DIR.resolve())) + os.sep
    members = {origin[0] for origin in source_map.values()}
    return sorted(
        member
        for member in members
        if os.path.normcase(os.path.abspath(member)).startswith(folder)
    )


def _member_diagnostics(
    result: Any, source_map: dict[int, tuple[str, int]] | None, program: str
) -> dict[str, list[int]]:
    """The lines of each COPY member that a parse error or warning points
    into, by member file: the members the parse read badly. A member read
    in the wrong source format (comment lines taken for code) leaves no
    error of its own on the program, only these, while its declarations
    are gone."""
    if not source_map:
        return {}
    lines: list[int] = []
    for error in result.errors or []:
        line = getattr(error, "line_number", None)
        if isinstance(line, int):
            lines.append(line)
        else:
            lines.extend(int(n) for n in _MESSAGE_LINE_RE.findall(str(error)))
    for warning in result.warnings or []:
        text = str(warning)
        if "not expanded" in text:
            continue
        lines.extend(int(n) for n in _MESSAGE_LINE_RE.findall(text))
    found: dict[str, list[int]] = {}
    for line in lines:
        origin = source_map.get(line)
        if origin is not None and origin[0] != program:
            found.setdefault(origin[0], []).append(origin[1])
    return found


#: A PICTURE clause, which makes an entry elementary.
_PICTURE_RE = re.compile(r"\bPIC(?:TURE)?\b", re.IGNORECASE)


def names_declared_in(text: str, *, pictured: bool = False) -> set[str]:
    """Upper-cased data names a member's text declares, read line by line
    in both source formats: what the member meant to declare, whatever the
    parse made of it. *pictured*: only entries with a PICTURE on the same
    line, the fields a record layout must place."""
    names: set[str] = set()
    for line in split_source_lines(text):
        candidates = [line]
        if len(line) > 6:
            if is_fixed_comment_line(line):
                continue
            candidates.append(code_area(line))
        for candidate in candidates:
            match = _DECLARED_NAME_RE.match(candidate)
            if pictured and not _PICTURE_RE.search(candidate):
                continue
            if match and match.group(2).upper() != "FILLER":
                names.add(match.group(2).upper().rstrip("."))
    return names


@dataclass
class ParsedProgram:
    """One parsed source file, with what it takes to cite it on disk."""

    path: Path
    display_path: str
    result: Any  # ParseResult
    #: Expanded-text line -> (file, line on disk). None when nothing was
    #: expanded: every line is then this file's own.
    source_map: dict[int, tuple[str, int]] | None
    column_offset: Callable[[str, int], int | None]
    caveats: list[Caveat]
    #: Stamp (``_stamp``) of every file this parse read, and of every copybook
    #: directory (its listing), for invalidation.
    stamps: dict[str, Stamp]
    _display: Callable[[str], str] = field(repr=False, default=str)
    #: Analyzer reports already computed for this parse, by (analyzer, unit).
    _reports: dict[tuple[str, int], Any] = field(repr=False, default_factory=dict)
    #: The shared analysis context of each unit, by ``id(unit)``.
    _contexts: dict[int, ProgramContext] = field(repr=False, default_factory=dict)
    #: Data names declared in a COPY member the parse read badly, each with
    #: the member's display path: a lookup or an undefined-name finding
    #: about one of them is not to be trusted.
    degraded_names: dict[str, str] = field(default_factory=dict)
    #: A bare copybook parsed inside a program skeleton: nothing in it is
    #: used, so its references live in the programs that COPY it.
    is_copybook: bool = False

    def report(self, name: str, unit: CobolProgram, build: Callable[[], Any]) -> Any:
        """*build()*'s result for *unit*, computed once per parse.

        Several tools ask for the same report (the flow graph backs both
        ``program_brief`` and ``callers_of``); the parse cache already keeps
        it exactly as long as it stays true.
        """
        key = (name, id(unit))
        if key not in self._reports:
            with stdout_to_stderr():
                self._reports[key] = build()
        return self._reports[key]

    def context(self, unit: CobolProgram) -> ProgramContext:
        """The :class:`~lucille.cobol.analysis.context.ProgramContext` of
        *unit*, one per unit per parse, so every tool and analyzer shares its
        cross-reference, flow graph and procedure index."""
        from lucille.cobol.api import ProgramContext

        found = self._contexts.get(id(unit))
        if found is None or found.ast is not unit:
            found = self._contexts[id(unit)] = ProgramContext(unit)
        return found

    def xref(self, unit: CobolProgram) -> XrefReport:
        """*unit*'s cross-reference, built once per parse."""
        ctx = self.context(unit)
        with stdout_to_stderr():
            return ctx.xref

    def flow(self, unit: CobolProgram) -> ProgramFlowReport:
        """*unit*'s control flow graph, built once per parse."""
        ctx = self.context(unit)
        with stdout_to_stderr():
            return ctx.flow

    @property
    def ast(self) -> CobolProgram:
        ast = self.result.ast
        assert ast is not None  # a parse without an AST is never cached
        return ast  # type: ignore[no-any-return]

    def unit_names(self) -> list[str]:
        return [u.program_name or "<unnamed>" for u in self.ast.program_units()]

    def unit(self, program: str | None, response: Response) -> CobolProgram:
        """The program unit *program* names, or the outermost one.

        A file holding several units answers for one at a time; when the
        caller did not pick, the caveat says which one it got and what else
        is there.
        """
        names = self.unit_names()
        if program:
            selected = self.ast.find_program_unit(program)
            if selected is None:
                raise ToolError(
                    f"no program unit named {program!r} in {self.display_path} "
                    f"(found: {', '.join(names)})"
                )
            return selected
        if len(names) > 1:
            response.caveat(
                "program-unit-selected",
                f"{self.display_path} holds {len(names)} program units; this "
                f"answer covers {names[0]} only (also: {', '.join(names[1:])})",
                "pass program= to ask about another unit",
            )
        return self.ast

    def program_info(self, unit: CobolProgram | None = None) -> dict[str, Any]:
        info: dict[str, Any] = {"file": self.display_path}
        if unit is not None:
            info["program_id"] = unit.program_name
        names = self.unit_names()
        if len(names) > 1:
            info["program_units"] = names
        return info

    def locate(
        self,
        line: int | None,
        column: int | None,
        response: Response,
        *,
        column_known: bool = True,
    ) -> dict[str, Any] | None:
        """``{"file", "line", "column"}`` on disk for an analyzer location.

        ``None`` (with an ``unmapped-location`` caveat) when the source map
        has nothing for the line: an honest gap beats a line nobody vouched
        for.
        """
        return self.locate_view(
            line,
            column,
            note=lambda kind, message, effect: response.caveat(kind, message, effect),
            column_known=column_known,
        )

    def locate_view(
        self,
        line: int | None,
        column: int | None = None,
        *,
        note: Callable[[str, str, str | None], None] | None = None,
        column_known: bool = True,
    ) -> dict[str, Any] | None:
        """Like :meth:`locate`, with caveats reported through *note* as
        ``(kind, message, effect)`` triples: the shape fact derivation
        collects (``lucille.cobol.analysis.file_facts.ParseView``)."""
        if line is None or line <= 0:
            return None
        if self.source_map is None:
            origin: tuple[str, int] | None = (str(self.path), line)
        else:
            origin = self.source_map.get(line)
        if origin is None:
            if note is not None:
                note(
                    "unmapped-location",
                    "some locations could not be traced back to a file on disk "
                    "and are reported as null",
                    None,
                )
            return None
        file, file_line = origin
        located: dict[str, Any] = {"file": self._display(file), "line": file_line}
        if column_known and column is not None and column > 0:
            offset = self.column_offset(file, file_line)
            if offset is not None:
                located["column"] = column + offset
        return located


class _ParsedView:
    """A :class:`~lucille.cobol.analysis.file_facts.ParseView` over a
    workspace :class:`ParsedProgram`, for fact derivation and the tools
    whose helpers now live in cobol."""

    def __init__(self, workspace: Workspace, parsed: ParsedProgram) -> None:
        self._workspace = workspace
        self._parsed = parsed

    @property
    def ast(self) -> Any:
        return self._parsed.ast

    @property
    def result(self) -> Any:
        return self._parsed.result

    @property
    def source_map(self) -> dict[int, tuple[str, int]] | None:
        return self._parsed.source_map

    @property
    def caveats(self) -> list[tuple[str, str, str | None]]:
        return [(c.kind, c.detail, c.effect) for c in self._parsed.caveats]

    @property
    def is_copybook(self) -> bool:
        return self._parsed.is_copybook

    def context(self, unit: Any) -> Any:
        return self._parsed.context(unit)

    def flow(self, unit: Any) -> Any:
        return self._parsed.flow(unit)

    def xref(self, unit: Any) -> Any:
        return self._parsed.xref(unit)

    def report(self, name: str, unit: Any, build: Callable[[], Any]) -> Any:
        return self._parsed.report(name, unit, build)

    def display(self, path: str) -> str:
        return self._workspace.display(Path(path))

    def locate(
        self,
        line: int | None,
        column: int | None = None,
        *,
        note: Callable[[str, str, str | None], None] | None = None,
        column_known: bool = True,
    ) -> dict[str, Any] | None:
        return self._parsed.locate_view(
            line, column, note=note, column_known=column_known
        )

    def read_lines(self, file: str) -> list[str]:
        from lucille.core.lines import split_source_lines

        try:
            return split_source_lines(
                Workspace.read_text(self._workspace.resolve(file))
            )
        except (ToolError, OSError):
            return []


#: Suffixes of the sources the tools do not parse, with their language.
OTHER_SOURCE_LANGUAGES: dict[str, str] = {
    ".asm": "assembler",
    ".s": "assembler",
    ".mac": "assembler",
    ".hlasm": "assembler",
    ".alc": "assembler",
    ".mlc": "assembler",
    ".assemble": "assembler",
    ".asmpgm": "assembler",
    ".pli": "PL/I",
    ".pl1": "PL/I",
    ".bms": "BMS mapset",
    ".rexx": "REXX",
    ".rex": "REXX",
    ".c": "C",
    ".ezt": "Easytrieve",
}

#: ``LABEL CSECT`` / ``LABEL START`` / `` ENTRY NAME`` in an assembler source.
_ASM_SECTION = re.compile(r"^([A-Z@#$][A-Z0-9@#$]{0,7})\s+(?:CSECT|RSECT|START)\b")
_ASM_ENTRY = re.compile(r"^\s+ENTRY\s+([A-Z@#$][A-Z0-9@#$,]*)")

#: Bytes of an assembler source read for its section names.
_ASM_SCAN_BYTES = 256 * 1024


def _assembler_names(path: Path) -> set[str]:
    """The CSECT / START labels and ENTRY names *path* declares."""
    try:
        with path.open("rb") as handle:
            text = handle.read(_ASM_SCAN_BYTES).decode("latin-1")
    except OSError:
        return set()
    names: set[str] = set()
    for line in split_source_lines(text.upper()):
        if line.startswith("*"):
            continue
        match = _ASM_SECTION.match(line)
        if match:
            names.add(match.group(1))
        entry = _ASM_ENTRY.match(line)
        if entry:
            names.update(n for n in entry.group(1).split(",") if n)
    return names


class Cancelled(BaseException):
    """The request a tool call serves was cancelled (#59): raised between
    files so the call gives up, and the lock, instead of finishing work
    nobody waits for. A BaseException, so the tools' ``except Exception``
    (an analyzer that failed becomes a caveat) never swallows it."""


class Workspace:
    """A root directory, its ``lucille.toml``, and a cache of parsed programs.

    Not thread-safe: the cache and :func:`stdout_to_stderr` are shared
    state. A caller running tools on several threads holds :attr:`lock`
    around each call (the MCP server does).
    """

    def __init__(
        self,
        root: str | Path,
        config: ProjectConfig | None = None,
        cache_size: int = DEFAULT_CACHE_SIZE,
    ) -> None:
        self.root = Path(root).resolve()
        if not self.root.is_dir():
            raise ToolError(f"workspace root is not a directory: {root}")
        #: Copybook directories the config named that were refused outright
        #: (see :meth:`_refusal`), each with why: neither searched nor
        #: readable.
        self.refused_copybook_dirs: tuple[tuple[str, str], ...] = ()
        #: Kept copybook directories outside the root: only copybook
        #: members are readable under these.
        self._outside: list[Path] = []
        #: Serializes tool calls made from worker threads.
        self.lock = threading.Lock()
        self.cache_size = max(1, cache_size)
        self._cache: OrderedDict[str, ParsedProgram] = OrderedDict()
        # A config handed in (``--config`` / ``--no-config``) is the caller's
        # choice and stays fixed; a found one follows the file on disk.
        self._config_fixed = config is not None
        self._config_source: tuple[Path | None, tuple[int, int] | None] = (
            None,
            None,
        )
        self._config = ProjectConfig()
        self._allowed: list[Path] = [self.root]
        #: Cross-program indexes by name: (value, stamps of what it read).
        self._indexes: dict[str, tuple[Any, dict[str, Stamp]]] = {}
        #: Told ``(done, total, message)`` while a root-wide index is built,
        #: so a client sees the first cross-program call is alive. Set by the
        #: server around one call; None when nobody listens.
        self.progress: Callable[[float, float | None, str], None] | None = None
        #: Set by the server when the request the running call serves is
        #: cancelled (#59); None outside a call. See :meth:`check_cancelled`.
        self.cancel: threading.Event | None = None
        #: Set by the MCP server while a read-only tool runs: the scan
        #: database is then read as it is, never brought up to date.
        self.read_only = False
        #: The cancel flag of a call that runs without :attr:`lock` (a child
        #: process tool), per thread: see :meth:`cancel_scope`.
        self._unlocked_call = threading.local()
        #: The per-file facts the cross-program indexes are assembled from
        #: (:class:`.facts.FactsStore`); made on first use when not set.
        self.facts_store: Any = None
        #: Explicit scan database path (overrides ``.lucille/lucille-connections.db`` when set).
        self.scan_db: Path | str | None = None
        #: A program larger than this on disk is never read or parsed: a
        #: tool call on it fails, and the indexes record it as failed (#42).
        #: None for no cap (the library default; ``lu mcp`` sets one).
        self.max_file_bytes: int | None = None
        #: Resolved files of a directory with given suffixes, by directory
        #: stamp: a walk resolves only what changed since the last one (#57).
        #: (directory, suffixes) -> (its stamp, the files kept, the stamps of
        #: the files whose content decided (a PROGRAM-ID sniff))
        self._listing: dict[
            tuple[str, frozenset[str]], tuple[Stamp, list[Path], dict[Path, Stamp]]
        ] = {}
        #: Cached root-relative display paths keyed by path with (lstat, stat) sig.
        self._display_cache: dict[
            str,
            tuple[
                tuple[
                    tuple[int, int, int, int] | None, tuple[int, int, int, int] | None
                ],
                str,
            ],
        ] = {}
        if config is not None:
            self._use_config(config)
        else:
            self._reload_config()

    # -- config --------------------------------------------------------------

    @property
    def config(self) -> ProjectConfig:
        """The project config, re-read first if ``lucille.toml`` changed."""
        self.refresh_config()
        return self._config

    def refresh_config(self) -> None:
        """Re-read ``lucille.toml`` if it was edited, added or removed.

        A few ``stat`` calls per tool call: cheap next to a parse, and an
        agent editing ``lucille.toml`` mid-session sees the change at once
        instead of after a restart it cannot perform.
        """
        if self._config_fixed:
            return
        found = _root_config_file(self.root)
        source = (found, _stamp(str(found)) if found else None)
        if source != self._config_source:
            self._reload_config()

    def _reload_config(self) -> None:
        found = _root_config_file(self.root)
        source = (found, _stamp(str(found)) if found else None)
        try:
            config = (
                ProjectConfig() if found is None else load_project_config(path=found)
            )
        except ConfigError as exc:
            # The stamp is not recorded, so the next call tries again once
            # the file is fixed.
            raise ToolError(f"lucille.toml could not be read: {exc}") from exc
        self._config_source = source
        self._use_config(config)

    def _refusal(self, directory: Path) -> str | None:
        """Why *directory* (resolved) can never be a copybook directory, or
        None when it can. A directory under the root always can."""
        if _under(directory, self.root):
            return None
        if directory == Path(directory.anchor):
            return "the filesystem root"
        if _under(self.root, directory):
            return "it contains the workspace root"
        home = _home()
        if home is not None and _under(home, directory):
            return "it is the home directory or contains it"
        if system := _refused_system_dir(directory):
            return f"it is a system directory ({system})"
        if any(part.startswith(".") for part in directory.parts):
            return "it is a hidden directory"
        return None

    def _use_config(self, config: ProjectConfig) -> None:
        kept: list[str] = []
        refused: list[tuple[str, str]] = []
        for entry in config.copybook_path:
            reason = self._refusal(Path(entry).resolve())
            if reason is None:
                kept.append(entry)
            else:
                refused.append((entry, reason))
        if refused:
            config = replace(config, copybook_path=tuple(kept))
        self.refused_copybook_dirs = tuple(refused)
        self._config = config
        self._allowed = [self.root] + [Path(p).resolve() for p in config.copybook_path]
        self._outside = [d for d in self._allowed if not _under(d, self.root)]
        # Copybook paths, source format and defines all shape a parse.
        self._cache.clear()
        self._indexes.clear()
        # ... and which folders are copybook folders shapes what a listing
        # holds (members sniffed for a PROGRAM-ID, links let in)
        if hasattr(self, "_listing"):
            self._listing.clear()

    @contextlib.contextmanager
    def site_settings(self) -> Iterator[None]:
        """The config's process-wide analysis settings, for this thread and
        the ``with`` block: ``project.abend_programs``, the site routines a
        static CALL of which never returns (as the CLI applies it per file).
        Every tool call and every facts computation runs inside it."""
        from lucille.cobol.api import using_site_abend_programs

        with using_site_abend_programs(self.config.abend_programs):
            yield

    def callee_directories(self, response: Response) -> list[str]:
        """``lucille.toml``'s ``callee_path`` directories that are under the
        root. A callee is a whole program, not a copybook member, so a
        directory outside the root is skipped (with a caveat) rather than
        opened to reads the guard would refuse."""
        kept: list[str] = []
        skipped: list[str] = []
        for entry in self.config.callee_path:
            if _under(Path(entry).resolve(), self.root):
                kept.append(entry)
            else:
                skipped.append(entry)
        if skipped:
            response.caveat(
                "incomplete-analysis",
                "callee directories outside the workspace were not searched: "
                + ", ".join(skipped),
                "CALL arguments to programs found only there are classified "
                "without the callee's own PROCEDURE DIVISION USING",
            )
        return kept

    def under_root(self, path: Path) -> bool:
        """Whether *path*, with every link resolved, is under the root."""
        try:
            return _under(path.resolve(), self.root)
        except (OSError, RuntimeError):
            return False

    def proc_directories(self) -> tuple[list[Path], list[str]]:
        """``lucille.toml``'s ``proc_path`` directories: those under the root
        (resolved), and the entries skipped because they are not. JCL PROCs
        are read like any other workspace file, so a folder outside the root
        is not opened."""
        kept: list[Path] = []
        skipped: list[str] = []
        for entry in self.config.proc_path:
            resolved = Path(entry).resolve()
            if _under(resolved, self.root):
                kept.append(resolved)
            else:
                skipped.append(entry)
        return kept, skipped

    # -- paths ---------------------------------------------------------------

    def _within(self, path: Path) -> bool:
        """Whether *path* (resolved) may be read: anything under the root;
        under a copybook directory outside it, a copybook member only."""
        if _under(path, self.root):
            return True
        return any(self._member_of(path, base) for base in self._outside)

    @staticmethod
    def _member_of(path: Path, base: Path) -> bool:
        return (
            path != base
            and base in path.parents
            and path.suffix.lower() in COPYBOOK_MEMBER_SUFFIXES
            and not _hidden_part(path, base)
        )

    def resolve(self, file: str) -> Path:
        """*file* (relative to the root, or absolute) as a guarded real path."""
        if not file or not file.strip():
            raise ToolError("no file given")
        # A changed lucille.toml can move the guard (its copybook directories).
        self.refresh_config()
        candidate = Path(file)
        if not candidate.is_absolute():
            candidate = self.root / candidate
        try:
            resolved = candidate.resolve()
        except (OSError, RuntimeError) as exc:
            raise ToolError(f"cannot resolve {file}: {exc}") from exc
        if not self._within(resolved):
            if any(_under(resolved, base) for base in self._outside):
                suffixes = ", ".join(
                    sorted(s or "none" for s in COPYBOOK_MEMBER_SUFFIXES)
                )
                raise ToolError(
                    f"{file} is not a copybook member: in a copybook directory "
                    "outside the workspace only files named like one (suffix "
                    f"{suffixes}; no dot-named file or directory) are readable"
                )
            raise ToolError(
                f"{file} is outside the workspace ({self.root}) and its "
                "copybook directories"
            )
        if not resolved.is_file():
            raise ToolError(f"file not found: {file}")
        return resolved

    def resolve_dir(self, directory: str) -> Path:
        """*directory* (relative to the root, or absolute) as a guarded real
        directory under the workspace root."""
        if not directory or not directory.strip():
            raise ToolError("no directory given")
        candidate = Path(directory)
        if not candidate.is_absolute():
            candidate = self.root / candidate
        try:
            resolved = candidate.resolve()
        except (OSError, RuntimeError) as exc:
            raise ToolError(f"cannot resolve {directory}: {exc}") from exc
        if not _under(resolved, self.root):
            raise ToolError(f"{directory} is outside the workspace ({self.root})")
        if not resolved.is_dir():
            raise ToolError(f"{directory} is not a folder under the root")
        return resolved

    @staticmethod
    def _path_sig(
        path: str | Path,
    ) -> tuple[tuple[int, int, int, int] | None, tuple[int, int, int, int] | None]:
        try:
            lst = os.lstat(path)
            lsig: tuple[int, int, int, int] | None = (
                lst.st_dev,
                lst.st_ino,
                lst.st_mtime_ns,
                lst.st_ctime_ns,
            )
        except OSError:
            lsig = None
        try:
            st = os.stat(path)
            ssig: tuple[int, int, int, int] | None = (
                st.st_dev,
                st.st_ino,
                st.st_mtime_ns,
                st.st_ctime_ns,
            )
        except OSError:
            ssig = None
        return lsig, ssig

    def display(self, path: str | Path) -> str:
        """*path* as a client should cite it: root-relative when it can be."""
        key = str(path)
        sig = self._path_sig(path)
        cached = self._display_cache.get(key)
        if cached is not None and cached[0] == sig and sig != (None, None):
            return cached[1]
        try:
            resolved = Path(path).resolve()
        except (OSError, RuntimeError):
            self._display_cache.pop(key, None)
            return key
        try:
            result = resolved.relative_to(self.root).as_posix()
        except ValueError:
            result = resolved.as_posix()
        if sig != (None, None):
            self._display_cache[key] = (sig, result)
        else:
            self._display_cache.pop(key, None)
        return result

    @staticmethod
    def read_text(path: Path, warnings: list[str] | None = None) -> str:
        """A program's text, decoded the way the CLI and a copybook decode it
        (#522): the encoding detected, so a cp1252 / Latin-1 program is read
        rather than refused. A lossy decode is appended to *warnings*."""
        from lucille.cobol import PreprocessingError
        from lucille.cobol.api import read_program_source

        if not path.is_file():
            raise ToolError(f"cannot read {path.name}: not a file")
        try:
            return read_program_source(str(path), warnings=warnings)
        except (OSError, PreprocessingError) as exc:
            raise ToolError(f"cannot read {path.name}: {exc}") from exc

    # -- parsing -------------------------------------------------------------

    def program(self, file: str) -> ParsedProgram:
        """The parsed program in *file*, from the cache when still current."""
        path = self.resolve(file)
        self._refuse_other_language(path)
        key = str(path)
        cached = self._cache.get(key)
        if cached is not None and all(
            _stamp(name) == stamp for name, stamp in cached.stamps.items()
        ):
            self._cache.move_to_end(key)
            return cached
        parsed = self._parse(path)
        self._cache[key] = parsed
        self._cache.move_to_end(key)
        while len(self._cache) > self.cache_size:
            self._cache.popitem(last=False)
        return parsed

    def _refuse_other_language(self, path: Path) -> None:
        """A PL/I or assembler source is no COBOL program: say which tools
        do read it rather than report a failed COBOL parse."""
        from .languages import language_of

        language = language_of(path)
        if language is None or path.suffix.lower() in self._program_suffixes():
            return
        raise ToolError(
            f"{self.display(path)} is {language} source, not COBOL: "
            "program_brief, callers_of (by program name), codebase_overview "
            "and read_source read it; the other tools are COBOL only"
        )

    def cached_or_parse(self, path: Path) -> ParsedProgram:
        """*path* parsed, from the cache when current, else parsed afresh
        WITHOUT entering the cache: a walk over the whole root must not evict
        the programs a client is asking about one at a time."""
        cached = self._cache.get(str(path))
        if cached is not None and all(
            _stamp(name) == stamp for name, stamp in cached.stamps.items()
        ):
            return cached
        return self._parse(path)

    # -- the whole root ------------------------------------------------------

    def _copybook_roots(self) -> list[Path]:
        return [Path(p).resolve() for p in self.config.copybook_path]

    def _walk(self) -> Iterator[tuple[str, list[str]]]:
        """``(directory, file names)`` under the root, sorted, skipping hidden
        directories (``.git``, ``.venv``). A copybook directory is walked
        too: a flat export keeps programs beside their copybooks, and
        :meth:`_resolved_in` keeps only the members there with a PROGRAM-ID
        as programs (skipping the folder made it hold none)."""
        from lucille.core.discovery import fill_exclusions, path_excluded

        excluded = fill_exclusions()
        for directory, dirnames, filenames in os.walk(self.root):
            dirnames[:] = sorted(
                d
                for d in dirnames
                if not d.startswith(".")
                and not path_excluded(Path(directory) / d, excluded)
            )
            yield (
                directory,
                sorted(
                    name
                    for name in filenames
                    if not path_excluded(Path(directory) / name, excluded)
                ),
            )

    def _in_copybook_folder(self, directory: str) -> bool:
        """True for a configured copybook folder inside the root (not the
        root itself), or a folder below one (``copy/LIB``)."""
        try:
            resolved = Path(directory).resolve()
        except (OSError, RuntimeError):
            return False
        return any(
            folder != self.root and (resolved == folder or folder in resolved.parents)
            for folder in self._copybook_roots()
        )

    def program_files(self) -> list[Path]:
        """Every COBOL program under the root, by ``lucille.toml``'s
        ``extensions`` (default ``.cbl``, ``.cob``, ``.cobol``), and each
        member saved without a suffix that names a PROGRAM-ID (a PDS
        download: ``COBOL/PAYCALC``), sorted."""
        return self._files_with_suffix(self._program_suffixes() | {""})

    def _program_suffixes(self) -> set[str]:
        """The suffixes :meth:`program_files` counts as programs, lowercase."""
        return {
            (e if e.startswith(".") else f".{e}").lower()
            for e in (self.config.extensions or DEFAULT_PROGRAM_EXTENSIONS)
        }

    def files_named(self, suffixes: tuple[str, ...]) -> list[Path]:
        """Files under the root whose suffix is one of *suffixes*, sorted."""
        return self._files_with_suffix(set(suffixes))

    def _files_with_suffix(self, suffixes: set[str]) -> list[Path]:
        # A symlink to a file outside the guard is skipped, exactly as
        # resolve() would refuse it when a client named it.
        found: list[Path] = []
        visited: set[str] = set()
        for directory, names in self._walk():
            visited.add(directory)
            found.extend(
                path
                for path in self._resolved_in(directory, names, suffixes)
                if self._within(path)
            )
        # A directory gone (or no longer walked) loses its listing.
        wanted = frozenset(suffixes)
        for key in [k for k in self._listing if k[1] == wanted]:
            if key[0] not in visited:
                del self._listing[key]
        return found

    def _resolved_in(
        self, directory: str, names: list[str], suffixes: set[str]
    ) -> list[Path]:
        """The files of *directory* with one of *suffixes*, resolved; kept
        while the directory's stamp holds, so an unchanged tree costs one
        ``stat`` per directory rather than a ``resolve()`` per file (#57).
        A stamp too recent to tell a later change apart from this listing
        is not kept. A symlink re-pointed in place is seen once its
        directory changes."""
        key = (directory, frozenset(suffixes))
        # its mtime, not its names: the settle check below reads stamp[0]
        stamp = _stat_stamp(directory)
        held = self._listing.get(key)
        if (
            held is not None
            and stamp is not None
            and held[0] == stamp
            # an overwritten member keeps the directory's stamp: the files
            # sniffed for a PROGRAM-ID are checked too
            and all(_stat_stamp(str(p)) == s for p, s in held[2].items())
        ):
            return held[1]
        resolved: list[Path] = []
        sniffed: dict[Path, Stamp] = {}
        sniff = bool(suffixes & self._program_suffixes()) and self._in_copybook_folder(
            directory
        )
        for name in names:
            suffix = Path(name).suffix.lower()
            if suffix not in suffixes or (not suffix and name.startswith(".")):
                continue
            try:
                path = Path(directory, name).resolve()
            except (OSError, RuntimeError):
                continue
            if not self._within(path):
                # a link out of the guard: never opened (not even sniffed)
                continue
            opened = (sniff and suffix in self._program_suffixes()) or (
                not suffix and "" in suffixes
            )
            if (opened or not suffix) and not path.is_file():
                continue  # a FIFO or device (X.cbl too): never opened
            if opened:
                sniffed[path] = _stat_stamp(str(path))
                if not _has_program_id(path):
                    continue  # a copybook saved with a program suffix
            resolved.append(path)
        if stamp is not None and time.time_ns() - stamp[0] > _SETTLED_NS:
            self._listing[key] = (stamp, resolved, sniffed)
        else:
            self._listing.pop(key, None)
        return resolved

    def other_sources(self) -> dict[str, list[tuple[Path, str]]]:
        """Source files under the root these tools do not parse (assembler,
        PL/I, BMS, REXX, ...), by the program names they define: the file
        stem (a load module is named after its member) plus, for assembler,
        each ``CSECT`` / ``START`` label and ``ENTRY`` name. Each value is a
        list of ``(path, language)``. A CALL to one of these names is a call
        into the workspace, not to a missing program.

        A PL/I or assembler program source is analyzed (:mod:`.languages`),
        so it is not one of these."""
        from .languages import LANGUAGE_SUFFIXES

        found: dict[str, list[tuple[Path, str]]] = {}
        programs = self._program_suffixes()
        suffixes = set(OTHER_SOURCE_LANGUAGES) - programs - set(LANGUAGE_SUFFIXES)
        for path in self._files_with_suffix(suffixes):
            language = OTHER_SOURCE_LANGUAGES[path.suffix.lower()]
            names = {path.stem.upper()}
            if language == "assembler":
                names |= _assembler_names(path)
            for name in names:
                found.setdefault(name, []).append((path, language))
        return found

    def job_members(self, sniffed: dict[str, Stamp] | None = None) -> list[Path]:
        """JCL jobs saved without a suffix (``JCL/PAYJOB``: ``//NAME JOB``
        in their first 4 KiB), sorted. *sniffed*, when given, gets the stamp
        of every member read, a job or not: an index built from this list
        is out of date once one that was no job becomes one."""
        found = []
        for directory, names in self._walk():
            for name in names:
                if Path(name).suffix or name.startswith("."):
                    continue
                try:
                    path = Path(directory, name).resolve()
                except (OSError, RuntimeError):
                    continue
                # the file opened is the one checked: a link out of the
                # guard is never read
                if not self._within(path):
                    continue
                if sniffed is not None:
                    sniffed[str(path)] = _stamp(str(path))
                if _is_member_job(path):
                    found.append(path)
        return sorted(found)

    def has_jcl(self) -> bool:
        """Whether any JCL job or procedure file is under the root, which is
        what decides that the JCL tools are worth offering."""
        suffixes = {".jcl", ".job", ".prc", ".proc"}
        for _directory, names in self._walk():
            if any(Path(n).suffix.lower() in suffixes for n in names):
                return True
        return bool(self.config.proc_path) or bool(self.job_members())

    def tree_stamps(self) -> dict[str, Stamp]:
        """The stamp of every directory under the root: a file added to,
        removed from or renamed in one changes its stamp, so an index built
        over the root notices a new program without re-reading every file
        (an index stamps each file it read for its content)."""
        stamps = {str(self.root): _stamp(str(self.root))}
        for directory, _names in self._walk():
            stamps[directory] = _stamp(directory)
        return stamps

    def index(
        self, name: str, build: Callable[[], tuple[Any, dict[str, Stamp]]]
    ) -> Any:
        """The cross-program index *name*, built by *build()* on first use
        and again once any file or directory it stamped has changed.

        *build* returns the index and the stamps of everything it read.
        """
        self.refresh_config()
        held = self._indexes.get(name)
        if held is not None and all(
            _stamp(path) == stamp for path, stamp in held[1].items()
        ):
            return held[0]
        with stdout_to_stderr():
            value, stamps = build()
        self._indexes[name] = (value, stamps)
        return value

    def check_cancelled(self) -> None:
        """:class:`Cancelled` when the running call's request was cancelled:
        this thread's unlocked call (:meth:`cancel_scope`) when there is
        one, else the locked call's (:attr:`cancel`)."""
        own: threading.Event | None = getattr(self._unlocked_call, "cancel", None)
        # A call without the lock sees only its own flag: the locked call's
        # cancel must not stop a command running beside it.
        flag = own if own is not None else self.cancel
        if flag is not None and flag.is_set():
            raise Cancelled("the request was cancelled")

    @contextlib.contextmanager
    def cancel_scope(self, cancel: threading.Event) -> Iterator[None]:
        """Run a call that does not take :attr:`lock` (it only runs a child
        process) with its own cancel flag, seen by :meth:`check_cancelled`
        on this thread only, so it runs beside the locked calls."""
        previous = getattr(self._unlocked_call, "cancel", None)
        self._unlocked_call.cancel = cancel
        try:
            yield
        finally:
            self._unlocked_call.cancel = previous

    def report_progress(self, done: float, total: float | None, message: str) -> None:
        """Pass progress to whoever listens; a listener that fails (a client
        gone, a closed loop) never fails the work it reports on. A
        cancelled request stops the work here (:meth:`check_cancelled`)."""
        self.check_cancelled()
        if self.progress is None:
            return
        try:
            self.progress(done, total, message)
        except Exception:  # noqa: BLE001 -- progress is best-effort
            logger.debug(
                "progress callback failed; progress reporting is off", exc_info=True
            )
            self.progress = None

    def built_index(self, name: str) -> Any:
        """The index *name* as last built, or None when it never was; never
        builds, and may be stale (for hints, not answers)."""
        held = self._indexes.get(name)
        return None if held is None else held[0]

    def _copybook_directories(self) -> list[str]:
        directories: list[str] = []
        for base in self.config.copybook_path:
            directories.append(base)
            try:
                directories.extend(
                    str(entry) for entry in Path(base).iterdir() if entry.is_dir()
                )
            except OSError:
                pass
        return directories

    def _format_kwargs(self) -> dict[str, Any]:
        source_format = self.config.source_format or "auto"
        kwargs: dict[str, Any]
        if source_format == "free":
            kwargs = {"free_form": True, "preprocess_fixed": False}
        elif source_format == "fixed":
            kwargs = {"free_form": False, "preprocess_fixed": True}
        else:
            kwargs = {"free_form": False, "preprocess_fixed": None}
        if self.config.debug_lines:
            kwargs["debug_lines"] = True
        return kwargs

    def _group_fragment(self, path: Path, ast: Any) -> list[Caveat]:
        """Put a wrapped copybook's subordinate items under the record
        gen-data lays them out in, so their offsets are where the copying
        record puts them (#555); one caveat naming the records made."""
        from lucille.cobol.api import group_fragment_records

        made = group_fragment_records(ast, str(path))
        if not made:
            return []
        return [
            Caveat(
                "incomplete-analysis",
                f"{self.display(path)} has no 01 record: its items were "
                "laid out under a made-up one, "
                f"{', '.join(r.name for r in made)}, as gen-data does",
                "byte offsets count from the copybook's first item, "
                "not from the start of the record that copies it, and SYNC "
                "slack is computed from the made-up record's start, so it can "
                "differ in the copying record",
            )
        ]

    def _parse_source(
        self,
        source: str,
        filename: str,
        format_kwargs: dict[str, Any],
        parse_kwargs: dict[str, Any],
        caveats: list[Caveat],
    ) -> Any:
        from lucille.cobol import PreprocessingError
        from lucille.cobol.api import (
            parse_cobol,
            parse_cobol_with_expansion,
            preprocess_conditional_compilation,
            with_system_copybooks,
        )

        defines = _defined_symbols(self.config.define)
        copybook_paths = with_system_copybooks(list(self.config.copybook_path))
        with stdout_to_stderr():
            if copybook_paths:
                try:
                    return parse_cobol_with_expansion(
                        source,
                        filename=filename,
                        copybook_paths=copybook_paths,
                        process_conditionals=True,
                        defined_symbols=defines,
                        # A missing member is named by the parser's "not
                        # expanded" warning below; the rest still expand.
                        skip_missing_copybooks=True,
                        **parse_kwargs,
                    )
                except PreprocessingError as exc:
                    # What is left: a circular COPY, a nesting or size
                    # limit, an undecodable member.
                    caveats.append(
                        Caveat(
                            "unresolved-copybook",
                            f"copybook expansion failed ({exc}); the program "
                            "was parsed without expanding any COPY",
                            "declarations from every copybook are missing; "
                            "unused and undeclared names are unreliable",
                        )
                    )
            text = source
            if defines:
                # Same order as the CLI without copybook paths: the directive
                # pass runs first so the --define symbols are seen at all.
                text = preprocess_conditional_compilation(
                    source,
                    defines,
                    keep_source_format_directives=True,
                    fixed_format=format_kwargs["preprocess_fixed"],
                )
            return parse_cobol(text, filename=filename, **parse_kwargs)

    def _refused_dirs_caveat(
        self, source_map: dict[int, tuple[str, int]] | None, caveats: list[Caveat]
    ) -> None:
        """Name the refused copybook directories when a COPY went unresolved,
        or was expanded from one of Lucille's bundled stand-ins (the real
        member may sit in a refused directory, and the stand-in is not it)."""
        if not self.refused_copybook_dirs:
            return
        unresolved = any(c.kind == "unresolved-copybook" for c in caveats)
        stand_ins = _bundled_members(source_map)
        if not unresolved and not stand_ins:
            return
        refused = "; ".join(
            f"{entry} ({reason})" for entry, reason in self.refused_copybook_dirs
        )
        detail = "copybook directories refused, and not searched: " + refused
        if stand_ins:
            detail += "; expanded from Lucille's bundled stand-ins: " + ", ".join(
                Path(member).name for member in stand_ins
            )
        caveats.append(
            Caveat(
                "unresolved-copybook",
                detail,
                "a member kept there is not expanded, or a bundled stand-in "
                "is read in its place; name a directory holding only copybooks "
                "instead",
            )
        )

    def _collect_parse_caveats(
        self,
        result: Any,
        source_map: Any,
        filename: str,
        caveats: list[Caveat],
    ) -> dict[str, str]:
        for warning in result.warnings or []:
            text = _cite_expanded_lines(str(warning), source_map, self.display)
            if "COPY" in text.upper() and "not expanded" in text:
                caveats.append(
                    Caveat(
                        "unresolved-copybook",
                        text,
                        "declarations from that member are missing; unused "
                        "and undeclared names are unreliable",
                    )
                )
        self._refused_dirs_caveat(source_map, caveats)
        degraded_names: dict[str, str] = {}
        for member, member_lines in sorted(
            _member_diagnostics(result, source_map, filename).items()
        ):
            shown = self.display(member)
            with contextlib.suppress(OSError, ToolError):
                for name in names_declared_in(self.read_text(Path(member), [])):
                    degraded_names.setdefault(name, shown)
            cited = ", ".join(str(n) for n in sorted(set(member_lines))[:5])
            caveats.append(
                Caveat(
                    "incomplete-analysis",
                    f"copybook {shown} was read with "
                    f"{len(member_lines)} lexer or parser problem(s) (lines "
                    f"{cited}): most often a member read in the wrong source "
                    "format, its comment lines taken for code",
                    "declarations from that member may be missing: record "
                    "layouts, symbol lookups and undefined-name findings for "
                    "its names are unreliable",
                )
            )
        if result.errors:
            first = "; ".join(
                _describe_error(e, source_map, self.display) for e in result.errors[:3]
            )
            caveats.append(
                Caveat(
                    "partial-parse",
                    f"parsed with {len(result.errors)} error(s), recovered: {first}",
                    "statements around those errors were not analyzed",
                )
            )
        return degraded_names

    def _parse(self, path: Path) -> ParsedProgram:
        from lucille.cobol import DialectType
        from lucille.cobol.api import (
            WRAPPER_HEAD_LINES,
            ErrorRecoveryMode,
            source_column_offsets,
            wrap_copybook_fragment,
        )
        from lucille.core.isolated import oversize_reason
        from lucille.core.lines import split_source_lines

        oversize = oversize_reason(str(path), self.max_file_bytes)
        if oversize is not None:
            raise ToolError(f"{self.display(path)} {oversize}")
        decode_warnings: list[str] = []
        source = self.read_text(path, decode_warnings)
        filename = str(path)
        # A bare copybook (``record_layout`` on a .cpy) is parsed inside the
        # same program skeleton gen-data uses, so it has records at all; its
        # lines are mapped back below (#536).  Not a program file, though: a
        # ``.cbl`` with no division header is a broken program, and wrapping
        # it would list a made-up ``COPYBOOK-LAYOUT`` program in the
        # codebase indexes instead of a file that failed to parse.
        wrapped = (
            None
            if path.suffix.lower() in self._program_suffixes()
            else wrap_copybook_fragment(source)
        )
        head_lines = fragment_lines = 0
        if wrapped is not None:
            fragment_lines = len(split_source_lines(source))
            source = wrapped
            head_lines = WRAPPER_HEAD_LINES
        format_kwargs = self._format_kwargs()
        parse_kwargs: dict[str, Any] = {
            "dialect": DialectType.IBM_ENTERPRISE,
            "error_recovery": ErrorRecoveryMode.COLLECT_ALL,
            **format_kwargs,
        }
        caveats: list[Caveat] = [
            Caveat(
                "incomplete-analysis",
                warning,
                "names or literals holding those bytes may be wrong",
            )
            for warning in decode_warnings
        ]
        if head_lines:
            caveats.append(
                Caveat(
                    "incomplete-analysis",
                    f"{self.display(path)} is a copybook, not a program: it was "
                    "parsed inside a program skeleton (PROGRAM-ID "
                    "COPYBOOK-LAYOUT, an empty PROCEDURE DIVISION)",
                    "its record layouts and declarations are exact; anything "
                    "about the program (its PROGRAM-ID, procedures, unused "
                    "variables, health) describes the skeleton, not code that "
                    "uses the copybook",
                )
            )

        result = self._parse_source(
            source, filename, format_kwargs, parse_kwargs, caveats
        )
        if result.ast is None:
            errors = "; ".join(str(e) for e in result.errors[:3])
            raise ToolError(f"{self.display(path)} could not be parsed: {errors}")
        source_map = getattr(result, "expansion_source_map", None) or None
        if head_lines:
            caveats.extend(self._group_fragment(path, result.ast))
            source_map = _unwrap_source_map(
                source_map, filename, head_lines, fragment_lines
            )
        degraded_names = self._collect_parse_caveats(
            result, source_map, filename, caveats
        )

        files = {filename}
        if source_map:
            files.update(file for file, _ in source_map.values())
        # A member that only COPYs another adds no line to the map (#763).
        files.update(getattr(result, "expansion_copybooks", None) or [])
        # A member that was missing, or one that would now shadow the one
        # used, is a new directory entry: no file the parse read changes,
        # but its directory's listing does. ``COPY X OF LIB`` searches one
        # level down, so library subdirectories are stamped too.
        files.update(self._copybook_directories())
        return ParsedProgram(
            path=path,
            display_path=self.display(path),
            result=result,
            source_map=source_map,
            column_offset=source_column_offsets(
                filename, format_kwargs["preprocess_fixed"]
            ),
            caveats=caveats,
            stamps={name: _stamp(name) for name in files},
            _display=self.display,
            degraded_names=degraded_names,
            is_copybook=bool(head_lines),
        )
