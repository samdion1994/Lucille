"""Source margins: the columns of each record the compiler reads.

Fixed-format mainframe members are usually compiled with the default
``MARGINS(2,72)``: column 1 is ANSI carriage control and columns 73-80 hold a
sequence number. Text outside the margins is not part of the program, so it is
blanked out here (replaced by spaces, never deleted) before lexing, which keeps
every offset, line and column unchanged.
"""

import re
from bisect import bisect_right
from functools import lru_cache
from typing import Literal, NamedTuple

from .lexer import Lexer, TokenType

#: The compiler's default margins for fixed-format source.
DEFAULT_MARGINS: tuple[int, int] = (2, 72)

#: ``margins`` argument: explicit ``(left, right)`` columns (1-based,
#: inclusive), ``None`` for the whole line, or ``"auto"`` to detect.
Margins = tuple[int, int] | Literal["auto"] | None

_CARRIAGE_CONTROL = frozenset(" 01-+")

#: A change tag or sequence field on its own: one word with a digit in it
#: (``CHG0001``, ``CR-00229``, ``V1.0042``, ``00010000``).
_TAG = re.compile(r"[A-Za-z0-9@#$_.\-]*[0-9][A-Za-z0-9@#$_.\-]*")

#: How many lines a margins warning names before it counts the rest.
_NAMED_LINES = 10

#: A ``*PROCESS`` / ``%PROCESS`` compiler-option statement: the ``*`` or
#: ``%`` in column 1, ``PROCESS`` after it or after blanks.
_PROCESS = re.compile(r"[*%] *PROCESS(?![A-Z0-9_@#$])", re.IGNORECASE)

#: The MARGINS compiler option (abbreviated MAR) and its arguments. Not
#: MARGINI, nor NOMARGINS (the compiler ignores NOMARGINS on a *PROCESS
#: statement).
_MARGINS_OPTION = re.compile(
    r"(?<![A-Z0-9_@#$])MAR(?:GINS)? *\(([^()]*)\)", re.IGNORECASE
)

#: Tokens that cannot start a statement: a word before one is part of the
#: statement it continues.
_CONTINUES = frozenset(
    {
        TokenType.NUMBER,
        TokenType.STRING_LITERAL,
        TokenType.SEMICOLON,
        TokenType.COLON,
        TokenType.LPAREN,
        TokenType.RPAREN,
        TokenType.COMMA,
        TokenType.UNKNOWN,
    }
)


def detect_margins(source: str) -> tuple[int, int] | None:
    """Return :data:`DEFAULT_MARGINS` when *source* looks sequence-numbered.

    It does when most (80%) non-blank records are numbered: they run past
    column 72 and hold at most eight printable characters after it (columns
    73-80). What the field holds does not matter -- the compiler ignores it,
    and change tags such as ``CR-00229`` or ``V1.0042`` are as common as
    digits. Free-form source with a few long lines does not qualify.

    It also does when only some records carry a tag (a fixed-80 member
    with its trailing blanks stripped, tagged on the changed lines only),
    provided that is clear: see :func:`_not_clearly_tagged`.

    A ``MARGINS(m,n)`` option on the ``*PROCESS`` statements the source
    starts with comes first: see :func:`_process_margins`.
    """
    return _analyse(source).margins


def margins_notes(source: str) -> list[str]:
    """What a parse with detected margins notes about them: a MARGINS option
    on a ``*PROCESS`` statement that is not valid, and why columns 73-80
    were read as code although some records hold what may be a change tag
    there (:func:`_tags_note`)."""
    analysis = _analyse(source)
    notes = [analysis.problem] if analysis.problem else []
    if analysis.margins is None and analysis.reason is not None:
        note = _tags_note(source, analysis.reason)
        if note:
            notes.append(note)
    return notes


