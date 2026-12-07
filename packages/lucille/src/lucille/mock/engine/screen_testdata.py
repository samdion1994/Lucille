"""A `.screens` scenario's `TESTDATA "<folder>"` line: the CICS files of the
session take their records from a folder `lu testdata --encoding ascii`
wrote, the files a batch test of the same checkout reads.

The folder's `testdata.json` names each file's dataset, record length and
key. A CICS file is served when the CSD (the scenario's RESOURCES) gives it
a DSNAME the folder holds and no FILE line names it. A DSNAME that is an
alternate index path the manifest lists (`paths`: the path, its base
cluster and the alternate key) is served from its base cluster's file, read
by that key. Nothing is guessed: a
folder written for z/OS (EBCDIC), a run with `--signs mainframe`, a file
with no key or a folder that serves no file is a problem, and the scenario
does not run.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

#: The file `lu testdata` writes beside its data files.
MANIFEST = "testdata.json"
_VERSION = 1


@dataclass(frozen=True)
class ServedFile:
    """One CICS file a TESTDATA folder answers."""

    cics_file: str
    dataset: str
    path: Path
    record_length: int
    key_offset: int
    key_length: int
    #: For an alternate index path: (path dataset, offset, length, unique)
    #: of the alternate key it reads the base cluster by.
    alternate: tuple[str, int, int, bool] | None = None
    #: The file's name in the manifest (`path` is where it resolves, a link
    #: inside the folder followed): `--save-data` writes under this name.
    file: str = ""

    def note(self, records: int) -> str:
        via = ""
        if self.alternate is not None:
            path, offset, length, unique = self.alternate
            kind = "unique" if unique else "non-unique"
            via = (
                f" by the {kind} alternate key at {offset + 1} for {length} "
                f"(path {path})"
            )
        return _plain(
            f"{self.cics_file}: {records} records of {self.dataset}{via} from "
            f"{self.path.name} (lu testdata)"
        )


def _plain(text: str) -> str:
    """*text* as one plain line: the folder's names reach the report, so a
    line break or terminal control in them is shown as `?`."""
    return "".join(char if char.isprintable() else "?" for char in text)


def _manifest(folder: Path, where: str, mainframe_signs: bool) -> dict[str, Any] | str:
    path = folder / MANIFEST
    if not path.is_file():
        return (
            f"{where}: no {MANIFEST} in the folder; write it with "
            f"`lu testdata --encoding ascii --out <folder>`"
        )
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return f"{where}: {MANIFEST} cannot be read: {exc}"
    if not isinstance(document, dict) or document.get("version") != _VERSION:
        return f"{where}: {MANIFEST} is not one this version reads; run `lu testdata` again"
    if document.get("encoding") != "ascii":
        return (
            f"{where}: the folder was written for z/OS (EBCDIC), which a "
            f"program compiled here cannot read; write one with "
            f"`lu testdata --encoding ascii`"
        )
    files = document.get("files")
    if not isinstance(files, list):
        return f"{where}: {MANIFEST} does not list its files; run `lu testdata` again"
    for entry in files:
        name = entry.get("file") if isinstance(entry, dict) else None
        if isinstance(name, str) and not _plain_name(name):
            # `--save-data` writes each file back under its manifest name.
            return f"{where}: {_plain(name)} in {MANIFEST} is not a plain file name"
    if mainframe_signs:
        return (
            f"{where}: the folder holds signed fields as GnuCOBOL does, so it "
            f"cannot be read with --signs mainframe; run without that option"
        )
    return document


def _entries(document: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Dataset name (upper case) -> its entry; a file is also found under
    the name of the flat file it was written as."""
    found: dict[str, dict[str, Any]] = {}
    files = document.get("files")
    for entry in files if isinstance(files, list) else []:
        if not isinstance(entry, dict):
            continue
        for name in (entry.get("file"), entry.get("dataset")):
            if isinstance(name, str):
                found.setdefault(name.upper(), entry)
    return found


