"""
Procedure loader system for JCL explosion.

Provides abstract interface and implementations for loading procedure definitions
from various sources (inline, external files, JCLLIB libraries).
"""

from __future__ import annotations

import dataclasses
import logging
import re
from abc import ABC, abstractmethod
from collections.abc import Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any

from .errors import JCLSyntaxError, JCLValidationError
from .model import Procedure
from .utils import (
    LIBRARY_MEMBER_EXTENSIONS,
    MAX_LIBRARY_MEMBER_BYTES,
    ProcBasePath,
    _read_file_with_fallback,
    is_within_directory,
    library_dirs,
    library_member_paths,
    proc_base_paths,
)

logger = logging.getLogger(__name__)


def _shift_line_numbers(root: object, delta: int) -> None:
    """Add *delta* to every positive ``line_number`` of the model objects
    reachable from *root* (dataclasses, lists, tuples and dict values), each
    object once."""
    seen: set[int] = set()
    stack: list[object] = [root]
    while stack:
        obj = stack.pop()
        if id(obj) in seen:
            continue
        seen.add(id(obj))
        if isinstance(obj, (list, tuple)):
            stack.extend(obj)
        elif isinstance(obj, dict):
            stack.extend(obj.values())
        elif dataclasses.is_dataclass(obj) and not isinstance(obj, type):
            line = getattr(obj, "line_number", None)
            if isinstance(line, int) and line > 0:
                object.__setattr__(obj, "line_number", line + delta)
            stack.extend(getattr(obj, f.name) for f in dataclasses.fields(obj))


def _build_procedure_from_content(
    content: str,
    proc_name: str,
    *,
    set_symbols: Mapping[str, str] | None = None,
    locked_symbols: Mapping[str, str] | None = None,
) -> Procedure | None:
    """Parse JCL PROC *content* into a :class:`Procedure`.

    Returns ``None`` when the content is a full JOB file (not a PROC) or holds
    nothing usable. Underlying parse errors propagate so callers can add
    context-specific logging. When *set_symbols* or *locked_symbols* are given
    (rebuilding a PROC for one ``EXEC`` call after symbolic INCLUDE expansion),
    ``// SET`` values inside the procedure resolve with those active caller SETs
    and locked PROC/EXEC values taking precedence.
    """
    from .jcl_file_type import FileType, detect_file_type_from_content
    from .parser import _proc_parse_options, parse_jcl

    source_text = content
    file_type = detect_file_type_from_content(content)
    # A PROC file must not carry a JOB card; a full JCL job is not a procedure.
    if file_type == FileType.JCL:
        return None
    # Standalone PROC files (no JOB statement) are wrapped so the parser accepts them.
    wrapped = file_type == FileType.PROC
    if wrapped:
        content = f"//DUMMYJOB JOB\n{content}"

    with _proc_parse_options(
        initial_set_symbols=set_symbols,
        locked_symbols=locked_symbols,
        resolve_sets=not wrapped,
    ):
        job = parse_jcl(content, strict_mode=False)
    if wrapped:
        # The wrapper's JOB record is line 1; the member's own lines start
        # one later. Give every statement its line in the member (CMD-J3).
        _shift_line_numbers(job, -1)
    target = proc_name.upper()
    for proc in job.procedures:
        if proc.name.upper() == target:
            proc.is_external = True
            proc.source_text = source_text
            return proc

    # z/OS calls a cataloged procedure by its member name; the PROC label is
    # optional and ignored when it differs (#184). A member holding exactly
    # one PROC, named otherwise or not at all, is that procedure.
    if len(job.procedures) == 1 and not job.steps:
        proc = job.procedures[0]
        proc.name = proc_name
        proc.is_external = True
        proc.source_text = source_text
        return proc

    # No explicit PROC/PEND: treat the whole file's steps as the procedure body.
    # Its SETs landed in the wrapper job's table; they belong to the procedure.
    # (With PROC/PEND, the parser already records them on the Procedure.)
    if job.steps:
        return Procedure(
            name=proc_name,
            parameters={},
            steps=job.steps,
            line_number=0,
            is_external=True,
            set_statements=dict(job.set_statements),
            source_text=source_text,
        )
    return None


