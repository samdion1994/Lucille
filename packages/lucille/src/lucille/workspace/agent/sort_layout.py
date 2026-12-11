"""DFSORT / SYNCSORT control statements laid over a record layout.

``SORT FIELDS=(263,16,CH,A)`` and ``OUTREC FIELDS=(1:263,16,17:1,262)``
name bytes, not fields. Given the input record's byte map (from the
COBOL program that reads the dataset), each sort key, INCLUDE / OMIT
test and reformatted output segment is said in field names, and the
input bytes the output leaves out are listed. Pure text work: the
caller finds the layout.

Exact by construction, or absent: a statement this cannot read (a
parsed edit mask, a variable-length ``p`` with no length, IFTHEN) is
named in ``not_mapped`` rather than guessed at. In a JOINKEYS
application every position names a byte of the joined record REFORMAT
builds, not of the first input, so no position is laid over the layout.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

#: One elementary field: name, 0-based offset, length in bytes.
Field = tuple[str, int, int]


@dataclass(frozen=True)
class Segment:
    """``out_pos`` (1-based) .. + ``length``: input bytes from ``in_pos``,
    or a literal (``in_pos`` None) such as ``C'X'`` or ``5X``."""

    out_pos: int
    length: int
    in_pos: int | None
    literal: str | None = None


@dataclass
class SortControl:
    sort_keys: list[tuple[int, int, str, str]]
    sort_verb: str | None
    #: ``(verb, p, m, op, value)``: *value* is the constant as coded, or
    #: ``(p2, m2)`` when the test compares with other bytes of the record.
    tests: list[tuple[str, int, int, str, str | tuple[int, int]]]
    inrec: list[Segment] | None
    outrec: list[Segment] | None
    not_mapped: list[str]
    #: True when an OUTFIL statement reformats an output (BUILD=, OUTREC=,
    #: OVERLAY=, IFTHEN=, ...): the output layout is not the one mapped.
    outfil_reformat: bool = False
    #: True in a JOINKEYS application (JOINKEYS / JOIN / REFORMAT): the
    #: positions are in the joined record, not in the SORTJNF1 input.
    joined: bool = False
    #: ``(p, m, f)`` of SUM FIELDS=: bytes the output holds totals in.
    sums: list[tuple[int, int, str]] = field(default_factory=list)
    #: SUM FIELDS=NONE: of the records with equal keys, one is kept.
    sum_none: bool = False
    #: ``"INREC OVERLAY="`` etc. when an INREC / OUTREC changes the record
    #: in a way not read (IFTHEN=, OVERLAY=, FINDREP=, an edit, #266).
    inrec_unread: str | None = None
    outrec_unread: str | None = None


_STATEMENT = re.compile(
    r"\b(SORT|MERGE|INCLUDE|OMIT|INREC|OUTREC|SUM)\s+"
    r"(FIELDS|COND|BUILD|OVERLAY|FINDREP|IFTHEN)\s*=\s*",
)
#: The statements of a JOINKEYS application, found outside constants.
#: A statement starts the text or follows a blank that ends the one before
#: (a blank after a comma continues a statement on the next card).
_JOIN_STATEMENT = re.compile(r"(?:^|(?<=[^,\s]\s))(JOINKEYS|JOIN|REFORMAT)\s+")
_QUOTED = re.compile(r"'(?:[^']|'')*'")
_OPERATORS = frozenset({"EQ", "NE", "GT", "GE", "LT", "LE"})
_CONNECTORS = frozenset({"AND", "OR", "&", "|"})
_OUTFIL = re.compile(r"\bOUTFIL\b")
_OUTFIL_PARAM = re.compile(r"\s*([A-Z][A-Z0-9]*)\s*=\s*")
#: OUTFIL parameters that select records or reformat them.
_OUTFIL_FILTERS = frozenset({"INCLUDE", "OMIT", "SAVE"})
_OUTFIL_REFORMATS = frozenset(
    {
        "OUTREC",
        "BUILD",
        "OVERLAY",
        "IFTHEN",
        "IFOUTLEN",
        "FINDREP",
        "PARSE",
        "VTOF",
        "FTOV",
        "CONVERT",
        "HEADER1",
        "HEADER2",
        "HEADER3",
        "TRAILER1",
        "TRAILER2",
        "TRAILER3",
        "SECTIONS",
        "REMOVECC",
        "NODETAIL",
    }
)


def _balanced(text: str, start: int) -> str | None:
    """The text inside the parenthesis at *start*, quotes respected."""
    if start >= len(text) or text[start] != "(":
        return None
    depth = 0
    quoted = False
    for i in range(start, len(text)):
        char = text[i]
        if char == "'":
            quoted = not quoted
        elif quoted:
            continue
        elif char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
            if depth == 0:
                return text[start + 1 : i]
    return None


def _split(text: str) -> list[str]:
    """Top-level comma-separated items, quotes and parentheses respected."""
    items: list[str] = []
    depth = 0
    quoted = False
    current = ""
    for char in text:
        if char == "'":
            quoted = not quoted
        elif not quoted and char == "(":
            depth += 1
        elif not quoted and char == ")":
            depth -= 1
        if char == "," and not quoted and depth == 0:
            items.append(current.strip())
            current = ""
            continue
        current += char
    if current.strip():
        items.append(current.strip())
    return items


def _flat(text: str) -> list[str]:
    """Comma-separated items with every parenthesised group opened up:
    ``(1,2,CH,EQ,C'A'),AND,(3,1,CH,EQ,C'B')`` reads as one flat list."""
    out: list[str] = []
    for item in _split(text):
        inner = _balanced(item, 0) if item.startswith("(") else None
        if inner is not None and len(inner) == len(item) - 2:
            out.extend(_flat(inner))
        else:
            out.append(item)
    return out


def _tests(
    verb: str, body: str, not_mapped: list[str]
) -> list[tuple[str, int, int, str, str | tuple[int, int]]]:
    """The ``p,m[,f],op,value`` comparisons of an INCLUDE / OMIT COND=.

    *value* is a constant (quotes respected: ``C'N,'``) or another field,
    ``p2,m2[,f2]``. A condition this does not read goes to *not_mapped*
    whole, rather than a part of it being reported.
    """
    tokens = _flat(body)
    tests: list[tuple[str, int, int, str, str | tuple[int, int]]] = []
    i = 0
    while i < len(tokens):
        if not (
            i + 2 < len(tokens) and tokens[i].isdigit() and tokens[i + 1].isdigit()
        ):
            not_mapped.append(f"{verb} COND=({body})")
            return []
        start, length = int(tokens[i]), int(tokens[i + 1])
        i += 2
        if re.fullmatch(r"[A-Z]{2}", tokens[i]) and tokens[i] not in _OPERATORS:
            i += 1
        if i >= len(tokens) or tokens[i] not in _OPERATORS or i + 1 >= len(tokens):
            not_mapped.append(f"{verb} COND=({body})")
            return []
        op = tokens[i]
        i += 1
        value: str | tuple[int, int]
        if tokens[i].isdigit() and i + 1 < len(tokens) and tokens[i + 1].isdigit():
            value = (int(tokens[i]), int(tokens[i + 1]))
            i += 2
            if (
                i < len(tokens)
                and re.fullmatch(r"[A-Z]{2}", tokens[i])
                and tokens[i] not in _CONNECTORS
            ):
                i += 1
        else:
            value = tokens[i]
            i += 1
        tests.append((verb, start, length, op, value))
        if i < len(tokens):
            if tokens[i] not in _CONNECTORS:
                not_mapped.append(f"{verb} COND=({body})")
                return []
            i += 1
    return tests


def _outfil(text: str, control: SortControl, blanked: str | None = None) -> None:
    """OUTFIL statements: their record selection and reformatting are not
    mapped (each FNAMES= output may have its own); name them."""
    haystack = (
        blanked
        if blanked is not None
        else _QUOTED.sub(lambda m: " " * len(m.group(0)), text)
    )
    for found in _OUTFIL.finditer(haystack):
        pos = found.end()
        params: list[tuple[str, str]] = []
        while True:
            param = _OUTFIL_PARAM.match(text, pos)
            if param is None:
                break
            pos = param.end()
            if pos < len(text) and text[pos] == "(":
                inner = _balanced(text, pos)
                if inner is None:
                    break
                value = f"({inner})"
            else:
                value = re.match(r"[^,\s]*", text[pos:]).group(0)  # type: ignore[union-attr]
            pos += len(value)
            params.append((param.group(1), value))
            if pos < len(text) and text[pos] == ",":
                pos += 1
                continue
            break
        names = next((v for k, v in params if k in ("FNAMES", "FILES")), None)
        label = f"OUTFIL FNAMES={names}" if names else "OUTFIL"
        for key, value in params:
            if key in _OUTFIL_FILTERS or key in _OUTFIL_REFORMATS:
                control.not_mapped.append(f"{label}: {key}={value}")
            if key in _OUTFIL_REFORMATS:
                control.outfil_reformat = True


def _next_blank(text: str, pos: int) -> int:
    found = re.compile(r"\s").search(text, pos)
    return len(text) if found is None else found.start()


def _statement_text(text: str, pos: int) -> str:
    """A statement's operands from *pos*: up to the first blank that does
    not follow a comma (a comma at the end of a card continues it), with
    parentheses and quotes respected."""
    end = pos
    while end < len(text):
        char = text[end]
        if char == "(":
            inner = _balanced(text, end)
            end = _next_blank(text, end) if inner is None else end + len(inner) + 2
        elif char == "'":
            quoted = _QUOTED.match(text, end)
            end = _next_blank(text, end) if quoted is None else quoted.end()
        elif char.isspace():
            if text[end - 1] != ",":
                break
            end += 1
        else:
            end += 1
    return text[pos:end].strip()


def _joinkeys(text: str, control: SortControl) -> None:
    """JOINKEYS / JOIN / REFORMAT: the other statements then work on the
    joined record, whose layout is not the first input's; name them."""
    blanked = _QUOTED.sub(lambda m: " " * len(m.group(0)), text)
    for found in _JOIN_STATEMENT.finditer(blanked):
        control.joined = True
        operands = _statement_text(text, found.end())
        control.not_mapped.append(f"{found.group(1)} {operands}".strip())


