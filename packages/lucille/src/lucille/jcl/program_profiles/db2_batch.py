"""Profile for DB2 batch SQL processors (``DSNTEP2`` / ``DSNTEP4`` / ``DSNTIAD``
/ ``DSNTIAUL``).

These programs are usually driven by the DSN command processor and read their
work from ``SYSIN`` (dynamic SQL) — and occasionally name an application
program via ``RUN PROGRAM(...)`` or a ``CALL``.  Like
:class:`~lucille.jcl.program_profiles.ikjeft01.IKJEFT01Profile`, this profile
surfaces embedded SQL and any invoked application program so dependency
analysis does not stop at the DB2 driver.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ._invoked import collect_control_text, invoked_and_sql_notes
from .base import ProgramAnalysis, ProgramProfile

if TYPE_CHECKING:
    from ..model import Step


class DB2BatchProfile(ProgramProfile):
    program_names = frozenset({"DSNTEP2", "DSNTEP4", "DSNTIAD", "DSNTIAUL"})

    def analyze(self, step: Step) -> ProgramAnalysis:
        # Unlike IKJEFT01's, this driver's SYSIN is its own control text: the
        # SQL it runs, where ``CALL proc`` runs a stored procedure (#224 keeps
        # it here and drops it from the TSO command scan only), so ``CALL``
        # is read as SQL: ``CALL PROC(1)`` calls PROC (#256).
        combined = collect_control_text(step, include_sysin=True)
        invoked, notes = invoked_and_sql_notes(step, combined, sql_call=True)

        summary = (
            f"{step.program}: {len(notes)} DB2 batch operations"
            if notes
            else f"{step.program} with no recognised SYSIN content"
        )
        return ProgramAnalysis(
            program=step.program or "DSNTEP2",
            step_name=step.name or "",
            summary=summary,
            dataset_events=[],
            notes=notes,
            raw_control=combined or None,
            invoked_programs=[p.name for p in invoked],
        )
