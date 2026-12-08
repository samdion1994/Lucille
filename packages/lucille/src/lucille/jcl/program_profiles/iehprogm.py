"""Profile for ``IEHPROGM`` — catalog/VTOC maintenance utility.

Control statements are read from ``SYSIN``: ``SCRATCH`` (delete),
``RENAME``, ``CATLG``, ``UNCATLG``, ``BLDG``, and ``CONNECT``.  Unlike the
read-only listing in IEHLIST, several of these commands mutate the catalog,
so — like :mod:`lucille.jcl.program_profiles.idcams` — the profile emits
:class:`~lucille.jcl.dataset_lifecycle.DatasetEvent` entries for
``SCRATCH``/``CATLG``/``UNCATLG``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ..dataset_lifecycle import DatasetEvent
from ..gdg import GdgDefinition
from ._control import ControlStatement, parse_control_statements, split_operands
from .base import ProgramAnalysis, ProgramProfile, _sysin_text

if TYPE_CHECKING:
    from ..model import Step

_OPERATIONS = frozenset({"SCRATCH", "RENAME", "CATLG", "UNCATLG", "BLDG", "CONNECT"})

#: The DatasetEvent each mutating command records:
#: (action, disp_status, disp_normal).
_EVENTS: dict[str, tuple[str, str, str]] = {
    "SCRATCH": ("DELETE", "OLD", "DELETE"),
    "CATLG": ("ALLOCATE", "NEW", "CATLG"),
    "UNCATLG": ("UNCATALOG", "OLD", "UNCATLG"),
}

_NOTES = {
    "BLDG": "BLDG (build generation data group index)",
    "CONNECT": "CONNECT (add user catalog connection)",
}


def _keyword(statement: ControlStatement, *names: str) -> str | None:
    """The first ``KEY=value`` operand of *statement* named one of *names*,
    continuations joined."""
    for operand in split_operands(statement.operands):
        key, _, value = operand.partition("=")
        if key.strip().upper() in names and value:
            return value.strip()
    return None


def _dsname(statement: ControlStatement) -> str | None:
    """The ``DSNAME=`` operand of *statement*, continuations joined."""
    return _keyword(statement, "DSNAME", "DSN")


def _note(operation: str, dsn: str, statement: ControlStatement) -> str:
    """The note for one command: ``MEMBER=`` narrows SCRATCH / RENAME to a
    member, and RENAME shows its ``NEWNAME=`` (#221)."""
    member = _keyword(statement, "MEMBER")
    target = f"{dsn}({member})" if member else dsn
    note = f"{operation} {target}"
    newname = _keyword(statement, "NEWNAME")
    if operation == "RENAME" and newname:
        note += f" -> {dsn}({newname})" if member else f" -> {newname}"
    return note


def iehprogm_gdg_indexes(step: Step) -> list[GdgDefinition]:
    """Each ``BLDG`` (build GDG index) control statement in an IEHPROGM *step*.

    Extracts ``INDEX=`` (base name), ``ENTRIES=`` (limit, or ``None``), and
    the bare flags ``EMPTY`` and ``DELETE`` (mapped to ``scratch``).
    """
    text = _sysin_text(step, card_images=True) or ""
    found: list[GdgDefinition] = []
    for statement in parse_control_statements(text, _OPERATIONS):
        if statement.operation != "BLDG":
            continue
        index = _keyword(statement, "INDEX")
        if not index:
            continue
        name = index.strip().strip("'").upper()
        entries = _keyword(statement, "ENTRIES")
        limit = int(entries) if entries and entries.isdigit() else None
        flags = {
            op.strip().upper()
            for op in split_operands(statement.operands)
            if "=" not in op
        }
        found.append(
            GdgDefinition(
                name,
                "IEHPROGM BLDG",
                limit,
                "EMPTY" in flags,
                "DELETE" in flags,
            )
        )
    return found


class IEHPROGMProfile(ProgramProfile):
    program_names = frozenset({"IEHPROGM"})

    def analyze(self, step: Step) -> ProgramAnalysis:
        # Card images whole: a DSNAME= on a column-72 continuation card
        # belongs to the statement above it (issue #113).
        text = _sysin_text(step, card_images=True) or ""
        events: list[DatasetEvent] = []
        notes: list[str] = []
        seen_notes: set[str] = set()

        for statement in parse_control_statements(text, _OPERATIONS):
            operation = statement.operation
            if operation in _NOTES:
                if operation not in seen_notes:
                    seen_notes.add(operation)
                    notes.append(_NOTES[operation])
                continue
            dsn = _dsname(statement)
            if operation not in _OPERATIONS or dsn is None:
                continue
            # SCRATCH ... MEMBER= removes one member, not the dataset.
            member_only = operation == "SCRATCH" and _keyword(statement, "MEMBER")
            if operation in _EVENTS and not member_only:
                action, status, normal = _EVENTS[operation]
                events.append(
                    DatasetEvent(
                        step_name=step.name or "",
                        dd_name="SYSIN",
                        action=action,
                        disp_status=status,
                        disp_normal=normal,
                        line_number=step.line_number,
                    )
                )
            notes.append(_note(operation, dsn, statement))

        summary = (
            f"IEHPROGM: {len(events)} dataset mutations, {len(notes)} commands"
            if events or notes
            else "IEHPROGM with no recognised commands"
        )
        return ProgramAnalysis(
            program="IEHPROGM",
            step_name=step.name or "",
            summary=summary,
            dataset_events=events,
            notes=notes,
            raw_control=_sysin_text(step),
        )