def _sum(text: str, pos: int, body: str | None, control: SortControl) -> None:
    """SUM FIELDS=NONE, or the ``p,m[,f]`` fields SUM totals (a field's own
    format over the statement's FORMAT=). A field this does not read sends
    the whole statement to not_mapped, rather than a part of it being
    reported as all the totals."""
    if body is None or body.strip() == "NONE":
        if body is not None or text[pos:].startswith("NONE"):
            control.sum_none = True
        else:
            control.not_mapped.append(f"SUM FIELDS={_statement_text(text, pos)}")
        return
    default_format = _operands(text, pos + len(body) + 2).get("FORMAT")
    items = _split(body)
    sums: list[tuple[int, int, str]] = []
    i = 0
    while i < len(items):
        start = i
        if not (i + 1 < len(items) and items[i].isdigit() and items[i + 1].isdigit()):
            break
        i += 2
        kind = default_format
        if i < len(items) and re.fullmatch(r"[A-Z][A-Z0-9]{1,3}", items[i]):
            kind = items[i]
            i += 1
        if kind is None:
            break
        sums.append((int(items[start]), int(items[start + 1]), kind))
    else:
        control.sums.extend(sums)
        return
    control.not_mapped.append(f"SUM FIELDS=({body})")


def _operand_end(card: str, start: int) -> int:
    """Index of the first blank outside single-quoted constants from *start*."""
    quoted = False
    for i in range(start, len(card)):
        char = card[i]
        if char == "'":
            quoted = not quoted
        elif not quoted and char.isspace():
            return i
    return len(card)


