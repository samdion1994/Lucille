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
  a new file that would now win the search, or a deleted one all show. A
  file the search cannot reach is left out: the farther namesakes of a
  member the program's nearest file certainly answers
  (``CopybookFiles.fingerprint``).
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
import re
from collections.abc import Iterable, Iterator, MutableMapping, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from lucille.cobol import api as cobol_api
from lucille.core import preprocessors
from lucille.core.tracing import TRACE
from lucille.scan import timing
from lucille.scan.discover import decode

logger = logging.getLogger(__name__)

#: Marks a member a program's COPY qualifies with a library (``COPY X OF
#: LIB``) in its reads: the search then starts in the folders named like the
#: library, so its nearest namesake shadows nothing.
#: (Every mark starts with a NUL, which no file name holds, so no member
#: name, quoted or not, is taken for one.)
QUALIFIED = "\0OF:"

#: Marks, in a program's reads and in the member lists of copybooks, a word
#: a COPY ... REPLACING writes (casefolded): the replacing rewrites the COPYs
#: of the member's text, so a nested COPY may name a member no file spells,
#: one of the words its BY texts write. ``REPLACING:*`` when the rewrite
#: cannot be bounded so (:func:`replacing_marks`).
REPLACING = "\0REPLACING:"
_ANY_REWRITE = "*"
_WORD = re.compile(r"[\w@#$-]+")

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


def content_sha(path: str, sha: str, tag: str | None = None) -> str:
    """*sha*, the hash of the bytes of *path*, as what a COPY of it reads:
    folded with the fingerprint of the preprocessors that apply to it, and
    its path (a hook is given the path, so one content may read differently
    in two places). Unchanged when none applies. *tag* is that fingerprint
    when the caller already has it (one per folder)."""
    if not sha:
        return sha
    if tag is None:
        tag = preprocessors.fingerprint(os.path.dirname(os.path.abspath(path)))
    if not tag:
        return sha
    mixed = f"{sha}:{tag}:{os.path.abspath(path)}"
    return hashlib.sha256(mixed.encode()).hexdigest()


