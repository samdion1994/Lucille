"""Multi-job decks: a member that holds several JOB statements.

:func:`~lucille.jcl.parser.parse_jcl` reads one job; a second JOB statement is
its "Multiple JOB statements" error.  A deck (a member submitted as one input
stream) may hold several, so :func:`split_deck` cuts it at each JOB card and
:func:`parse_deck` parses every part on its own, with its own errors.  A JOB
card coded inside in-stream data (``DD *``, ``DD DATA``, JES3 data) is data and
starts no job.

:data:`JOB_CARD` is the one pattern for "this record is a JOB statement", and
:func:`has_job_card` the one test for "this member is a job"; the other
packages use them rather than their own.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from lucille.core.recovery import ErrorRecoveryMode

from ._recovering import DEFAULT_MAX_SKIPPED, message_of, recover
from ._source_scanner import merge_source_lines
from .errors import JCLParseError
from .utils import split_source_lines

if TYPE_CHECKING:  # pragma: no cover - typing only
    from .model import Job, Procedure

#: A JOB statement record: ``//name JOB`` (or a nameless ``// JOB``, which is
#: an error but still starts a job) with the operation as its own word.  The
#: name group is ``None`` for a nameless card.  ``MULTILINE`` lets one pattern
#: serve both ``JOB_CARD.match(record)`` and ``JOB_CARD.search(member_text)``;
#: a ``//*`` comment never matches, and the name and ``JOB`` must sit on the
#: same record.  The JOB builder's after-null-statement check keeps a looser
#: test of its own (any name), so a second job is always reported.
JOB_CARD = re.compile(
    r"^//([A-Z@#$][A-Z0-9@#$]{0,7})?[ \t]+JOB(?=\s|$)", re.IGNORECASE | re.MULTILINE
)


def has_job_card(text: str) -> bool:
    """True when the member *text* holds a named JOB statement.

    A nameless ``// JOB`` is an error card and does not make a member a job;
    a JOB card inside in-stream data is not told apart here (the check reads
    records, not statements).
    """
    return any(match.group(1) for match in JOB_CARD.finditer(text))


@dataclass(frozen=True)
class DeckError:
    """A statement of a deck's job that could not be read."""

    #: 1-based line in the whole deck (the job's first line when the parser
    #: named none).
    line: int
    #: The parser's message, without its ``Line N:`` prefix.
    message: str
    #: ``"INCLUDE member NAME, line K"`` when the error is about a record of
    #: an INCLUDE member (``line`` is then the INCLUDE statement's).
    include_note: str = ""
    #: The error the parser raised.
    error: Exception | None = field(default=None, compare=False, repr=False)


@dataclass
class DeckJob:
    """One job of a deck: where it starts, its text and what parsing it gave."""

    #: 0-based index of the job's first line in the deck: add it to a line
    #: number of :attr:`job` to get the line in the deck.
    offset: int
    #: The job's lines, newline-terminated.
    text: str
    #: The parsed job, or ``None`` when the parser rejected it.
    job: Job | None = None
    #: The statements skipped (``COLLECT_ALL``) and the error that stopped
    #: the job, in the order they were met.
    errors: list[DeckError] = field(default_factory=list)
    #: The in-stream procedures coded before the deck's first JOB card that
    #: were put ahead of this job's own.
    preamble: list[Procedure] = field(default_factory=list)


def job_card_lines(text: str) -> list[int]:
    """The 0-based lines of *text* holding a JOB card, in-stream data left
    out (``//FAKE JOB`` inside ``DD DATA`` is data); every JOB card when
    the source cannot be scanned."""
    lines = split_source_lines(text)
    try:
        scanned = merge_source_lines(text)
    except (JCLParseError, ValueError):
        data: set[int] = set()
    else:
        data = (
            scanned.inline_data_indices
            | scanned.control_data_indices
            | scanned.jes3_data_indices
        )
    return [
        index
        for index, line in enumerate(lines)
        if index not in data and JOB_CARD.match(line)
    ]


def split_deck(text: str) -> list[tuple[int, str]]:
    """``(line offset, text)`` for each job of the deck *text*.

    The lines before the first JOB card go with the first job (a PROC coded
    ahead of it is still that job's).  A deck with at most one JOB card comes
    back whole, as ``[(0, text)]``.  When the source cannot be scanned for
    in-stream data, every JOB card starts a job (parsing the job reports the
    scan error).
    """
    lines = split_source_lines(text)
    starts = job_card_lines(text)
    if len(starts) <= 1:
        return [(0, text)]
    bounds = [0, *starts[1:], len(lines)]
    return [
        (bounds[i], "\n".join(lines[bounds[i] : bounds[i + 1]]) + "\n")
        for i in range(len(bounds) - 1)
    ]


