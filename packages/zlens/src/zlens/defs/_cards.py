"""Card images: telling a sequence field in columns 73-80 from free-form text.

DFHCSDUP decks and DB2 DDL may be 80-column card images, with a sequence
number or an identification field (``CUSTDDL1``, ``CSDB0010``) in columns
73-80, or free-form files whose lines run past column 72.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Any

_SEQUENCE_FIELD = re.compile(r"^(.{72})\s*\d{1,8}\s*$")
#: A card whose trailing blanks were trimmed: column 72 blank, then one word
#: of letters and digits from column 73 to the end (``DDL1``, #494).
_TRIMMED_STAMP = re.compile(r"^.{71}\s[A-Za-z0-9@#$]{1,8}$")


def is_card_deck(lines: Sequence[str]) -> bool:
    """Whether most non-blank *lines* look like card images: exactly 80
    columns, digits only in columns 73-80, or a trimmed card (one word
    starting in column 73 after a blank column 72: an editor, a transfer or
    git drops the blanks after a short stamp)."""
    records = [line for line in lines if line.strip()]
    cards = sum(1 for line in records if _is_card(line))
    return cards * 2 > len(records)


def _is_card(line: str) -> bool:
    # Columns 1-80 for the stamp: a record with a stray character after its
    # stamp is still a card (#493), and one is enough to lose a 2-record deck.
    return bool(
        len(line) == 80
        or _SEQUENCE_FIELD.match(line)
        or _TRIMMED_STAMP.match(line[:80].rstrip())
    )


def strip_sequence_field(record: str, deck: bool) -> tuple[str, bool]:
    """*record* without its sequence field, and whether it had one.

    In a card deck (:func:`is_card_deck`) only columns 1-72 are source,
    whatever columns 73-80 hold: DB2 and DFHCSDUP read columns 1-72, and
    decks are often stamped with letters there (``CUSTDDL1``). A record
    longer than 80 columns (a stray character after the stamp, #493) is cut
    there too; :func:`overlong_records` warns about it. Elsewhere, digits
    alone in columns 73-80 are a sequence field when column 72 is blank, so
    no token runs across the cut; otherwise they end a token begun before
    column 73 in a free-form line (``DEFAULT 10000`` in columns 70-74) and
    are kept.
    """
    if deck and len(record) > 72:
        return record[:72], True
    match = _SEQUENCE_FIELD.match(record)
    if match is None or not (deck or record[71].isspace()):
        return record, False
    return match.group(1), True


def overlong_records(lines: Sequence[str]) -> list[dict[str, Any]]:
    """A warning for each record of a card deck with text past column 80,
    whose columns 73 on are not read (:func:`strip_sequence_field`)."""
    if not is_card_deck(lines):
        return []
    warnings: list[dict[str, Any]] = []
    for line_no, line in enumerate(lines, start=1):
        record = line.rstrip()
        if len(record) <= 80:
            continue
        cut = record[72:].strip()
        shown = cut if len(cut) <= 30 else cut[:27] + "..."
        warnings.append(
            {
                "line": line_no,
                "message": f"record of {len(record)} columns in an 80-column card "
                f"deck: only columns 1-72 are read, so columns 73-{len(record)} "
                f"({shown}) are not",
            }
        )
    return warnings
