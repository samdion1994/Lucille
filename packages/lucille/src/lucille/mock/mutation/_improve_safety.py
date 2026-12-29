"""Strict allowlist safety validation for AI-proposed ``.cut`` test cases.

Zero-trust defense-in-depth gates run *before* any candidate ``.cut`` block is
compiled or executed by GnuCOBOL:

- Candidate prefix & baseline immutability: ``cut_block`` must begin with
  ``TESTCASE "..."`` and leave every prior test case, hook, and suite header
  untouched (blocking directive grafting onto ``suite.test_cases[-2]``).
- Control-character & quote hygiene: reject ASCII/C1 control characters, ANSI
  escape sequences, Unicode bidi overrides, ``>>`` compiler directives, ``==``
  pseudo-text delimiters, and unterminated quoted literals.
- Strict COBOL identifier/subscript allowlist on every target, data-name,
  column, capture, and ``PERFORM`` slot (blocking ``COPY``/``REPLACE``
  preprocessor injection inside ``(...)`` subscripts).
- Strict single-value and ``EXPECT`` expression allowlists (blocking
  multi-statement smuggling in ``MOVE``/``EXPECT``/``ROWS``/``TERMINAL``).
- Strict statement allowlist in candidate-owned ``MOCK`` bodies, forbidding
  writes to ``UT-*`` harness fields other than ``UT-MOCK-STATUS``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from lucille.core.lines import split_source_lines
from lucille.mock._lines import strip_inline_comment
from lucille.mock.model import (
    FILE_OP_CATEGORIES,
    FLOW_CATEGORIES,
    REPORT_WRITER_CATEGORIES,
    HookStep,
    MockCategory,
    MockDirective,
    MockTestCase,
    MockTestSuite,
)

# -- Control characters, ANSI escapes, and Unicode bidi overrides -------------

_ANSI_CSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
_ANSI_OSC_RE = re.compile(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")
_BIDI_AND_CTRL_RE = re.compile(
    r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f"
    r"\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069\ufeff]"
)
_SINGLE_LINE_CTRL_RE = re.compile(
    r"[\x00-\x1f\x7f-\x9f\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069\ufeff]"
)

# -- Pre-parse & directive patterns -------------------------------------------

_TESTCASE_START_RE = re.compile(r'^TESTCASE\s+"', re.IGNORECASE)
_FORBIDDEN_DIRECTIVE_RE = re.compile(
    r"^\s*(?:TESTSUITE|PROGRAM|BEFORE-ALL|BEFORE-EACH|AFTER-EACH|AFTER-ALL"
    r"|USE\s+REAL|USE\s+PROFILE|EXPECT\s+FILE|SAVE\s+FILE|PROVIDER)\b"
    r"|\bFROM\s+CSV\b",
    re.IGNORECASE,
)


def _cobol_word(alternatives: str) -> str:
    return rf"(?<![A-Z0-9-])(?:{alternatives})(?![A-Z0-9-])"


# Defense-in-depth token sweep inside MOCK bodies (outside quoted literals).
_DANGEROUS_MOCK_TOKENS = (
    "CALL|CANCEL|EXEC|END-EXEC|OPEN|CLOSE|READ|WRITE|REWRITE|DELETE|START|UNLOCK"
    "|SORT|MERGE|RELEASE|RETURN|ACCEPT|DISPLAY|EXHIBIT|COPY|REPLACE|REPLACING"
    "|ENTRY|STOP|GOBACK|EXIT|GO|GOTO|INVOKE|SYSTEM|XML|JSON|ALTER|ALLOCATE"
    "|FREE|CHAIN|PERFORM|ENVIRONMENT|ADDRESS|DECLARATIVES|CBL|PROCESS|USE"
    "|TITLE|EJECT|BASIS|INSERT|SERVICE|INITIATE|GENERATE|TERMINATE|RAISE"
    "|RESUME|COMMIT|ROLLBACK|READY|RESET|TRACE|SEND|RECEIVE|ENABLE|DISABLE"
    "|PURGE|ENTER|WAIT|TRANSFORM|FUNCTION|ON|SIZE|ERROR|OVERFLOW|EXCEPTION"
)
_DANGEROUS_MOCK_TOKENS_RE = re.compile(
    _cobol_word(_DANGEROUS_MOCK_TOKENS), re.IGNORECASE
)
_END_TERMINATOR_RE = re.compile(
    r"(?<![A-Z0-9-])END-[A-Z0-9-]+(?![A-Z0-9-])", re.IGNORECASE
)

# COBOL reserved words / verbs never valid as a data-name or subscript atom.
_FORBIDDEN_IDENT_WORDS: frozenset[str] = frozenset(
    {
        "CALL",
        "CANCEL",
        "EXEC",
        "END-EXEC",
        "OPEN",
        "CLOSE",
        "READ",
        "WRITE",
        "REWRITE",
        "DELETE",
        "START",
        "UNLOCK",
        "SORT",
        "MERGE",
        "RELEASE",
        "RETURN",
        "ACCEPT",
        "DISPLAY",
        "EXHIBIT",
        "COPY",
        "REPLACE",
        "REPLACING",
        "ENTRY",
        "STOP",
        "GOBACK",
        "EXIT",
        "GO",
        "GOTO",
        "INVOKE",
        "SYSTEM",
        "XML",
        "JSON",
        "ALTER",
        "ALLOCATE",
        "FREE",
        "CHAIN",
        "PERFORM",
        "MOVE",
        "SET",
        "ADD",
        "SUBTRACT",
        "MULTIPLY",
        "DIVIDE",
        "COMPUTE",
        "INITIALIZE",
        "INSPECT",
        "STRING",
        "UNSTRING",
        "SEARCH",
        "EVALUATE",
        "WHEN",
        "END-EVALUATE",
        "IF",
        "THEN",
        "ELSE",
        "END-IF",
        "CONTINUE",
        "NEXT",
        "SENTENCE",
        "ENVIRONMENT",
        "ADDRESS",
        "PROCEDURE",
        "SECTION",
        "DIVISION",
        "PROGRAM-ID",
        "DECLARATIVES",
        "USE",
        "USING",
        "GIVING",
        "INTO",
        "FROM",
        "TO",
        "BY",
        "PROCEED",
        "PROCESSING",
        "SUPPRESS",
        "CBL",
        "PROCESS",
        "TITLE",
        "EJECT",
        "BASIS",
        "INSERT",
        "SERVICE",
        "INITIATE",
        "GENERATE",
        "TERMINATE",
        "RAISE",
        "RESUME",
        "COMMIT",
        "ROLLBACK",
        "READY",
        "RESET",
        "TRACE",
        "SEND",
        "RECEIVE",
        "ENABLE",
        "DISABLE",
        "PURGE",
        "ENTER",
        "WAIT",
        "TRANSFORM",
        "FUNCTION",
        "ON",
        "SIZE",
        "ERROR",
        "OVERFLOW",
        "EXCEPTION",
        "OF",
        "IN",
    }
)

# -- Strict COBOL identifier, literal, and expression patterns ----------------

# COBOL data-names may begin with digits (e.g. ``100-AMOUNT``) so long as they
# contain at least one letter; pure digit tokens remain numeric literals.
_IDENT = r"(?:[A-Za-z][A-Za-z0-9-]*|[0-9][0-9-]*[A-Za-z][A-Za-z0-9-]*)"
_PARA_WORD = r"[A-Za-z0-9][A-Za-z0-9-]*"

_QUALIFIED_IDENT_RE = re.compile(
    rf"^(?P<base>{_IDENT}(?:\s+(?:OF|IN)\s+{_IDENT})*)"
    rf"(?:\s*\((?P<sub>[^()]*)\))?$",
    re.IGNORECASE,
)
_QUALIFIED_PARA_RE = re.compile(
    rf"^{_PARA_WORD}(?:\s+(?:OF|IN)\s+{_PARA_WORD})*$",
    re.IGNORECASE,
)
_SUB_ATOM = rf"(?:{_IDENT}|\d+)"
_SUB_EXPR = rf"{_SUB_ATOM}(?:\s*[+-]\s*\d+)?"
_SUB_REFMOD_RE = re.compile(
    rf"^\s*{_SUB_EXPR}\s*:\s*(?:{_SUB_EXPR})?\s*$",
    re.IGNORECASE,
)
_SUB_LIST_RE = re.compile(
    rf"^\s*{_SUB_EXPR}(?:\s*(?:,\s*|\s+){_SUB_EXPR})*\s*$",
    re.IGNORECASE,
)
_WORD_TOKEN_RE = re.compile(_IDENT)

_QUOTED_LITERAL_RE = re.compile(
    r'^(?:(?:N?X|N|Z|G|H|B))?(?:"(?:[^"]|"")*"|\'(?:[^\']|\'\')*\')$',
    re.IGNORECASE,
)
# Accept both period and comma decimal separators (for ``DECIMAL-POINT IS COMMA``).
_UNSIGNED_NUM_PAT = r"(?:\d+(?:[.,]\d+)?|[.,]\d+)(?:[Ee][+-]?\d+)?"
_NUMERIC_LITERAL_RE = re.compile(rf"^[+-]?{_UNSIGNED_NUM_PAT}$")
_FIGURATIVE_VALUES: frozenset[str] = frozenset(
    {
        "ZERO",
        "ZEROS",
        "ZEROES",
        "SPACE",
        "SPACES",
        "HIGH-VALUE",
        "HIGH-VALUES",
        "LOW-VALUE",
        "LOW-VALUES",
        "QUOTE",
        "QUOTES",
        "NULL",
        "NULLS",
        "TRUE",
        "FALSE",
    }
)
_ALL_LITERAL_RE = re.compile(r"^ALL\s+(.+)$", re.IGNORECASE)
_LENGTH_OF_RE = re.compile(r"^LENGTH\s+OF\s+(.+)$", re.IGNORECASE)

_CLASS_CONDITION_RE = re.compile(
    r"^(?:NOT\s+)?(?:NUMERIC|ALPHABETIC|ALPHABETIC-LOWER|ALPHABETIC-UPPER"
    r"|POSITIVE|NEGATIVE|ZERO|ZEROS|ZEROES)$",
    re.IGNORECASE,
)
_LEADING_RELOP_RE = re.compile(
    r"^(?:NOT\s+)?(?:"
    r">=|<=|=|>|<"
    r"|IS\s+(?:NOT\s+)?(?:EQUAL(?:\s+TO)?"
    r"|GREATER(?:\s+THAN)?(?:\s+OR\s+EQUAL(?:\s+TO)?)?"
    r"|LESS(?:\s+THAN)?(?:\s+OR\s+EQUAL(?:\s+TO)?)?)"
    r"|EQUAL(?:\s+TO)?"
    r"|GREATER(?:\s+THAN)?(?:\s+OR\s+EQUAL(?:\s+TO)?)?"
    r"|LESS(?:\s+THAN)?(?:\s+OR\s+EQUAL(?:\s+TO)?)?"
    r")\s+(.+)$",
    re.IGNORECASE,
)

# Sentence-terminating / stray period outside numeric literals.
_STRAY_PERIOD_RE = re.compile(r"(?<!\d)\.(?!\d)|(?<=\d)\.(?!\d)")

# Statement-level patterns for allowlisted MOCK body statements.
_SIMPLE_ZERO_ARG_STMTS: frozenset[str] = frozenset(
    {"CONTINUE", "ELSE", "END-IF", "END-EVALUATE"}
)
_MOVE_PREFIX_RE = re.compile(r"^MOVE\s+(?P<body>.+)$", re.IGNORECASE)
_SET_STMT_RE = re.compile(
    r"^SET\s+(?P<targets>.+?)\s+TO\s+(?:TRUE|FALSE)$", re.IGNORECASE
)
_INIT_STMT_RE = re.compile(r"^INITIALIZE\s+(?P<targets>.+)$", re.IGNORECASE)
_ADD_TO_RE = re.compile(
    r"^ADD\s+(?P<vals>.+?)\s+TO\s+(?P<to_part>.+?)(?:\s+GIVING\s+(?P<giving>.+))?$",
    re.IGNORECASE,
)
_ADD_GIVING_RE = re.compile(
    r"^ADD\s+(?P<vals>.+?)\s+GIVING\s+(?P<giving>.+)$", re.IGNORECASE
)
_SUB_STMT_RE = re.compile(
    r"^SUBTRACT\s+(?P<vals>.+?)\s+FROM\s+(?P<from_part>.+?)"
    r"(?:\s+GIVING\s+(?P<giving>.+))?$",
    re.IGNORECASE,
)
_MUL_STMT_RE = re.compile(
    r"^MULTIPLY\s+(?P<val>.+?)\s+BY\s+(?P<by_part>.+?)"
    r"(?:\s+GIVING\s+(?P<giving>.+))?$",
    re.IGNORECASE,
)
_DIV_STMT_RE = re.compile(
    r"^DIVIDE\s+(?P<val>.+?)\s+(?P<prep>INTO|BY)\s+(?P<rhs>.+?)"
    r"(?:\s+GIVING\s+(?P<giving>.+?))?(?:\s+REMAINDER\s+(?P<rem>.+))?$",
    re.IGNORECASE,
)
_COMPUTE_STMT_RE = re.compile(
    r"^COMPUTE\s+(?P<targets>.+?)\s*=\s*(?P<expr>.+)$", re.IGNORECASE
)
_IF_STMT_RE = re.compile(r"^IF\s+(?P<cond>.+?)(?:\s+THEN)?$", re.IGNORECASE)
_EVAL_STMT_RE = re.compile(r"^EVALUATE\s+(?P<subj>.+)$", re.IGNORECASE)
_WHEN_STMT_RE = re.compile(r"^WHEN\s+(?P<branch>.+)$", re.IGNORECASE)

_TARGET_ITEM_RE = re.compile(
    rf"{_IDENT}(?:\s+(?:OF|IN)\s+{_IDENT})*(?:\s*\([^()]*\))?",
    re.IGNORECASE,
)
_VALUE_LIST_TOKEN_RE = re.compile(
    r'(?:(?:N?X|N|Z|G|H|B))?(?:"(?:[^"]|"")*"|\'(?:[^\']|\'\')*\')'
    rf"|[+-]?{_UNSIGNED_NUM_PAT}(?![A-Za-z0-9-]|[.,]\d)"
    rf"|{_IDENT}(?:\s+(?:OF|IN)\s+{_IDENT})*(?:\s*\([^()]*\))?"
    r"|,"
    r"|\S+",
    re.IGNORECASE,
)
_ARITH_TOKEN_RE = re.compile(
    r"\*\*|[+\-*/()]"
    rf"|{_UNSIGNED_NUM_PAT}(?![A-Za-z0-9-]|[.,]\d)"
    rf"|{_IDENT}(?:\s+(?:OF|IN)\s+{_IDENT})*(?:\s*\([^()]*\))?"
    r"|\S+",
    re.IGNORECASE,
)
_ARITH_BINARY_OPS: frozenset[str] = frozenset({"+", "-", "*", "/", "**"})

_WORD_RELOP_PAT = (
    r"(?:IS\s+)?(?:NOT\s+)?(?:"
    r"GREATER(?:\s+THAN)?\s+OR\s+EQUAL(?:\s+TO)?"
    r"|LESS(?:\s+THAN)?\s+OR\s+EQUAL(?:\s+TO)?"
    r"|GREATER\s+THAN|LESS\s+THAN|EQUAL\s+TO"
    r"|GREATER|LESS|EQUAL"
    r")"
)
_SYM_RELOP_PAT = r"(?:IS\s+)?(?:NOT\s+)?(?:>=|<=|=|>|<)"
_CLASS_PHRASE_PAT = (
    r"(?:IS\s+)?(?:NOT\s+)?(?:"
    r"NUMERIC|ALPHABETIC-LOWER|ALPHABETIC-UPPER|ALPHABETIC|POSITIVE|NEGATIVE"
    r")|IS\s+(?:NOT\s+)?(?:ZERO|ZEROS|ZEROES)"
)
_ALL_LIT_PAT = (
    r'ALL\s+(?:(?:(?:N?X|N|Z|G|H|B))?(?:"(?:[^"]|"")*"|\'(?:[^\']|\'\')*\')'
    r"|ZERO|ZEROS|ZEROES|SPACE|SPACES|HIGH-VALUES?|LOW-VALUES?|QUOTES?|NULLS?)"
)
_COND_ATOM_RE = re.compile(
    rf"(?P<ALL>{_ALL_LIT_PAT})(?![A-Za-z0-9-])"
    r'|(?P<LIT>(?:(?:N?X|N|Z|G|H|B))?(?:"(?:[^"]|"")*"|\'(?:[^\']|\'\')*\'))'
    rf"|(?P<WREL>{_WORD_RELOP_PAT})(?![A-Za-z0-9-])"
    rf"|(?P<SREL>{_SYM_RELOP_PAT})"
    rf"|(?P<CLASS>{_CLASS_PHRASE_PAT})(?![A-Za-z0-9-])"
    r"|(?P<CONJ>AND|OR)(?![A-Za-z0-9-])"
    r"|(?P<NOT>NOT)(?![A-Za-z0-9-])"
    r"|(?P<LP>\()|(?P<RP>\))"
    rf"|(?P<NUM>[+-]?{_UNSIGNED_NUM_PAT})(?![A-Za-z0-9-]|[.,]\d)"
    rf"|(?P<LEN>LENGTH\s+OF\s+{_IDENT}(?:\s+(?:OF|IN)\s+{_IDENT})*(?:\s*\([^()]*\))?)"
    rf"|(?P<IDENT>{_IDENT}(?:\s+(?:OF|IN)\s+{_IDENT})*(?:\s*\([^()]*\))?)"
    r"|(?P<BAD>\S+)",
    re.IGNORECASE,
)

_BARE_KEY_CATEGORIES = (
    FILE_OP_CATEGORIES
    | FLOW_CATEGORIES
    | REPORT_WRITER_CATEGORIES
    | frozenset({MockCategory.ACCEPT, MockCategory.DYNCALL})
)


# -- Hygiene helpers ----------------------------------------------------------


def has_forbidden_control_chars(text: str, *, allow_newlines: bool = True) -> bool:
    """True when *text* contains NUL, control chars, ANSI ESC, or bidi overrides."""
    pattern = _BIDI_AND_CTRL_RE if allow_newlines else _SINGLE_LINE_CTRL_RE
    return pattern.search(text) is not None


def sanitize_candidate_text(text: str) -> str:
    """Strip ANSI escape sequences, control chars, and bidi overrides for display."""
    cleaned = _ANSI_OSC_RE.sub("", _ANSI_CSI_RE.sub("", text))
    cleaned = cleaned.replace("\r", " ").replace("\n", " ").replace("\t", " ")
    cleaned = _SINGLE_LINE_CTRL_RE.sub("", cleaned)
    return " ".join(cleaned.split())


def strip_literals_and_comments_checked(text: str) -> tuple[str, bool]:
    """Strip ``*>`` inline comments, mask quoted literals, and report quote balance.

    Handles COBOL doubled-quote escapes (``""`` / ``''``) inside literals.
    Returns ``(masked_code, quotes_balanced)``.
    """
    out: list[str] = []
    quote: str | None = None
    idx = 0
    length = len(text)
    while idx < length:
        ch = text[idx]
        if quote is not None:
            if ch == quote:
                if idx + 1 < length and text[idx + 1] == quote:
                    out.append("  ")
                    idx += 2
                    continue
                quote = None
            out.append(" ")
            idx += 1
            continue
        if ch == "*" and idx + 1 < length and text[idx + 1] == ">":
            break
        if ch in ("'", '"'):
            quote = ch
            out.append(" ")
        else:
            out.append(ch)
        idx += 1
    return "".join(out).rstrip(), quote is None


def strip_literals_and_comments(text: str) -> str:
    """Strip ``*>`` inline comments and mask quoted literals with spaces."""
    return strip_literals_and_comments_checked(text)[0]


def _check_directive_and_pseudotext(cleaned: str, where: str) -> str | None:
    if ">>" in cleaned:
        return f"disallowed compiler directive '>>' in {where}"
    if "==" in cleaned:
        return f"disallowed pseudo-text delimiter '==' in {where}"
    return None


def _split_outside_quotes(text: str, keyword_pattern: str) -> list[str]:
    """Split *text* on *keyword_pattern* boundaries outside quoted literals."""
    kw_re = re.compile(keyword_pattern, re.IGNORECASE)
    parts: list[str] = []
    start = 0
    idx = 0
    length = len(text)
    quote: str | None = None
    while idx < length:
        ch = text[idx]
        if quote is not None:
            if ch == quote:
                if idx + 1 < length and text[idx + 1] == quote:
                    idx += 2
                    continue
                quote = None
            idx += 1
            continue
        if ch in ("'", '"'):
            quote = ch
            idx += 1
            continue
        match = kw_re.match(text, idx)
        if match is not None:
            parts.append(text[start:idx].strip())
            idx = match.end()
            start = idx
            continue
        idx += 1
    parts.append(text[start:].strip())
    return parts


# -- Pre-parse prefix & baseline immutability checks --------------------------


def check_cut_block_preparse(cut_block: str) -> str | None:
    """Validate raw candidate lines before parsing onto the cumulative suite."""
    if not cut_block:
        return "empty cut_block"
    if has_forbidden_control_chars(cut_block, allow_newlines=True):
        return "control characters or bidi overrides in cut_block"
    saw_first_line = False
    for line in split_source_lines(cut_block):
        cleaned, balanced = strip_literals_and_comments_checked(line)
        if not balanced:
            return f"unterminated quoted literal in candidate line: {line.strip()!r}"
        if (err := _check_directive_and_pseudotext(cleaned, "candidate")) is not None:
            return err
        if _FORBIDDEN_DIRECTIVE_RE.search(cleaned):
            return f"forbidden suite-level or host-I/O directive: {line.strip()!r}"
        stripped = line.strip()
        if not stripped or stripped.startswith("*>"):
            continue
        if not saw_first_line:
            saw_first_line = True
            if _TESTCASE_START_RE.match(stripped) is None:
                return 'candidate cut_block must start with TESTCASE "..."'
    if not saw_first_line:
        return "empty cut_block"
    return None


def check_baseline_suite_unchanged(
    suite: MockTestSuite, baseline: MockTestSuite
) -> str | None:
    """Verify appending the candidate left suite headers, hooks, and prior cases intact."""
    if (
        suite.name != baseline.name
        or suite.program_path != baseline.program_path
        or suite.profiles != baseline.profiles
        or suite.before_all_steps != baseline.before_all_steps
        or suite.before_each_steps != baseline.before_each_steps
        or suite.after_each_steps != baseline.after_each_steps
        or suite.after_all_steps != baseline.after_all_steps
        or suite.before_all_mocks != baseline.before_all_mocks
        or suite.before_each_mocks != baseline.before_each_mocks
        or suite.test_cases[:-1] != baseline.test_cases
    ):
        return "candidate modified existing suite or earlier TESTCASE"
    return None


# -- Strict identifier, target, and value allowlists --------------------------


def _is_forbidden_ident_word(word: str) -> bool:
    upper = word.upper()
    return upper in _FORBIDDEN_IDENT_WORDS or upper.startswith("END-")


def _check_subscript_expr(sub: str, raw_name: str, where: str) -> str | None:
    if _SUB_REFMOD_RE.fullmatch(sub) is None and _SUB_LIST_RE.fullmatch(sub) is None:
        return f"disallowed subscript {raw_name!r} in {where}"
    for word in _WORD_TOKEN_RE.findall(sub):
        if _is_forbidden_ident_word(word):
            return f"disallowed keyword {word.upper()!r} in subscript of {where}"
    return None


def check_data_name_safety(
    name: str,
    where: str,
    *,
    writable: bool = False,
    allow_capture_target: bool = False,
) -> str | None:
    """Validate a qualified COBOL data-name with optional simple subscript/refmod."""
    stripped = name.strip()
    if not stripped or has_forbidden_control_chars(stripped, allow_newlines=False):
        return f"invalid COBOL data-name {name!r} in {where}"
    match = _QUALIFIED_IDENT_RE.fullmatch(stripped)
    if match is None:
        return f"invalid COBOL data-name {name!r} in {where}"
    base_tokens = match.group("base").split()
    for word in base_tokens[::2]:
        if _is_forbidden_ident_word(word):
            return f"disallowed COBOL keyword {word.upper()!r} in {where}"
    if writable:
        primary = base_tokens[0].upper()
        if primary.startswith("UT-") and primary != "UT-MOCK-STATUS":
            if not (allow_capture_target and primary.startswith("UT-CAP-")):
                return f"disallowed write to harness field {primary!r} in {where}"
    sub = match.group("sub")
    if sub is not None:
        return _check_subscript_expr(sub, name, where)
    return None


def check_paragraph_name_safety(name: str, where: str) -> str | None:
    """Validate a PERFORM target/thru qualified COBOL paragraph or section name."""
    stripped = name.strip()
    if not stripped or has_forbidden_control_chars(stripped, allow_newlines=False):
        return f"invalid paragraph name {name!r} in {where}"
    if _QUALIFIED_PARA_RE.fullmatch(stripped) is None:
        return f"invalid paragraph name {name!r} in {where}"
    tokens = stripped.split()
    for word in tokens[::2]:
        upper = word.upper()
        if _is_forbidden_ident_word(word) or upper.startswith("UT-"):
            return f"disallowed paragraph name {name!r} in {where}"
    return None


def is_safe_single_value(value: str) -> bool:
    """True when *value* is a single safe literal, figurative, or COBOL data-name."""
    stripped = value.strip()
    if not stripped or has_forbidden_control_chars(stripped, allow_newlines=False):
        return False
    if (
        _QUOTED_LITERAL_RE.fullmatch(stripped) is not None
        or _NUMERIC_LITERAL_RE.fullmatch(stripped) is not None
        or stripped.upper() in _FIGURATIVE_VALUES
    ):
        return True
    all_match = _ALL_LITERAL_RE.fullmatch(stripped)
    if all_match is not None:
        inner = all_match.group(1).strip()
        return (
            _QUOTED_LITERAL_RE.fullmatch(inner) is not None
            or inner.upper() in _FIGURATIVE_VALUES
        )
    len_match = _LENGTH_OF_RE.fullmatch(stripped)
    if len_match is not None:
        return check_data_name_safety(len_match.group(1), "LENGTH OF") is None
    return check_data_name_safety(stripped, "value") is None


def check_value_expr_safety(value: str, where: str) -> str | None:
    """Restrict MOVE / ROWS / TERMINAL values to a single safe COBOL value."""
    cleaned, balanced = strip_literals_and_comments_checked(value)
    if not balanced:
        return f"unterminated quoted literal in {where}"
    if (err := _check_directive_and_pseudotext(cleaned, where)) is not None:
        return err
    if not is_safe_single_value(value):
        return f"disallowed value expression {value!r} in {where}"
    return None


def _is_safe_expect_segment(segment: str) -> bool:
    if not segment:
        return False
    if is_safe_single_value(segment) or _CLASS_CONDITION_RE.fullmatch(segment):
        return True
    rel_match = _LEADING_RELOP_RE.fullmatch(segment)
    if rel_match is not None:
        rhs = rel_match.group(1).strip()
        return (
            is_safe_single_value(rhs) or _CLASS_CONDITION_RE.fullmatch(rhs) is not None
        )
    return False


def check_expect_value_safety(value: str, where: str) -> str | None:
    """Restrict EXPECT value expressions to safe single values or safe comparisons."""
    stripped = value.strip()
    if not stripped or has_forbidden_control_chars(stripped, allow_newlines=False):
        return f"disallowed value expression {value!r} in {where}"
    cleaned, balanced = strip_literals_and_comments_checked(stripped)
    if not balanced:
        return f"unterminated quoted literal in {where}"
    if (err := _check_directive_and_pseudotext(cleaned, where)) is not None:
        return err
    segments = _split_outside_quotes(
        stripped, r"(?<![A-Za-z0-9-])(?:AND|OR)(?![A-Za-z0-9-])"
    )
    if all(_is_safe_expect_segment(seg) for seg in segments):
        return None
    return f"disallowed EXPECT expression {value!r} in {where}"


# -- Strict allowlist for MOCK body statements --------------------------------


def _check_target_list(
    text: str, where: str, *, allow_rounded: bool = False
) -> str | None:
    """Verify *text* consists solely of 1+ safe writable COBOL target data-names."""
    pos = 0
    found = 0
    length = len(text)
    while pos < length:
        while pos < length and text[pos] in " \t,":
            pos += 1
        if pos >= length:
            break
        match = _TARGET_ITEM_RE.match(text, pos)
        if match is None:
            return f"disallowed target {text[pos:]!r} in {where}"
        item = match.group(0)
        pos = match.end()
        if allow_rounded and item.upper() == "ROUNDED" and found > 0:
            continue
        if (err := check_data_name_safety(item, where, writable=True)) is not None:
            return err
        found += 1
    if found == 0:
        return f"missing target in {where}"
    return None


def _check_value_list(text: str, where: str) -> str | None:
    """Verify *text* consists solely of 1+ safe single COBOL values."""
    tokens = [t for t in _VALUE_LIST_TOKEN_RE.findall(text) if t != ","]
    if not tokens:
        return f"missing operand in {where}"
    idx = 0
    while idx < len(tokens):
        tok = tokens[idx]
        if tok.upper() == "ALL" and idx + 1 < len(tokens):
            combined = f"{tok} {tokens[idx + 1]}"
            if not is_safe_single_value(combined):
                return f"disallowed operand {combined!r} in {where}"
            idx += 2
            continue
        if not is_safe_single_value(tok):
            return f"disallowed operand {tok!r} in {where}"
        idx += 1
    return None


def _is_valid_arith_operand(tok: str, where: str) -> bool:
    return (
        _NUMERIC_LITERAL_RE.fullmatch(tok) is not None
        or check_data_name_safety(tok, where) is None
    )


def _check_arith_expr(expr: str, where: str) -> str | None:
    tokens = _ARITH_TOKEN_RE.findall(expr)
    if not tokens:
        return f"empty COMPUTE expression in {where}"
    expect_operand = True
    depth = 0
    for tok in tokens:
        if tok == "(":
            if not expect_operand:
                return f"unexpected '(' in COMPUTE expression in {where}"
            depth += 1
        elif tok == ")":
            if expect_operand or depth == 0:
                return f"unexpected ')' in COMPUTE expression in {where}"
            depth -= 1
        elif tok in _ARITH_BINARY_OPS:
            if expect_operand and tok not in ("+", "-"):
                return f"unexpected operator {tok!r} in COMPUTE expression in {where}"
            expect_operand = True
        elif not expect_operand or not _is_valid_arith_operand(tok, where):
            return f"disallowed COMPUTE token {tok!r} in {where}"
        else:
            expect_operand = False
    if expect_operand or depth != 0:
        return f"incomplete COMPUTE expression in {where}"
    return None


@dataclass
class _CondState:
    expect_term: bool = True
    after_rel: bool = False
    can_rel: bool = False
    allow_abbrev: bool = False
    depth: int = 0

    def _can_take_rel_or_class(self) -> bool:
        if self.after_rel:
            return False
        return self.allow_abbrev if self.expect_term else self.can_rel

    def step_paren(self, kind: str) -> bool:
        if kind == "LP":
            if not self.expect_term or self.after_rel:
                return False
            self.depth += 1
            self.allow_abbrev = False
            return True
        if self.expect_term or self.after_rel or self.depth == 0:
            return False
        self.depth -= 1
        self.can_rel = False
        return True

    def step_op(self, kind: str) -> bool:
        if kind == "CONJ":
            if self.expect_term or self.after_rel:
                return False
            self.expect_term = True
            self.can_rel = False
            self.allow_abbrev = True
            return True
        if kind == "NOT":
            return self.expect_term and not self.after_rel
        if not self._can_take_rel_or_class():
            return False
        self.can_rel = False
        self.allow_abbrev = False
        if kind in ("WREL", "SREL"):
            self.expect_term = True
            self.after_rel = True
        else:
            self.expect_term = False
        return True

    def step_value(self) -> bool:
        if not self.expect_term:
            return False
        was_rel = self.after_rel
        self.expect_term = False
        self.after_rel = False
        self.can_rel = not was_rel
        self.allow_abbrev = False
        return True


def _check_cond_token(state: _CondState, kind: str, tok: str) -> bool:
    if kind == "BAD":
        return False
    if kind in ("LP", "RP"):
        return state.step_paren(kind)
    if kind in ("CONJ", "NOT", "WREL", "SREL", "CLASS"):
        return state.step_op(kind)
    return is_safe_single_value(tok) and state.step_value()


def _check_safe_condition(cond: str, where: str) -> str | None:
    matches = list(_COND_ATOM_RE.finditer(cond))
    if not matches:
        return f"empty condition in {where}"
    state = _CondState()
    for match in matches:
        kind = match.lastgroup
        assert kind is not None
        tok = match.group(0)
        if not _check_cond_token(state, kind, tok):
            return f"disallowed condition token {tok!r} in {where}"
    if state.expect_term or state.after_rel or state.depth != 0:
        return f"incomplete condition in {where}"
    return None


def _check_add_stmt(code: str, where: str) -> str | None:
    if (m := _ADD_TO_RE.fullmatch(code)) is not None:
        if (err := _check_value_list(m.group("vals"), where)) is not None:
            return err
        if m.group("giving"):
            return _check_value_list(m.group("to_part"), where) or _check_target_list(
                m.group("giving"), where, allow_rounded=True
            )
        return _check_target_list(m.group("to_part"), where, allow_rounded=True)
    if (m := _ADD_GIVING_RE.fullmatch(code)) is not None:
        return _check_value_list(m.group("vals"), where) or _check_target_list(
            m.group("giving"), where, allow_rounded=True
        )
    return f"disallowed ADD form {code!r} in {where}"


def _check_sub_or_mul_stmt(code: str, verb: str, where: str) -> str | None:
    if verb == "SUBTRACT":
        m = _SUB_STMT_RE.fullmatch(code)
        if m is None:
            return f"disallowed SUBTRACT form {code!r} in {where}"
        if (err := _check_value_list(m.group("vals"), where)) is not None:
            return err
        if m.group("giving"):
            return _check_value_list(m.group("from_part"), where) or _check_target_list(
                m.group("giving"), where, allow_rounded=True
            )
        return _check_target_list(m.group("from_part"), where, allow_rounded=True)
    m = _MUL_STMT_RE.fullmatch(code)
    if m is None:
        return f"disallowed MULTIPLY form {code!r} in {where}"
    if not is_safe_single_value(m.group("val")):
        return f"disallowed MULTIPLY operand {m.group('val')!r} in {where}"
    if m.group("giving"):
        if not is_safe_single_value(m.group("by_part")):
            return f"disallowed MULTIPLY operand {m.group('by_part')!r} in {where}"
        return _check_target_list(m.group("giving"), where, allow_rounded=True)
    return _check_target_list(m.group("by_part"), where, allow_rounded=True)


def _check_divide_stmt(code: str, where: str) -> str | None:
    m = _DIV_STMT_RE.fullmatch(code)
    if m is None:
        return f"disallowed DIVIDE form {code!r} in {where}"
    if not is_safe_single_value(m.group("val")):
        return f"disallowed DIVIDE operand {m.group('val')!r} in {where}"
    giving = m.group("giving")
    if m.group("prep").upper() == "BY" and not giving:
        return f"disallowed DIVIDE BY without GIVING in {where}"
    if giving:
        if not is_safe_single_value(m.group("rhs")):
            return f"disallowed DIVIDE operand {m.group('rhs')!r} in {where}"
        if (err := _check_target_list(giving, where, allow_rounded=True)) is not None:
            return err
    elif (
        err := _check_target_list(m.group("rhs"), where, allow_rounded=True)
    ) is not None:
        return err
    if m.group("rem"):
        return check_data_name_safety(m.group("rem"), where, writable=True)
    return None


def _check_when_branch(branch: str, where: str) -> str | None:
    if branch.upper() == "OTHER":
        return None
    for part in _split_outside_quotes(branch, r"(?<![A-Za-z0-9-])ALSO(?![A-Za-z0-9-])"):
        if part.upper() == "ANY" or is_safe_single_value(part):
            continue
        thru_parts = _split_outside_quotes(
            part, r"(?<![A-Za-z0-9-])(?:THRU|THROUGH)(?![A-Za-z0-9-])"
        )
        if len(thru_parts) == 2 and all(is_safe_single_value(p) for p in thru_parts):
            continue
        if _check_safe_condition(part, where) is not None:
            return f"disallowed WHEN branch {part!r} in {where}"
    return None


def _check_move_stmt(code: str, where: str) -> str | None:
    m = _MOVE_PREFIX_RE.fullmatch(code)
    if m is None:
        return f"disallowed MOVE statement {code!r} in {where}"
    parts = _split_outside_quotes(m.group("body"), r"\s+TO\s+")
    if len(parts) != 2 or not is_safe_single_value(parts[0]):
        return f"disallowed MOVE statement {code!r} in {where}"
    return _check_target_list(parts[1], where)


def _check_set_stmt(code: str, where: str) -> str | None:
    m = _SET_STMT_RE.fullmatch(code)
    if m is None:
        return f"disallowed SET statement {code!r} in {where}"
    return _check_target_list(m.group("targets"), where)


def _check_init_stmt(code: str, where: str) -> str | None:
    m = _INIT_STMT_RE.fullmatch(code)
    if m is None:
        return f"disallowed INITIALIZE statement {code!r} in {where}"
    return _check_target_list(m.group("targets"), where)


def _check_subtract_stmt(code: str, where: str) -> str | None:
    return _check_sub_or_mul_stmt(code, "SUBTRACT", where)


def _check_multiply_stmt(code: str, where: str) -> str | None:
    return _check_sub_or_mul_stmt(code, "MULTIPLY", where)


def _check_compute_stmt(code: str, where: str) -> str | None:
    m = _COMPUTE_STMT_RE.fullmatch(code)
    if m is None:
        return f"disallowed COMPUTE statement {code!r} in {where}"
    return _check_target_list(
        m.group("targets"), where, allow_rounded=True
    ) or _check_arith_expr(m.group("expr"), where)


def _check_if_stmt(code: str, where: str) -> str | None:
    m = _IF_STMT_RE.fullmatch(code)
    if m is None:
        return f"disallowed IF statement {code!r} in {where}"
    return _check_safe_condition(m.group("cond"), where)


def _check_evaluate_stmt(code: str, where: str) -> str | None:
    m = _EVAL_STMT_RE.fullmatch(code)
    if m is None:
        return f"disallowed EVALUATE statement {code!r} in {where}"
    parts = _split_outside_quotes(
        m.group("subj"), r"(?<![A-Za-z0-9-])ALSO(?![A-Za-z0-9-])"
    )
    if not all(is_safe_single_value(p) for p in parts):
        return f"disallowed EVALUATE subject {m.group('subj')!r} in {where}"
    return None


def _check_when_stmt(code: str, where: str) -> str | None:
    m = _WHEN_STMT_RE.fullmatch(code)
    if m is None:
        return f"disallowed WHEN statement {code!r} in {where}"
    return _check_when_branch(m.group("branch"), where)


_MOCK_STMT_VALIDATORS = {
    "MOVE": _check_move_stmt,
    "SET": _check_set_stmt,
    "INITIALIZE": _check_init_stmt,
    "ADD": _check_add_stmt,
    "SUBTRACT": _check_subtract_stmt,
    "MULTIPLY": _check_multiply_stmt,
    "DIVIDE": _check_divide_stmt,
    "COMPUTE": _check_compute_stmt,
    "IF": _check_if_stmt,
    "EVALUATE": _check_evaluate_stmt,
    "WHEN": _check_when_stmt,
}


def _check_mock_statement(code: str, verb: str, where: str) -> str | None:
    if verb in _SIMPLE_ZERO_ARG_STMTS:
        if code.upper() == verb:
            return None
        return f"disallowed trailing tokens after {verb} in {where}"
    validator = _MOCK_STMT_VALIDATORS.get(verb)
    if validator is None:
        return f"disallowed COBOL statement {verb!r} in {where}"
    return validator(code, where)


def _advance_if_nesting(
    verb: str, stack: list[tuple[str, bool]], where: str
) -> str | None:
    if verb == "IF":
        stack.append(("IF", False))
        return None
    if verb == "ELSE":
        if not stack or stack[-1][0] != "IF" or stack[-1][1]:
            return f"unmatched ELSE in {where}"
        stack[-1] = ("IF", True)
        return None
    if not stack or stack[-1][0] != "IF":
        return f"unmatched END-IF in {where}"
    stack.pop()
    return None


def _advance_eval_nesting(
    verb: str, stack: list[tuple[str, bool]], where: str
) -> str | None:
    if verb == "EVALUATE":
        stack.append(("EVALUATE", False))
        return None
    if verb == "WHEN":
        if not stack or stack[-1][0] != "EVALUATE":
            return f"unmatched WHEN outside EVALUATE in {where}"
        stack[-1] = ("EVALUATE", True)
        return None
    if not stack or stack[-1][0] != "EVALUATE":
        return f"unmatched END-EVALUATE in {where}"
    stack.pop()
    return None


def _advance_mock_nesting(
    verb: str, stack: list[tuple[str, bool]], where: str
) -> str | None:
    if verb in ("IF", "ELSE", "END-IF"):
        return _advance_if_nesting(verb, stack, where)
    if verb in ("EVALUATE", "WHEN", "END-EVALUATE"):
        return _advance_eval_nesting(verb, stack, where)
    return None


def _check_mock_body_line(line: str, where: str) -> tuple[str | None, str | None]:
    if has_forbidden_control_chars(line, allow_newlines=True):
        return None, f"control characters in {where}"
    cleaned, balanced = strip_literals_and_comments_checked(line)
    if not balanced:
        return None, f"unterminated quoted literal in {where}"
    if (err := _check_directive_and_pseudotext(cleaned, where)) is not None:
        return None, err
    code = strip_inline_comment(line, rstrip=True).strip()
    if not code:
        return None, None
    cleaned_code = cleaned.strip()
    if code.endswith("."):
        code = code[:-1].rstrip()
        if cleaned_code.endswith("."):
            cleaned_code = cleaned_code[:-1].rstrip()
    if _STRAY_PERIOD_RE.search(cleaned_code) is not None:
        return None, f"disallowed sentence period in {where}"
    if (match := _DANGEROUS_MOCK_TOKENS_RE.search(cleaned_code)) is not None:
        return None, f"disallowed COBOL keyword {match.group(0).upper()!r} in {where}"
    if (
        cleaned_code.upper() not in ("END-IF", "END-EVALUATE")
        and _END_TERMINATOR_RE.search(cleaned_code) is not None
    ):
        return None, f"disallowed scope terminator in {where}"
    verb = code.split(None, 1)[0].upper()
    return verb, _check_mock_statement(code, verb, where)


# -- Top-level directive and AST safety entry points --------------------------


def _check_mock_key_safety(mock: MockDirective) -> str | None:
    if has_forbidden_control_chars(mock.key, allow_newlines=False):
        return f"control characters in MOCK key {mock.key!r}"
    if mock.category not in _BARE_KEY_CATEGORIES:
        return None
    for token in mock.key.split():
        if not re.fullmatch(_PARA_WORD, token) or token.upper() in {
            "COPY",
            "REPLACE",
            "CALL",
            "EXEC",
        }:
            return f"disallowed MOCK key {mock.key!r}"
    return None


def _check_mock_body_lines(lines: list[str], where: str) -> str | None:
    nesting: list[tuple[str, bool]] = []
    for line in lines:
        verb, err = _check_mock_body_line(line, where)
        if err is not None:
            return err
        if verb is not None and (
            nest_err := _advance_mock_nesting(verb, nesting, where)
        ):
            return nest_err
    if nesting:
        return f"unclosed {nesting[-1][0]} block in {where}"
    return None


def check_mock_directive_safety(mock: MockDirective) -> str | None:
    """Validate one candidate-owned MOCK directive against host I/O & injection."""
    if mock.is_real or mock.real_file or mock.real_sql or mock.real_cics:
        return f"disallowed real-execution mock directive {mock.describe()!r}"
    if mock.csv_rows:
        return f"disallowed FROM CSV in mock directive {mock.describe()!r}"
    if (err := _check_mock_key_safety(mock)) is not None:
        return err
    where_body = f"MOCK {mock.describe()} body"
    if (err := _check_mock_body_lines(mock.body_lines, where_body)) is not None:
        return err
    where_rows = f"MOCK {mock.describe()} ROWS"
    rows_to_check = [
        *(mock.rows or ()),
        *((mock.terminal_row,) if mock.terminal_row else ()),
    ]
    for row in rows_to_check:
        for col, val in row:
            if (
                err := check_data_name_safety(col, where_rows, writable=True)
            ) is not None:
                return err
            if (err := check_value_expr_safety(val, where_rows)) is not None:
                return err
    for _arg_idx, target in mock.captures:
        if (
            err := check_data_name_safety(
                target,
                f"MOCK {mock.describe()} CAPTURE",
                writable=True,
                allow_capture_target=True,
            )
        ) is not None:
            return err
    return None


def _check_single_step(step: HookStep) -> str | None:
    if step.kind == "MOVE":
        return check_data_name_safety(
            step.target, "MOVE step", writable=True
        ) or check_value_expr_safety(step.value, "MOVE step")
    if step.kind == "PERFORM":
        if err := check_paragraph_name_safety(step.target, "PERFORM step"):
            return err
        if step.thru:
            return check_paragraph_name_safety(step.thru, "PERFORM THRU step")
    return None


def _check_case_steps_and_moves(new_case: MockTestCase) -> str | None:
    if new_case.perform_target and (
        err := check_paragraph_name_safety(new_case.perform_target, "PERFORM")
    ):
        return err
    if new_case.perform_thru and (
        err := check_paragraph_name_safety(new_case.perform_thru, "PERFORM THRU")
    ):
        return err
    for val, target in new_case.setup_moves:
        if err := check_data_name_safety(target, "MOVE setup", writable=True):
            return err
        if err := check_value_expr_safety(val, "MOVE setup"):
            return err
    for step in new_case.steps:
        if err := _check_single_step(step):
            return err
    return None


def check_case_ast_safety(
    suite: MockTestSuite,
    new_case: MockTestCase,
    baseline_profiles: tuple[str, ...],
    *,
    baseline_suite: MockTestSuite | None = None,
) -> str | None:
    """Post-parse AST safety gate blocking host I/O and verbatim COBOL injection."""
    if tuple(suite.profiles) != baseline_profiles:
        return "candidate must not add USE PROFILE directives"
    if baseline_suite is not None and (
        err := check_baseline_suite_unchanged(suite, baseline_suite)
    ):
        return err
    if has_forbidden_control_chars(new_case.name, allow_newlines=False):
        return (
            f"control characters or bidi overrides in TESTCASE name {new_case.name!r}"
        )
    if (
        new_case.file_checks
        or new_case.real_files
        or new_case.real_sql is not None
        or new_case.real_cics
        or new_case.real_ims
    ):
        return "candidate must not declare USE REAL or EXPECT/SAVE FILE directives"
    inherited = {id(m) for m in suite.before_each_mocks} | {
        id(m) for m in suite.before_all_mocks
    }
    for mock in new_case.mocks:
        if id(mock) in inherited:
            continue
        if (err := check_mock_directive_safety(mock)) is not None:
            return err
    if (err := _check_case_steps_and_moves(new_case)) is not None:
        return err
    for exp in new_case.expectations:
        if (err := check_data_name_safety(exp.data_name, "EXPECT")) is not None:
            return err
        if (err := check_expect_value_safety(exp.expected_value, "EXPECT")) is not None:
            return err
    return None
