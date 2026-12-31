"""Parses .cut files into MockTestSuite objects.

v2 grammar: MOCK takes a category — quoted-key categories
(CALL/MQ/SQL/CICS/DLI) vs bare-COBOL-word categories (the eight file-op
verbs and ACCEPT). `MOCK MQ "X"` is sugar for `MOCK CALL "X"`. CALL alone
takes both forms: `MOCK CALL "X"` mocks a static CALL with literal 'X',
while `MOCK CALL WS-PGM` (bare word) mocks a *dynamic* CALL through the
identifier WS-PGM (parsed as MockCategory.DYNCALL; MQ stays quoted-only —
the MQI is invoked through static CALLs by definition). `MOCK PARAGRAPH
<name>` / `MOCK SECTION <name>` (bare COBOL names) mock an internal flow
target: the named paragraph's/section's body is replaced by the mock body
whenever it is entered through its own header while this test case runs.
VERIFY mirrors the same key syntax; a bare `VERIFY "X"` stays CALL for v1
back-compat, and CALLED/PERFORMED are interchangeable. Lines starting with `*>` outside
MOCK bodies are comments; inside a body they pass through (they're valid
free-form COBOL).

BEFORE-ALL/BEFORE-EACH/AFTER-EACH/AFTER-ALL (see
design/mock/2026-07-20-before-blocks-and-file-status-design.md and
design/mock/2026-10-10-suite-hooks-design.md): at most one of each per
TESTSUITE, appearing after the TESTSUITE header and before the first
TESTCASE. Their MOVE/PERFORM lines become `HookStep`s on the suite, run
by the driver at JUnit's @BeforeAll/@BeforeEach/@AfterEach/@AfterAll
points. Their MOCK blocks (BEFORE-* only) are desugared, purely inside
this module: after the file is fully parsed, each TESTCASE's own mocks
list is extended with every BEFORE-EACH mock whose (category, key) it
didn't already declare, then every BEFORE-ALL mock neither it nor
BEFORE-EACH already declared -- so TESTCASE overrides BEFORE-EACH
overrides BEFORE-ALL, silently. The same directive objects are also kept
on the suite (`before_all_mocks`, which answer during the BEFORE-ALL/
AFTER-ALL steps, and `before_each_mocks`) so the static checks can tell
a shared default from a case's own mock.

FILE-STATUS IS <mnemonic-or-code> (see
design/mock/2026-07-20-before-blocks-and-file-status-design.md): usable once
inside a MOCK OPEN/CLOSE/READ/DELETE/START/UNLOCK body, resolved here to
a two-character status code and stored on MockDirective.file_status --
the WORKING-STORAGE field it targets isn't knowable until the target
.cbl's FILE-CONTROL has been analyzed, which happens later in the
pipeline (mock_surface.analyze_file_status_fields), not during .cut
parsing.

PROVIDER/HEADER/ROW (see
design/mock/2026-07-20-provider-parameterized-test-cases-design.md): a
`TESTCASE ... USING PROVIDER <name>` is expanded into one ordinary
MockTestCase per PROVIDER row (`_expand_providers`, applied after
BEFORE-ALL/BEFORE-EACH desugaring so each expanded row inherits the
template case's fully-resolved mocks) -- never stored on
MockTestSuite/MockTestCase, so every downstream consumer only ever sees
already-expanded MockTestCase objects and never learns PROVIDER exists.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from lucille.core.lines import split_source_lines
from lucille.mock._lines import strip_inline_comment
from lucille.mock.analysis.cics_resp import (
    expand_dfhresp_text,
    expand_dfhvalue_text,
)
from lucille.mock.model import (
    CAPTURE_CATEGORIES,
    FILE_STATUS_CATEGORIES,
    OPEN_MODE_WORDS,
    ROWS_CATEGORIES,
    SEQUENCED_CALL_CATEGORIES,
    TERMINAL_CATEGORIES,
    VERIFY_ORDER_WORDS,
    CsvRows,
    DataProvider,
    ExpectDirective,
    FileCheck,
    HookStep,
    MockCategory,
    MockDirective,
    MockTestCase,
    MockTestSuite,
    RealFile,
    RealSql,
    VerifyDirective,
    parse_verify_expectation,
)

_QUOTED_CATS = "CALL|MQ|SQL|CICS|DLI"
# CALL also appears here: the bare-key form is the dynamic-CALL mock.
# PARAGRAPH/SECTION mock an internal flow target (a PROCEDURE DIVISION
# paragraph or section) rather than an external boundary. SORT/MERGE key
# on their own SD file name (bare COBOL word), same shape as READ/DELETE/
# START/UNLOCK -- only the plain USING ... GIVING ... file form, and the
# pure INPUT PROCEDURE ... OUTPUT PROCEDURE ... form (via its own
# RELEASE/RETURN below), are mockable; a form mixing USING/GIVING with a
# procedure clause on the other side stays unsupported (see
# mock_surface.py). RELEASE keys on the record name (WRITE-shaped);
# RETURN keys on the SD file name (READ-shaped, including an AT END
# clause).
# INITIATE/GENERATE/TERMINATE (Report Writer, 2026-09-02) key on the
# report name (GENERATE: report or group name) -- a bare COBOL word, no
# ROWS/TERMINAL/FILE-STATUS sugar (see model.REPORT_WRITER_CATEGORIES).
_BARE_CATS = (
    "CALL|OPEN|CLOSE|READ|WRITE|REWRITE|DELETE|START|UNLOCK|ACCEPT"
    "|SORT|MERGE|RELEASE|RETURN|INITIATE|GENERATE|TERMINATE|PARAGRAPH|SECTION"
)

_ROWS_SUPPORTED = (
    "ROWS is only supported for MOCK SQL, MOCK READ, MOCK RETURN, "
    "MOCK CALL (static or dynamic), MOCK MQ, MOCK DLI, MOCK CICS, and MOCK ACCEPT"
)

_TESTSUITE_RE = re.compile(r'^TESTSUITE\s+"(?P<name>[^"]*)"$')
# `PROGRAM "<path>"`: names the program under test, so a suite can live
# anywhere and be called anything (project/discovery.py reads it). Only legal
# between TESTSUITE and the first TESTCASE/hook/PROVIDER.
PROGRAM_RE = re.compile(r'^PROGRAM\s+"(?P<path>[^"]*)"$')
_TAG_LIST = r'"[^"]*"(?:\s+"[^"]*")*'
# TAGS may come before or after USING PROVIDER (issue #329): written after
# it, the line used to match nothing and, under an open PROVIDER, was
# reported as a statement not allowed inside the PROVIDER. Both groups
# filled at once (TAGS given twice) is rejected by the parser.
_TESTCASE_RE = re.compile(
    rf'^TESTCASE\s+"(?P<name>[^"]*)"(?:\s+TAGS\s+(?P<tags>{_TAG_LIST}))?'
    r"(?:\s+USING\s+PROVIDER\s+(?P<provider>[A-Za-z0-9][A-Za-z0-9-]*))?"
    rf"(?:\s+TAGS\s+(?P<tags_after>{_TAG_LIST}))?$"
)
_TAG_RE = re.compile(r'"([^"]*)"')
_HOOK_RE = re.compile(r"^(?P<hook>BEFORE-ALL|BEFORE-EACH|AFTER-EACH|AFTER-ALL)$")
# END-BEFORE is deliberately lenient, same rationale as END-MOCK below: a
# missed terminator must not silently swallow the rest of the file.
_END_BEFORE_RE = re.compile(r"^END-BEFORE\.?$", re.IGNORECASE)
_END_AFTER_RE = re.compile(r"^END-AFTER\.?$", re.IGNORECASE)
# `USE REAL CALL "X" FROM "path"`: run the real program X instead of a mock
# (design/mock/2026-11-01-real-call-integration-design.md).
_USE_REAL_RE = re.compile(
    r"""^USE\s+REAL\s+CALL\s+(?P<q1>["'])(?P<key>[^"']*)(?P=q1)"""
    r"""\s+FROM\s+(?P<q2>["'])(?P<path>[^"']*)(?P=q2)$""",
    re.IGNORECASE,
)
# Level-2 integration tests (design/mock/2026-11-06-real-files-and-job-runs-design.md).
_FILE_NAME = r"(?P<file>[A-Za-z0-9][A-Za-z0-9-]*)"
_USE_REAL_FILE_RE = re.compile(
    rf"""^USE\s+REAL\s+FILE\s+{_FILE_NAME}(?:\s+FROM\s+(?P<q>["'])(?P<path>[^"']*)(?P=q))?$""",
    re.IGNORECASE,
)
_USE_REAL_SQL_RE = re.compile(
    r"""^USE\s+REAL\s+SQL"""
    r"""(?:\s+FROM\s+(?P<q1>["'])(?P<ddl>[^"']*)(?P=q1))?"""
    r"""(?:\s+SEED\s+(?P<q2>["'])(?P<seed>[^"']*)(?P=q2))?$""",
    re.IGNORECASE,
)
_USE_PROFILE_RE = re.compile(
    r"""^USE\s+PROFILE\s+(?P<q>["'])(?P<name>[^"']*)(?P=q)$""",
    re.IGNORECASE,
)
_FILE_CHECK_RE = re.compile(
    rf"""^(?P<verb>EXPECT|SAVE)\s+FILE\s+{_FILE_NAME}\s+(?P<how>MATCHES|TO)\s+"""
    r"""(?P<q>["'])(?P<path>[^"']*)(?P=q)$""",
    re.IGNORECASE,
)
_MOCK_QUOTED_RE = re.compile(
    rf'^MOCK\s+(?P<cat>{_QUOTED_CATS})\s+"(?P<key>[^"]*)"(?:\s+(?P<rows>ROWS))?$'
)
# A READ's access form after its file (`MOCK READ CUST-KSDS NEXT`,
# `... KEY`, `... KEY CK-BRANCH`; model.READ_ACCESS_WORDS).
_READ_ACCESS = (
    r"(?:\s+(?P<access>NEXT|PREVIOUS|INPUT|OUTPUT|I-O|EXTEND"
    r"|KEY(?:\s+(?!ROWS\b)[A-Za-z0-9][A-Za-z0-9-]*)?))?"
)
# A paragraph whose name two SECTIONs share is named by its section, the
# way COBOL qualifies it: `PERFORM X OF S`, `MOCK PARAGRAPH X IN S`
# (`flow_targets.qualify_shared_paragraphs`, issue #284).
_PROCEDURE_QUALIFIER = r"(?:\s+(?:OF|IN)\s+(?P<qual>[A-Za-z0-9][A-Za-z0-9-]*))?"
_MOCK_BARE_RE = re.compile(
    rf"^MOCK\s+(?P<cat>{_BARE_CATS})\s+(?P<key>[A-Za-z0-9][A-Za-z0-9-]*)"
    rf"{_PROCEDURE_QUALIFIER}{_READ_ACCESS}(?:\s+(?P<rows>ROWS))?$"
)
# END-MOCK is deliberately more forgiving than the other keywords: an
# optional trailing period (the natural COBOL habit) and any letter case
# are accepted, because a missed END-MOCK doesn't fail at this line -- it
# silently swallows the rest of the file into the mock body and surfaces
# later as a confusing refusal or compile error. Every other DSL keyword
# stays case-sensitive uppercase (see the "Case rules" section in
# .okf/dsl.md).
_END_MOCK_RE = re.compile(r"^END-MOCK\.?$", re.IGNORECASE)
# Catch-alls for a USE REAL / MOCK line none of the well-formed patterns took.
_USE_REAL_PREFIX_RE = re.compile(r"^USE REAL", re.IGNORECASE)
_MOCK_PREFIX_RE = re.compile(r"^MOCK")
# A data-name that may carry one non-nested `(...)` group -- a table
# subscript (`WS-TABLE(1, 1)`, `WS-TABLE(1 1)`) or reference modification
# (`FIELD(1:5)`) -- so a plain `\S+` would stop at the space after a
# comma/space-separated subscript. The name may be qualified, COBOL's own
# way (`CUST-ID OF OUT-REC`, `CUST-ID IN OUT-REC (1)`; the subscript follows
# the qualifiers): the only way to name a field declared under two records
# (issue #252). It is spliced verbatim. Nested parens
# (`TABLE(FUNCTION MOD(I 3))`) are out of scope: they fail closed
# (unrecognized statement) rather than being silently mis-parsed. The `\S+`
# fallback alternative preserves the pre-subscript behavior for
# non-identifier tokens -- notably a literal `{Placeholder}` name in a
# PROVIDER-templated TESTCASE, which is deliberately never substituted (see
# `_substitute`'s callers) and must still parse verbatim. Shared by MOVE's
# target and EXPECT's name -- both reference a data-item that may be a
# table element.
_COBOL_WORD = r"[A-Za-z0-9][A-Za-z0-9-]*"
_QUALIFIED_NAME = rf"{_COBOL_WORD}(?:\s+(?:OF|IN)\s+{_COBOL_WORD})*"
_SUBSCRIPTED_NAME = rf"{_QUALIFIED_NAME}(?:\s*\([^)]*\))?|\S+"
_MOVE_RE = re.compile(
    rf"^MOVE\s+(?P<value>.+?)\s+TO\s+(?P<target>{_SUBSCRIPTED_NAME})$"
)
_PERFORM_RE = re.compile(
    r"^PERFORM\s+(?P<target>\S+(?:\s+(?:OF|IN)\s+\S+)?)"
    r"(?:\s+(?:THRU|THROUGH)\s+(?P<thru>\S+(?:\s+(?:OF|IN)\s+\S+)?))?$"
)
_EXPECT_RE = re.compile(
    rf"^EXPECT\s+(?P<name>{_SUBSCRIPTED_NAME})\s+(?P<negated>NOT\s+)?TO\s+BE"
    rf"(?:\s+(?P<comparison>GREATER\s+THAN(?:\s+OR\s+EQUAL\s+TO)?"
    rf"|LESS\s+THAN(?:\s+OR\s+EQUAL\s+TO)?))?"
    rf"\s+(?P<value>.+)$"
)
# A value that starts with one of the comparison-phrase words means the
# phrase itself was malformed ("TO BE GREATER 5", "GREATER THAN OR EQUAL
# 5") and the regex above fell back to swallowing the leftover words into
# <value> -- which would splice into the generated IF verbatim and surface
# as a cobc compile error pointing at generated code. Fail closed at the
# .cut line instead. The trailing (?:\s|$) keeps a legitimate hyphenated
# identifier like OR-FLAG or GREATER-VALUE parsing as an ordinary value.
# NOT belongs here too: `TO BE NOT 5` (NOT after TO BE rather than before
# it) otherwise parsed as the value `NOT 5` and generated `IF X NOT = NOT 5`.
# A leading relational symbol too: `TO BE > 0 AND < 10` read as the value
# `> 0 AND < 10` under plain `TO BE` and generated `IF NOT (X = > 0 ...)`,
# which lint passed and cobc rejected. The phrase is `TO BE GREATER THAN
# 0 AND < 10`; symbols are only for the abbreviated tail.
_EXPECT_DANGLING_PHRASE_RE = re.compile(
    r"^(?:(?:GREATER|LESS|THAN|OR|EQUAL|NOT)(?:\s|$)|[<>=])"
)
_VERIFY_QUOTED_RE = re.compile(
    rf'^VERIFY\s+(?:(?P<cat>{_QUOTED_CATS})\s+)?"(?P<key>[^"]*)"'
    rf"\s+WAS\s+(?:CALLED|PERFORMED)\s+(?P<expectation>.+)$"
)
_VERIFY_BARE_RE = re.compile(
    rf"^VERIFY\s+(?P<cat>{_BARE_CATS})\s+(?P<key>[A-Za-z0-9][A-Za-z0-9-]*)"
    rf"{_PROCEDURE_QUALIFIER}{_READ_ACCESS}\s+WAS\s+(?:CALLED|PERFORMED)\s+(?P<expectation>.+)$"
)
# The other side of an ordering VERIFY (`... WAS CALLED BEFORE|AFTER <b>`),
# written the way a VERIFY names its own key: `[<cat>] "<literal>"` or
# `<cat> <bare-word> [<access>]`.
_ORDER_QUOTED_RE = re.compile(
    rf'^(?P<order>BEFORE|AFTER)\s+(?:(?P<cat>{_QUOTED_CATS})\s+)?"(?P<key>[^"]*)"$'
)
_ORDER_BARE_RE = re.compile(
    rf"^(?P<order>BEFORE|AFTER)\s+(?P<cat>{_BARE_CATS})\s+"
    rf"(?P<key>[A-Za-z0-9][A-Za-z0-9-]*){_PROCEDURE_QUALIFIER}{_READ_ACCESS}$"
)
# A ROWS block line naming a CSV file whose rows join the block's
# (header row = field names): `FROM CSV "data/customers.csv"`.
_CSV_ROWS_RE = re.compile(
    r'^FROM\s+CSV\s+"(?P<path>[^"]+)"(?P<positional>\s+BY\s+POSITION)?$'
)
# `VERIFY BRANCH "<PARA>@<line>[:<col>]/<arm>" WAS TAKEN <expectation>`: a
# branch probe (analysis.flow_probes). The arm is THEN, ELSE, WHEN <n> /
# WHEN_<n> or WHEN OTHER / WHEN_OTHER; lucille cobol's arm keys read as is.
_VERIFY_BRANCH_RE = re.compile(
    r'^VERIFY\s+BRANCH\s+"(?P<key>[^"]*)"\s+WAS\s+TAKEN\s+(?P<expectation>.+)$'
)
_BRANCH_KEY_RE = re.compile(
    r"^(?P<para>[A-Za-z0-9][A-Za-z0-9-]*)@(?P<line>\d+)(?::(?P<col>\d+))?"
    r"/(?P<arm>THEN|ELSE|WHEN[ _]OTHER|WHEN[ _]\d+)(?:#\d+)?$",
    re.IGNORECASE,
)
_ORDER_BRANCH_RE = re.compile(r'^(?P<order>BEFORE|AFTER)\s+BRANCH\s+"(?P<key>[^"]*)"$')
_COMMENT_RE = re.compile(r"^\*>")
_ROW_RE = re.compile(r"^\((?P<pairs>.+)\)$")
_COBOL_DATA_WORD = r"(?=[A-Za-z0-9-]*[A-Za-z])[A-Za-z0-9][A-Za-z0-9-]*"
_ROW_FIELD_REF = (
    rf"{_COBOL_DATA_WORD}(?:\s+(?:OF|IN)\s+{_COBOL_DATA_WORD})*"
    r"(?:\s*\([^()]+\))?"
)
_ROW_PAIR_RE = re.compile(rf"^(?P<field>{_ROW_FIELD_REF})\s*=\s*(?P<value>.+)$")
# TERMINAL ( F = v, ... ) -- READ-only, optional field assignments for the
# rows-exhausted (WHEN OTHER) branch of a MOCK READ ... ROWS block. See
# MockDirective.terminal_row.
_TERMINAL_RE = re.compile(r"^TERMINAL\s*\((?P<pairs>.*)\)$")
_PROVIDER_RE = re.compile(r"^PROVIDER\s+(?P<name>[A-Za-z0-9][A-Za-z0-9-]*)$")
_HEADER_RE = re.compile(
    r"^HEADER\s+(?P<fields>[A-Za-z][A-Za-z0-9-]*(?:\s*,\s*[A-Za-z][A-Za-z0-9-]*)*)$"
)
_PROVIDER_ROW_RE = re.compile(r"^ROW\s+(?P<values>.+)$")
_PLACEHOLDER_RE = re.compile(r"\{([A-Za-z][A-Za-z0-9-]*)\}")

# FILE-STATUS IS <mnemonic> -> two-character GnuCOBOL file status code.
# A quoted two-character literal (FILE-STATUS IS "92") always works too,
# as the escape hatch for a code not listed here.
_FILE_STATUS_MNEMONICS = {
    "SUCCESS": "00",
    "END-OF-FILE": "10",
    "DUPLICATE-KEY": "22",
    "RECORD-NOT-FOUND": "23",
    "FILE-NOT-FOUND": "35",
    "ALREADY-OPEN": "41",
    "NOT-OPEN": "42",
    "NO-CURRENT-RECORD": "43",
}
_FILE_STATUS_RE = re.compile(
    r'^FILE-STATUS\s+IS\s+(?:(?P<mnemonic>[A-Za-z][A-Za-z-]*)|"(?P<literal>[^"]*)")$'
)
# Any line that starts with the FILE-STATUS keyword but doesn't fully match
# _FILE_STATUS_RE above (unquoted numeric codes, mnemonics with digits, a
# missing value, ...) must not silently fall through to body_lines and get
# spliced verbatim into the generated COBOL -- that produces a cobc compile
# error pointing at generated code instead of a clear .cut-level refusal.
_FILE_STATUS_PREFIX_RE = re.compile(r"^FILE-STATUS\b")
# `CONDITION IS <name>` inside a MOCK CICS body (issue #268).
_CICS_CONDITION_RE = re.compile(r"^CONDITION\s+IS\s+(?P<name>[A-Z][A-Z0-9]*)$")
_CICS_CONDITION_PREFIX_RE = re.compile(r"^CONDITION\b")

# CAPTURE ARG <n> INTO <target> -- n is a 1-based USING-parameter
# position (never a COBOL variable name), resolved against the real call
# site's CallStatement.using_parameters at splice time (injector.py), not
# here -- .cut parsing has no access to the target .cbl's AST. <target>
# reuses _SUBSCRIPTED_NAME, same as MOVE/EXPECT.
_CAPTURE_RE = re.compile(
    rf"^CAPTURE\s+ARG\s+(?P<index>\S+)\s+INTO\s+(?P<target>{_SUBSCRIPTED_NAME})$"
)
_CAPTURE_INDEX_RE = re.compile(r"^[1-9][0-9]*$")
# Any line that starts with the CAPTURE keyword but doesn't fully match
# _CAPTURE_RE above (missing INTO, typos like FROM, missing target, etc.)
# must not silently fall through to body_lines and get spliced verbatim into
# the generated COBOL -- that produces a cobc compile error pointing at
# generated code instead of a clear .cut-level refusal.
_CAPTURE_PREFIX_RE = re.compile(r"^CAPTURE\b")


# The strict shape a data-name token containing parens must have: one
# non-nested, closed `(...)` group. _SUBSCRIPTED_NAME's `\S+` fallback
# exists for literal {Placeholder} tokens, but with no space before a
# stray `(` it also swallowed 'WS-TAB(1' whole -- a syntactically invalid
# COBOL target that only surfaced later as a confusing cobc compile error
# (2026-08-12 audit Finding 4). Any matched token that contains a paren is
# re-checked against this and refused at .cut level when it doesn't hold.
_BALANCED_SUBSCRIPT_RE = re.compile(rf"^{_QUALIFIED_NAME}\s*\([^()]*\)$")


_DOTTED_NAME_RE = re.compile(r"[A-Za-z0-9-]\.[A-Za-z0-9]")


def _strip_inline_comment(line: str) -> str:
    """`line` without a trailing `*>` comment that starts outside any quoted
    literal (issue #236). DSL lines are parsed, then spliced into the
    driver: a comment left on an EXPECT value or a PROVIDER ROW column was
    spliced as COBOL text. Only MOCK body lines keep theirs (they are
    COBOL already, and cobc reads an inline comment there correctly)."""
    return strip_inline_comment(line, rstrip=True)


def _plain_blanks(line: str) -> str:
    """`line` with every whitespace character other than a space or a tab
    -- a no-break space pasted from a chat or a word processor, a form
    feed, U+2028 -- turned into a space, outside quoted literals. The DSL
    regexes read them as blanks, but a MOCK body line is spliced
    verbatim, and cobc does not: `MOVE<NBSP>7 TO WS-B` passed lint and
    then failed the compile ("'MOVE 7' is not defined"), reported as a
    lu mock bug. Inside a literal the character is data and is kept."""
    if line.isascii():
        return line
    out: list[str] = []
    quote: str | None = None
    for char in line:
        if quote is not None:
            if char == quote:
                quote = None
        elif char in "'\"":
            quote = char
        elif char.isspace() and char not in " \t":
            char = " "
        out.append(char)
    return "".join(out)


#: Lines inside a MOCK block that the DSL parses itself (rather than
#: splicing verbatim), so a trailing comment is stripped from them too.
_STRUCTURED_MOCK_LINE_RE = re.compile(
    r"^(?:END-MOCK|TERMINAL|CAPTURE|FILE-STATUS)\b", re.IGNORECASE
)


class CutParseError(ValueError):
    """Raised when a .cut file doesn't match the grammar."""


def _reject_before_perform(case: Any, keyword: str, line_no: int) -> None:
    """EXPECT/VERIFY are checked after the PERFORM whatever their position,
    so one written above it would silently assert on the post-PERFORM
    state (issue #150)."""
    if not case.perform_target:
        raise CutParseError(
            f"line {line_no}: {keyword} before the PERFORM -- assertions are "
            f"checked after it runs, so write them below the PERFORM"
        )


def _reject_after_assertions(case: Any, keyword: str, line_no: int) -> None:
    """A MOVE or PERFORM below an EXPECT/VERIFY: assertions are checked
    after the case's last PERFORM, so the EXPECT would silently assert on
    the state after this later call instead."""
    if case.expectations or case.verifications:
        raise CutParseError(
            f"line {line_no}: {keyword} after an EXPECT/VERIFY -- assertions "
            f"are checked after the test case's last PERFORM, so write every "
            f"MOVE and PERFORM above them"
        )


def _close_call(case: Any, perform_line: int) -> None:
    """Move the case's setup MOVEs and PERFORM so far into `case.steps`:
    a later MOVE or PERFORM starts the case's next call."""
    for (value, target), move_line in zip(
        case.setup_moves,
        case.setup_move_lines or [0] * len(case.setup_moves),
        strict=True,
    ):
        case.steps.append(
            HookStep(kind="MOVE", target=target, value=value, line=move_line)
        )
    case.steps.append(
        HookStep(
            kind="PERFORM",
            target=case.perform_target,
            thru=case.perform_thru,
            line=perform_line,
        )
    )
    case.setup_moves = []
    case.setup_move_lines = []
    case.perform_target = ""
    case.perform_thru = None


def _has_performed(case: Any) -> bool:
    """Whether the case has a PERFORM so far: the open one, or an earlier
    call `_close_call` already moved into `case.steps`."""
    return bool(case.perform_target) or any(
        step.kind == "PERFORM" for step in case.steps
    )


def _reject_unbalanced_subscript(token: str, line_no: int) -> None:
    """Refuse a data-name token with a stray/unclosed paren that the `\\S+`
    fallback of _SUBSCRIPTED_NAME would otherwise pass through verbatim."""
    if ("(" in token or ")" in token) and _BALANCED_SUBSCRIPT_RE.match(token) is None:
        raise CutParseError(
            f"line {line_no}: unbalanced parenthesis in data-name "
            f"{token!r} -- a subscript must be one closed (...) group, "
            f"e.g. WS-TABLE(1, 2)"
        )
    # `RECORD.FIELD` is how a fixture bundle writes a qualified name, not
    # COBOL: spliced verbatim it is a cobc "incomplete expression" (issue
    # #144), so refuse it here, at the .cut line.
    if _DOTTED_NAME_RE.search(token.partition("(")[0]):
        parts = token.partition("(")[0].strip().split(".")
        qualified = " OF ".join(reversed(parts))
        raise CutParseError(
            f"line {line_no}: data-name {token!r} contains a '.' -- COBOL "
            f"names have none; qualify it the COBOL way instead (e.g. "
            f"{qualified!r}), or name the elementary item alone when it is "
            f"unique"
        )


def _has_sentence_period(text: str) -> bool:
    """True when `text` holds a COBOL sentence-terminating period: a `.`
    followed by whitespace or end of text, outside any quoted literal and
    before any `*>` inline comment. A decimal point inside a numeric
    literal (`1.5`) is followed by a digit, so it never counts."""
    code = strip_inline_comment(text)
    quote: str | None = None
    for index, char in enumerate(code):
        if quote is not None:
            if char == quote:
                quote = None
            continue
        if char in "'\"":
            quote = char
        elif char == "." and (index + 1 == len(code) or code[index + 1].isspace()):
            return True
    return False


def _reject_body_sentence_period(line: str, line_no: int, directive: str) -> None:
    """Refuse a MOCK body line (or ROWS/TERMINAL value) carrying a
    sentence-terminating period (`MOVE 5 TO WS-A.` -- the natural COBOL
    habit). Body text is spliced verbatim into a `WHEN` branch of the
    generated `EVALUATE UT-CURRENT-CASE`, where the period ends the
    sentence mid-EVALUATE: cobc then rejects the instrumented program
    ("unexpected END-EVALUATE") at a generated line while `lint` reported
    nothing."""
    if _has_sentence_period(line):
        raise CutParseError(
            f"line {line_no}: {line!r} in MOCK {directive} ends a COBOL "
            f"sentence with a period -- drop the period (the mock body is "
            f"spliced into the middle of a generated EVALUATE, which a "
            f"period would terminate)"
        )


def _reject_unterminated_literal(value: str, line_no: int, what: str) -> None:
    """Refuse a value whose quoted literal never closes (issue #270):
    spliced verbatim, the open literal swallows the rest of the generated
    line, and cobc fails at a sandbox line naming no .cut line."""
    quote: str | None = None
    for char in value:
        if quote is not None:
            if char == quote:
                quote = None
        elif char in "'\"":
            quote = char
    if quote is not None:
        raise CutParseError(
            f"line {line_no}: {what} {value!r} has an unterminated {quote} "
            f"literal -- close the quote"
        )


_BODY_LITERAL_RE = re.compile(r"\"(?:[^\"]|\"\")*\"?|'(?:[^']|'')*'?")
_BODY_TERMINATOR_RE = re.compile(
    r"(?<![\w-])(GOBACK|STOP\s+RUN|EXIT\s+PROGRAM)(?![\w-])", re.IGNORECASE
)
_BODY_GO_TO_RE = re.compile(r"(?<![\w-])GO(?:\s+TO)?\s+[A-Za-z0-9]", re.IGNORECASE)
_BODY_PERFORM_RE = re.compile(
    r"(?<![\w-])PERFORM(?![\w-])\s*(?P<next>\S*)\s*(?P<after>\S*)", re.IGNORECASE
)
#: Words that open an inline PERFORM (no procedure name, no edge out).
_INLINE_PERFORM_WORDS = frozenset({"VARYING", "UNTIL", "WITH", "TEST"})


def _reject_body_control_flow(line: str, line_no: int, directive: str) -> None:
    """Refuse a MOCK body line that leaves the body (issue #287). A body is
    spliced verbatim and never walked: a `PERFORM <paragraph>` or `GO TO`
    reaches real code whose boundaries no gate checked (they would run for
    real), and a GOBACK / STOP RUN / EXIT PROGRAM ends the whole test
    binary -- the case shows CRASH and every later case NOT RUN. An inline
    `PERFORM VARYING/UNTIL/n TIMES ... END-PERFORM` stays in the body and
    is allowed."""
    code = _BODY_LITERAL_RE.sub('""', line)
    comment = code.find("*>")
    if comment >= 0:
        code = code[:comment]
    terminator = _BODY_TERMINATOR_RE.search(code)
    if terminator is not None:
        raise CutParseError(
            f"line {line_no}: {' '.join(terminator.group(1).upper().split())} "
            f"in MOCK {directive} would end the whole test run, not just the "
            f"mocked statement -- set a flag or MOVE a return code instead; "
            f"the program's own terminators are handled by the harness"
        )
    if _BODY_GO_TO_RE.search(code):
        raise CutParseError(
            f"line {line_no}: GO TO in MOCK {directive} jumps into program "
            f"code that no check follows, so its CALLs and file I/O would run "
            f"for real -- set the data the program branches on instead"
        )
    for m in _BODY_PERFORM_RE.finditer(code):
        following = m.group("next").upper()
        if (
            following in _INLINE_PERFORM_WORDS
            or following.isdigit()
            or (following and m.group("after").upper() == "TIMES")
        ):
            continue
        name = following or "a paragraph on the next line"
        raise CutParseError(
            f"line {line_no}: PERFORM {name} in MOCK {directive} runs program "
            f"code that no check follows, so its CALLs and file I/O would run "
            f"for real -- write the effect in the mock body itself (an inline "
            f"PERFORM ... END-PERFORM is fine)"
        )


def _reject_dangling_phrase(value: str, line_no: int, line: str) -> None:
    """Refuse an EXPECT value that starts with a comparison word or a
    relational symbol (see `_EXPECT_DANGLING_PHRASE_RE`)."""
    if _EXPECT_DANGLING_PHRASE_RE.match(value.lstrip()):
        raise CutParseError(
            f"line {line_no}: malformed EXPECT comparison: {line!r} "
            f"(expected [NOT] TO BE, [NOT] TO BE GREATER THAN "
            f"[OR EQUAL TO], or [NOT] TO BE LESS THAN [OR EQUAL TO], "
            f"followed by the value; write `TO BE GREATER THAN 0 AND < 10`, "
            f"not `TO BE > 0 AND < 10`)"
        )


def _reject_sentence_period(value: str, line_no: int, verb: str = "EXPECT") -> None:
    """Refuse an EXPECT value ending in a period outside any quoted
    literal (`EXPECT WS-X TO BE 5.` -- the natural COBOL sentence habit).
    The value is spliced verbatim into the generated `IF <name> NOT =
    <value>`, where that period ends the sentence mid-IF: cobc then
    rejects the generated driver ("IF without imperative statement",
    "unexpected END-IF") while `lint` reported nothing. A COBOL numeric
    literal cannot end in a decimal point, so the period is never part of
    a legitimate value.

    A trailing `*>` inline comment is not part of the value: the generated
    `IF` line keeps it as a comment, so `5. *> note` still ends the
    sentence there (and a period inside the comment is harmless).

    A setup/hook `MOVE` value (`verb="MOVE"`) is spliced verbatim into the
    driver's `MOVE <value> TO <target>` the same way, where the period
    ends the sentence before `TO` and cobc rejects the driver (issue
    #197)."""
    _reject_unterminated_literal(value, line_no, f"{verb} value")
    if strip_inline_comment(value, rstrip=True).endswith("."):
        consequence = (
            "the period would terminate the generated IF"
            if verb == "EXPECT"
            else "the period would end the generated MOVE before its TO"
        )
        raise CutParseError(
            f"line {line_no}: {verb} value {value!r} ends with a period -- "
            f"drop it (a .cut {verb} is not a COBOL sentence, and "
            f"{consequence})"
        )


def _bare_key(m: re.Match[str], category: MockCategory, line_no: int) -> str:
    """A bare MOCK / VERIFY key, with the READ access form (`CUST-KSDS
    NEXT`) or OPEN mode (`AUD-ESDS EXTEND`) when one is given. Only READ
    and OPEN take one."""
    key = m.group("key").upper()
    qualifier = m.groupdict().get("qual")
    if qualifier is not None:
        if category is not MockCategory.PARAGRAPH:
            raise CutParseError(
                f"line {line_no}: OF/IN {qualifier.upper()} after {key} names "
                "the SECTION a paragraph is in; only PARAGRAPH takes one"
            )
        key = f"{key} OF {qualifier.upper()}"
    access = m.group("access")
    if access is None:
        return key
    if access.upper() in OPEN_MODE_WORDS:
        if category is not MockCategory.OPEN:
            raise CutParseError(
                f"line {line_no}: {access.upper()} after {key} is an OPEN "
                "mode; only MOCK OPEN / VERIFY OPEN take one"
            )
        return f"{key} {access.upper()}"
    if category is not MockCategory.READ:
        raise CutParseError(
            f"line {line_no}: {' '.join(access.split()).upper()} after "
            f"{key} is a READ access form; only MOCK READ / VERIFY READ take one"
        )
    return f"{key} {' '.join(access.upper().split())}"


def _resolve_category(cat: str | None, bare_key: bool = False) -> MockCategory:
    if cat is None or cat == "MQ":  # bare VERIFY "X" and MOCK MQ are CALL
        return MockCategory.CALL
    if cat == "CALL" and bare_key:  # CALL <identifier> is the dynamic form
        return MockCategory.DYNCALL
    return MockCategory(cat)


def _expect_operator(negated: bool, comparison: str | None) -> str:
    """Normalize an EXPECT line's English phrase to its canonical COBOL
    relation operator (one of model.EXPECT_OPERATORS): `TO BE` -> "=",
    `TO BE GREATER THAN` -> ">", `TO BE LESS THAN OR EQUAL TO` -> "<=",
    with a leading `NOT` prefixing the operator (`NOT TO BE GREATER THAN`
    -> "NOT >"). driver.py compiles the operator's negation into the
    generated failure-branch IF."""
    if comparison is None:
        base = "="
    else:
        words = comparison.split()
        base = {"GREATER": ">", "LESS": "<"}[words[0]]
        if "EQUAL" in words:
            base += "="
    return f"NOT {base}" if negated else base


def branch_key(text: str, line_no: int = 0) -> str:
    """A branch probe's key in its one spelling, `PARA@LINE[:COL]/ARM` with
    the arm as THEN, ELSE, WHEN_<n> or WHEN_OTHER; CutParseError otherwise."""
    m = _BRANCH_KEY_RE.match(text.strip())
    if m is None:
        raise CutParseError(
            f"line {line_no}: unrecognized branch {text!r} (expected "
            '"<PARAGRAPH>@<line>[:<column>]/<arm>", arm THEN, ELSE, WHEN <n> or '
            'WHEN OTHER, e.g. "2000-EDIT@60/ELSE")'
        )
    arm = re.sub(r"[ _]+", "_", m.group("arm").upper())
    column = f":{m.group('col')}" if m.group("col") else ""
    return f"{m.group('para').upper()}@{m.group('line')}{column}/{arm}"


def _verify_directive(
    category: MockCategory, key: str, expectation: str, line_no: int
) -> VerifyDirective:
    """A VERIFY line's directive: a count (`ONCE`, `<n> TIMES`, ...) or an
    ordering phrase (`BEFORE|AFTER <category> <key>`)."""
    text = expectation.strip()
    word, _, rest = text.partition(" ")
    if word.upper() in VERIFY_ORDER_WORDS:
        # The word is case-insensitive like a count expectation (`once`);
        # the category and key after it follow the VERIFY's own rules.
        text = f"{word.upper()} {rest.strip()}"
        if (m := _ORDER_BRANCH_RE.match(text)) is not None:
            other_category = MockCategory.BRANCH
            other_key = branch_key(m.group("key"), line_no)
        elif (m := _ORDER_QUOTED_RE.match(text)) is not None:
            other_category = _resolve_category(m.group("cat"))
            other_key = m.group("key")
        elif (m := _ORDER_BARE_RE.match(text)) is not None:
            other_category = _resolve_category(m.group("cat"), bare_key=True)
            other_key = _bare_key(m, other_category, line_no)
        else:
            raise CutParseError(
                f"line {line_no}: unrecognized VERIFY ordering {text!r} "
                f"(expected BEFORE|AFTER <category> <key>, e.g. BEFORE READ "
                f'INV-FILE or AFTER SQL "UPDATE")'
            )
        if (other_category, other_key) == (category, key):
            raise CutParseError(
                f"line {line_no}: VERIFY orders {text.split(None, 1)[1]} "
                "against itself -- name two different mocks"
            )
        return VerifyDirective(
            category=category,
            key=key,
            # Spelled the way the FAIL line names a key (no quotes), so
            # the report reads `BEFORE CALL AUDIT` however it was written.
            expectation=f"{m.group('order')} {other_category.keyword} {other_key}",
            line=line_no,
            order=m.group("order"),
            other_category=other_category,
            other_key=other_key,
        )
    _validate_expectation(expectation, line_no)
    return VerifyDirective(
        category=category, key=key, expectation=expectation, line=line_no
    )


def _validate_expectation(expectation: str, line_no: int) -> None:
    """Reject a VERIFY expectation the driver codegen cannot compile.

    Delegates to `model.parse_verify_expectation` (the single source of truth
    shared with `splicer.driver`). Validating here turns a late, tracebacking
    ValueError in codegen into a line-numbered CutParseError at parse time."""
    if parse_verify_expectation(expectation) is not None:
        return
    raise CutParseError(
        f"line {line_no}: unrecognized VERIFY expectation {expectation!r} "
        f"(expected ONCE, NEVER, AT LEAST ONCE, or <n> TIMES)"
    )


def _balanced_parens(text: str) -> bool:
    """True when every `(` in `text` outside a quoted literal closes, and
    no `)` closes a group that was never opened. A ROWS/TERMINAL line's
    inner text failing this means the line was not ONE `( ... )` group --
    `( A = 1 ) ( B = 2 )` otherwise parsed as the single pair `A = 1 ) (
    B = 2`."""
    quote: str | None = None
    depth = 0
    for char in text:
        if quote is not None:
            if char == quote:
                quote = None
        elif char in "'\"":
            quote = char
        elif char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
            if depth < 0:
                return False
    return depth == 0


def _is_decimal_comma(text: str, index: int) -> bool:
    """Whether `text[index]` (a `,`) is a COBOL decimal comma (`1,25`,
    `,50`, `-,25`, `+,25`) rather than a list separator."""
    if index + 1 >= len(text) or not text[index + 1].isdigit():
        return False
    if index == 0:
        return True
    prev = text[index - 1]
    if prev.isdigit() or prev.isspace() or prev in "(=":
        return True
    if prev in "+-":
        return index == 1 or text[index - 2].isspace() or text[index - 2] in "(="
    return False


def _split_top_level(text: str, sep: str) -> list[str]:
    """Split `text` on `sep`, ignoring any occurrence inside a '...' or
    "..." span -- so a ROWS row value like EMP-NAME = "SMITH, JR." isn't
    cut at the comma inside the quoted literal -- or inside a `(...)`
    group, so a subscripted value like `WS-TAB(1, 2)` (the comma-separated
    subscript form MOVE/EXPECT already accept) or `FUNCTION MAX(A, B)`
    stays one value instead of being refused as a malformed assignment or
    a column-count mismatch.

    A decimal comma (`1,25`, `,50`, `-,25`, `+,25`) is not a separator: a
    program with `DECIMAL-POINT IS COMMA` writes decimal literals with `,`,
    and COBOL's separator comma is followed by whitespace (issue #230). So
    `ROW ,50, 1,00` and `ROW -,25, -,50` each split into two values."""
    parts: list[str] = []
    current: list[str] = []
    quote: str | None = None
    depth = 0
    for index, char in enumerate(text):
        if quote is not None:
            current.append(char)
            if char == quote:
                quote = None
            continue
        if char in "'\"":
            quote = char
            current.append(char)
            continue
        if char == "(":
            depth += 1
        elif char == ")":
            depth = max(depth - 1, 0)
        elif (
            char == sep
            and not depth
            and not (sep == "," and _is_decimal_comma(text, index))
        ):
            parts.append("".join(current))
            current = []
            continue
        current.append(char)
    parts.append("".join(current))
    return parts


def _reject_mock_body_placeholder(
    line: str, line_no: int, provider: DataProvider, mock: MockDirective
) -> None:
    """Refuse a `{Column}` token for one of `provider`'s own columns inside
    a MOCK body of a provider-bound TESTCASE. Substitution covers only
    MOVE/EXPECT values (MOCK bodies stay verbatim by design, see
    design/mock/2026-07-20-provider-parameterized-test-cases-design.md), so the
    token used to reach cobc untouched -- lint passed, and the compile
    failed on `invalid symbol '{'` inside generated code."""
    if _COMMENT_RE.match(line):
        return
    for match in _PLACEHOLDER_RE.finditer(line):
        if match.group(1) in provider.header:
            raise CutParseError(
                f"line {line_no}: placeholder {match.group(0)} inside MOCK "
                f"{mock.describe()} is not substituted -- PROVIDER "
                f"{provider.name!r} values are substituted into the test "
                f"case's MOVE and EXPECT values only; a MOCK body is "
                f"spliced verbatim, so the token would reach the compiler"
            )


def _reject_hook_placeholders(
    hook_texts: list[tuple[int, str, str]], providers: dict[str, DataProvider]
) -> None:
    """Refuse a `{Column}` token for any PROVIDER's column in a hook step's
    MOVE or a hook MOCK body (issue #227). Placeholders are substituted only
    into a provider-bound case's own MOVE/EXPECT values; a hook belongs to
    no single row (BEFORE-ALL runs once for the whole suite), so the token
    reached cobc verbatim (`invalid symbol '{'`) after lint passed. Same
    fail-closed rule as `_reject_mock_body_placeholder`."""
    columns = {
        column: provider.name
        for provider in providers.values()
        for column in provider.header
    }
    if not columns:
        return
    for line_no, text, hook in hook_texts:
        if _COMMENT_RE.match(text):
            continue
        for match in _PLACEHOLDER_RE.finditer(text):
            if match.group(1) in columns:
                raise CutParseError(
                    f"line {line_no}: placeholder {match.group(0)} inside "
                    f"{hook} is not substituted -- PROVIDER "
                    f"{columns[match.group(1)]!r} values are substituted into "
                    f"a test case's own MOVE and EXPECT values only; a hook "
                    f"runs for every case (or once for the suite), so move "
                    f"the step into the TESTCASE"
                )


_COBOL_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]*$")


