"""IMS system definition (stage 1) macros: which program a transaction runs.

Reads the ``APPLCTN`` and ``TRANSACT`` macros of an IMS system definition.
Each ``TRANSACT`` belongs to the ``APPLCTN`` before it; that macro's ``PSB=``
(or ``GPSB=``) names the program, as it does for a message processing
program. ``SPA=(size,...)`` marks a conversational transaction.
"""

from __future__ import annotations

from dataclasses import dataclass

from ._asm import flatten, read_statements

__all__ = ["ImsTransactionDefinition", "parse_ims_transactions"]


@dataclass(frozen=True)
class ImsTransactionDefinition:
    """One transaction code of a ``TRANSACT`` macro."""

    code: str
    program: str
    spa: int
    line: int


def parse_ims_transactions(source: str) -> list[ImsTransactionDefinition]:
    """Every transaction code the APPLCTN / TRANSACT macros define, in order."""
    found: list[ImsTransactionDefinition] = []
    program: str | None = None
    for stmt in read_statements(source):
        if stmt.operation == "APPLCTN":
            psb = stmt.text("PSB") or stmt.text("GPSB")
            program = psb.upper() if psb else None
        elif stmt.operation == "TRANSACT" and program:
            spa = flatten(stmt.keyword("SPA") or [])
            size = int(spa[0]) if spa and str(spa[0]).isdigit() else 0
            for code in flatten(stmt.keyword("CODE") or []):
                found.append(
                    ImsTransactionDefinition(
                        str(code).upper(), program, size, stmt.line
                    )
                )
    return found
