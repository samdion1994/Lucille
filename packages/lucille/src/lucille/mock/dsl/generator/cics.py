"""EXEC CICS (and console ACCEPT) helpers: loop-end replies and the
operand roles that decide which fields a fixture row fills."""

from __future__ import annotations

import re
from collections import Counter
from typing import Any

from lucille.mock.analysis.loops import (
    loop_exit_literal,
    loop_guard_words,
    site_in_loop,
)
from lucille.mock.analysis.mock_surface import BoundarySite
from lucille.mock.dsl.fixture_bundle import BoundaryFixture, FieldSpec
from lucille.mock.dsl.generator._context import ProgramContext, _reply_watched_names
from lucille.mock.dsl.generator.keys import _unique_prefix
from lucille.mock.dsl.pictures import numeric_scale
from lucille.mock.model import MockCategory

#: The EIBRESP a CICS get-next command answers once nothing is left:
#: ENDFILE (20) for a browse, ITEMERR (26) for a TS queue, QZERO (23) for
#: a TD queue.
_CICS_GET_NEXT_END = {"READNEXT": 20, "READPREV": 20, "READQ TS": 26, "READQ TD": 23}


def _accept_loop_end_lines(
    site: BoundarySite,
    context: ProgramContext | None,
    tally: str | None,
) -> list[str]:
    """An ACCEPT inside a loop whose UNTIL waits for the accepted value
    itself (`PERFORM GET-CARD UNTIL WS-IN = "END"` around `ACCEPT WS-IN`,
    the SYSIN control-card loop): a mock giving the same value on every
    call never ends it, so the scaffold hung until --timeout (issue #263).
    Move the loop's sentinel literal into the target after the first call
    (gated on the tally, so the row's own value is still accepted once),
    or on the first call when no tally name is known. A guard that reads
    the target without a literal to match gets a TODO comment."""
    if context is None or not site.keys or not site_in_loop(site, context.looped):
        return []
    target = site.keys[0].upper()
    if target not in loop_guard_words(site, context.guards):
        return []
    literal = loop_exit_literal(site, context.guards, target)
    if literal is None:
        pictures = getattr(context, "pictures", None) or {}
        if numeric_scale(pictures.get(target)) is not None:
            return [
                f"*> TODO: a loop waits on the numeric value this ACCEPT reads into "
                f"{target} -- add a loop-exit MOVE "
                f"(or use MOCK ACCEPT {target} ROWS ... TERMINAL ( ... ))"
            ]
        fallback = f"MOVE HIGH-VALUES TO {site.accept_target or target}"
        note = (
            f"*> TODO: a loop waits on the value this ACCEPT reads into "
            f"{target} -- review the fallback HIGH-VALUES sentinel above "
            f"(or use MOCK ACCEPT {target} ROWS ... TERMINAL ( ... ))"
        )
        if tally is None:
            return [fallback, note]
        return [f"IF {tally} > 1", f"    {fallback}", "END-IF", note]
    # The ACCEPT's own target, subscript/qualifier included: the site key
    # is its bare data-name (issue #311).
    move = f"MOVE {literal} TO {site.accept_target or target}"
    if tally is None:
        return [move]
    return [f"IF {tally} > 1", f"    {move}", "END-IF"]


def _cics_get_next_command(site: BoundarySite) -> str | None:
    """`site`'s key in `_CICS_GET_NEXT_END`, or None. A READQ with no TD
    is a TS queue, CICS's own default."""
    words = (site.match_text or "").upper().split()
    if not words:
        return None
    if words[0] == "READQ":
        return "READQ TD" if "TD" in words[1:2] else "READQ TS"
    return words[0] if words[0] in _CICS_GET_NEXT_END else None