_DFSORT_VERBS = frozenset(
    {
        "ALTSEQ",
        "DEBUG",
        "END",
        "INCLUDE",
        "INREC",
        "JOIN",
        "JOINKEYS",
        "MERGE",
        "MODS",
        "OMIT",
        "OPTION",
        "OUTFIL",
        "OUTREC",
        "RECORD",
        "REFORMAT",
        "SORT",
        "SUM",
    }
)


def _skip_spaces(card: str, pos: int) -> int:
    while pos < len(card) and card[pos].isspace():
        pos += 1
    return pos


def _strip_remark(card: str, continuation: bool) -> str:
    """Drop an optional DFSORT label and the blank-separated remark field of
    *card*, keeping blanks inside single-quoted character constants."""
    if continuation:
        return card[: _operand_end(card, 0)]
    op_start = 0
    op_end = _next_blank(card, 0)
    verb = card[:op_end].upper()
    if op_end >= len(card) or verb == "END":
        return card[:op_end]
    arg_start = _skip_spaces(card, op_end)
    next_end = _next_blank(card, arg_start)
    next_word = card[arg_start:next_end].upper()
    if next_word in _DFSORT_VERBS and (
        verb not in _DFSORT_VERBS or next_end < len(card)
    ):
        op_start, op_end, verb = arg_start, next_end, next_word
        if op_end >= len(card) or verb == "END":
            return card[op_start:op_end]
        arg_start = _skip_spaces(card, op_end)
    return card[op_start : _operand_end(card, arg_start)]