def _upper_cobol_name(name: str) -> str:
    """A paragraph or section name as the analysis knows it. COBOL names are
    case-insensitive and lu cobol upper-cases paragraph and section
    names, so `PERFORM read-one` must find `READ-ONE` (issue #164) -- the
    same rule bare MOCK/VERIFY keys already follow. Anything that is not a
    plain COBOL word (a `{Column}` token, which `_reject_name_placeholder`
    reports verbatim) is left exactly as written."""
    words = name.split()
    if len(words) == 3 and words[1] in ("OF", "IN"):
        # `X OF S` / `X IN S`: a paragraph named by its SECTION.
        if all(_COBOL_NAME_RE.match(word) for word in (words[0], words[2])):
            return f"{words[0].upper()} OF {words[2].upper()}"
        return name
    if not _COBOL_NAME_RE.match(name):
        return name
    return name.upper()


def _reject_name_placeholder(
    name: str | None, line_no: int, provider: DataProvider, where: str
) -> None:
    """Refuse a `{Column}` token for one of `provider`'s own columns in a
    NAME position (MOVE target, EXPECT data-name, PERFORM target/THRU) of a
    provider-bound TESTCASE. Only values are substituted, so the token
    reached the spliced driver verbatim: `lint` passed (nothing resolves
    EXPECT/MOVE names against the program), and cobc then failed on
    `invalid symbol '{'` -- for an EXPECT, by aborting outright ("Please
    report this!"). Same rule as `_reject_mock_body_placeholder`."""
    if not name:
        return
    for match in _PLACEHOLDER_RE.finditer(name):
        if match.group(1) in provider.header:
            raise CutParseError(
                f"line {line_no}: placeholder {match.group(0)} as the "
                f"{where} is not substituted -- PROVIDER {provider.name!r} "
                f"values are substituted into the test case's MOVE and "
                f"EXPECT values only, never into data or paragraph names"
            )


