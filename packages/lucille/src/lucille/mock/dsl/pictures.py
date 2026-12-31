"""How a recorded value is rendered for a `.cut` file, and the PICTURE and
data-name facts it depends on: numeric scale, numeric-edited and
alphanumeric pictures, P scaling, condition names, table, address and
clock-filled fields.

Shared by the generator (`dsl.generator`), the build (`engine.build`,
`engine.csv_rows`) and the reports (`report.record_rewrite`,
`report.json_report`), so it sits in `dsl`, below all of them.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterable
from typing import TYPE_CHECKING, Any

from lucille.mock._decimal import delocalize_numeric, localize_numeric
from lucille.mock._qualified import qualified_lookup
from lucille.mock.analysis.mock_surface import CLOCK_ACCEPT_SOURCES
from lucille.mock.splicer.captures import _data_item_index
from lucille.mock.splicer.reset import _POINTER_USAGES

if TYPE_CHECKING:
    from lucille.cobol.ast import CobolProgram

logger = logging.getLogger(__name__)


_NUMERIC_RE = re.compile(r"^-?\d+(\.\d+)?$")
# How GnuCOBOL -std=mvs (the only mode lu mock compiles in, see
# runtime/docker_toolchain.py) DISPLAYs a plain numeric item: its digits
# with NO decimal point for an implied `V`, and -- for a signed item -- a
# separate sign, trailing for USAGE DISPLAY (`005+`, `00350-`) and leading
# for binary/packed (`+00007`). Verified against the lucille-cobc
# container (GnuCOBOL 3.2). A decimal point is accepted too, for a runtime
# configured with pretty-display.
_RAW_NUMERIC_RE = re.compile(
    r"^(?P<lead>[+-]?)(?P<int>\d+)(?:\.(?P<frac>\d+))?(?P<trail>[+-]?)$"
)
_PICTURE_REPEAT_RE = re.compile(r"(.)\((\d+)\)")
# C0/C1 controls, DEL and the Unicode line/paragraph separators: none can
# be written raw into a quoted `.cut` literal (see render_expect_value).
_CONTROL_CHAR_RE = re.compile("[\x00-\x1f\x7f-\x9f\u2028\u2029]")


def numeric_scale(picture: str | None) -> int | None:
    """Digits after the implied decimal point for a plain numeric PICTURE
    (`S9(3)V99` -> 2, `9(5)` -> 0), or None for anything else -- an
    alphanumeric or numeric-edited PICTURE, or one with `P` scaling, whose
    DISPLAY text this module does not re-interpret."""
    if not picture:
        return None
    expanded = _PICTURE_REPEAT_RE.sub(
        lambda m: m.group(1) * int(m.group(2)), picture.upper()
    )
    body = expanded[1:] if expanded.startswith("S") else expanded
    if not body or set(body) - {"9", "V"} or body.count("V") > 1:
        return None
    _, _, fraction = body.partition("V")
    return len(fraction)


def _render_numeric(raw_value: str, scale: int) -> str | None:
    """Rebuild a COBOL numeric literal from a plain numeric item's raw
    DISPLAY text (see _RAW_NUMERIC_RE), or None if the text is not that
    shape (e.g. a field left holding non-numeric bytes)."""
    m = _RAW_NUMERIC_RE.match(raw_value)
    if m is None or (m.group("lead") and m.group("trail")):
        return None
    digits = m.group("int")
    if m.group("frac") is not None:
        digits = f"{digits}.{m.group('frac')}"
    elif scale:
        if len(digits) <= scale:
            digits = digits.rjust(scale + 1, "0")
        digits = f"{digits[:-scale]}.{digits[-scale:]}"
    negative = "-" in (m.group("lead"), m.group("trail"))
    return f"-{digits}" if negative else digits


def render_expect_value(
    raw_value: str, picture: str | None = None, *, decimal_comma: bool = False
) -> str:
    """Render one RECORDed field's raw DISPLAY text as `.cut` `EXPECT`
    value text.

    A plain numeric-looking value is rendered bare (`12345`, `-3.50`);
    anything else is quoted, with trailing spaces trimmed and embedded `"`
    doubled the same way `driver._display_text` already escapes one.
    Trimming trailing spaces changes no runtime behavior: COBOL's `=`
    comparison pads the shorter of two operands with spaces before
    comparing, so `WS-NAME = "SMITH"` and `WS-NAME = "SMITH    "` are the
    identical comparison against a fixed-width alphanumeric field.

    This decides bare-vs-quoted from the observed text's own shape, not by
    resolving the field's PICTURE -- see the design doc's "Value
    formatting" section for why, and for the flagged numeric-edited
    PICTURE caveat (`PIC ZZZ9`-style fields render leading spaces/`$`/`,`
    and so fall to the quoted path here, not yet empirically verified
    against a real EXPECT comparison for that PICTURE family).

    `picture`, when the recorded field's PICTURE is known, is what makes a
    plain numeric item render correctly: under `-std=mvs` DISPLAY drops
    the implied decimal point and prints a separate sign (`00350-` for
    -3.50 in a `S9(3)V99`), which the text-shape check alone would turn
    into a quoted literal (or, for an unsigned `9(3)V99`, the bare but
    100x-too-large `00350`) -- a golden that fails on the very next run.

    `decimal_comma` (`DECIMAL-POINT IS COMMA`, issue #230): the program
    DISPLAYs `00125,00` and must be given `125,00` back -- a period there
    is a sentence end and the next run does not compile.
    """
    numeric_text = delocalize_numeric(raw_value, decimal_comma)
    scale = numeric_scale(picture)
    if scale is not None:
        rendered = _render_numeric(numeric_text, scale)
        if rendered is not None:
            return localize_numeric(rendered, decimal_comma)
    if _NUMERIC_RE.match(numeric_text) and not is_alphanumeric_picture(picture):
        return localize_numeric(numeric_text, decimal_comma)
    # Spaces only: str.rstrip() also strips X'09'-X'0D' and X'1C'-X'1F',
    # which are ordinary field data (X'0C' ends every positive packed
    # zero), and dropping them wrote a golden that failed the next run
    # (issue #194). COBOL's space padding makes only spaces insignificant.
    trimmed = raw_value.rstrip(" ")
    if not trimmed:
        # `""` is a zero-length literal: GnuCOBOL warns and assumes a
        # space, IBM Enterprise COBOL rejects it. SPACES is the same
        # comparison and valid everywhere.
        return "SPACES"
    if _CONTROL_CHAR_RE.search(trimmed) and "\ufffd" not in trimmed:
        # A control byte (X'0C' and friends are ordinary field data) cannot
        # sit raw inside a quoted golden: the .cut is split into lines on
        # form feed / VT / NEL too, so the EXPECT line itself broke apart
        # and the rewritten file no longer parsed. A hexadecimal literal
        # carries the same bytes and compares the same way (alphanumeric,
        # space-padded).
        return f'X"{trimmed.encode("utf-8").hex().upper()}"'
    escaped = trimmed.replace('"', '""')
    return f'"{escaped}"'


def display_numeric_value(
    raw_value: str, picture: str | None, *, decimal_comma: bool = False
) -> str | None:
    """The value a plain numeric item holds, read from its raw DISPLAY
    text: the implied decimal point placed, the sign applied, `P` scaling
    positions put back (`123` in a `9(3)PP` is 12300, `12+` in a `SVPP99`
    is 0.0012) and leading zeros dropped. None when `picture` is not a
    plain numeric PICTURE (`9`, `V`, `P`, `S`) or the text is not that
    shape, so the caller keeps the raw text (issue #374)."""
    if not picture or is_alphanumeric_picture(picture):
        return None
    expanded = _PICTURE_REPEAT_RE.sub(
        lambda m: m.group(1) * int(m.group(2)), picture.upper()
    )
    body = expanded[1:] if expanded.startswith("S") else expanded
    if not body or set(body) - {"9", "V", "P"} or body.count("V") > 1:
        return None
    m = _RAW_NUMERIC_RE.match(delocalize_numeric(raw_value, decimal_comma))
    if m is None or (m.group("lead") and m.group("trail")):
        return None
    digits = m.group("int")
    stripped = body.replace("V", "")
    leading_p = len(stripped) - len(stripped.lstrip("P"))
    trailing_p = len(stripped) - len(stripped.rstrip("P"))
    if (leading_p or trailing_p) and m.group("frac") is None:
        # GnuCOBOL 3.2 DISPLAYs only the stored digits (`12+` for .0012 in
        # a SVPP99); 3.1 pads them to the P positions with zeros (`0012+`,
        # `00123` for 12300 in a 9(3)PP). Keep the stored digits.
        stored = stripped.count("9")
        extra = len(digits) - stored
        if extra > 0:
            if set(digits[:extra]) != {"0"}:
                return None
            digits = digits[extra:]
    if m.group("frac") is not None:
        # A runtime set to pretty-display printed the point itself.
        whole, fraction = digits, m.group("frac")
    elif leading_p:
        # VPP99 / PP99: every digit sits after the point and the Ps.
        whole, fraction = "0", "0" * leading_p + digits
    else:
        scale = len(body.partition("V")[2])
        digits += "0" * trailing_p
        if scale:
            digits = digits.rjust(scale + 1, "0")
            whole, fraction = digits[:-scale], digits[-scale:]
        else:
            whole, fraction = digits, ""
    whole = whole.lstrip("0") or "0"
    value = f"{whole}.{fraction}" if fraction else whole
    if "-" in (m.group("lead"), m.group("trail")) and set(whole + fraction) != {"0"}:
        value = f"-{value}"
    return localize_numeric(value, decimal_comma)


def has_p_scaling(picture: str | None) -> bool:
    """Whether `picture` is a numeric PICTURE with `P` scaling positions
    (`9(3)PP`, `SVP9(2)`). DISPLAY prints only the stored digits of such
    an item (12300 in a `9(3)PP` shows as `00123`), so its recorded text
    is not the value it stands for and no golden can be built from it."""
    if not picture or is_alphanumeric_picture(picture):
        return False
    return "P" in _PICTURE_REPEAT_RE.sub(lambda m: m.group(1), picture.upper())


def is_alphanumeric_picture(picture: str | None) -> bool:
    """Whether `picture` is alphanumeric/alphabetic/national/DBCS (it
    holds an `X`, `A`, `N` or `G` symbol). A value recorded from such a
    field is compared as text, so it must be rendered quoted even when it
    looks numeric: `IF WS-X NOT = -3` or `NOT = 1.5` against a `PIC X`
    field holding `-3` / `1.5` is TRUE under GnuCOBOL (verified against
    the lucille-cobc container), so a bare golden fails on the very next
    run -- and a non-integer or signed literal compared with an
    alphanumeric item is not even valid COBOL."""
    if not picture:
        return False
    expanded = _PICTURE_REPEAT_RE.sub(
        lambda m: m.group(1) * int(m.group(2)), picture.upper()
    )
    return bool(set(expanded) & {"X", "A", "N", "G"})


def clock_value_fields(program: Any) -> dict[str, str]:
    """Uppercased data name -> what fills it from the system clock, for
    every `ACCEPT x FROM DATE/TIME/DAY/DAY-OF-WEEK` and `MOVE FUNCTION
    CURRENT-DATE TO x` in `program` (issue #240). Direct targets only: a
    value computed from one of them is not traced."""

    fields: dict[str, str] = {}
    try:
        statements = program.get_all_statements()
    except Exception:  # pragma: no cover - never break a run over this
        logger.debug("cannot list the program's statements", exc_info=True)
        return fields
    for statement in statements:
        kind = type(statement).__name__
        if kind == "IOAcceptStatement":
            words = str(getattr(statement, "from_source", "") or "").upper().split()
            target = str(getattr(statement, "target", "") or "").upper()
            if target and words and words[0] in CLOCK_ACCEPT_SOURCES:
                fields.setdefault(target, f"ACCEPT {target} FROM {words[0]}")
        elif kind == "MoveStatement":
            source = str(getattr(statement, "source", "") or "").upper()
            if re.search(r"(?<![A-Z0-9-])CURRENT-DATE(?![A-Z0-9-])", source):
                for target in getattr(statement, "targets", None) or []:
                    name = str(target).partition("(")[0].strip().upper()
                    if name:
                        fields.setdefault(name, "FUNCTION CURRENT-DATE")
    return fields


def _item_picture(item: dict[str, Any]) -> str | None:
    """The PICTURE an EXPECT on `item` compares by: its own for an
    elementary item, `X(length)` for a group (see `field_pictures`)."""
    if item.get("is_group"):
        length = item.get("byte_length")
        return f"X({length})" if length else "X"
    picture = item.get("picture")
    return str(picture) if picture else None


def field_pictures(
    program: CobolProgram | None, captures: Iterable[Any] = ()
) -> dict[str, str]:
    """Name (uppercased, unqualified) -> PICTURE for every elementary data
    item in `program`, plus every synthesized `UT-CAP-` capture target
    (`splicer.captures.CapturePlan`, which mirrors its source item's
    PICTURE) -- the names a `*> STUB EXPECT` can point at. A group item
    maps to `X(length)`: it is compared as alphanumeric text whatever its
    content, so `1.5` held in a group must render quoted, never bare
    (issue #194). Best-effort: a layout walk that fails leaves the map
    empty, and rendering falls back to the text-shape check.

    A name declared more than once (a record copybook COPYed for input and
    output, `AMT OF IN-REC` / `AMT OF OUT-REC`) keeps its plain key only
    when every declaration has the same PICTURE; each declaration is also
    keyed by its dotted qualified name (`OUT-REC.AMT`), which `picture_for`
    resolves an `OF`/`IN`-qualified data-name against. Without them every
    such field had no PICTURE at all: `--record-expectations` wrote the raw
    DISPLAY image as the golden (`-0002468` for -24.68), which failed the
    very next run, and the report showed that image instead of the
    value."""
    if program is None:
        return {}
    from lucille.cobol.api import (
        compute_program_data_items,
    )

    try:
        items = compute_program_data_items(program).get("items", [])
    except Exception:  # pragma: no cover - never break a run over this
        logger.debug("cannot list the program's data items", exc_info=True)
        return {}
    by_name: dict[str, set[str | None]] = {}
    pictures: dict[str, str] = {}
    for item in items:
        name = str(item.get("name") or "").upper()
        if not name or name == "FILLER":
            continue
        picture = _item_picture(item)
        by_name.setdefault(name, set()).add(picture)
        qualified = str(item.get("qualified_name") or "").upper()
        if picture is not None and "." in qualified:
            pictures[qualified] = picture
    for name, seen in by_name.items():
        if len(seen) == 1 and (picture := next(iter(seen))) is not None:
            pictures[name] = picture
    for plan in captures:
        # A capture shared by several call sites names them all ("WS-HIN,
        # WS-HOUT", one layout); a literal's names none. Either way the
        # synthesized declaration carries the PICTURE: without it a
        # `PIC S9(9) BINARY` capture recorded `"+0000000000"` quoted, and
        # the numeric field never equalled it on the next run.
        names = [name.strip().upper() for name in plan.source_name.split(",")]
        source_picture = next(
            (pictures[name] for name in names if name in pictures), None
        )
        if source_picture is None:
            match = _DECLARED_PICTURE_RE.search(plan.declaration)
            source_picture = match.group(1) if match else None
        if source_picture is not None:
            pictures[plan.target.upper()] = source_picture
    return pictures


#: The PICTURE of a synthesized capture declaration
#: (`01  UT-CAP-X  PIC S9(9) BINARY.`).
_DECLARED_PICTURE_RE = re.compile(r"\bPIC(?:TURE)?\s+(?:IS\s+)?([^\s.]+(?:\.[^\s.]+)*)")


_ADDRESS_USAGES = _POINTER_USAGES | {"INDEX"}


def address_fields(program: Any) -> set[str]:
    """Names (uppercased, unqualified) of every POINTER-family or INDEX
    item in `program` -- the stubs `build_recording_report` must not turn
    into an EXPECT. Best-effort like `field_pictures`."""

    try:
        index = _data_item_index(program)
    except Exception:  # pragma: no cover - never break a run over this
        logger.debug("cannot index the program's data items", exc_info=True)
        return set()
    return {
        name
        for name, item in index.items()
        if str(item.get("usage") or "").upper() in _ADDRESS_USAGES
    }


def table_fields(program: CobolProgram | None) -> set[str]:
    """Names (uppercased, unqualified) of the items declared only inside
    an OCCURS table (the item or a group above it carries the OCCURS):
    `DISPLAY LK-AMT` with no subscript does not compile, so a bare stub on
    one must be skipped before the driver is built (issue #474). A name
    also declared outside any table is left out. Best-effort like
    `field_pictures`."""
    if program is None:
        return set()
    from lucille.cobol.api import compute_program_data_items

    try:
        items = compute_program_data_items(program).get("items", [])
    except Exception:  # pragma: no cover - never break a run over this
        logger.debug("cannot list the program's data items", exc_info=True)
        return set()
    tables = {
        str(item.get("qualified_name") or "")
        for item in items
        if item.get("occurs") and item.get("qualified_name")
    }
    inside: set[str] = set()
    outside: set[str] = set()
    for item in items:
        name = str(item.get("name") or "").upper()
        if not name or name == "FILLER" or item.get("level") == 88:
            continue
        qualified = str(item.get("qualified_name") or "")
        in_table = any(
            qualified == table or qualified.startswith(table + ".") for table in tables
        )
        (inside if in_table else outside).add(name)
    return inside - outside


def condition_names(program: CobolProgram | None) -> set[str]:
    """Names (uppercased) of every level-88 condition-name in `program`
    (none of them can be DISPLAYed).

    When every declaration of a name in `program` is level 88, the plain
    unqualified name is kept; when a non-88 data item shares the same leaf
    name (e.g. an 88 `FLAG` under `A` and a `PIC X` `FLAG` under `B`), only
    the level-88 declarations' dotted qualified names (`A.WS-STAT.FLAG`) are
    returned so `qualified_member` resolves `FLAG OF A` as a condition-name
    and `FLAG OF B` as a regular field. Best-effort like `field_pictures`."""
    if program is None:
        return set()
    from lucille.cobol.api import compute_program_data_items

    try:
        items = compute_program_data_items(program).get("items", [])
    except Exception:  # pragma: no cover - never break a run over this
        logger.debug("cannot list the program's data items", exc_info=True)
        return set()
    non_88: set[str] = set()
    by_name: dict[str, set[str]] = {}
    for item in items:
        name = str(item.get("name") or "").upper()
        if not name or name == "FILLER":
            continue
        if item.get("level") == 88:
            qualified = str(item.get("qualified_name") or "").upper()
            by_name.setdefault(name, set()).add(qualified or name)
        else:
            non_88.add(name)
    result: set[str] = set()
    for name, qualifieds in by_name.items():
        if name in non_88:
            result.update(qualifieds)
        else:
            result.add(name)
    return result


_REPEAT_RE = re.compile(r"(.)\((\d+)\)")
#: Symbols only a numeric-edited PICTURE holds (with `CR`/`DB`).
_NUMERIC_EDITING = frozenset("Z*+-$,./B0")
#: Symbols of a plain (non-edited) numeric PICTURE.
_PLAIN_NUMERIC_PIC = frozenset("9SVP")


def is_numeric_edited_picture(picture: str) -> bool:
    """Whether `picture` is numeric-edited: digit positions plus editing
    symbols, with no alphanumeric, alphabetic or national symbol. `9(10)`
    is expanded first, so its repeat count is not read as an inserted 0.
    Any symbol outside `XANGUE` and plain numeric `9SVP` is a custom
    `SPECIAL-NAMES. CURRENCY SIGN IS` symbol (e.g. `PIC ###9`), consistent
    with `splicer/reset.py:_is_numeric`."""
    text = _REPEAT_RE.sub(lambda m: m.group(1) * int(m.group(2)), picture.upper())
    if not text or any(c in text for c in "XANGUE"):
        return False
    if "CR" in text or "DB" in text:
        return True
    if any(c in _NUMERIC_EDITING for c in text):
        return True
    return any(c not in _PLAIN_NUMERIC_PIC for c in text)


def _walk_data_items(
    node: Any, ancestors: tuple[str, ...] = ()
) -> Iterable[tuple[Any, tuple[str, ...]]]:
    for child in getattr(node, "children", None) or ():
        if getattr(child, "level", None) is None:
            continue
        name = str(getattr(child, "name", "") or "").upper()
        next_ancestors = (*ancestors, name) if name and name != "FILLER" else ancestors
        yield child, next_ancestors
        yield from _walk_data_items(child, next_ancestors)


def _blank_when_zero_fields(program: Any, captures: Any = ()) -> set[str]:
    """Names (uppercased; dotted qualified when ambiguous) of items carrying
    `BLANK WHEN ZERO` — COBOL defines `PIC 9(4) BLANK WHEN ZERO` as
    numeric-edited (stores spaces when zero), so EXPECT must de-edit it."""
    if program is None:
        return set()
    data = getattr(program, "get_division", lambda _n: None)("DATA")
    if data is None:
        return set()
    by_name: dict[str, set[bool]] = {}
    result: set[str] = set()
    for section in getattr(data, "sections", None) or ():
        for item, path in _walk_data_items(section):
            if not path or getattr(item, "level", None) == 88:
                continue
            leaf = path[-1]
            bwz = bool(getattr(item, "blank_when_zero", False))
            by_name.setdefault(leaf, set()).add(bwz)
            if bwz and len(path) > 1:
                result.add(".".join(path))
    for name, seen in by_name.items():
        if seen == {True}:
            result.add(name)
    for plan in captures:
        names = [name.strip().upper() for name in plan.source_name.split(",")]
        if any(name in result for name in names) or "BLANK" in plan.declaration.upper():
            result.add(plan.target.upper())
    return result


def numeric_edited_fields(program: Any, captures: Any = ()) -> set[str]:
    """Names (uppercased, unqualified) of every numeric-edited item in
    `program` (including `BLANK WHEN ZERO` items and custom `CURRENCY SIGN`
    pictures, plus capture targets mirroring one): an EXPECT on one with an
    unquoted number compares the de-edited value (issue #350).
    Best-effort like `field_pictures`."""
    edited = {
        name
        for name, picture in field_pictures(program, captures).items()
        if is_numeric_edited_picture(picture)
    }
    edited.update(_blank_when_zero_fields(program, captures))
    return edited


def picture_for(data_name: str, pictures: dict[str, str] | None) -> str | None:
    """Look a stub's data-name up in a name (uppercased, unqualified) ->
    PICTURE map, ignoring any subscript/reference-modification group: a
    table element shares its item's PICTURE. A reference-modified name is
    alphanumeric by definition, so it gets no PICTURE."""
    base, paren, subscript = data_name.partition("(")
    if base.strip().upper() in _SPECIAL_REGISTERS and not paren:
        return _SPECIAL_REGISTERS[base.strip().upper()]
    if not pictures:
        return None
    if paren and ":" in subscript:
        return None
    return qualified_lookup(base, pictures)


#: Special registers a stub can name, with the PICTURE their value has
#: (IBM: RETURN-CODE is a binary fullword), so a recorded value is a number.
_SPECIAL_REGISTERS = {"RETURN-CODE": "S9(9)"}


def leaf_name(data_name: str) -> str:
    """The item a (qualified, subscripted) data-name names, upper-cased:
    `CUST-ID OF OUT-REC (1)` -> `CUST-ID` (issue #252)."""
    words = data_name.partition("(")[0].split()
    return words[0].upper() if words else ""