def _join(lines: list[str]) -> str:
    """The cards as one text: a statement continues on the next card after
    a trailing comma or colon; remarks, sequence numbers and comments are
    removed before joining."""
    out: list[str] = []
    continuation = False
    for line in lines:
        card = line.strip()
        if not card or card.startswith("*"):
            continue
        kept = _strip_remark(card, continuation)
        out.append(kept)
        continuation = kept.endswith((",", ":"))
    return _upper_outside_quotes(" ".join(out))


def _upper_outside_quotes(text: str) -> str:
    """*text* upper-cased except inside ``C'...'`` constants: DFSORT
    compares those byte for byte, so ``C'ny'`` is not ``C'NY'``. Hex
    digits are case-blind and are upper-cased."""
    out: list[str] = []
    quoted = False
    keep = False
    for char in text:
        if char == "'":
            # A doubled quote inside a constant reopens the same constant.
            if not quoted and not (out and out[-1] == "'"):
                keep = bool(out) and out[-1] == "C"
            quoted = not quoted
            out.append(char)
        else:
            out.append(char if quoted and keep else char.upper())
    return "".join(out)


_LITERAL = re.compile(r"^(\d*)(C'(?:[^']|'')*'|X'[0-9A-F]*'|X|Z)$")


def _literal_length(token: str) -> int | None:
    found = _LITERAL.match(token)
    if found is None:
        return None
    count = int(found.group(1) or 1)
    body = found.group(2)
    if body.startswith("C'"):
        return count * len(body[2:-1].replace("''", "'"))
    if body.startswith("X'"):
        return count * (len(body) - 3) // 2
    return count


def _segments(text: str, where: str, not_mapped: list[str]) -> list[Segment] | None:
    """``c:p,l`` / ``p,l`` / literal items of a FIELDS= or BUILD= list."""
    tokens = _split(text)
    out_pos = 1
    segments: list[Segment] = []
    i = 0
    while i < len(tokens):
        token = tokens[i]
        column = re.match(r"^(\d+):(.*)$", token)
        if column:
            out_pos = int(column.group(1))
            token = column.group(2).strip()
            if not token:
                i += 1
                continue
        if token.isdigit():
            if i + 1 < len(tokens) and tokens[i + 1].isdigit():
                length = int(tokens[i + 1])
                segments.append(Segment(out_pos, length, int(token)))
                out_pos += length
                i += 2
                # A format or edit after p,l (``ZD``, ``EDIT=(...)``,
                # ``TO=PD``) changes the bytes written: not mapped.
                if i < len(tokens) and re.match(r"^[A-Z]{2}\b|^[A-Z]+=", tokens[i]):
                    not_mapped.append(f"{where}: {token},{length},{tokens[i]}")
                    return None
                continue
            not_mapped.append(f"{where}: {token} with no length")
            return None
        length_of = _literal_length(token)
        if length_of is not None:
            segments.append(Segment(out_pos, length_of, None, token))
            out_pos += length_of
            i += 1
            continue
        not_mapped.append(f"{where}: {token}")
        return None
    return segments


