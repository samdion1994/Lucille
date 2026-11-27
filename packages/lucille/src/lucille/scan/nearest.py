"""Nearest-first order: when several files answer to one name, the one
closest to the file asking wins.

A repository often holds several applications, branches or copies of one,
whose members share names. Taking the first match by path sends a CALL in
``app/src`` to a namesake in ``app/edits`` only because ``edits`` sorts
first. Instead a name resolves to the file asking itself (a contained
program), then to a file in the same directory, then to the one sharing the
longest leading run of directories with it, and only then by path.
"""

from __future__ import annotations

import os
import re
from collections.abc import Sequence

SAME_FILE = "same_file"
SAME_DIRECTORY = "same_directory"
NEAREST = "nearest"
#: Several candidates are equally near: the first by path was taken.
TIE = "tie"

_SEPARATORS = re.compile(r"[\\/]+")


def _parts(directory: str) -> tuple[str, ...]:
    return tuple(p for p in _SEPARATORS.split(os.path.normcase(directory)) if p)


def shared_depth(a: str, b: str) -> int:
    """How many leading directories the directories *a* and *b* share."""
    depth = 0
    for x, y in zip(_parts(a), _parts(b), strict=False):
        if x != y:
            break
        depth += 1
    return depth


def _dirname(path: str) -> str:
    cut = max(path.rfind("/"), path.rfind("\\"))
    return path[:cut] if cut >= 0 else ""


def _key(origin: str, origin_dir: str, path: str) -> tuple[int, int, int]:
    """The distance of *path* from *origin*, smaller is nearer: the file
    itself, then more shared leading directories, then fewer directories
    below the shared ones."""
    if path == origin:
        return (0, 0, 0)
    directory = _dirname(path)
    depth = shared_depth(origin_dir, directory)
    return (1, -depth, len(_parts(directory)) - depth)


def nearest_files(origin: str, paths: Sequence[str]) -> tuple[list[str], str]:
    """*paths* (files) nearest *origin* (a file) first, ties by path, and how
    the first was chosen: ``same_file``, ``same_directory``, ``nearest`` or,
    when the two nearest are equally near, ``tie``."""
    origin_dir = _dirname(origin)
    keyed = sorted((_key(origin, origin_dir, p), p) for p in paths)
    ordered = [p for _, p in keyed]
    if len(keyed) > 1 and keyed[0][0] == keyed[1][0]:
        return ordered, TIE
    first = keyed[0][1] if keyed else ""
    if first == origin:
        return ordered, SAME_FILE
    if _parts(_dirname(first)) == _parts(origin_dir):
        return ordered, SAME_DIRECTORY
    return ordered, NEAREST


def nearest_dirs(origin_dir: str, dirs: Sequence[str]) -> list[str]:
    """*dirs* ordered by how many leading directories they share with
    *origin_dir* (most first), then by how few directories lie below the
    shared ones, ties by path: a program's own copybook directories are
    searched before another application's."""

    def key(directory: str) -> tuple[int, int, str]:
        depth = shared_depth(origin_dir, directory)
        return (-depth, len(_parts(directory)) - depth, directory)

    return sorted(dirs, key=key)
