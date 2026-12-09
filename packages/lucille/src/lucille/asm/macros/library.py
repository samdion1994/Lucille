"""Macro libraries: where macro definitions and ``COPY`` members come from.

On z/OS the assembler finds an undefined operation code's macro definition,
and every ``COPY`` member, in the SYSLIB concatenation (``SYS1.MACLIB``, the
site's macro libraries, ...). A :class:`MacroLibrary` plays that role here,
the way lucille jcl's PROC loaders and lucille cobol's copybook paths do for
those languages:

* :class:`DictMacroLibrary` serves members from a ``{name: source}`` mapping
  (what a caller holding the members in memory, such as a database, uses).
* :class:`DirectoryMacroLibrary` searches directories in order, as a SYSLIB
  concatenation does: the first directory holding the member wins.
* :class:`CompositeMacroLibrary` chains libraries, first match wins.

Member names are upper-cased, and only names that are valid HLASM symbols
(up to 63 characters of ``A-Z 0-9 @ # $ _``, not starting with a digit) are
looked up, so a name can never reach outside a search directory.
"""

from __future__ import annotations

import os
import re
from abc import ABC, abstractmethod
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path

from lucille.core.source_io import read_source

#: A member name that can be looked up: an ordinary HLASM symbol.
_MEMBER_NAME_RE = re.compile(r"^[A-Z@#$_][A-Z0-9@#$_]{0,62}$")

#: File extensions :class:`DirectoryMacroLibrary` tries, in order, after the
#: bare member name. ``.mac``/``.macro``/``.maclib`` hold macro definitions;
#: ``.cpy``/``.copy`` and ``.asm``/``.hlasm``/``.s`` hold ``COPY`` members
#: (and macros saved with an assembler extension).
DEFAULT_MEMBER_EXTENSIONS: tuple[str, ...] = (
    "",
    ".mac",
    ".macro",
    ".maclib",
    ".cpy",
    ".copy",
    ".asm",
    ".hlasm",
    ".s",
    ".txt",
)

#: Environment variable naming macro library directories, separated by
#: :data:`os.pathsep`, searched when a parser is given no library at all.
MACLIB_PATH_ENV = "HLASM_MACLIB_PATH"


def normalize_member_name(name: str) -> str | None:
    """Return the upper-cased member name, or None when it is not a symbol."""
    candidate = (name or "").strip().strip("'").upper()
    return candidate if _MEMBER_NAME_RE.match(candidate) else None


class MacroLibrary(ABC):
    """A source of macro definitions and ``COPY`` members."""

    @abstractmethod
    def load(self, name: str) -> str | None:
        """Return the source text of member ``name``, or None if absent."""

    def has_member(self, name: str) -> bool:
        """True when ``name`` is in this library."""
        return self.load(name) is not None

    def take_warnings(self) -> list[str]:
        """Return the warnings raised while loading members, and forget them."""
        return []


class DictMacroLibrary(MacroLibrary):
    """Members held in memory, keyed by member name (case-insensitive)."""

    def __init__(self, members: Mapping[str, str]) -> None:
        self._members: dict[str, str] = {}
        for name, text in members.items():
            key = normalize_member_name(name)
            if key is not None and text is not None:
                self._members.setdefault(key, text)

    def load(self, name: str) -> str | None:
        key = normalize_member_name(name)
        return self._members.get(key) if key else None

    def __len__(self) -> int:
        return len(self._members)