def _tags_note(source: str, reason: str) -> str | None:
    """Why columns 73-80 of *source* were read as code although some
    records hold what may be a change tag or sequence field there: one word
    with a digit in it, starting in column 73 after a blank column 72, on a
    record no longer than 80 columns. None when no record does."""
    records = _records(source)
    tagged = [
        (number, body[72:])
        for number, body in records
        if 72 < len(body) <= 80 and body[71] == " " and _TAG.fullmatch(body[72:])
    ]
    if not tagged:
        return None
    lines = ", ".join(str(number) for number, _ in tagged[:_NAMED_LINES])
    if len(tagged) > _NAMED_LINES:
        lines += f" and {len(tagged) - _NAMED_LINES} more"
    return (
        f"columns 73-80 of line(s) {lines} may hold change tags or sequence "
        f"numbers (such as {tagged[0][1]!r}), but the source is not clearly "
        f"fixed-format ({reason}), so they were read as "
        "code and may hide statements; if it is fixed-format, parse it with "
        "margins 2,72 (--margins 2,72)"
    )


def _records(source: str) -> list[tuple[int, str]]:
    """The non-blank records of *source*: line number and text, trailing
    blanks (and a CR) stripped."""
    return [
        (number, record.rstrip("\r").rstrip())
        for number, record in enumerate(source.split("\n"), start=1)
        if record.strip()
    ]


def _numbered(body: str) -> bool:
    tail = body[72:]
    return bool(tail.strip()) and len(tail) <= 8 and tail.isprintable()


class _Analysis(NamedTuple):
    #: The margins to apply, None for the whole line.
    margins: tuple[int, int] | None
    #: Why the tags on only some records were not taken as such.
    reason: str | None = None
    #: Whether *margins* come from a ``*PROCESS`` statement.
    process: bool = False
    #: Why a MARGINS option on a ``*PROCESS`` statement was ignored.
    problem: str | None = None


@lru_cache(maxsize=4)
def _analyse(source: str) -> _Analysis:
    """The margins of *source* when none are given: those of a ``*PROCESS``
    statement, else detected (and why the tags on only some of its records
    were not taken as such, see :func:`_not_clearly_tagged`).

    Cached: one parse asks for the margins of the same source several
    times, and the tag check lexes the whole of it.
    """
    process, problem = _process_margins(source)
    if process is not None:
        return _Analysis(process, process=True, problem=problem)
    records = _records(source)
    if not records:
        return _Analysis(None, problem=problem)
    numbered = sum(1 for _, body in records if _numbered(body))
    if numbered * 5 >= len(records) * 4:
        return _Analysis(DEFAULT_MARGINS, problem=problem)
    reason = _not_clearly_tagged(records)
    if reason is None:
        return _Analysis(DEFAULT_MARGINS, problem=problem)
    return _Analysis(None, reason, problem=problem)


def _process_margins(source: str) -> tuple[tuple[int, int] | None, str | None]:
    """The margins set by a ``MARGINS(m,n)`` or ``MARGINS(m,n,c)`` option
    (abbreviated ``MAR``) on the ``*PROCESS`` / ``%PROCESS`` statements
    *source* starts with, and why one was ignored.

    The last valid option wins, as on the compiler's command line. Valid
    means ``1 <= m <= 100`` and ``m < n <= 200``, and the carriage-control
    column ``c``, if given, ``0`` (none) or outside ``m..n`` and at most
    200. ``c`` changes nothing here otherwise, as columns outside the
    margins are blanked anyway. ``NOMARGINS`` there is ignored, as by the
    compiler.
    """
    margins: tuple[int, int] | None = None
    problem: str | None = None
    for line, options in _process_statements(source):
        for match in _MARGINS_OPTION.finditer(options):
            parsed = _margins_arguments(match.group(1))
            if parsed is None:
                problem = (
                    f"the {match.group(0).strip()} option on the *PROCESS "
                    f"statement at line {line} is not MARGINS(m,n) with "
                    "1 <= m <= 100 and m < n <= 200 (and c, if given, 0 or "
                    "outside m..n, at most 200), so it was ignored"
                )
            else:
                margins = parsed
    return margins, problem