class ProcedureLoader(ABC):
    """
    Abstract base class for procedure loading.

    Implementations provide mechanisms to locate and load procedure
    definitions from various sources during explosion.
    """

    @abstractmethod
    def load_procedure(
        self, name: str, libraries: Sequence[str] | None = None
    ) -> Procedure | None:
        """
        Load a procedure definition by name.

        Args:
            name: Procedure name to load
            libraries: Optional list of library paths/names to search

        Returns:
            Procedure object if found, None otherwise
        """

    def has_procedure(self, name: str, libraries: Sequence[str] | None = None) -> bool:
        """
        Check if a procedure can be loaded.

        Args:
            name: Procedure name
            libraries: Optional list of library paths/names

        Returns:
            True if procedure is available
        """
        return self.load_procedure(name, libraries) is not None

    def searched_locations(
        self, libraries: Sequence[str] | None = None
    ) -> tuple[list[str], list[Path]]:
        """Return ``(libraries, directories)`` searched for a lookup.

        Subclasses that search external libraries override this so
        :class:`~lucille.jcl.errors.ProcedureNotFoundError` can report the
        ``JCLLIB ORDER`` libraries and concrete directories inspected.
        """
        return (list(libraries) if libraries else [], [])


class InlineProcedureLoader(ProcedureLoader):
    """
    Loader for procedures defined inline within the JCL job.

    Extracts procedures from the job's procedures list.
    """

    def __init__(self, procedures: list[Procedure]):
        """
        Initialize inline loader.

        Args:
            procedures: List of inline procedure definitions from job
        """
        self._procedures: dict[str, Procedure] = {
            proc.name.upper(): proc for proc in procedures
        }

    def load_procedure(
        self, name: str, libraries: Sequence[str] | None = None
    ) -> Procedure | None:
        """Load procedure from inline definitions"""
        return self._procedures.get(name.upper())


#: The system procedure libraries JES searches after the ``JCLLIB ORDER``
#: libraries -- and on their own when a job has no JCLLIB.  Under the
#: loader's base path they are ``<base_path>/SYS1.PROCLIB/<NAME>.jcl`` (or
#: ``sys1.proclib/``, ``SYS1/PROCLIB/``, in any case: #530).
DEFAULT_SYSTEM_PROCLIBS: tuple[str, ...] = ("SYS1.PROCLIB",)

_PROC_MEMBER_EXTENSIONS = LIBRARY_MEMBER_EXTENSIONS


def _library_procs(lib_dir: Path) -> list[str]:
    """The PROC names of the member files in *lib_dir*."""
    return [
        f.stem.upper()
        for f in sorted(lib_dir.iterdir())
        if f.is_file()
        and is_within_directory(f, lib_dir)
        and (f.suffix.lower() in _PROC_MEMBER_EXTENSIONS or not f.suffix)
    ]


#: One qualifier of a z/OS dataset name: 1-8 characters, the first a letter
#: or national character, the rest also digits or hyphens. Any case, since
#: exported source trees are often lower-case.
_QUALIFIER = re.compile(r"[A-Z@#$][A-Z0-9@#$-]{0,7}", re.IGNORECASE)

#: Longest z/OS dataset name.
_MAX_DATASET_NAME = 44


def _subfolders(folder: Path) -> list[Path]:
    """The folders in *folder*, sorted; none when it cannot be read."""
    try:
        return [child for child in sorted(folder.iterdir()) if child.is_dir()]
    except OSError:
        return []


def _first_visit(folder: Path, seen: set[Path]) -> bool:
    """Record *folder* (resolved) in *seen*; False when it was already there
    or cannot be resolved, so a symlink loop is walked once."""
    try:
        resolved = folder.resolve()
    except (OSError, RuntimeError):
        return False
    if resolved in seen:
        return False
    seen.add(resolved)
    return True


def _library_folders(base: Path) -> Iterator[tuple[str, Path]]:
    """``(library name, folder)`` for every folder under *base* that
    :func:`~lucille.jcl.utils.library_dirs` can name: each immediate subfolder
    by its own name (``MY.PROCLIB``), and each deeper folder reached through
    folders named like dataset qualifiers by their names joined with dots
    (``MY/PROCLIB`` is ``MY.PROCLIB``). Only names a dataset name can hold
    are walked: a folder whose name is no qualifier (``X.Y``, ``my_lib``,
    ``__pycache__``) is not descended, and the joined name stays within 44
    characters, so a large unrelated tree under the base is not walked."""
    stack: list[tuple[tuple[str, ...], Path]] = [((), base)]
    seen: set[Path] = set()
    while stack:
        parts, folder = stack.pop()
        for child in _subfolders(folder):
            names = (*parts, child.name)
            name = ".".join(names)
            qualifier = _QUALIFIER.fullmatch(child.name) is not None
            if parts and not (qualifier and len(name) <= _MAX_DATASET_NAME):
                continue
            yield name, child
            # A child adds at least two characters (".X").
            if (
                qualifier
                and len(name) + 2 <= _MAX_DATASET_NAME
                and _first_visit(child, seen)
            ):
                stack.append((names, child))


