"""What else a file's extraction reads, fingerprinted for ``--incremental``.

A stored extraction is reused only while its file's content and this
fingerprint are unchanged, so the fingerprint must cover every file the
extraction could read, found or not:

* A COBOL program reads the members its COPY and EXEC SQL INCLUDE
  statements resolve to, nested ones included. The resolver probes the
  copybook directories (and their library subdirectories) for the member
  name bare or with any configured extension, so a member may be a ``.cpy``
  file, a ``.cbl`` file or an extensionless one, scanned or not. The
  fingerprint covers every file such a probe could find for each member the
  program names, followed through the members those files name, so an edit,
  a new file that would now win the search, or a deleted one all show.
* A JCL job or PROC reads the PROC members its expansion looks up (the
  nearest of each name; ``lucille.scan.runner._jcl_context``), and the
  INCLUDE members and PROCs under ``$JCL_PROCLIB_PATH`` when that is set.
* An assembler program reads the macro and COPY members under
  ``$HLASM_MACLIB_PATH`` when that is set.
* PL/I, a copybook and a definition member read only their own text
  (``%INCLUDE`` and COPY names become rows; nothing is expanded).
"""

from __future__ import annotations

import hashlib
import logging
import os
from collections.abc import Iterable, Sequence
from pathlib import Path

from lucille.cobol import api as cobol_api
from lucille.core.paths import is_within_directory
from lucille.scan.discover import decode

logger = logging.getLogger(__name__)

JCL_LIBRARY_ENV = "JCL_PROCLIB_PATH"
ASM_LIBRARY_ENV = "HLASM_MACLIB_PATH"


def digest(parts: Iterable[str]) -> str:
    return hashlib.sha256("\n".join(sorted(parts)).encode()).hexdigest()


def file_key(path: str | Path) -> str:
    """One spelling per file, to match the scanned files' hashes."""
    return os.path.normcase(os.path.abspath(path))


def _files_in(directory: str | Path) -> list[str]:
    try:
        with os.scandir(directory) as entries:
            return [e.path for e in entries if e.is_file()]
    except OSError:
        return []


def _subdirs(directory: str | Path) -> list[str]:
    try:
        with os.scandir(directory) as entries:
            return [e.path for e in entries if e.is_dir()]
    except OSError:
        return []


def _names(path: str) -> list[str]:
    """The keys a probe for a member could find *path* under: its file name
    and its name without the extension, case-folded."""
    name = os.path.basename(path).casefold()
    stem, _ext = os.path.splitext(name)
    return [name, stem] if stem and stem != name else [name]


