"""Online flows: the walks a user really takes through the CICS screens.

The scan records every program-to-program transfer with its CICS command
(XCTL, LINK) or as a plain CALL. A walk through those edges as they come
would wander: almost every screen sends a user back to the sign-on screen
when it is started without a COMMAREA (``IF EIBCALEN = 0``), and each
function screen returns to its menu. So:

* a transfer made under ``IF EIBCALEN = 0`` is a *fallback*, never walked;
  the screen most programs fall back to is the *entry* (the sign-on);
* screens are ranked by how far from the entry they are (breadth first over
  XCTL and LINK); a transfer to a screen no farther away is a *return*;
* a *journey* is the path entry -> menu -> ... -> one function screen, and
  back to the screen it returns to. Function screens that change data come
  first, and each menu gets a turn.

Plain CALLs are subroutines (a date check), named in the notes, not walked.
Transactions no journey reaches get a short flow of their own.
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from lucille.workspace.floorplan.scan_data import ScanData, ScanFile

_EIBCALEN_ZERO = re.compile(
    r"\bIF\s+EIBCALEN\s*(?:=|IS\s+EQUAL\s+TO|EQUAL)\s*(?:0|ZEROS?|ZEROES)\b"
)
_BLOCK_END = re.compile(r"\b(?:ELSE|END-IF)\b|\.\s")
_LITERAL = re.compile(r"'([A-Z0-9@#$]{1,8})\s*'")
_RETURN_TRANSID = re.compile(r"\bRETURN\s+TRANSID\b")
_XCTL_LITERAL = re.compile(r"\bXCTL\s+PROGRAM\s*\(\s*'([A-Z0-9@#$]{1,8})\s*'")
_IF_OR_ELSE = re.compile(r"\bIF\s+([^\n]+)|\bELSE\b|\bEND-IF\b|\.(?=\s|$)")
_SENTENCE_END = re.compile(r"\.(?=\s|$)")
_BMS_TEXT = re.compile(r"INITIAL\s*=\s*'([^']*)'", re.IGNORECASE)
_TITLE = re.compile(r"^[A-Za-z][A-Za-z &/'-]{2,39}$")
#: A literal that only shows a field's format (``dd mmm yyyy``, ``hh:mm``).
_PLACEHOLDER = re.compile(r"^(?:d{1,2}|m{1,3}|y{2,4}|h{1,2}|s{1,2}|x+|9+|z+|n+)$", re.I)
_NAV = {"XCTL", "LINK"}
_UPDATES = {"WRITE", "REWRITE", "DELETE"}
#: Journeys written, at most.
MAX_JOURNEYS = 5
#: Flows for transactions no journey reaches, at most, and their steps.
MAX_OTHERS = 2
MAX_OTHER_STEPS = 6
#: Names listed in one note, at most.
MAX_NAMES = 3
#: A header comment short enough to name a screen or program by.
MAX_TITLE = 48


#: Program path -> {program path it hands control to: how (XCTL, LINK, NEXT
#: for a dispatcher's next-program item)}.
Moves = dict[str, dict[str, str]]


@dataclass
class Screen:
    """One CICS program: the transaction starting it, its screen title,
    what it reads and changes, and how it hands control on."""

    file: ScanFile
    tran: str = ""
    title: str = ""
    reads: list[str] = field(default_factory=list)
    changes: list[str] = field(default_factory=list)
    #: The members it CALLs: name -> path.
    calls: dict[str, str] = field(default_factory=dict)
    #: program path -> the CICS command (XCTL, LINK) reaching it.
    nav: dict[str, str] = field(default_factory=dict)
    fallbacks: set[str] = field(default_factory=set)
    #: program path -> the IF condition its literal XCTL sits under
    #: ("otherwise" for an ELSE branch).
    when: dict[str, str] = field(default_factory=dict)
    pseudo: bool = False
    #: The transactions its RETURN TRANSID names (the scan's
    #: ``starts_transaction`` rows); "" for a data name nothing traced.
    returns: set[str] = field(default_factory=set)
    #: Whether it sends a BMS map (a screen), rather than only logic.
    mapped: bool = False
    #: program path -> the data item it names that program in, for a
    #: transfer through a dispatcher (``nav`` says ``NEXT``).
    via: dict[str, str] = field(default_factory=dict)

    @property
    def name(self) -> str:
        return self.file.name.upper()

    def label(self) -> str:
        what = self.title or self.name
        tag = " / ".join(x for x in (self.tran, self.name) if x != what and x)
        return f"{what} ({tag})" if tag else what


@dataclass
class _Walk:
    screens: dict[str, Screen]
    depth: dict[str, int]
    parent: dict[str, str]
    entries: list[str]

    def path(self, node: str) -> list[str]:
        out = [node]
        while out[-1] in self.parent:
            out.append(self.parent[out[-1]])
        return out[::-1]

    def children(self, node: str) -> list[str]:
        return [c for c, p in self.parent.items() if p == node]

    def returns(self, node: str) -> list[str]:
        """Where *node* hands control back to: screens no farther from the
        entry, the nearest (deepest) first."""
        here = self.depth[node]
        back = [
            t
            for t in self.screens[node].nav
            if t in self.depth
            and self.depth[t] < here
            and t not in self.screens[node].fallbacks
        ]
        return sorted(back, key=lambda t: (-self.depth[t], t))


def online_flows(
    scan: ScanData,
    root: Path,
    routes: list[dict[str, Any]],
    mapsets: Any,
    purposes: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    """Journeys through the screens, then flows for transactions they do
    not reach; *mapsets* is ``screens.mapsets(scan, root)``, *purposes*
    each member's header comment (``purpose.py``), which names a program
    with no screen of its own."""
    return online_all(scan, root, routes, mapsets, purposes)[0]


def online_all(
    scan: ScanData,
    root: Path,
    routes: list[dict[str, Any]],
    mapsets: Any,
    purposes: dict[str, str] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]], Moves]:
    """:func:`online_flows`, the journey to every screen the walk reaches,
    by program path (what the Screens menu plays), and how each program
    hands control on (:data:`Moves`)."""
    screens = _screens(scan, root, routes, mapsets, purposes or {})
    moves: Moves = {p: dict(s.nav) for p, s in screens.items() if s.nav}
    if not screens:
        return [], {}, moves
    walk = _walk(screens)
    flows = _journeys(walk) if walk else []
    reached = set(walk.depth) if walk else set()
    every = {}
    if walk:
        for path in walk.depth:
            if _shown(walk, path):
                every[path] = _journey(walk, path, deeper=True)
    for screen in screens.values():
        if screen.tran and screen.file.path not in reached:
            every[screen.file.path] = _other(screens, screen)
    return flows + _others(screens, reached), every, moves


def _screens(
    scan: ScanData,
    root: Path,
    routes: list[dict[str, Any]],
    mapsets: Any,
    purposes: dict[str, str],
) -> dict[str, Screen]:
    by_id = {f.id: f for f in scan.files}
    programs = {f.path: f for f in scan.files if f.kind == "program"}
    trans: dict[str, str] = {}
    for route in routes:
        if (
            route["f"] in programs
            and route["h"].upper() == programs[route["f"]].name.upper()
        ):
            trans.setdefault(route["f"], route["p"])
    out: dict[str, Screen] = {}
    copied_by = _copied_by(scan, by_id)
    for link in scan.links:
        source = by_id.get(link.source_id)
        if source is None:
            continue
        # a copybook's EXEC CICS LINK or READ runs in each program copying it
        users = [source] if source.path in programs else copied_by.get(source.id, [])
        for user in users:
            screen = out.setdefault(user.path, Screen(user))
            _add_link(screen, link, by_id)
    for path in trans:
        out.setdefault(path, Screen(programs[path]))
    names = {f.name.upper() for f in programs.values()}
    _dispatch(out, root, names)
    cics = {p: s for p, s in out.items() if p in trans or s.nav}
    todo = list(cics)
    while todo:  # and the programs they LINK to (the work behind a screen)
        for target, how in out[todo.pop()].nav.items():
            if how == "LINK" and target not in cics:
                cics[target] = out.setdefault(target, Screen(programs[target]))
                todo.append(target)
    defined, sends = mapsets
    shared = Counter(m for sent in sends.values() for m in set(sent))
    for path, screen in cics.items():
        screen.tran = trans.get(path, "")
        screen.pseudo = returns_to_itself(screen)
        maps = [defined[m] for m in sends.get(path, []) if m in defined]
        said = purposes.get(path, "")
        short = said if len(said) <= MAX_TITLE else ""
        if maps and any(shared[m] > 1 for m in sends.get(path, [])) and short:
            screen.title = short  # one mapset, many programs: its own words
        else:
            title = _title(root, maps or _named_like(screen.name, defined))
            screen.title = title or short
        screen.mapped = bool(maps or _named_like(screen.name, defined))
        _read_source(screen, root, names)
    return cics


_DISPATCH = re.compile(r"\b(?:LINK|XCTL)\s+PROGRAM\s*\(\s*([A-Z][A-Z0-9-]*)\s*\)")
_MOVE_LITERAL = re.compile(r"\bMOVE\s+'([A-Z0-9@#$]{1,8})\s*'\s+TO\s+([A-Z][A-Z0-9-]*)")


def _dispatch(screens: dict[str, Screen], root: Path, names: set[str]) -> None:
    """Transfers made through a dispatcher: one program LINKs or XCTLs to
    the program named in a data item (``LINK PROGRAM(BANK-NEXT-PROG)``), and
    others choose the next one by moving a literal there (``MOVE 'BBANK50P'
    TO BANK-NEXT-PROG``). The program moving the literal hands control to
    that program, through the dispatcher."""
    codes = {path: _code(root, path) for path in screens}
    items = {m.group(1) for code in codes.values() for m in _DISPATCH.finditer(code)}
    if not items:
        return
    paths = {s.name: p for p, s in screens.items()}
    for path, code in codes.items():
        screen = screens[path]
        for literal, item in _MOVE_LITERAL.findall(code):
            target = paths.get(literal)
            if item in items and literal in names and target and target != path:
                if target not in screen.nav:
                    screen.nav[target] = "NEXT"
                    screen.via[target] = item


def _copied_by(scan: ScanData, by_id: dict[int, ScanFile]) -> dict[int, list[ScanFile]]:
    """Copybook id -> the programs that COPY it, directly or through other
    copybooks."""
    copies: dict[int, set[int]] = defaultdict(set)
    for link in scan.links:
        target = by_id.get(link.target_id) if link.target_id else None
        if link.type == "includes" and target is not None and target.kind == "copybook":
            copies[link.source_id].add(target.id)
    out: dict[int, list[ScanFile]] = defaultdict(list)
    for f in scan.files:
        if f.kind != "program":
            continue
        seen: set[int] = set()
        todo = list(copies.get(f.id, ()))
        while todo:
            book = todo.pop()
            if book not in seen:
                seen.add(book)
                out[book].append(f)
                todo += copies.get(book, ())
    return out


def returns_to_itself(screen: Screen) -> bool:
    """Pseudo-conversational: its RETURN TRANSID names its own transaction
    (or a data name nothing traced), not only another one."""
    return bool(screen.tran) and bool(screen.returns & {screen.tran, ""})


def _add_link(screen: Screen, link: Any, by_id: dict[int, ScanFile]) -> None:
    command = str(link.detail.get("cics_command") or "").upper()
    target = by_id.get(link.target_id) if link.target_id else None
    if link.type == "starts_transaction" and command == "RETURN":
        traced = link.target_kind == "transaction"
        screen.returns.add(link.target_name.upper() if traced else "")
        return
    if link.type == "calls" and target is not None and target.kind == "program":
        if target.id == screen.file.id:
            return
        if command in _NAV:
            screen.nav.setdefault(target.path, command)
        elif not command:
            screen.calls.setdefault(target.name.upper(), target.path)
        return
    what = _data_name(link, command)
    if what is None:
        return
    name, changes = what
    bucket = screen.changes if changes else screen.reads
    if name not in bucket:
        bucket.append(name)


def _data_name(link: Any, command: str) -> tuple[str, bool] | None:
    """(what a program uses, whether it changes it) for CICS files, DB2
    tables and IMS segments; None for anything else."""
    if (
        link.type in ("reads_file", "writes_file")
        and link.detail.get("access_method") == "CICS"
    ):
        return f"CICS file {link.target_name.upper()}", command in _UPDATES
    if link.type in ("reads_table", "writes_table"):
        return f"DB2 table {link.target_name}", link.type == "writes_table"
    if link.type == "uses_ims_segment":
        return f"IMS segment {link.target_name.upper()}", False
    return None


def _code(root: Path, path: str) -> str:
    """A COBOL member's code, upper case, without sequence numbers,
    comment lines or what follows column 72."""
    from lucille.core.lines import split_source_lines
    from lucille.core.source_io import read_source

    try:
        lines = split_source_lines(read_source(root / path))
    except OSError:
        return ""
    kept = [ln[7:72] for ln in lines if len(ln) > 7 and ln[6] not in "*/"]
    return "\n".join(kept).upper()


def _read_source(screen: Screen, root: Path, names: set[str]) -> None:
    code = _code(root, screen.file.path)
    if not screen.returns:  # a scan from before ``starts_transaction`` rows
        screen.pseudo = bool(_RETURN_TRANSID.search(code))
    by_name = {p.rsplit("/", 1)[-1].rsplit(".", 1)[0].upper(): p for p in screen.nav}
    for match in _XCTL_LITERAL.finditer(code):
        path = by_name.get(match.group(1))
        cond = _condition(code[max(0, match.start() - 600) : match.start()])
        if path and cond and path not in screen.when:
            screen.when[path] = cond
    for match in _EIBCALEN_ZERO.finditer(code):
        end = _BLOCK_END.search(code, match.end())
        block = code[match.end() : end.start() if end else len(code)]
        for literal in _LITERAL.findall(block):
            if literal in by_name and literal in names:
                screen.fallbacks.add(by_name[literal])


def _named_like(program: str, defined: dict[str, str]) -> list[str]:
    """The BMS member named like the program, or like it less its last
    letter (COACTUPC -> COACTUP), for a program naming its mapset in a
    variable."""
    found = defined.get(program) or (
        defined.get(program[:-1]) if len(program) > 4 else None
    )
    return [found] if found else []


def _condition(before: str) -> str:
    """The IF condition the code right after *before* runs under
    ("otherwise" in its ELSE branch); empty outside any IF."""
    open_ifs: list[list[str]] = []  # [condition, "otherwise" once in ELSE]
    for found in _IF_OR_ELSE.finditer(before):
        token = found.group(0)
        if token == ".":
            open_ifs.clear()  # a period ends every open IF
        elif token.startswith("END-IF"):
            if open_ifs:
                open_ifs.pop()
        elif token.startswith("ELSE"):
            if open_ifs:
                open_ifs[-1].append("otherwise")
        elif not _SENTENCE_END.search(found.group(1)):
            open_ifs.append([" ".join(found.group(1).split())])
        else:
            open_ifs.clear()
    return open_ifs[-1][-1] if open_ifs else ""


def _title(root: Path, bms: list[str]) -> str:
    """The first literal on the screen that reads like a heading
    ("Update Account"): letters and spaces only, no field label."""
    from lucille.core.source_io import read_source

    for path in bms:
        try:
            text = read_source(root / path)
        except OSError:
            continue
        for literal in _BMS_TEXT.findall(text):
            words = literal.strip()
            if _TITLE.match(words) and len(words.split()) >= 2:
                if all(_PLACEHOLDER.match(w) for w in words.split()):
                    continue
                return " ".join(words.split())
    return ""


def screen_titles(scan: ScanData, root: Path, mapsets: Any) -> dict[str, str]:
    """Member path -> the heading on its screen ("Update Account"): for
    each BMS member, and each program sending a mapset (or named like one)."""
    defined, sends = mapsets
    out = {path: _title(root, [path]) for path in defined.values()}
    for f in scan.files:
        if f.kind != "program":
            continue
        maps = [defined[m] for m in sends.get(f.path, []) if m in defined]
        title = _title(root, maps or _named_like(f.name.upper(), defined))
        if title:
            out[f.path] = title
    return {p: t for p, t in out.items() if t}


def _entries(screens: dict[str, Screen]) -> list[str]:
    """The screens a user starts from: those most programs fall back to;
    else transactions no other screen transfers to."""
    falls = Counter(t for s in screens.values() for t in s.fallbacks)
    found = [
        p
        for p, n in falls.most_common()
        if n >= 2 and screens.get(p) and screens[p].tran
    ]
    if found:
        return found[:1]
    reached = {t for s in screens.values() for t in s.nav if t not in s.fallbacks}
    return sorted(
        p for p, s in screens.items() if s.tran and s.nav and p not in reached
    )


def _walk(screens: dict[str, Screen]) -> _Walk | None:
    entries = _entries(screens)
    depth = dict.fromkeys(entries, 0)
    parent: dict[str, str] = {}
    todo = list(entries)
    while todo:
        node = todo.pop(0)
        screen = screens[node]
        for target in screen.nav:
            if target in depth or target in screen.fallbacks or target not in screens:
                continue
            depth[target] = depth[node] + 1
            parent[target] = node
            todo.append(target)
    if len(depth) < 2:
        return None
    return _Walk(screens, depth, parent, entries)


def _journeys(walk: _Walk) -> list[dict[str, Any]]:
    deepest = max(d for p, d in walk.depth.items() if _shown(walk, p))
    floor = 2 if deepest >= 2 else 1
    targets = [p for p, d in walk.depth.items() if d >= floor and _shown(walk, p)]
    by_menu: dict[str, list[str]] = defaultdict(list)
    for target in sorted(targets, key=lambda p: _deep_rank(walk, p)):
        by_menu[walk.path(target)[min(floor - 1, 1)]].append(target)
    picked: list[str] = []
    changed: dict[str, set[str]] = defaultdict(set)
    while len(picked) < MAX_JOURNEYS and any(by_menu.values()):
        for menu in sorted(by_menu, key=lambda m: (-len(walk.children(m)), m)):
            if by_menu[menu] and len(picked) < MAX_JOURNEYS:
                target = _next_target(walk, by_menu[menu], changed[menu])
                changed[menu] |= _changes(walk, target)
                picked.append(target)
    return [_journey(walk, t, deeper=True) for t in picked]


def _next_target(walk: _Walk, queue: list[str], changed: set[str]) -> str:
    """The best-ranked screen of *queue* that changes something the
    journeys from its menu do not already show (else simply the first),
    taken off the queue."""
    for i, target in enumerate(queue):
        changes = _changes(walk, target)
        if not changes or not changes <= changed:
            return queue.pop(i)
    return queue.pop(0)


def _changes(walk: _Walk, node: str) -> set[str]:
    """What *node* and the programs it links down to change."""
    out = set(walk.screens[node].changes)
    for below in _below(walk, node):
        out |= set(walk.screens[below].changes)
    return out


def _deep_rank(walk: _Walk, node: str) -> tuple[int, int, int, str]:
    reads = set(walk.screens[node].reads)
    for below in _below(walk, node):
        reads |= set(walk.screens[below].reads)
    changes = _changes(walk, node)
    return (-len(changes), -len(reads), -walk.depth[node], walk.screens[node].name)


def _rank(screen: Screen, depth: int) -> tuple[int, int, int, str]:
    return (-len(screen.changes), -len(screen.reads), -depth, screen.name)


def _journey(walk: _Walk, target: str, deeper: bool = False) -> dict[str, Any]:
    """The walk from the first screen to *target* and back; *deeper* goes
    on below *target* through the programs it links to (the one changing
    the most data each time), for a function whose work happens there."""
    path = walk.path(target)
    if deeper:
        path += _below(walk, target)
    back = walk.returns(target)
    steps = [
        _step(walk, node, path[i + 1] if i + 1 < len(path) else None)
        for i, node in enumerate(path)
    ]
    if back:
        how = walk.screens[target].nav.get(back[0], "XCTL")
        word = "XCTL" if how == "XCTL" else "LINK" if how == "LINK" else "next"
        who = "It" if path[-1] == target else f"{walk.screens[target].name} then"
        steps[-1]["note"] += (
            f" {who} hands control back to {walk.screens[back[0]].name} ({word})."
        )
        steps.append(
            {
                "ref": f"f:{back[0]}",
                "note": f"Back on {walk.screens[back[0]].label()}.",
            }
        )
    screen = walk.screens[target]
    return {
        "id": f"online.{screen.name}",
        "title": f"Online: {screen.title or screen.name}"
        + (f" ({screen.tran})" if screen.tran else ""),
        "description": _journey_description(walk, path, target, back),
        "steps": steps,
    }


def _journey_description(
    walk: _Walk, path: list[str], target: str, back: list[str]
) -> str:
    start = walk.screens[path[0]].label()
    screen = walk.screens[target]
    dest = screen.title or screen.name
    if path[0] == target:
        base = f"Starts at {screen.label()}"
    else:
        base = f"{start} → {dest} ({screen.name})"
    if back:
        return f"{base}, returning to {walk.screens[back[0]].label()}."
    return f"{base}."


def _below(walk: _Walk, node: str) -> list[str]:
    out: list[str] = []
    seen = set(walk.path(node))
    while True:
        here = walk.screens[node]
        kids = [
            c
            for c, how in here.nav.items()
            if how == "LINK"
            and c in walk.screens
            and c in walk.depth
            and c not in here.fallbacks
            and not walk.screens[c].mapped
            and not walk.screens[c].tran
            and c not in seen
            and not _utility(walk, c)
        ]
        if not kids:
            return out
        node = min(kids, key=lambda c: _rank(walk.screens[c], walk.depth[c]))
        out.append(node)
        seen.add(node)


#: A program this many others link to, changing nothing, is a shared
#: service (error logging, a date routine), not a step of the work.
UTILITY_CALLERS = 4


def _utility(walk: _Walk, node: str) -> bool:
    if walk.screens[node].changes:
        return False
    callers = sum(1 for s in walk.screens.values() if node in s.nav)
    return callers >= UTILITY_CALLERS


def _shown(walk: _Walk, node: str) -> bool:
    """Whether the Screens menu lists *node*: a screen (a transaction, a
    BMS map, a program the dispatcher passes control to), or the first
    program a screen links to (the function a menu option starts)."""
    screen = walk.screens[node]
    up = walk.parent.get(node)
    return bool(
        screen.tran
        or screen.mapped
        or (up and walk.screens[up].nav.get(node) == "NEXT")
        or (up and walk.screens[up].mapped)
        or not up
    )


def _step(walk: _Walk, node: str, nxt: str | None) -> dict[str, str]:
    screen = walk.screens[node]
    parts = [f"{screen.label()}{_data(screen)}."]
    if walk.depth[node] == 0 and walk.children(node):
        parts.append(_entry_text(walk, node))
    if nxt is not None:
        parts.append(_onward(walk, node, nxt))
    else:
        parts.append(_leaf_text(screen))
    return {"ref": f"f:{node}", "note": " ".join(p for p in parts if p)}


def _entry_text(walk: _Walk, node: str) -> str:
    falls = sum(1 for s in walk.screens.values() if node in s.fallbacks)
    text = ""
    if falls:
        text = (
            f"The first screen: {falls} other programs send a user here when "
            "started without a COMMAREA."
        )
    return text


def _onward(walk: _Walk, node: str, nxt: str) -> str:
    screen, target = walk.screens[node], walk.screens[nxt]
    if screen.nav[nxt] == "NEXT":
        return (
            f"It moves {target.name} to {screen.via[nxt]}, so control passes to "
            f"{target.name} next."
        )
    how = "transfers control (XCTL)" if screen.nav[nxt] == "XCTL" else "links (LINK)"
    others = [c for c in walk.children(node) if c != nxt]
    if not others:
        return f"It {how} to {target.name}."
    kids = others + [nxt]
    if len(kids) <= MAX_NAMES and all(c in screen.when for c in kids):
        ordered = sorted(kids, key=lambda c: screen.when[c] == "otherwise")
        branches = ", ".join(
            f"otherwise to {walk.screens[c].name}"
            if screen.when[c] == "otherwise"
            else f"to {walk.screens[c].name} when {screen.when[c]}"
            for c in ordered
        )
        return f"It {how} {branches}; this walk takes {target.name}."
    word = "screens" if all(walk.screens[c].mapped for c in kids) else "programs"
    return (
        f"It {how} to one of {len(others) + 1} {word}; this walk takes {target.name}."
    )


def _leaf_text(screen: Screen) -> str:
    parts = []
    if screen.calls:
        parts.append(f"It calls {', '.join(list(screen.calls)[:MAX_NAMES])}.")
    if screen.pseudo and screen.tran:
        parts.append(
            f"Pseudo-conversational: it ends each exchange with RETURN TRANSID "
            f"{screen.tran}, so the next Enter comes back to it."
        )
    return " ".join(parts)


def _data(screen: Screen) -> str:
    parts = []
    if screen.reads:
        parts.append(f"reads {_names(screen.reads)}")
    if screen.changes:
        parts.append(f"changes {_names(screen.changes)}")
    return ": " + "; ".join(parts) if parts else ""


def _names(items: list[str]) -> str:
    """``CICS file A, B; DB2 table C``: one kind word per run of names."""
    shown = items[:MAX_NAMES]
    groups: dict[str, list[str]] = defaultdict(list)
    for item in shown:
        kind, _, name = item.rpartition(" ")
        groups[kind].append(name)
    text = ", ".join(
        f"{kind}{'s' if len(ns) > 1 else ''} {', '.join(ns)}"
        for kind, ns in groups.items()
    )
    more = len(items) - len(shown)
    return text + (f" and {more} more" if more > 0 else "")


def _others(screens: dict[str, Screen], reached: set[str]) -> list[dict[str, Any]]:
    """Transactions no journey reaches (started by hand, by a trigger or a
    START): the program, then the members it transfers to or calls."""
    left = [s for p, s in screens.items() if s.tran and p not in reached]
    left.sort(key=lambda s: _rank(s, 0))
    return [_other(screens, screen) for screen in left[:MAX_OTHERS]]


def _other(screens: dict[str, Screen], screen: Screen) -> dict[str, Any]:
    steps = [
        {
            "ref": f"f:{screen.file.path}",
            "note": f"{screen.label()}{_data(screen)}. No menu leads here: it "
            "is started on its own (typed, triggered or STARTed).",
        }
    ]
    onward = [
        (path, f"by {command}")
        for path, command in screen.nav.items()
        if path not in screen.fallbacks
    ]
    onward += [(path, "by CALL") for path in screen.calls.values()]
    for path, how in onward[: MAX_OTHER_STEPS - 1]:
        other = screens.get(path)
        what = f"{other.label()}{_data(other)}" if other else Path(path).stem.upper()
        steps.append(
            {"ref": f"f:{path}", "note": f"{screen.name} reaches {what} {how}."}
        )
    return {
        "id": f"tran.{screen.tran}",
        "title": f"Transaction {screen.tran}: {screen.title or screen.name}",
        "description": "A transaction no menu leads to, and what it reaches.",
        "steps": steps,
    }
