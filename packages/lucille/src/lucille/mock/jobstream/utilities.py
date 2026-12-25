"""The IBM utilities a job run emulates, exactly or not at all.

* `IEFBR14`: does nothing (the step's dispositions still apply).
* `IEBGENER` / `ICEGENER`: copies SYSUT1 to SYSUT2 when SYSIN is DUMMY or
  empty; `GENERATE` + `RECORD FIELD=(...)` control statements rearrange
  each record (`jobstream.sort_tasks.iebgener_plan`; a conversion, a
  label or exit statement is a gap).
* `SORT` / `ICEMAN` / `DFSORT` / `SYNCSORT`: `SORT FIELDS=COPY`,
  `OPTION COPY`, `MERGE FIELDS=COPY`, or `SORT|MERGE FIELDS=(p,l,f,o,...)`
  with CH (in EBCDIC order, `runtime._ebcdic`), ZD, BI, PD, FI, FL, UFF
  and SFF keys, on fixed-length records; `SKIPREC=` and
  `STOPAFT=` on SORT or OPTION pick the input records; `INCLUDE` / `OMIT
  COND=` select them; `INREC` and `OUTREC FIELDS=` / `BUILD=` rebuild each
  record (before and after the sort) from `p,l` / `c:p,l`
  positions, `nX` / `c:X` blanks and `C'...'` constants; `SUM FIELDS=NONE`
  keeps the first record of each key. `OUTFIL` and `JOINKEYS` /
  `REFORMAT` / `JOIN` are `jobstream.sort_tasks`'. A SYMNAMES DD's
  `NAME,p,l[,f]` symbols are replaced in the control statements first.
  Any other control statement (SUM of fields, ALTSEQ, ...) is a gap.
  Nothing after `END` is read (what follows it is exit routines' object
  code), but a `MODS` line there still makes the step a gap. An exact
  `FILSZ=n` / `SIZE=n` is checked against the record count, and a mismatch
  ends the sort as DFSORT's ICE047A does (the `E`/`U` estimate forms are
  ignored).

A gap raises `UtilityGap`; the job runner stops there and says so. A sort
that z/OS would terminate raises `SortTerminated`.
"""

from __future__ import annotations

import math
import operator
import re
import struct
from collections.abc import Callable
from typing import Any

from lucille.mock.runtime._ebcdic import EBCDIC_TABLE

COPY_PROGRAMS = frozenset({"IEBGENER", "ICEGENER"})
SORT_PROGRAMS = frozenset({"SORT", "ICEMAN", "DFSORT", "SYNCSORT"})
NOOP_PROGRAMS = frozenset({"IEFBR14"})


class UtilityGap(Exception):
    """The step cannot be emulated exactly."""


class SortTerminated(Exception):
    """DFSORT would end the step with return code 16 (the message says why)."""

    return_code = 16


#: The operands are optional: `END` takes none, and the line is rstripped.
_STATEMENT_RE = re.compile(r"^\s*(?P<verb>[A-Z]+)(?:\s+(?P<rest>.*))?$")
_KEY_RE = re.compile(r"(\d+),(\d+),(CH|ZD|BI|PD|FI|FL|UFF|SFF),(A|D)", re.IGNORECASE)


#: Each byte's EBCDIC (code page 037) value, for a CH key's comparison:
#: job data is ASCII, and DFSORT compares a CH key in EBCDIC order (#535).
#: X'00' and X'FF' stay as they are (`runtime._ebcdic`).
_EBCDIC_ORDER = EBCDIC_TABLE
#: The bytes a CH key is compared in EBCDIC order for: printable ASCII,
#: LOW-VALUES and HIGH-VALUES. Any other byte (a COMP field, a non-ASCII
#: character) has no EBCDIC value the emulation can trust.
_CHARACTER_BYTES = bytes([0x00, *range(0x20, 0x7F), 0xFF])
#: How many of a gap's CH key bytes its message shows.
_SHOWN_KEY_BYTES = 16
#: A quoted string in a control statement; `''` inside it is one apostrophe.
_QUOTED_RE = re.compile(r"'(?:[^']|'')*'?")


def _outside_quotes(text: str, change: Callable[[str], str]) -> str:
    """*text* with *change* applied to each stretch outside quotes: a
    constant such as `C'a b,c'` is DFSORT data, not control syntax."""
    out: list[str] = []
    position = 0
    for match in _QUOTED_RE.finditer(text):
        out.append(change(text[position : match.start()]))
        out.append(match.group(0))
        position = match.end()
    out.append(change(text[position:]))
    return "".join(out)


def _operand_field(rest: str, in_quote: bool = False) -> str:
    """The operand field of a statement: up to the first blank outside quotes
    (what follows it is a remark). *in_quote*: the text continues a constant
    opened on the line before."""
    for index, char in enumerate(rest):
        if char == "'":
            in_quote = not in_quote
        elif char == " " and not in_quote:
            return rest[:index]
    return rest


_VERBS = frozenset(
    {
        "SORT",
        "MERGE",
        "OPTION",
        "INCLUDE",
        "OMIT",
        "INREC",
        "OUTREC",
        "OUTFIL",
        "SUM",
        "RECORD",
        "END",
        "ALTSEQ",
        "MODS",
        "JOINKEYS",
        "JOIN",
        "REFORMAT",
    }
)
#: Every DFSORT control statement's operation, for naming one coded in
#: column 1 (where DFSORT reads it as a label).
_DFSORT_VERBS = _VERBS | {"DEBUG", "JOIN", "REFORMAT"}


