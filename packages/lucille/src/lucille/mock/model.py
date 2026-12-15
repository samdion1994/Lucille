"""Model classes for the .cut DSL (v2: TESTSUITE/TESTCASE/MOCK <category>/
MOVE/PERFORM/EXPECT/VERIFY across CALL, file-op, EXEC, and ACCEPT
boundaries)."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import Enum


class MockCategory(Enum):
    """Every mockable category. Most are external *boundaries*; PARAGRAPH
    and SECTION are internal *flow targets* -- they mock a whole
    paragraph's/section's body so a test can isolate its entry point from
    collaborator paragraphs (and from any boundary statements inside them).
    `MOCK MQ` is parsed as CALL (MQ is invoked through static CALL
    statements), so MQ is not a category here. DYNCALL is never written in
    .cut files either: `MOCK CALL <bare-word>` parses to it (a dynamic CALL
    keyed by the identifier it calls through), while `MOCK CALL "<literal>"`
    stays CALL. Distinct categories keep the two from colliding in every
    (category, key)-keyed structure (tally registry, declared-VERIFY set)
    and make cross-matching impossible: a quoted directive can never match
    a dynamic site or vice versa."""

    CALL = "CALL"
    DYNCALL = "DYNCALL"
    OPEN = "OPEN"
    CLOSE = "CLOSE"
    READ = "READ"
    WRITE = "WRITE"
    REWRITE = "REWRITE"
    DELETE = "DELETE"
    START = "START"
    UNLOCK = "UNLOCK"
    SORT = "SORT"
    MERGE = "MERGE"
    RELEASE = "RELEASE"
    RETURN = "RETURN"
    SQL = "SQL"
    CICS = "CICS"
    DLI = "DLI"
    ACCEPT = "ACCEPT"
    INITIATE = "INITIATE"
    GENERATE = "GENERATE"
    TERMINATE = "TERMINATE"
    PARAGRAPH = "PARAGRAPH"
    SECTION = "SECTION"
    BRANCH = "BRANCH"
    """Never mocked: only `VERIFY BRANCH "<PARA>@<line>[:<col>]/<arm>" WAS
    TAKEN ...` names it, a probe counting entries into one IF / EVALUATE
    arm (analysis.flow_probes)."""

    @property
    def keyword(self) -> str:
        """The .cut-level keyword: what a user actually writes after MOCK/
        VERIFY. DYNCALL is spelled CALL (the bare-key form); everything
        else is its own name."""
        return "CALL" if self is MockCategory.DYNCALL else self.value


# File-op categories key on a bare COBOL word (file or record name);
# CALL/SQL/CICS/DLI key on a quoted literal. SORT/MERGE join this set too:
# a plain-file-form SORT/MERGE (USING ... GIVING ..., no INPUT/OUTPUT
# PROCEDURE) keys on its own SD file name, the same bare-word shape as
# READ/DELETE/START/UNLOCK -- see mock_surface.py's classification.
# RELEASE/RETURN -- the record-supply verbs used inside a SORT/MERGE's
# INPUT/OUTPUT PROCEDURE -- join it too: RELEASE keys on the record name
# (WRITE-shaped), RETURN keys on the SD file name (READ-shaped, including
# an AT END clause -- see FILE_OP_CATEGORIES' ROWS/TERMINAL note below).
FILE_OP_CATEGORIES = frozenset(
    {
        MockCategory.OPEN,
        MockCategory.CLOSE,
        MockCategory.READ,
        MockCategory.WRITE,
        MockCategory.REWRITE,
        MockCategory.DELETE,
        MockCategory.START,
        MockCategory.UNLOCK,
        MockCategory.SORT,
        MockCategory.MERGE,
        MockCategory.RELEASE,
        MockCategory.RETURN,
    }
)

EXEC_CATEGORIES = frozenset({MockCategory.SQL, MockCategory.CICS, MockCategory.DLI})

# Report Writer verbs (2026-09-02). INITIATE/GENERATE/TERMINATE write
# through a report file's FD via the RD in the REPORT SECTION -- an output
# dependency exactly like WRITE, keyed on the report name (INITIATE/
# TERMINATE) or the report/group name (GENERATE) the statement names, as
# a bare COBOL word. Splicing the statement out is the whole mock: the
# RD/FD stay declared (GnuCOBOL compiles them), the file is never touched.
# An INITIATE/TERMINATE naming several reports is one site with several
# keys, like a multi-file OPEN/CLOSE. Deliberately NOT in
# FILE_OP_CATEGORIES/FILE_STATUS_CATEGORIES: no ROWS/TERMINAL/FILE-STATUS
# sugar applies (there is no status field on an RD), so a MOCK body is
# free-form COBOL only.
REPORT_WRITER_CATEGORIES = frozenset(
    {MockCategory.INITIATE, MockCategory.GENERATE, MockCategory.TERMINATE}
)

#: Organizations a real file may have (GnuCOBOL's indexed and relative
#: files are not VSAM images, so those stay mocked). The splicer and the
#: dependency list both read it, so it sits below both.
REAL_ORGANIZATIONS = frozenset(
    {"SEQUENTIAL", "LINE SEQUENTIAL", "LINE-SEQUENTIAL", "RECORD SEQUENTIAL"}
)

# Flow-target categories mock a PROCEDURE DIVISION paragraph/section (a
# bare COBOL name), not a boundary statement -- they never appear as
# BoundarySite categories; the splicer handles them via header dispatch
# (see splicer/flow_mocks in design/mock/2026-07-20-paragraph-section-mocks-design.md).
FLOW_CATEGORIES = frozenset({MockCategory.PARAGRAPH, MockCategory.SECTION})
#: Categories a VERIFY can count without a MOCK (analysis.flow_probes): an
#: unmocked PARAGRAPH / SECTION counts the real one's entries, a BRANCH an
#: IF / EVALUATE arm's.
PROBE_CATEGORIES = FLOW_CATEGORIES | {MockCategory.BRANCH}

# FILE-STATUS IS sugar and the implicit default-success MOVE apply only
# to these eight file-op categories. WRITE/REWRITE key on the *record*
# name, not the file name: `mock_surface.analyze_file_status_fields`
# maps every FD record name to its file's status field too, so a mocked
# WRITE/REWRITE sets "00" like the real statement does (issue #221 --
# without it the status kept its reset value or the previous mock's
# code, and the program's own success check took its error branch).
# SORT/MERGE are excluded: a SORT/MERGE's SD has no FILE STATUS clause
# of its own (the status, if any, belongs to the USING/GIVING FDs), so
# there is no single field to default/override.
# RELEASE/RETURN are excluded too, for the same reason -- a MOCK RETURN
# ... ROWS block's rows-exhausted branch therefore always needs its own
# TERMINAL group (there is no implicit-default fallback to lean on); see
# refusal.py's UNRESOLVED_FILE_STATUS_TARGET check and injector.py's ROWS
# dispatch, both widened from READ-only to (READ, RETURN).
#: The READ forms a `MOCK READ <file> <form>` / `VERIFY READ <file> <form>`
#: can name, so the READ NEXT, READ PREVIOUS and keyed READs of one VSAM
#: file each get their own mock, rows and tally: `NEXT` (READ NEXT, and a
#: READ of a file read sequentially), `PREVIOUS`, `KEY` (a random READ by
#: the record key or any alternate key) and `KEY <data-name>` (a READ
#: whose `KEY IS` names that alternate key). A bare `MOCK READ <file>`
#: answers every form no qualified MOCK of the case answers.
READ_ACCESS_WORDS = ("NEXT", "PREVIOUS", "KEY")
#: The OPEN modes a `MOCK OPEN <file> <mode>` / `VERIFY OPEN <file> <mode>`
#: can name, so the OPEN EXTEND that finds a file missing (35) and the OPEN
#: OUTPUT that then creates it get their own mock. A bare `MOCK OPEN
#: <file>` answers every mode no qualified MOCK of the case answers.
OPEN_MODE_WORDS = ("INPUT", "OUTPUT", "I-O", "EXTEND")


def read_access_matches(access: str, form: str | None) -> bool:
    """Whether a READ access qualifier answers a READ site of `form`:
    `KEY` answers every keyed READ, `KEY <name>` only the READs by that
    alternate key, `NEXT` / `PREVIOUS` their own form."""
    if form is None:
        return False
    if access == "KEY":
        return form == "KEY" or form.startswith("KEY ")
    return access == form


def split_read_access(key: str) -> tuple[str, str | None]:
    """(file, access form or None) of a READ key: `"CUST-KSDS KEY CK-BR"`
    -> `("CUST-KSDS", "KEY CK-BR")`, or of an OPEN key: `"AUD EXTEND"` ->
    `("AUD", "EXTEND")`. Any other key comes back whole."""
    parts = key.split(None, 1)
    if len(parts) == 2 and parts[1].split()[0].upper() in (
        *READ_ACCESS_WORDS,
        *OPEN_MODE_WORDS,
    ):
        return parts[0], " ".join(parts[1].upper().split())
    return key, None


FILE_STATUS_CATEGORIES = frozenset(
    {
        MockCategory.OPEN,
        MockCategory.CLOSE,
        MockCategory.READ,
        MockCategory.DELETE,
        MockCategory.START,
        MockCategory.UNLOCK,
        MockCategory.WRITE,
        MockCategory.REWRITE,
    }
)

# CAPTURE ARG <n> INTO <target> is valid only inside a mock body whose
# category can carry a COBOL USING clause -- CALL/DYNCALL. MQ is sugar
# for CALL at parse time (see MockCategory docstring), so it never
# appears here as its own category.
CAPTURE_CATEGORIES = frozenset({MockCategory.CALL, MockCategory.DYNCALL})

# Per-invocation sequencing (`MOCK CALL "X" ROWS ( ... ) TERMINAL ( ... )`,
# 2026-10-05): row N answers the Nth call of the mocked key within one
# test case, counted by the key's own tally across every site it matches.
# These categories have no implicit end-of-data value (no SQLCODE, no FILE
# STATUS), so their TERMINAL group is mandatory -- without it the last
# row's response would repeat forever and a retrieve-and-loop program
# would spin until `run --timeout`. MQ is CALL at parse time. CICS
# (2026-10-13, #169) is the STARTBR/READNEXT browse loop's case: EXEC CICS
# reports its end through RESP, which only the TERMINAL group can set.
# ACCEPT (#263) is the SYSIN control-card loop's case: `PERFORM ... UNTIL
# WS-IN = "END"` around `ACCEPT WS-IN` needs card 1, card 2, then the
# sentinel, and the sentinel is what its TERMINAL group sets.
SEQUENCED_CALL_CATEGORIES = frozenset(
    {
        MockCategory.CALL,
        MockCategory.DYNCALL,
        MockCategory.DLI,
        MockCategory.CICS,
        MockCategory.ACCEPT,
    }
)

# Every category ROWS is valid on. SQL ends with SQLCODE 100 (no TERMINAL),
# READ/RETURN end with a status/TERMINAL group, the sequenced-call
# categories end with their mandatory TERMINAL group.
ROWS_CATEGORIES = frozenset(
    {MockCategory.SQL, MockCategory.READ, MockCategory.RETURN}
    | SEQUENCED_CALL_CATEGORIES
)

# Categories whose ROWS block takes a TERMINAL ( ... ) group.
TERMINAL_CATEGORIES = frozenset(
    {MockCategory.READ, MockCategory.RETURN} | SEQUENCED_CALL_CATEGORIES
)


@dataclass
class CsvRows:
    """A `FROM CSV "<path>"` line inside a `MOCK ... ROWS` block: the rows
    of a CSV file (header row = field names), spliced into the block's
    rows at `position`. The parser has no program to type the cells
    against, so `engine.csv_rows.resolve_csv_rows` reads the file and fills
    `MockDirective.rows` during the static checks."""

    path: str
    """As written, relative to the `.cut` file's folder."""
    line: int = 0
    position: int = 0
    """How many inline rows came before this line: the CSV's rows go there."""
    base: str = ""
    """The folder `path` is relative to when it is not the suite's `.cut`
    folder: a profile `.cut`'s own folder (`engine.profiles`)."""
    positional: bool = False
    """`FROM CSV "<path>" BY POSITION` (MOCK READ only): no header row; the
    columns are the file record's elementary fields in declaration order,
    the way a dump of the file lays them out."""


