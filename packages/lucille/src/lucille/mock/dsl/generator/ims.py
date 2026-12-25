"""IMS DL/I (CBLTDLI/CEETDLI) and looped-CALL end-of-data replies: MQGET,
DL/I, and an ordinary CALL whose loop waits on one of its arguments."""

from __future__ import annotations

import re
from dataclasses import replace
from typing import Any

from lucille.mock.analysis.loops import (
    LoopGuard,
    flag_branch_comparisons,
    loop_control_words,
    loop_guard_words,
    site_in_loop,
    walk_statements,
)
from lucille.mock.analysis.mock_surface import BoundarySite, _all_paragraphs
from lucille.mock.dsl.fixture_bundle import BoundaryFixture
from lucille.mock.dsl.generator._context import (
    DEFAULT_DLI_CALL_INTERFACES,
    ProgramContext,
    _reply_watched_names,
)
from lucille.mock.dsl.generator.keys import _unique_prefix
from lucille.mock.model import MockCategory
from lucille.mock.splicer.injector import _literal_inner, reported_literal

#: DL/I get-next calls and the DIBSTAT each returns once nothing is left:
#: GB (end of database) for GN/GHN, GE (no more under this parent) for the
#: within-parent forms.
_DLI_GET_NEXT_END = {"GN": "GB", "GHN": "GB", "GNP": "GE", "GHNP": "GE"}


def _dli_loop_end_lines(
    site: BoundarySite,
    context: ProgramContext | None,
    tally: str | None,
) -> list[str]:
    """A get-next DL/I call in a loop, in a program that tests DIBSTAT:
    an empty mock body leaves DIBSTAT blank ("found") on every call, so a
    `PERFORM UNTIL` scan never ends (EXECDLI, found with #145). Report the
    end status after the first call -- with a tally, so one segment is
    still returned -- or on the first call when no tally name is known.

    Every site the key's MOCK answers is checked, not just `site` (issue
    #315): the standard shape primes the loop with an identical GN before
    it, and that priming site -- the first one seen -- is not itself in a
    loop."""
    if context is None or not context.references("DIBSTAT"):
        return []
    words = (site.match_text or "").split()
    end_status = _DLI_GET_NEXT_END.get(words[0].upper()) if words else None
    if end_status is None:
        return []
    sites = [site]
    if context.surface is not None:
        key = _unique_prefix(site, context.surface)
        sites += [
            other
            for other in context.surface.boundary_sites
            if other.category is MockCategory.DLI
            and (other.match_text or "").startswith(key)
        ]
    if not any(site_in_loop(other, context.looped) for other in sites):
        return []
    if tally is None:
        return [f'MOVE "{end_status}" TO DIBSTAT']
    return [
        f"IF {tally} > 1",
        f'    MOVE "{end_status}" TO DIBSTAT',
        "END-IF",
    ]


#: CALL-level DL/I interfaces whose USING list is (function, PCB, ...).
_DLI_CALL_INTERFACES = DEFAULT_DLI_CALL_INTERFACES


def dli_interfaces(context: ProgramContext | None) -> frozenset[str]:
    """The CALL names answered as DL/I calls: the program context's (the
    defaults plus the config's `ims_call_names`), or the defaults alone."""
    return context.dli_interfaces if context is not None else _DLI_CALL_INTERFACES


def dli_call_names(site: BoundarySite, context: ProgramContext | None) -> list[str]:
    """The USING names of a DL/I call in CBLTDLI's order (function, PCB,
    I/O area, SSAs...): a `[wrappers.NAME]` with its own `*_arg` positions
    is read through them, and its fixed `function` stands as a literal."""
    using = list(getattr(site.statement, "using_parameters", None) or [])
    names = [str(getattr(param, "name", "") or "") for param in using]
    key = site.keys[0].upper() if site.keys else ""
    order = context.dli_orders.get(key) if context is not None else None
    if order is None:
        return names
    function_arg, pcb_arg, io_arg, ssa_arg, fixed = order

    def at(position: int | None) -> str:
        return names[position - 1] if position and position <= len(names) else ""

    function = f'"{fixed}"' if fixed else at(function_arg)
    ordered = [function, at(pcb_arg), at(io_arg)]
    if ssa_arg:
        ordered += names[ssa_arg - 1 :]
    while ordered and not ordered[-1]:
        ordered.pop()
    return ordered