def _served(cics_file: str, folder: Path, entry: dict[str, Any]) -> ServedFile | str:
    key = entry.get("key")
    length = entry.get("record_length")
    name = entry.get("file")
    if not isinstance(name, str) or not isinstance(length, int) or length <= 0:
        return f"{MANIFEST} does not give its file name and record length"
    if not _plain_name(name):
        # `--save-data` writes the file back under this name.
        return f"{_plain(name)} in {MANIFEST} is not a plain file name"
    if (
        not isinstance(key, list)
        or len(key) != 2
        or not all(isinstance(part, int) for part in key)
        or key[0] < 0
        or key[1] <= 0
        or key[0] + key[1] > length
    ):
        return (
            f"{name} has no record key in {MANIFEST}; name the file on a FILE "
            f"line with its key instead"
        )
    # The resolved path is the one checked and the one later read, so a
    # link swapped in between cannot point the read outside the folder.
    try:
        path = (folder / name).resolve()
    except (OSError, RuntimeError) as error:
        return f"cannot open {name} in the folder: {error}"
    if not path.is_file() or path.parent != folder.resolve():
        return f"no file {name} in the folder"
    # The label is printed in the report: keep it to one plain line.
    label = "".join(
        char if char.isprintable() else "?"
        for char in str(entry.get("dataset") or name)
    )
    return ServedFile(cics_file, label, path, length, key[0], key[1], file=name)


def _plain_name(name: str) -> bool:
    """Whether `name` is a file name and nothing more: no folder part, not
    empty, `.` or `..`, and none of the names a save keeps for itself (the
    manifest, its mark, its temporary files)."""
    folded = name.casefold()  # a case-blind folder takes `.LU-SAVING` too
    return (
        folded not in ("", ".", "..", MANIFEST)
        and Path(name).name == name
        and "\\" not in name
        and not folded.startswith(_RESERVED)
    )


def _paths(document: dict[str, Any]) -> dict[str, tuple[str, int, int, bool]]:
    """Alternate index path (upper case) -> (base dataset, offset, length,
    unique), for each well-formed entry of the manifest's `paths`."""
    found: dict[str, tuple[str, int, int, bool]] = {}
    paths = document.get("paths")
    for entry in paths if isinstance(paths, list) else []:
        if not isinstance(entry, dict):
            continue
        path, base, key = entry.get("dataset"), entry.get("base"), entry.get("key")
        if (
            isinstance(path, str)
            and isinstance(base, str)
            and isinstance(key, list)
            and len(key) == 2
            and all(isinstance(part, int) for part in key)
            and key[0] >= 0
            and key[1] > 0
        ):
            found[path.upper()] = (base, key[0], key[1], entry.get("unique") is True)
    return found


def _served_path(
    cics_file: str,
    folder: Path,
    entries: dict[str, dict[str, Any]],
    path: str,
    over: tuple[str, int, int, bool],
) -> ServedFile | str | None:
    """A CICS file over alternate index path `path`: its base cluster's
    file, read by the alternate key. None when the folder lacks the base."""
    base, offset, length, unique = over
    entry = entries.get(base.upper())
    if entry is None:
        return None
    result = _served(cics_file, folder, entry)
    if isinstance(result, str):
        return result
    if offset + length > result.record_length:
        return f"the alternate key of {path} does not fit a record of {base}"
    return replace(result, alternate=(path, offset, length, unique))