@dataclass
class MockDirective:
    category: MockCategory
    key: str
    body_lines: list[str] = field(default_factory=list)
    rows: list[list[tuple[str, str]]] | None = None
    """Structured rows for a `MOCK <cat> <key> ROWS (...) (...) END-MOCK`
    directive (SQL, READ, RETURN, and the SEQUENCED_CALL_CATEGORIES
    CALL/DYNCALL/DLI/CICS). `None` for an ordinary mock (its body lives in
    `body_lines` instead); populated only for ROWS_CATEGORIES, mutually
    exclusive with `body_lines`."""
    file_status: str | None = None
    """Resolved two-character status code from `FILE-STATUS IS
    <mnemonic-or-code>` inside this mock's body -- only ever set for
    FILE_STATUS_CATEGORIES. `None` when the body didn't use the sugar
    (the file may still get an implicit default-success MOVE at splice
    time if it declares a FILE STATUS field -- see
    injector.build_site_dispatch)."""
    cics_condition: str | None = None
    """`CONDITION IS <name>` inside a MOCK CICS body (issue #268): the
    mocked command raises that condition, and the dispatch jumps to the
    EXEC CICS HANDLE CONDITION label in force (analysis.cics_handle)."""
    terminal_row: list[tuple[str, str]] | None = None
    """Field assignments for the WHEN OTHER (rows-exhausted) branch of a
    READ/RETURN/CALL/DYNCALL/DLI/CICS `... ROWS` block, from its
    `TERMINAL ( F = v, ... )` line (optional for READ, mandatory for the
    SEQUENCED_CALL_CATEGORIES, refused-without for RETURN). Always `None`
    for SQL rows (SQLCODE 100 is fixed) and for non-ROWS mocks."""
    captures: list[tuple[int, str]] = field(default_factory=list)
    """CAPTURE ARG <n> INTO <target> lines from this mock's body: (n, target)
    pairs, n a 1-based USING-parameter position, in declaration order.
    Only ever populated for CAPTURE_CATEGORIES (CALL/DYNCALL) directives;
    empty for every other category. Resolved against the real call site's
    CallStatement.using_parameters at splice time -- see
    injector.build_site_dispatch."""
    capture_lines: list[int] = field(default_factory=list)
    """1-based .cut line of each `captures` entry, same index alignment
    (empty when built outside the parser)."""
    row_lines: list[int] = field(default_factory=list)
    """1-based .cut line of each `rows` entry, same index alignment
    (empty when built outside the parser)."""
    body_line_numbers: list[int] = field(default_factory=list)
    """1-based .cut line of each `body_lines` entry, same index alignment
    (empty when built outside the parser) -- issue #243."""
    terminal_line: int = 0
    """1-based .cut line of the `TERMINAL` group (0 when absent or built
    outside the parser)."""
    csv_rows: list[CsvRows] = field(default_factory=list)
    """`FROM CSV "<path>"` lines of a ROWS block not yet read into `rows`
    (`engine.csv_rows`); empty once the static checks resolved them."""
    real_source: str | None = None
    """`USE REAL CALL "X" FROM "<path>"` (load-module integration tests,
    design/mock/2026-11-01-real-call-integration-design.md): the path, as written
    (relative to the `.cut` file), of the source of program X. The CALL is
    not mocked: it runs the real program, compiled and linked into the
    same test binary, whose own boundaries the suite's mocks answer. Only
    ever set for a CALL directive, which then has no body, rows or
    captures; the tally still counts each call, so VERIFY works."""
    real_line: int = 0
    """1-based .cut line of the `USE REAL CALL` statement (0 otherwise)."""
    real_file: str | None = None
    """Set on the directives `engine.checks.expand_real_files` builds for a
    `USE REAL FILE <file>`: one per file-op site of that file, answering it
    by running the statement as written."""
    real_sql: bool = False
    """Set on the directives `engine.checks.expand_real_sql` builds for a
    `USE REAL SQL` case: each translatable EXEC SQL site is dispatched
    through the Phase 2 runtime broker to the SQLite DB2 engine."""
    real_cics: bool = False
    """Set on the directives `engine.real_cics.expand_real_cics` builds for
    a case that runs against a CICS session (`lu mock screens`): the EXEC
    CICS site is sent through the runtime broker to the session, which
    answers it."""

    @property
    def is_real(self) -> bool:
        """Whether this directive runs the real program (`USE REAL CALL`)."""
        return self.real_source is not None

    @property
    def program_name(self) -> str:
        """v1 compat: the CALL key. Only meaningful for CALL directives."""
        return self.key

    @property
    def file_key(self) -> str:
        """The file (or record) this directive names, without a READ access
        qualifier: `CUST-KSDS` for `MOCK READ CUST-KSDS NEXT`. What a FILE
        STATUS field and a site's keys are looked up by."""
        return split_read_access(self.key)[0]

    def describe(self) -> str:
        """Human-readable form used in refusal messages and codegen traps,
        mirroring the .cut syntax: `CALL "X"`, `CALL WS-PGM` (dynamic),
        `READ INFILE`, `SQL "SELECT"`."""
        if self.real_source is not None:
            return f'REAL CALL "{self.key}"'
        if self.real_file is not None:
            return f"REAL FILE {self.real_file} ({self.category.keyword})"
        if self.real_sql:
            return f'REAL SQL "{self.key}"'
        if self.real_cics:
            return f'REAL CICS "{self.key}"'
        if (
            self.category in FILE_OP_CATEGORIES
            or self.category in FLOW_CATEGORIES
            or self.category in REPORT_WRITER_CATEGORIES
            or self.category
            in (
                MockCategory.ACCEPT,
                MockCategory.DYNCALL,
            )
        ):
            return f"{self.category.keyword} {self.key}"
        return f'{self.category.keyword} "{self.key}"'