def _cics_loop_end_lines(
    site: BoundarySite,
    context: ProgramContext | None,
    tally: str | None,
) -> list[str]:
    """A READNEXT/READPREV/READQ in a loop whose UNTIL reads the command's
    own RESP field (`PERFORM UNTIL WS-RESP NOT = DFHRESP(NORMAL)`, or a
    flag set from it): a mock answering NORMAL on every call never ends
    the browse, so the scaffold hung until --timeout (issue #316). Report
    ENDFILE / ITEMERR / QZERO after the first call -- gated on the tally,
    so the row is still returned once -- the way `_call_loop_end_lines`
    ends an MQGET loop. Every site the key's MOCK answers is checked (a
    priming READNEXT before the loop is the usual shape); sites needing
    different end replies get a TODO comment instead."""
    if (
        context is None
        or context.surface is None
        or site.category is not (MockCategory.CICS)
    ):
        return []
    key = _unique_prefix(site, context.surface)
    sites = [
        other
        for other in context.surface.boundary_sites
        if other.category is MockCategory.CICS
        and (other.match_text or "").startswith(key)
    ] or [site]
    waits = False
    replies: set[tuple[int, str] | None] = set()
    for other in sites:
        command = _cics_get_next_command(other)
        resp = _cics_resp_names([other.statement])
        if command is None or not resp:
            replies.add(None)
            continue
        replies.add((_CICS_GET_NEXT_END[command], resp[0]))
        if site_in_loop(other, context.looped) and loop_guard_words(
            other, context.guards
        ) & _reply_watched_names(other, {resp[0]}, context):
            waits = True
    if not waits:
        return []
    if len(replies) != 1 or None in replies:
        return _fallback_cics_end_lines(replies, tally, len(sites))
    reply = replies.pop()
    assert reply is not None  # one distinct reply, and None was excluded
    move = f"MOVE {reply[0]} TO {reply[1]}"
    if tally is None:
        return [move]
    return [f"IF {tally} > 1", f"    {move}", "END-IF"]


def _fallback_cics_end_lines(
    replies: set[tuple[int, str] | None], tally: str | None, site_count: int
) -> list[str]:
    """Emit non-hanging fallback RESP moves for heterogeneous CICS loop sites."""
    by_resp: dict[str, int] = {}
    for code, resp in sorted(r for r in replies if r is not None):
        by_resp.setdefault(resp, code)
    moves = [f"MOVE {code} TO {resp}" for resp, code in by_resp.items()]
    note = (
        f"*> TODO: a loop waits on this command's RESP, but its "
        f"{site_count} sites need different end replies -- review the "
        f"fallback end-of-browse reply above (or use MOCK CICS ... ROWS ... TERMINAL)"
    )
    if not moves:
        return [note]
    if tally is None:
        return [*moves, note]
    return [f"IF {tally} > 1", *(f"    {move}" for move in moves), "END-IF", note]


#: CICS options whose operand the command only READS, for every command
#: `_cics_input_operand_names` filters (issue #222). lu cobol marks every
#: EXEC CICS boundary BIDIRECTIONAL and lays out every resolved operand, so
#: without this a generated mock overwrote what the program had just put in
#: `FROM(rec)` / `SEND TEXT FROM(msg)` with random text -- state the real
#: transaction never touches, recorded as golden by `--record-expectations`.
_CICS_INPUT_OPTIONS = frozenset(
    {
        "FROM",
        "FILE",
        "DATASET",
        "QUEUE",
        "QNAME",
        "MAP",
        "MAPSET",
        "PROGRAM",
        "TRANSID",
        "CHANNEL",
        "CONTAINER",
        "SYSID",
        "REQID",
        "TERMID",
        "INTERVAL",
        "TIME",
        "ABCODE",
        "KEYLENGTH",
        "FROMLENGTH",
        "FROMFLENGTH",
        "CURSOR",
    }
)
#: Commands whose RIDFLD the command updates (a browse, or a generic READ).
_CICS_RIDFLD_OUTPUT_COMMANDS = frozenset({"READ", "READNEXT", "READPREV"})
#: Commands whose LENGTH/FLENGTH the command sets to the length it returned.
_CICS_LENGTH_OUTPUT_COMMANDS = frozenset(
    {
        "READ",
        "READNEXT",
        "READPREV",
        "RECEIVE",
        "READQ",
        "RETRIEVE",
        "GET",
        "CONVERSE",
        "WEB",
    }
)
#: Commands that pass COMMAREA to a program that cannot hand it back.
_CICS_COMMAREA_INPUT_COMMANDS = frozenset({"RETURN", "XCTL"})
#: Commands whose operands are all answers (ASSIGN USERID(x), ADDRESS
#: COMMAREA(ptr), ...): nothing is filtered for them.
_CICS_ALL_OUTPUT_COMMANDS = frozenset({"ASSIGN", "INQUIRE", "ADDRESS", "ASKTIME"})