def _margins_arguments(arguments: str) -> tuple[int, int] | None:
    parts = [part.strip() for part in arguments.split(",")]
    control = parts.pop() if len(parts) == 3 else ""
    if len(parts) != 2 or not all(part.isdigit() for part in parts):
        return None
    left, right = int(parts[0]), int(parts[1])
    if not (1 <= left <= 100 and left < right <= 200):
        return None
    if control:
        column = int(control) if control.isdigit() else -1
        # 0 means no carriage-control column.
        if column != 0 and not (0 < column <= 200 and not left <= column <= right):
            return None
    return left, right


def _process_statements(source: str) -> list[tuple[int, str]]:
    """The ``*PROCESS`` statements *source* starts with (blank records
    between them allowed): the line each starts on and its options, up to
    its ``;`` and possibly over several records, with comments and strings
    blanked."""
    lines = source.split("\n")
    statements: list[tuple[int, str]] = []
    index = 0
    while index < len(lines):
        record = lines[index].rstrip("\r")
        if not record.strip():
            index += 1
            continue
        match = _PROCESS.match(record)
        if not match:
            break
        options, after = _process_options(lines, index, match.end())
        statements.append((index + 1, options))
        index = after
    return statements


def _scan_process_line(
    record: str,
    position: int,
    inside: str,
    paren_depth: int,
    out: list[str],
) -> tuple[bool, str, int]:
    """Scan one ``*PROCESS`` record; return ``(found_semicolon, inside, paren_depth)``."""
    while position < len(record):
        ch = record[position]
        if inside == "/*":
            if record.startswith("*/", position):
                inside = ""
                position += 1
        elif inside:
            # A doubled quote closes and reopens the string.
            inside = "" if ch == inside else inside
        elif record.startswith("/*", position):
            inside = "/*"
            position += 1
        elif ch in "'\"":
            inside = ch
        elif ch == ";":
            return True, inside, paren_depth
        else:
            if ch == "(":
                paren_depth += 1
            elif ch == ")" and paren_depth > 0:
                paren_depth -= 1
            out.append(ch)
        position += 1
        if inside:
            out.append(" ")
    return False, inside, paren_depth


def _strip_process_seq(record: str) -> str:
    """Strip a fixed-80 sequence number or change tag in columns 73-80."""
    body = record.rstrip()
    if 72 < len(body) <= 80 and body[71] == " " and _TAG.fullmatch(body[72:]):
        return body[:72]
    return record


def _process_options(lines: list[str], index: int, column: int) -> tuple[str, int]:
    """The options of the ``*PROCESS`` statement whose text starts at
    *column* of ``lines[index]``, comments and strings blanked, and the
    index of the line after the statement ends.

    A ``*PROCESS`` statement without a trailing ``;`` stops at end-of-line
    unless explicitly continued (a trailing comma, an unclosed parenthesis,
    or an open comment/string), so it never scans into subsequent PL/I code.
    """
    out: list[str] = []
    inside = ""  # "/*", a quote, or "" for option text
    paren_depth = 0
    while index < len(lines):
        record = _strip_process_seq(lines[index].rstrip("\r"))
        terminated, inside, paren_depth = _scan_process_line(
            record, column, inside, paren_depth, out
        )
        index += 1
        if terminated:
            return "".join(out), index
        continues = (
            bool(inside) or paren_depth > 0 or "".join(out).rstrip().endswith(",")
        )
        if not continues:
            return "".join(out), index
        out.append(" ")
        column = 0
    return "".join(out), index


