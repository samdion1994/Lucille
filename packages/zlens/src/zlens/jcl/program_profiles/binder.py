"""Profile for ``IEWL`` / ``HEWL`` — the Binder / Linkage Editor.

Control statements are read from ``SYSIN`` (or, when absent, ``SYSLIN``):
``INCLUDE`` pulls in an object/load module, ``ENTRY`` sets the entry point,
``NAME`` names the output load module member, and ``LIBRARY``/``ALIAS``
add search libraries and alternate names.  Output lands on ``SYSLMOD``.

Also matches ``IEWBLINK`` (the modern Binder entry point) and the
load-and-go Program Loader — ``IEWLDRGO``/``HEWLDRGO``, commonly invoked
under the alias ``LOADER`` — which accepts the same INCLUDE/LIBRARY/ENTRY
control statements but loads and executes the module directly instead of
producing a permanent ``SYSLMOD`` member.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ..utils import control_card_text
from ._control import parse_control_statements, split_operands
from .base import ProgramAnalysis, ProgramProfile, _concatenated_inline_data

if TYPE_CHECKING:
    from ..model import Step

# Binder control statement operations (z/OS MVS Program Management: User's
# Guide, "Binder control statements"); an operation coded in column 1 is
# still read as the operation.
_OPERATIONS = frozenset(
    {
        "ALIAS",
        "AUTOCALL",
        "CHANGE",
        "ENTRY",
        "EXPAND",
        "IDENTIFY",
        "IMPORT",
        "INCLUDE",
        "INSERT",
        "LIBRARY",
        "MODE",
        "NAME",
        "ORDER",
        "OVERLAY",
        "PAGE",
        "RENAME",
        "REPLACE",
        "SETCODE",
        "SETOPT",
        "SETSSI",
    }
)


def _symbol(operands: str) -> str:
    """The name an ENTRY/NAME statement gives: ``PGMA`` of ``PGMA(R)``."""
    return operands.partition("(")[0]


def _module_count(include_operands: str) -> int:
    """How many modules one INCLUDE statement names (issue #112).

    ``ddname(m1,m2,m3)`` names one module per member; a bare ``ddname``
    (a sequential object dataset or a whole member) counts as one.
    """
    count = 0
    for operand in split_operands(include_operands):
        _, paren, members = operand.partition("(")
        if paren:
            count += max(len(split_operands(members.rstrip(")"))), 1)
        else:
            count += 1
    return count


def _control_text(step: Step) -> str:
    """The in-stream control statements: SYSIN's, else SYSLIN's, each read
    across its concatenation, since the statements usually follow the
    compiler's object dataset as an unnamed ``DD *`` under SYSLIN (#214)."""
    for dd_name in ("SYSIN", "SYSLIN"):
        data = _concatenated_inline_data(step, dd_name)
        if data:
            return control_card_text(data)
    return ""


class BinderProfile(ProgramProfile):
    program_names = frozenset(
        {"IEWL", "HEWL", "IEWBLINK", "IEWLDRGO", "HEWLDRGO", "LOADER"}
    )

    def analyze(self, step: Step) -> ProgramAnalysis:
        text = _control_text(step)
        notes: list[str] = []

        # Logical statements, so an operand list continued on the next
        # record (trailing comma or column 72) is read whole (#229).
        statements = parse_control_statements(text, _OPERATIONS)

        def operands_of(operation: str) -> list[str]:
            return [
                s.operands
                for s in statements
                if s.operation == operation and s.operands
            ]

        includes = operands_of("INCLUDE")
        modules = sum(_module_count(operands) for operands in includes)
        if includes:
            notes.append(f"INCLUDE {', '.join(includes)}")
        notes.extend(f"ENTRY {_symbol(o)}" for o in operands_of("ENTRY"))
        notes.extend(f"NAME {_symbol(o)}" for o in operands_of("NAME"))
        notes.extend(f"LIBRARY {o}" for o in operands_of("LIBRARY"))
        notes.extend(f"ALIAS {o}" for o in operands_of("ALIAS"))

        syslmod = step.get_dd("SYSLMOD")
        if syslmod and syslmod.dataset_name:
            notes.append(f"output module: {syslmod.dataset_name}")

        summary = (
            f"{step.program}: link-edits {modules} object module(s)"
            if notes
            else f"{step.program} with no recognised control statements"
        )
        return ProgramAnalysis(
            program=step.program or "IEWL",
            step_name=step.name or "",
            summary=summary,
            dataset_events=[],
            notes=notes,
            raw_control=text or None,
        )