def dli_arg_position(key: str, role: int, context: ProgramContext | None) -> int | None:
    """The 1-based CALL argument holding CBLTDLI argument *role* (1 the
    function, 2 the PCB) for the interface *key*; None when a wrapper has
    no such argument (a fixed function)."""
    order = context.dli_orders.get(key.upper()) if context is not None else None
    if order is None:
        return role
    position = order[role - 1]
    return position if isinstance(position, int) else None


#: The PCB status a DL/I call reports once nothing more matches: GB (end of
#: database) for an unqualified get-next, GE (not found) for the rest.
_DLI_CALL_END = {
    "GU": "GE",
    "GHU": "GE",
    "GN": "GB",
    "GHN": "GB",
    "GNP": "GE",
    "GHNP": "GE",
}


def _dli_success_reply(
    body: list[str], site: BoundarySite, context: ProgramContext | None = None
) -> list[str]:
    """`body` plus a blank PCB status for a CBLTDLI/CEETDLI call: the
    status DL/I reports for a call that found (or stored) its segment,
    at bytes 11-12 of the PCB, the call's second USING argument. The
    fixture row is random, so without this it handed the first call a
    non-blank status such as "PO" and a `PERFORM UNTIL PCB-STATUS NOT =
    SPACES` get loop ended before it started (issue #317, the DL/I
    counterpart of #205). The end-of-data reply `_call_loop_end_lines`
    adds after this still wins on the call that ends the loop."""
    if site.category is not MockCategory.CALL or not site.keys:
        return body
    if site.keys[0].upper() not in dli_interfaces(context):
        return body
    names = dli_call_names(site, context)
    if len(names) < 2 or not names[1]:
        return body
    return body + [f"MOVE SPACES TO {names[1]}(11:2)"]


def _call_end_reply(
    site: BoundarySite, context: ProgramContext
) -> tuple[tuple[tuple[str, str], ...], set[str]] | None:
    """The reply a real MQGET or DL/I get call gives once there is nothing
    left to return, as (value, target) MOVEs, plus the argument names that
    reply is written to -- or None when `site` is no such call.

    MQGET answers MQCC_FAILED (2) with MQRC_NO_MSG_AVAILABLE (2033) in its
    CompCode/Reason arguments (8th and 9th). A CBLTDLI/CEETDLI get call
    puts its status at bytes 11-12 of every DB PCB (after the 8-byte DBD
    name and 2-byte level), whatever the program named that field. Any
    other CALL gets the end value its loop names, if any
    (`_sentinel_reply`)."""
    using = list(getattr(site.statement, "using_parameters", None) or [])
    names = [str(getattr(param, "name", "") or "") for param in using]
    key = site.keys[0].upper() if site.keys else ""
    if key == "MQGET":
        if len(names) < 9 or not names[7] or not names[8]:
            return None
        return (("2", names[7]), ("2033", names[8])), {names[7], names[8]}
    if key in dli_interfaces(context):
        names = dli_call_names(site, context)
        if len(names) < 2 or not names[0] or not names[1]:
            return None
        function = _dli_function(names[0], context).strip().upper()
        if _is_message_pcb(names[1], context):
            end_status = _DLI_MESSAGE_END.get(function)
        else:
            end_status = _DLI_CALL_END.get(function)
            if end_status is not None:
                end_status = (
                    _dli_guard_end_status(site, names[1], function, context)
                    or end_status
                )
        if end_status is None:
            return None
        return ((f'"{end_status}"', f"{names[1]}(11:2)"),), {names[1]}
    return _sentinel_reply(site, context)