def _without_label(line: str, continued: bool) -> str:
    """*line* without the label DFSORT allows in column 1 (it ends at the
    first blank); blank for a label alone on its line, which DFSORT prints
    but does not process.

    Raises:
        UtilityGap: A continuation line starting in column 1: DFSORT requires
            it blank there, and takes no label on a continuation line.
    """
    if line[:1].isspace():
        return line
    if continued:
        raise UtilityGap(f"continuation line {line.strip()!r} starts in column 1")
    label, _, rest = line.partition(" ")
    first = rest.split(maxsplit=1)[:1]
    # `SORT FIELDS=...` from column 1: the verb is the label, and what DFSORT
    # reads as the statement is its operands. `SORT SORT ...` is still valid.
    verb_label = label.upper() in _DFSORT_VERBS
    if verb_label and first and first[0].upper() not in _DFSORT_VERBS:
        raise UtilityGap(
            f"{label!r} starts in column 1, so DFSORT reads it as a label; "
            "start control statements in column 2 or later"
        )
    return " " + rest


class _StatementReader:
    """DFSORT control statements read line by line (see `control_statements`).

    Column 72 nonblank continues the line: an operand broken at column 71
    goes on in column 16 of the next line, or at its first nonblank in
    columns 2-15 when those are not blank (explicit continuation); a
    statement that ended before column 71 goes on as a remark, so the next
    line is all remark (IBM's "Continuation lines")."""

    def __init__(self, verbs: frozenset[str] = _VERBS) -> None:
        self.verbs = verbs
        self.statements: list[tuple[str, str]] = []
        self.ended = False
        self.explicit = False
        self.remark = False

    def read(self, raw: str) -> None:
        body, marked = raw[:71], bool(raw[71:72].strip())
        if self.remark:
            self.remark = marked
            return
        if self.explicit:
            reached: bool | None = self._continue_explicitly(body)
        elif not body.strip() or body.startswith("*"):
            return
        else:
            reached = self._read_line(body)
        if reached is not None and not self.ended:
            self._after_line(marked, reached)

    def finish(self) -> list[tuple[str, str]]:
        if self.explicit:
            raise UtilityGap(
                "the last control statement line marks column 72 for a "
                "continuation, but no line follows"
            )
        return self.statements

    def _read_line(self, body: str) -> bool | None:
        """Read a line that is not an explicit continuation; whether its
        operand field runs to column 71 (None: nothing read)."""
        last = self.statements[-1][1] if self.statements else ""
        # After a trailing comma, semicolon or colon (the operand field ends
        # at the blank after it), DFSORT reads the next line as a
        # continuation, even one that starts with a verb.
        continued = last.endswith((",", ";", ":"))
        labelled = not body[:1].isspace()
        line = _without_label(body, continued and not self.ended)
        if not line.strip():
            return None
        line = _outside_quotes(line, str.upper)
        match = _STATEMENT_RE.match(line)
        verb = match.group("verb") if match is not None else ""
        if self.ended and verb != "MODS":
            return None
        if match is not None and (verb in self.verbs or labelled) and not continued:
            text = match.group("rest") or ""
            self.statements.append((verb, _operand_field(text)))
            self.ended = self.ended or verb == "END"
        elif self.statements and not labelled:
            # Each line's remark goes before joining: kept, it would end the
            # joined operand field and drop the continuation (#410).
            text = line.lstrip()
            self._extend(_operand_field(text))
        else:
            raise UtilityGap(f"cannot read control statement {line.strip()!r}")
        return bool(text) and _operand_field(text) == text

    def _continue_explicitly(self, body: str) -> bool:
        """Join a line after a column-72 mark; whether its operand field runs
        to column 71 in turn."""
        # A card image: what a short line leaves out up to column 71 is blank.
        body = body.ljust(71)
        if not body[:1].isspace():
            raise UtilityGap(f"continuation line {body.strip()!r} starts in column 1")
        self.explicit = False
        lead = body[1:15]
        text = body[15:] if not lead.strip() else lead.lstrip() + body[15:]
        open_quote = self.statements[-1][1].count("'") % 2 == 1
        # Outside a constant, a blank in column 16 ends the operand there and
        # the rest of the line is a remark: fine after a complete operand,
        # a statement the emulation cannot read after a broken one ("Z D").
        if open_quote:
            text = _outside_quotes("'" + text, str.upper)[1:]
        else:
            text = _outside_quotes(text, str.upper)
        field = _operand_field(text, open_quote)
        self._extend(field)
        return bool(text) and field == text

    def _extend(self, field: str) -> None:
        verb, rest = self.statements[-1]
        self.statements[-1] = (verb, rest + field)

    def _after_line(self, marked: bool, reached: bool) -> None:
        last = self.statements[-1][1] if self.statements else ""
        if marked and reached:
            self.explicit = True
        elif marked and last.endswith((",", ";", ":")):
            raise UtilityGap(
                f"a continuation mark in column 72 after an operand ending in "
                f"{last[-1]!r} and a blank is not emulated"
            )
        elif marked:
            self.remark = True
        elif last.count("'") % 2 == 1:
            raise UtilityGap(
                f"a constant is left open at the end of a line ({last!r}): "
                "DFSORT continues a constant only when it runs to column 71 "
                "with a nonblank column 72"
            )


def control_statements(
    lines: list[str], verbs: frozenset[str] = _VERBS
) -> list[tuple[str, str]]:
    """(verb, operands) per statement, continuation lines joined (after a
    trailing comma, semicolon or colon, or a nonblank column 72: see
    `_StatementReader`); comment lines (`*` in column 1) and blank lines
    dropped, and the label a line may start with in column 1 (its statement
    is then a new one). Reading stops at `END`, as DFSORT's does: what
    follows it is exit routines' object code, not statements (`MODS` belongs
    before `END`). A `MODS` line after it is still kept, so a deck that may
    expect exits is a gap rather than run without them. `verbs`: the
    statements a line may start (IEBGENER's are not DFSORT's)."""
    reader = _StatementReader(verbs)
    for raw in lines:
        reader.read(raw)
    return reader.finish()