class JCLLIBProcedureLoader(ProcedureLoader):
    """
    Loader for procedures from external JCLLIB libraries.

    Reads procedure definitions from files in specified library directories,
    then in :data:`DEFAULT_SYSTEM_PROCLIBS`, as JES searches the JCLLIB
    libraries before the system PROCLIB. A library ``MY.PROCLIB`` is the
    folder ``<base>/MY.PROCLIB`` or, failing that, ``<base>/MY/PROCLIB``,
    each also with its names in any case (``my.proclib``)
    (:func:`~lucille.jcl.utils.library_dirs`, shared with the INCLUDE loader).
    Supports environment variable JCL_PROCLIB_PATH for base path configuration.
    With several base paths each library is looked up under every base in
    order before the next library, so the JCLLIB order still decides.
    With neither a base path nor that variable it reads no files at all: the
    process's working directory is never searched implicitly, since JCLLIB
    ORDER comes from the JCL being parsed.
    """

    def __init__(self, base_path: ProcBasePath = None):
        """
        Initialize JCLLIB loader.

        Args:
            base_path: Base directory for procedure libraries, or several
                searched in order (defaults to the JCL_PROCLIB_PATH env var;
                with neither, no library is searched)
        """
        self.base_paths: tuple[Path, ...] = proc_base_paths(base_path)
        self.base_path: Path | None = self.base_paths[0] if self.base_paths else None
        self._cache: dict[tuple[str, tuple[Any, ...]], Procedure | None] = {}

    def load_procedure(
        self, name: str, libraries: Sequence[str] | None = None
    ) -> Procedure | None:
        """
        Load procedure from JCLLIB libraries.

        Searches in order through specified libraries, then
        :data:`DEFAULT_SYSTEM_PROCLIBS`, for a file matching the procedure
        name (with or without .jcl extension).
        Uses internal caching via _cache dict.
        """
        # Create cache key
        cache_key = (name.upper(), tuple(libraries) if libraries else ())

        if cache_key in self._cache:
            return self._cache[cache_key]
        search = self._search_libraries(libraries)

        # Try each library in order
        for library in search:
            proc = self._load_from_library(name, library)
            if proc is not None:
                self._cache[cache_key] = proc
                return proc

        # Flat-directory fallback: when a base holds no library subdirectory
        # for any searched library, also check the base directory directly.
        for base in self._flat_fallback_bases(search):
            proc = self._load_from_dir(base, name)
            if proc is not None:
                self._cache[cache_key] = proc
                return proc

        self._cache[cache_key] = None
        return None

    def _search_libraries(self, libraries: Sequence[str] | None) -> list[str]:
        """The library names searched for a lookup: *libraries* in order, then
        any :data:`DEFAULT_SYSTEM_PROCLIBS` not already listed."""
        listed = list(libraries or [])
        listed_upper = {lib.upper() for lib in listed}
        return listed + [
            lib for lib in DEFAULT_SYSTEM_PROCLIBS if lib.upper() not in listed_upper
        ]

    @staticmethod
    def _base_matches_library(base: Path, library: str) -> bool:
        """True when *base* itself ends in *library* (dotted or per-qualifier)."""
        if base.name.upper() == library.upper():
            return True
        if "." in library:
            parts = library.split(".")
            if len(base.parts) >= len(parts) and [
                p.upper() for p in base.parts[-len(parts) :]
            ] == [p.upper() for p in parts]:
                return True
        return False

    @staticmethod
    def _base_has_any_library_dir(base: Path, libraries: Sequence[str]) -> bool:
        """True when *base* already contains a subdirectory for any of *libraries*."""
        return any(d.is_dir() for lib in libraries for d in library_dirs(base, lib))

    def _flat_fallback_bases(self, libraries: Sequence[str]) -> list[Path]:
        """Base directories eligible for direct flat lookup when no searched
        library subdirectory exists under them."""
        return [
            base
            for base in self.base_paths
            if any(library_dirs(base, lib) for lib in libraries)
            and not self._base_has_any_library_dir(base, libraries)
        ]

    def _base_dirs_for_library(self, base: Path, library: str) -> list[Path]:
        """The concrete directories under *base* searched for *library*.

        Tries :func:`~lucille.jcl.utils.library_dirs` first. When *base*
        already ends in *library* (e.g. ``--proc-path proclib/SYS1.PROCLIB``
        with ``JCLLIB ORDER=(SYS1.PROCLIB)``), also checks *base* directly.
        Escaping libraries (where ``library_dirs`` returns empty) never fall
        back to *base*.
        """
        dirs = library_dirs(base, library)
        if not dirs:
            return []
        if self._base_matches_library(base, library):
            return [*dirs, base]
        return dirs

    def searched_locations(
        self, libraries: Sequence[str] | None = None
    ) -> tuple[list[str], list[Path]]:
        """Return the libraries (including system defaults) and concrete
        directories this loader inspects for a lookup."""
        search_libs = self._search_libraries(libraries)
        dirs: list[Path] = []
        for library in search_libs:
            for base in self.base_paths:
                dirs.extend(self._base_dirs_for_library(base, library))
        dirs.extend(self._flat_fallback_bases(search_libs))
        return (search_libs, list(dict.fromkeys(dirs)))

    def list_all_procedures(self) -> dict[str, list[str]]:
        """Discover all available PROCs under the base paths.

        Scans every library folder a lookup can reach (see
        :func:`_library_folders`: ``MY.PROCLIB/`` and ``MY/PROCLIB/`` are both
        the library ``MY.PROCLIB``) and returns a mapping of library_name ->
        sorted list of PROC names (a library under several bases, or in both
        layouts, lists the PROCs of all of them).
        """
        found: dict[str, set[str]] = {}
        for base in self.base_paths:
            if not base.is_dir():
                continue
            for lib_name, lib_dir in _library_folders(base):
                procs = _library_procs(lib_dir)
                if procs:
                    found.setdefault(lib_name, set()).update(procs)
        return {lib: sorted(found[lib]) for lib in sorted(found)}

    def _load_from_library(self, name: str, library: str) -> Procedure | None:
        """
        Load procedure from a specific library.

        Args:
            name: Procedure name
            library: Library name/path

        Returns:
            Procedure if found, None otherwise
        """
        for base in self.base_paths:
            proc = self._load_from_base(base, name, library)
            if proc is not None:
                return proc
        return None

    def _load_from_base(self, base: Path, name: str, library: str) -> Procedure | None:
        """:meth:`_load_from_library` under one base directory, in each of
        the library's folders (:func:`~lucille.jcl.utils.library_dirs`), with
        a direct fallback to *base* when *base* already ends in *library*.

        JCLLIB ORDER comes from the JCL being parsed: an absolute or ``..``
        library must not escape the configured base directory. That is
        checked lexically, so a library the operator symlinked into
        base_path works.
        """
        for library_path in self._base_dirs_for_library(base, library):
            proc = self._load_from_dir(library_path, name)
            if proc is not None:
                return proc
        return None

    def _load_from_dir(self, library_path: Path, name: str) -> Procedure | None:
        """The procedure *name* from the library folder *library_path*."""
        if not library_path.is_dir():
            return None

        for candidate in library_member_paths(library_path, name):
            # Guard against path traversal (e.g. name="../../secret")
            if not is_within_directory(candidate, library_path):
                continue
            if candidate.exists() and candidate.is_file():
                return self._parse_procedure_file(candidate, name)

        return None

    def _parse_procedure_file(
        self, file_path: Path, proc_name: str
    ) -> Procedure | None:
        """
        Parse a procedure from a file.

        Args:
            file_path: Path to procedure file
            proc_name: Expected procedure name

        Returns:
            Procedure object
        """
        try:
            # Read the file content once using the shared encoding-fallback reader
            content = _read_file_with_fallback(
                file_path, max_bytes=MAX_LIBRARY_MEMBER_BYTES
            )
            return _build_procedure_from_content(content, proc_name)
        except (JCLSyntaxError, JCLValidationError, OSError, ValueError) as exc:
            # Parsing/reading failed - log the cause and return None so the
            # composite loader can fall through to the next candidate/loader.
            logger.warning(
                "Failed to load procedure %r from %s: %s: %s",
                proc_name,
                file_path,
                type(exc).__name__,
                exc,
            )
            return None