#: Canonical EXPECT comparison operators mapped to their negated COBOL
#: relational condition (the IF condition that guards the failure branch in
#: `splicer.driver`). ">=" and "<=" use plain "<" and ">" to keep generated
#: conditions in the simplest COBOL-85 relational form.
EXPECT_FAIL_CONDITIONS: dict[str, str] = {
    "=": "NOT =",
    "NOT =": "=",
    ">": "NOT >",
    "NOT >": ">",
    "<": "NOT <",
    "NOT <": "<",
    ">=": "<",
    "NOT >=": ">=",
    "<=": ">",
    "NOT <=": "<=",
}

#: Every comparison operator an EXPECT directive can carry, in the
#: canonical COBOL-relation spelling the parser normalizes the English
#: phrase down to ("TO BE GREATER THAN OR EQUAL TO" -> ">=", "NOT TO BE"
#: -> "NOT ="). Derived directly from `EXPECT_FAIL_CONDITIONS`.
EXPECT_OPERATORS = frozenset(EXPECT_FAIL_CONDITIONS)

_VERIFY_TIMES_RE = re.compile(r"^(\d+)\s+TIMES$")


def parse_verify_expectation(text: str) -> tuple[str, int] | None:
    """Parse a count VERIFY expectation into `(fail_operator, threshold)`,
    or None if unrecognized.

    Accepts `"ONCE"`, `"NEVER"`, `"AT LEAST ONCE"`, and `"<n> TIMES"`
    (case-insensitive, surrounding whitespace ignored).
    """
    normalized = text.strip().upper()
    if normalized == "ONCE":
        return ("NOT =", 1)
    if normalized == "NEVER":
        return ("NOT =", 0)
    if normalized == "AT LEAST ONCE":
        return ("<", 1)
    match = _VERIFY_TIMES_RE.match(normalized)
    if match is not None:
        return ("NOT =", int(match.group(1)))
    return None