class CopybookFiles:
    """Every file a COPY could resolve to in *dirs*, and the members each one
    names in turn. *known* gives the hash of files already read."""

    def __init__(self, dirs: Sequence[str], known: dict[str, str]) -> None:
        self.dirs = list(dirs)
        self._keys = [os.path.join(file_key(d), "") for d in self.dirs]
        self._sha = dict(known)
        self._nested: dict[str, list[str]] = {}
        #: The members a file of this content names (sha256 -> names): kept
        #: in the scan database, so a rebuild parses only changed members.
        self.members_by_sha: dict[str, list[str]] = {}
        self._order_keys: dict[tuple[str, ...], list[str]] = {}
        self._anchors: dict[str, set[Path]] = {}
        self._index: dict[str, set[tuple[str, Path]]] = {}
        for directory in self.dirs:
            anchor = Path(directory)
            for sub in [directory, *_subdirs(directory)]:
                if not is_within_directory(Path(sub), anchor):
                    continue
                for path in _files_in(sub):
                    if not is_within_directory(Path(path), anchor):
                        continue
                    key = file_key(path)
                    self._anchors.setdefault(key, set()).add(anchor)
                    for name in _names(path):
                        self._index.setdefault(name, set()).add((key, anchor))

    def _candidates(self, member: str) -> set[str]:
        member = member.strip().strip("'\"")
        if not member:
            return set()
        if not any(ch in member for ch in "/\\") and member not in (".", ".."):
            return {
                key
                for key, anchor in self._index.get(member.casefold(), ())
                if is_within_directory(Path(key), anchor)
            }
        found: set[str] = set()
        for directory in self.dirs:
            anchor = Path(directory)
            target = anchor / member
            if not is_within_directory(target, anchor) or not is_within_directory(
                target.parent, anchor
            ):
                continue
            want = target.name.casefold()
            for path in _files_in(target.parent):
                if want in _names(path) and is_within_directory(Path(path), anchor):
                    key = file_key(path)
                    self._anchors.setdefault(key, set()).add(anchor)
                    found.add(key)
        return found

    def _resolve_contained(self, path: str) -> Path | None:
        """Return *path*'s resolved canonical path when it still lies within its
        originating configured directory."""
        anchors = self._anchors.get(path)
        check_anchors = tuple(anchors) if anchors else tuple(Path(d) for d in self.dirs)
        candidate = Path(path)
        for anchor in check_anchors:
            if not is_within_directory(candidate, anchor):
                continue
            try:
                resolved = candidate.resolve()
                if resolved.is_relative_to(anchor.resolve()):
                    return resolved
            except (OSError, RuntimeError, ValueError):
                return None
        return None

    def _read(self, path: str) -> bytes | None:
        resolved = self._resolve_contained(path)
        if resolved is None:
            return None
        try:
            return resolved.read_bytes()
        except OSError:
            return None

    def sha(self, path: str) -> str:
        if self._resolve_contained(path) is None:
            return ""
        if path not in self._sha:
            data = self._read(path)
            self._sha[path] = "" if data is None else hashlib.sha256(data).hexdigest()
        return self._sha[path]

    def nested(self, path: str) -> list[str]:
        if self._resolve_contained(path) is None:
            return []
        if path not in self._nested:
            sha = self.sha(path)
            found = self.members_by_sha.get(sha) if sha else None
            if found is None:
                data = self._read(path)
                found = [] if data is None else members(decode(data), path)
                if sha:
                    self.members_by_sha[sha] = found
            self._nested[path] = found
        return self._nested[path]

    def used_members(self) -> dict[str, list[str]]:
        """``members_by_sha`` for the files this scan looked into: what the
        next scan's ``members_by_sha`` starts from."""
        return {
            sha: self.members_by_sha[sha]
            for path in self._nested
            if (sha := self._sha.get(path)) and sha in self.members_by_sha
        }

    def _keys_for(self, order: Sequence[str]) -> list[str]:
        key = tuple(order)
        if key not in self._order_keys:
            self._order_keys[key] = [os.path.join(file_key(d), "") for d in order]
        return self._order_keys[key]

    def fingerprint(
        self, names: Iterable[str], order: Sequence[str] | None = None
    ) -> str:
        """The fingerprint of what a program whose COPY statements name the
        members *names* can read: for each member, the files it could
        resolve to in the program's search *order* of the directories
        (default: as given; ``lucille.scan.nearest`` puts each program's
        nearest first), so a file that newly shadows another shows, and
        their hashes. The directory list itself is left out: a directory
        holding none of the program's members cannot change its extraction.
        Only whether there are copybook directories at all counts, since
        that decides whether COPY members are expanded."""
        keys = self._keys if order is None else self._keys_for(order)

        def searched(path: str) -> tuple[int, str]:
            # Where the search meets *path*: its directory's place, then path.
            for rank, directory in enumerate(keys):
                if path.startswith(directory):
                    return rank, path
            return len(keys), path

        seen: set[str] = set()
        parts = [f"expand:{bool(self.dirs)}"]
        todo = list(names)
        done: set[str] = set()
        while todo:
            member = todo.pop()
            if member in done:
                continue
            done.add(member)
            found = sorted(self._candidates(member), key=searched)
            if found:
                parts.append(f"member:{member}=" + "|".join(found))
            for path in found:
                if path not in seen:
                    seen.add(path)
                    todo.extend(self.nested(path))
        return digest(parts + [f"{p}={self.sha(p)}" for p in seen])


def members(text: str, rel: str) -> list[str]:
    """The member names the COPY and EXEC SQL INCLUDE statements of *text*
    name, as written: every branch of a ``>>IF``, active or not, as a nested
    member inherits compiler symbols its includer defines, which this text
    alone does not show (a fingerprint may name too much, never too little)."""
    try:
        stmts = cobol_api.extract_copy_statements(text, rel, sql_include=True)
    except Exception:  # an unreadable member names nothing
        logger.debug("cannot read COPY statements of %s", rel, exc_info=True)
        return []
    return [s.member_name for s in stmts if s.member_name]


def library_fingerprint(env: str, *, several: bool, recursive: bool) -> str:
    """The fingerprint of the library directory the environment variable
    *env* names (with *several*, the directories it lists, separated by
    ``os.pathsep``): every file and its hash; empty when it is unset."""
    value = os.environ.get(env, "")
    dirs = [d for d in (value.split(os.pathsep) if several else [value]) if d.strip()]
    if not dirs:
        return ""
    return digest([f"{env}={value}", directories_fingerprint(dirs, recursive)])


def directories_fingerprint(dirs: Iterable[str], recursive: bool = False) -> str:
    """Every file in *dirs* (and below them, with *recursive*) with its hash:
    whatever a library lookup there could load, scanned or not."""
    paths: list[str] = []
    for directory in dirs:
        paths.extend(
            [os.path.join(top, f) for top, _d, fs in os.walk(directory) for f in fs]
            if recursive
            else _files_in(directory)
        )
    return files_fingerprint(paths)


def files_fingerprint(paths: Iterable[str | Path], base: str | None = None) -> str:
    """Each of *paths* with its hash. With *base*, paths are spelled
    relative to it, so a moved checkout keeps its value."""
    parts: list[str] = []
    for path in sorted(str(p) for p in paths):
        try:
            sha = hashlib.sha256(Path(path).read_bytes()).hexdigest()
        except OSError:
            sha = ""
        name = os.path.relpath(path, base) if base else path
        parts.append(f"{name}={sha}")
    return digest(parts)
