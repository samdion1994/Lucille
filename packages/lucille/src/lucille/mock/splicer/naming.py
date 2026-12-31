"""Deterministic (category, key) -> UT-...-TALLY field naming.

CALL keeps v1's UT-<NAME>-TALLY shape so existing .cut files whose mock
bodies reference tally fields keep working; every other category prefixes
the category word (UT-READ-INFILE-TALLY, UT-SQL-UPDATE-ORDERS-TALLY).
DYNCALL prefixes its .cut keyword CALL, not the internal category name
(UT-CALL-WS-PGM-NAME-TALLY): that is what a .cut author would guess from
writing MOCK CALL WS-PGM-NAME, and it can never collide with a static
CALL's un-prefixed shape for the same spelling.

A name is a pure function of (category, key) -- never of which other keys
the suite (or the --case/--tag selection) happens to hold -- because
generate writes these names into mock bodies (issue #314: an order-based
-2 suffix moved to the other file's tally when a case was added above, and
the happy path hung). When sanitizing the key would lose information (the
body is cut at the length cap, or punctuation is folded to `-`), the body
is cut shorter and a 4-hex-digit hash of the full (category, key) is
appended: UT-READ-CUSTOMER-MA-7F3A-TALLY. Two keys can then still meet
only by a hash collision or by differing in nothing but letter case or a
space vs. a hyphen; the registry suffixes -2, -3, ... on such a residual
collision, in first-appearance order, as a last resort.
"""

from __future__ import annotations

import hashlib
import re

from lucille.mock.analysis.flow_probes import probe_keys
from lucille.mock.model import MockCategory, MockTestSuite

_NON_COBOL_NAME_CHAR_RE = re.compile(r"[^A-Z0-9-]")

# "UT-" + body + "-TALLY" must stay a valid COBOL word everywhere (30-char
# conservative limit, well under GnuCOBOL's 63): cap the body at 21.
_MAX_BODY = 21
# Room left for the body before "-" + the 4-digit hash.
_HASH_DIGITS = 4
_HASHED_BODY = _MAX_BODY - _HASH_DIGITS - 1


def _sanitize(text: str) -> str:
    sanitized = _NON_COBOL_NAME_CHAR_RE.sub("-", text.upper())
    sanitized = re.sub(r"-{2,}", "-", sanitized).strip("-")
    return sanitized


def tally_name(category: MockCategory, key: str) -> str:
    """The tally field for (category, key), independent of any other key."""
    raw = key if category is MockCategory.CALL else f"{category.keyword} {key}"
    body = _sanitize(raw)
    lossless = body == raw.upper().replace(" ", "-")
    if lossless and body and len(body) <= _MAX_BODY:
        return f"UT-{body}-TALLY"
    digest = hashlib.sha1(f"{category.value}:{key}".encode()).hexdigest()
    stem = body[:_HASHED_BODY].rstrip("-") or "MOCK"
    return f"UT-{stem}-{digest[:_HASH_DIGITS].upper()}-TALLY"


def rewinds_on_open(category: MockCategory, key: str) -> bool:
    """Whether a ROWS mock of (category, key) models data an OPEN starts
    again from the top: a READ of a file, or an EXEC SQL FETCH."""
    if category is MockCategory.READ:
        return True
    return category is MockCategory.SQL and key.upper().split()[:1] == ["FETCH"]


#: The running case's call counter for ordering VERIFYs: each call of a
#: key an ordering VERIFY reads takes the next number, so the first/last
#: positions of two keys compare in the order the calls happened.
ORDER_SEQUENCE = "UT-CALL-ORDER"


#: The stdout marker a boundary site prints the first time a case reaches
#: it, in a `run --boundary-coverage` build: `__LUCILLE__ SITE: <line>`,
#: the site's line in the normalized source (`BoundarySite.line`).
SITE_MARKER = "__LUCILLE__ SITE: "
#: Printed by the driver around a case's BEFORE-EACH / AFTER-EACH PERFORMs
#: in such a build: `__LUCILLE__ SITES: HOOK` / `__LUCILLE__ SITES: OWN`.
SITE_PHASE_MARKER = "__LUCILLE__ SITES: "