def verify_fail_condition(counter: str, expected: str) -> str:
    """COBOL IF condition that fires when `counter` violates `expected`."""
    parsed = parse_verify_expectation(expected)
    if parsed is None:
        raise ValueError(f"Unrecognized VERIFY expectation: {expected!r}")
    fail_op, count = parsed
    return f"{counter} {fail_op} {count}"


@dataclass
class ExpectDirective:
    data_name: str
    expected_value: str
    line: int = 0
    """1-based .cut line of the EXPECT statement (0 when built outside the
    parser, e.g. hand-assembled in tests)."""
    operator: str = "="
    """The asserted relation between `data_name` and `expected_value`, as a
    canonical COBOL relation operator -- one of EXPECT_OPERATORS. `"="` is
    the plain `EXPECT ... TO BE ...` form (and the default, so every
    hand-built directive and pre-operator caller keeps its old meaning);
    the parser sets the others from `NOT TO BE` / `TO BE GREATER THAN` /
    `TO BE LESS THAN [OR EQUAL TO]` phrases."""


#: The ordering words a `VERIFY <a> WAS CALLED BEFORE|AFTER <b>` can
#: carry. BEFORE compares first calls (the first <a> came before the first
#: <b>: "OPEN before the first READ"); AFTER compares last calls (the last
#: <a> came after the last <b>: "CLOSE after the last WRITE", "COMMIT after
#: the last UPDATE"). Both fail when either side was never called.
VERIFY_ORDER_WORDS = ("BEFORE", "AFTER")