class DirectoryMacroLibrary(MacroLibrary):
    """Members stored as files in one or more directories (a concatenation).

    A member ``MYMAC`` is the file ``MYMAC`` or ``MYMAC.<ext>`` for each of
    ``extensions``, matched case-insensitively; the first directory holding
    it wins. Directory listings are read once and cached. Each member's code
    page is detected (BOM, UTF-8, EBCDIC, ...) as for any other source read,
    unless ``encoding`` (given to this constructor; ``parse_hlasm``'s
    ``macro_paths`` and ``--macro-path`` always detect) names one. Decode
    warnings are kept for :meth:`take_warnings`, once per member file between
    two calls of it.
    """

    def __init__(
        self,
        paths: Iterable[str | os.PathLike[str]],
        extensions: Sequence[str] = DEFAULT_MEMBER_EXTENSIONS,
        encoding: str | None = None,
    ) -> None:
        self._paths = [Path(p) for p in paths]
        self._extensions = tuple(e.lower() for e in extensions)
        self._encoding = encoding
        self._index: list[dict[str, Path]] | None = None
        self._warnings: list[str] = []
        self._warned: set[Path] = set()

    @property
    def paths(self) -> list[Path]:
        return list(self._paths)

    def _build_index(self) -> list[dict[str, Path]]:
        """Map each directory's member names to the file that holds them."""
        index: list[dict[str, Path]] = []
        for directory in self._paths:
            members: dict[str, Path] = {}
            try:
                entries = sorted(directory.iterdir())
            except OSError:
                index.append(members)
                continue
            for entry in entries:
                if not entry.is_file():
                    continue
                lower = entry.name.lower()
                for ext in self._extensions:
                    if ext and not lower.endswith(ext):
                        continue
                    stem = (
                        entry.name[: len(entry.name) - len(ext)] if ext else entry.name
                    )
                    if not ext and "." in stem:
                        continue
                    key = normalize_member_name(stem)
                    if key is not None:
                        # Earlier extensions in the list win within a directory.
                        rank = self._extensions.index(ext)
                        current = members.get(key)
                        if current is None or rank < self._rank(current):
                            members[key] = entry
                    break
            index.append(members)
        return index

    def member_files(self) -> list[Path]:
        """Every file a member name can load from, in directory order: what
        a change to the library could change (other files never load)."""
        if self._index is None:
            self._index = self._build_index()
        return [path for members in self._index for path in members.values()]

    def _rank(self, path: Path) -> int:
        lower = path.name.lower()
        for i, ext in enumerate(self._extensions):
            if ext and lower.endswith(ext):
                return i
        return (
            self._extensions.index("")
            if "" in self._extensions
            else len(self._extensions)
        )

    def load(self, name: str) -> str | None:
        key = normalize_member_name(name)
        if key is None:
            return None
        if self._index is None:
            self._index = self._build_index()
        for members in self._index:
            path = members.get(key)
            if path is None:
                continue
            found: list[str] = []
            try:
                text = read_source(path, encoding=self._encoding, warnings=found)
            except OSError:
                continue
            if found and path not in self._warned:
                self._warned.add(path)
                self._warnings.extend(f"macro member {path.name}: {w}" for w in found)
            return text
        return None

    def take_warnings(self) -> list[str]:
        """Return the decode warnings of members loaded so far, and forget them."""
        taken, self._warnings = self._warnings, []
        self._warned.clear()
        return taken


class CompositeMacroLibrary(MacroLibrary):
    """Several libraries searched in order; the first match wins."""

    def __init__(self, libraries: Iterable[MacroLibrary]) -> None:
        self._libraries = list(libraries)

    def load(self, name: str) -> str | None:
        for library in self._libraries:
            text = library.load(name)
            if text is not None:
                return text
        return None

    def take_warnings(self) -> list[str]:
        """Return every library's pending warnings, in search order."""
        return [w for library in self._libraries for w in library.take_warnings()]


def library_from_env() -> MacroLibrary | None:
    """Return a :class:`DirectoryMacroLibrary` over ``$HLASM_MACLIB_PATH``."""
    value = os.environ.get(MACLIB_PATH_ENV, "")
    paths = [p for p in value.split(os.pathsep) if p.strip()]
    return DirectoryMacroLibrary(paths) if paths else None


__all__ = [
    "DEFAULT_MEMBER_EXTENSIONS",
    "MACLIB_PATH_ENV",
    "CompositeMacroLibrary",
    "DictMacroLibrary",
    "DirectoryMacroLibrary",
    "MacroLibrary",
    "library_from_env",
    "normalize_member_name",
]
