"""IMS system definition (stage 1) macros: which program a transaction runs.

Reads the ``APPLCTN`` and ``TRANSACT`` macros of an IMS system definition.
Each ``TRANSACT`` belongs to the ``APPLCTN`` before it; that macro's ``PSB=``
(or ``GPSB=``) names the program, as it does for a message processing
program. ``SPA=(size,...)`` marks a conversational transaction.

The ``APPLCTN`` also says which IMS region runs the program
(:func:`parse_ims_applications`): ``PGMTYPE=TP`` (the default) a message
processing program (``MPP``), or a fast path program (``IFP``) with
``FPATH=YES`` or ``FPATH=<size>`` (the size of its expedited message
handler buffer, which makes it Fast Path exclusive too); ``PGMTYPE=BATCH`` a batch message processing program
(``BMP``), whose ``TRANSACT`` codes, when it has some, a transaction-oriented
BMP reads. A DL/I batch program (region ``DLI`` / ``DBB``) has no
``APPLCTN``: only its JCL says so.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from ._asm import AsmStatement, flatten, read_statements

__all__ = [
    "ImsApplicationDefinition",
    "ImsTransactionDefinition",
    "looks_like_ims_system_definition",
    "parse_ims_applications",
    "parse_ims_transactions",
]

#: A word APPLCTN anywhere: the cheap test before the statements are read.
_APPLCTN_WORD = re.compile(r"\bAPPLCTN\b", re.IGNORECASE)
#: A PSB or GPSB operand's value: a name (not ``&PSB`` nor empty).
_PSB_NAME = re.compile(r"^[A-Z0-9$#@]", re.IGNORECASE)
#: A macro definition (``MACRO`` ... ``MEND``): a macro library member.
_MACRO_HEADER = re.compile(r"^[ \t]+MACRO[ \t]*$", re.IGNORECASE | re.MULTILINE)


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


def _fast_path(value: str | None) -> bool:
    """``FPATH=YES``, or ``FPATH=<size>``: an EMH buffer size also makes the
    program Fast Path exclusive."""
    text = (value or "").strip().upper()
    return text == "YES" or text.isdigit() and int(text) > 0


@dataclass(frozen=True)
class ImsApplicationDefinition:
    """One ``APPLCTN`` macro: the program (its PSB), the IMS region type
    that runs it (``MPP``, ``IFP`` or ``BMP``), as ``PGMTYPE`` and ``FPATH``
    give it, and the transaction codes of the ``TRANSACT`` macros after it."""

    program: str
    region: str
    pgmtype: str
    line: int
    transactions: tuple[str, ...] = field(default=())


def looks_like_ims_system_definition(source: str) -> bool:
    """Whether *source* holds an ``APPLCTN`` macro call (an IMS stage 1
    system definition, or the part of one that defines applications)."""
    head = source[:200_000]
    if not _APPLCTN_WORD.search(head) or _MACRO_HEADER.search(head):
        return False
    # read as assembler statements, continuations joined (PSB= may be on
    # any continuation record); a comment record is no statement, and a
    # COBOL ``000200*    APPLCTN NAME IS ...`` names no PSB
    return any(
        stmt.operation == "APPLCTN"
        and _PSB_NAME.match(stmt.text("PSB") or stmt.text("GPSB") or "")
        for stmt in read_statements(head)
    )


def _first(value: object) -> str:
    """The first word of an operand (``(TP,1)`` -> ``TP``), upper-cased."""
    words = flatten(value) if isinstance(value, str | list) else []
    return str(words[0]).strip().upper() if words else ""


def _application(stmt: AsmStatement) -> ImsApplicationDefinition | None:
    psb = stmt.text("PSB") or stmt.text("GPSB")
    if not psb:
        return None
    pgmtype = _first(stmt.keyword("PGMTYPE")) or "TP"
    if pgmtype == "BATCH":
        region = "BMP"
    elif _fast_path(_first(stmt.keyword("FPATH"))):
        region = "IFP"
    else:
        region = "MPP"
    return ImsApplicationDefinition(
        psb.split(",")[0].upper(), region, pgmtype, stmt.line
    )


def parse_ims_applications(source: str) -> list[ImsApplicationDefinition]:
    """Every ``APPLCTN`` that names a program (``PSB=`` / ``GPSB=``), in
    order, with its region type and its ``TRANSACT`` codes."""
    found: list[ImsApplicationDefinition] = []
    current: ImsApplicationDefinition | None = None
    codes: list[str] = []

    def close() -> None:
        if current is not None:
            found.append(
                ImsApplicationDefinition(
                    current.program,
                    current.region,
                    current.pgmtype,
                    current.line,
                    tuple(codes),
                )
            )

    for stmt in read_statements(source):
        if stmt.operation == "APPLCTN":
            close()
            current, codes = _application(stmt), []
        elif stmt.operation == "TRANSACT" and current is not None:
            for code in flatten(stmt.keyword("CODE") or []):
                if str(code).upper() not in codes:
                    codes.append(str(code).upper())
    close()
    return found