@dataclass
class VerifyDirective:
    category: MockCategory
    key: str
    expectation: str  # "ONCE", "AT LEAST ONCE", "NEVER", "<n> TIMES",
    # or an ordering phrase "BEFORE|AFTER <category> <key>" (see `order`)
    line: int = 0
    """1-based .cut line of the VERIFY statement (0 when built outside the
    parser)."""
    order: str | None = None
    """`BEFORE` or `AFTER` (VERIFY_ORDER_WORDS) for an ordering VERIFY
    (`VERIFY OPEN INV-FILE WAS CALLED BEFORE READ INV-FILE`), None for a
    count VERIFY. The other side is `other_category`/`other_key`."""
    other_category: MockCategory | None = None
    other_key: str | None = None

    @property
    def is_order(self) -> bool:
        return self.order is not None

    def keys(self) -> list[tuple[MockCategory, str]]:
        """Every (category, key) this VERIFY reads a counter of: its own,
        plus the other side of an ordering VERIFY."""
        own = [(self.category, self.key)]
        if self.other_category is not None and self.other_key is not None:
            own.append((self.other_category, self.other_key))
        return own

    @property
    def program_name(self) -> str:
        """v1 compat: the CALL key. Only meaningful for CALL verifications."""
        return self.key


@dataclass
class DataProvider:
    """A named, columnar test-data table declared with `PROVIDER <name>` /
    `HEADER <col>, ...` / `ROW <value>, ...`. Resolved and consumed
    entirely within parser.py's `_expand_providers` -- never stored on
    MockTestSuite/MockTestCase, so every downstream consumer (analysis,
    splicer, runtime, report, cli) sees only ordinary, already-expanded
    MockTestCase objects and never learns PROVIDER exists."""

    name: str
    line: int = 0
    """1-based .cut line of the PROVIDER header."""
    header: list[str] = field(default_factory=list)
    rows: list[list[str]] = field(default_factory=list)
    row_lines: list[int] = field(default_factory=list)
    """1-based .cut line of each row in `rows`, same index alignment."""


