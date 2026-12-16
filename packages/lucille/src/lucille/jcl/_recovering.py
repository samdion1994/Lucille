"""Statement-level recovery: read a job past the statements the parser rejects.

:func:`~lucille.jcl.parser.parse_jcl` stops at the first statement it cannot
read, which would cost every other step of the job.  :func:`recover` turns
that statement into comments (so every line keeps its number; a rejected
EXEC takes its step's DDs along) and parses again, until the job reads or the error cannot be pinned on one line.  It
restarts the parse rather than skipping inside the parse loop, so a statement
the builder had half applied when it raised leaves nothing behind.

:func:`parse_jcl_recovering` is the public form (``lucille.jcl.api``), and
:func:`~lucille.jcl.deck.parse_deck` uses :func:`recover` for
``ErrorRecoveryMode.COLLECT_ALL``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from ._statement_parser import _STATEMENT_TYPES
from .errors import JCLParseError
from .utils import split_source_lines

if TYPE_CHECKING:  # pragma: no cover - typing only
    from .model import Job

#: How many statements one job may lose before it counts as unreadable.
DEFAULT_MAX_SKIPPED = 50

#: What each record of a skipped statement becomes: a comment.
_SKIPPED = "//*"

#: Statements that end a step: a skipped EXEC's records stop at one.
_STEP_ENDS = frozenset(
    {"EXEC", "JOB", "PROC", "PEND", "IF", "THEN", "ELSE", "ENDIF", "NULL", "XMIT"}
)

#: Job-level statements that may sit among a step's DDs: a skipped step
#: leaves them in place (a SET's symbols still reach the later steps).
_KEPT_IN_SKIPPED_STEP = frozenset({"SET", "EXPORT", "COMMAND", "JCLLIB"})


@dataclass(frozen=True)
class SkippedStatement:
    """A statement the parser rejected and :func:`recover` commented out."""

    #: 1-based line of the statement's first record in the parsed text.
    line: int
    #: The parser's message, without its ``Line N:`` prefix.
    message: str
    #: The error the parser raised (``str()`` of it has the ``Line N:``).
    error: Exception = field(compare=False, repr=False)


def _line_of(error: Exception) -> int:
    return getattr(error, "line_number", 0) or 0


def message_of(error: Exception) -> str:
    """The parser's message for *error*, without its ``Line N:`` prefix."""
    return getattr(error, "message", None) or str(error)


def recover(
    text: str, max_skipped: int = DEFAULT_MAX_SKIPPED, **options: Any
) -> tuple[Job | None, list[SkippedStatement], Exception | None]:
    """Parse *text* with :func:`~lucille.jcl.parser.parse_jcl` (*options* go
    to it), commenting out each statement it rejects.

    Returns ``(job, skipped, None)`` once the job reads, or ``(None,
    skipped, error)`` when *error* names no line of *text*, names a line
    already skipped, or would be rejection number ``max_skipped + 1``.  A
    rejected EXEC takes the rest of its step with it (its DDs, OUTPUT, CNTL
    and unresolved INCLUDE statements), each a skip of its own that does not
    count toward *max_skipped*: read as part of the step before, its DDs
    would tie their datasets to the wrong program.

    Raises:
        TypeError: *options* ask for ``enable_profiling`` (the parse would
            return a tuple, not a job).
    """
    from .parser import parse_jcl

    if options.get("enable_profiling"):
        raise TypeError("statement recovery does not take enable_profiling")
    lines: list[str] | None = None
    # the in-stream data records, found once in the text as written: a
    # skip comments statements out and never moves a record, and scanning
    # the whole text again per rejected statement doubled each retry (#197)
    data: set[int] = set()
    skipped: list[SkippedStatement] = []
    rejected = 0
    while True:
        source = text if lines is None else "\n".join(lines)
        try:
            return parse_jcl(source, **options), skipped, None
        except (JCLParseError, ValueError) as exc:
            if lines is None:
                lines = split_source_lines(text)
                data = _data_indices(lines)
            number = _line_of(exc)
            bad = not 0 < number <= len(lines) or lines[number - 1] == _SKIPPED
            if bad or rejected >= max_skipped:
                return None, skipped, exc
            rejected += 1
            skipped.append(SkippedStatement(number, message_of(exc), exc))
            skipped += _skip_statement(lines, number - 1, exc, data)