def _not_clearly_tagged(records: list[tuple[int, str]]) -> str | None:
    """Why *records* are not clearly fixed-format source with a change tag
    or sequence field on some of them; None when they are.

    They are when no record holds a tab or runs past column 80, at least
    one runs past column 72, and every one that does has a blank column 72
    and, from column 73, one word with a digit in it that cannot be code:
    see :func:`_tag_may_be_code`. Then blanking columns 73-80 removes only
    those words, never code.
    """
    tagged: list[int] = []
    for index, (number, body) in enumerate(records):
        if "\t" in body:
            return f"line {number} holds a tab"
        if len(body) <= 72:
            continue
        if len(body) > 80:
            return f"line {number} runs past column 80"
        if body[71] != " " or not _TAG.fullmatch(body[72:]):
            return (
                f"line {number} has text past column 72 that is not one word "
                "with a digit in it starting in column 73"
            )
        tagged.append(index)
    if not tagged:
        return "no line has text past column 72"
    return _tag_may_be_code(records, tagged)


def _tag_may_be_code(records: list[tuple[int, str]], tagged: list[int]) -> str | None:
    """Why the word past column 72 of one of the *tagged* records (indexes
    into *records*) may be code; None when none may.

    Only columns 1-72 are lexed, so comments and strings are left out. A
    word may be code when the code uses it, or when it does not stand
    between two statements: the code before it (on its record or earlier)
    must end with ``;`` and the code after it must start with a name, a
    keyword or a ``%`` directive. A word after ``CALL``, ``=``, ``,`` or an
    operator, or followed by ``(``, ``=``, ``:``, ``.`` or an operator, may
    be an operand: ``CALL`` / ``ERR1`` / ``(RC);`` is a call to ``ERR1``.
    """
    tokens = Lexer("\n".join(body[:72] for _, body in records), warn=False).tokenize()
    tokens.pop()  # EOF
    words = {
        token.value.upper()
        for token in tokens
        if token.type in (TokenType.IDENTIFIER, TokenType.NUMBER)
    }
    lines = [token.line for token in tokens]
    for index in tagged:
        number, body = records[index]
        tag = body[72:]
        if tag.upper() in words:
            return f"{tag!r} on line {number} is also a word of the code"
        after = bisect_right(lines, index + 1)
        if after and tokens[after - 1].type is not TokenType.SEMICOLON:
            return (
                f"the code before {tag!r} on line {number} does not end with "
                f"';' but with {_shown(tokens[after - 1].value)}"
            )
        if after < len(tokens) and tokens[after].type in _CONTINUES:
            return (
                f"the code after {tag!r} on line {number} starts with "
                f"{_shown(tokens[after].value)}"
            )
    return None


def _shown(value: str) -> str:
    """*value* quoted for a message, cut to 20 characters: a string literal
    may run over many lines."""
    return repr(value) if len(value) <= 20 else repr(value[:20]) + "..."


def apply_margins(source: str, margins: Margins) -> str:
    """Blank out every column of *source* outside *margins*.

    A record that starts with ``*PROCESS`` or ``%PROCESS`` keeps column 1:
    those compiler-option statements must start there. With detected
    (``"auto"``) margins, column 1 is blanked only when it holds a
    carriage-control character (blank, ``0``, ``1``, ``-``, ``+``); margins
    a ``*PROCESS`` statement sets are applied as given.
    """
    if margins == "auto":
        analysis = _analyse(source)
        resolved = analysis.margins
        auto = not analysis.process
    else:
        resolved, auto = margins, False
    if not isinstance(resolved, tuple):
        return source
    left, right = resolved
    out: list[str] = []
    for record in source.split("\n"):
        cr = record.endswith("\r")
        body = record[:-1] if cr else record
        keep_first = bool(_PROCESS.match(body)) or (
            # Detected margins only blank column 1 when it holds an ANSI
            # carriage-control character: a member compiled with
            # MARGINS(1,72) may start code (or a /* comment) there.
            auto and body[:1] not in _CARRIAGE_CONTROL
        )
        start = 1 if keep_first else left
        chars = [
            ch if start <= col <= right else " " for col, ch in enumerate(body, start=1)
        ]
        out.append("".join(chars) + ("\r" if cr else ""))
    return "\n".join(out)