_SORT_ORDERS = frozenset({"A", "D"})
_OPERAND = re.compile(r"\s*,\s*([A-Z][A-Z0-9]*)\s*(=\s*)?")


def _operands(text: str, pos: int) -> dict[str, str]:
    """The ``,KEY=value`` / ``,KEY`` operands that follow a statement's
    parenthesised list at *pos*, up to the end of that statement."""
    found: dict[str, str] = {}
    while (operand := _OPERAND.match(text, pos)) is not None:
        pos = operand.end()
        value = ""
        if operand.group(2):
            inner = _balanced(text, pos)
            if inner is not None:
                value = f"({inner})"
            else:
                value = re.match(r"[^,\s]*", text[pos:]).group(0)  # type: ignore[union-attr]
            pos += len(value)
        found.setdefault(operand.group(1), value)
    return found


def _sort_keys(
    verb: str, body: str, default_format: str | None, control: SortControl
) -> None:
    """The ``p,m[,f],o`` keys of SORT / MERGE FIELDS=, read one by one: a
    key's own format wins over FORMAT=, and a key with neither (or an
    order other than A / D) stops the reading in *not_mapped*."""
    items = _split(body)
    i = 0
    while i < len(items):
        start = i
        if not (i + 1 < len(items) and items[i].isdigit() and items[i + 1].isdigit()):
            control.not_mapped.append(f"{verb}: {','.join(items[i : i + 4])}")
            return
        i += 2
        kind = default_format
        if (
            i < len(items)
            and items[i] not in _SORT_ORDERS
            and re.fullmatch(r"[A-Z][A-Z0-9]{1,3}", items[i])
        ):
            kind = items[i]
            i += 1
        if kind is None or i >= len(items) or items[i] not in _SORT_ORDERS:
            control.not_mapped.append(f"{verb}: {','.join(items[start : i + 1])}")
            return
        control.sort_keys.append(
            (int(items[start]), int(items[start + 1]), kind, items[i])
        )
        i += 1


def _unread(control: SortControl, verb: str, operand: str) -> None:
    """An INREC / OUTREC still changes the record when this cannot read it
    (IFTHEN=, OVERLAY=, FINDREP=, an edit): say so rather than map past it
    as if the record were unchanged (#266)."""
    if verb == "INREC":
        control.inrec, control.inrec_unread = None, f"INREC {operand}="
    else:
        control.outrec, control.outrec_unread = None, f"OUTREC {operand}="


def parse_sort_control(lines: list[str]) -> SortControl:
    """The SORT / MERGE keys, INCLUDE / OMIT tests, INREC / OUTREC
    layouts and SUM fields of one SYSIN, and whether it joins two files."""
    text = _join(lines)
    blanked = _QUOTED.sub(lambda m: " " * len(m.group(0)), text)
    control = SortControl([], None, [], None, None, [])
    _joinkeys(text, control)
    for found in _STATEMENT.finditer(blanked):
        verb, operand = found.group(1), found.group(2)
        body = _balanced(text, found.end())
        if verb == "SUM":
            _sum(text, found.end(), body, control)
            continue
        if body is None:
            if verb in ("SORT", "MERGE") and text[found.end() :].startswith("COPY"):
                control.sort_verb = f"{verb} FIELDS=COPY"
            continue
        if verb in ("SORT", "MERGE"):
            control.sort_verb = verb
            operands = _operands(text, found.end() + len(body) + 2)
            _sort_keys(verb, body, operands.get("FORMAT"), control)
        elif verb in ("INCLUDE", "OMIT"):
            control.tests.extend(_tests(verb, body, control.not_mapped))
        elif operand in ("FIELDS", "BUILD"):
            segments = _segments(body, f"{verb} {operand}", control.not_mapped)
            if verb == "INREC":
                control.inrec = segments
            else:
                control.outrec = segments
            if segments is None:
                _unread(control, verb, operand)
        else:
            control.not_mapped.append(f"{verb} {operand}=")
            _unread(control, verb, operand)
    if (control.sums or control.sum_none) and (control.sort_verb or "").endswith(
        "COPY"
    ):
        # A copy has no keys for SUM to group records by.
        control.sums, control.sum_none = [], False
        control.not_mapped.append(
            f"SUM with {control.sort_verb}: a copy has no keys to sum by"
        )
    _outfil(text, control, blanked)
    return control