#: A literal a reply field can be MOVEd: quoted, or a plain number.
_LITERAL_RE = re.compile(r"\"[^\"]*\"|'[^']*'|[+-]?\d+(?:\.\d+)?")
_UNTIL_EQUAL_RE = re.compile(
    r"(?<![\w-])([A-Z0-9][\w-]*)\s*(?:=|(?:IS\s+)?EQUALS?(?:\s+TO)?)\s*"
    r"(\"[^\"]*\"|'[^']*'|[+-]?\d+(?:\.\d+)?)(?![\w.-])",
    re.IGNORECASE,
)


def _guard_statements(guard: LoopGuard, context: ProgramContext) -> list[Any]:
    """The statements one loop runs: its inline body and every paragraph
    its target reaches."""
    statements: list[Any] = []
    for name in guard.paragraphs:
        statements += context.paragraph_statements(name)
    if guard.statement_ids:
        procedure = (
            context.program.get_division("PROCEDURE")
            if context.program is not None
            else None
        )
        if procedure is not None:
            for paragraph in _all_paragraphs(procedure):
                statements += [
                    statement
                    for statement in walk_statements(list(paragraph.statements))
                    if id(statement) in guard.statement_ids
                ]
    return statements


def _guard_sentinels(
    guard: LoopGuard, watched: set[str], context: ProgramContext
) -> list[tuple[str, str]]:
    """(reply field, literal) pairs that end `guard`'s loop: the UNTIL
    compares the field to the literal (`UNTIL WS-RC = '99'`), names a
    level-88 of it, or waits on a flag the loop's own code sets in a branch
    on the field (`IF COG00001 = 'GE'  SET FIN-TRAITEMENT TO TRUE`, under
    `PERFORM UNTIL FIN-TRAITEMENT`). A VARYING item is the program's own
    counter, never a reply."""
    reply_fields = watched - set(guard.varying)
    pairs = [
        (name.upper(), literal)
        for name, literal in _UNTIL_EQUAL_RE.findall(guard.until_text)
        if name.upper() in reply_fields
    ]
    flags: set[str] = set()
    for word in guard.words:
        owners = context.condition_owners(word)
        flags |= {word} | owners
        value = context.literal_value(word)
        if value is not None:
            pairs += [(owner, f'"{value}"') for owner in owners & reply_fields]
    if not pairs:
        statements = _guard_statements(guard, context)
        pairs += [
            (name, literal)
            for name, literal in flag_branch_comparisons(
                statements, reply_fields, flags
            )
            if name in reply_fields and _LITERAL_RE.fullmatch(literal)
        ]
    return pairs


def _sentinel_reply(
    site: BoundarySite, context: ProgramContext
) -> tuple[tuple[tuple[str, str], ...], set[str]] | None:
    """The reply that ends a loop around an ordinary CALL (not MQGET, not a
    DL/I interface), as (value, target) MOVEs plus the fields written, or
    None. The program names the end itself: a loop waits on a field of the
    CALL's USING arguments, directly or through a flag set from it
    (`_guard_sentinels`). Without it the mock replayed one row forever and
    the run spun until --timeout (PRGC019A, 2026-11-16). A call outside the
    loop (the priming call before `PERFORM UNTIL`) takes the reply of the
    looped calls of the same key and argument list."""
    if site.category is not MockCategory.CALL or not site.keys:
        return None
    if site.keys[0].upper() in dli_interfaces(context):
        return None

    def arguments(other: BoundarySite) -> list[str]:
        using = list(getattr(other.statement, "using_parameters", None) or [])
        return [str(getattr(param, "name", "") or "").upper() for param in using]

    names = arguments(site)
    if not names or not all(names):
        return None
    candidates = [site] + [
        other
        for other in (context.surface.boundary_sites if context.surface else [])
        if other is not site
        and other.category is MockCategory.CALL
        and other.keys[:1] == site.keys[:1]
        and arguments(other) == names
    ]
    watched = set().union(*(context.names_under(name) for name in names))
    for candidate in candidates:
        if not site_in_loop(candidate, context.looped):
            continue
        for guard in context.guards:
            if candidate.paragraph_name not in guard.paragraphs and (
                id(candidate.statement) not in guard.statement_ids
            ):
                continue
            pairs = _guard_sentinels(guard, watched, context)
            if not pairs:
                continue
            moves: dict[str, str] = {}
            for name, literal in pairs:
                moves.setdefault(name, literal)
            return (
                tuple((literal, name) for name, literal in moves.items()),
                set(moves),
            )
    return None


