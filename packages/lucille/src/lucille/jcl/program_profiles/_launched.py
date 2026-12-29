"""The program a launcher step really runs.

``EXEC PGM=`` names the launcher, not the application:

- a TSO batch step (``IKJEFT01`` / ``IKJEFT1A`` / ``IKJEFT1B``) runs what its
  commands name, in ``PARM`` or the in-stream ``SYSTSIN``: ``RUN PROGRAM(x)``
  and ``CALL x`` a program, ``%x`` / ``EX lib(x)`` a REXX exec or CLIST
  (:func:`~lucille.jcl.program_profiles._invoked.extract_invoked_programs`);
- an IMS region controller (``DFSRRC00`` / ``DFSRRC02``) of a batch region
  (``BMP`` / ``DLI`` / ``DBB``) runs the second ``PARM`` field, with the PSB
  third; a message region's ``PARM`` names no program (#173);
- ``BPXBATCH`` runs the program of ``PGM name`` in ``STDPARM`` or ``PARM``.

This is the one copy of those rules: the profiles, the COBOL JCL model,
field lineage, ``lu scan`` and the mock job runner all read them here.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

from ..sql_detector import TSO_BATCH_PROGRAMS
from ..utils import control_card_text, split_source_lines
from ._invoked import extract_invoked_programs
from .base import _concatenated_inline_data

if TYPE_CHECKING:
    from ..model import Step

#: TSO terminal monitor programs: their commands name what runs.
TSO_LAUNCHERS = TSO_BATCH_PROGRAMS
#: IMS region controllers: a batch region's ``PARM`` names the program.
IMS_LAUNCHERS = frozenset({"DFSRRC00", "DFSRRC02"})
#: The z/OS UNIX batch runner: ``PGM name`` in its parameters.
USS_LAUNCHERS = frozenset({"BPXBATCH"})
#: The batch REXX runner: the first word of ``PARM`` names the exec.
REXX_LAUNCHERS = frozenset({"IRXJCL"})
_EXEC_NAME = re.compile(r"^[A-Z@#$][A-Z0-9@#$]{0,7}$")
#: TSO commands a ``PARM`` may start with: any other first word is an exec
#: or CLIST run implicitly (``PARM='MYEXEC'``, the ``%`` left out).
_TSO_COMMANDS = frozenset(
    "ALLOC ALLOCATE ALTLIB ATTRIB CALL CANCEL DELETE DEL DSN EDIT EX EXEC FREE"
    " HELP ISPSTART ISPF LINK LISTALC LISTA LISTBC LISTCAT LISTC LISTDS LISTD"
    " LOADGO LOGOFF OUTPUT PRINTDS PROFILE PROTECT RECEIVE RENAME REN RUN SEND"
    " SMCOPY STATUS SUBMIT SUB TERMINAL TIME TRANSMIT XMIT WHEN"
    " OSHELL OMVS BPXBATCH SDSF SE".split()
)
#: Every program whose step runs another program.
LAUNCHERS = TSO_LAUNCHERS | IMS_LAUNCHERS | USS_LAUNCHERS

#: IMS batch and utility region types whose ``PARM`` names the program second
#: and the PSB (or DBD, for utility regions) third.
IMS_UTILITY_REGIONS = frozenset({"ULU", "UDR", "UPB"})
IMS_BATCH_REGIONS = frozenset({"BMP", "DLI", "DBB"}) | IMS_UTILITY_REGIONS


@dataclass(frozen=True)
class LaunchedProgram:
    """A program (or REXX exec) a launcher step runs.

    Attributes:
        name: Upper-cased program, load-module or exec name.
        via: How it was found: ``"RUN PROGRAM"``, ``"CALL"`` or ``"EXEC"``
            (TSO commands), ``"PARM"`` (IMS region), ``"PGM"`` (BPXBATCH).
        kind: ``"program"``, or ``"exec"`` for a REXX exec / CLIST.
        region: The IMS region type, for ``via == "PARM"``.
        psb: The IMS PSB name, when the ``PARM`` codes one.
    """

    name: str
    via: str
    kind: str = "program"
    region: str | None = None
    psb: str | None = None


def parm_text(parm: object, sep: str = " ") -> str:
    """A ``PARM`` as one string: ``PARM=(a,b)`` arrives as a list, joined
    with *sep*; ``PARM='text'`` as the string itself."""
    if isinstance(parm, list | tuple):
        return sep.join(str(part) for part in parm)
    return str(parm) if parm else ""


def ims_parm_fields(parm: object) -> list[str]:
    """The comma-separated fields of an IMS region ``PARM``, upper-cased.

    *parm* is the parsed list of sub-parameters or the text, quoted
    (``'BMP,PROG,PSB'``) or parenthesised (``(BMP,PROG,PSB)``) or not;
    quotes and parentheses around the text and each field are dropped.
    """
    text = parm_text(parm, ",").strip().strip("()'\"")
    return [field.strip("()'\" ").upper() for field in text.split(",")]


def ims_region_names_program(region: str) -> bool:
    """Whether an IMS region type's ``PARM`` names the program second: a
    batch region (``BMP`` / ``DLI`` / ``DBB``), or a region type left empty
    or as an unresolved symbol (``&RGN``), which may be one."""
    return not region or region.startswith("&") or region in IMS_BATCH_REGIONS


def ims_batch_program(parm: object) -> LaunchedProgram | None:
    """The application program of an IMS region ``PARM``, or None.

    The second field when the first is a batch region type (``BMP`` /
    ``DLI`` / ``DBB``), empty or an unresolved symbol; any other region
    type (``MSG``, ``IFP``) serves transactions and names no program (#173).
    """
    fields = ims_parm_fields(parm)
    region = fields[0]
    if not ims_region_names_program(region):
        return None
    if len(fields) < 2 or not fields[1]:
        return None
    psb = fields[2] if len(fields) > 2 and fields[2] else None
    return LaunchedProgram(name=fields[1], via="PARM", region=region or None, psb=psb)


def _bpxbatch_program(text: str) -> LaunchedProgram | None:
    """The program of BPXBATCH's ``PGM path-or-name args``; None for ``SH``."""
    parts = text.split(None, 2)
    if len(parts) < 2 or parts[0].upper() != "PGM":
        return None
    return LaunchedProgram(name=parts[1].rsplit("/", 1)[-1].upper(), via="PGM")


def _implicit_exec(parm: object) -> LaunchedProgram | None:
    """The exec a TSO ``PARM`` runs by name alone (``PARM='E4 ARG'``): its
    first word, when that is a member name and no TSO command."""
    words = parm_text(parm).strip("'\" ").split()
    first = words[0].upper() if words else ""
    if not _EXEC_NAME.match(first) or first in _TSO_COMMANDS:
        return None
    return LaunchedProgram(name=first, via="EXEC", kind="exec")


def launched_programs(
    program: str | None, *, parm: object = None, control_text: str | None = None
) -> list[LaunchedProgram]:
    """What a step with ``PGM=program`` runs on its behalf, each once.

    A TSO launcher's finds come grouped by construct, each group in text
    order: every ``RUN PROGRAM``, then every ``CALL``, then every exec.

    Args:
        program: The step's ``PGM=`` value.
        parm: The step's ``PARM``, as text or the parsed list.
        control_text: For a TSO launcher, its ``SYSTSIN`` commands; for
            BPXBATCH, its in-stream ``STDPARM`` (which overrides *parm*;
            pass None when there is none).

    Returns:
        Empty for a program that launches nothing, and for a launcher whose
        input names no program.
    """
    name = (program or "").upper()
    if name in TSO_LAUNCHERS:
        # PARM carries the same TSO command stream as SYSTSIN; a numbered
        # card image loses its sequence area first, so a trailing ``-``
        # still continues the line.
        cards = control_card_text(control_text) if control_text else ""
        text = "\n".join(t for t in (parm_text(parm), cards) if t)
        found = [
            LaunchedProgram(
                name=one.name,
                via=one.via,
                kind="exec" if one.via == "EXEC" else "program",
            )
            for one in extract_invoked_programs(text)
        ]
        implicit = _implicit_exec(parm)
        if implicit and all(f.name != implicit.name for f in found):
            found.append(implicit)
        return found
    if name in IMS_LAUNCHERS:
        launched = ims_batch_program(parm)
        return [launched] if launched else []
    if name in USS_LAUNCHERS:
        text = control_text if control_text is not None else parm_text(parm)
        bpx = _bpxbatch_program(text)
        return [bpx] if bpx else []
    if name in REXX_LAUNCHERS:
        # IRXJCL runs the exec its PARM names first: PARM='EXEC args'
        words = parm_text(parm).strip("'\" ").split()
        exec_name = words[0].upper() if words else ""
        if _EXEC_NAME.match(exec_name):
            return [LaunchedProgram(name=exec_name, via="PARM", kind="exec")]
    return []


def step_launched_programs(step: Step) -> list[LaunchedProgram]:
    """:func:`launched_programs` of a parsed lu jcl *step*: its ``PARM``
    and the in-stream ``SYSTSIN`` (TSO) or ``STDPARM`` (BPXBATCH).

    A ``STDPARM`` naming a dataset or file is not read, so BPXBATCH then
    runs nothing known.
    """
    program = (step.program or "").upper()
    parm = step.parameters.get("PARM")
    if program in TSO_LAUNCHERS:
        text = _concatenated_inline_data(step, "SYSTSIN")
        return launched_programs(program, parm=parm, control_text=text)
    if program in USS_LAUNCHERS:
        if step.get_dd("STDPARM") is None:
            return launched_programs(program, parm=parm)
        data = _concatenated_inline_data(step, "STDPARM")
        if not data:
            return []
        records = (line.rstrip() for line in split_source_lines(data))
        stdparm = " ".join(r for r in records if r).strip()
        return launched_programs(program, parm=parm, control_text=stdparm)
    return launched_programs(program, parm=parm)


__all__ = [
    "IMS_BATCH_REGIONS",
    "IMS_UTILITY_REGIONS",
    "IMS_LAUNCHERS",
    "LAUNCHERS",
    "TSO_LAUNCHERS",
    "USS_LAUNCHERS",
    "REXX_LAUNCHERS",
    "LaunchedProgram",
    "ims_batch_program",
    "ims_parm_fields",
    "ims_region_names_program",
    "launched_programs",
    "parm_text",
    "step_launched_programs",
]
