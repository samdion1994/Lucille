"""A `.screens` scenario's `TESTDATA "<folder>"` line: the CICS files of the
session take their records from a folder `lu testdata --encoding ascii`
wrote, the files a batch test of the same checkout reads.

The folder's `testdata.json` names each file's dataset, record length and
key. A CICS file is served when the CSD (the scenario's RESOURCES) gives it
a DSNAME the folder holds and no FILE line names it. Nothing is guessed: a
folder written for z/OS (EBCDIC), a run with `--signs mainframe`, a file
with no key or a folder that serves no file is a problem, and the scenario
does not run.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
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

    def note(self, records: int) -> str:
        return _plain(
            f"{self.cics_file}: {records} records of {self.dataset} from "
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
    served: list[ServedFile] = []
    problems: list[str] = []
    # A FILE line keeps its dataset, whichever CICS file names it: two CICS
    # files over one DSNAME share the records the line gave.
    kept = {file_to_dsname.get(name, name).upper() for name in declared}
    for cics_file, dsname in sorted(file_to_dsname.items()):
        entry = entries.get(dsname.upper())
        if entry is None or dsname.upper() in kept:
            continue
        result = _served(cics_file, folder, entry)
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
