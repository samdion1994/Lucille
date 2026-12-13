"""Resolve each connection's target name to a scanned file, or classify it."""

from __future__ import annotations

from collections.abc import Iterable

from lucille.jcl import api as jcl_api
from lucille.scan.model import (
    BUILTIN_PROC,
    EXTERNAL,
    NESTED_PROGRAM,
    READS_TABLE,
    RESOLVED,
    SPECULATIVE,
    SYSTEM,
    UNRESOLVED,
    USES_VIEW,
    WRITES_TABLE,
    Connection,
    ScannedFile,
)
from lucille.scan.nearest import SAME_FILE, nearest_files
from lucille.scan.systems import (
    PRECOMPILER_COPYBOOKS,
    REXX_SYSTEM_ROUTINES,
    copybook_system_type,
    listed_system_type,
    proc_system_type,
    system_prefix,
    system_type,
    table_system_type,
)

#: Which scanned files a target kind may resolve to by their names, by file
#: kind. The other target kinds resolve to what a file ``defines``.
_TARGETS: dict[str, frozenset[str]] = {
    "program": frozenset({"program"}),
    "copybook": frozenset({"copybook"}),
    "proc": frozenset({"proc"}),
    "include": frozenset({"proc", "member", "job"}),
    "exec": frozenset({"exec"}),
    "job": frozenset({"job"}),
}

#: Target kinds a repository need not define: a table, CICS file, IMS
#: database or segment no scanned member defines lives in the installation
#: (its catalog, CSD or DBD library), as the backend counts them. A missing
#: program, copybook, PROC, exec or job stays unresolved: it is a gap.
_EXTERNAL_KINDS = frozenset(
    {"table", "view", "cics_file", "dbd", "ims_segment", "transaction"}
)

Index = dict[str, dict[str, list[str]]]


def _add(index: Index, kind: str, name: str, path: str) -> None:
    paths = index.setdefault(kind, {}).setdefault(name, [])
    if path not in paths:
        paths.append(path)


def _index_kind(target_kind: str, scanned: ScannedFile, position: int) -> str:
    """Where *scanned*'s name at *position* goes: a PROC label other than the
    member name under ``proc:label``, an assembler macro or COPY member
    under ``copybook:asm`` (only assembler source reaches it)."""
    if target_kind == "proc" and position:
        return "proc:label"
    if target_kind == "copybook" and scanned.language == "asm":
        return "copybook:asm"
    if target_kind == "copybook" and scanned.language == "pl1":
        return "copybook:pl1"
    return target_kind


def build_index(files: Iterable[ScannedFile]) -> Index:
    """``{target kind: {name: [paths]}}`` over the scanned files. A PROC
    member's further names (a PROC statement label other than its member
    name) go under ``proc:label``: a procedure library finds a PROC by
    member name, so a label answers only where no member has the name. An
    assembler copybook (a ``.mac`` member) goes under ``copybook:asm``, so a
    COBOL COPY never resolves to it; a PL/I include member (``.inc``) under
    ``copybook:pl1``, likewise."""
    index: Index = {kind: {} for kind in _TARGETS}
    for scanned in files:
        for target_kind, file_kinds in _TARGETS.items():
            if scanned.kind in file_kinds:
                names = scanned.names or (scanned.name,)
                for position, name in enumerate(names):
                    _add(
                        index,
                        _index_kind(target_kind, scanned, position),
                        name,
                        scanned.path,
                    )
        for target_kind, names in scanned.defines.items():
            for name in names:
                _add(index, target_kind, name, scanned.path)
                if target_kind == "mapset" and scanned.kind == "bms":
                    # A BMS source, not a CSD's DEFINE MAPSET: what a COPY of
                    # its symbolic map (named after the mapset) resolves to.
                    _add(index, "bms_mapset", name, scanned.path)
                if target_kind in ("table", "view") and "." in name:
                    _add(
                        index,
                        f"{target_kind}:last",
                        name.rsplit(".", 1)[1],
                        scanned.path,
                    )
    return index


def _table_candidates(index: Index, kind: str, name: str) -> list[str]:
    """A table or view: the same name, else (one side unqualified) the same
    last qualifier."""
    found = index.get(kind, {}).get(name)
    if found:
        return found
    if "." in name:
        return index.get(kind, {}).get(name.rsplit(".", 1)[1], [])
    return index.get(f"{kind}:last", {}).get(name, [])


def _programs(index: Index, name: str) -> list[str]:
    """Programs (COBOL, PL/I, assembler) by name; an assembler CSECT answers
    only when nothing else has the name, since CSECT names are often
    generic."""
    return index["program"].get(name) or index.get("csect", {}).get(name, [])


