"""The DDs a utility step writes whatever their ``DISP`` says.

An existing dataset (a VSAM cluster, a preallocated file) is coded ``SHR``
or ``OLD`` and still loaded by a sort's ``SORTOUT`` or ``OUTFIL``, by
IEBGENER's ``SYSUT2`` or by an IDCAMS ``REPRO OUTFILE(dd)``. DISP alone
reads those DDs as reads; the JCL lineage and the scan ask this first.
"""

from __future__ import annotations

from typing import Any

#: Program names of the sorts and of the copy utilities.
SORT_PROGRAMS = frozenset({"SORT", "DFSORT", "ICEMAN", "SORTD", "SYNCSORT"})
COPY_PROGRAMS = frozenset({"IEBGENER", "ICEGENER"})


def utility_output_dds(step: Any) -> dict[str, str]:
    """DD name -> what writes it, for the DDs the utility *step* runs writes
    by its own rules: a sort's ``SORTOUT``, ``SORTOFnn`` and ``OUTFIL
    FNAMES=`` DDs, IEBGENER's ``SYSUT2``, the DD an IDCAMS ``REPRO
    OUTFILE(dd)`` names. Empty for a program that is none of these."""
    from .program_profiles.idcams import idcams_command_uses
    from .program_profiles.sort import sort_output_ddnames

    program = (getattr(step, "program", None) or "").strip().upper()
    names = [(dd.name or "").upper() for dd in step.dd_statements]
    if program in SORT_PROGRAMS:
        outputs = sort_output_ddnames(step)
        return {n: program for n in names if n and n in outputs}
    if program in COPY_PROGRAMS:
        return {n: program for n in names if n == "SYSUT2"}
    if program == "IDCAMS":
        return {
            dd.upper(): f"IDCAMS {command}"
            for role, _, dd, command in idcams_command_uses(step)
            if role == "write" and dd.upper() != "SYSIN"
        }
    return {}