@dataclass
class RealFile:
    """`USE REAL FILE <file> [FROM "<path>"]` (integration tests level 2,
    design/mock/2026-11-06-real-files-and-job-runs-design.md): every OPEN, READ,
    WRITE, REWRITE and CLOSE of the file runs as written, against a file in
    the run's sandbox. `source`, relative to the `.cut` file, is copied in
    before each case; without it the file starts absent."""

    file: str
    source: str | None = None
    line: int = 0
    anchor: str | None = None
    """The folder `source` must stay inside: a profile's own folder for a
    profile's USE REAL FILE (None: the suite's `.cut` folder)."""


@dataclass
class RealSql:
    """`USE REAL SQL [FROM "<ddl>"] [SEED "<seed>"]`: execute reachable
    translatable EXEC SQL statements against an isolated SQLite DB2 engine
    via the runtime broker, while letting targeted `MOCK SQL` directives
    override individual statements."""

    ddl: str | None = None
    seed: str | None = None
    line: int = 0
    anchor: str | None = None
    """The folder `ddl` / `seed` must stay inside: a profile's own folder
    for a profile's USE REAL SQL (None: the suite's root)."""


@dataclass
class FileCheck:
    """`EXPECT FILE <file> MATCHES "<path>"` (`kind` "EXPECT": the file as
    the case left it must equal the golden file) or `SAVE FILE <file> TO
    "<path>"` (`kind` "SAVE": copy it out, used by `lu mock job`). Paths
    are relative to the `.cut` file; both are checked after the run."""

    file: str
    path: str
    kind: str
    line: int = 0


