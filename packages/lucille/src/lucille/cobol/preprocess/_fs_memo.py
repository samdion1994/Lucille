"""Filesystem facts a copybook search gathers, kept while nothing changes.

Each program's expansion builds its own resolver, so every program probed the
copybook folders afresh: for a member no folder holds, every folder times
every extension (``os.path.isfile``), then every folder listed again for a
did-you-mean suggestion and a case-variant check. Across a repository of
hundreds of copybook folders that is most of a program's extraction, and it
grows with the repository, not the program.

A caller that knows the files stay put for a while (``lu scan``: one scan,
whose files are hashed before they are read) wraps that while in
:func:`cached_copybook_lookups`; inside it each probe, folder listing and
folder index is worked out once and reused. Outside it nothing is kept and
every lookup reads the disk, as before. The block holds for its own thread
(a context variable): a resolver another thread runs meanwhile, say a server
answering another request, still reads the disk.
"""

from __future__ import annotations

import logging
import os
from collections import OrderedDict
from collections.abc import Callable, Hashable, Iterator, Mapping, MutableMapping
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, TypeVar, cast

logger = logging.getLogger(__name__)

__all__ = [
    "cached_copybook_lookups",
    "copybook_lookups_paused",
    "drop",
    "file_names",
    "is_active",
    "isfile",
    "keep_for_worker",
    "memo",
    "seed_names",
    "set_shared_expansions",
]

T = TypeVar("T")


class _Facts:
    def __init__(self) -> None:
        self.isfile: dict[str, bool] = {}
        self.names: dict[str, tuple[str, ...] | None] = {}
        self.values: dict[Hashable, Any] = {}
        self.expansions: OrderedDict[Hashable, tuple[Any, int]] = OrderedDict()
        self.expansion_bytes = 0
        #: Expansion results shared with other processes (a scan's
        #: workers), behind the local LRU above; None for a lone caller.
        self.shared_expansions: MutableMapping[Hashable, Any] | None = None
        #: The shared store stopped answering: keep working locally.
        self.shared_expansions_dead = False


_active: ContextVar[_Facts | None] = ContextVar("copybook_lookups", default=None)


@contextmanager
def cached_copybook_lookups() -> Iterator[None]:
    """Keep what copybook lookups learn from the disk until the block ends.

    Only for a caller whose copybook folders do not change meanwhile: a file
    added, removed or renamed inside the block may go unseen. Nested blocks
    share the outermost one's facts; other threads do not see them.
    """
    if _active.get() is not None:
        yield
        return
    token = _active.set(_Facts())
    try:
        yield
    finally:
        _active.reset(token)


@contextmanager
def copybook_lookups_paused() -> Iterator[None]:
    """Read the disk again until the block ends, inside a
    :func:`cached_copybook_lookups` block too: for code the cached block's
    owner calls but does not control (``lu scan``'s progress callback). It
    stays in the caller's context, so a context variable the code sets in
    one call and resets in another still can be."""
    token = _active.set(None)
    try:
        yield
    finally:
        _active.reset(token)


def isfile(path: str) -> bool:
    """``os.path.isfile(path)``, asked once per block."""
    facts = _active.get()
    if facts is None:
        return os.path.isfile(path)
    found = facts.isfile.get(path)
    if found is None:
        found = facts.isfile[path] = os.path.isfile(path)
    return found


def file_names(directory: str) -> tuple[str, ...] | None:
    """The names of the files in *directory*, sorted; None when it cannot be
    listed. Listed once per block."""
    facts = _active.get()
    if facts is not None and directory in facts.names:
        return facts.names[directory]
    try:
        with os.scandir(directory) as entries:
            names: tuple[str, ...] | None = tuple(
                sorted(e.name for e in entries if e.is_file())
            )
    except OSError:
        names = None
    if facts is not None:
        facts.names[directory] = names
    return names


def is_active() -> bool:
    """Whether the current context has an active filesystem memo."""
    return _active.get() is not None


def seed_names(mapping: Mapping[str, tuple[str, ...]]) -> None:
    """Take the active memo's folder listings from *mapping* (directory ->
    its file names), so :func:`file_names` answers without listing the
    disk. For a caller that listed the folders once itself -- ``lu scan``
    lists each copybook folder once in the parent and ships the listings
    to its workers -- so no worker lists them again. A no-op when no memo
    is active; callers seed before any lookup, so nothing is overwritten."""
    facts = _active.get()
    if facts is None:
        return
    for directory, names in mapping.items():
        facts.names.setdefault(directory, names)


def memo(
    key: Hashable,
    compute: Callable[[], T],
    *,
    cache: Callable[[T], bool] | None = None,
) -> T:
    """``compute()``, once per block for *key*. The value is shared: callers
    must not change it. When *cache* is given, only values it accepts are
    kept; rejected values are computed again on the next call."""
    facts = _active.get()
    if facts is None:
        return compute()
    if key not in facts.values:
        fresh = compute()
        if cache is None or cache(fresh):
            facts.values[key] = fresh
        return fresh
    return cast(T, facts.values[key])


