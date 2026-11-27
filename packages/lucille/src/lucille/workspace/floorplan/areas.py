"""The business areas of an online application: the map's first screen.

An analyst asks "where is the account work?", not "where are the COBOL
programs?". :func:`business_areas` groups the online programs (those that
send a screen, and the programs they hand work to) by the thing their
screen heading and header comment talk about: "View Account" and "Update
Account" go to *Accounts*, "List Credit Cards" and "Update Credit Card
Details" to *Credit cards*, "ADD Policy" and "Motor Policy Menu" to
*Policies*. The word chosen for a program is, among the nouns of its
header comment (else of its heading), the one most other programs share;
a program with no such word joins the area of the programs that call it,
when they agree. An area needs two programs; each takes the BMS members
its programs send.
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field

#: Areas the map shows at most (the biggest).
MAX_AREAS = 10
#: Programs in an area, at least.
MIN_PROGRAMS = 2
#: A program called by this many others is a shared utility, in no area.
UTILITY_CALLERS = 4
#: A word in more than this share of the texts names no one area.
TOO_COMMON = 0.6

_WORD = re.compile(r"[A-Za-z]{3,}")
_NOT_NOUNS = frozenset(
    """view update list add delete inquire inquiry maintain maintenance display
    show screen menu program module process processing handling control main
    signon sign test the and for with from into this that between of to by on in
    its detail details new change create read get set print select browse enter
    record records file data information info general application demo sample
    decision various specific extended request requests determine populate obtain
    calculate transfer terminate pseudo conversation converation version used
    using default value values will your all any not are was out call link
    business logic accept sql region welcome perform daily monthly weekly annual
    yearly transaction transact""".split()
)
#: Broad operational nouns that should only group programs when no more
#: specific functional noun (e.g. report, type, interest, card) applies.
_GENERIC_NOUNS = frozenset("batch online".split())
#: Nouns read as they are, never with an "s".
_UNCOUNTED = frozenset("insurance security admin billing data interest".split())
#: Mainframe acronyms: written in capitals and never pluralized ("CICS", not
#: "Cicses").
_ACRONYMS = frozenset("cics ims dli jcl sql vsam bms ibm cobol".split())


@dataclass
class Area:
    """A business area: its id, label, summary and member paths."""

    id: str
    label: str
    summary: str
    paths: list[str] = field(default_factory=list)


def _nouns(text: str) -> list[str]:
    out = []
    for word in _WORD.findall(re.sub(r"\([^)]*\)", " ", text)):
        w = word.lower()
        if len(w) > 4 and w.endswith("s") and not w.endswith("ss"):
            w = w[:-1]
        if w not in _NOT_NOUNS and w not in out:
            out.append(w)
    return out


def _plural(word: str) -> str:
    if word in _ACRONYMS:
        return word.upper()
    if word in _UNCOUNTED:
        return word
    if word.endswith(("s", "x", "ch", "sh")):
        return word + "es"
    if word.endswith("y") and word[-2:-1] not in "aeiou":
        return word[:-1] + "ies"
    return word + "s"


def online_programs(
    senders: set[str], calls: dict[str, set[str]]
) -> tuple[set[str], dict[str, set[str]]]:
    """The programs that send a screen and those they call or link to (not
    shared utilities), and who calls each."""
    callers: dict[str, set[str]] = defaultdict(set)
    for a, targets in calls.items():
        for b in targets:
            callers[b].add(a)
    found, todo = set(senders), list(senders)
    while todo:
        for target in sorted(calls.get(todo.pop(), ())):
            if target not in found and len(callers[target]) < UTILITY_CALLERS:
                found.add(target)
                todo.append(target)
    return found, callers


#: A heading or header comment that starts the application, not an area.
_START = re.compile(
    r"\b(?:main\s+menu|admin\w*\s+menu|sign\s*-?\s*on|log\s*on|welcome\s+to)\b", re.I
)
START = "start"


def _keys(texts: dict[str, tuple[str, str]]) -> dict[str, str]:
    """Each program's word: the noun of its screen heading (else header
    comment) the most other programs share; a heading three or more
    programs share says nothing about any one of them."""
    shared_titles = Counter(title for title, _ in texts.values() if title)
    nouns = {
        p: (_nouns(title) if shared_titles[title] < 3 else [], _nouns(purpose))
        for p, (title, purpose) in texts.items()
    }
    df: Counter[str] = Counter()
    for own, heading in nouns.values():
        df.update(set(own) | set(heading))
    # in a handful of programs one word may well name them all
    limit = len(texts) if len(texts) < 5 else int(len(texts) * TOO_COMMON)
    keys = {}
    for path, (heading, own) in nouns.items():
        if (
            _START.search(texts[path][0])
            or not heading
            and _START.search(texts[path][1])
        ):
            keys[path] = START
            continue
        for words in (heading, own):
            shared = [w for w in words if 2 <= df[w] <= limit]
            specific = [w for w in shared if w not in _GENERIC_NOUNS]
            pool = specific or shared
            if pool:  # the most shared; between equals, the last (the head noun)
                keys[path] = max(pool, key=lambda w: (df[w], words.index(w)))
                break
    return keys


def _inherit(
    keys: dict[str, str], programs: set[str], callers: dict[str, set[str]]
) -> None:
    """A program with no word of its own takes its callers' when they agree."""
    changed = True
    while changed:
        changed = False
        for path in sorted(programs - keys.keys()):
            found = {keys[c] for c in callers.get(path, ()) if c in keys}
            if len(found) == 1:
                keys[path] = found.pop()
                changed = True