def _literal_content(raw: str) -> str:
    """A row value as text to put inside a literal: a quoted value's
    content with its doubled quotes undone (`"O""K"` -> `O"K`), anything
    else as written."""
    if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in "'\"":
        return raw[1:-1].replace(raw[0] * 2, raw[0])
    return raw


def _quoted_spans(text: str) -> list[tuple[str | None, str]]:
    """`text` cut into (quote, segment) pieces: quote is `"` or `'` for the
    inside of a literal (a doubled quote inside stays in it), None for the
    text between literals."""
    pieces: list[tuple[str | None, str]] = []
    quote: str | None = None
    start = index = 0
    while index < len(text):
        char = text[index]
        if quote is None and char in "'\"":
            pieces.append((None, text[start : index + 1]))
            quote, start = char, index + 1
        elif quote is not None and char == quote:
            if text[index + 1 : index + 2] == quote:
                index += 2  # a doubled quote is part of the literal
                continue
            pieces.append((quote, text[start:index]))
            pieces.append((None, char))
            quote, start = None, index + 1
        index += 1
    pieces.append((quote, text[start:]))
    return pieces


def _substitute(
    text: str, provider: DataProvider, row: list[str], case_name: str, line_no: int
) -> str:
    """Replace every `{ColumnName}` token in `text` with that column's row
    value. An unknown column is a CutParseError, not a silent no-op --
    same fail-closed convention as the rest of this parser.

    Outside a literal the raw row text goes in, quotes and all (`MOVE
    {State}` with `ROW "NY"` is `MOVE "NY"`). Inside one (`MOVE "{State}"`,
    `TO BE "State: {Name}"`) the row value's content goes in, its quotes
    dropped and the template literal's quote doubled, so a quoted and an
    unquoted ROW give the same literal (issue #376)."""

    def value_of(match: re.Match[str]) -> str:
        column = match.group(1)
        if column not in provider.header:
            raise CutParseError(
                f"line {line_no}: unknown placeholder {{{column}}} in "
                f"TESTCASE {case_name!r} -- PROVIDER {provider.name!r} "
                f"columns are {', '.join(provider.header)}"
            )
        return row[provider.header.index(column)]

    out: list[str] = []
    for quote, segment in _quoted_spans(text):
        if quote is None:
            out.append(_PLACEHOLDER_RE.sub(value_of, segment))
        else:
            literal_quote: str = quote

            def in_literal(match: re.Match[str], q: str = literal_quote) -> str:
                return _literal_content(value_of(match)).replace(q, q * 2)

            out.append(_PLACEHOLDER_RE.sub(in_literal, segment))
    return "".join(out)


