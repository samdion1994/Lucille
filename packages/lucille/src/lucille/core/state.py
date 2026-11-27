"""One per-user state layout for every lucille tool (#66).

Everything lucille keeps for a user, outside any checkout, lives under one
platform-correct root (:func:`state_root`):

* Windows: ``%LOCALAPPDATA%\\lucille`` (else ``~/AppData/Local/lucille``);
* macOS: ``~/Library/Caches/lucille``;
* elsewhere: ``$XDG_CACHE_HOME/lucille`` (else ``~/.cache/lucille``);
* ``$LUCILLE_STATE_DIR`` overrides all three.

Under it, one directory per area (:data:`AREAS`)::

    cache/facts/     the MCP facts store, one SQLite file per root
    cache/scan/      a scan cache, when a caller puts one here
    toolchains/      lucille mock's GnuCOBOL download and work directories
    plugins/         lucille mock's generated Claude plugin

The ``cache/`` areas are bounded: :func:`evict` drops their least recently
used entries (by mtime) until they fit :func:`cache_max_bytes` (2 GiB, or
``$LUCILLE_CACHE_MAX_BYTES``). Toolchains and plugins are never evicted (they
are slow to rebuild); ``lucille cache clear --all`` removes them too.

An *entry* is the files of one area that share a name up to the first dot
(``facts-<sha>.sqlite`` and its ``-journal`` are one entry), or one
directory; it is evicted or kept whole. A directory entry is emptied in
place, not removed, so a bind mount of it (lucille mock's Docker work folder)
stays valid. Eviction skips entries touched in the last
:data:`EVICT_GRACE_SECONDS` (another process may be writing them) and
temporary ``*.tmp`` files.

:func:`migrate_dir` moves an old location into the layout (the old
``~/.cache/lucille/mcp`` facts and ``~/.lucille/mock`` state); it never
overwrites and never fails a command.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import time
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path

__all__ = [
    "AREAS",
    "CACHE_AREAS",
    "DEFAULT_CACHE_MAX_BYTES",
    "Entry",
    "area_dir",
    "cache_max_bytes",
    "clear",
    "command",
    "entries",
    "evict",
    "migrate_dir",
    "state_root",
    "usage",
]

#: Overrides the platform root (tests, a shared build machine).
STATE_ENV = "LUCILLE_STATE_DIR"
#: Overrides :data:`DEFAULT_CACHE_MAX_BYTES`.
CACHE_MAX_ENV = "LUCILLE_CACHE_MAX_BYTES"
DEFAULT_CACHE_MAX_BYTES = 2 * 1024**3
#: Entries modified this recently are never evicted: a live process's.
EVICT_GRACE_SECONDS = 600.0

#: Each area and its directory under the root.
AREAS: dict[str, str] = {
    "facts": "cache/facts",
    "scan": "cache/scan",
    "toolchains": "toolchains",
    "plugins": "plugins",
}
#: The areas :func:`evict` bounds and ``lucille cache clear`` empties by default.
CACHE_AREAS = ("facts", "scan")


def state_root(
    *,
    platform: str | None = None,
    environ: Mapping[str, str] | None = None,
    home: Path | None = None,
) -> Path:
    """The per-user root (not created); the arguments are for tests."""
    env = os.environ if environ is None else environ
    if env.get(STATE_ENV):
        return Path(env[STATE_ENV])
    platform = sys.platform if platform is None else platform
    home = Path.home() if home is None else home
    if platform.startswith("win"):
        local = env.get("LOCALAPPDATA")
        return (Path(local) if local else home / "AppData" / "Local") / "lucille"
    if platform == "darwin":
        return home / "Library" / "Caches" / "lucille"
    xdg = env.get("XDG_CACHE_HOME")
    return (Path(xdg) if xdg else home / ".cache") / "lucille"


def area_dir(area: str) -> Path:
    """The directory of *area* (one of :data:`AREAS`; not created)."""
    try:
        return state_root() / AREAS[area]
    except KeyError:
        raise ValueError(f"unknown state area {area!r}") from None


def cache_max_bytes() -> int:
    """The cap on the ``cache/`` areas together; a bad value is the default."""
    try:
        value = int(os.environ.get(CACHE_MAX_ENV, ""))
    except ValueError:
        return DEFAULT_CACHE_MAX_BYTES
    return value if value >= 0 else DEFAULT_CACHE_MAX_BYTES


# ---------------------------------------------------------------------------
# Entries, usage, eviction
# ---------------------------------------------------------------------------


@dataclass
class Entry:
    """The paths of one entry of an area, their size and newest mtime."""

    area: str
    name: str
    paths: list[Path]
    bytes: int
    mtime: float


def _measure(path: Path) -> tuple[int, float]:
    """Size and newest mtime of *path* (a directory: everything in it)."""
    try:
        if not path.is_dir() or path.is_symlink():
            stat = path.lstat()
            return stat.st_size, stat.st_mtime
        size, newest = 0, path.lstat().st_mtime
        for folder, _dirs, files in os.walk(path):
            for name in files:
                try:
                    stat = os.lstat(os.path.join(folder, name))
                except OSError:
                    continue
                size += stat.st_size
                newest = max(newest, stat.st_mtime)
        return size, newest
    except OSError:
        return 0, 0.0


def entries(area: str) -> list[Entry]:
    """The entries of *area*, least recently used first."""
    folder = area_dir(area)
    groups: dict[str, list[Path]] = {}
    try:
        children = sorted(folder.iterdir())
    except OSError:
        return []
    for child in children:
        key = child.name if child.is_dir() else child.name.split(".", 1)[0]
        groups.setdefault(key or child.name, []).append(child)
    found: list[Entry] = []
    for name, paths in groups.items():
        measured = [_measure(p) for p in paths]
        found.append(
            Entry(
                area=area,
                name=name,
                paths=paths,
                bytes=sum(size for size, _ in measured),
                mtime=max(mtime for _, mtime in measured),
            )
        )
    found.sort(key=lambda e: (e.mtime, e.name))
    return found


def usage() -> dict[str, dict[str, object]]:
    """``{area: {path, bytes, entries}}`` for every area."""
    report: dict[str, dict[str, object]] = {}
    for area in AREAS:
        found = entries(area)
        report[area] = {
            "path": str(area_dir(area)),
            "bytes": sum(e.bytes for e in found),
            "entries": len(found),
        }
    return report


def _remove(entry: Entry) -> bool:
    """Delete *entry* (a directory is emptied, and kept); False when any
    part of it could not be removed."""
    whole = True
    for path in entry.paths:
        try:
            if path.is_dir() and not path.is_symlink():
                for child in path.iterdir():
                    if child.is_dir() and not child.is_symlink():
                        shutil.rmtree(child)
                    else:
                        child.unlink()
            else:
                path.unlink()
        except FileNotFoundError:
            continue
        except OSError:
            whole = False
    return whole


def evict(*, max_bytes: int | None = None, protect: Iterable[Path] = ()) -> list[Entry]:
    """Drop the least recently used ``cache/`` entries until those areas fit
    *max_bytes* (default :func:`cache_max_bytes`). An entry holding a path
    in *protect* (the cache in use) is kept. Returns the entries removed."""
    limit = cache_max_bytes() if max_bytes is None else max_bytes
    kept = {Path(p).resolve() for p in protect}
    recent = time.time() - EVICT_GRACE_SECONDS
    found = sorted(
        (e for area in CACHE_AREAS for e in entries(area)),
        key=lambda e: (e.mtime, e.name),
    )
    total = sum(e.bytes for e in found)
    removed: list[Entry] = []
    for entry in found:
        if total <= limit:
            break
        if any(p.resolve() in kept for p in entry.paths):
            continue
        if entry.mtime > recent or any(p.suffix == ".tmp" for p in entry.paths):
            continue
        if _remove(entry):
            total -= entry.bytes
            removed.append(entry)
    return removed


def clear(areas: Iterable[str] = CACHE_AREAS) -> tuple[int, int]:
    """Remove every entry of *areas*: ``(entries removed, bytes freed)``."""
    count = freed = 0
    for area in areas:
        for entry in entries(area):
            if _remove(entry):
                count += 1
                freed += entry.bytes
    return count, freed


# ---------------------------------------------------------------------------
# Migration
# ---------------------------------------------------------------------------


def migrate_dir(old: Path, new: Path) -> Path | None:
    """Move *old* to *new* when only *old* exists; *new* when it moved.

    One ``os.rename``: atomic, so a process starting at the same moment
    never sees half a tree, and never nests *old* inside a *new* that
    appeared meanwhile (a rename onto a non-empty directory fails). A
    failure (permissions, a read-only home, another filesystem, which a
    rename cannot cross) leaves both where they are: the caller starts from
    an empty directory, which a cache or toolchain can always rebuild.
    """
    try:
        if not old.is_dir() or new.exists():
            return None
        new.parent.mkdir(parents=True, exist_ok=True)
        os.rename(old, new)
    except OSError:
        return None
    return new


# ---------------------------------------------------------------------------
# lucille cache
# ---------------------------------------------------------------------------


def _size(count: int) -> str:
    value = float(count)
    for unit in ("B", "KiB", "MiB", "GiB"):
        if value < 1024 or unit == "GiB":
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{count} B"  # pragma: no cover -- the loop always returns


def _info(args: argparse.Namespace) -> int:
    report = usage()
    if args.json:
        print(
            json.dumps(
                {
                    "root": str(state_root()),
                    "cache_max_bytes": cache_max_bytes(),
                    "areas": report,
                },
                indent=2,
            )
        )
        return 0
    print(f"lucille state: {state_root()}")
    width = max(len(area) for area in report)
    for area, row in report.items():
        print(
            f"  {area:<{width}}  {_size(int(str(row['bytes']))):>10}  "
            f"{row['entries']:>4} entr{'y' if row['entries'] == 1 else 'ies'}  "
            f"{row['path']}"
        )
    print(f"cache limit: {_size(cache_max_bytes())} (cache/ areas, {CACHE_MAX_ENV})")
    return 0


def _clear(args: argparse.Namespace) -> int:
    areas = list(AREAS) if args.all else (args.area or list(CACHE_AREAS))
    count, freed = clear(areas)
    print(f"removed {count} entr{'y' if count == 1 else 'ies'} ({_size(freed)})")
    return 0


def command(argv: list[str], prog: str = "lucille cache") -> int:
    """``lucille cache info|clear``: see and empty the per-user state."""
    p = argparse.ArgumentParser(
        prog=prog,
        description=(
            "Show or clear what lucille keeps for this user: the MCP facts and "
            "scan caches, lucille mock's toolchains and its generated plugin."
        ),
    )
    sub = p.add_subparsers(dest="action", metavar="{info,clear}")
    info = sub.add_parser(
        "info", prog=f"{prog} info", help="Where the state lives and its size"
    )
    info.add_argument("--json", action="store_true", help="Print JSON")
    wipe = sub.add_parser(
        "clear",
        prog=f"{prog} clear",
        help="Remove the caches (rebuilt on demand)",
    )
    which = wipe.add_mutually_exclusive_group()
    which.add_argument(
        "--area",
        action="append",
        choices=list(AREAS),
        help="Clear this area only (repeatable; default: the cache areas)",
    )
    which.add_argument(
        "--all",
        action="store_true",
        help="Also remove the toolchains and plugins (slow to rebuild)",
    )
    try:
        args = p.parse_args(argv)
    except SystemExit as exc:
        return exc.code if isinstance(exc.code, int) else 2
    if args.action == "info":
        return _info(args)
    if args.action == "clear":
        return _clear(args)
    p.print_usage(sys.stderr)
    print(f"{prog}: choose an action: info or clear", file=sys.stderr)
    return 2