def _dli_guard_end_status(
    site: BoundarySite, pcb: str, function: str, context: ProgramContext
) -> str | None:
    """The not-found status a loop of the program waits for on `pcb`'s
    status field (`PERFORM UNTIL ORD-PCB-STATUS = 'GE'`), when every such
    loop names the same one. Whether a get-next ends with GB or GE depends
    on its SSAs, which the generator does not evaluate: a qualified GN
    reports GE at the end of its range, so the default GB never satisfied
    that guard and the run spun until the timeout (2026-11-03, IMSORDER).
    A loop on a flag (`UNTIL AT-END-OF-DB`) set in a branch on the status
    (`IF PCB-STATUS-CODE = 'GE'  MOVE 'Y' TO WS-EOF`) counts too
    (IMSPATIE), and so does a loop on a level-88 of the status field
    itself (`88 IO-NO-MORE VALUE 'QC'`, `UNTIL IO-NO-MORE`).

    A GU also accepts QC, the message queue's end: `_is_message_pcb` only
    knows an I/O PCB by a three-argument ISRT through it, which misses an
    ISRT that passes an MFS MOD name and a reply sent through an ALT PCB.
    The GU was then answered GE, which an `UNTIL IOPCB-STATUS = 'QC'` loop
    never sees, and the run spun until the timeout (2026-11-13 benchmark,
    7 IMS MPPs). A GN likewise accepts QD: a GN on the I/O PCB reads the
    next segment of a multi-segment message, and `_is_message_pcb` takes
    any PCB read with a get-next for a database PCB, so the GN was
    answered GB and an `UNTIL IOPCB-STATUS = 'QD'` loop never ended."""
    watched = context.names_under(pcb)
    flags: set[str] = set()
    pairs: list[tuple[str, str]] = []
    # the loops this call runs in: a GN loop's `UNTIL ... = 'GB'` says
    # nothing about the GNP loop nested in it (a GNP ends with GE)
    own = [
        guard
        for guard in context.guards
        if site.paragraph_name in guard.paragraphs
        or id(site.statement) in guard.statement_ids
    ]
    for guard in own or context.guards:
        pairs += _STATUS_COMPARE_RE.findall(guard.until_text.upper())
        for word in guard.words:
            owners = context.condition_owners(word)
            flags |= {word} | owners
            value = context.literal_value(word) if owners & watched else None
            if value is not None:
                pairs += [(owner, value.strip()) for owner in owners & watched]
    statements = context.paragraph_statements(site.paragraph_name)
    pairs += [
        (name, literal.strip("'\""))
        for name, literal in flag_branch_comparisons(statements, watched, flags)
    ]
    accepted = _DLI_NOT_FOUND | (
        {_DLI_MESSAGE_END[function]} if function in _DLI_MESSAGE_END else set()
    )
    if function in ("GNP", "GHNP"):
        accepted -= {"GB"}  # within its parent: the end is GE
    found = {status for name, status in pairs if name in watched and status in accepted}
    return found.pop() if len(found) == 1 else None


_STATUS_COMPARE_RE = re.compile(
    r"([\w-]+)\s*(?:=|(?:IS\s+)?EQUALS?(?:\s+TO)?)\s*[\"']([A-Z]{2})[\"']"
)


#: The DL/I statuses that mean nothing more was found.
_DLI_NOT_FOUND = frozenset({"GE", "GB"})


#: The status a message call reports on the I/O PCB once nothing is left:
#: QC for a GU (no more messages on the queue), QD for a GN (no more
#: segments in this message, the end of a multi-segment input message).
_DLI_MESSAGE_END = {"GU": "QC", "GN": "QD"}

#: Get-next calls: a PCB read with one of them is taken for a database PCB
#: (a GN loop over segments), even when the program also ISRTs through it.
_DLI_GET_NEXT_CALLS = frozenset({"GN", "GHN", "GNP", "GHNP"})