def _display_value(raw: str) -> str:
    """Strip one layer of matching quote characters for a human-readable
    generated case name -- cosmetic only; `_substitute` always uses the
    raw, unstripped row text. A quoted value shows its content, doubled
    quotes undone (`'it''s'` -> `it's`), as `_literal_content` substitutes
    it."""
    return _literal_content(raw)


def _substitute_path(
    path: str, provider: DataProvider, row: list[str], case_name: str, line_no: int
) -> str:
    """Substitute `{ColumnName}` placeholders inside an unquoted file path
    (`USE REAL FILE ... FROM`, `EXPECT FILE ... MATCHES`, `SAVE FILE ... TO`)."""

    def replace(match: re.Match[str]) -> str:
        column = match.group(1)
        if column not in provider.header:
            raise CutParseError(
                f"line {line_no}: unknown placeholder {{{column}}} in "
                f"TESTCASE {case_name!r} -- PROVIDER {provider.name!r} "
                f"columns are {', '.join(provider.header)}"
            )
        return _literal_content(row[provider.header.index(column)])

    return _PLACEHOLDER_RE.sub(replace, path)


def _instantiate_real_files(
    case: MockTestCase, provider: DataProvider, row: list[str]
) -> list[RealFile]:
    return [
        RealFile(
            file=real.file,
            source=(
                _substitute_path(real.source, provider, row, case.name, real.line)
                if real.source is not None
                else None
            ),
            line=real.line,
        )
        for real in case.real_files
    ]


def _instantiate_real_sql(
    case: MockTestCase, provider: DataProvider, row: list[str]
) -> RealSql | None:
    if case.real_sql is None:
        return None
    real = case.real_sql
    return RealSql(
        ddl=(
            _substitute_path(real.ddl, provider, row, case.name, real.line)
            if real.ddl is not None
            else None
        ),
        seed=(
            _substitute_path(real.seed, provider, row, case.name, real.line)
            if real.seed is not None
            else None
        ),
        line=real.line,
    )