class CopybookFiles:
    """Every file a COPY could resolve to in *dirs*, and the members each one
    names in turn. *known* gives the hash of files already read. *shared*,
    when given, is a ``members_by_sha`` other lookups share (a scan's
    workers): a member list one of them read is taken from it, and one this
    lookup reads is put back, so each copybook's text is parsed once per
    scan instead of once per worker. The lists are pure functions of the
    file's content, and containment is still checked before a hit is used."""

    def __init__(
        self,
        dirs: Sequence[str],
        known: dict[str, str],
        shared: MutableMapping[str, list[str]] | None = None,
    ) -> None:
        self.shared = shared
        self.dirs = list(dirs)
        self._keys = [os.path.join(file_key(d), "") for d in self.dirs]
        # the preprocessor fingerprint is per folder: 2,324 copybooks in one
        # folder stamped the same config, module and dependency 2,324 times
        tags: dict[str, str] = {}
        self._sha: dict[str, str] = {}
        for path, sha in known.items():
            folder = os.path.dirname(os.path.abspath(path))
            if folder not in tags:
                tags[folder] = preprocessors.fingerprint(folder)
            self._sha[path] = content_sha(path, sha, tags[folder])
        self._nested: dict[str, list[str]] = {}
        #: The members a file of this content names (sha256 -> names): kept
        #: in the scan database, so a rebuild parses only changed members.
        self.members_by_sha: dict[str, list[str]] = {}
        #: The hashes of the files this lookup read members of, in the order
        #: they were read: what ``used_members`` keeps for the next scan.
        self._used: list[str] = []
        self._used_set: set[str] = set()
        self._order_keys: dict[tuple[str, ...], list[str]] = {}
        #: (member, file) -> whether the file shadows the member's farther
        #: namesakes (``cobol_api.shadows_namesakes``), once per scan.
        self._shadows: dict[tuple[str, str], bool] = {}
        #: While one lookup runs (building the index, one ``fingerprint``):
        #: each path's canonical spelling (None: it cannot be resolved) and
        #: what ``_resolve_contained`` answered for it. A program's members
        #: are checked several times over (candidates, hash, nested members),
        #: and resolve() is a system call per path component. Between
        #: lookups nothing is kept: a file swapped for an escaping symlink
        #: after the index was built is still refused (TOCTOU).
        self._real: dict[str, Path | None] | None = None
        self._contained: dict[str, Path | None] | None = None
        self._anchors: dict[str, set[Path]] = {}
        self._index: dict[str, set[tuple[str, Path]]] = {}
        #: The keys (``_names``) of the files the index leaves out for
        #: resolving outside their own directory, and whether a whole
        #: subdirectory was: the expander takes a link landing in any
        #: configured directory, so such a file may answer a member first.
        self._escaping: set[str] = set()
        self._escaping_dir = False
        with self._memo():
            for directory in self.dirs:
                anchor = Path(directory)
                for sub in [directory, *_subdirs(directory)]:
                    if not self._within(Path(sub), anchor):
                        self._escaping_dir = True
                        continue
                    for path in _files_in(sub):
                        if not self._within(Path(path), anchor):
                            self._escaping.update(_names(path))
                            continue
                        key = file_key(path)
                        self._anchors.setdefault(key, set()).add(anchor)
                        for name in _names(path):
                            self._index.setdefault(name, set()).add((key, anchor))

    @contextmanager
    def _memo(self) -> Iterator[None]:
        """Resolve each path once until the block ends (see ``_real``)."""
        if self._real is not None:  # already inside one
            yield
            return
        self._real, self._contained = {}, {}
        try:
            yield
        finally:
            self._real = self._contained = None

    def _candidates(self, member: str) -> set[str]:
        member = member.strip().strip("'\"")
        if not member:
            return set()
        if not any(ch in member for ch in "/\\") and member not in (".", ".."):
            return {
                key
                for key, anchor in self._index.get(member.casefold(), ())
                if self._within(Path(key), anchor)
            }
        found: set[str] = set()
        for directory in self.dirs:
            anchor = Path(directory)
            target = anchor / member
            if not self._within(target, anchor) or not self._within(
                target.parent, anchor
            ):
                continue
            want = target.name.casefold()
            for path in _files_in(target.parent):
                if want in _names(path) and self._within(Path(path), anchor):
                    key = file_key(path)
                    anchors = self._anchors.setdefault(key, set())
                    if anchor not in anchors:
                        anchors.add(anchor)
                        if self._contained is not None:
                            # judged again, against the anchors it now has
                            self._contained.pop(key, None)
                    found.add(key)
        return found

    def _resolved(self, path: str | Path) -> Path | None:
        """*path* resolved (once per ``_memo`` block); None when it cannot be
        (a symlink loop raises RuntimeError on Python 3.11 and 3.12).

        ``os.path.realpath`` is what ``Path.resolve`` calls in 3.15, without
        the ``Path`` wrapper: 0.94s → 0.61s over 200 programs' fingerprints."""
        key = str(path)
        if self._real is not None and key in self._real:
            return self._real[key]
        try:
            real: Path | None = Path(os.path.realpath(key))
        except (OSError, RuntimeError, ValueError):
            real = None
        if self._real is not None:
            self._real[key] = real
        return real

    def _within(self, path: str | Path, anchor: str | Path) -> bool:
        """``lucille.core.paths.is_within_directory``, each path resolved once
        per ``_memo`` block."""
        real, base = self._resolved(path), self._resolved(anchor)
        return real is not None and base is not None and real.is_relative_to(base)

    def _resolve_contained(self, path: str) -> Path | None:
        """Return *path*'s resolved canonical path when it still lies within its
        originating configured directory."""
        if self._contained is not None and path in self._contained:
            return self._contained[path]
        anchors = self._anchors.get(path)
        check = tuple(anchors) if anchors else tuple(Path(d) for d in self.dirs)
        found = next(
            (self._resolved(path) for anchor in check if self._within(path, anchor)),
            None,
        )
        if self._contained is not None:
            self._contained[path] = found
        return found

    def _checked(self, path: str) -> Path | None:
        """*path* resolved for a read, when it still lies within its
        directory. Resolved again just before the read, the file and its
        directory, past the memo: either swapped for an escaping link since
        the memoized check, the file is refused."""
        if self._resolve_contained(path) is None:
            return None
        resolved = _resolve_now(Path(path))
        if resolved is None:
            return None
        anchors = self._anchors.get(path) or {Path(d) for d in self.dirs}
        if not any(
            base is not None and resolved.is_relative_to(base)
            for base in map(_resolve_now, anchors)
        ):
            return None
        return resolved

    def _read(self, path: str) -> bytes | None:
        resolved = self._checked(path)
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
            found = "" if data is None else hashlib.sha256(data).hexdigest()
            self._sha[path] = content_sha(path, found)
        return self._sha[path]

    def nested(self, path: str) -> list[str]:
        if self._resolve_contained(path) is None:
            return []
        if path not in self._nested:
            sha = self.sha(path)
            found = self.members_by_sha.get(sha) if sha else None
            if found is None and sha and self.shared is not None:
                found = self.shared.get(sha)
            if found is None:
                data = self._read(path)
                failed = preprocessors.failures()
                if data is None:
                    found = []
                else:
                    label = os.path.basename(path)
                    logger.log(TRACE, "reading copybook %s", label)
                    if logger.isEnabledFor(TRACE):
                        timing.flush()
                    with timing.working(f"reading copybook {label}"):
                        found = members(decode(data, path), path)
                # a list read while a hook failed is not kept: the next scan
                # reads the member again (the hook may work by then)
                if sha and preprocessors.failures() == failed:
                    self.members_by_sha[sha] = found
                    if self.shared is not None:
                        self.shared[sha] = found
            elif found is not None and sha:
                # a shared hit: keep it local too, so used_members keeps it
                self.members_by_sha[sha] = found
            self._nested[path] = found
            if sha and sha not in self._used_set:
                self._used_set.add(sha)
                self._used.append(sha)
        return self._nested[path]

    def used_members(self) -> dict[str, list[str]]:
        """``members_by_sha`` for the files this scan looked into: what the
        next scan's ``members_by_sha`` starts from."""
        return {
            sha: self.members_by_sha[sha]
            for sha in self._used
            if sha in self.members_by_sha
        }

    def merge_members(self, members: dict[str, list[str]]) -> None:
        """Take the member lists a worker read (``used_members`` of its own
        lookup) into this one, so ``used_members`` keeps them for the next
        scan."""
        for sha, names in members.items():
            self.members_by_sha[sha] = names
            if sha not in self._used_set:
                self._used_set.add(sha)
                self._used.append(sha)

    def _keys_for(self, order: Sequence[str]) -> list[str]:
        key = tuple(order)
        if key not in self._order_keys:
            self._order_keys[key] = [os.path.join(file_key(d), "") for d in order]
        return self._order_keys[key]

    def fingerprint(
        self,
        names: Iterable[str],
        order: Sequence[str] | None = None,
        origin: str | None = None,
    ) -> str:
        """The fingerprint of what a program whose COPY statements name the
        members *names* can read: for each member, the files it could
        resolve to in the program's search *order* of the directories
        (default: as given; ``lucille.scan.nearest`` puts each program's
        nearest first), so a file that newly shadows another shows, and
        their hashes. The directory list itself is left out: a directory
        holding none of the program's members cannot change its extraction.
        Only whether there are copybook directories at all counts, since
        that decides whether COPY members are expanded.

        A member the program (*origin*) names itself, with no library
        (*names* marks the others with :data:`QUALIFIED`) and no file of
        the closure naming it too, keeps only its nearest files when the
        first of them certainly answers it (``shadows_namesakes``): the
        farther namesakes, which the search never reaches, stay out, so
        editing another application's copy of the member leaves the
        program alone. A nested COPY is searched with the files being
        expanded left out, so its member keeps every file. A COPY ...
        REPLACING anywhere in the closure (marked :data:`REPLACING`) can
        turn a nested COPY into one naming a word its BY texts write: a
        member so written keeps every file (every member, for a rewrite
        :func:`replacing_marks` cannot bound)."""
        keys = self._keys if order is None else self._keys_for(order)
        listed = list(names)
        qualified = {n[len(QUALIFIED) :] for n in listed if n.startswith(QUALIFIED)}
        top = [n for n in listed if not n.startswith((QUALIFIED, REPLACING))]
        with self._memo():
            whole = _Closure(self, keys, top)
            written = whole.rewrites | _marked(listed)
            if _ANY_REWRITE in written:
                return whole.digest()
            narrow = {
                member
                for member, found in whole.found.items()
                if member not in qualified
                and member not in whole.nested
                and _bare(member).casefold() not in written
                and self._shadowed(member, found, whole, origin)
            }
            if not narrow:
                return whole.digest()
            return _Closure(self, keys, top, narrow, whole.found).digest()

    def _shadowed(
        self, member: str, found: list[str], walk: _Closure, origin: str | None
    ) -> bool:
        """Whether *member*'s first file *found* certainly answers it, so
        its namesakes in farther folders can be left out."""
        if len(found) < 2:
            return False  # nothing farther
        first = found[0]
        rank = walk.rank(first)
        if rank >= len(walk.keys) or walk.rank(found[-1]) == rank:
            return False  # outside every folder, or nothing farther
        if os.path.join(os.path.dirname(first), "") != walk.keys[rank]:
            return False  # in a subfolder: not where the search probes
        if origin is not None and file_key(origin) == first:
            return False  # the program itself, which the search passes
        if self._escaping_dir or _bare(member).casefold() in self._escaping:
            return False  # a link the index leaves out may answer it first
        key = (_bare(member), first)
        if key not in self._shadows:
            # it opens the file: the path checked just before, as a read
            # (a link named otherwise than the member shadows nothing)
            checked = self._checked(first)
            self._shadows[key] = checked is not None and cobol_api.shadows_namesakes(
                key[0], str(checked)
            )
        return self._shadows[key]


