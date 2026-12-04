"""What an online program hands back to CICS, as `*> STUB EXPECT` lines.

A mocked EXEC CICS command returns nothing the test can read, so a
generated case for an online program used to check nothing. What the
program sends is still in its storage when the case's PERFORM returns: the
map a SEND MAP sends, the text of a SEND TEXT, the COMMAREA and the next
transaction of a RETURN, the program an XCTL names, the record a WRITE
writes. This module names those fields; `run --record-expectations` turns
each stub into an EXPECT on the value the run left there.

The value recorded is the field's value after the PERFORM, not at the
moment of the command: a program that sends a map and then changes the
field shows the later value.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Any

from lucille.mock.dsl.generator._context import ProgramContext
from lucille.mock.dsl.generator.cics import _cics_operand_name
from lucille.mock.dsl.stub_expectations import COUNT_NOT_EXACT
from lucille.mock.model import MockCategory, MockDirective

#: Commands that pass a COMMAREA on (to the next task, or to a program).
_COMMAREA_COMMANDS = frozenset({"RETURN", "XCTL", "LINK", "START"})
#: Options naming where control goes next, checked when a data item holds
#: the name (a literal is already pinned by the mock's own key).
_NEXT_OPTIONS = ("TRANSID", "PROGRAM")
#: The most fields one case checks for one group (a map, a COMMAREA). A
#: large map has hundreds; the rest are named in a NOTE.
MAX_FIELDS_PER_GROUP = 40

_WORD_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]*")
_PROCEDURE_RE = re.compile(r"^\s*PROCEDURE\s+DIVISION\b", re.IGNORECASE)


def _procedure_words(lines: list[str]) -> set[str]:
    """Every word of the PROCEDURE DIVISION, uppercased."""
    words: set[str] = set()
    inside = False
    for line in lines:
        if not inside:
            inside = _PROCEDURE_RE.match(line) is not None
            continue
        words.update(word.upper() for word in _WORD_RE.findall(line))
    return words


def _command(statement: Any) -> str:
    return str(getattr(statement, "_cics_command", "") or "").upper()


def _sent_operands(statement: Any) -> list[tuple[str, str]]:
    """(data name, what it is) for each operand `statement` sends."""
    command = _command(statement)
    options = {
        str(option).upper(): value
        for option, value in (getattr(statement, "options", None) or {}).items()
    }
    sent: list[tuple[str, str]] = []
    source = _cics_operand_name(options.get("FROM"))
    if source is not None:
        sent.append((source, "sent by"))
    elif command == "SEND" and "MAP" in options:
        # SEND MAP('NAME') with no FROM sends the map's own output area,
        # which BMS names NAME followed by O.
        literal = str(options.get("MAP") or "").strip().strip("'\"").strip()
        if literal and _cics_operand_name(options.get("MAP")) is None:
            sent.append((f"{literal.upper()}O", "sent by"))
    if command in _COMMAREA_COMMANDS:
        commarea = _cics_operand_name(options.get("COMMAREA"))
        if commarea is not None:
            sent.append((commarea, "COMMAREA of"))
        for option in _NEXT_OPTIONS:
            target = _cics_operand_name(options.get(option))
            if target is not None:
                sent.append((target, f"{option} of"))
    return sent


def _in_table(qualified: str, tables: set[str]) -> bool:
    return any(qualified == t or qualified.startswith(t + ".") for t in tables)


def _fields_of(
    name: str, source: ProgramContext, words: set[str]
) -> tuple[list[str], int]:
    """The fields to check for operand `name`, and how many more were left
    out by `MAX_FIELDS_PER_GROUP`. An elementary item is itself; a group is
    its elementary items the PROCEDURE DIVISION names (the ones the program
    can have filled). A name declared twice, or in a table, is left out:
    EXPECT takes no qualification and no implied subscript."""
    items = source.data_items
    owners = [item for item in items if str(item.get("name") or "").upper() == name]
    if len(owners) != 1:
        return [], 0
    owner = owners[0]
    tables = {
        str(item.get("qualified_name") or "")
        for item in items
        if item.get("occurs") and item.get("qualified_name")
    }
    qualified = str(owner.get("qualified_name") or "")
    if not qualified or _in_table(qualified, tables):
        return [], 0
    if not owner.get("is_group"):
        return [name], 0
    fields: list[str] = []
    for item in items:
        child = str(item.get("qualified_name") or "")
        leaf = str(item.get("name") or "").upper()
        if (
            not child.startswith(qualified + ".")
            or item.get("is_group")
            or item.get("level") == 88
            or not leaf
            or leaf == "FILLER"
            or leaf not in words
            or source.name_counts.get(leaf, 0) != 1
            or _in_table(child, tables)
            or leaf in fields
        ):
            continue
        fields.append(leaf)
    return fields[:MAX_FIELDS_PER_GROUP], max(0, len(fields) - MAX_FIELDS_PER_GROUP)


def cics_sent_stub_lines(
    declared_keys: Iterable[tuple[MockCategory, str]],
    source: ProgramContext | None,
    existing: Iterable[str] = (),
) -> list[str]:
    """`*> STUB EXPECT <field> -- <what sends it>` for every field the CICS
    commands this case mocks (`declared_keys`) send, once per field, minus
    the fields a line of `existing` already checks or stubs."""
    if source is None or source.surface is None:
        return []
    taken = {
        match.group(1).upper()
        for line in existing
        if (match := re.match(r"^\s*(?:\*>\s*STUB\s+)?EXPECT\s+(\S+)", line))
    }
    existing = list(existing)
    words: set[str] | None = None
    lines: list[str] = []
    counts: list[str] = []
    for category, key in declared_keys:
        if category is not MockCategory.CICS:
            continue
        prefix = " ".join(key.upper().split())
        directive = MockDirective(category, key).describe()
        if not any(f"VERIFY {directive} WAS CALLED" in line for line in existing):
            # A command the fixture bundle gave no count for (a RETURN, an
            # XCTL: the commands that end the task): whether the case
            # reached it is the first thing to know about a screen.
            counts.append(
                f"*> VERIFY {directive} WAS CALLED {COUNT_NOT_EXACT} ahead of "
                f"the run -- run --record-expectations counts the calls>"
            )
        for site in source.surface.boundary_sites:
            if site.category is not MockCategory.CICS or not (
                site.match_text or ""
            ).startswith(prefix):
                continue
            for name, role in _sent_operands(site.statement):
                if words is None:
                    words = _procedure_words(source.lines)
                fields, left_out = _fields_of(name, source, words)
                fresh = [field for field in fields if field not in taken]
                taken.update(fresh)
                lines.extend(
                    f"*> STUB EXPECT {field} -- {role} {directive}" for field in fresh
                )
                if left_out and fresh:
                    lines.append(
                        f"*> NOTE: {left_out} more field(s) of {name} are not "
                        f"checked here ({MAX_FIELDS_PER_GROUP} per group)"
                    )
    return counts + lines
