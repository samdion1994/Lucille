"""
Base types for the program-profile registry.

A *program profile* analyses a single :class:`~lucille.jcl.model.Step` according
to the semantics of its program — e.g. IDCAMS, SORT, IEBGENER.  Profiles
produce :class:`ProgramAnalysis` reports that summarise what the step will
do (datasets created, deleted, sorted, copied, etc.) without running the
program.

This is a tiny, pluggable framework intended to grow one program at a time.
The built-in profiles live in sibling modules; register new profiles via
:func:`lucille.jcl.program_profiles.registry.register_profile`.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from ..dataset_lifecycle import (
    DatasetEvent,
    _action_from_disp,
)
from ..disposition import parse_disposition
from ..utils import control_card_text

if TYPE_CHECKING:
    from ..model import DDStatement, Step


@dataclass
class ProgramAnalysis:
    """Result of analysing one step.

    Attributes:
        program: Program name the profile matched on.
        step_name: Name of the analysed step (or empty string).
        summary: Short human-readable summary.
        dataset_events: DatasetEvents derived from program semantics (may
            duplicate or extend those produced by
            :func:`lucille.jcl.dataset_lifecycle.analyze_dataset_lifecycle`).
        notes: Free-form annotations (e.g. "SORT with INCLUDE filter").
        raw_control: The raw SYSIN text that was parsed (if any).
        invoked_programs: Application programs the step actually runs that are
            named inside the control text or the PARM rather than on
            ``EXEC PGM=`` — e.g. a program named in a DSN ``RUN PROGRAM(...)``
            subcommand, a TSO ``CALL`` under IKJEFT01, or the application
            program of an IMS BMP/DLI/DBB region's PARM.  Upper-cased and
            de-duplicated.
    """

    program: str
    step_name: str = ""
    summary: str = ""
    dataset_events: list[DatasetEvent] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    raw_control: str | None = None
    invoked_programs: list[str] = field(default_factory=list)


class ProgramProfile(ABC):
    """Abstract base for per-program analysis plugins."""

    #: Frozenset of uppercase program names this profile claims to handle.
    program_names: frozenset[str] = frozenset()

    def handles(self, program_name: str | None) -> bool:
        """Return True if this profile should run for *program_name*."""
        if not program_name:
            return False
        return program_name.upper() in self.program_names

    @abstractmethod
    def analyze(self, step: Step) -> ProgramAnalysis:
        """Analyse *step* and return a :class:`ProgramAnalysis`."""
        raise NotImplementedError


def _dd_event(
    step: Step,
    dd_name: str,
    dd: DDStatement,
    *,
    default_status: str,
) -> DatasetEvent:
    """Build a :class:`DatasetEvent` for *dd* from the DISP the JCL states.

    A profile knows what its program *does* with a DD — IEBGENER reads
    SYSUT1 and writes SYSUT2 — but not on what terms, and the two are
    separate facts.  ``//SYSUT2 DD DSN=OUT,DISP=MOD`` appends to an existing
    dataset; reporting it as ``ALLOCATE``/``NEW`` because SYSUT2 is "the
    output" tells a lifecycle consumer the step creates the dataset, which
    is how a dataset written by an earlier step reads as clobbered here.

    So the action and the status both come from the DD's own DISP, through
    the same :func:`_action_from_disp` mapping
    :func:`~lucille.jcl.dataset_lifecycle.analyze_dataset_lifecycle` uses, and
    *default_status* only fills in for a DD that states no DISP at all (or
    states one that has not been substituted yet, e.g. ``DISP=&STATUS``, in
    which case the unresolved token is still reported verbatim).
    """
    status, _, _ = parse_disposition(dd.disposition)
    status = status or default_status
    action = _action_from_disp(status)
    if action == "UNKNOWN":
        action = _action_from_disp(default_status)
    return DatasetEvent(
        step_name=step.name or "",
        dd_name=dd_name,
        action=action,
        disp_status=status,
        line_number=dd.line_number,
    )


def _concatenation(step: Step, dd_name: str) -> list[DDStatement]:
    """The DD named *dd_name* and the unnamed DDs concatenated to it.

    A concatenation is coded as a named DD followed by DDs with a blank
    name field; it ends at the next named DD.
    """
    members: list[DDStatement] = []
    current: str | None = None
    target = dd_name.upper()
    for dd in step.dd_statements:
        if dd.name:
            current = dd.name.upper()
        if current == target:
            members.append(dd)
    return members


def _concatenated_inline_data(
    step: Step, dd_name: str, _seen: frozenset[str] = frozenset()
) -> str | None:
    """The in-stream data of *dd_name* and of the unnamed DDs concatenated
    to it, joined in order (#214): ``//SYSIN DD DSN=...`` followed by an
    unnamed ``DD *`` still hands the program the in-stream records.

    Also follows ``DDNAME=target`` forward references (per IBM z/OS JCL),
    guarding against self- or cyclic references.
    """
    seen = _seen | {dd_name.upper()}
    parts: list[str] = []
    for dd in _concatenation(step, dd_name):
        if dd.inline_data:
            parts.append(dd.inline_data)
            continue
        ref = dd.parameters.get("DDNAME")
        if not isinstance(ref, str):
            continue
        target = ref.strip().upper()
        if target and target not in seen:
            referred = _concatenated_inline_data(step, target, seen)
            if referred:
                parts.append(referred)
    return "\n".join(parts) if parts else None


def _sysin_text(step: Step, *, card_images: bool = False) -> str | None:
    """Return the in-stream data of the step's SYSIN DD (and of any ``DD *``
    concatenated to it, or referred to via ``DDNAME=``), or None if none.

    The records are cut to columns 1-71 (:func:`control_card_text`) unless
    *card_images* is set, for a reader that handles columns 72-80 itself.
    """
    data = _concatenated_inline_data(step, "SYSIN")
    if data is None:
        return None
    return data if card_images else control_card_text(data)


__all__ = [
    "ProgramAnalysis",
    "ProgramProfile",
    "_concatenated_inline_data",
    "_concatenation",
    "_dd_event",
    "_sysin_text",
]