_IGNORED_SORT_OPERANDS = frozenset({"EQUALS", "NOEQUALS", "CKPT", "CHKPT"})
_IGNORED_SORT_KEYWORDS = frozenset({"SIZE", "FILSZ", "DYNALLOC"})
_RECORD_LIMITS = ("SKIPREC", "STOPAFT")
#: A bare number after these is an exact record count, which DFSORT checks
#: (FSZEST=NO, the shipped default): SIZE= counts the input records DFSORT
#: reads (STOPAFT= stops the read, SKIPREC= records still count), FILSZ= the
#: records left to sort after SKIPREC= and STOPAFT=.
_EXACT_COUNTS = ("SIZE", "FILSZ")


def _split_top_level(operands: str, separators: str = ",;") -> list[str]:
    """*operands* split at the *separators* outside parentheses and quotes:
    DFSORT separates operands with commas or semicolons."""
    parts: list[str] = []
    depth = 0
    in_quote = False
    current = ""
    for char in operands:
        if char == "'":
            in_quote = not in_quote
        elif in_quote:
            pass
        elif char == "(":
            depth += 1
        elif char == ")":
            depth = max(depth - 1, 0)
        elif char in separators and depth == 0:
            parts.append(current)
            current = ""
            continue
        current += char
    parts.append(current)
    return [p for p in parts if p]


def _no_semicolon_within(verb: str, operand: str) -> None:
    """DFSORT documents `;` as a separator between operands; one inside an
    operand's parenthesised list is not guessed to be a comma."""
    if ";" in _QUOTED_RE.sub("", operand):
        raise UtilityGap(f"{verb} {operand}: ';' within an operand is not emulated")


def _record_limit(verb: str, operand: str, limits: dict[str, int]) -> bool:
    """Record ``SKIPREC=n`` / ``STOPAFT=n`` in *limits*; False when
    *operand* is neither."""
    name, sep, value = operand.partition("=")
    if not sep or name not in _RECORD_LIMITS:
        return False
    if verb == "MERGE":
        raise UtilityGap(f"MERGE {operand} is not emulated")
    if not value.isdigit():
        raise UtilityGap(f"{verb} {operand} is not emulated")
    limits[name] = int(value)
    return True


def _ignored_operand(operand: str, limits: dict[str, int]) -> bool:
    """An operand that does not change a stable sort's output. An exact
    ``FILSZ=n`` / ``SIZE=n`` is recorded in *limits* for `sort_data` to
    check."""
    name, _, value = operand.partition("=")
    if name in _EXACT_COUNTS and value.isdigit():
        limits[name] = int(value)
        return True
    return operand in _IGNORED_SORT_OPERANDS or name in _IGNORED_SORT_KEYWORDS


def _parse_sort_operands(
    verb: str, operands: str, limits: dict[str, int]
) -> tuple[Callable[[bytes], tuple[Any, ...]] | None, bool]:
    """Parse SORT/MERGE operands with FIELDS= accepted at any position.
    Returns ``(key_or_none, is_copy)``."""
    parts = _split_top_level(operands)
    fields_parts = [part for part in parts if part.upper().startswith("FIELDS=")]
    if len(fields_parts) != 1:
        raise UtilityGap(f"{verb} {operands} is not emulated")
    fields_operand = fields_parts[0]
    for extra in parts:
        if extra is fields_operand:
            continue
        if not _record_limit(verb, extra, limits) and not _ignored_operand(
            extra, limits
        ):
            raise UtilityGap(f"{verb} {operands}: {extra} is not emulated")
    _no_semicolon_within(verb, fields_operand)
    if fields_operand.upper() in ("FIELDS=COPY", "FIELDS=(COPY)"):
        return None, True
    match = re.match(r"^FIELDS=\((?P<spec>[^)]*)\)$", fields_operand, re.IGNORECASE)
    if match is None:
        raise UtilityGap(f"{verb} {operands} is not emulated")
    spec = match.group("spec")
    fields = _KEY_RE.findall(spec)
    if not fields or ",".join(
        ",".join(f) for f in fields
    ).upper() != spec.upper().replace(" ", ""):
        raise UtilityGap(
            f"{verb} FIELDS=({spec}) uses a format other than "
            "CH, ZD, BI, PD, FI, FL, UFF or SFF"
        )
    key = _record_key([(int(p), int(n), f.upper(), o.upper()) for p, n, f, o in fields])
    return key, False


#: Statements another plan reads (`outrec_plan`, `include_plan`,
#: `sum_plan`, `jobstream.sort_tasks`).
_PLANNED_ELSEWHERE = frozenset(
    {
        "END",
        "OUTREC",
        "INCLUDE",
        "OMIT",
        "INREC",
        "SUM",
        "OUTFIL",
        "JOINKEYS",
        "REFORMAT",
        "JOIN",
    }
)


