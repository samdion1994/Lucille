"""Runtime diagnostics for silent empty-output steps in `lu mock job` / `app`.

When a batch step reads non-empty input and finishes RC=0 with an empty output
dataset, a common off-mainframe pitfall is a clock/date filter (the COBOL
program stamps or filters by ``CURRENT-DATE`` / ``ACCEPT ... FROM DATE``, or a
``SORT`` ``INCLUDE``/``OMIT`` filters by a historical date range) while
``LUCILLE_MOCK_CURRENT_DATE`` is unset. This module flags that condition
explicitly without changing the run's outcome.
"""

from __future__ import annotations

import os
import re
from collections.abc import Sequence
from pathlib import Path

from lucille.core.source_io import read_source

_CLOCK_RE = re.compile(
    r"\bFUNCTION\s+CURRENT-DATE\b|\bACCEPT\s+[A-Z0-9-]+\s+FROM\s+(?:DATE|DAY|TIME)\b",
    re.IGNORECASE,
)
#: One INCLUDE or OMIT statement, up to the next control statement.
_FILTER_RE = re.compile(
    r"\b(?:INCLUDE|OMIT)\b(.*?)(?=\b(?:SORT|MERGE|INCLUDE|OMIT|INREC|OUTREC|OUTFIL"
    r"|OPTION|SUM|RECORD|END)\b|\Z)",
    re.IGNORECASE | re.DOTALL,
)
#: A character constant that starts like a date: C'2020...' or C'1999...'.
_DATE_LITERAL_RE = re.compile(r"C'(?:19|20)\d{2}", re.IGNORECASE)
#: Any quoted constant (C'UPDATE', X'F0'): its text is data, not an operand.
_LITERAL_RE = re.compile(r"[CX]'[^']*'", re.IGNORECASE)
#: A DFSORT date operand: DATE1 to DATE4, DATE1P, &DATE1, Y'DATE1', DATE1-30.
_DATE_OPERAND_RE = re.compile(r"(?<![A-Z0-9#$@])DATE[1-4]?P?(?![A-Z0-9])", re.I)


def _source_uses_clock(source_path: Path | None) -> bool:
    if source_path is None or not source_path.is_file():
        return False
    try:
        text = read_source(source_path)
    except OSError:
        return False
    return bool(_CLOCK_RE.search(text))


def _mask_literal(match: re.Match[str]) -> str:
    return " C'9999' " if _DATE_LITERAL_RE.match(match.group(0)) else " "


def _sort_filters_dates(sort_lines: Sequence[str] | None) -> bool:
    """Whether an INCLUDE or OMIT of *sort_lines* compares with a date: a
    constant that starts with a year, or a DFSORT date operand. Other text
    inside a constant (C'UPDATE', C'SORT') is data and does not count."""
    if not sort_lines:
        return False
    # Constants go first, so their text is neither an operand nor the
    # start of the next statement; one that starts with a year is kept.
    text = _LITERAL_RE.sub(_mask_literal, " ".join(sort_lines))
    return any(
        "C'9999'" in condition or _DATE_OPERAND_RE.search(condition)
        for condition in _FILTER_RE.findall(text)
    )


def clock_filter_notes(
    step_name: str,
    program: str,
    *,
    input_bytes: int,
    empty_outputs: Sequence[str],
    source_path: Path | None = None,
    sort_lines: Sequence[str] | None = None,
) -> list[str]:
    """Return diagnostic notes when a step read non-empty input, wrote an
    empty output, and references the clock/dates without
    ``LUCILLE_MOCK_CURRENT_DATE`` pinned."""
    if input_bytes <= 0 or not empty_outputs:
        return []
    if os.environ.get("LUCILLE_MOCK_CURRENT_DATE"):
        return []
    reason = ""
    if _source_uses_clock(source_path):
        reason = "references the system date/clock (CURRENT-DATE / ACCEPT FROM DATE)"
    elif _sort_filters_dates(sort_lines):
        reason = "filters records with a date INCLUDE/OMIT condition"
    if not reason:
        return []
    targets = ", ".join(empty_outputs)
    return [
        f"step {step_name} ({program}) read {input_bytes} byte(s) and wrote 0 to "
        f"{targets} while it {reason}; set LUCILLE_MOCK_CURRENT_DATE if the "
        "sample data uses historical dates"
    ]
