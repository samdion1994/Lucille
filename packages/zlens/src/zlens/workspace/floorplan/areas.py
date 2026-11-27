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
    business logic accept sql region welcome perform""".split()
)
#: Nouns read as they are, never with an "s".
_UNCOUNTED = frozenset("insurance security admin billing data".split())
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
            if shared:  # the most shared; between equals, the last (the head noun)
                keys[path] = max(shared, key=lambda w: (df[w], words.index(w)))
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