def _span(start: int, length: int) -> str:
    return f"{start}-{start + length - 1}" if length > 1 else str(start)


def fields_at(fields: list[Field], start: int, length: int) -> str:
    """The fields bytes *start* (1-based) .. +*length* cover, in words."""
    begin, end = start - 1, start - 1 + length
    hit = [f for f in fields if f[1] < end and f[1] + f[2] > begin]
    if not hit:
        return "no field (past the end of the record)"
    words: list[str] = []
    run: list[str] = []

    def flush() -> None:
        # A long run of whole fields reads as a range, not a list.
        if len(run) > 3:
            words.append(f"{run[0]} through {run[-1]} ({len(run)} fields)")
        else:
            words.extend(run)
        run.clear()

    for name, offset, size in hit:
        lo, hi = max(begin, offset), min(end, offset + size)
        if lo == offset and hi == offset + size:
            run.append(name)
            continue
        flush()
        words.append(
            f"part of {name} (its bytes {lo - offset + 1}-{hi - offset} of {size})"
        )
    flush()
    return ", ".join(words)


def _through(
    segments: list[Segment], start: int, length: int
) -> list[tuple[int, int]] | None:
    """The input byte ranges output bytes *start*..+*length* come from;
    None when any of them is a literal or not written."""
    out: list[tuple[int, int]] = []
    pos, end = start, start + length
    while pos < end:
        seg = next(
            (s for s in segments if s.out_pos <= pos < s.out_pos + s.length), None
        )
        if seg is None or seg.in_pos is None:
            return None
        take = min(end, seg.out_pos + seg.length) - pos
        out.append((seg.in_pos + pos - seg.out_pos, take))
        pos += take
    return out


def _gaps(segments: list[Segment], record_length: int) -> list[tuple[int, int]]:
    """Input bytes 1..*record_length* no segment copies."""
    copied = sorted(
        (s.in_pos, s.in_pos + s.length) for s in segments if s.in_pos is not None
    )
    gaps = []
    pos = 1
    for lo, hi in copied:
        if lo > pos:
            gaps.append((pos, lo - pos))
        pos = max(pos, hi)
    if pos <= record_length:
        gaps.append((pos, record_length - pos + 1))
    return gaps


#: Why a JOINKEYS application's positions are not laid over the input.
JOINED_NOTE = (
    "a JOINKEYS application: SORT, INCLUDE / OMIT, INREC, OUTREC and SUM "
    "positions are in the joined record REFORMAT builds, not in the SORTJNF1 "
    "input, so they are not named as its fields"
)


def _present(row: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in row.items() if v is not None}


def _positions_note(control: SortControl) -> str | None:
    """Why SORT / SUM positions are not named as input fields, if they are not."""
    if control.joined:
        return JOINED_NOTE
    if control.inrec_unread:
        return (
            f"{control.inrec_unread} changes the record in a way not read: SORT "
            "and SUM positions are in the record it writes, so they are not "
            "named as input fields"
        )
    return None