def _instantiate_file_checks(
    case: MockTestCase, provider: DataProvider, row: list[str]
) -> list[FileCheck]:
    return [
        FileCheck(
            file=check.file,
            path=_substitute_path(check.path, provider, row, case.name, check.line),
            kind=check.kind,
            line=check.line,
        )
        for check in case.file_checks
    ]


def _instantiate_row(
    case: MockTestCase, provider: DataProvider, row: list[str], row_index: int
) -> MockTestCase:
    row_line = provider.row_lines[row_index - 1]
    for _, target in case.setup_moves:
        _reject_name_placeholder(target, case.line, provider, "MOVE target")
    for expectation in case.expectations:
        _reject_name_placeholder(
            expectation.data_name, expectation.line, provider, "EXPECT data-name"
        )
    _reject_name_placeholder(case.perform_target, case.line, provider, "PERFORM target")
    _reject_name_placeholder(case.perform_thru, case.line, provider, "PERFORM THRU")
    for step in case.steps:
        _reject_name_placeholder(
            step.target, step.line, provider, f"{step.kind} target"
        )
        _reject_name_placeholder(step.thru, step.line, provider, "PERFORM THRU")
    steps = [
        HookStep(
            kind=step.kind,
            target=step.target,
            value=(
                _substitute(step.value, provider, row, case.name, step.line)
                if step.kind == "MOVE"
                else step.value
            ),
            thru=step.thru,
            line=step.line,
        )
        for step in case.steps
    ]
    setup_moves = [
        (_substitute(value, provider, row, case.name, case.line), target)
        for value, target in case.setup_moves
    ]
    expectations = [
        ExpectDirective(
            data_name=expectation.data_name,
            expected_value=_substitute(
                expectation.expected_value,
                provider,
                row,
                case.name,
                expectation.line,
            ),
            line=expectation.line,
            operator=expectation.operator,
        )
        for expectation in case.expectations
    ]
    # A {Placeholder} substituted from a ROW like `5.` reaches the same
    # generated IF as a literal one -- checked against the row's own line.
    for expectation in expectations:
        _reject_dangling_phrase(
            expectation.expected_value,
            row_line,
            f"EXPECT {expectation.data_name} ... {expectation.expected_value}",
        )
        _reject_sentence_period(expectation.expected_value, row_line)
    for value, _ in setup_moves:
        _reject_sentence_period(value, row_line, "MOVE")
    # The MOVEs above an earlier PERFORM of a multi-call case are spliced
    # the same way as the setup MOVEs.
    for step in steps:
        if step.kind == "MOVE":
            _reject_sentence_period(step.value, row_line, "MOVE")
    return MockTestCase(
        name=f"{case.name} [row {row_index}: {_display_value(row[0])}]",
        # `list(case.mocks)` copies the list, but not its elements: every
        # expanded row's MockTestCase ends up holding the *same*
        # MockDirective objects (is-identical) as every other row expanded
        # from this case. Safe only because downstream code treats
        # directives as read-only -- never mutate a MockDirective in place
        # per-case; copy it first if you need a per-case change.
        mocks=list(case.mocks),
        real_files=_instantiate_real_files(case, provider, row),
        real_sql=_instantiate_real_sql(case, provider, row),
        file_checks=_instantiate_file_checks(case, provider, row),
        setup_moves=setup_moves,
        setup_move_lines=list(case.setup_move_lines),
        perform_target=case.perform_target,
        perform_thru=case.perform_thru,
        steps=steps,
        expectations=expectations,
        verifications=list(case.verifications),
        line=row_line,
        tags=list(case.tags),
        template_name=case.name,
    )


def _expand_providers(
    test_cases: list[MockTestCase],
    pending: list[tuple[MockTestCase, DataProvider]],
) -> list[MockTestCase]:
    """Replace every provider-bound TESTCASE with one ordinary
    MockTestCase per PROVIDER row (see
    design/mock/2026-07-20-provider-parameterized-test-cases-design.md). Every
    other consumer of the parsed suite -- analysis, splicer, runtime,
    report, cli -- only ever sees what this returns; PROVIDER never leaks
    past this function."""
    bound = {id(case): provider for case, provider in pending}
    expanded: list[MockTestCase] = []
    for case in test_cases:
        provider = bound.get(id(case))
        if provider is None:
            expanded.append(case)
            continue
        for row_index, row in enumerate(provider.rows, start=1):
            expanded.append(_instantiate_row(case, provider, row, row_index))
    return expanded


def _apply_before_blocks(
    suite: MockTestSuite,
    before_all: list[MockDirective],
    before_each: list[MockDirective],
) -> None:
    """Desugar BEFORE-ALL/BEFORE-EACH into every TESTCASE's own mocks list.
    Precedence when a (category, key) appears in more than one place:
    TESTCASE > BEFORE-EACH > BEFORE-ALL, silently -- see
    design/mock/2026-07-20-before-blocks-and-file-status-design.md.

    Note: the same MockDirective object from `before_each`/`before_all` is
    appended (is-identical, not copied) into every TESTCASE's mocks list
    that inherits it -- so one directive ends up aliased across many
    cases. This is safe only because every downstream consumer treats
    directives as read-only; never mutate a MockDirective in place, copy
    it first if a per-case change is ever needed."""
    if not before_all and not before_each:
        return
    for case in suite.test_cases:
        declared = {(m.category, m.key) for m in case.mocks}
        for directive in before_each:
            key = (directive.category, directive.key)
            if key in declared:
                continue
            declared.add(key)
            case.mocks.append(directive)
        for directive in before_all:
            key = (directive.category, directive.key)
            if key in declared:
                continue
            declared.add(key)
            case.mocks.append(directive)


def _reject_mock_outside(hook: str | None, line_no: int) -> None:
    if hook is not None and hook.startswith("AFTER"):
        raise CutParseError(
            f"line {line_no}: MOCK not allowed inside {hook} (only MOVE and "
            f"PERFORM are) -- {hook} steps run with the mocks of "
            + (
                "each TESTCASE (declare shared ones in BEFORE-EACH)"
                if hook == "AFTER-EACH"
                else "BEFORE-ALL, so declare the mock there"
            )
        )
    raise CutParseError(f"line {line_no}: MOCK outside TESTCASE/BEFORE-EACH/BEFORE-ALL")


def _hook_end(hook: str) -> str:
    return "END-BEFORE" if hook.startswith("BEFORE") else "END-AFTER"


def _hook_allows(hook: str) -> str:
    if hook.startswith("BEFORE"):
        return "only MOCK, MOVE and PERFORM are"
    return "only MOVE and PERFORM are"


def _field_assignments(
    pairs: str, line_no: int, what: str, directive: str
) -> list[tuple[str, str]]:
    """Split the `FIELD = value, ...` inside a ROWS row or TERMINAL group.
    `what` is the group's name in the error messages (`ROWS`/`TERMINAL`)."""
    assignments: list[tuple[str, str]] = []
    for raw_pair in _split_top_level(pairs, ","):
        pair_match = _ROW_PAIR_RE.match(raw_pair.strip())
        if pair_match is None:
            raise CutParseError(
                f"line {line_no}: malformed {what} field "
                f"assignment {raw_pair.strip()!r} -- expected "
                f"FIELD = value"
            )
        value = pair_match.group("value").strip()
        _reject_body_sentence_period(value, line_no, directive)
        _reject_unterminated_literal(value, line_no, f"{what} value")
        assignments.append((pair_match.group("field"), value))
    return assignments


def _file_status_code(m: re.Match[str], line_no: int) -> str:
    """The two-character status a matched `FILE-STATUS IS` line names."""
    if m.group("literal") is not None:
        code = m.group("literal")
        if len(code) != 2:
            raise CutParseError(
                f"line {line_no}: FILE-STATUS IS {code!r} must "
                f"be exactly two characters (a raw file status "
                f"code)"
            )
        return code
    mnemonic = m.group("mnemonic").upper()
    if mnemonic not in _FILE_STATUS_MNEMONICS:
        valid = ", ".join(sorted(_FILE_STATUS_MNEMONICS))
        raise CutParseError(
            f"line {line_no}: unrecognized FILE-STATUS "
            f"mnemonic {m.group('mnemonic')!r} (expected "
            f"one of {valid}, or a quoted two-character "
            f'code like "92")'
        )
    return _FILE_STATUS_MNEMONICS[mnemonic]


def _capture_index(index_text: str, line_no: int) -> int:
    """The 1-based USING position of a `CAPTURE ARG <n>` line."""
    message = (
        f"line {line_no}: CAPTURE ARG {index_text!r} must "
        f"be a positive integer (1-based USING parameter "
        f"position)"
    )
    if _CAPTURE_INDEX_RE.match(index_text) is None:
        raise CutParseError(message)
    try:
        return int(index_text)
    except ValueError as exc:
        raise CutParseError(message) from exc


def _testcase_tags(m: re.Match[str], line_no: int) -> list[str]:
    """The TAGS of a matched TESTCASE line, refusing two lists or a blank tag."""
    if m.group("tags") is not None and m.group("tags_after") is not None:
        raise CutParseError(
            f"line {line_no}: TESTCASE {m.group('name')!r} has two "
            f"TAGS lists -- give every tag in one TAGS list"
        )
    tags = _TAG_RE.findall(m.group("tags") or m.group("tags_after") or "")
    for tag in tags:
        if not tag.strip():
            raise CutParseError(
                f"line {line_no}: empty tag in TAGS list -- every "
                f"tag must be a non-blank quoted word"
            )
    return tags


def _reject_assertion_outside_case(
    keyword: str, hook: str | None, line_no: int
) -> None:
    """EXPECT/VERIFY with no open TESTCASE: name the hook block if one is open."""
    if hook is not None:
        raise CutParseError(
            f"line {line_no}: {keyword} not allowed inside "
            f"{hook} ({_hook_allows(hook)})"
        )
    raise CutParseError(f"line {line_no}: {keyword} outside TESTCASE")