def drop(key: Hashable) -> None:
    """Remove one memo entry so the next call computes it again."""
    facts = _active.get()
    if facts is not None:
        facts.values.pop(key, None)


#: How many expansion results a shared store keeps: one per distinct
#: (member, replacements, symbols, resolver configuration) key. The local
#: LRU in front of it absorbs repeats; the shared store only needs the
#: hot members, and an unbounded one would hold every distinct key a
#: scan ever computed.
MAX_SHARED_EXPANSIONS = 2048


def set_shared_expansions(mapping: MutableMapping[Hashable, Any]) -> None:
    """Attach a store of expansion results shared with other processes
    (a scan's workers) to the active memo, so a member one worker
    expanded answers the others. A no-op when no memo is active; callers
    set it in warm-up, before any lookup."""
    facts = _active.get()
    if facts is not None:
        facts.shared_expansions = mapping


def _expansion_store(
    facts: _Facts,
    key: Hashable,
    value: Any,
    value_size: int,
    *,
    max_entries: int,
    max_bytes: int,
) -> None:
    """Put *value* in the local LRU, evicting oldest entries to fit."""
    if value_size > max_bytes:
        return
    while facts.expansions and (
        len(facts.expansions) >= max_entries
        or facts.expansion_bytes + value_size > max_bytes
    ):
        _, (_, evicted_size) = facts.expansions.popitem(last=False)
        facts.expansion_bytes -= evicted_size
    facts.expansions[key] = (value, value_size)
    facts.expansion_bytes += value_size


def _shared_take(facts: _Facts, key: Hashable) -> Any:
    """A shared expansion for *key*, or None (absent, or the store is
    gone: then the caller works locally, as without a shared store)."""
    if facts.shared_expansions is None or facts.shared_expansions_dead:
        return None
    try:
        return facts.shared_expansions.get(key)
    except Exception:
        logger.debug("shared expansion cache unavailable", exc_info=True)
        facts.shared_expansions_dead = True
        return None


def _shared_drop(facts: _Facts, key: Hashable) -> None:
    """Remove a stale shared expansion, so a later caller recomputes it."""
    if facts.shared_expansions is None or facts.shared_expansions_dead:
        return
    try:
        facts.shared_expansions.pop(key, None)
    except Exception:
        logger.debug("shared expansion cache unavailable", exc_info=True)
        facts.shared_expansions_dead = True


def _shared_store(facts: _Facts, key: Hashable, value: Any) -> None:
    """Put *value* in the shared store, evicting its oldest entry when
    full. Best effort, like :func:`_shared_take`."""
    shared = facts.shared_expansions
    if shared is None or facts.shared_expansions_dead:
        return
    try:
        if key not in shared and len(shared) >= MAX_SHARED_EXPANSIONS:
            shared.pop(next(iter(shared)), None)
        shared[key] = value
    except Exception:
        logger.debug("shared expansion cache unavailable", exc_info=True)
        facts.shared_expansions_dead = True


def memo_expansion(
    key: Hashable,
    compute: Callable[[], T],
    *,
    size: Callable[[T], int],
    valid: Callable[[T], bool],
    max_entries: int = 512,
    max_bytes: int = 32 * 1024 * 1024,
) -> T:
    """Cache a reusable expansion result within the active filesystem scope.

    Expansion values are larger than ordinary filesystem facts, so the
    local LRU has both entry and estimated-byte limits. When a shared
    store is attached, it sits behind the local LRU: a hit there is still
    checked with *valid* and kept locally for the next repeat. Invalidated
    entries are replaced.
    """
    facts = _active.get()
    if facts is None:
        return compute()

    cached = facts.expansions.get(key)
    if cached is not None:
        value, value_size = cached
        typed_value = cast(T, value)
        if valid(typed_value):
            facts.expansions.move_to_end(key)
            return typed_value
        facts.expansions.pop(key)
        facts.expansion_bytes -= value_size

    shared_value = _shared_take(facts, key)
    if shared_value is not None:
        if valid(shared_value):
            _expansion_store(
                facts,
                key,
                shared_value,
                size(shared_value),
                max_entries=max_entries,
                max_bytes=max_bytes,
            )
            return cast(T, shared_value)
        _shared_drop(facts, key)

    value = compute()
    value_size = size(value)
    _expansion_store(
        facts,
        key,
        value,
        value_size,
        max_entries=max_entries,
        max_bytes=max_bytes,
    )
    if value_size <= max_bytes:
        _shared_store(facts, key, value)
    return value


def keep_for_worker() -> None:
    """Keep copybook lookups for the rest of this thread: for a parser
    worker's warm-up, whose life is one command's batch of files, as a scan
    worker's is one scan. Without it a worker listed and stat'ed every file
    of the copybook folders again for each member a program misses (the
    did-you-mean list), so a program cost more the more copybooks the
    checkout has: 3 times as much per program at 5,000 programs (1,671
    copybooks) as at 1,000, in ``change-scope`` (2026-12-16). Never undone
    (a context manager left open would be closed at exit in another
    context); calling it again, or inside a block, does nothing."""
    if _active.get() is None:
        _active.set(_Facts())