def _copybook_members(index: Index, name: str, language: str | None) -> list[str]:
    """The copybook members named *name* that *language* source can COPY:
    assembler source its macro library first, then the other members;
    anything else never an assembler member."""
    found = index["copybook"].get(name, [])
    pl1 = index.get("copybook:pl1", {}).get(name, [])
    if language == "asm":
        return index.get("copybook:asm", {}).get(name) or found or pl1
    if language == "pl1":
        # A PL/I %INCLUDE takes a PL/I member over a COBOL copybook of the
        # same name (a shop often has both DCLGENs under one member name).
        return pl1 or found
    return found


def _copybook_candidates(index: Index, name: str, language: str | None) -> list[str]:
    """A copybook member, else the BMS source of the mapset whose symbolic
    map the copybook is: BMS assembly generates it under the mapset's name
    (a CSD's DEFINE MAPSET is not a source, so it is not a candidate)."""
    return _copybook_members(index, name, language) or index.get("bms_mapset", {}).get(
        name, []
    )


def _candidates(
    conn: Connection, index: Index, language: str | None = None
) -> tuple[list[str], bool]:
    """The files *conn*'s target may be, and whether they are views standing
    for a table (the row then becomes a ``uses_view``). Pure: *conn* is not
    changed."""
    name, kind = conn.target_name, conn.target_kind
    if kind == "exec":
        # A REXX routine is another exec, else a compiled program.
        return index["exec"].get(name) or _programs(index, name), False
    if kind == "program":
        return _programs(index, name), False
    if kind == "proc":
        return index["proc"].get(name) or index.get("proc:label", {}).get(
            name, []
        ), False
    if kind == "copybook":
        return _copybook_candidates(index, name, language), False
    if kind == "mapset":
        # the BMS source first: a CSD's DEFINE MAPSET only names the load module
        return index.get("bms_mapset", {}).get(name) or index.get(kind, {}).get(
            name, []
        ), False
    if kind != "table":
        return index.get(kind, {}).get(name, []), False
    tables = _table_candidates(index, "table", name)
    if tables:
        return tables, False
    views = _table_candidates(index, "view", name)
    return views, bool(views) and conn.type in (READS_TABLE, WRITES_TABLE)


def _system_of(kind: str, name: str) -> str | None:
    """The subsystem a *kind* target *name* nothing scanned answers to
    belongs to, or None."""
    if kind in ("program", "exec") and (found := system_type(name)):
        return found
    if kind == "exec" and name in REXX_SYSTEM_ROUTINES:
        return "TSO"
    if kind == "table":
        return table_system_type(name)
    if kind == "copybook":
        return copybook_system_type(name)
    if kind == "proc":
        return proc_system_type(name)
    return None


def _fallback(conn: Connection) -> str:
    name, kind = conn.target_name, conn.target_kind
    if kind == "copybook" and name in PRECOMPILER_COPYBOOKS:
        return SYSTEM  # its row already says precompiler_supplied
    if kind == "proc" and name in jcl_api.BUILTIN_UTILITY_PROCS:
        return BUILTIN_PROC
    if kind == "program" and conn.detail.get("is_wrapper"):
        return SYSTEM  # a declared wrapper (lucille.toml) the repository lacks
    if found := _system_of(kind, name):
        conn.detail.setdefault("system_type", found)
        prefix = system_prefix(name) if kind != "table" else None
        if prefix and not listed_system_type(name):
            conn.detail.setdefault("system_prefix", prefix[0])  # by prefix alone
        return SYSTEM
    if kind in _EXTERNAL_KINDS:
        return EXTERNAL
    return UNRESOLVED