@dataclass
class _CutParser:
    """The state of one `parse_cut` run: what is open (TESTSUITE, TESTCASE,
    MOCK body, hook block, PROVIDER) and what has been collected so far.
    `feed` takes one source line; `finish` checks what must be closed and
    returns the suite."""

    suite: MockTestSuite | None = None
    case: MockTestCase | None = None
    in_mock: MockDirective | None = None
    in_mock_line: int = 0
    # A control-flow statement in the open MOCK body, raised at END-MOCK (so
    # a MOCK left unterminated still reports the missing END-MOCK first).
    body_flow_error: CutParseError | None = None
    # (category, key) -> declaring line, reset per TESTCASE/BEFORE-EACH/
    # BEFORE-ALL: a duplicate MOCK would otherwise parse fine and surface
    # much later as an AMBIGUOUS_MOCK refusal with no line numbers and
    # misleading advice.
    mock_lines: dict[tuple[MockCategory, str], int] = field(default_factory=dict)
    providers: dict[str, DataProvider] = field(default_factory=dict)
    current_provider: DataProvider | None = None
    pending_expansions: list[tuple[MockTestCase, DataProvider]] = field(
        default_factory=list
    )
    # The PROVIDER the open TESTCASE is bound to (meaningful only while
    # `case` is not None) -- see the MOCK-body placeholder check.
    case_provider: DataProvider | None = None
    # The list new MOCK directives are appended to: case.mocks inside a
    # TESTCASE, before_each/before_all inside those blocks, None
    # otherwise (MOCK outside any of them is a parse error).
    mock_target: list[MockDirective] | None = None
    before_all: list[MockDirective] = field(default_factory=list)
    before_each: list[MockDirective] = field(default_factory=list)
    before_each_real: list[RealFile] = field(default_factory=list)
    before_each_real_sql: RealSql | None = None
    hook_steps: dict[str, list[HookStep]] = field(default_factory=dict)
    # id(case) -> .cut line of its current (last) PERFORM
    perform_lines: dict[int, int] = field(default_factory=dict)
    # (line, text, hook) for every hook MOVE and hook MOCK body line, checked
    # for unsubstituted PROVIDER placeholders once every PROVIDER is known
    # (a PROVIDER may be declared after the hook block), see
    # _reject_hook_placeholders.
    hook_texts: list[tuple[int, str, str]] = field(default_factory=list)
    seen_testcase: bool = False
    # None, or the open hook block: BEFORE-ALL/BEFORE-EACH/AFTER-EACH/AFTER-ALL.
    in_before: str | None = None
    before_open_line: int = 0

    # -- shared steps ---------------------------------------------------

    def _close_provider(self) -> None:
        provider = self.current_provider
        self.current_provider = None
        if provider is not None and not provider.rows:
            raise CutParseError(
                f"line {provider.line}: PROVIDER "
                f"{provider.name!r} has no ROWs -- give at least "
                f"one row or drop the PROVIDER entirely"
            )

    def _current_scope_label(self) -> str:
        if self.case is not None:
            return f"TESTCASE {self.case.name!r}"
        assert self.in_before is not None
        return self.in_before

    def _open_mock(self, directive: MockDirective, line_no: int) -> MockDirective:
        assert self.mock_target is not None
        mock_id = (directive.category, directive.key)
        if mock_id in self.mock_lines:
            raise CutParseError(
                f"line {line_no}: duplicate MOCK {directive.describe()} in "
                f"{self._current_scope_label()} (first declared at line "
                f"{self.mock_lines[mock_id]})"
            )
        self.mock_lines[mock_id] = line_no
        self.mock_target.append(directive)
        return directive

    def _start_mock_body(
        self, category: MockCategory, key: str, rows: bool, line_no: int
    ) -> None:
        self.in_mock = self._open_mock(
            MockDirective(category=category, key=key, rows=[] if rows else None),
            line_no,
        )
        self.in_mock_line = line_no
        self.body_flow_error = None

    # -- one line -------------------------------------------------------

    def feed(self, line_no: int, raw_line: str) -> None:
        line = self._prepare(line_no, raw_line)
        if line is None:
            return
        if self.in_mock is not None:
            self._mock_body_line(self.in_mock, line, line_no)
            return
        if _COMMENT_RE.match(line):
            return
        self._reject_inside_provider(line, line_no)
        for pattern, handler in _STATEMENTS:
            if (m := pattern.match(line)) is not None:
                handler(self, m, line, line_no)
                return
        raise CutParseError(f"line {line_no}: unrecognized statement: {line!r}")

    def _prepare(self, line_no: int, raw_line: str) -> str | None:
        """The line with blanks normalized, DFHRESP expanded and an inline
        comment dropped; None for a blank line."""
        line = _plain_blanks(raw_line).strip()
        if not line:
            return None
        if _COMMENT_RE.match(line):
            return line
        # DFHRESP(...) in suite text expands exactly as it does in
        # program lines (analysis.cics_resp): GnuCOBOL has no CICS
        # translator, so a spliced-in `MOVE DFHRESP(NOTFND) TO WS-RESP`
        # would otherwise be a raw cobc error naming no .cut line.
        line, unknown_resp = expand_dfhresp_text(line)
        if unknown_resp:
            raise CutParseError(
                f"line {line_no}: DFHRESP({unknown_resp[0]}) is not a "
                f"CICS response condition lu mock knows -- use a "
                f"condition name from the EIBRESP table (NORMAL, "
                f"NOTFND, ENDFILE, ...) or the numeric RESP value"
            )
        line, unknown_value = expand_dfhvalue_text(line)
        if unknown_value:
            raise CutParseError(
                f"line {line_no}: DFHVALUE({unknown_value[0]}) is not a "
                f"CICS CVDA name lu mock knows -- use a CVDA name from "
                f"the IBM CICS TS table (ENABLED, OPEN, CHAR, ...) or "
                f"the numeric CVDA value"
            )
        code = _strip_inline_comment(line)
        in_mock = self.in_mock
        if (
            in_mock is None
            or in_mock.rows is not None
            or _STRUCTURED_MOCK_LINE_RE.match(code)
        ):
            return code
        return line

    def _reject_inside_provider(self, line: str, line_no: int) -> None:
        # A PROVIDER block may hold only HEADER/ROW lines and is closed
        # only by the next TESTCASE or PROVIDER (see _close_provider).
        # Anything else -- MOVE, PERFORM, MOCK, BEFORE-ALL/EACH, etc. --
        # must fail closed here: previously none of the current-testcase/
        # mock-collection state was reset when a PROVIDER opened, so a
        # stray statement silently attached to whatever TESTCASE/BEFORE
        # block was open before the PROVIDER, with any {Placeholder} left
        # unsubstituted.
        provider = self.current_provider
        if provider is not None and not (
            _HEADER_RE.match(line)
            or _PROVIDER_ROW_RE.match(line)
            or _PROVIDER_RE.match(line)
            or _TESTCASE_RE.match(line)
        ):
            raise CutParseError(
                f"line {line_no}: {line!r} not allowed inside PROVIDER "
                f"{provider.name!r} -- a PROVIDER block may "
                f"contain only HEADER and ROW lines, and is closed by the "
                f"next TESTCASE or PROVIDER"
            )

    # -- inside a MOCK body ---------------------------------------------

    def _mock_body_line(self, mock: MockDirective, line: str, line_no: int) -> None:
        if self.case is not None and self.case_provider is not None:
            _reject_mock_body_placeholder(line, line_no, self.case_provider, mock)
        if self.case is None and self.in_before is not None:
            self.hook_texts.append((line_no, line, self.in_before))
        for pattern, rows_only, handler in _MOCK_BODY_STATEMENTS:
            if rows_only and mock.rows is None:
                continue
            if (m := pattern.match(line)) is not None:
                handler(self, mock, m, line, line_no)
                return
        if mock.rows is not None:
            self._rows_row(mock, line, line_no)
        else:
            self._body_line(mock, line, line_no)

    def _end_mock(
        self, mock: MockDirective, m: re.Match[str], line: str, line_no: int
    ) -> None:
        if mock.rows is not None and not mock.rows and not mock.csv_rows:
            raise CutParseError(
                f"line {line_no}: MOCK {mock.describe()} ROWS "
                f"block has no rows -- give at least one row or "
                f"drop ROWS entirely"
            )
        if (
            mock.rows is not None
            and mock.category in SEQUENCED_CALL_CATEGORIES
            and mock.terminal_row is None
        ):
            raise CutParseError(
                f"line {line_no}: MOCK {mock.describe()} ROWS "
                f"needs a TERMINAL ( FIELD = value, ... ) group -- "
                f"it is what every call after the last row returns, "
                f"and without it a retrieve-and-loop program never "
                f"sees its end condition"
            )
        if self.body_flow_error is not None:
            raise self.body_flow_error
        self.in_mock = None

    def _terminal(
        self, mock: MockDirective, m: re.Match[str], line: str, line_no: int
    ) -> None:
        if mock.category not in TERMINAL_CATEGORIES:
            raise CutParseError(
                f"line {line_no}: TERMINAL is only supported for "
                f"MOCK READ/RETURN/CALL/MQ/DLI/CICS/ACCEPT ... ROWS, not MOCK "
                f"{mock.category.keyword} ... ROWS (SQL rows "
                f"always end with SQLCODE 100)"
            )
        if mock.terminal_row is not None:
            raise CutParseError(f"line {line_no}: duplicate TERMINAL group")
        if not _balanced_parens(m.group("pairs")):
            raise CutParseError(
                f"line {line_no}: malformed TERMINAL group {line!r} -- "
                f"expected one TERMINAL ( FIELD = value, ... ) group"
            )
        mock.terminal_row = _field_assignments(
            m.group("pairs"), line_no, "TERMINAL", mock.describe()
        )
        mock.terminal_line = line_no

    def _cics_condition(
        self, mock: MockDirective, m: re.Match[str], line: str, line_no: int
    ) -> None:
        if mock.category is not MockCategory.CICS or mock.rows is not None:
            raise CutParseError(
                f"line {line_no}: CONDITION IS is only supported in a "
                f"MOCK CICS body without ROWS, not MOCK "
                f"{mock.describe()}"
            )
        if mock.cics_condition is not None:
            raise CutParseError(
                f"line {line_no}: duplicate CONDITION IS in one MOCK body"
            )
        mock.cics_condition = m.group("name")

    def _malformed_cics_condition(
        self, mock: MockDirective, m: re.Match[str], line: str, line_no: int
    ) -> None:
        raise CutParseError(
            f"line {line_no}: malformed CONDITION statement {line!r} -- "
            f"expected CONDITION IS <condition>, e.g. CONDITION IS NOTFND"
        )

    def _file_status(
        self, mock: MockDirective, m: re.Match[str], line: str, line_no: int
    ) -> None:
        if mock.category not in FILE_STATUS_CATEGORIES:
            eligible = "/".join(sorted(c.keyword for c in FILE_STATUS_CATEGORIES))
            raise CutParseError(
                f"line {line_no}: FILE-STATUS IS is only valid "
                f"inside MOCK {eligible} bodies, not MOCK "
                f"{mock.category.keyword}"
            )
        if mock.file_status is not None:
            raise CutParseError(
                f"line {line_no}: a second FILE-STATUS IS in one "
                f"MOCK body -- only one is allowed"
            )
        mock.file_status = _file_status_code(m, line_no)

    def _malformed_file_status(
        self, mock: MockDirective, m: re.Match[str], line: str, line_no: int
    ) -> None:
        valid = ", ".join(sorted(_FILE_STATUS_MNEMONICS))
        raise CutParseError(
            f"line {line_no}: malformed FILE-STATUS IS {line!r} -- "
            f"expected FILE-STATUS IS <mnemonic> (one of {valid}) "
            f'or FILE-STATUS IS "xx" (a quoted two-character code)'
        )

    def _capture(
        self, mock: MockDirective, m: re.Match[str], line: str, line_no: int
    ) -> None:
        if mock.category not in CAPTURE_CATEGORIES:
            raise CutParseError(
                f"line {line_no}: CAPTURE ARG is only valid inside "
                f"MOCK CALL bodies (static or dynamic), not MOCK "
                f"{mock.category.keyword}"
            )
        index = _capture_index(m.group("index"), line_no)
        if index in {n for n, _ in mock.captures}:
            raise CutParseError(
                f"line {line_no}: duplicate CAPTURE ARG {index} in "
                f"one MOCK body -- only one CAPTURE per argument "
                f"position is allowed"
            )
        _reject_unbalanced_subscript(m.group("target"), line_no)
        mock.captures.append((index, m.group("target")))
        mock.capture_lines.append(line_no)

    def _malformed_capture(
        self, mock: MockDirective, m: re.Match[str], line: str, line_no: int
    ) -> None:
        raise CutParseError(
            f"line {line_no}: malformed CAPTURE statement {line!r} -- "
            f"expected CAPTURE ARG <n> INTO <target> where <n> is a "
            f"positive integer (1-based USING parameter position)"
        )

    def _csv_rows(
        self, mock: MockDirective, m: re.Match[str], line: str, line_no: int
    ) -> None:
        assert mock.rows is not None
        positional = m.group("positional") is not None
        if positional and mock.category is not MockCategory.READ:
            raise CutParseError(
                f"line {line_no}: FROM CSV ... BY POSITION maps columns to "
                f"a file record's fields, so it is only for MOCK READ, not "
                f"MOCK {mock.category.keyword} -- give the CSV a header "
                "row naming the fields instead"
            )
        mock.csv_rows.append(
            CsvRows(
                path=m.group("path"),
                line=line_no,
                position=len(mock.rows),
                positional=positional,
            )
        )

    def _rows_row(self, mock: MockDirective, line: str, line_no: int) -> None:
        assert mock.rows is not None
        row_match = _ROW_RE.match(line)
        if row_match is None or not _balanced_parens(row_match.group("pairs")):
            raise CutParseError(
                f"line {line_no}: malformed ROWS row {line!r} -- "
                f"expected ( FIELD = value, FIELD = value, ... ) or "
                f'FROM CSV "<file.csv>"'
            )
        mock.rows.append(
            _field_assignments(
                row_match.group("pairs"), line_no, "ROWS", mock.describe()
            )
        )
        mock.row_lines.append(line_no)

    def _body_line(self, mock: MockDirective, line: str, line_no: int) -> None:
        _reject_body_sentence_period(line, line_no, mock.describe())
        # Raised at END-MOCK, so a MOCK left unterminated (the case's own
        # PERFORM swallowed into its body) still reports the missing
        # END-MOCK first.
        if self.body_flow_error is None:
            try:
                _reject_body_control_flow(line, line_no, mock.describe())
            except CutParseError as exc:
                self.body_flow_error = exc
        mock.body_lines.append(line)
        mock.body_line_numbers.append(line_no)

    # -- top-level statements -------------------------------------------

    def _testsuite(self, m: re.Match[str], line: str, line_no: int) -> None:
        if self.suite is not None:
            raise CutParseError(
                f"line {line_no}: second TESTSUITE line (suite "
                f"{self.suite.name!r} is already open); a .cut file holds "
                f"exactly one TESTSUITE -- concatenated files would "
                f"silently run only the last suite"
            )
        self.suite = MockTestSuite(name=m.group("name"), line=line_no)

    def _program(self, m: re.Match[str], line: str, line_no: int) -> None:
        suite = self.suite
        if suite is None:
            raise CutParseError(f"line {line_no}: PROGRAM before TESTSUITE")
        if suite.program_path is not None:
            raise CutParseError(
                f"line {line_no}: second PROGRAM line (first at line "
                f"{suite.program_line}); a suite tests exactly one program"
            )
        if (
            self.case is not None
            or self.in_before is not None
            or self.hook_steps
            or self.providers
            or self.before_all
            or self.before_each
        ):
            raise CutParseError(
                f"line {line_no}: PROGRAM must come right after the "
                f"TESTSUITE line, before any TESTCASE, hook or PROVIDER"
            )
        if not m.group("path").strip():
            raise CutParseError(f"line {line_no}: PROGRAM path is empty")
        suite.program_path = m.group("path")
        suite.program_line = line_no

    def _provider(self, m: re.Match[str], line: str, line_no: int) -> None:
        if self.suite is None:
            raise CutParseError(f"line {line_no}: PROVIDER before TESTSUITE")
        if self.in_before is not None:
            # Without this check, opening a PROVIDER while a BEFORE block is
            # still open (author forgot END-BEFORE) parsed cleanly here and
            # only failed later, misattributed to whatever TESTCASE line
            # eventually followed instead of naming the real culprit (audit
            # follow-up, DSL parser/generator verification pass).
            raise CutParseError(
                f"line {line_no}: PROVIDER inside {self.in_before} -- "
                f"missing {_hook_end(self.in_before)}"
            )
        self._close_provider()
        name = m.group("name")
        if name in self.providers:
            raise CutParseError(
                f"line {line_no}: duplicate PROVIDER {name!r} (first "
                f"declared at line {self.providers[name].line})"
            )
        self.current_provider = DataProvider(name=name, line=line_no)
        self.providers[name] = self.current_provider
        # Clear the current-testcase / current-mock-collection state: a
        # PROVIDER block is not part of any TESTCASE/BEFORE block, so
        # nothing should still be able to attach to whichever one was open
        # before this PROVIDER line. (_reject_inside_provider already blocks
        # every statement type that could observe this, but clearing it
        # here keeps the state honest regardless.)
        self.case = None
        self.mock_target = None
        self.mock_lines = {}

    def _header(self, m: re.Match[str], line: str, line_no: int) -> None:
        provider = self.current_provider
        if provider is None:
            raise CutParseError(f"line {line_no}: HEADER outside PROVIDER")
        if provider.header:
            raise CutParseError(
                f"line {line_no}: duplicate HEADER in PROVIDER {provider.name!r}"
            )
        provider.header = [field.strip() for field in m.group("fields").split(",")]

    def _provider_row(self, m: re.Match[str], line: str, line_no: int) -> None:
        provider = self.current_provider
        if provider is None:
            raise CutParseError(f"line {line_no}: ROW outside PROVIDER")
        if not provider.header:
            raise CutParseError(
                f"line {line_no}: ROW before HEADER in PROVIDER {provider.name!r}"
            )
        values = [v.strip() for v in _split_top_level(m.group("values"), ",")]
        if len(values) != len(provider.header):
            raise CutParseError(
                f"line {line_no}: ROW has {len(values)} value(s) but "
                f"PROVIDER {provider.name!r} HEADER has "
                f"{len(provider.header)} column(s)"
            )
        # A missing/blank entry (nothing at all between the commas, or a
        # trailing comma with nothing after it) strips down to "" and would
        # substitute into spliced COBOL as nothing -- e.g. `MOVE  TO F` or
        # `EXPECT ... TO BE ` -- which fails to compile with no .cut line
        # attribution. Fail closed here instead. A quoted empty string ("")
        # is a deliberate empty literal and is distinguishable: its quote
        # characters survive .strip(), so it is not caught by this check.
        for column, value in zip(provider.header, values, strict=True):
            _reject_unterminated_literal(value, line_no, f"ROW {column} value")
            if not value:
                raise CutParseError(
                    f"line {line_no}: ROW value for column {column!r} "
                    f"in PROVIDER {provider.name!r} is blank -- "
                    f"missing/blank row values are not allowed (use a "
                    f'quoted empty string "" if you intend an empty '
                    f"value)"
                )
        provider.rows.append(values)
        provider.row_lines.append(line_no)

    def _testcase(self, m: re.Match[str], line: str, line_no: int) -> None:
        suite = self.suite
        if suite is None:
            raise CutParseError(f"line {line_no}: TESTCASE before TESTSUITE")
        self._close_provider()
        if self.in_before is not None:
            raise CutParseError(
                f"line {line_no}: TESTCASE inside {self.in_before} -- "
                f"missing {_hook_end(self.in_before)}"
            )
        if not m.group("name").strip():
            # The driver's START marker would carry no name, which the
            # report cannot attribute (issue #308); nor could --case
            # select it.
            raise CutParseError(
                f"line {line_no}: TESTCASE name is empty -- give the "
                f"test case a non-blank quoted name"
            )
        tags = _testcase_tags(m, line_no)
        provider_name = m.group("provider")
        if provider_name is not None and provider_name not in self.providers:
            raise CutParseError(
                f"line {line_no}: TESTCASE {m.group('name')!r} uses "
                f"PROVIDER {provider_name!r}, which was never declared "
                f"-- declare a PROVIDER block before the TESTCASE that "
                f"uses it"
            )
        case = MockTestCase(name=m.group("name"), line=line_no, tags=tags)
        suite.test_cases.append(case)
        self.case = case
        self.case_provider = None
        if provider_name is not None:
            self.case_provider = self.providers[provider_name]
            self.pending_expansions.append((case, self.case_provider))
        self.seen_testcase = True
        self.mock_target = case.mocks
        self.mock_lines = {}

    def _hook(self, m: re.Match[str], line: str, line_no: int) -> None:
        hook = m.group("hook")
        if self.suite is None:
            raise CutParseError(f"line {line_no}: {hook} before TESTSUITE")
        if self.in_before is not None:
            raise CutParseError(
                f"line {line_no}: {hook} inside {self.in_before} -- "
                f"missing {_hook_end(self.in_before)}"
            )
        if self.seen_testcase:
            raise CutParseError(
                f"line {line_no}: {hook} must appear before the first TESTCASE"
            )
        if hook in self.hook_steps:
            raise CutParseError(
                f"line {line_no}: a second {hook} block -- a "
                f"TESTSUITE holds at most one"
            )
        self.hook_steps[hook] = []
        self.in_before = hook
        self.before_open_line = line_no
        self.mock_target = {
            "BEFORE-ALL": self.before_all,
            "BEFORE-EACH": self.before_each,
        }.get(hook)
        self.mock_lines = {}

    def _end_hook(self, m: re.Match[str], line: str, line_no: int) -> None:
        keyword = "END-BEFORE" if _END_BEFORE_RE.match(line) else "END-AFTER"
        if self.in_before is None:
            opener = (
                "BEFORE-EACH/BEFORE-ALL"
                if keyword == "END-BEFORE"
                else ("AFTER-EACH/AFTER-ALL")
            )
            raise CutParseError(f"line {line_no}: {keyword} without an open {opener}")
        if keyword != _hook_end(self.in_before):
            raise CutParseError(
                f"line {line_no}: {keyword} closing {self.in_before} -- "
                f"use {_hook_end(self.in_before)}"
            )
        self.in_before = None
        self.mock_target = None
        self.mock_lines = {}

    def _use_real(self, m: re.Match[str], line: str, line_no: int) -> None:
        if self.mock_target is None:
            if self.in_before is not None and self.in_before.startswith("AFTER"):
                raise CutParseError(
                    f"line {line_no}: USE REAL not allowed inside "
                    f"{self.in_before} (only MOVE and PERFORM are)"
                )
            raise CutParseError(
                f"line {line_no}: USE REAL outside TESTCASE/BEFORE-EACH/BEFORE-ALL"
            )
        if not m.group("key").strip():
            raise CutParseError(
                f"line {line_no}: empty USE REAL CALL key -- the quoted "
                f"key must name the program the CALL runs"
            )
        if not m.group("path").strip():
            raise CutParseError(
                f"line {line_no}: empty FROM path -- name the source "
                f"file of program {m.group('key')!r}"
            )
        self._open_mock(
            MockDirective(
                category=MockCategory.CALL,
                key=m.group("key").strip(),
                real_source=m.group("path").strip(),
                real_line=line_no,
            ),
            line_no,
        )

    def _use_real_file(self, m: re.Match[str], line: str, line_no: int) -> None:
        in_before, case = self.in_before, self.case
        if in_before is not None and in_before != "BEFORE-EACH":
            raise CutParseError(
                f"line {line_no}: USE REAL FILE not allowed inside "
                f"{in_before} (real files are staged per case: use "
                f"BEFORE-EACH or the TESTCASE)"
            )
        if in_before is None and case is None:
            raise CutParseError(
                f"line {line_no}: USE REAL FILE outside TESTCASE/BEFORE-EACH"
            )
        if in_before is None and case is not None and case.perform_target:
            raise CutParseError(
                f"line {line_no}: USE REAL FILE after a PERFORM -- declare "
                f"it with the case's mocks, before the first PERFORM"
            )
        real = RealFile(
            file=m.group("file").upper(),
            source=(m.group("path") or "").strip() or None,
            line=line_no,
        )
        if m.group("path") is not None and real.source is None:
            raise CutParseError(
                f"line {line_no}: empty FROM path -- name the file whose "
                f"records {real.file} starts with, or drop FROM"
            )
        assert in_before is not None or case is not None
        target = (
            self.before_each_real
            if in_before is not None or case is None
            else case.real_files
        )
        if any(r.file == real.file for r in target):
            raise CutParseError(f"line {line_no}: duplicate USE REAL FILE {real.file}")
        target.append(real)

    def _use_real_sql(self, m: re.Match[str], line: str, line_no: int) -> None:
        in_before, case = self.in_before, self.case
        if in_before is not None and in_before != "BEFORE-EACH":
            raise CutParseError(
                f"line {line_no}: USE REAL SQL not allowed inside "
                f"{in_before} (SQLite DB state is isolated per case: use "
                f"BEFORE-EACH or the TESTCASE)"
            )
        if in_before is None and case is None:
            raise CutParseError(
                f"line {line_no}: USE REAL SQL outside TESTCASE/BEFORE-EACH"
            )
        if in_before is None and case is not None and _has_performed(case):
            raise CutParseError(
                f"line {line_no}: USE REAL SQL after a PERFORM -- declare "
                f"it with the case's mocks, before the first PERFORM"
            )
        ddl = (m.group("ddl") or "").strip() or None
        seed = (m.group("seed") or "").strip() or None
        if m.group("ddl") is not None and ddl is None:
            raise CutParseError(f"line {line_no}: empty FROM path on USE REAL SQL")
        if m.group("seed") is not None and seed is None:
            raise CutParseError(f"line {line_no}: empty SEED path on USE REAL SQL")
        real_sql = RealSql(ddl=ddl, seed=seed, line=line_no)
        if in_before is not None:
            if self.before_each_real_sql is not None:
                raise CutParseError(f"line {line_no}: duplicate USE REAL SQL")
            self.before_each_real_sql = real_sql
        else:
            assert case is not None
            if case.real_sql is not None:
                raise CutParseError(f"line {line_no}: duplicate USE REAL SQL")
            case.real_sql = real_sql

    def _use_profile(self, m: re.Match[str], line: str, line_no: int) -> None:
        if self.suite is None:
            raise CutParseError(f"line {line_no}: USE PROFILE before TESTSUITE")
        if self.in_before is not None and self.in_before.startswith("AFTER"):
            raise CutParseError(
                f"line {line_no}: USE PROFILE not allowed inside {self.in_before}"
            )
        if self.case is not None and _has_performed(self.case):
            raise CutParseError(
                f"line {line_no}: USE PROFILE after a PERFORM -- declare it "
                "at suite level or before the first PERFORM"
            )
        name = m.group("name").strip()
        if not name:
            raise CutParseError(f"line {line_no}: empty USE PROFILE name")
        if name not in self.suite.profiles:
            self.suite.profiles.append(name)
            self.suite.profile_lines.append(line_no)

    def _file_check(self, m: re.Match[str], line: str, line_no: int) -> None:
        verb = m.group("verb").upper()
        how = m.group("how").upper()
        if (verb, how) not in (("EXPECT", "MATCHES"), ("SAVE", "TO")):
            raise CutParseError(
                f"line {line_no}: write EXPECT FILE <file> MATCHES "
                f'"<path>" or SAVE FILE <file> TO "<path>": {line!r}'
            )
        case = self.case
        if case is None:
            raise CutParseError(f"line {line_no}: {verb} FILE outside TESTCASE")
        if not m.group("path").strip():
            raise CutParseError(f"line {line_no}: empty {verb} FILE path")
        _reject_before_perform(case, f"{verb} FILE", line_no)
        case.file_checks.append(
            FileCheck(
                file=m.group("file").upper(),
                path=m.group("path").strip(),
                kind=verb,
                line=line_no,
            )
        )

    def _malformed_use_real(self, m: re.Match[str], line: str, line_no: int) -> None:
        raise CutParseError(
            f"line {line_no}: malformed USE REAL directive: {line!r} "
            f'(write USE REAL CALL "PROGRAM" FROM "path/to/PROGRAM.cbl"; '
            f"only static CALLs by literal can be real)"
        )

    def _mock_quoted(self, m: re.Match[str], line: str, line_no: int) -> None:
        if self.mock_target is None:
            _reject_mock_outside(self.in_before, line_no)
        if not m.group("key"):
            raise CutParseError(
                f"line {line_no}: empty MOCK {m.group('cat')} key -- "
                f"the quoted key must name what to mock"
            )
        category = _resolve_category(m.group("cat"))
        if m.group("rows") and category not in ROWS_CATEGORIES:
            raise CutParseError(
                f"line {line_no}: {_ROWS_SUPPORTED}, not MOCK {m.group('cat')}"
            )
        self._start_mock_body(category, m.group("key"), bool(m.group("rows")), line_no)

    def _mock_bare(self, m: re.Match[str], line: str, line_no: int) -> None:
        if self.mock_target is None:
            _reject_mock_outside(self.in_before, line_no)
        category = _resolve_category(m.group("cat"), bare_key=True)
        if m.group("rows") and category not in ROWS_CATEGORIES:
            raise CutParseError(
                f"line {line_no}: {_ROWS_SUPPORTED}, not MOCK {m.group('cat')}"
            )
        self._start_mock_body(
            category, _bare_key(m, category, line_no), bool(m.group("rows")), line_no
        )

    def _malformed_mock(self, m: re.Match[str], line: str, line_no: int) -> None:
        raise CutParseError(
            f"line {line_no}: malformed MOCK directive: {line!r} "
            f"(MQ/SQL/CICS/DLI take a quoted key; "
            f"{_BARE_CATS.replace('|', '/')} take a bare COBOL name; "
            f'CALL takes both -- quoted "X" for a static CALL, bare '
            f"WS-NAME for a dynamic CALL through that identifier)"
        )

    def _move(self, m: re.Match[str], line: str, line_no: int) -> None:
        _reject_sentence_period(m.group("value"), line_no, "MOVE")
        if self.case is None and self.in_before is not None:
            _reject_unbalanced_subscript(m.group("target"), line_no)
            self.hook_texts.append((line_no, line, self.in_before))
            self.hook_steps[self.in_before].append(
                HookStep(
                    kind="MOVE",
                    target=m.group("target"),
                    value=m.group("value"),
                    line=line_no,
                )
            )
            return
        case = self.case
        if case is None:
            raise CutParseError(f"line {line_no}: MOVE outside TESTCASE")
        _reject_unbalanced_subscript(m.group("target"), line_no)
        if case.perform_target:
            # A MOVE below a PERFORM sets up the case's next call: the
            # calls so far become steps (a multi-call case).
            _reject_after_assertions(case, "MOVE", line_no)
            _close_call(case, self.perform_lines.get(id(case), case.line))
        case.setup_moves.append((m.group("value"), m.group("target")))
        case.setup_move_lines.append(line_no)

    def _perform(self, m: re.Match[str], line: str, line_no: int) -> None:
        case = self.case
        if case is None and self.in_before is None:
            raise CutParseError(f"line {line_no}: PERFORM outside TESTCASE")
        for name in (m.group("target"), m.group("thru")):
            if name is not None and name.endswith("."):
                raise CutParseError(
                    f"line {line_no}: PERFORM {name!r} ends with a "
                    f"period -- drop it (a .cut PERFORM names a "
                    f"paragraph; it is not a COBOL sentence)"
                )
        thru = m.group("thru")
        target = _upper_cobol_name(m.group("target"))
        thru_name = _upper_cobol_name(thru) if thru else thru
        if case is None:
            assert self.in_before is not None
            self.hook_steps[self.in_before].append(
                HookStep(kind="PERFORM", target=target, thru=thru_name, line=line_no)
            )
            return
        if case.perform_target:
            _reject_after_assertions(case, "PERFORM", line_no)
            _close_call(case, self.perform_lines.get(id(case), case.line))
        self.perform_lines[id(case)] = line_no
        case.perform_target = target
        case.perform_thru = thru_name

    def _expect(self, m: re.Match[str], line: str, line_no: int) -> None:
        case = self.case
        if case is None:
            _reject_assertion_outside_case("EXPECT", self.in_before, line_no)
            return
        _reject_unbalanced_subscript(m.group("name"), line_no)
        _reject_dangling_phrase(m.group("value"), line_no, line)
        _reject_sentence_period(m.group("value"), line_no)
        _reject_before_perform(case, "EXPECT", line_no)
        if m.group("comparison") and m.group("value").strip().upper() in (
            "TRUE",
            "FALSE",
        ):
            # TO BE TRUE/FALSE tests a level-88 condition-name, which
            # has no order: `TO BE GREATER THAN TRUE` means nothing.
            raise CutParseError(
                f"line {line_no}: {m.group('value').strip()} can only "
                f"follow [NOT] TO BE (it tests a level-88 "
                f"condition-name): {line!r}"
            )
        case.expectations.append(
            ExpectDirective(
                data_name=m.group("name"),
                expected_value=m.group("value"),
                line=line_no,
                operator=_expect_operator(
                    m.group("negated") is not None, m.group("comparison")
                ),
            )
        )

    def _verify_case(self, line_no: int) -> MockTestCase | None:
        """The open TESTCASE for a VERIFY line (refusing one outside it)."""
        if self.case is None:
            _reject_assertion_outside_case("VERIFY", self.in_before, line_no)
            return None
        _reject_before_perform(self.case, "VERIFY", line_no)
        return self.case

    def _verify_branch(self, m: re.Match[str], line: str, line_no: int) -> None:
        if (case := self._verify_case(line_no)) is None:
            return
        case.verifications.append(
            _verify_directive(
                MockCategory.BRANCH,
                branch_key(m.group("key"), line_no),
                m.group("expectation"),
                line_no,
            )
        )

    def _verify_quoted(self, m: re.Match[str], line: str, line_no: int) -> None:
        if (case := self._verify_case(line_no)) is None:
            return
        case.verifications.append(
            _verify_directive(
                _resolve_category(m.group("cat")),
                m.group("key"),
                m.group("expectation"),
                line_no,
            )
        )

    def _verify_bare(self, m: re.Match[str], line: str, line_no: int) -> None:
        if (case := self._verify_case(line_no)) is None:
            return
        verify_category = _resolve_category(m.group("cat"), bare_key=True)
        case.verifications.append(
            _verify_directive(
                verify_category,
                _bare_key(m, verify_category, line_no),
                m.group("expectation"),
                line_no,
            )
        )

    # -- end of file ----------------------------------------------------

    def finish(self) -> MockTestSuite:
        self._close_provider()
        if self.in_mock is not None:
            raise CutParseError(
                f"line {self.in_mock_line}: unterminated MOCK "
                f"{self.in_mock.describe()}: "
                f"reached end of file with no END-MOCK"
            )
        if self.in_before is not None:
            raise CutParseError(
                f"line {self.before_open_line}: unterminated {self.in_before}: "
                f"reached end of file with no {_hook_end(self.in_before)}"
            )
        suite = self.suite
        if suite is None:
            raise CutParseError("no TESTSUITE found")
        for case in suite.test_cases:
            if case.steps and not case.perform_target:
                raise CutParseError(
                    f"line {case.setup_move_lines[-1]}: MOVE after the last "
                    f"PERFORM of TESTCASE {case.name!r} -- nothing runs after "
                    f"it, so drop it or add the PERFORM it sets up"
                )
        _reject_hook_placeholders(self.hook_texts, self.providers)
        self._attach_hooks(suite)
        if self.pending_expansions:
            suite.test_cases = _expand_providers(
                suite.test_cases, self.pending_expansions
            )
        return suite

    def _attach_hooks(self, suite: MockTestSuite) -> None:
        _apply_before_blocks(suite, self.before_all, self.before_each)
        suite.before_all_mocks = list(self.before_all)
        suite.before_each_mocks = list(self.before_each)
        for real_case in suite.test_cases:
            own = {r.file for r in real_case.real_files}
            real_case.real_files.extend(
                r for r in self.before_each_real if r.file not in own
            )
            if real_case.real_sql is None and self.before_each_real_sql is not None:
                real_case.real_sql = self.before_each_real_sql
        suite.before_all_steps = self.hook_steps.get("BEFORE-ALL", [])
        suite.before_each_steps = self.hook_steps.get("BEFORE-EACH", [])
        suite.after_each_steps = self.hook_steps.get("AFTER-EACH", [])
        suite.after_all_steps = self.hook_steps.get("AFTER-ALL", [])