def _cics_operand_name(value: object) -> str | None:
    """The data name an option's operand text starts with, or None for a
    literal / figurative / empty operand."""
    words = str(value or "").replace("(", " ").split()
    if not words or words[0][0] in "\"'0123456789+-":
        return None
    return words[0].upper()


def _cics_operand_roles(statement: object) -> tuple[set[str], set[str]]:
    """(input-only operand names, other operand names) of one EXEC CICS
    statement -- see `_CICS_INPUT_OPTIONS` and the per-command tables."""
    command = str(getattr(statement, "_cics_command", "") or "").upper()
    options = getattr(statement, "options", None) or {}
    inputs: set[str] = set()
    others: set[str] = set()
    for option, value in options.items():
        name = _cics_operand_name(value)
        if name is None:
            continue
        option = str(option).upper()
        if command in _CICS_ALL_OUTPUT_COMMANDS:
            is_input = False
        elif command == "FORMATTIME":
            is_input = option == "ABSTIME"
        elif option == "RIDFLD":
            is_input = command not in _CICS_RIDFLD_OUTPUT_COMMANDS
        elif option in ("LENGTH", "FLENGTH"):
            is_input = command not in _CICS_LENGTH_OUTPUT_COMMANDS
        elif option == "COMMAREA":
            is_input = command in _CICS_COMMAREA_INPUT_COMMANDS
        else:
            is_input = option in _CICS_INPUT_OPTIONS
        (inputs if is_input else others).add(name)
    return inputs, others


def _cics_fixture_statements(
    fixture: BoundaryFixture, source: ProgramContext | None
) -> list[Any] | None:
    """The EXEC CICS statement(s) a CICS fixture stands for: the one on
    the fixture's own line, else every statement its key prefixes. None
    with no program to read them from."""
    surface = source.surface if source is not None else None
    if surface is None:
        return None
    key = " ".join(fixture.key.upper().split())
    cics_sites = [
        site
        for site in surface.boundary_sites
        if site.category is MockCategory.CICS
        and (site.match_text or "").startswith(key)
    ]
    return [site.statement for site in cics_sites if site.line == fixture.line] or [
        site.statement for site in cics_sites
    ]


def _cics_resp_names(statements: list[Any]) -> list[str]:
    """The RESP and RESP2 operand names of `statements`, in order, once."""
    names: list[str] = []
    for statement in statements:
        options = getattr(statement, "options", None) or {}
        for option, value in options.items():
            if str(option).upper() not in ("RESP", "RESP2"):
                continue
            name = _cics_operand_name(value)
            if name is not None and name not in names:
                names.append(name)
    return names


def _cics_output_layout(
    fixture: BoundaryFixture, source: ProgramContext | None
) -> list[FieldSpec]:
    """`fixture.layout` without the fields only an input operand of the
    fixture's own EXEC CICS statement(s) names (issue #222): a CICS mock
    writes what the command returns (INTO, SET, RESP, RESP2, a READ's
    LENGTH/RIDFLD, ...), never what it reads (FROM, a WRITE's RIDFLD).
    A field also named by a non-input operand of any statement for this
    key is kept. With no program to read the statements from, nothing is
    filtered."""
    statements = _cics_fixture_statements(fixture, source)
    if statements is None:
        return fixture.layout
    inputs: set[str] = set()
    others: set[str] = set()
    for statement in statements:
        statement_inputs, statement_others = _cics_operand_roles(statement)
        inputs |= statement_inputs
        others |= statement_others
    kept = []
    for spec in fixture.layout:
        parts = set(spec.qualified_name.upper().split("."))
        if parts & inputs and not parts & others:
            continue
        kept.append(spec)
    return kept


