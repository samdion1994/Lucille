"""Where ``lu mock`` keeps per-user state: the shared layout (#66).

:mod:`lucille.core.state` holds it: the GnuCOBOL download and the toolchain
work directories under ``toolchains/``, the generated Claude plugin under
``plugins/``. Earlier versions kept them in ``~/.lucille/mock`` (and, as
mockymock, in ``~/.mockymock``); the first command that needs them moves
the old directories into the layout, so nobody rebuilds a toolchain or
re-installs the plugin.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

from lucille.core import state

#: The directories state lived in before, newest first.
LEGACY_DIRS = (Path(".lucille") / "mock", Path(".mockymock"))

#: Each part of an old state directory and where it goes in the layout.
_PARTS = {
    "gnucobol": ("toolchains", "gnucobol"),
    "work": ("toolchains", "work"),
    "claude-plugin": ("plugins", "claude-plugin"),
}


def toolchains_dir() -> Path:
    """``<state>/toolchains`` (not created)."""
    return state.area_dir("toolchains")


def plugins_dir() -> Path:
    """``<state>/plugins`` (not created)."""
    return state.area_dir("plugins")


def binaries_cache_dir() -> Path:
    """``<state>/cache/binaries`` (not created): compiled GnuCOBOL binary cache."""
    return state.state_root() / "cache" / "binaries"


#: Set by `lucille.mock.api.prepare_process`: this process came from a real
#: command line, so the first command that needs the state directories moves
#: the old ones (`ensure_migrated`). A library caller never arms it.
_migration_armed = False


def arm_migration() -> None:
    global _migration_armed
    _migration_armed = True


def ensure_migrated() -> None:
    """Run the armed migration once, just before the state directories are
    first used, so `--help` or a usage error never moves anything."""
    global _migration_armed
    if not _migration_armed:
        return
    _migration_armed = False
    for old, new in migrate_state_dir():
        print(f"lu mock: moved {old} to {new}", file=sys.stderr)


def migrate_state_dir() -> list[tuple[Path, Path]]:
    """Move the parts of the newest old state directory into the layout.

    Returns ``(old, new)`` for each part moved. A part whose new place
    already exists stays where it is, as does everything on a failure
    (permissions, a read-only home): the tool then starts from an empty
    directory, which it can always rebuild.
    """
    try:
        home = Path.home()
    except (RuntimeError, KeyError):
        return []
    moved: list[tuple[Path, Path]] = []
    for legacy in LEGACY_DIRS:
        source = home / legacy
        if not source.is_dir():
            continue
        for part, (area, name) in _PARTS.items():
            old = source / part
            if part == "gnucobol" and _named_by_env(old):
                # LUCILLE_MOCK_GNUCOBOL_HOME points into it (the old docs said
                # to): moving it would leave that setting naming nothing.
                continue
            new = state.area_dir(area) / name
            if state.migrate_dir(old, new) is not None:
                moved.append((old, new))
        _drop_if_empty(source, home)
        break
    return moved


def _named_by_env(folder: Path) -> bool:
    """Whether ``LUCILLE_MOCK_GNUCOBOL_HOME`` points inside *folder*."""
    configured = os.environ.get("LUCILLE_MOCK_GNUCOBOL_HOME")
    if not configured:
        return False
    try:
        target = Path(configured).expanduser().resolve()
        return target == folder.resolve() or folder.resolve() in target.parents
    except (OSError, RuntimeError):
        return False


def _drop_if_empty(folder: Path, home: Path) -> None:
    """Remove *folder*, then its parents up to *home*, while each is empty."""
    while folder != home and home in folder.parents:
        try:
            folder.rmdir()
        except OSError:
            return
        folder = folder.parent