@dataclass
class MockTestCase:
    name: str
    mocks: list[MockDirective] = field(default_factory=list)
    real_files: list[RealFile] = field(default_factory=list)
    real_sql: RealSql | None = None
    real_cics: bool = False
    """The case runs as one CICS task against a session (`lu mock
    screens`): every EXEC CICS command no MOCK answers goes to it."""
    real_ims: bool = False
    """With `real_cics`, the task is an IMS one: its CALL 'CBLTDLI' /
    'CEETDLI' / 'CEE3ABD' / 'ILBOABN0' go to the session too."""
    file_checks: list[FileCheck] = field(default_factory=list)
    setup_moves: list[tuple[str, str]] = field(default_factory=list)  # (value, target)
    setup_move_lines: list[int] = field(default_factory=list)
    """1-based .cut line of each `setup_moves` entry, same index alignment
    (empty when built outside the parser)."""
    perform_target: str = ""
    perform_thru: str | None = None  # PERFORM <target> THRU <perform_thru>
    expectations: list[ExpectDirective] = field(default_factory=list)
    verifications: list[VerifyDirective] = field(default_factory=list)
    line: int = 0
    """1-based .cut line of the TESTCASE header (0 when built outside the
    parser)."""
    tags: list[str] = field(default_factory=list)
    """Tags from `TESTCASE "..." TAGS "a" "b"`, in declaration order.
    Selection (`run --tag`) and reporting only -- no runtime semantics."""
    steps: list[HookStep] = field(default_factory=list)
    """Earlier calls of a multi-call case, in order: every `MOVE`/`PERFORM`
    written above the case's last PERFORM (`PERFORM A`, `MOVE 2 TO X`,
    `PERFORM A`). They run, with the case's mocks, after BEFORE-EACH and
    before `setup_moves`; `perform_target` is the last PERFORM. VERIFY
    counts the calls of every PERFORM of the case."""
    template_name: str | None = None
    """The provider-bound TESTCASE this case was expanded from (one per
    PROVIDER row), by its own name; None for an ordinary case. Lets the
    report attribute the template's EXPECT/VERIFY labels, which the raw
    `.cut` text records under the template's name, to each row (#328)."""

    @property
    def assertion_count(self) -> int:
        """EXPECT + VERIFY directives. Zero means the case passes whenever
        its PERFORM runs without crashing -- lint warns (NO_ASSERTION) and
        the run reports flag it as risky."""
        return (
            len(self.expectations)
            + len(self.verifications)
            + sum(1 for check in self.file_checks if check.kind == "EXPECT")
        )


@dataclass
class HookStep:
    """One statement of a BEFORE-ALL/BEFORE-EACH/AFTER-EACH/AFTER-ALL hook,
    in declaration order: `MOVE <value> TO <target>` or `PERFORM <target>
    [THRU <thru>]`. See design/mock/2026-10-10-suite-hooks-design.md."""

    kind: str  # "MOVE" or "PERFORM"
    target: str
    value: str = ""  # MOVE only
    thru: str | None = None  # PERFORM only
    line: int = 0
    """1-based .cut line (0 when built outside the parser)."""


HOOK_NAMES = ("BEFORE-ALL", "BEFORE-EACH", "AFTER-EACH", "AFTER-ALL")

# UT-CURRENT-CASE while BEFORE-ALL/AFTER-ALL steps run: never a real case id
# (those are zero-padded digits), so the mock dispatch can give the suite
# phase its own WHEN branch holding BEFORE-ALL's mocks.
SUITE_PHASE_ID = "SUITE"


@dataclass
class HookCheck:
    """One hook PERFORM step as the static checks see it: a synthetic
    MockTestCase whose perform target is the step's and whose mocks are
    the ones in force while the step runs -- the test case's own (EACH
    hooks, one HookCheck per test case) or BEFORE-ALL's (ALL hooks)."""

    hook: str  # one of HOOK_NAMES, or "TESTCASE" for a case's earlier PERFORM
    step: HookStep
    case: MockTestCase
    for_case: MockTestCase | None  # the real test case (EACH hooks), else None


