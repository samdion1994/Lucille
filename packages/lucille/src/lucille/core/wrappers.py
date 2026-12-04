"""Site wrapper programs: the ``[wrappers]`` tables of ``lucille.toml``.

Many shops never ``CALL 'CBLTDLI'`` directly: every program calls a
home-grown front end (``CALL 'DBIO' USING ...``) that makes the DL/I call.
The source then names no IBM interface, so nothing downstream sees the
segments. A wrapper declared here is read like the interface it wraps::

    [wrappers.DBIO]            # CALL 'DBIO' USING function, pcb, io-area, ssa...
    wraps = "dli"

    [wrappers.DBACCESS]        # the arguments in another order
    wraps = "dli"
    function_arg = 2           # 1 is the first CALL argument
    pcb_arg = 1
    ssa_arg = 4                # the first SSA; every later argument is one too

    [wrappers.GETCUST]         # a wrapper that always does the same thing
    wraps = "dli"
    function = "GU"
    segments = ["CUSTOMER"]

With ``wraps`` alone the arguments are read in ``CBLTDLI``'s order
(function, PCB, I/O area, SSAs). As soon as one ``*_arg``, ``function`` or
``segments`` key is given, only what the table states is read.

This module holds the shape and its validation; ``lucille.cobol`` reads the
calls and ``lucille.scan`` stores them.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from lucille.core.config import ConfigError, ProjectFile, load_config

__all__ = ["DLI", "KINDS", "Wrapper", "load_wrappers", "wrappers_from"]

#: ``wraps = "dli"``: the program stands for ``CBLTDLI``.
DLI = "dli"
#: Every value ``wraps`` takes.
KINDS: tuple[str, ...] = (DLI,)
#: The subsystem a wrapper of each kind is an interface to.
SYSTEM_TYPES: dict[str, str] = {DLI: "IMS"}

_ARG_KEYS = ("function_arg", "pcb_arg", "io_area_arg", "ssa_arg")
_KEYS = frozenset({"wraps", "function", "segments", *_ARG_KEYS})
_PROGRAM = re.compile(r"[A-Z0-9@#$_-]{1,30}")
_SEGMENT = re.compile(r"[A-Z0-9@#$_-]{1,8}")


@dataclass(frozen=True)
class Wrapper:
    """One declared wrapper program.

    The ``*_arg`` positions count the CALL's ``USING`` arguments from 1;
    ``None`` means the wrapper takes no such argument. ``function`` and
    ``segments`` are fixed values, for a wrapper that always makes the same
    call.
    """

    program: str
    wraps: str = DLI
    function_arg: int | None = None
    pcb_arg: int | None = None
    io_area_arg: int | None = None
    ssa_arg: int | None = None
    function: str | None = None
    segments: tuple[str, ...] = ()

    @property
    def system_type(self) -> str:
        """The subsystem the wrapper is an interface to (``IMS``)."""
        return SYSTEM_TYPES[self.wraps]

    def ssa_arguments(self, arguments: Sequence[str]) -> list[str]:
        """The SSAs among a CALL's *arguments*: the one at ``ssa_arg`` and
        every later one, less the function code, PCB and I/O area when the
        wrapper takes those after its first SSA."""
        if not self.ssa_arg:
            return []
        other = {self.function_arg, self.pcb_arg, self.io_area_arg}
        return [
            name
            for position, name in enumerate(arguments, start=1)
            if position >= self.ssa_arg and position not in other
        ]


def _position(where: str, key: str, value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ConfigError(
            f"{where}: {key} must be a CALL argument position, 1 or more "
            f"(1 is the first argument), not {value!r}"
        )
    return int(value)


def _segments(where: str, value: Any) -> tuple[str, ...]:
    names = [value] if isinstance(value, str) else value
    if not isinstance(names, list) or not all(isinstance(n, str) for n in names):
        raise ConfigError(f"{where}: segments must be a list of segment names")
    out = tuple(n.strip().upper() for n in names)
    for name in out:
        if not _SEGMENT.fullmatch(name):
            raise ConfigError(
                f"{where}: {name!r} is not a segment name (1 to 8 characters)"
            )
    return out


def _wrapper(where: str, program: str, table: Mapping[str, Any]) -> Wrapper:
    unknown = sorted(set(table) - _KEYS)
    if unknown:
        raise ConfigError(
            f"{where}: unknown key {unknown[0]!r} (known: {', '.join(sorted(_KEYS))})"
        )
    wraps = table.get("wraps")
    if not isinstance(wraps, str) or wraps.lower() not in KINDS:
        raise ConfigError(
            f"{where}: wraps must be one of {', '.join(map(repr, KINDS))}, "
            f"not {wraps!r}"
        )
    function = table.get("function")
    if function is not None and (not isinstance(function, str) or not function.strip()):
        raise ConfigError(f'{where}: function must be a function code such as "GU"')
    stated = {
        key: table[key] for key in (*_ARG_KEYS, "function", "segments") if key in table
    }
    if not stated:  # CBLTDLI's own order
        return Wrapper(program, DLI, 1, 2, 3, 4)
    if "function" in table and "function_arg" in table:
        raise ConfigError(f"{where}: give function or function_arg, not both")
    if "segments" in table and "ssa_arg" in table:
        raise ConfigError(f"{where}: give segments or ssa_arg, not both")
    positions = {
        key: _position(where, key, table[key]) for key in _ARG_KEYS if key in table
    }
    fixed = list(positions.values())
    if len(set(fixed)) != len(fixed):
        raise ConfigError(f"{where}: two *_arg keys name the same argument")
    return Wrapper(
        program,
        DLI,
        positions.get("function_arg"),
        positions.get("pcb_arg"),
        positions.get("io_area_arg"),
        positions.get("ssa_arg"),
        function.strip().upper() if isinstance(function, str) else None,
        _segments(where, table["segments"]) if "segments" in table else (),
    )


def wrappers_from(project: ProjectFile | None) -> dict[str, Wrapper]:
    """The wrappers *project* declares, by program name in upper case; empty
    when it has no ``[wrappers]`` table. A table of the wrong shape is a
    :class:`~lucille.core.config.ConfigError` naming the file and the table."""
    if project is None:
        return {}
    tables = project.table("wrappers")
    if not tables:
        return {}
    out: dict[str, Wrapper] = {}
    for key, table in tables.items():
        where = f"{project.path}: [wrappers.{key}]"
        program = str(key).strip().upper()
        if not _PROGRAM.fullmatch(program):
            raise ConfigError(f"{where}: {key!r} is not a program name")
        if not isinstance(table, Mapping):
            raise ConfigError(f'{where} must be a table (wraps = "dli")')
        if program in out:
            raise ConfigError(f"{where}: {program} is declared twice")
        out[program] = _wrapper(where, program, table)
    return out


def load_wrappers(start_dir: Path | None = None) -> dict[str, Wrapper]:
    """The wrappers of the nearest config at or above *start_dir* (default:
    the current directory); empty when there is no config."""
    return wrappers_from(load_config(start_dir))