def site_marker_lines(line: int, registry: TallyRegistry) -> list[str]:
    """Print the site's SITE marker, once per case. It carries no case id:
    like a MOCK marker, it belongs to the case whose START printed last."""
    seen = registry.site_seen(line)
    return [
        f"           IF {seen} NOT = UT-CURRENT-CASE",
        f"               MOVE UT-CURRENT-CASE TO {seen}",
        f'               DISPLAY "{SITE_MARKER}{line}"',
        "           END-IF",
    ]


class TallyRegistry:
    """Assigns and remembers the tally field name for every (category, key)
    mocked anywhere in a suite."""

    def __init__(self, suite: MockTestSuite) -> None:
        self._names: dict[tuple[MockCategory, str], str] = {}
        #: The keys whose ROWS a re-OPEN rewinds (`rewind_name`): a READ
        #: ROWS mock (a file read again from its first record after CLOSE
        #: and OPEN) and a FETCH ROWS mock (a cursor's result set fetched
        #: again from its first row after CLOSE and OPEN).
        self._rewound: set[tuple[MockCategory, str]] = set()
        for case in suite.test_cases:
            for mock in case.mocks:
                if mock.rows is not None and rewinds_on_open(mock.category, mock.key):
                    self._rewound.add((mock.category, mock.key))
        #: The keys an ordering VERIFY (`... WAS CALLED BEFORE|AFTER ...`)
        #: reads: each call of one also records its place in the case's
        #: call order (`count_lines`). Only these keys get the order
        #: fields, so a suite without ordering VERIFYs splices unchanged.
        self._ordered: set[tuple[MockCategory, str]] = {
            key
            for case in suite.test_cases
            for verification in case.verifications
            if verification.is_order
            for key in verification.keys()
        }
        taken: set[str] = set()

        counted = suite.all_mock_keys()
        counted += [key for key in probe_keys(suite) if key not in counted]
        for category, key in counted:
            name = tally_name(category, key)
            body = name.removeprefix("UT-").removesuffix("-TALLY")
            suffix = 2
            while name in taken:
                trimmed = body[: _MAX_BODY - len(str(suffix)) - 1].rstrip("-")
                name = f"UT-{trimmed}-{suffix}-TALLY"
                suffix += 1
            taken.add(name)
            self._names[(category, key)] = name
        # Per-site call counters (`UT-SITE-TALLY` in a mock body), filled
        # in by the injector as it splices each site that uses one and
        # declared by the driver, which is built after the injection.
        self._site_tallies: dict[int, str] = {}
        # Boundary-coverage "reached in this case" fields, likewise filled
        # in by the splice and declared by the driver.
        self._site_seen: dict[int, str] = {}

    def name(self, category: MockCategory, key: str) -> str:
        return self._names[(category, key)]

    def base_name(self, category: MockCategory, key: str) -> str:
        """The field holding the tally's value when the case's own PERFORM
        began, so VERIFY counts only that PERFORM's calls while the tally
        itself keeps counting as the ROWS cursor (issue #223). A tally
        always ends in -TALLY, so the -BASE twin can never collide with
        another tally."""
        return self.name(category, key).removesuffix("-TALLY") + "-BASE"

    def first_name(self, category: MockCategory, key: str) -> str:
        """The field holding the call-order position (`ORDER_SEQUENCE`) of
        the key's first call in the running case, 0 before it is called.
        Read by `VERIFY ... WAS CALLED BEFORE ...`."""
        return self.name(category, key).removesuffix("-TALLY") + "-FIRST"

    def last_name(self, category: MockCategory, key: str) -> str:
        """The call-order position of the key's latest call in the running
        case, 0 before it is called. Read by `VERIFY ... AFTER ...`."""
        return self.name(category, key).removesuffix("-TALLY") + "-LAST"

    def ordered(self, category: MockCategory, key: str) -> bool:
        return (category, key) in self._ordered

    def ordered_keys(self) -> list[tuple[MockCategory, str]]:
        return [key for key in self._names if key in self._ordered]

    def count_lines(self, category: MockCategory, key: str) -> list[str]:
        """The statements that count one call of (category, key): its tally,
        and for a key an ordering VERIFY reads, its place in the call
        order. Unindented; the caller indents them."""
        tally = self.name(category, key)
        lines = [f"ADD 1 TO {tally}"]
        if (category, key) not in self._ordered:
            return lines
        first = self.first_name(category, key)
        return lines + [
            f"ADD 1 TO {ORDER_SEQUENCE}",
            f"MOVE {ORDER_SEQUENCE} TO {self.last_name(category, key)}",
            f"IF {first} = 0",
            f"    MOVE {ORDER_SEQUENCE} TO {first}",
            "END-IF",
        ]

    def start_name(self, category: MockCategory, key: str) -> str:
        """The field holding a BEFORE-ALL mock's tally as BEFORE-ALL left it:
        each case inheriting the mock resumes its ROWS cursor there."""
        return self.name(category, key).removesuffix("-TALLY") + "-START"

    def rewind_name(self, category: MockCategory, key: str) -> str:
        """The field holding the tally's value at the last OPEN of the
        key's file or cursor: its ROWS hand out row `tally - rewind`, so a
        re-OPEN starts them again at row 1, while the tally keeps counting
        for VERIFY. Zero at every case start."""
        return self.name(category, key).removesuffix("-TALLY") + "-REW"

    def rewound(self, category: MockCategory, key: str) -> bool:
        return (category, key) in self._rewound

    def rewound_keys(self) -> list[tuple[MockCategory, str]]:
        return [key for key in self._names if key in self._rewound]

    def row_cursor(self, category: MockCategory, key: str) -> str:
        """The expression a ROWS block numbers its rows by."""
        tally = self.name(category, key)
        if (category, key) in self._rewound:
            return f"{tally} - {self.rewind_name(category, key)}"
        return tally

    def known(self, category: MockCategory, key: str) -> bool:
        return (category, key) in self._names

    def items(self) -> list[tuple[tuple[MockCategory, str], str]]:
        return list(self._names.items())

    def site_tally(self, line: int) -> str:
        """The counter of the calls the site at `line` answered in the
        running case (`UT-SITE-TALLY` in a mock body). Its twin
        `site_case` holds the case it counts for, so the site resets it
        itself when another case reaches it."""
        name = f"UT-SITE-{line}-TALLY"
        self._site_tallies[line] = name
        return name

    @staticmethod
    def site_case(line: int) -> str:
        return f"UT-SITE-{line}-CASE"

    def site_tallies(self) -> list[tuple[int, str]]:
        return sorted(self._site_tallies.items())

    def site_seen(self, line: int) -> str:
        """The field holding the case a boundary-coverage SITE marker last
        printed for, so the site at `line` prints it once per case
        (`run --boundary-coverage`, `site_marker_lines`)."""
        name = f"UT-SITE-{line}-SEEN"
        self._site_seen[line] = name
        return name

    def site_seen_fields(self) -> list[str]:
        return [self._site_seen[line] for line in sorted(self._site_seen)]

    def for_subprogram(self) -> TallyRegistry:
        """A view for splicing a `USE REAL CALL` subprogram: shares the
        suite's key/order/rewind names, but tracks its own per-site tallies
        and seen flags so the subprogram declares them locally without
        colliding with the entry program's line numbers."""
        sub = TallyRegistry.__new__(TallyRegistry)
        sub._names = self._names
        sub._ordered = self._ordered
        sub._rewound = self._rewound
        sub._site_tallies = {}
        sub._site_seen = {}
        return sub


def truth_set(value: str, target: str) -> str | None:
    """`SET <target> TO TRUE|FALSE` for a `.cut` MOVE / ROWS / TERMINAL
    assignment whose value is TRUE or FALSE, None for any other value.
    TRUE and FALSE are not values COBOL can MOVE: the form can only mean a
    level-88 condition-name, which only SET can change -- the same reading
    EXPECT <88> TO BE TRUE gets (issue #251). Lint refuses the form on a
    target that is not an 88 (dsl.cut_names)."""
    word = value.strip().upper()
    if word not in ("TRUE", "FALSE"):
        return None
    return f"SET {target.strip()} TO {word}"


def assign(value: str, target: str) -> str:
    """The one statement a `.cut` `value -> target` assignment splices as:
    a SET for TRUE/FALSE (see truth_set), a MOVE otherwise."""
    return truth_set(value, target) or f"MOVE {value} TO {target}"