def served_files(
    raw: str,
    line: int,
    base: Path,
    file_to_dsname: dict[str, str],
    declared: set[str],
    *,
    mainframe_signs: bool = False,
) -> tuple[list[ServedFile], list[str]]:
    """The CICS files the folder `raw` (relative to `base`) answers, and
    what is wrong with it. `declared`: the files a FILE line names, which
    keep their own data."""
    where = f"line {line}: TESTDATA {raw!r}"
    folder = base / raw
    if not folder.is_dir():
        return [], [f"{where}: no such folder"]
    document = _manifest(folder, where, mainframe_signs)
    if isinstance(document, str):
        return [], [document]
    entries = _entries(document)
    paths = _paths(document)
    served: list[ServedFile] = []
    problems: list[str] = []
    # A FILE line keeps its dataset, whichever CICS file names it: two CICS
    # files over one DSNAME share the records the line gave.
    kept = {file_to_dsname.get(name, name).upper() for name in declared}
    for cics_file, dsname in sorted(file_to_dsname.items()):
        entry = entries.get(dsname.upper())
        if dsname.upper() in kept:
            continue
        over = paths.get(dsname.upper())
        if entry is None and over is not None:
            if over[0].upper() in kept:
                continue
            result: ServedFile | str | None = _served_path(
                cics_file, folder, entries, dsname, over
            )
        elif entry is not None:
            result = _served(cics_file, folder, entry)
        else:
            result = None
        if result is None:
            continue
        if isinstance(result, str):
            problems.append(f"{where}: {cics_file}: {_plain(result)}")
        else:
            served.append(result)
    if not served and not problems:
        problems.append(
            f"{where}: no CICS file of the RESOURCES has a DSNAME the folder "
            f"holds, so the line gives the session no data"
        )
    return served, problems


def save_files(
    folder: Path, out: Path, store: Any, sources: dict[str, str]
) -> list[str] | str:
    """Write a copy of the TESTDATA `folder` to `out` with each file the
    session served (`sources`: store file -> its name in the manifest) as
    the scenario left it: every record in key order, what WRITE, REWRITE
    and DELETE did included, and its count in `testdata.json`. The other
    files `lu testdata` writes (the manifest's files, README.md) are copied
    as they are, so `out` is a folder a scenario or a batch test reads as
    it read `folder`. A line per file written, or why nothing was: `out` is
    `folder` itself (the next run would start from this one's data), or it
    holds anything this save would not write, or a link.

    A folder that already holds files takes the save only when it is an
    earlier save: it holds `testdata.json`, or the mark a save cut short
    leaves, so a folder of someone else's files that happen to share a name
    (README.md) is never written over.

    The mark is written first and taken out last, the manifest is taken out
    before any file and written after them, and each file is written beside
    its place and renamed over it (a link there is replaced, never
    followed), so a save cut short leaves a folder with no manifest, which
    no scenario reads and the next save writes again."""
    source, target = folder.resolve(), out.resolve()
    if source == target:
        return f"--save-data {out}: that is the TESTDATA folder; name another"
    document = json.loads((source / MANIFEST).read_text(encoding="utf-8"))
    copied = _copied_names(source, document)
    written = {MANIFEST, *copied, *sources.values()}
    refusal = _foreign(out, target, written)
    if refusal is not None:
        return refusal
    unloaded = _unloaded(store, sources)
    if isinstance(unloaded, str):
        return f"--save-data {out}: {unloaded}"
    target.mkdir(parents=True, exist_ok=True)
    _mark(target / _SAVING)
    (target / MANIFEST).unlink(missing_ok=True)
    for child in target.glob(f"{_TEMPORARY}*"):
        child.unlink()
    for name in sorted(set(copied) - set(sources.values())):
        _write_atomic(target / name, copied[name].read_bytes())
    lines: list[str] = []
    for name, (data, count) in sorted(unloaded.items()):
        _write_atomic(target / name, data)
        lines.append(_plain(f"saved {name}: {count} records"))
    for entry in document.get("files") or []:
        if not isinstance(entry, dict) or entry.get("file") not in unloaded:
            continue
        # Each entry counts the file by its own record length.
        length = entry.get("record_length")
        data = unloaded[entry["file"]][0]
        if isinstance(length, int) and length > 0:
            entry["records"] = len(data) // length
    text = json.dumps(document, indent=2) + "\n"
    _write_atomic(target / MANIFEST, text.encode("utf-8"))
    (target / _SAVING).unlink()
    return lines