def parse_deck(
    text: str,
    *,
    error_recovery: ErrorRecoveryMode = ErrorRecoveryMode.FAIL_FAST,
    max_skipped: int = DEFAULT_MAX_SKIPPED,
    **options: Any,
) -> list[DeckJob]:
    """Parse each job of the deck *text* (see :func:`split_deck`).

    *options* go to :func:`~lucille.jcl.parser.parse_jcl` for every job
    (``include_loader``, ``enable_external_procs``, ...).  A job the parser
    rejects comes back with ``job=None`` and its error; the other jobs are
    still parsed.  With ``ErrorRecoveryMode.COLLECT_ALL`` a rejected statement
    costs only itself: it is skipped and recorded in the job's ``errors``
    (see :func:`~lucille.jcl.api.parse_jcl_recovering`; up to *max_skipped* per
    job), and the job is ``None`` only when an error cannot be skipped.
    Line numbers inside a :class:`DeckJob`'s ``job`` count from that job's
    first line; :attr:`DeckJob.offset` converts them.

    An in-stream PROC coded before the first JOB card is visible to every
    job: each job gets it ahead of its own ``procedures`` (unless it defines
    one of that name), with its deck line numbers; :attr:`DeckJob.preamble`
    lists the ones it got.
    """
    chunks = split_deck(text)
    preamble = _preamble_procedures(chunks, options)
    if error_recovery is ErrorRecoveryMode.FAIL_FAST:
        max_skipped = 0
    out: list[DeckJob] = []
    for offset, chunk in chunks:
        entry = DeckJob(offset=offset, text=chunk)
        entry.job, skipped, error = recover(chunk, max_skipped, **options)
        entry.errors = [_deck_error(s.error, offset) for s in skipped]
        if error is not None:
            entry.errors.append(_deck_error(error, offset))
        if entry.job is not None:
            own = {proc.name.upper() for proc in entry.job.procedures}
            entry.preamble = [p for p in preamble if p.name.upper() not in own]
            entry.job.procedures[:0] = entry.preamble
        out.append(entry)
    return out


def _deck_error(error: Exception, offset: int) -> DeckError:
    line = getattr(error, "line_number", 0) or 0
    return DeckError(
        line=offset + (line or 1),
        message=message_of(error),
        include_note=getattr(error, "include_note", ""),
        error=error,
    )


def _preamble_procedures(
    chunks: list[tuple[int, str]], options: dict[str, Any]
) -> list[Procedure]:
    """The in-stream procedures coded ahead of the first JOB card, which
    :func:`~lucille.jcl.parser.parse_jcl` does not see from inside a job."""
    from .parser import parse_jcl

    if not chunks:
        return []
    lines = split_source_lines(chunks[0][1])
    first = next((i for i, line in enumerate(lines) if JOB_CARD.match(line)), None)
    if not first:
        return []
    try:
        head = parse_jcl("\n".join(lines[:first]), **options)
    except (JCLParseError, ValueError):
        return []
    return list(head.procedures)


def deck_parts(path: str | Path) -> list[tuple[int, str, str]] | None:
    """``(line offset, job name, text)`` of each job of the file *path* when
    it holds more than one JOB statement (a deck), else ``None``.

    The commands that read one job per file (lineage, lint, deps, analyze)
    call this when the parser reports "Multiple JOB statements", and treat
    each part as its own job.
    """
    from .utils import _read_file_with_fallback

    try:
        text = _read_file_with_fallback(path)
    except (OSError, UnicodeError, ValueError):
        return None
    return deck_parts_of(text)


def deck_parts_of(text: str) -> list[tuple[int, str, str]] | None:
    """:func:`deck_parts` of source already read."""
    chunks = split_deck(text)
    if len(chunks) <= 1:
        return None
    out: list[tuple[int, str, str]] = []
    for offset, chunk in chunks:
        match = JOB_CARD.search(chunk)
        name = (match.group(1) or "") if match else ""
        out.append((offset, name.upper(), chunk))
    return out


def is_multiple_jobs_error(error: BaseException) -> bool:
    """True when *error* is the parser's "Multiple JOB statements" error."""
    return "Multiple JOB statements" in str(error)
