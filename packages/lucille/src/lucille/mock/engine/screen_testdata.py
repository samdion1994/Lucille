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
    return ServedFile(cics_file, label, path, length, key[0], key[1])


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
    folder: Path, out: Path, store: Any, sources: dict[str, Path]
) -> list[str] | str:
    """Write a copy of the TESTDATA `folder` to `out` with each file the
    session served (`sources`: store file -> its file in `folder`) as the
    scenario left it: every record in key order, what WRITE, REWRITE and
    DELETE did included, and its count in `testdata.json`. The other files
    are copied as they are, so `out` is a folder a scenario or a batch test
    reads as it read `folder`. A line per file written, or why nothing was:
    `out` is `folder` itself (the next run would start from this one's
    data), or a folder with files in it that `lu testdata` did not write."""
    import shutil

    source, target = folder.resolve(), out.resolve()
    if source == target:
        return f"--save-data {out}: that is the TESTDATA folder; name another"
    if target.exists() and (
        not target.is_dir()
        or (any(target.iterdir()) and not (target / MANIFEST).is_file())
    ):
        return (
            f"--save-data {out}: it holds files `lu testdata` did not write; "
            f"name an empty or new folder"
        )
    document = json.loads((source / MANIFEST).read_text(encoding="utf-8"))
    target.mkdir(parents=True, exist_ok=True)
    for child in source.iterdir():
        if child.is_file() and child.name != MANIFEST:
            shutil.copyfile(child, target / child.name)
    counts: dict[str, int] = {}
    lines: list[str] = []
    for name, path in sorted(sources.items()):
        records = store.unload_records(name)
        (target / path.name).write_bytes(b"".join(records))
        counts[path.name] = len(records)
        lines.append(_plain(f"saved {path.name}: {len(records)} records"))
    for entry in document.get("files") or []:
        if isinstance(entry, dict) and entry.get("file") in counts:
            entry["records"] = counts[entry["file"]]
    (target / MANIFEST).write_text(
        json.dumps(document, indent=2) + "\n", encoding="utf-8", newline="\n"
    )
    return lines