def sort_plan(
    statements: list[tuple[str, str]],
) -> tuple[Callable[[bytes], tuple[Any, ...]] | None, int, int | None, dict[str, int]]:
    """The record key of a SORT/MERGE (None for a copy), the number of input
    records ``SKIPREC=`` skips and the number ``STOPAFT=`` keeps (None: all),
    from the SORT/MERGE or OPTION statement (#463), and the exact
    ``SIZE=`` / ``FILSZ=`` counts coded.

    Raises:
        UtilityGap: A control statement the emulation does not do.
    """
    key: Callable[[bytes], tuple[Any, ...]] | None = None
    copy = False
    seen_sort = False
    limits: dict[str, int] = {}
    for verb, rest in statements:
        operands = _operand_field(rest)
        if verb in _PLANNED_ELSEWHERE:
            continue  # `outrec_plan`, `include_plan`, `sum_plan`, sort_tasks
        if verb == "OPTION":
            for word in _split_top_level(operands):
                if word == "COPY":
                    copy = True
                elif not _record_limit(verb, word, limits) and not _ignored_operand(
                    word, limits
                ):
                    raise UtilityGap(f"OPTION {operands} is not emulated")
            continue
        if verb in ("SORT", "MERGE"):
            seen_sort = True
            parsed_key, is_copy = _parse_sort_operands(verb, operands, limits)
            if is_copy:
                copy = True
            else:
                key = parsed_key
            continue
        raise UtilityGap(f"{verb} is not emulated")
    if not seen_sort and not copy:
        raise UtilityGap("no SORT, MERGE or OPTION COPY statement")
    return (
        None if copy else key,
        limits.get("SKIPREC", 0),
        limits.get("STOPAFT"),
        {name: limits[name] for name in _EXACT_COUNTS if name in limits},
    )


def sort_key(
    statements: list[tuple[str, str]],
) -> Callable[[bytes], tuple[Any, ...]] | None:
    """The record key of a SORT/MERGE (None for a copy).

    Raises:
        UtilityGap: A control statement the emulation does not do.
    """
    return sort_plan(statements)[0]


#: The last byte of a negative ZD key, in GnuCOBOL's form and in the
#: mainframe's (a z/OS file transcoded to ASCII), and of a positive one in
#: the mainframe's; the position in each is the digit.
_ZD_NEGATIVE = ("pqrstuvwxy", "}JKLMNOPQR")
_ZD_POSITIVE = "{ABCDEFGHI"


def _zoned(raw: bytes) -> int:
    digits = raw.decode("latin-1")
    sign = 1
    last = digits[-1:] if digits else ""
    for negative in _ZD_NEGATIVE:
        if last and last in negative:
            sign = -1
            digits = digits[:-1] + str(negative.index(last))
    if last and last in _ZD_POSITIVE:
        digits = digits[:-1] + str(_ZD_POSITIVE.index(last))
    try:
        return sign * int(digits or "0")
    except ValueError as exc:
        raise UtilityGap(f"ZD sort key {raw!r} is not zoned decimal") from exc


class _Descending:
    __slots__ = ("value",)

    def __init__(self, value: object) -> None:
        self.value = value

    def __lt__(self, other: _Descending) -> bool:
        return bool(other.value < self.value)  # type: ignore[operator]

    def __eq__(self, other: object) -> bool:
        return isinstance(other, _Descending) and other.value == self.value


def _ch_value(raw: bytes, position: int, length: int) -> bytes:
    """A CH key's bytes in EBCDIC order (records stay as they are).

    Raises:
        UtilityGap: The key holds a byte other than printable ASCII, X'00'
            or X'FF'. Comparing such keys raw and the rest in EBCDIC would
            give an order neither code has.
    """
    if raw.translate(None, _CHARACTER_BYTES):
        shown = raw[:_SHOWN_KEY_BYTES].hex().upper()
        more = "..." if len(raw) > _SHOWN_KEY_BYTES else ""
        raise UtilityGap(
            f"CH key {position},{length} holds non-character bytes "
            f"(X'{shown}'{more}); EBCDIC order for them is not emulated; "
            "declare the key as BI if it holds binary data"
        )
    return raw.translate(_EBCDIC_ORDER)


def _packed(raw: bytes) -> int:
    """A PD field's value: two digits a byte, the last half-byte its sign
    (X'D' and X'B' negative)."""
    nibbles = raw.hex().upper()
    digits, sign = nibbles[:-1], nibbles[-1:]
    if not digits.isdigit() or sign not in "ABCDEF":
        raise UtilityGap(f"PD sort key X'{nibbles}' is not packed decimal")
    return -int(digits) if sign in "DB" else int(digits)


def _float(raw: bytes) -> float:
    """An FL field: a 4- or 8-byte binary floating-point number."""
    if len(raw) == 4:
        value = float(struct.unpack(">f", raw)[0])
    elif len(raw) == 8:
        value = float(struct.unpack(">d", raw)[0])
    else:
        raise UtilityGap(f"FL sort key of {len(raw)} bytes is not emulated (4 or 8)")
    if math.isnan(value):
        raise UtilityGap(f"FL sort key X'{raw.hex().upper()}' is NaN")
    return value


def _free_form(raw: bytes, signed: bool) -> int:
    """A UFF / SFF field: its digits read left to right, every other
    character ignored (a currency sign, commas, blanks); for SFF a `-`
    or `)` anywhere makes it negative."""
    text = raw.decode("latin-1")
    digits = "".join(char for char in text if char.isdigit())
    value = int(digits or "0")
    return -value if signed and ("-" in text or ")" in text) else value


#: What each numeric format's field compares as.
_NUMERIC: dict[str, Callable[[bytes], Any]] = {
    "ZD": lambda raw: _zoned(raw),
    "BI": lambda raw: int.from_bytes(raw, "big"),
    "FI": lambda raw: int.from_bytes(raw, "big", signed=True),
    "PD": lambda raw: _packed(raw),
    "FL": lambda raw: _float(raw),
    "UFF": lambda raw: _free_form(raw, signed=False),
    "SFF": lambda raw: _free_form(raw, signed=True),
}


def _field_value(record: bytes, position: int, length: int, form: str) -> Any:
    """What a field of `record` in format `form` compares as."""
    # A field past the end of a short (blank-stripped) line reads blanks.
    raw = record[position - 1 : position - 1 + length].ljust(length, b" ")
    numeric = _NUMERIC.get(form)
    if numeric is not None:
        return numeric(raw)
    return _ch_value(raw, position, length)