def _skip_statement(
    lines: list[str], start: int, error: Exception, data: set[int]
) -> list[SkippedStatement]:
    """Comment out the rejected statement at *start*, continuation records
    included; for an EXEC, also the rest of its step (DDs with their in-stream
    data, OUTPUT, CNTL blocks, INCLUDEs left in place), which would otherwise
    be read as part of the step before it.  Returns a skip for each of those
    statements.  *data* are the in-stream data records (``_data_indices``)."""
    end = _statement_end(lines, start, data)
    exec_name = _name_of(lines[start]) if _operation(lines[start]) == "EXEC" else None
    lines[start:end] = [_SKIPPED] * (end - start)
    if exec_name is None:
        return []
    step = f"the skipped step {exec_name}" if exec_name else "an unnamed skipped step"
    return _skip_step_records(lines, end, data, f"{step} (line {start + 1})", error)


def _skip_step_records(
    lines: list[str], position: int, data: set[int], where: str, error: Exception
) -> list[SkippedStatement]:
    """Comment out the records of a skipped step from *position* up to the
    next statement that ends a step; a skip for each statement among them."""
    skips: list[SkippedStatement] = []
    while position < len(lines):
        operation = None if position in data else _operation(lines[position])
        if operation in _STEP_ENDS:
            break
        if operation in _KEPT_IN_SKIPPED_STEP:
            position = _statement_end(lines, position, data)
            continue
        if operation is not None:
            message = f"{operation} of {where}: not read"
            skips.append(SkippedStatement(position + 1, message, error))
        if operation is not None or not lines[position].startswith("//*"):
            lines[position] = _SKIPPED
        position += 1
    return skips


def _data_indices(lines: list[str]) -> set[int]:
    """0-based indices of the in-stream data and CNTL records of *lines*
    (empty when the records cannot be scanned)."""
    from ._source_scanner import merge_source_lines

    try:
        scanned = merge_source_lines("\n".join(lines))
    except (JCLParseError, ValueError):
        return set()
    return scanned.inline_data_indices | scanned.control_data_indices


def _statement_end(lines: list[str], start: int, data: set[int]) -> int:
    """Index just past the statement at *start* and its continuation
    records (``//`` and a blank, then no operation)."""
    end = start + 1
    while end < len(lines) and end not in data and _is_continuation(lines[end]):
        end += 1
    return end


def _is_continuation(record: str) -> bool:
    return (
        record.startswith("// ")
        and bool(record[3:].strip())
        and _operation(record) is None
    )


def _name_of(record: str) -> str:
    """The name field of the statement *record* starts ('' when nameless)."""
    if record[2:3].isspace() or not record[2:]:
        return ""
    return record[2:].split(None, 1)[0]


def _operation(record: str) -> str | None:
    """The operation of the statement *record* starts (``NULL`` for ``//``),
    or None for a comment, a continuation record or data."""
    if not record.startswith("//") or record.startswith("//*"):
        return None
    tokens = record[2:].split()
    if not tokens:
        return "NULL"
    if not record[2:3].isspace():
        tokens = tokens[1:]
    word = tokens[0].upper() if tokens else ""
    return word if word in _STATEMENT_TYPES else None


def parse_jcl_recovering(
    text: str, *, max_skipped: int = DEFAULT_MAX_SKIPPED, **options: Any
) -> tuple[Job, list[SkippedStatement]]:
    """Parse the job in *text*, skipping the statements the parser rejects.

    Each rejected statement's records are turned into ``//*`` comments (line
    numbers stay), with the DDs of a rejected EXEC's step each skipped too,
    and the job parsed again; *options* go to
    :func:`~lucille.jcl.parser.parse_jcl`.  Returns the job and the statements
    skipped, in the order they were met.

    Raises:
        JCLParseError: (or ``ValueError``) the last error, when it names no
            line, names a line already skipped, or more than *max_skipped*
            statements would be lost.
    """
    job, skipped, error = recover(text, max_skipped, **options)
    if error is not None:
        raise error
    assert job is not None
    return job, skipped