_WORD_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]*")
_PROCEDURE_RE = re.compile(r"^\s*PROCEDURE\s+DIVISION\b", re.IGNORECASE)


def _procedure_word_counts(lines: list[str]) -> Counter[str]:
    """How often each word, uppercased, occurs in the PROCEDURE DIVISION,
    not counting a qualifier (the group after OF / IN in `F OF GROUP`): a
    qualified reference uses the field, not the whole group."""
    counts: Counter[str] = Counter()
    inside = False
    previous = ""
    for line in lines:
        if not inside:
            inside = _PROCEDURE_RE.match(line) is not None
            continue
        for word in _WORD_RE.findall(line):
            word = word.upper()
            if previous not in ("OF", "IN"):
                counts[word] += 1
            previous = word
    return counts


def _is_receive_map(statement: object) -> bool:
    command = str(getattr(statement, "_cics_command", "") or "").upper()
    options = {str(o).upper() for o in (getattr(statement, "options", None) or {})}
    return command == "RECEIVE" and "MAP" in options


def _receive_into_counts(surface: Any) -> Counter[str]:
    """How many RECEIVE MAP statements of the program name each INTO area."""
    counts: Counter[str] = Counter()
    for site in surface.boundary_sites:
        if site.category is not MockCategory.CICS or not _is_receive_map(
            site.statement
        ):
            continue
        name = _cics_operand_name(_option(site.statement, "INTO"))
        if name is not None:
            counts[name] += 1
    return counts


def receive_map_layout(
    fixture: BoundaryFixture,
    layout: list[FieldSpec],
    source: ProgramContext | None,
    pinned: frozenset[str] = frozenset(),
) -> tuple[list[FieldSpec], list[str]]:
    """(`layout` cut to the map fields the program reads, the MOVEs that
    clear the input map first) for a RECEIVE MAP; `(layout, [])` otherwise.

    A symbolic map has a length, flag, attribute and input field for every
    field of the screen, title lines and output-only fields included, and
    the fixture filled them all with random data: hundreds of MOVEs, most
    of them never read (a length of -7080, an input field for the date
    line). A field is kept when the scenario pins it, when the PROCEDURE
    DIVISION names it or one of its level-88 conditions, or names a group
    holding it other than as the INTO area of a RECEIVE MAP (a program
    that moves the whole input map on reads every field). The
    rest are what CICS gives a field the user did not change: the INTO
    area is set to LOW-VALUES before the kept fields are moved in. Any
    other command, or no program to read, keeps `layout` as it is."""
    statements = _cics_fixture_statements(fixture, source)
    if source is None or not statements:
        return layout, []
    if not all(_is_receive_map(statement) for statement in statements):
        return layout, []
    areas = sorted(
        {
            name
            for statement in statements
            if (name := _cics_operand_name(_option(statement, "INTO"))) is not None
        }
    )
    if not areas:
        return layout, []
    words = _procedure_word_counts(source.lines)
    receives = _receive_into_counts(source.surface)
    kept = []
    for spec in layout:
        parts = spec.qualified_name.upper().split(".")
        names = source.names_under(parts[-1])
        if (
            names & pinned
            or any(words[name] for name in names)
            or any(words[group] > receives[group] for group in parts[:-1])
        ):
            kept.append(spec)
    if len(kept) == len(layout):
        return layout, []
    return kept, [f"MOVE LOW-VALUES TO {area}" for area in areas]


def _option(statement: object, name: str) -> object:
    options = getattr(statement, "options", None) or {}
    return next(
        (value for option, value in options.items() if str(option).upper() == name),
        None,
    )