def _ch_field_padded(record: bytes, position: int, length: int, width: int) -> bytes:
    """A CH field sliced to *length* and right-padded with blanks to *width*."""
    raw = record[position - 1 : position - 1 + length].ljust(length, b" ")
    return _ch_value(raw.ljust(width, b" "), position, length)


def _record_key(
    fields: list[tuple[int, int, str, str]],
) -> Callable[[bytes], tuple[Any, ...]]:
    def key(record: bytes) -> tuple[Any, ...]:
        parts: list[object] = []
        for position, length, form, order in fields:
            value = _field_value(record, position, length, form)
            parts.append(_Descending(value) if order == "D" else value)
        return tuple(parts)

    return key


# -- INCLUDE / OMIT ---------------------------------------------------------

_COMPARE: dict[str, Callable[[Any, Any], bool]] = {
    "EQ": operator.eq,
    "NE": operator.ne,
    "GT": operator.gt,
    "GE": operator.ge,
    "LT": operator.lt,
    "LE": operator.le,
}
_FORMATS = ("CH", "ZD", "BI", "PD", "FI", "FL", "UFF", "SFF")
_CONSTANT_RE = re.compile(r"C'((?:[^']|'')*)'", re.IGNORECASE)
_Test = Callable[[bytes], bool]


def _is_field(items: list[str], i: int) -> bool:
    return (
        i + 2 < len(items)
        and items[i].isdigit()
        and items[i + 1].isdigit()
        and items[i + 2].upper() in _FORMATS
    )


def _comparison(items: list[str], i: int) -> tuple[_Test, int]:
    """One ``p,l,f,OP,operand`` of a COND starting at `items[i]`, and the
    index after it. The operand is a ``C'...'`` constant (a CH field), a
    number (a ZD or BI field) or another field of the same format."""
    shown = ",".join(items[i : i + 5])
    if not _is_field(items, i) or i + 4 >= len(items):
        raise UtilityGap(f"COND {shown} is not emulated")
    position, length, form = int(items[i]), int(items[i + 1]), items[i + 2].upper()
    compare = _COMPARE.get(items[i + 3].upper())
    if compare is None:
        raise UtilityGap(f"COND {shown} is not emulated")
    other = items[i + 4]
    constant = _CONSTANT_RE.fullmatch(other)
    value: Any
    if _is_field(items, i + 4) and items[i + 6].upper() == form:
        at, size = int(other), int(items[i + 5])
        if form == "CH" and length != size:
            width = max(length, size)
            return (
                lambda record: compare(
                    _ch_field_padded(record, position, length, width),
                    _ch_field_padded(record, at, size, width),
                ),
                i + 7,
            )
        return (
            lambda record: compare(
                _field_value(record, position, length, form),
                _field_value(record, at, size, form),
            ),
            i + 7,
        )
    if constant is not None and form == "CH":
        text = constant.group(1).replace("''", "'").encode("latin-1")
        if len(text) > length:
            raise UtilityGap(f"COND {shown}: the constant is longer than the field")
        value = _ch_value(text.ljust(length, b" "), position, length)
    elif re.fullmatch(r"[+-]?\d+", other) and form != "CH":
        value = int(other)
    else:
        raise UtilityGap(f"COND {shown} is not emulated")
    return (
        lambda record: compare(_field_value(record, position, length, form), value),
        i + 5,
    )


def _condition(items: list[str]) -> _Test:
    """Comparisons joined by AND and OR (AND first), with no nesting."""
    groups: list[list[_Test]] = [[]]
    i = 0
    while i < len(items):
        test, i = _comparison(items, i)
        groups[-1].append(test)
        if i == len(items):
            break
        joiner = items[i].upper()
        if joiner in ("OR", "|"):
            groups.append([])
        elif joiner not in ("AND", "&"):
            raise UtilityGap(f"COND ...,{items[i]},... is not emulated")
        i += 1
        if i == len(items):
            raise UtilityGap(f"COND ends with {joiner}")
    return lambda record: any(all(test(record) for test in group) for group in groups)


def include_plan(statements: list[tuple[str, str]]) -> _Test | None:
    """Whether a record is kept by the ``INCLUDE COND=(...)`` or ``OMIT
    COND=(...)`` statement, None without one.

    Raises:
        UtilityGap: A condition the emulation does not do (a nested group,
            a format other than CH, ZD or BI, COND=ALL, FORMAT=).
    """
    found = [(verb, rest) for verb, rest in statements if verb in ("INCLUDE", "OMIT")]
    if not found:
        return None
    if len(found) > 1:
        raise UtilityGap("more than one INCLUDE or OMIT statement")
    verb, rest = found[0]
    operand = _operand_field(rest)
    match = re.match(r"^COND=\((?P<items>.*)\)$", operand, re.IGNORECASE | re.DOTALL)
    if match is None:
        raise UtilityGap(f"{verb} {operand}".strip() + " is not emulated")
    items = [item.strip() for item in _split_top_level(match.group("items"), ",")]
    if any(item.startswith("(") for item in items):
        raise UtilityGap(f"{verb} {operand}: a nested condition is not emulated")
    test = _condition(items)
    if verb == "OMIT":
        return lambda record: not test(record)
    return test


def _selected(data: bytes, keep: _Test, record_length: int | None) -> bytes:
    """The records of `data` an INCLUDE or OMIT keeps."""
    return b"".join(
        record
        for record in split_records(data, record_length)
        if keep(record[:-1] if record.endswith(b"\n") else record)
    )


def check_sort(statements: list[tuple[str, str]]) -> None:
    """Raise `UtilityGap` for SORT control statements `sort_data` would not
    do, without any data (OUTFIL and JOINKEYS: `sort_tasks.check_sort`)."""
    SortPlan(statements)