@dataclass
class MockTestSuite:
    name: str
    test_cases: list[MockTestCase] = field(default_factory=list)
    line: int = 0
    """1-based .cut line of the TESTSUITE header (0 when built outside the
    parser)."""
    program_path: str | None = None
    """The optional `PROGRAM "<path>"` line: the program under test, as
    written (relative paths resolve against the .cut file's folder; see
    project/discovery.py). None when the suite names no program and pairing
    falls back to file-name conventions."""
    program_line: int = 0
    """1-based .cut line of the PROGRAM line (0 when absent)."""
    before_all_steps: list[HookStep] = field(default_factory=list)
    """Run once, before the first test case; every test case then starts
    from the WORKING-STORAGE state they leave behind (splicer.snapshot)."""
    before_each_steps: list[HookStep] = field(default_factory=list)
    """Run at the start of every test case, before its own MOVEs."""
    after_each_steps: list[HookStep] = field(default_factory=list)
    """Run at the end of every test case, after its EXPECTs/VERIFYs."""
    after_all_steps: list[HookStep] = field(default_factory=list)
    """Run once, after the last test case."""
    before_each_mocks: list[MockDirective] = field(default_factory=list)
    """BEFORE-EACH's MOCK blocks, already desugared into every test case;
    kept so the static checks can tell a shared mock from a case's own."""
    before_all_mocks: list[MockDirective] = field(default_factory=list)
    """BEFORE-ALL's MOCK blocks. Besides being desugared into every test
    case (parser._apply_before_blocks), they are the mocks in force while
    the BEFORE-ALL and AFTER-ALL steps run (dispatch id SUITE_PHASE_ID)."""
    overridden_defaults: set[int] = field(
        default_factory=set, compare=False, repr=False
    )
    """id() of each BEFORE-EACH / BEFORE-ALL MOCK a case's USE REAL FILE
    took off it (`expand_real_files`): a default validly overridden, which
    the unmatched-mock check does not refuse for that reason."""
    profiles: list[str] = field(default_factory=list)
    """Explicit opt-in profile names declared via `USE PROFILE "<name>"`."""
    profile_lines: list[int] = field(default_factory=list)
    """1-based .cut line of each `USE PROFILE` line, same index alignment."""

    @property
    def has_suite_phase(self) -> bool:
        """True when BEFORE-ALL or AFTER-ALL has steps to run outside any
        test case."""
        return bool(self.before_all_steps or self.after_all_steps)

    def hook_checks(self) -> list[HookCheck]:
        """Every hook PERFORM step as a synthetic test case, for the static
        gates (reachability, unmocked boundaries, terminators, flow mocks)
        -- a hook PERFORM reaches program code exactly like a TESTCASE's
        own PERFORM does, so it is refused exactly like one."""
        checks: list[HookCheck] = []

        def performs(steps: list[HookStep]) -> list[HookStep]:
            return [s for s in steps if s.kind == "PERFORM"]

        for hook, steps in (
            ("BEFORE-ALL", self.before_all_steps),
            ("AFTER-ALL", self.after_all_steps),
        ):
            for step in performs(steps):
                synthetic = MockTestCase(
                    name=f"{hook} PERFORM {step.target}",
                    mocks=list(self.before_all_mocks),
                    perform_target=step.target,
                    perform_thru=step.thru,
                    line=step.line,
                )
                checks.append(HookCheck(hook, step, synthetic, None))
        for hook, steps in (
            ("BEFORE-EACH", self.before_each_steps),
            ("AFTER-EACH", self.after_each_steps),
        ):
            for step in performs(steps):
                for case in self.test_cases:
                    synthetic = MockTestCase(
                        name=f"{hook} PERFORM {step.target} (for {case.name!r})",
                        mocks=case.mocks,
                        perform_target=step.target,
                        perform_thru=step.thru,
                        line=step.line,
                    )
                    checks.append(HookCheck(hook, step, synthetic, case))
        for case in self.test_cases:
            for step in performs(case.steps):
                synthetic = MockTestCase(
                    name=f"TESTCASE {case.name!r} PERFORM {step.target}",
                    mocks=case.mocks,
                    perform_target=step.target,
                    perform_thru=step.thru,
                    line=step.line,
                )
                checks.append(HookCheck("TESTCASE", step, synthetic, case))
        return checks

    def analysis_cases(self) -> list[MockTestCase]:
        """Every entry point the program is entered through: the test
        cases plus each hook PERFORM step (see hook_checks). Static
        analyses that ask "what could execute?" iterate this, not
        test_cases."""
        return self.test_cases + [c.case for c in self.hook_checks()]

    def all_mock_keys(self) -> list[tuple[MockCategory, str]]:
        """Every distinct (category, key) mocked anywhere in the suite, in
        first-appearance order — the unit the tally registry, driver
        bookkeeping, and splice loop all iterate over."""
        seen: list[tuple[MockCategory, str]] = []
        for case in self.test_cases:
            for mock in case.mocks:
                pair = (mock.category, mock.key)
                if pair not in seen:
                    seen.append(pair)
        return seen