def _label(key: str, texts: list[str]) -> str:
    """*key* with the word that most often stands beside it ("credit card"),
    in the plural: "Credit cards"."""
    if key == START:
        return "Sign-on and menus"
    pairs: Counter[tuple[str, str]] = Counter()
    for text in texts:
        found = re.search(rf"\b([a-z]{{3,}})\s+{key}", text.lower())
        if found and found.group(1) not in _NOT_NOUNS:
            pairs[(found.group(1), key)] += 1
    words = [key]
    if pairs:
        (first, second), count = pairs.most_common(1)[0]
        if count * 2 > len(texts) and count >= 2:
            words = [first, second]
    last = words[-1]
    words = [w.upper() if w in _ACRONYMS else w for w in words[:-1]]
    words.append(_plural(last))
    text = " ".join(words)
    return text[:1].upper() + text[1:]


def business_areas(
    senders: dict[str, list[str]],
    calls: dict[str, set[str]],
    titles: dict[str, str],
    purposes: dict[str, str],
) -> list[Area]:
    """The areas of the online programs. *senders*: program path -> the BMS
    member paths it sends; *calls*: program path -> the program paths it
    calls or links to; *titles* and *purposes*: each member's screen heading
    and header comment."""
    programs, callers = online_programs(set(senders), calls)
    texts = {
        p: (titles.get(p, ""), purposes.get(p, ""))
        for p in programs
        if titles.get(p) or purposes.get(p)
    }
    keys = _keys(texts)
    _inherit(keys, programs, callers)
    groups: dict[str, list[str]] = defaultdict(list)
    for path in sorted(keys):
        groups[keys[path]].append(path)
    ranked = sorted(
        (g for g in groups.items() if len(g[1]) >= MIN_PROGRAMS),
        key=lambda g: (-len(g[1]), g[0]),
    )[:MAX_AREAS]
    sent_by: dict[str, set[str]] = defaultdict(set)
    for program, maps in senders.items():
        for m in maps:
            sent_by[m].add(keys.get(program, ""))
    areas = []
    for key, members in ranked:
        label = _label(key, [texts.get(p, ("", ""))[0] for p in members])
        maps = sorted(
            {m for p in members for m in senders.get(p, []) if sent_by[m] == {key}}
        )
        areas.append(
            Area(
                f"area.{key}",
                label,
                _summary(members, titles, purposes),
                members + maps,
            )
        )
    return areas


def _summary(
    members: list[str], titles: dict[str, str], purposes: dict[str, str]
) -> str:
    count = len(members)
    programs = f"{count} program{'s' if count != 1 else ''}"
    seen = list(dict.fromkeys(titles[p] for p in members if titles.get(p)))
    lead = "Screens"
    if len(seen) * 2 <= count:  # too few headings to say what the area does
        seen = list(dict.fromkeys(purposes[p] for p in members if purposes.get(p)))
        lead = "What they do"
    if not seen:
        return f"{programs}."
    more = f" and {len(seen) - 5} more" if len(seen) > 5 else ""
    return f"{lead}: {', '.join(seen[:5])}{more}. {programs}."


def _sole_area(targets: set[str], member_area: dict[str, str]) -> str | None:
    found = {member_area[t] for t in targets if t in member_area}
    return found.pop() if len(found) == 1 else None


def _attach_by_links(
    unassigned: list[str],
    member_area: dict[str, str],
    links: dict[str, set[str]],
) -> None:
    changed = True
    while changed:
        changed = False
        for path in unassigned:
            if path in member_area:
                continue
            area_id = _sole_area(links.get(path, set()), member_area)
            if area_id:
                member_area[path] = area_id
                changed = True


_TECH_WORDS = frozenset(
    """vsam cics ims db2 dli jcl cobol asm pli rexx name names compile
    compiles wait waits execute executes step steps job jobs batch utility
    utilities dataset datasets copybook copybooks idcams sort iebgener
    iefbr14 dfhcsdup ikjeft01 sdsf ftp map mapset bms csd ddl dbd psb""".split()
)


def _pick_noun_target(
    path: str,
    nouns: list[str],
    keys: dict[str, str],
    area_by_key: dict[str, Area],
) -> tuple[str | None, str | None]:
    """Choose an existing area id or a new group key for *path*, preferring
    specific functional nouns over broad ones in :data:`_GENERIC_NOUNS`."""
    specific = next(
        (n for n in nouns if n in area_by_key and n not in _GENERIC_NOUNS), None
    )
    if specific:
        return area_by_key[specific].id, None
    key = keys.get(path)
    if key and key not in _TECH_WORDS and key not in _GENERIC_NOUNS:
        return None, key
    fallback = next((n for n in nouns if n in area_by_key), None)
    if fallback:
        return area_by_key[fallback].id, None
    if key and key not in _TECH_WORDS:
        return None, key
    return None, None


