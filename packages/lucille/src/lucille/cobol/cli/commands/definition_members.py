"""The definition members ``check dclgen --ddl`` and ``analyze ims-dli --psb / --dbd``
read: COBOL checks against the DB2 DDL and the IMS PSB/DBD, read through
``lucille.defs`` (the ``lu defs`` command itself is ``lucille.workspace``'s)."""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING, Any

from .._common import _fail, _read_source

if TYPE_CHECKING:
    from lucille.defs.api import (
        DdlDefinitions,
        ImsDatabase,
        ProgramSpecificationBlock,
    )


def _warn_definition(path: str, warnings: list[dict[str, Any]]) -> None:
    """Pass a definition parser's warnings on, on stderr."""
    for warning in warnings:
        line = warning.get("line")
        where = f"{path}:{line}" if line else path
        print(f"warning: {where}: {warning.get('message')}", file=sys.stderr)


def _load_ddl(paths: list[str]) -> list[DdlDefinitions]:
    """``--ddl`` members, each required to define at least one table."""
    from lucille.defs.api import parse_ddl

    loaded = []
    for path in paths:
        ddl = parse_ddl(_read_source(path))
        if not ddl.tables:
            _fail(f"--ddl {path}: no CREATE TABLE in it")
        _warn_definition(path, ddl.warnings)
        loaded.append(ddl)
    return loaded


def _load_psb(path: str, program_id: str | None) -> ProgramSpecificationBlock:
    """The ``--psb`` member's PSB: its only one, else the one named after the
    program (``PSBNAME=`` is conventionally the program name)."""
    from lucille.defs.api import parse_psb

    parsed = parse_psb(_read_source(path))
    _warn_definition(path, parsed.warnings)
    if not parsed.psbs:
        _fail(f"--psb {path}: no PCB or PSBGEN statement in it")
    if len(parsed.psbs) == 1:
        return parsed.psbs[0]
    wanted = (program_id or "").upper()
    for psb in parsed.psbs:
        if psb.name and psb.name.upper() == wanted:
            return psb
    names = ", ".join(psb.name or "(unnamed)" for psb in parsed.psbs)
    _fail(
        f"--psb {path}: holds {len(parsed.psbs)} PSBs ({names}) and none is "
        f"named after the program ({program_id or 'no PROGRAM-ID'}); pass a "
        "member holding only the program's PSB"
    )


def _load_dbds(paths: list[str]) -> list[ImsDatabase]:
    """``--dbd`` members, each required to define at least one DBD."""
    from lucille.defs.api import parse_dbd

    loaded: list[ImsDatabase] = []
    for path in paths:
        parsed = parse_dbd(_read_source(path))
        _warn_definition(path, parsed.warnings)
        if not parsed.databases:
            _fail(f"--dbd {path}: no DBD statement in it")
        loaded.extend(parsed.databases)
    return loaded