#: DL/I calls only a message (I/O or alternate) PCB takes. ISRT counts only
#: with exactly three arguments (function, PCB, message): a database ISRT
#: always names its segment in at least one SSA.
_DLI_MESSAGE_ONLY_CALLS = frozenset({"PURG", "CHNG"})


def _dli_function(argument: str, context: ProgramContext) -> str:
    """The DL/I function code a CBLTDLI/CEETDLI call's first argument
    holds: the literal itself, or the VALUE literal of the item it names,
    else the name as written (which matches no known function)."""

    quoted = reported_literal(argument)
    if quoted is not None:
        return _literal_inner(quoted)
    return context.literal_value(argument) or argument


def _dli_sites(context: ProgramContext) -> list[tuple[BoundarySite, list[str]]]:
    """Every CBLTDLI/CEETDLI CALL site of the program with its USING names."""
    sites = []
    for site in context.surface.boundary_sites if context.surface else []:
        if site.category is not MockCategory.CALL or not site.keys:
            continue
        if site.keys[0].upper() not in dli_interfaces(context):
            continue
        sites.append((site, dli_call_names(site, context)))
    return sites


def _is_message_pcb(pcb: str, context: ProgramContext) -> bool:
    """True when the program sends a message through `pcb` (a three-argument
    ISRT, or a PURG/CHNG) and never reads it with a get-next: it is then an
    I/O PCB, whose GU loop ends on QC ("no more messages"), never on a
    database PCB's GE. Without this the scaffold of an IMS MPP ended its GU
    loop with GE, which a `UNTIL IOPCB-STATUS = "QC"` loop never sees."""
    wanted = pcb.upper()
    sends = False
    for _, names in _dli_sites(context):
        if len(names) < 2 or names[1].upper() != wanted:
            continue
        function = _dli_function(names[0], context).strip().upper()
        if function in _DLI_GET_NEXT_CALLS:
            return False
        if function in _DLI_MESSAGE_ONLY_CALLS or (
            function == "ISRT" and len(names) == 3
        ):
            sends = True
    return sends


def _row_already_ends(
    body: list[str], site: BoundarySite, context: ProgramContext | None
) -> bool:
    """True when the fixture row itself MOVEs the end-of-data status (2033,
    or the PCB's GB/GE) into the reply field: the loop then ends on the
    first call and the bundle's own count stands."""
    if context is None:
        return False
    if site.keys and site.keys[0].upper() in dli_interfaces(context):
        # `_dli_success_reply` blanks the PCB status after the row's own
        # MOVEs, so no DL/I row ends the loop by itself.
        return False
    reply = _call_end_reply(site, context)
    if reply is None:
        return False
    value, _ = reply[0][-1]
    watched = set().union(*(context.names_under(name) for name in reply[1]))
    for line in body:
        match = re.match(r"MOVE\s+(.+?)\s+TO\s+(\S+)$", line)
        if match and match.group(2).upper() in watched:
            if match.group(1).strip('"').strip() == value.strip('"'):
                return True
    return False