class CompositeProcedureLoader(ProcedureLoader):
    """
    Composite loader implementing fallback chain.

    Tries multiple loaders in sequence, returning the first successful result.
    Only successful (non-None) lookups are cached so that a procedure that
    was unavailable at first call can still be found once it becomes available.
    """

    def __init__(self, loaders: list[ProcedureLoader]):
        """
        Initialize composite loader.

        Args:
            loaders: List of loaders to try in order
        """
        self.loaders = loaders
        self._cache: dict[tuple[Any, ...], Procedure] = {}

    def load_procedure(
        self, name: str, libraries: Sequence[str] | None = None
    ) -> Procedure | None:
        """
        Load procedure using fallback chain.

        Tries each loader in order and caches the first successful result.
        """
        lib_tuple = tuple(libraries) if libraries else ()
        cache_key = (name.upper(), lib_tuple)
        if cache_key in self._cache:
            return self._cache[cache_key]

        lib_list = list(libraries) if libraries else None

        for loader in self.loaders:
            proc = loader.load_procedure(name, lib_list)
            if proc is not None:
                self._cache[cache_key] = proc  # only cache successes
                logger.debug(
                    "resolved procedure %r via %s",
                    name,
                    type(loader).__name__,
                )
                return proc

        logger.debug(
            "procedure %r not found in any loader (libraries=%s)", name, lib_list
        )
        return None  # not found — do NOT cache so retries can succeed

    def has_procedure(self, name: str, libraries: Sequence[str] | None = None) -> bool:
        """Check if any loader can provide the procedure"""
        return self.load_procedure(name, libraries) is not None

    def searched_locations(
        self, libraries: Sequence[str] | None = None
    ) -> tuple[list[str], list[Path]]:
        """Aggregate libraries and directories searched across child loaders."""
        all_libs: list[str] = list(libraries) if libraries else []
        all_dirs: list[Path] = []
        for loader in self.loaders:
            child_libs, child_dirs = loader.searched_locations(libraries)
            all_libs.extend(child_libs)
            all_dirs.extend(child_dirs)
        return (list(dict.fromkeys(all_libs)), list(dict.fromkeys(all_dirs)))