_StatementHandler = Callable[[_CutParser, re.Match[str], str, int], None]
_BodyHandler = Callable[[_CutParser, MockDirective, re.Match[str], str, int], None]

# Top-level statements, tried in order; the first pattern that matches the
# line picks its handler. Order matters where patterns overlap: the
# well-formed USE REAL / MOCK forms come before their catch-all "malformed"
# entries.
_STATEMENTS: tuple[tuple[re.Pattern[str], _StatementHandler], ...] = (
    (_TESTSUITE_RE, _CutParser._testsuite),
    (PROGRAM_RE, _CutParser._program),
    (_PROVIDER_RE, _CutParser._provider),
    (_HEADER_RE, _CutParser._header),
    (_PROVIDER_ROW_RE, _CutParser._provider_row),
    (_TESTCASE_RE, _CutParser._testcase),
    (_HOOK_RE, _CutParser._hook),
    (_END_BEFORE_RE, _CutParser._end_hook),
    (_END_AFTER_RE, _CutParser._end_hook),
    (_USE_REAL_RE, _CutParser._use_real),
    (_USE_REAL_FILE_RE, _CutParser._use_real_file),
    (_USE_REAL_SQL_RE, _CutParser._use_real_sql),
    (_USE_PROFILE_RE, _CutParser._use_profile),
    (_FILE_CHECK_RE, _CutParser._file_check),
    (_USE_REAL_PREFIX_RE, _CutParser._malformed_use_real),
    (_MOCK_QUOTED_RE, _CutParser._mock_quoted),
    (_MOCK_BARE_RE, _CutParser._mock_bare),
    (_MOCK_PREFIX_RE, _CutParser._malformed_mock),
    (_MOVE_RE, _CutParser._move),
    (_PERFORM_RE, _CutParser._perform),
    (_EXPECT_RE, _CutParser._expect),
    (_VERIFY_BRANCH_RE, _CutParser._verify_branch),
    (_VERIFY_QUOTED_RE, _CutParser._verify_quoted),
    (_VERIFY_BARE_RE, _CutParser._verify_bare),
)