def _call_loop_end_lines(
    site: BoundarySite,
    context: ProgramContext | None,
    tally: str | None,
) -> list[str]:
    """A looped MQGET or DL/I get CALL whose loop waits on the call's own
    reply (`PERFORM UNTIL WS-REASON = 2033`, `UNTIL PCB-STATUS = "GB"`):
    a mock that replays its row on every call never satisfies that guard,
    so the run spins until the executor timeout (issue #156). Report end of
    data after the first call -- with a tally, so the fixture row is still
    returned once -- the way a READ mock reports AT END after its rows.

    One MOCK directive answers every site of its key, so the reply is only
    synthesized when every site would get the same one; a key mixing, say,
    a GU and an ISRT through CBLTDLI gets a TODO comment instead."""
    if context is None or site.category is not MockCategory.CALL or not site.keys:
        return []
    sites = [
        other
        for other in (context.surface.boundary_sites if context.surface else [])
        if other.category is MockCategory.CALL and site.keys[0] in other.keys
    ] or [site]
    replies = [_call_end_reply(other, context) for other in sites]
    watched = [
        reply is not None
        and site_in_loop(other, context.looped)
        and (
            bool(
                loop_guard_words(other, context.guards)
                & _reply_watched_names(other, reply[1], context)
            )
            # A sentinel is read off the loop's own guard, so that loop
            # waits on it however far from the call its flag is set.
            or _sentinel_reply(other, context) == reply
        )
        for other, reply in zip(sites, replies, strict=True)
    ]
    if not any(watched):
        return []
    if any(watched) and not all(
        flag for flag, reply in zip(watched, replies, strict=True) if reply is not None
    ):
        # Only a loop that waits on a call's reply needs the end-of-data
        # status. A get call whose reply no loop reads (an IMS MPP's GU on
        # its DB PCB inside the message loop) keeps the row's own status:
        # answering GE there too would send every case down the not-found
        # path, so the found path and what it calls were never run.
        kept = [
            reply if flag else None
            for flag, reply in zip(watched, replies, strict=True)
        ]
        # Every site that still needs a reply needs the same one. A tally
        # gate alone would also hand it to the other calls of the key after
        # the first (the ISRT, the GU on a database PCB): gate on the
        # function code and PCB then. A priming GN outside the loop that
        # matches the looped GN (issue #317) is the first call, so the
        # tally gate alone is right for it.
        distinct = {reply[0] for reply in kept if reply is not None}
        if len(distinct) == 1:
            if site.keys[0].upper() in dli_interfaces(context) and _dli_needs_gate(
                sites, watched, replies, context
            ):
                gated = _dli_end_lines_by_function(site, sites, kept, context, tally)
                if gated is not None:
                    return gated
            replies = [reply for reply in kept if reply is not None]
    if len({reply[0] if reply else None for reply in replies}) != 1:
        gated = _dli_end_lines_by_function(site, sites, replies, context, tally)
        if gated is not None:
            return gated
        return _fallback_call_end_lines(
            site, replies, watched, context, tally, len(sites)
        )
    first = replies[0]
    assert first is not None  # one distinct reply, and some site has one
    moves = [f"MOVE {value} TO {target}" for value, target in first[0]]
    if tally is None:
        return moves
    return [f"IF {tally} > 1", *(f"    {move}" for move in moves), "END-IF"]


def _fallback_call_end_lines(
    site: BoundarySite,
    replies: list[tuple[tuple[tuple[str, str], ...], set[str]] | None],
    watched: list[bool],
    context: ProgramContext,
    tally: str | None,
    site_count: int,
) -> list[str]:
    """Fallback reply for heterogeneous CALL loop sites.

    DL/I sites with incompatible function-code layouts keep the TODO-only
    contract (never guessing a PCB offset); non-DL/I CALL sites emit
    deduplicated fallback moves alongside the TODO note so the scaffold does
    not hang.
    """
    note = (
        f"*> TODO: a loop waits on this CALL's reply, but its "
        f"{site_count} sites need different end-of-data replies -- "
        f"end the loop by hand (e.g. MOCK CALL ... ROWS ... TERMINAL)"
    )
    if site.keys[0].upper() in dli_interfaces(context):
        return [note]
    by_target: dict[str, str] = {}
    for flag, reply in zip(watched, replies, strict=True):
        if flag and reply is not None:
            for value, target in reply[0]:
                by_target.setdefault(target, value)
    moves = [f"MOVE {value} TO {target}" for target, value in by_target.items()]
    if not moves:
        return [note]
    if tally is None:
        return [*moves, note]
    return [f"IF {tally} > 1", *(f"    {move}" for move in moves), "END-IF", note]


def call_reply_count_known(site: BoundarySite, context: ProgramContext | None) -> bool:
    """Whether a looped CALL answered by `_call_loop_end_lines` is called
    exactly twice: the row, then the end reply. Always so for MQGET and
    DL/I (the existing rule). A sentinel reply (`_sentinel_reply`) counts
    calls of its key from anywhere, so the count holds only when one site
    of the key runs in the loop: two looped sites (a read and an update
    through one interface module) make the second call whichever comes
    next."""
    if context is None or not site.keys:
        return True
    if _call_end_reply(site, context) != _sentinel_reply(site, context):
        return True
    looped = [
        other
        for other in (context.surface.boundary_sites if context.surface else [])
        if other.category is MockCategory.CALL
        and other.keys[:1] == site.keys[:1]
        and site_in_loop(other, context.looped)
    ]
    return len(looped) <= 1