#: The origin :class:`ChainedProcLoader` records for a procedure none of its
#: loaders has, when it stands an empty one in for it.
MISSING_ORIGIN = "missing"


class ChainedProcLoader(CompositeProcedureLoader):
    """A :class:`CompositeProcedureLoader` whose loaders carry a label (where
    a procedure comes from: ``"instream"``, ``"library"``, ``"template"``,
    ...), recording in :attr:`origins` the label that served each name.

    The usual chain is in-stream (:class:`InlineProcedureLoader`), then the
    procedure libraries, then the bundled IBM templates
    (:func:`~lucille.jcl.builtin_procs.create_builtin_proc_loader`).  With
    ``missing=True`` a name no loader has is served an empty external
    procedure (origin :data:`MISSING_ORIGIN`), so one missing PROC does not
    stop the expansion of every other step; without it the lookup returns
    ``None`` as a plain composite does.

    Build one chain per expansion: the stand-in is cached like any other
    hit, and :attr:`origins` keeps the first origin of each name (whatever
    ``libraries`` the lookup named).
    """

    def __init__(
        self,
        loaders: Sequence[tuple[str, ProcedureLoader]],
        *,
        missing: bool = False,
    ) -> None:
        super().__init__([loader for _, loader in loaders])
        self.labels = [label for label, _ in loaders]
        self.missing = missing
        #: Upper-cased procedure name -> the label of the loader that served
        #: it first (or :data:`MISSING_ORIGIN`), in the order first asked.
        self.origins: dict[str, str] = {}

    def _label(self, index: int) -> str:
        """The label of ``self.loaders[index]`` (a loader appended to the
        list after construction is known by its class name)."""
        if index < len(self.labels):
            return self.labels[index]
        return type(self.loaders[index]).__name__

    def _find(
        self, name: str, libraries: list[str] | None
    ) -> tuple[str, Procedure] | None:
        for index, loader in enumerate(self.loaders):
            proc = loader.load_procedure(name, libraries)
            if proc is not None:
                return self._label(index), proc
        return None

    def load_procedure(
        self, name: str, libraries: Sequence[str] | None = None
    ) -> Procedure | None:
        """The first loader's procedure *name*, its origin recorded."""
        key = name.upper()
        cache_key = (key, tuple(libraries) if libraries else ())
        if cache_key in self._cache:
            return self._cache[cache_key]
        lib_list = list(libraries) if libraries else None
        found = self._find(name, lib_list)
        if found is not None:
            label, proc = found
            self._cache[cache_key] = proc
            self.origins.setdefault(key, label)
            logger.debug("resolved procedure %r via %s", name, label)
            return proc
        logger.debug(
            "procedure %r not found in any loader (libraries=%s)", name, lib_list
        )
        if not self.missing:
            return None
        self.origins.setdefault(key, MISSING_ORIGIN)
        stand_in = Procedure(name=key, steps=[], is_external=True)
        self._cache[cache_key] = stand_in
        return stand_in

    def has_procedure(self, name: str, libraries: Sequence[str] | None = None) -> bool:
        """Whether a real loader has *name* (never the missing stand-in); the
        probe records no origin."""
        return self._find(name, list(libraries) if libraries else None) is not None

    def names_from(self, origin: str) -> list[str]:
        """The procedure names served from *origin*, in the order first asked."""
        return [name for name, label in self.origins.items() if label == origin]