# Lines inside an open MOCK body, tried in order: (pattern, ROWS bodies only,
# handler). A line none of them matches is a ROWS row in a ROWS body and a
# verbatim COBOL line otherwise. FILE-STATUS IS comes before the ROWS-row
# fallback so it parses inside a READ ... ROWS body too (audit finding F19).
_MOCK_BODY_STATEMENTS: tuple[tuple[re.Pattern[str], bool, _BodyHandler], ...] = (
    (_END_MOCK_RE, False, _CutParser._end_mock),
    (_TERMINAL_RE, True, _CutParser._terminal),
    (_CICS_CONDITION_RE, False, _CutParser._cics_condition),
    (_CICS_CONDITION_PREFIX_RE, False, _CutParser._malformed_cics_condition),
    (_FILE_STATUS_RE, False, _CutParser._file_status),
    (_FILE_STATUS_PREFIX_RE, False, _CutParser._malformed_file_status),
    (_CAPTURE_RE, False, _CutParser._capture),
    (_CAPTURE_PREFIX_RE, False, _CutParser._malformed_capture),
    (_CSV_ROWS_RE, True, _CutParser._csv_rows),
)


def parse_cut(text: str) -> MockTestSuite:
    """Parse `.cut` text into a `MockTestSuite`, raising `CutParseError`
    (naming the .cut line) on anything malformed."""
    # A UTF-8 byte-order mark is an encoding artifact, not text (issue
    # #198): left in, it made line 1 an "unrecognized statement".
    text = text.removeprefix("\ufeff")
    parser = _CutParser()
    for line_no, raw_line in enumerate(split_source_lines(text), start=1):
        parser.feed(line_no, raw_line)
    return parser.finish()


def _recover_after_error(parser: _CutParser, raw_line: str) -> None:
    """Keep multi-error recovery from staying stuck inside a failed block."""
    stripped = strip_inline_comment(_plain_blanks(raw_line).strip(), rstrip=True)
    if (
        parser.current_provider is not None
        and _HEADER_RE.match(stripped) is None
        and _PROVIDER_ROW_RE.match(stripped) is None
    ):
        parser.current_provider = None
    if parser.in_mock is not None and _END_MOCK_RE.match(stripped) is not None:
        parser.in_mock = None
        parser.body_flow_error = None
    if parser.in_before is not None and (
        _END_BEFORE_RE.match(stripped) is not None
        or _END_AFTER_RE.match(stripped) is not None
        or _TESTCASE_RE.match(stripped) is not None
    ):
        parser.in_before = None
        parser.mock_target = None
        parser.mock_lines = {}


def parse_cut_all_errors(
    text: str,
) -> tuple[MockTestSuite | None, list[CutParseError]]:
    """Parse `.cut` text with multi-error recovery for `lint` / IDE tooling.

    Returns ``(suite, [])`` on a valid file, or ``(None, errors)`` containing
    every `CutParseError` discovered across the file.
    """
    text = text.removeprefix("\ufeff")
    parser = _CutParser()
    errors: list[CutParseError] = []
    for line_no, raw_line in enumerate(split_source_lines(text), start=1):
        try:
            parser.feed(line_no, raw_line)
        except CutParseError as exc:
            errors.append(exc)
            _recover_after_error(parser, raw_line)
    try:
        suite: MockTestSuite | None = parser.finish()
    except CutParseError as exc:
        errors.append(exc)
        suite = None
    return (None, errors) if errors else (suite, [])