def _unloaded(
    store: Any, sources: dict[str, str]
) -> dict[str, tuple[bytes, int]] | str:
    """Manifest file name -> (the bytes the scenario left in it, its
    records), or why they cannot be saved: two clusters loaded from one file
    that the scenario left holding different bytes (one file cannot hold
    both)."""
    found: dict[str, tuple[bytes, int]] = {}
    owners: dict[str, str] = {}
    for store_file, name in sorted(sources.items()):
        records = list(store.unload_records(store_file))
        data = b"".join(records)
        if name in found and found[name][0] != data:
            return _plain(
                f"{owners[name]} and {store_file} were both loaded from {name} "
                f"and the scenario left them different; one file cannot hold both"
            )
        found.setdefault(name, (data, len(records)))
        owners.setdefault(name, store_file)
    return found


def _mark(path: Path) -> None:
    """Create the empty mark of a save under way at `path` itself (no
    temporary file a stop could leave alone in the folder), never through
    a link; one a save cut short left is kept."""
    import os

    flags = os.O_WRONLY | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
    os.close(os.open(path, flags, 0o644))


def _copied_names(source: Path, document: dict[str, Any]) -> dict[str, Path]:
    """The files of `source` a save copies, by name, with the resolved path
    checked (and then read): the manifest's data files and README.md, each
    a plain file in the folder (a name that leads out of it, or to a link
    pointing out of it, is left out)."""
    names = {
        entry["file"]
        for entry in document.get("files") or []
        if isinstance(entry, dict) and isinstance(entry.get("file"), str)
    }
    names.add("README.md")
    found: dict[str, Path] = {}
    for name in names:
        if name == MANIFEST or not _plain_name(name):
            continue
        path = source / name
        try:
            real = path.resolve()
        except (OSError, RuntimeError):
            continue
        if real.parent == source and real.is_file():
            found[name] = real
    return found


#: What a file `_write_atomic` has not yet renamed into place starts with:
#: one a save cut short left behind is taken out by the next save.
_TEMPORARY = ".lu-save-"

#: The mark of a save under way: there from before the manifest is taken
#: out until after it is written back, so a folder holding it is a save cut
#: short, which the next save may finish.
_SAVING = ".lu-saving"

#: What every name a save keeps for itself starts with: no manifest file
#: may take one.
_RESERVED = ".lu-sav"


def _foreign(out: Path, target: Path, written: set[str]) -> str | None:
    """Why `target` cannot take a save: not a folder, or it holds a link or
    anything but the files this save writes (and the temporary files of a
    save cut short, which the save then takes out first), or it holds files
    but is no earlier save (neither `testdata.json` nor the mark of a save
    cut short)."""
    if out.is_symlink() or (target.exists() and not target.is_dir()):
        return f"--save-data {out}: not a folder; name an empty or new folder"
    if not target.exists():
        return None
    children = list(target.iterdir())
    for child in children:
        leftover = child.name.startswith(_TEMPORARY)
        if (
            child.is_symlink()
            or not child.is_file()
            or (child.name not in written and not leftover and child.name != _SAVING)
        ):
            return (
                f"--save-data {out}: it holds {_plain(child.name)}, which this "
                f"save would not write; name an empty or new folder"
            )
    names = {child.name for child in children}
    if children and not names & {MANIFEST, _SAVING}:
        return (
            f"--save-data {out}: it holds files but no earlier save; "
            f"name an empty or new folder"
        )
    return None


def _write_atomic(path: Path, data: bytes) -> None:
    """Write `data` to a new file beside `path` and rename it over `path`:
    a link at `path` is replaced, not followed, and a reader never sees
    half a file."""
    import os
    import tempfile

    handle, temporary = tempfile.mkstemp(dir=path.parent, prefix=_TEMPORARY)
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(data)
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise
