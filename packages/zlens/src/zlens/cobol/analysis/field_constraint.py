"""The one conjunct type constraint extraction emits and the domain solver reads.

Its own module so :mod:`.domains` (the solver) and :mod:`.constraints` (the
extractor, which calls the solver) both import it without importing each
other: ``constraints`` -> ``domains`` -> ``field_constraint``.
:mod:`.constraints` re-exports it, its long-standing home.
"""

from __future__ import annotations

from dataclasses import dataclass
from dataclasses import field as dataclass_field
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from ..layout.program import ResolvedField


@dataclass(frozen=True)
class FieldConstraint:
    """One conjunct: `field` must satisfy `op` against `values`.

    `op` is one of ``eq ne lt le gt ge in_set not_in_set class_numeric
    class_alphabetic figurative``. `negated` only matters for `class_numeric`
    /`class_alphabetic`/`figurative`, which have no separate "not" op name in
    the vocabulary above (unlike eq/ne or in_set/not_in_set, which absorb
    negation directly into the op choice).
    """

    field: ResolvedField
    op: str
    values: tuple[str, ...]
    origin: str
    negated: bool = False
    #: ``False`` when an ``in_set``'s `values` are only a *sample* of what
    #: the condition admits -- a level-88 ``THRU`` range the layout could not
    #: enumerate in full. Still sound for the positive test (any listed value
    #: satisfies it) but not negatable into a ``not_in_set``: a value outside
    #: the sample can still be inside the range. Not part of `to_dict()` or
    #: equality; it only steers what may be derived from this constraint.
    exhaustive: bool = dataclass_field(default=True, compare=False)
    #: ``True`` when a numeric field is compared with an alphanumeric
    #: (quoted) literal. COBOL compares those as characters: the field's
    #: digits, zero-padded to its size, against the literal padded with
    #: spaces, so ``IF N = '5'`` on ``PIC 9(3)`` is ``'005'`` vs ``'5  '``
    #: and never true (#441). Only set on an unsigned integer DISPLAY field;
    #: `values` holds the literal's characters. See :func:`character_digits`.
    quoted: bool = False
    #: The lines of the EXEC CICS commands whose RESP / RESP2 option names
    #: `field` (#525): most CICS programs keep one response field for every
    #: command. Not part of `to_dict()` or equality.
    response_sites: tuple[int, ...] = dataclass_field(default=(), compare=False)
    #: The one of `response_sites` whose answer the comparison reads: the
    #: last command to set the field before it. None when that cannot be
    #: told, so a witness on the field goes to every command, as before.
    answered_by: int | None = dataclass_field(default=None, compare=False)

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "field": self.field.spec.qualified_name,
            "op": self.op,
            "values": list(self.values),
            "origin": self.origin,
            "negated": self.negated,
        }
        if self.quoted:
            out["quoted"] = True
        return out


def character_digits(constraint: FieldConstraint) -> str | None:
    """The field's display digits a `quoted` constraint's literal equals.

    The literal is padded with spaces to the field's size; the field's own
    characters are always digits. So the literal matches a value of the
    field only when its first *size* characters are all digits and the rest
    (if longer) are spaces: ``'005'`` -> ``"005"``, ``'5'`` -> ``None``
    on a ``PIC 9(3)``.
    """
    if len(constraint.values) != 1:
        return None
    size = constraint.field.spec.character_positions
    padded = constraint.values[0].ljust(size)
    digits, rest = padded[:size], padded[size:]
    if digits.isascii() and digits.isdigit() and not rest.strip(" "):
        return digits
    return None
