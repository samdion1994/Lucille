"""Profile for ``IKJEFT01`` / ``IKJEFT1B`` (TSO batch).

These programs run TSO commands from the SYSTSIN DD.  They are very
commonly used to invoke DB2's ``DSN`` command processor for binding
packages or running SQL from a batch job.  The profile reuses
:func:`~lucille.jcl.sql_detector.detect_sql_in_step` to surface any embedded
SQL (in SYSTSIN only DB2 subcommands such as ``BIND`` count -- a TSO
``DELETE`` / ``ALTER`` is a dataset command), and recognises common DSN
subcommands.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from ._invoked import (
    _mask_literals,
    _normalize_control_text,
    collect_control_text,
    invoked_and_sql_notes,
)
from ._launched import TSO_LAUNCHERS
from .base import ProgramAnalysis, ProgramProfile

if TYPE_CHECKING:
    from ..model import Step

_RE_DSN = re.compile(r"\bDSN\s+SYSTEM\s*\(\s*([A-Z0-9]+)\s*\)", re.IGNORECASE)
_RE_BIND = re.compile(r"\bBIND\s+(?:PACKAGE|PLAN)\b", re.IGNORECASE)


_RE_TSO_DELETE = re.compile(r"^\s*DEL(?:ETE)?\s+(?=\S)", re.IGNORECASE)


def tso_delete_names(step: Step) -> list[str]:
    """The datasets a TSO ``DELETE 'X'`` / ``DELETE (A B)`` in the step's
    SYSTSIN names (quotes taken off; an unquoted name is used as written,
    without the TSO prefix)."""
    names: list[str] = []
    text = _normalize_control_text(collect_control_text(step))
    for line in text.splitlines():
        match = _RE_TSO_DELETE.match(line)
        if match is None:
            continue
        names.extend(_delete_operands(line[match.end() :]))
    return names


def _delete_operands(text: str) -> list[str]:
    """The names of a TSO DELETE operand: one name or a parenthesized list,
    each quoted or not, a member in parentheses kept whole
    (``('PROD.LIB(M1)' 'PROD.LIB(M2)')``)."""
    text = text.strip()
    listed = text.startswith("(")
    names: list[str] = []
    current, depth, quote = "", 0, False
    for char in text[1:] if listed else text:
        if quote:
            quote = char != "'"
            current += char
        elif char == "'":
            quote = True
            current += char
        elif char == "(":
            depth += 1
            current += char
        elif char == ")" and depth:
            depth -= 1
            current += char
        elif char == ")" or (char in " ,\t" and not depth):
            if current:
                names.append(current)
                current = ""
            if char == ")" or not listed:
                break
        else:
            current += char
    if current and not quote:
        names.append(current)
    return [n.strip("'").upper() for n in names if n.strip("'")]


class IKJEFT01Profile(ProgramProfile):
    program_names = TSO_LAUNCHERS

    def analyze(self, step: Step) -> ProgramAnalysis:
        combined = collect_control_text(step)
        # Scan the commands, not the text as coded: a comment is not a
        # command, and ``DSN -`` continued onto ``SYSTEM(DB2P)`` is one.
        # extract_invoked_programs reads RUN PROGRAM / CALL the same way.
        # Quoted parameter strings are blanked: ``'X DSN SYSTEM(A)'`` is
        # data, not a DSN command (#255).
        commands = _mask_literals(_normalize_control_text(combined))

        notes: list[str] = []
        for m in _RE_DSN.finditer(commands):
            notes.append(f"DSN SYSTEM({m.group(1).upper()})")
        if _RE_BIND.search(commands):
            notes.append("BIND PACKAGE/PLAN")

        # Application programs invoked from the control stream (RUN PROGRAM /
        # CALL) — the real targets hidden behind the IKJEFT01 wrapper — plus any
        # embedded SQL recovered from the same control text.
        invoked, control_notes = invoked_and_sql_notes(step, combined)
        notes.extend(control_notes)
        from .command_uses import tso_command_uses

        notes.extend(
            f"{command} {dsn}" for _role, dsn, _dd, command in tso_command_uses(step)
        )

        summary = (
            f"{step.program}: {len(notes)} TSO/DSN commands"
            if notes
            else f"{step.program} with no recognised TSO commands"
        )
        return ProgramAnalysis(
            program=step.program or "IKJEFT01",
            step_name=step.name or "",
            summary=summary,
            dataset_events=[],
            notes=notes,
            raw_control=combined or None,
            invoked_programs=[p.name for p in invoked],
        )