def _dli_needs_gate(
    sites: list[BoundarySite],
    watched: list[bool],
    replies: list[tuple[tuple[tuple[str, str], ...], set[str]] | None],
    context: ProgramContext,
) -> bool:
    """Whether the key has a call the end-of-data reply must skip that is
    not simply the first call: a non-get call (ISRT, REPL) or a get call
    whose function code and PCB no looped call shares."""

    def call_of(other: BoundarySite) -> tuple[str, str]:
        names = dli_call_names(other, context)
        function = _dli_function(names[0], context) if names else ""
        pcb = names[1] if len(names) > 1 else ""
        return function.strip().upper(), pcb.upper()

    looped = {
        call_of(other) for other, flag in zip(sites, watched, strict=True) if flag
    }
    return any(
        reply is None or call_of(other) not in looped
        for other, flag, reply in zip(sites, watched, replies, strict=True)
        if not flag
    )


def _function_capture(site: BoundarySite, context: ProgramContext) -> str | None:
    """The capture item holding the DL/I function code a call passed."""
    position = dli_arg_position(site.keys[0], 1, context)
    return next(
        (
            line.split(" INTO ", 1)[1].strip()
            for line in context.captures_for(MockCategory.CALL, site.keys[0])
            if line.upper().startswith(f"CAPTURE ARG {position} INTO ")
        ),
        None,
    )


def _end_reply_condition(
    site: BoundarySite,
    capture: str,
    literals: list[str],
    moves: tuple[tuple[str, str], ...],
    pcbs_of: dict[str, set[str]],
    order: list[str],
    tally: str | None,
    context: ProgramContext,
) -> str:
    """The IF condition one end-of-data reply of `_dli_end_lines_by_function`
    is gated on: the function codes it answers, the PCB when one function
    is used on several, and the tally past the function's first call."""
    condition = " OR ".join(f"{capture} = {literal}" for literal in literals)
    if len(literals) > 1:
        condition = f"({condition})"
    shared = any(len(pcbs_of.get(literal.strip('"'), ())) > 1 for literal in literals)
    target = moves[0][1] if moves else ""
    if shared and target.endswith("(11:2)"):
        # One function on several PCBs (an MPP's message GU and its GU on a
        # database PCB): only the call on the PCB this reply is for ends
        # the loop.
        pcb_arg = dli_arg_position(site.keys[0], 2, context)
        condition = f'{condition} AND UT-PASSED-ARG-{pcb_arg} = "{target[:-6].upper()}"'
    if tally is not None:
        # each function returns one row first: a GN loop over roots with a
        # GNP loop over children runs GN, GNP (rows), then GNP's GE and GN's
        # GB; the n-th function first called ends after call n
        # A site-local tally (`UT-SITE-TALLY`) counts only this site's own
        # calls: its first call returns the row, the next one ends.
        first = (
            1
            if tally.upper() == "UT-SITE-TALLY"
            else min(order.index(lit.strip('"')) + 1 for lit in literals)
        )
        condition = f"{tally} > {first} AND {condition}"
    return condition


def _overlapping(functions: dict[Any, list[str]], pcbs_of: dict[str, set[str]]) -> bool:
    """Whether a function code called on one PCB only is gated into two
    different replies (on several PCBs the PCB gate tells them apart)."""
    seen: set[str] = set()
    for literals in functions.values():
        single = {lit for lit in literals if len(pcbs_of.get(lit.strip('"'), ())) <= 1}
        if seen & single:
            return True
        seen |= single
    return False