def _line_bodies(data: bytes) -> list[bytes]:
    """The lines of newline-terminated *data*, without their line ends; a CR
    before the newline is part of a CRLF line ending, not record data."""
    return [
        line[:-1] if line.endswith(b"\r") else line for line in data[:-1].split(b"\n")
    ]


def line_framed(data: bytes, record_length: int | None) -> bool:
    """Whether *data* is LINE SEQUENTIAL: newline-terminated records (a
    CRLF ending included), none longer than the LRECL when one is known
    (GnuCOBOL strips trailing blanks, so lines may be shorter, #441)."""
    if not data.endswith(b"\n"):
        return False
    if record_length is None:
        return True
    return all(len(line) <= record_length for line in _line_bodies(data))


def split_records(data: bytes, record_length: int | None) -> list[bytes]:
    """The records of *data*: newline-framed lines (each keeping its newline)
    when the data is LINE SEQUENTIAL, else LRECL-sized chunks. Framing that
    cannot be told for certain is a gap, never a guess."""
    if not data:
        return []
    if line_framed(data, record_length):
        return [line + b"\n" for line in _line_bodies(data)]
    if record_length:
        if len(data) % record_length:
            raise UtilityGap(
                f"{len(data)} bytes is not a whole number of {record_length}-byte records"
            )
        return [data[i : i + record_length] for i in range(0, len(data), record_length)]
    if b"\n" in data:
        raise UtilityGap("records are neither newline-terminated nor of a known LRECL")
    raise UtilityGap("record length unknown (no LRECL on the DD) for a sort")


def _without_newline(
    key: Callable[[bytes], tuple[Any, ...]],
) -> Callable[[bytes], tuple[Any, ...]]:
    """*key* over a line record, its newline dropped (a key reaching past a
    short line reads blanks: see :func:`_record_key`)."""

    def stripped(record: bytes) -> tuple[Any, ...]:
        return key(record[:-1] if record.endswith(b"\n") else record)

    return stripped


def refit_records(data: bytes, from_length: int, to_length: int) -> bytes:
    """*data*'s fixed *from_length* records, each padded with blanks or cut
    to *to_length* (DFSORT's PAD=RC0 / TRUNC=RC0, #460). Line-sequential
    data keeps its lines as they are."""
    if not data or line_framed(data, from_length):
        return data
    return b"".join(
        record[:to_length].ljust(to_length, b" ")
        for record in split_records(data, from_length)
    )


def _check_exact_count(name: str, exact: dict[str, int], count: int) -> None:
    if name in exact and exact[name] != count:
        raise SortTerminated(
            f"ICE047A: {name}={exact[name]} is an exact record count, but the "
            f"sort has {count} records; DFSORT ends the step with RC 16 "
            f"(code {name}=E{exact[name]} for an estimate)"
        )


_SYMBOL_RE = re.compile(r"^\s*([A-Za-z@#$][A-Za-z0-9@#$_-]*)\s*,\s*(.+?)\s*$")


def _operand_end(line: str) -> int:
    """Where the operand field of a control statement line ends: past its
    label and operation (a remark may follow)."""
    start = line.find(" ") if not line[:1].isspace() else 0
    if start < 0:
        return len(line)
    rest = line[start:].lstrip()
    first = rest.split(" ", 1)[0]
    if first.upper() in _DFSORT_VERBS:
        rest = rest[len(first) :].lstrip()
    return len(line) - len(rest) + len(_operand_field(rest))


def _replace_in_card(line: str, replace: Callable[[str], str], marked: bool) -> str:
    """*line* with its symbols replaced in columns 1-71 (column 72 marks a
    continuation, 73-80 are free); comment lines kept as they are. *marked*:
    the line before had a nonblank column 72.

    Raises:
        UtilityGap: The replacement would move the columns a column-72
            continuation reads, or push the operand field past column 71.
    """
    body = line[:71]
    new = body if line.startswith("*") else _outside_quotes(body, replace)
    if new == body:
        return line
    if marked or line[71:72].strip():
        raise UtilityGap(
            "a DFSORT symbol in a statement continued in column 72 is not "
            "emulated (replacing it moves the columns)"
        )
    new = new.rstrip()
    if len(new) > 71:
        end = _operand_end(new)
        if end > 71:
            raise UtilityGap(
                f"{new.strip()!r} runs past column 71 once symbols are replaced"
            )
        new = new[:end]  # only the remark ran past column 71
    return new


def apply_symnames(lines: list[str], symnames: list[str]) -> list[str]:
    """*lines* with each DFSORT symbol a SYMNAMES DD defines (``NAME,p,l,f``,
    ``NAME,p,l``) replaced by its position, length and format, and each one
    for a character constant (``NAME,C'text'``) by the constant; comment
    lines (``*``) and blank ones skipped. Any other symbol is a gap."""
    symbols: dict[str, str] = {}
    for raw in symnames:
        line = raw[:80].rstrip()
        if not line.strip() or line.lstrip().startswith("*"):
            continue
        match = _SYMBOL_RE.match(line)
        if match is None:
            raise UtilityGap(f"cannot read SYMNAMES statement {line.strip()!r}")
        name = match.group(1).upper()
        constant = _CONSTANT_RE.match(match.group(2))
        if constant is not None:
            symbols[name] = "C" + constant.group(0)[1:]
            continue
        value = match.group(2).split()[0]
        if not re.fullmatch(r"\d+,\d+(,[A-Z]{2})?", value.upper()):
            raise UtilityGap(f"SYMNAMES {name}={value} is not emulated")
        symbols[name] = value.upper()
    if not symbols:
        return lines
    pattern = re.compile(
        r"(?<![A-Za-z0-9@#$_-])("
        + "|".join(re.escape(n) for n in sorted(symbols, key=len, reverse=True))
        + r")(?![A-Za-z0-9@#$_-])",
        re.IGNORECASE,
    )

    def replace(text: str) -> str:
        return pattern.sub(lambda m: symbols[m.group(1).upper()], text)

    out: list[str] = []
    marked = False
    for line in lines:
        out.append(_replace_in_card(line, replace, marked))
        marked = bool(line[71:72].strip()) and not line.startswith("*")
    return out