def resolve_connection(
    conn: Connection,
    index: Index,
    source_path: str | None = None,
    language: str | None = None,
    copybook_order: tuple[str, ...] = (),
    *,
    fold_case: bool = False,
) -> None:
    """Set *conn*'s resolution (and target path) unless already decided.

    A name several files answer to resolves to the one nearest
    *source_path*, the file holding the row (``lucille.scan.nearest``: the
    file itself, then its directory, then the longest shared directory
    prefix, then the first by path); all of them are listed in
    ``detail["candidates"]``, nearest first, and ``detail["candidate_choice"]``
    says how the first was chosen. Without *source_path* the first by path
    wins. A table name only a DDL view defines makes the row a ``uses_view``.
    *language* is the source's: it decides which copybooks a COPY can reach.
    *copybook_order* is the project config's ``copybook_path`` (folders
    relative to the checkout): when set, a COPY takes the member of the
    first of them that has one, then the first other folder by path, as
    the stored fields do (``lucille.scan.results.fill``). *fold_case*: the
    checkout's file system ignores letter case (macOS, Windows), so the
    COPY expander's probe for ``CUSTREC.cpy`` opens a ``custrec.cpy`` too.
    """
    if conn.resolution is not None:
        return
    candidates, as_view = _candidates(conn, index, language)
    if as_view:
        conn.detail["table_type"] = conn.type
        conn.type, conn.target_kind = USES_VIEW, "view"
    if candidates:
        if len(candidates) > 1 and source_path is not None:
            candidates, choice = nearest_files(source_path, candidates)
            conn.detail["candidate_choice"] = choice
            # the COBOL config's order is for COBOL's COPY only: a PL/I or
            # assembler include keeps the nearest member
            if (
                copybook_order
                and conn.target_kind == "copybook"
                and language == "cobol"
            ):
                configured = _configured_first(candidates, copybook_order)
                if configured[0] != candidates[0]:
                    conn.detail["candidate_choice"] = "configured"
                candidates = configured
            if conn.target_kind == "copybook" and language == "cobol":
                spelled = _expander_order(
                    candidates,
                    str(conn.detail.get("written") or conn.target_name),
                    fold_case=fold_case,
                )
                if spelled[0] != candidates[0]:
                    conn.detail["candidate_choice"] = "spelling"
                candidates = spelled
            library = (
                conn.detail.get("library") if conn.target_kind == "copybook" else None
            )
            in_library = _in_library(candidates, library)
            if in_library and in_library[0] != candidates[0]:
                # ``COPY X OF LIB``: the member in a folder named LIB.
                candidates = in_library + [c for c in candidates if c not in in_library]
                conn.detail["candidate_choice"] = "library"
        conn.resolution, conn.target_path = RESOLVED, candidates[0]
        if conn.target_kind == "copybook" and not _copybook_members(
            index, conn.target_name, language
        ):
            conn.detail["bms_symbolic_map"] = True  # from the mapset fallback
        if len(candidates) > 1:
            conn.detail["candidates"] = list(candidates)
        return
    conn.resolution = _fallback(conn)


#: The extensions the COPY expander tries, in its order
#: (``CopybookSearchPath.extensions``; a program suffix is never a copybook).
_EXPANDER_SUFFIXES = (
    ".cpy", ".CPY", ".copy", ".COPY", ".dcl", ".DCL", ".inc", ".INC",
    ".cblcpy", ".CBLCPY", ".dclgen", ".DCLGEN", "",
)  # fmt: skip
_FOLDED_SUFFIXES = [s.casefold() for s in _EXPANDER_SUFFIXES]


def _expander_order(
    candidates: list[str], name: str, *, fold_case: bool = False
) -> list[str]:
    """*candidates* (in folder order) as the COPY expander takes them: a
    file spelled exactly as the upper-cased member name plus one of its
    extensions in any folder first (folder, then extension order), then
    the files that differ only in letter case. So the ``includes`` row
    names the file whose fields the scan stores (``CUSTREC.cpy`` over a
    nearer ``custrec.cpy``; ``CUSTREC.cpy`` over ``CUSTREC.copy``). In each
    folder the name exactly as written comes first, as the expander probes
    it first (``CUSTREC`` over ``CUSTREC.cpy``). On a file system that
    ignores case (*fold_case*) the probe opens a file of any case, so the
    folder decides first and a case twin ranks as its spelling would."""
    folders: dict[str, int] = {}
    for path in candidates:
        folders.setdefault(path.rpartition("/")[0], len(folders))
    member = name.upper().partition(".")[0]  # COPY 'CUSTREC.cpy': CUSTREC

    def key(path: str) -> tuple[int, int, int]:
        folder, _, file_name = path.rpartition("/")
        if file_name == name or (fold_case and file_name.upper() == name.upper()):
            # the expander's first probe in each folder: the name as written
            return (0, folders[folder], -1)
        stem, dot, suffix = file_name.partition(".")
        ext = dot + suffix
        if stem == member and ext in _EXPANDER_SUFFIXES:
            return (0, folders[folder], _EXPANDER_SUFFIXES.index(ext))
        folded = ext.casefold()
        rank = _FOLDED_SUFFIXES.index(folded) if folded in _FOLDED_SUFFIXES else 99
        if fold_case and stem.upper() == member and rank < 99:
            return (0, folders[folder], rank)
        return (1, folders[folder], rank)

    return sorted(candidates, key=key)


def _configured_first(candidates: list[str], order: tuple[str, ...]) -> list[str]:
    """*candidates* as the COPY expander searches them under a configured
    ``copybook_path`` *order*: its folders first, in their order, then the
    other folders by path."""

    def key(path: str) -> tuple[int, str]:
        folder = path.rpartition("/")[0]
        return (order.index(folder) if folder in order else len(order), folder)

    return sorted(candidates, key=key)