def _dli_end_lines_by_function(
    site: BoundarySite,
    sites: list[BoundarySite],
    replies: list[tuple[tuple[tuple[str, str], ...], set[str]] | None],
    context: ProgramContext,
    tally: str | None,
) -> list[str] | None:
    """The end-of-data reply of a CBLTDLI/CEETDLI key whose sites need
    different ones (an IMS MPP's GU loop and its ISRT reply through one
    `MOCK CALL "CBLTDLI"`), each gated on the function code the call
    passed, read back from the key's scaffolded `CAPTURE ARG 1` (whose
    MOVE runs before the body). None when that cannot be done: not a DL/I
    key, no function-code capture, or a get site whose function code is
    not a literal."""
    if site.keys[0].upper() not in dli_interfaces(context):
        return None
    capture = _function_capture(site, context)
    if capture is None:
        return None
    functions: dict[tuple[tuple[str, str], ...], list[str]] = {}
    #: get functions in the order the program first calls them
    order: list[str] = []
    for other, reply in zip(sites, replies, strict=True):
        if reply is None:
            continue  # ISRT, REPL, ...: answered by the blank status
        names = dli_call_names(other, context)
        function = _dli_function(names[0] if names else "", context).strip().upper()
        if function not in _DLI_CALL_END:
            return None
        if function not in order:
            order.append(function)
        literal = f'"{function}"'
        if literal not in functions.setdefault(reply[0], []):
            functions[reply[0]].append(literal)
    # The leading comment also keeps the callers from fixing the key's
    # VERIFY count at "row + end reply": the other functions' calls (the
    # ISRT per message) count too, and how many there are is not known.
    lines: list[str] = [
        "*> the end-of-data reply is gated on the DL/I function code, "
        "since one mock answers every call of this key"
    ]
    pcbs_of: dict[str, set[str]] = {}
    for _, names in _dli_sites(context):
        if len(names) >= 2:
            function = _dli_function(names[0], context).strip().upper()
            pcbs_of.setdefault(function, set()).add(names[1].upper())
    if _overlapping(functions, pcbs_of):
        # one function code ending two ways on one PCB (alternative GN
        # loops, one until GB, one until GE): a gate on the code cannot tell
        # the call sites apart, and the later reply would overwrite the first
        return None
    for moves, literals in functions.items():
        condition = _end_reply_condition(
            site, capture, literals, moves, pcbs_of, order, tally, context
        )
        lines.append(f"IF {condition}")
        lines.extend(f"    MOVE {value} TO {target}" for value, target in moves)
        lines.append("END-IF")
    return lines


def _without_loop_control(
    fixture: BoundaryFixture,
    site: BoundarySite | None,
    context: ProgramContext | None,
) -> tuple[BoundaryFixture, list[str]]:
    """Drop the fixture fields a CALL/DYNCALL/DLI mock must not write: the
    VARYING / AFTER control items and UNTIL words of the loops `site` runs
    in. `CALL "FMTLINE" USING WS-IX WS-LINE` inside `PERFORM VARYING WS-IX
    ... UNTIL WS-IX > WS-COUNT` passes the counter BY REFERENCE, so the
    bundle lays it out, and a generated `MOVE 0 TO WS-IX` reset the loop on
    every call: the happy path ran until --timeout (issue #286). The
    program advances those items itself; a guard that waits on the call's
    own reply (MQGET / DL/I get, #156) keeps its fields, since the end
    reply is what ends that loop. Returns the trimmed fixture and a TODO
    naming each dropped field."""
    if context is None or site is None or not fixture.layout:
        return fixture, []
    control = loop_control_words(site, context.guards)
    if not control:
        return fixture, []
    reply = (
        _call_end_reply(site, context) if site.category is MockCategory.CALL else None
    )
    if reply is not None:
        control -= set().union(*(context.names_under(name) for name in reply[1]))
    kept, dropped = [], []
    for spec in fixture.layout:
        if set(spec.qualified_name.upper().split(".")) & control:
            dropped.append(spec.name)
        else:
            kept.append(spec)
    if not dropped:
        return fixture, []
    todo = [
        f"*> TODO: {name} controls a loop around this call -- not set here, "
        f"or the loop never ends"
        for name in dropped
    ]
    return replace(fixture, layout=kept), todo
