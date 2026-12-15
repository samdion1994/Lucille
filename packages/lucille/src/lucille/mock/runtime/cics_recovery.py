"""What a CICS backout puts back: the recoverable resources of a session.

CICS backs out a unit of work when its task abends or issues ``SYNCPOINT
ROLLBACK``, and commits it at ``SYNCPOINT`` or when the task ends. Only a
recoverable resource is put back, which the CSD decides: a file with
``RECOVERY(BACKOUTONLY)`` or ``RECOVERY(ALL)`` (CICS's default is
``NONE``), a temporary storage queue whose name a ``TSMODEL`` with
``RECOVERY(YES)`` covers, and a transient data queue with
``RECOVSTATUS(LOGICAL)``. A change to anything else stays, as it does under
CICS. A container is never recoverable.

`UnitOfWork` keeps a copy of each recoverable resource as it was before the
unit of work first changed it, and puts the copies back on `backout`.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

#: The CSD values that make a file recoverable.
_RECOVERABLE_FILE = frozenset({"BACKOUTONLY", "ALL"})


@dataclass
class Recoverable:
    """Which resources the CSD makes recoverable."""

    #: CICS file names (upper case).
    files: set[str] = field(default_factory=set)
    #: Each TSMODEL by name: its prefix and whether it says RECOVERY(YES).
    #: `+` in a prefix matches any character, as CICS's own matching does.
    ts_models: dict[str, tuple[str, bool]] = field(default_factory=dict)
    #: Transient data queue names.
    td_queues: set[str] = field(default_factory=set)

    def read_csd(self, resources: Iterable[Any]) -> None:
        """Take the recovery attributes of parsed CSD resources (each with
        `type`, `name` and `attributes`)."""
        for res in resources:
            kind = str(getattr(res, "type", "") or "").upper()
            name = ascii_upper(str(getattr(res, "name", "") or ""))
            attributes = {
                str(key).upper(): str(value or "").upper()
                for key, value in (getattr(res, "attributes", {}) or {}).items()
            }
            # A later definition replaces an earlier one, recoverable or not.
            if kind == "FILE":
                _keep(self.files, name, attributes.get("RECOVERY") in _RECOVERABLE_FILE)
            elif kind == "TSMODEL":
                prefix = _model_prefix(attributes, name)
                if prefix is None:
                    self.ts_models.pop(name, None)
                else:
                    recoverable = attributes.get("RECOVERY") == "YES"
                    self.ts_models[name] = (prefix, recoverable)
            elif kind == "TDQUEUE":
                _keep(self.td_queues, name, attributes.get("RECOVSTATUS") == "LOGICAL")

    def ts_queue(self, queue: str) -> bool:
        """Whether the TSMODEL CICS picks for `queue` says RECOVERY(YES): of
        the models whose prefix matches, the most specific (most exact
        characters, then the longest)."""
        matching = [
            model
            for model in self.ts_models.values()
            if _prefix_matches(model[0], queue)
        ]
        if not matching:
            return False
        _prefix, recoverable = max(
            matching, key=lambda m: (len(m[0]) - m[0].count("+"), len(m[0]))
        )
        return recoverable


def _keep(names: set[str], name: str, recoverable: bool) -> None:
    if recoverable:
        names.add(name)
    else:
        names.discard(name)


def _model_prefix(attributes: dict[str, str], name: str) -> str | None:
    """The prefix a TSMODEL names: PREFIX, or XPREFIX (the prefix in
    hexadecimal, code page 037); None when XPREFIX is not hexadecimal."""
    hexed = attributes.get("XPREFIX")
    if hexed and not attributes.get("PREFIX"):
        try:
            return _significant(ascii_upper(bytes.fromhex(hexed).decode("cp037")))
        except ValueError:
            return None
    return _significant(attributes.get("PREFIX") or name)


def ascii_upper(text: str) -> str:
    """`text` with a-z upper-cased and every other character kept as it
    is (`str.upper` would turn one character into two, as ß into SS)."""
    return text.translate(_ASCII_UPPER)


_ASCII_UPPER = str.maketrans("abcdefghijklmnopqrstuvwxyz", "ABCDEFGHIJKLMNOPQRSTUVWXYZ")


def _significant(prefix: str) -> str:
    """A TSMODEL prefix without what never counts: a trailing `*`, blanks,
    and trailing `+` (CICS ignores them; an inner `+` keeps its place)."""
    return prefix.rstrip("*").rstrip().rstrip("+")


def _prefix_matches(prefix: str, queue: str) -> bool:
    if len(queue) < len(prefix):
        return False
    return all(p in ("+", q) for p, q in zip(prefix, queue, strict=False))


#: Marks a queue that did not exist when the unit of work first changed it.
_ABSENT = None


@dataclass
class UnitOfWork:
    """Copies of the recoverable resources the current unit of work
    changed, as they were before."""

    files: dict[str, Any] = field(default_factory=dict)
    ts: dict[str, list[str] | None] = field(default_factory=dict)
    #: Each changed TS queue's sequential read position then (None: unset).
    ts_pos: dict[str, int | None] = field(default_factory=dict)
    td: dict[str, deque[str] | None] = field(default_factory=dict)

    def before_file(self, store: Any, target: str) -> None:
        if target not in self.files:
            self.files[target] = store.save_rows(target)

    def before_ts(
        self,
        queues: dict[str, list[str]],
        name: str,
        positions: dict[str, int] | None = None,
    ) -> None:
        if name not in self.ts:
            held = queues.get(name)
            self.ts[name] = _ABSENT if held is None else list(held)
        self.before_ts_read(positions or {}, name)

    def before_ts_read(self, positions: dict[str, int], name: str) -> None:
        """Keep a queue's sequential read position as the unit of work found
        it: CICS puts a recoverable queue's read pointer back on backout,
        a READQ TS before any change included."""
        if name not in self.ts_pos:
            self.ts_pos[name] = positions.get(name)

    def before_td(self, queues: dict[str, deque[str]], name: str) -> None:
        if name not in self.td:
            held = queues.get(name)
            self.td[name] = _ABSENT if held is None else deque(held)

    def held(self) -> tuple[set[str], set[str], set[str], set[str]]:
        """What the unit of work holds copies of now (see `forget_since`)."""
        return set(self.files), set(self.ts), set(self.ts_pos), set(self.td)

    def forget_since(self, held: tuple[set[str], set[str], set[str], set[str]]) -> None:
        """Drop the copies taken since `held`: the change they were taken
        for was refused, so the unit of work changed nothing there."""
        files, ts, ts_pos, td = held
        for name in set(self.files) - files:
            del self.files[name]
        for name in set(self.ts) - ts:
            del self.ts[name]
        for name in set(self.ts_pos) - ts_pos:
            del self.ts_pos[name]
        for name in set(self.td) - td:
            del self.td[name]

    def commit(self) -> None:
        self.files.clear()
        self.ts.clear()
        self.ts_pos.clear()
        self.td.clear()

    def backout(
        self,
        store: Any,
        ts_queues: dict[str, list[str]],
        td_queues: dict[str, deque[str]],
        ts_positions: dict[str, int] | None = None,
    ) -> list[str]:
        """Put every copy back; the names of what was put back."""
        restored: list[str] = []
        for target, saved in self.files.items():
            store.restore_rows(target, saved)
            restored.append(f"file {target}")
        for name, items in self.ts.items():
            _put_back(ts_queues, name, items)
            restored.append(f"TS queue {name}")
        if ts_positions is not None:
            for name, pos in self.ts_pos.items():
                # The read position goes back with the queue; a queue put back
                # to before it existed is read from its start, as after DELETEQ TS.
                if pos is None or name not in ts_queues:
                    ts_positions.pop(name, None)
                else:
                    ts_positions[name] = pos
        for name, queue in self.td.items():
            _put_back(td_queues, name, queue)
            restored.append(f"TD queue {name}")
        self.commit()
        return restored


def _put_back(queues: dict[str, Any], name: str, copy: Any) -> None:
    if copy is _ABSENT:
        queues.pop(name, None)
    else:
        queues[name] = copy