def _in_library(candidates: list[str], library: object) -> list[str]:
    """The *candidates* whose own folder is named like *library*: the
    preprocessor finds ``COPY X OF LIB`` in a search folder named LIB or in
    its direct subfolder LIB, never in a folder further up."""
    if not library:
        return []
    wanted = str(library).upper()
    return [
        c for c in candidates if c.count("/") and c.split("/")[-2].upper() == wanted
    ]


def resolve(
    files: list[ScannedFile],
    copybook_order: Iterable[str] = (),
    *,
    fold_case: bool = False,
) -> None:
    """Resolve every connection of *files* against *files* (*copybook_order*,
    *fold_case*: see :func:`resolve_connection`)."""
    order = tuple(copybook_order)
    index = build_index(files)
    for scanned in files:
        nested = set(scanned.defines.get(NESTED_PROGRAM, ()))
        for conn in scanned.connections:
            if nested and conn.target_kind == "program" and conn.target_name in nested:
                # A program nested in this file: only its own unit calls it.
                others, _ = _candidates(conn, index, scanned.language)
                others = [p for p in others if p != scanned.path]
                conn.resolution, conn.target_path = RESOLVED, scanned.path
                if others:
                    conn.detail["candidates"] = [scanned.path, *others]
                    conn.detail["candidate_choice"] = SAME_FILE
                continue
            resolve_connection(
                conn,
                index,
                scanned.path,
                scanned.language,
                order,
                fold_case=fold_case,
            )
        if any(c.detail.get(SPECULATIVE) for c in scanned.connections):
            scanned.connections = [
                c
                for c in scanned.connections
                if c.resolution == RESOLVED or not c.detail.get(SPECULATIVE)
            ]
    _resolve_nested_copies(files, index, order, fold_case)


#: ``candidate_choice`` of a nested COPY resolved from its including program.
INCLUDING_PROGRAM = "including program"


def _including_program(
    path: str, parents: dict[str, list[str]], kinds: dict[str, str]
) -> str | None:
    """The first program (by path) whose COPY chain reaches copybook *path*."""
    seen = {path}
    queue = [path]
    found: list[str] = []
    while queue:
        current = queue.pop()
        for parent in parents.get(current, ()):
            if parent in seen:
                continue
            seen.add(parent)
            if kinds.get(parent) == "program":
                found.append(parent)
            else:
                queue.append(parent)
    return min(found) if found else None


def _resolve_nested_copies(
    files: list[ScannedFile],
    index: Index,
    order: tuple[str, ...],
    fold_case: bool = False,
) -> None:
    """A COBOL copybook's own COPY resolves as its including program's
    compile would find it: on z/OS a nested COPY searches the program's
    SYSLIB, so the member nearest the program (as the stored fields expand
    it), not the one nearest the copybook. With several including programs
    the first by path decides."""
    kinds = {f.path: f.kind for f in files}
    parents: dict[str, list[str]] = {}
    for scanned in files:
        for conn in scanned.connections:
            if conn.target_kind == "copybook" and conn.target_path:
                parents.setdefault(conn.target_path, []).append(scanned.path)
    pending: dict[str, list[Connection]] = {}
    for scanned in files:
        if scanned.language != "cobol" or scanned.kind != "copybook":
            continue
        nested = [
            c
            for c in scanned.connections
            if c.target_kind == "copybook" and len(c.detail.get("candidates", ())) > 1
        ]
        if nested:
            pending[scanned.path] = nested
    # a changed target is a new parent for its own nested COPYs: repeat
    # until no target moves (bounded: each round settles one more level)
    for _round in range(len(pending) + 1):
        if not _resolve_round(pending, parents, kinds, index, order, fold_case):
            break


def _resolve_round(
    pending: dict[str, list[Connection]],
    parents: dict[str, list[str]],
    kinds: dict[str, str],
    index: Index,
    order: tuple[str, ...],
    fold_case: bool = False,
) -> bool:
    """One pass of :func:`_resolve_nested_copies`; True when a target moved
    (its COPY ancestry is then updated)."""
    moved = False
    for path, nested in pending.items():
        program = _including_program(path, parents, kinds)
        if program is None:
            continue
        for conn in nested:
            before = conn.target_path
            conn.resolution = None
            conn.detail.pop("candidates", None)
            resolve_connection(
                conn, index, program, "cobol", order, fold_case=fold_case
            )
            if conn.target_path == before:
                continue
            conn.detail["candidate_choice"] = INCLUDING_PROGRAM
            conn.detail["resolved_for"] = program
            if before and path in parents.get(before, []):
                parents[before].remove(path)
            if conn.target_path:
                parents.setdefault(conn.target_path, []).append(path)
            moved = True
    return moved