def _constant(value: bytes) -> Callable[[bytes], bytes]:
    def piece(_record: bytes) -> bytes:
        return value

    return piece


def _field(start: int, length: int) -> Callable[[bytes], bytes]:
    def piece(record: bytes) -> bytes:
        return record[start - 1 : start - 1 + length].ljust(length, b" ")

    return piece


_EDIT_RE = re.compile(r"EDIT=\((.*)\)", re.IGNORECASE | re.DOTALL)


def _edited(start: int, length: int, pattern: str) -> Callable[[bytes], bytes]:
    """A ZD field shown through ``EDIT=(pattern)``: ``T`` a digit, ``I`` a
    digit blank while it is a leading zero, any other character itself
    (blank before the first digit shown). A sign (``S``) is a gap."""
    if "S" in pattern.upper() or not re.search("[IT]", pattern, re.IGNORECASE):
        raise UtilityGap(f"OUTREC EDIT=({pattern}) is not emulated")
    places = sum(1 for c in pattern.upper() if c in "IT")

    def piece(record: bytes) -> bytes:
        number = abs(_zoned(_field(start, length)(record)))
        digits = iter(str(number).rjust(places, "0")[-places:])
        out, shown = "", False
        for char in pattern:
            if char.upper() in "IT":
                digit = next(digits)
                shown = shown or char.upper() == "T" or digit != "0"
                out += digit if shown else " "
            else:
                out += char if shown else " "
        return out.encode("latin-1")

    return piece


def _outrec_field(
    start: int, length: int, following: list[str]
) -> tuple[Callable[[bytes], bytes], int, int]:
    """The piece for OUTREC's ``p,l``, its byte width, and how many of the
    items after it belong to it: a format (``p,l,ZD``, as a DFSORT symbol
    gives it) and, for ZD, an ``EDIT=(...)``."""
    form = following[0].strip().upper() if following else ""
    if form not in _FORMATS:
        return _field(start, length), length, 0
    edit = _EDIT_RE.fullmatch(following[1].strip()) if len(following) > 1 else None
    if edit is None:
        return _field(start, length), length, 1
    if form != "ZD":
        raise UtilityGap(f"OUTREC {start},{length},{form},EDIT= is not emulated")
    pattern = edit.group(1)
    return _edited(start, length, pattern), len(pattern.encode("latin-1")), 2


Pieces = list[tuple[int | None, int, Callable[[bytes], bytes]]]


def _parse_outrec(
    statements: list[tuple[str, str]], statement: str = "OUTREC"
) -> Pieces | None:
    """Parse OUTREC (or INREC) into ``(column, byte_width, piece_fn)``
    entries, or None."""
    found = [rest for verb, rest in statements if verb == statement]
    if not found:
        return None
    if len(found) > 1:
        raise UtilityGap(f"more than one {statement} statement")
    operand = _operand_field(found[0])
    match = re.match(r"^(?:FIELDS|BUILD)=\((?P<items>.*)\)$", operand, re.IGNORECASE)
    if match is None:
        raise UtilityGap(f"{statement} {operand} is not emulated")
    _no_semicolon_within(statement, operand)
    return parse_build_items(match.group("items"))


def parse_build_items(text: str) -> Pieces:
    """The pieces of a ``BUILD=(...)`` item list (OUTREC, INREC, OUTFIL)."""
    pieces: Pieces = []
    items = _split_top_level(text, ",")
    i = 0
    while i < len(items):
        raw = items[i].strip()
        column: int | None = None
        if re.fullmatch(r"\d+:.+", raw, re.DOTALL):
            head, raw = raw.split(":", 1)
            column = int(head)
        item = raw.upper()
        if re.fullmatch(r"\d*X", item):
            count = int(item[:-1] or 1)
            pieces.append((column, count, _constant(b" " * count)))
            i += 1
            continue
        constant = re.fullmatch(r"(\d*)C'((?:[^']|'')*)'", raw, re.IGNORECASE)
        if constant is not None:
            times = int(constant.group(1) or 1)
            text = constant.group(2).replace("''", "'")
            value = text.encode("latin-1") * times
            pieces.append((column, len(value), _constant(value)))
            i += 1
            continue
        if item.isdigit() and i + 1 < len(items) and items[i + 1].strip().isdigit():
            start, length = int(item), int(items[i + 1])
            piece, width, used = _outrec_field(start, length, items[i + 2 : i + 4])
            pieces.append((column, width, piece))
            i += 2 + used
            continue
        raise UtilityGap(f"BUILD item {items[i]!r} is not emulated")
    return pieces


def pieces_width(pieces: Pieces, statement: str = "OUTREC") -> int:
    """Output byte width of parsed BUILD/FIELDS *pieces*."""
    width = 0
    for column, piece_width, _ in pieces:
        if column is not None:
            if column - 1 < width:
                raise UtilityGap(
                    f"{statement} column {column} overlaps an earlier item"
                )
            width = column - 1
        width += piece_width
    return width


def outrec_width(
    statements: list[tuple[str, str]], statement: str = "OUTREC"
) -> int | None:
    """Output byte width of an OUTREC (or INREC) statement, or None without one."""
    pieces = _parse_outrec(statements, statement)
    if pieces is None:
        return None
    return pieces_width(pieces, statement)