def _resolve_now(path: Path) -> Path | None:
    """*path* resolved, past any memo; None when it cannot be."""
    try:
        return path.resolve()
    except (OSError, RuntimeError, ValueError):
        return None


def _bare(member: str) -> str:
    return member.strip().strip("'\"")


def _marked(names: Iterable[str]) -> set[str]:
    """The words *names* marks with :data:`REPLACING`."""
    return {n[len(REPLACING) :] for n in names if n.startswith(REPLACING)}


def replacing_marks(stmts: Iterable[Any]) -> list[str]:
    """The :data:`REPLACING` marks for the COPY statements *stmts*: each
    word their BY texts write. With ALL (whole text words replaced), any
    word of the rewritten text was there before or comes from a BY text.
    A LEADING or TRAILING replacing makes new words out of parts, and a BY
    text writing COPY or INCLUDE makes new statements: ``REPLACING:*``."""
    words: set[str] = set()
    for stmt in stmts:
        for clause in stmt.replacing_clauses or ():
            found = {w.casefold() for w in _WORD.findall(clause.replace_text)}
            if clause.mode.upper() != "ALL" or found & {"copy", "include"}:
                return [REPLACING + _ANY_REWRITE]
            words |= found
    return sorted(REPLACING + w for w in words)


class _Closure:
    """The files a program's members could resolve to (each member's, in
    search order), followed through the members those files name; the
    members of *narrow* keep only their nearest files; *known* holds the
    members' files an earlier walk over the same keys found."""

    def __init__(
        self,
        files: CopybookFiles,
        keys: Sequence[str],
        names: Iterable[str],
        narrow: set[str] | frozenset[str] = frozenset(),
        known: dict[str, list[str]] | None = None,
    ) -> None:
        self.files, self.keys = files, keys
        #: member -> its files, nearest first
        self.found: dict[str, list[str]] = {}
        #: the members a file of the closure names
        self.nested: set[str] = set()
        #: the words the COPY ... REPLACING of its files write (``_marked``)
        self.rewrites: set[str] = set()
        self.seen: set[str] = set()
        todo = list(names)
        while todo:
            member = todo.pop()
            if member in self.found:
                continue
            if known is not None and member in known:
                found = known[member]
            else:
                found = sorted(files._candidates(member), key=self._searched)
            if member in narrow:
                found = [p for p in found if self.rank(p) == self.rank(found[0])]
            self.found[member] = found
            for path in found:
                if path not in self.seen:
                    self.seen.add(path)
                    names = files.nested(path)
                    inner = [n for n in names if not n.startswith(REPLACING)]
                    self.rewrites |= _marked(names)
                    self.nested.update(inner)
                    todo.extend(inner)

    def rank(self, path: str) -> int:
        """Where the search meets *path*: its directory's place."""
        for rank, directory in enumerate(self.keys):
            if path.startswith(directory):
                return rank
        return len(self.keys)

    def _searched(self, path: str) -> tuple[int, str]:
        return self.rank(path), path

    def digest(self) -> str:
        parts = [f"expand:{bool(self.files.dirs)}"]
        parts += [
            f"member:{member}=" + "|".join(found)
            for member, found in self.found.items()
            if found
        ]
        return digest(parts + [f"{p}={self.files.sha(p)}" for p in self.seen])


def members(text: str, rel: str) -> list[str]:
    """The member names the COPY and EXEC SQL INCLUDE statements of *text*
    name, as written: every branch of a ``>>IF``, active or not, as a nested
    member inherits compiler symbols its includer defines, which this text
    alone does not show (a fingerprint may name too much, never too little).
    The words its COPY ... REPLACING statements write follow, marked
    (:func:`replacing_marks`)."""
    try:
        stmts = cobol_api.extract_copy_statements(text, rel, sql_include=True)
    except Exception:  # an unreadable member names nothing
        logger.debug("cannot read COPY statements of %s", rel, exc_info=True)
        return []
    return [s.member_name for s in stmts if s.member_name] + replacing_marks(stmts)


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
