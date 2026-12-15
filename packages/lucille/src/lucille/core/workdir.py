"""The ``.lucille/`` folder: where lucille writes what it generates in a checkout.

Everything a command derives from a checkout and keeps in it goes under
``<root>/.lucille/``, so the checkout's own files stay the ones its people
wrote::

    .lucille/lucille-connections.db   lu scan (and what reads it: ask, metrics, ...)
    .lucille/floorplan/               lu floorplan build
    .lucille/docs/                    lu docs
    .lucille/testdata/                lu testdata

``lu mock`` keeps its reports in a ``.lucille/`` beside each ``.cut``, the
same name. What other tools read where they look for it stays there:
``lucille.toml``, ``AGENTS.md`` / ``CLAUDE.md`` and ``.claude/settings.json``
(``lu init``), a suite's ``.cut`` and an app's ``app.toml``.

Before this folder the scan database was ``<root>/lucille-connections.db``.
:func:`default_db` moves such a database (and the files SQLite keeps beside
it) into ``.lucille/`` the first time a command looks for it, so a checkout
scanned by an older version keeps its stored results; a move that fails
leaves the old file to be read where it is.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

__all__ = [
    "DEFAULT_DB",
    "DIR",
    "FLOORPLAN",
    "FLOORPLAN_MARK",
    "SCAN_DB_NAME",
    "default_db",
    "ensure_dir",
    "floorplan_dir",
    "legacy_db",
    "note_old_output",
    "path",
]

#: The folder's name, at the checkout root (and beside each ``.cut``).
DIR = ".lucille"
#: The scan database's file name.
SCAN_DB_NAME = "lucille-connections.db"
#: The scan database, relative to the checkout root (for messages and
#: argument defaults; ``/`` works on Windows too).
DEFAULT_DB = f"{DIR}/{SCAN_DB_NAME}"

#: ``lu floorplan build``'s map folder, under ``.lucille/``.
FLOORPLAN = "floorplan"
#: The first line of the ``.gitignore`` ``lu floorplan build`` writes in its
#: map folder: how an older version's ``<root>/floorplan`` is told from a
#: folder of the checkout's own with that name.
FLOORPLAN_MARK = "# lu floorplan output"

#: What SQLite may keep beside a database while or after it writes.
_SIDECARS = ("-journal", "-wal", "-shm")

#: The lock a scan holds while it writes the database.
_LOCK_LINE = f"{SCAN_DB_NAME}.lock"

#: The ``.gitignore`` :func:`ensure_dir` writes: the database and its
#: temporaries are a derived index (megabytes, rebuilt by ``lu scan``);
#: generated pages and test data are left for the team to commit or not.
_GITIGNORE = (
    "# written by lucille: the scan database is rebuilt by `lu scan`\n"
    f"{SCAN_DB_NAME}\n{SCAN_DB_NAME}-*\n{SCAN_DB_NAME}.*.tmp\n{_LOCK_LINE}\n"
)


def path(root: str | Path, *parts: str) -> Path:
    """``<root>/.lucille/<parts...>`` (nothing created)."""
    return Path(root, DIR, *parts)


def legacy_db(root: str | Path) -> Path:
    """Where the scan database was before ``.lucille/``: the root itself."""
    return Path(root, SCAN_DB_NAME)


def ensure_dir(root: str | Path) -> Path:
    """Create ``<root>/.lucille/`` (and its ``.gitignore`` when the folder
    has none) and return it."""
    folder = path(root)
    folder.mkdir(parents=True, exist_ok=True)
    ignore = folder / ".gitignore"
    # a dangling link "does not exist" too: never write through one
    if not ignore.exists() and not ignore.is_symlink():
        try:
            ignore.write_text(_GITIGNORE, encoding="utf-8")
        except OSError as exc:
            print(f"lucille: could not write {ignore}: {exc}", file=sys.stderr)
    else:
        _add_lock_line(ignore)
    return folder


def _add_lock_line(ignore: Path) -> None:
    """Add the lock file to a ``.gitignore`` an older lucille wrote (its
    first line is ours) that does not name it yet; a user's own file, or
    a link, is left alone."""
    if ignore.is_symlink() or not ignore.is_file():
        return
    try:
        text = ignore.read_text("utf-8")
        if not text.startswith(_GITIGNORE.splitlines()[0]) or _LOCK_LINE in text:
            return
        ignore.write_text(text.rstrip("\n") + f"\n{_LOCK_LINE}\n", "utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        print(f"lucille: could not update {ignore}: {exc}", file=sys.stderr)


def default_db(root: str | Path, *, migrate: bool = True) -> Path:
    """The checkout's scan database, ``<root>/.lucille/lucille-connections.db``.

    When it does not exist and an older version's ``<root>/lucille-connections.db``
    does (a regular file, not a link), that one is moved here first, with a
    note on stderr (*migrate* False, or ``LUCILLE_READ_ONLY=1`` set by a
    read-only tool: only looked at). If it cannot be moved, the old path is
    returned, so its results are still read.
    """
    migrate = migrate and not _read_only()
    new = path(root, SCAN_DB_NAME)
    if new.exists() or new.is_symlink():
        return new
    old = legacy_db(root)
    if old.is_symlink() or not old.is_file():
        return new
    stranded = [
        Path(f"{new}{suffix}")
        for suffix in _SIDECARS
        if Path(f"{new}{suffix}").exists()
    ]
    if stranded:
        # an earlier move that could not put these back: the old database
        # must not be read without them
        raise OSError(
            f"lucille: {', '.join(map(str, stranded))} belong beside {old}: "
            "move them back by hand"
        )
    if not migrate or not _safe_target(root):
        return old
    moved: list[tuple[Path, Path]] = []
    try:
        ensure_dir(root)
        for suffix in _SIDECARS:
            side = Path(f"{old}{suffix}")
            if side.is_file() and not side.is_symlink():
                os.replace(side, f"{new}{suffix}")
                moved.append((side, Path(f"{new}{suffix}")))
        os.replace(old, new)
    except OSError as exc:
        # SQLite needs a journal or WAL beside its database: put back the
        # ones already moved before reading the old one where it is
        stuck = _put_back(moved)
        if stuck:
            # the old database without its journal or WAL must not be read
            raise OSError(
                f"lucille: moving {old} to {new} failed ({exc}), and "
                + ", ".join(str(target) for target in stuck)
                + " could not be put back beside it: move them back by hand"
            ) from exc
        print(
            f"lucille: could not move {old} to {new} ({exc}); reading it where it is",
            file=sys.stderr,
        )
        return old if old.is_file() else new
    print(f"lucille: moved {old} to {new}", file=sys.stderr)
    return new


def _read_only() -> bool:
    """Whether a read-only tool started this process (the MCP server's
    ``run_command`` sets ``LUCILLE_READ_ONLY=1``): it moves nothing."""
    return os.environ.get("LUCILLE_READ_ONLY") == "1"


def _safe_target(root: str | Path) -> bool:
    """Whether ``<root>/.lucille`` is a place to move files into: missing, or
    a real folder in *root* (a link, or one leading out of the checkout, would
    carry the checkout's files somewhere else)."""
    folder = path(root)
    if folder.is_symlink():
        return False
    try:
        return not folder.exists() or (
            folder.is_dir() and folder.resolve().parent == Path(root).resolve()
        )
    except (OSError, RuntimeError):
        return False


def _put_back(moved: list[tuple[Path, Path]]) -> list[Path]:
    """Move each moved sidecar back; the ones that could not be."""
    stuck = []
    for source, target in reversed(moved):
        try:
            os.replace(target, source)
        except OSError:
            stuck.append(target)
    return stuck


def floorplan_dir(root: str | Path, *, migrate: bool = True) -> Path:
    """``<root>/.lucille/floorplan``, the map folder.

    When it does not exist and an older version's ``<root>/floorplan`` does
    (one ``lu floorplan build`` wrote: its ``.gitignore`` opens with
    :data:`FLOORPLAN_MARK`), that folder is moved here first, with a note on
    stderr (*migrate* False, or ``LUCILLE_READ_ONLY=1``: only looked at). If
    it cannot be moved, the old folder is returned.
    """
    migrate = migrate and not _read_only()
    new = path(root, FLOORPLAN)
    old = Path(root, FLOORPLAN)
    if new.exists() or not _is_old_map(old):
        return new
    if not migrate or new.is_symlink() or not _safe_target(root):
        return old
    try:
        ensure_dir(root)
        os.replace(old, new)
    except OSError as exc:
        print(
            f"lucille: could not move {old} to {new} ({exc}); using it where it is",
            file=sys.stderr,
        )
        return old
    print(f"lucille: moved {old} to {new}", file=sys.stderr)
    return new


def _is_old_map(folder: Path) -> bool:
    if folder.is_symlink() or not folder.is_dir():
        return False
    try:
        head = (folder / ".gitignore").read_text("utf-8").splitlines()[:1]
    except (OSError, UnicodeDecodeError):
        return False
    return head == [FLOORPLAN_MARK]


def note_old_output(
    old: str | Path, new: str | Path, prog: str, also: str = ""
) -> None:
    """Say on stderr that *old*, where an older version wrote this command's
    output by default, is left as it is now that it goes to *new* (each run
    while *old* is there; *also*: a sentence more on what still names it)."""
    if Path(old).is_dir():
        print(
            f"{prog}: note: the output now goes to {new}; {old}, written by an "
            f"older version, is left as it is (delete it when done with it){also}",
            file=sys.stderr,
        )