def _at_sort_input(
    control: SortControl, fields: list[Field], start: int, length: int
) -> str | None:
    """A key or test position, read through INREC when there is one."""
    if control.joined or control.inrec_unread:
        return None
    if control.inrec is None:
        return fields_at(fields, start, length)
    ranges = _through(control.inrec, start, length)
    if ranges is None:
        return "bytes INREC writes from a literal"
    return "; ".join(
        f"input {_span(lo, n)}: {fields_at(fields, lo, n)}" for lo, n in ranges
    )


def _map_sort_tests(control: SortControl, fields: list[Field]) -> list[dict[str, Any]]:
    rows = []
    for verb, start, length, op, value in control.tests:
        if isinstance(value, str):
            test = f"{op} {value}"
        else:
            other = None if control.joined else fields_at(fields, *value)
            test = f"{op} bytes {_span(*value)}" + (f" ({other})" if other else "")
        rows.append(
            _present(
                {
                    "statement": verb,
                    "positions": _span(start, length),
                    "fields": None
                    if control.joined
                    else fields_at(fields, start, length),
                    "test": test,
                }
            )
        )
    return rows


def _map_reformat_layout(
    name: str, segments: list[Segment], control: SortControl, fields: list[Field]
) -> list[dict[str, Any]]:
    inrec = control.inrec
    joined = control.joined
    layout = []
    for seg in segments:
        row: dict[str, Any] = {"positions": _span(seg.out_pos, seg.length)}
        if seg.in_pos is None:
            row["literal"] = seg.literal
        elif name == "outrec" and (inrec is not None or control.inrec_unread):
            row["from"] = _span(seg.in_pos, seg.length) + " of the INREC output"
            ranges = (
                None
                if joined or inrec is None
                else _through(inrec, seg.in_pos, seg.length)
            )
            if ranges is not None:
                row["fields"] = "; ".join(
                    f"input {_span(lo, n)}: {fields_at(fields, lo, n)}"
                    for lo, n in ranges
                )
        else:
            row["from"] = _span(seg.in_pos, seg.length)
            if not joined:
                row["fields"] = fields_at(fields, seg.in_pos, seg.length)
        layout.append(row)
    return layout


def map_sort(
    control: SortControl, fields: list[Field], record_length: int
) -> dict[str, Any]:
    """*control* in field names of the input layout *fields*; in a JOINKEYS
    application, positions only, with ``positions_note`` saying why."""
    answer: dict[str, Any] = {}
    note = _positions_note(control)
    if note is not None:
        answer["positions_note"] = note
    if control.sort_keys:
        answer["sort_keys"] = [
            _present(
                {
                    "positions": _span(start, length),
                    "fields": _at_sort_input(control, fields, start, length),
                    "format": kind,
                    "order": {"A": "ascending", "D": "descending"}.get(order, order),
                }
            )
            for start, length, kind, order in control.sort_keys
        ]
        if control.inrec is not None and not control.joined:
            answer["sort_keys_note"] = (
                "positions are in the INREC output, mapped back to the input"
            )
    elif control.sort_verb:
        answer["sort"] = control.sort_verb
    if control.tests:
        answer["record_tests"] = _map_sort_tests(control, fields)
    if control.sum_none:
        answer["sum"] = (
            "FIELDS=NONE: of the records with equal sort keys only one is kept"
        )
    if control.sums:
        # SUM runs after INREC: its positions read like the sort keys'.
        answer["sum_fields"] = [
            _present(
                {
                    "positions": _span(start, length),
                    "fields": _at_sort_input(control, fields, start, length),
                    "format": kind,
                }
            )
            for start, length, kind in control.sums
        ]
    for name, segments in (("inrec", control.inrec), ("outrec", control.outrec)):
        if segments is None:
            continue
        answer[f"{name}_layout"] = _map_reformat_layout(name, segments, control, fields)
        answer[f"{name}_length"] = max(
            (s.out_pos + s.length - 1 for s in segments), default=0
        )
    # The first reformat reads the input record: what it leaves out is lost.
    copied_from = control.inrec if control.inrec is not None else control.outrec
    if copied_from is not None and not control.joined and not control.inrec_unread:
        answer["input_not_copied"] = [
            {"positions": _span(lo, n), "fields": fields_at(fields, lo, n)}
            for lo, n in _gaps(copied_from, record_length)
        ]
    if control.not_mapped:
        answer["not_mapped"] = control.not_mapped
    return answer