def outrec_plan(
    statements: list[tuple[str, str]], statement: str = "OUTREC"
) -> Callable[[bytes], bytes] | None:
    """The record builder of an `OUTREC FIELDS=(...)` / `OUTREC BUILD=(...)`
    statement (or `INREC`), None without one.

    Raises:
        UtilityGap: An OUTREC item the emulation does not do.
    """
    pieces = _parse_outrec(statements, statement)
    return None if pieces is None else build_plan(pieces)


def build_plan(pieces: Pieces) -> Callable[[bytes], bytes]:
    """The record builder of parsed BUILD pieces."""

    def build(record: bytes) -> bytes:
        out = b""
        for column, _, piece in pieces:
            if column is not None:
                if column - 1 < len(out):
                    raise UtilityGap(f"OUTREC column {column} overlaps an earlier item")
                out = out.ljust(column - 1, b" ")
            out += piece(record)
        return out

    return build


def _fit_record(record: bytes, out_length: int | None) -> bytes:
    return record[:out_length].ljust(out_length, b" ") if out_length else record


def _apply_outrec(
    records: list[bytes],
    build: Callable[[bytes], bytes],
    framed: bool,
    out_length: int | None,
) -> bytes:
    out: list[bytes] = []
    for record in records:
        if framed:
            built = _fit_record(build(record.rstrip(b"\n")), out_length)
            out.append(built.rstrip(b" ") + b"\n")
        else:
            out.append(_fit_record(build(record), out_length))
    return b"".join(out)


def sum_plan(statements: list[tuple[str, str]]) -> bool:
    """Whether a ``SUM FIELDS=NONE`` statement drops every record but the
    first of each key.

    Raises:
        UtilityGap: A SUM of fields (adding numbers is not emulated), or
            more than one SUM.
    """
    found = [_operand_field(rest) for verb, rest in statements if verb == "SUM"]
    if not found:
        return False
    if len(found) > 1:
        raise UtilityGap("more than one SUM statement")
    if found[0].upper().replace(" ", "") not in ("FIELDS=NONE", "FIELDS=(NONE)"):
        raise UtilityGap(f"SUM {found[0]} is not emulated (only FIELDS=NONE)")
    return True


class SortPlan:
    """Every record-level step of a sort's main task, in DFSORT's order:
    SKIPREC/STOPAFT, INCLUDE/OMIT, INREC, SORT, SUM, then OUTREC."""

    def __init__(self, statements: list[tuple[str, str]]) -> None:
        self.keep = include_plan(statements)
        self.key, self.skip, self.stop, self.exact = sort_plan(statements)
        self.inrec = outrec_plan(statements, "INREC")
        self.outrec = outrec_plan(statements)
        self.dedupe = sum_plan(statements)
        if self.keep is not None and (self.skip or self.stop is not None):
            raise UtilityGap(
                "INCLUDE or OMIT with SKIPREC= or STOPAFT= is not emulated"
            )
        if self.dedupe and self.key is None:
            raise UtilityGap("SUM FIELDS=NONE with a copy (no sort key)")

    @property
    def changes_nothing(self) -> bool:
        return (
            self.keep is None
            and self.inrec is None
            and self.outrec is None
            and self.key is None
            and not self.skip
            and self.stop is None
            and not self.exact
        )

    def records(
        self, data: bytes, record_length: int | None
    ) -> tuple[list[bytes], bool]:
        """The records after the sort and SUM, before OUTREC, and whether
        they are newline-framed (each keeps its newline then)."""
        framed = bool(data) and line_framed(data, record_length)
        records = split_records(data, record_length)
        stop = self.stop
        read = len(records) if stop is None else min(len(records), self.skip + stop)
        # SIZE=n checks records read from SORTIN before INCLUDE/OMIT filtering.
        _check_exact_count("SIZE", self.exact, read)
        # SKIPREC= / STOPAFT= pick the input records before the sort (#463).
        if self.skip or stop is not None:
            end = None if stop is None else self.skip + stop
            records = records[self.skip : end]
        keep = self.keep
        if keep is not None:
            records = [r for r in records if keep(_bare(r, framed))]
        _check_exact_count("FILSZ", self.exact, len(records))
        if self.inrec is not None:
            records = _rebuilt(records, self.inrec, framed)
        if self.key is not None:
            key = _without_newline(self.key) if records and framed else self.key
            # A stable sort, as DFSORT's EQUALS: equal keys keep their order.
            records = sorted(records, key=key)
            if self.dedupe:
                records = _first_of_each_key(records, key)
        return records, framed


def _bare(record: bytes, framed: bool) -> bytes:
    return record[:-1] if framed and record.endswith(b"\n") else record


def _rebuilt(
    records: list[bytes], build: Callable[[bytes], bytes], framed: bool
) -> list[bytes]:
    """INREC: each record rebuilt, a framed one keeping its newline."""
    if not framed:
        return [build(record) for record in records]
    return [build(_bare(record, True)).rstrip(b" ") + b"\n" for record in records]


def _first_of_each_key(
    records: list[bytes], key: Callable[[bytes], tuple[Any, ...]]
) -> list[bytes]:
    """SUM FIELDS=NONE on sorted records: the first of each key stays."""
    out: list[bytes] = []
    last: tuple[Any, ...] | None = None
    for record in records:
        value = key(record)
        if out and value == last:
            continue
        out.append(record)
        last = value
    return out


def sort_data(
    data: bytes,
    statements: list[tuple[str, str]],
    record_length: int | None,
    out_length: int | None = None,
) -> bytes:
    """The sorted (or copied) records; with an OUTREC, rebuilt and fitted to
    *out_length* (SORTOUT's LRECL) when known."""
    plan = SortPlan(statements)
    if plan.changes_nothing:
        return data
    records, framed = plan.records(data, record_length)
    if plan.outrec is not None:
        return _apply_outrec(records, plan.outrec, framed, out_length)
    return b"".join(records)