def _attach_by_nouns(
    remaining: list[str],
    purposes: dict[str, str],
    area_by_key: dict[str, Area],
    member_area: dict[str, str],
) -> list[Area]:
    extra: list[Area] = []
    texts = {p: ("", purposes[p]) for p in remaining if purposes.get(p)}
    keys = _keys(texts)
    groups: dict[str, list[str]] = defaultdict(list)
    for path in remaining:
        nouns = _nouns(purposes.get(path, ""))
        area_id, group_key = _pick_noun_target(path, nouns, keys, area_by_key)
        if area_id:
            member_area[path] = area_id
        elif group_key:
            groups[group_key].append(path)
    for key, members in sorted(groups.items(), key=lambda g: (-len(g[1]), g[0])):
        if len(members) < MIN_PROGRAMS:
            continue
        if key in area_by_key:
            for p in members:
                member_area[p] = area_by_key[key].id
        else:
            area = Area(
                f"area.{key}",
                _label(key, [purposes.get(p, "") for p in members]),
                _summary(members, {}, purposes),
                list(members),
            )
            extra.append(area)
            area_by_key[key] = area
            for p in members:
                member_area[p] = area.id
    return extra


def _rehome_generic(
    areas: list[Area],
    area_by_key: dict[str, Area],
    member_area: dict[str, str],
    purposes: dict[str, str],
    links: dict[str, set[str]],
) -> None:
    """Move members of broad areas (e.g. ``area.start``) into newly created
    specific areas (e.g. ``area.report``) when their text matches."""
    specific_keys = {k for k in area_by_key if k not in _GENERIC_NOUNS and k != START}
    for path, aid in list(member_area.items()):
        key = aid.removeprefix("area.")
        if key not in _GENERIC_NOUNS and key != START:
            continue
        text = purposes.get(path, "")
        if key == START and _START.search(text):
            continue
        nouns = _nouns(text)
        hit = next((n for n in nouns if n in specific_keys), None)
        if hit:
            target_id = area_by_key[hit].id
            member_area[path] = target_id
            for peer in links.get(path, ()):
                if peer.lower().endswith(".bms") and member_area.get(peer) in (
                    None,
                    aid,
                ):
                    member_area[peer] = target_id


def _rebuild_areas(
    all_areas: list[Area],
    member_area: dict[str, str],
    purposes: dict[str, str],
) -> list[Area]:
    by_area: dict[str, list[str]] = defaultdict(list)
    for path, aid in member_area.items():
        by_area[aid].append(path)
    out: list[Area] = []
    for a in all_areas:
        paths = list(dict.fromkeys(by_area.get(a.id, [])))
        if not paths:
            continue
        non_bms = [p for p in paths if not p.lower().endswith(".bms")]
        summary = (
            a.summary
            if paths == a.paths
            else _summary(non_bms or paths, {}, purposes)
            if not a.summary.startswith("Screens:")
            else a.summary
        )
        out.append(Area(a.id, a.label, summary, paths))
    return out


def extend_areas_with_batch(
    areas: list[Area],
    candidates: list[str],
    links: dict[str, set[str]],
    purposes: dict[str, str],
    data_links: dict[str, set[str]],
) -> list[Area]:
    """Extend online *areas* with batch jobs and non-screen programs.

    Assigns *candidates* (batch jobs, procs, and programs not yet in *areas*)
    by: (1) execution/call affinity to an existing area, (2) shared noun in
    their header comment (*purposes*), and (3) datasets/tables used solely by
    one area.
    """
    if not areas and not candidates:
        return areas
    member_area = {p: a.id for a in areas for p in a.paths}
    area_by_key = {a.id.removeprefix("area."): a for a in areas}
    todo = [p for p in candidates if p not in member_area]
    _attach_by_links(todo, member_area, links)
    extra = _attach_by_nouns(
        [p for p in todo if p not in member_area], purposes, area_by_key, member_area
    )
    if extra:
        _rehome_generic(areas, area_by_key, member_area, purposes, links)
        _attach_by_links([p for p in todo if p not in member_area], member_area, links)
    _attach_by_links([p for p in todo if p not in member_area], member_area, data_links)
    # Assign by shared dataset/table if all area users of that store agree.
    store_areas: dict[str, set[str]] = defaultdict(set)
    for path, aid in member_area.items():
        for store in data_links.get(path, ()):
            store_areas[store].add(aid)
    for path in todo:
        if path in member_area:
            continue
        store_found: set[str] = {
            next(iter(store_areas[s]))
            for s in data_links.get(path, ())
            if len(store_areas.get(s, ())) == 1
        }
        if len(store_found) == 1:
            member_area[path] = store_found.pop()
    return _rebuild_areas(areas + extra, member_area, purposes)