def _input_words(
    inrec: list[Segment] | None,
    fields: list[Field],
    lo: int,
    take: int,
    through_inrec: bool,
) -> str:
    """The input fields of bytes *lo*..+*take*: positions of the INREC
    output, when OUTREC reads that, are mapped back to the input."""
    if not through_inrec or inrec is None:
        return fields_at(fields, lo, take)
    ranges = _through(inrec, lo, take)
    if ranges is None:
        return "bytes INREC writes from a literal"
    return "; ".join(fields_at(fields, start, n) for start, n in ranges)


def _summed(control: SortControl, seg: Segment, pos: int, take: int) -> bool:
    """Whether output bytes *pos*..+*take*, written by *seg*, hold SUM
    totals. SUM positions are in the record after INREC: an OUTREC
    segment's source, or the output itself when INREC is the last
    reformat."""
    if seg.in_pos is None or not control.sums:
        return False
    lo = seg.in_pos + pos - seg.out_pos if control.outrec is not None else pos
    return any(p < lo + take and lo < p + m for p, m, _ in control.sums)


def _not_mapped_because(control: SortControl) -> str | None:
    """Why the output cannot be read back field by field, if it cannot."""
    if control.joined:
        return "a JOINKEYS application's output is built from the joined record"
    if control.outfil_reformat:
        return "an OUTFIL statement reformats the output"
    if control.outrec_unread:
        return f"{control.outrec_unread} changes the output in a way not read"
    if control.inrec_unread:
        return f"{control.inrec_unread} changes the record in a way not read"
    return None


def read_back(
    control: SortControl, fields: list[Field], read_as: list[Field]
) -> list[dict[str, Any]] | None:
    """Each field of the layout the output is read through (*read_as*),
    with the input fields its bytes come from; None when nothing changes
    the record (no INREC / OUTREC, no SUM fields, no join, no OUTFIL
    reformat).

    When OUTFIL reformats the output, or the step joins two files, each
    field says it is not mapped. Bytes SUM totals say so."""
    why = _not_mapped_because(control)
    if why is not None:
        return [
            {
                "field": name,
                "positions": _span(offset + 1, length),
                "gets": f"not mapped: {why}",
            }
            for name, offset, length in read_as
        ]
    segments = control.outrec if control.outrec is not None else control.inrec
    if segments is None:
        if not control.sums:
            return None
        # No reformat: the output is the input record, totals summed in.
        whole = max((offset + length for _, offset, length in read_as), default=0)
        segments = [Segment(1, whole, 1)]
    inrec_first = control.outrec is not None and control.inrec is not None
    written = max((s.out_pos + s.length - 1 for s in segments), default=0)
    rows = []
    for name, offset, length in read_as:
        words = []
        pos, end = offset + 1, offset + 1 + length
        while pos < end:
            seg = next(
                (s for s in segments if s.out_pos <= pos < s.out_pos + s.length),
                None,
            )
            if seg is None:
                stop = min([end] + [s.out_pos for s in segments if s.out_pos > pos])
                where = "past the output's end" if pos > written else "not written"
                words.append(f"bytes {_span(pos, stop - pos)} {where}")
                pos = stop
                continue
            take = min(end, seg.out_pos + seg.length) - pos
            if seg.in_pos is None:
                words.append(f"the literal {seg.literal}")
            else:
                lo = seg.in_pos + pos - seg.out_pos
                word = _input_words(control.inrec, fields, lo, take, inrec_first)
                if _summed(control, seg, pos, take):
                    word += ", totalled by SUM FIELDS over records with equal keys"
                words.append(word)
            pos += take
        rows.append(
            {
                "field": name,
                "positions": _span(offset + 1, length),
                "gets": "; ".join(words),
            }
        )
    return rows