def create_default_loader(
    inline_procedures: list[Procedure],
    base_path: ProcBasePath = None,
    include_jcllib: bool = True,
    include_builtins: bool = True,
) -> ProcedureLoader:
    """
    Create a default composite loader with standard configuration.

    The chain resolves in precedence order: inline procedures first, then
    external JCLLIB procedures, then the bundled utility PROC templates for
    common IBM-supplied procedure names (IMSBATCH, DLIBATCH, DSNUPROC, ...)
    as a last-resort fallback.

    Args:
        inline_procedures: Inline procedures from job
        base_path: Base path for JCLLIB loading, or several searched in order
        include_jcllib: Whether to include JCLLIB loader in chain
        include_builtins: Whether to append the bundled utility PROC templates
            as the final fallback

    Returns:
        Configured :class:`ChainedProcLoader` (labels ``instream``,
        ``library``, ``template``)
    """
    loaders: list[tuple[str, ProcedureLoader]] = [
        ("instream", InlineProcedureLoader(inline_procedures))
    ]

    if include_jcllib:
        loaders.append(("library", JCLLIBProcedureLoader(base_path)))

    if include_builtins:
        # Imported lazily to avoid a circular import (builtin_procs imports
        # from this module).
        from .builtin_procs import create_builtin_proc_loader

        loaders.append(("template", create_builtin_proc_loader()))

    return ChainedProcLoader(loaders)


class DictProcedureLoader(ProcedureLoader):
    """Loads procedures from an in-memory dict[str, str] (proc_name -> JCL content).

    Parses each procedure lazily on first access and caches the Procedure object
    so subsequent calls are pure dict lookups.
    """

    def __init__(self, data: dict[str, str]) -> None:
        self._content: dict[str, str] = {k.upper(): v for k, v in data.items()}
        self._parsed: dict[str, Procedure] = {}

    def load_procedure(
        self, name: str, libraries: Sequence[str] | None = None
    ) -> Procedure | None:
        if not name:
            return None
        key = name.upper()
        if key in self._parsed:
            return self._parsed[key]
        content = self._content.get(key)
        if content is None:
            return None
        proc = self._parse_proc_content(content, key)
        if proc is not None:
            self._parsed[key] = proc
        return proc

    def _parse_proc_content(self, content: str, proc_name: str) -> Procedure | None:
        """Parse JCL PROC content string into a Procedure object."""
        try:
            return _build_procedure_from_content(content, proc_name)
        except (JCLSyntaxError, JCLValidationError, ValueError) as exc:
            # Parsing failed - log the cause and return None. Narrowed from a
            # bare ``except Exception`` so genuine programming errors surface.
            logger.warning(
                "Failed to parse in-memory procedure %r: %s: %s",
                proc_name,
                type(exc).__name__,
                exc,
            )
            return None
