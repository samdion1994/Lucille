"""Splicer codegen helpers for COBOL<->Python runtime broker dispatch.

Emits fixed-format COBOL WORKING-STORAGE declarations and PROCEDURE DIVISION
dispatch blocks that speak the ``__LUCILLE_REQ__`` / ``__LUCILLE_RES__``
line-framed protocol implemented in :mod:`lucille.mock.runtime.broker`.
Supports hybrid coexistence: explicit static `.cut` ``MOCK`` directives take
precedence over brokered live dispatch.
"""

from __future__ import annotations

from collections.abc import Collection, Sequence
from typing import Any

from lucille.mock.runtime.broker import (
    REQ_PREFIX,
    RES_CHUNK_FIELD,
    RES_LAST_PREFIX,
    RES_PART_PREFIX,
    RES_PREFIX,
    encode_value,
)
from lucille.mock.splicer._wire_common import (
    CASE_FIELD,
    string_literal_pieces,
)

#: Prefix for synthesized broker fields (cannot collide with user variables).
BROKER_PREFIX = "UT-BROKER-"

#: What a numeric field's name carries on the wire, so the handler binds a
#: number and not its text (`#` cannot be part of a COBOL name).
NUMERIC_MARK = "#N"

#: The request field listing the VARCHAR host variables a response sends
#: back: the handler adds each one's length under `VARCHAR_LENGTH_MARK`.
VARCHAR_FIELD = "__VARCHAR"
VARCHAR_LENGTH_MARK = "#L"

#: The request field giving the host variables' room (`db2_sqlite.parse_shapes`):
#: an answer too big for one is -304, a string cut short warns.
SHAPES_FIELD = "__SHAPES"

#: Buffer capacity for broker requests/responses (16x the old 4096-byte cap).
BROKER_BUFFER_SIZE = 65536
#: Per-frame ACCEPT chunk size requested via `__RES_CHUNK` (well below
#: GnuCOBOL 3.2's 8,191-char ACCEPT limit and fits in UT-BROKER-LINE).
BROKER_RES_CHUNK = 4000

#: Characters of a literal per generated line.
_LITERAL_CHUNK = 60

# What `broker.encode_value` / `decode_value` do, as SUBSTITUTE operands
# (one left-to-right pass, so a replacement is never replaced again).
_ENCODE_OPERANDS = '"%" "%25" "|" "%7C" "=" "%3D" X"0D" "%0D" X"0A" "%0A"'
_DECODE_OPERANDS = '"%7C" "|" "%3D" "=" "%0D" X"0D" "%0A" X"0A" "%25" "%"'


def broker_working_storage_lines(decimal_comma: bool = False) -> list[str]:
    """Fixed-format WORKING-STORAGE entries used by spliced broker calls."""
    buf = BROKER_BUFFER_SIZE
    num_pic = "PIC -(18)9,9(9)." if decimal_comma else "PIC -(18)9.9(9)."
    return [
        "       01  UT-BROKER-SEQ           PIC 9(9) VALUE 0.",
        f"       01  UT-BROKER-REQ           PIC X({buf}) VALUE SPACES.",
        f"       01  UT-BROKER-RES           PIC X({buf}) VALUE SPACES.",
        "       01  UT-BROKER-LINE          PIC X(4096) VALUE SPACES.",
        "       01  UT-BROKER-TAG           PIC X(32) VALUE SPACES.",
        "       01  UT-BROKER-RSEQ          PIC X(16) VALUE SPACES.",
        "       01  UT-BROKER-STATUS        PIC X(32) VALUE SPACES.",
        "       01  UT-BROKER-PTR           PIC 9(6) VALUE 1.",
        "       01  UT-BROKER-RPTR          PIC 9(6) VALUE 1.",
        "       01  UT-BROKER-CLEN          PIC 9(4) VALUE 0.",
        "       01  UT-BROKER-DONE          PIC X VALUE SPACE.",
        "       01  UT-BROKER-OVF           PIC X VALUE SPACE.",
        "       01  UT-BROKER-SKIP          PIC X VALUE SPACE.",
        f"       01  UT-BROKER-VAL           PIC X({buf}) VALUE SPACES.",
        f"       01  UT-BROKER-PART          PIC X({buf}) VALUE SPACES.",
        "       01  UT-BROKER-CNT           PIC 9(4) VALUE 0.",
        f"       01  UT-BROKER-NUM           {num_pic}",
    ]


def _cobol_ref(name: str) -> str:
    """A host variable as COBOL names it: `:GROUP.FIELD` is FIELD OF GROUP."""
    parts = name.upper().split(".")
    return " OF ".join(reversed(parts))


def _path_matches(quals: Sequence[str], leaf: str, path: str) -> bool:
    """True when dotted *path* ends with *leaf* and contains *quals* in order."""
    parts = path.split(".")
    if parts[-1] != leaf:
        return False
    pos = 0
    for part in parts[:-1]:
        if pos < len(quals) and part == quals[pos]:
            pos += 1
    return pos == len(quals)


def _varchar(name: str, varchars: dict[str, tuple[str, str]]) -> tuple[str, str] | None:
    """The (length, text) items of host variable *name* (``:V`` or
    ``:GROUP.V``) when it is a VARCHAR. *varchars* is keyed by each one's
    path from its 01 (``REC.V``): a qualifier must be one of the groups it
    sits in, so ``:B.V`` is not the VARCHAR ``A.V``; a name two VARCHARs
    share with nothing to tell them apart is none."""
    *quals, last = name.upper().split(".")
    found = [
        parts for path, parts in varchars.items() if _path_matches(quals, last, path)
    ]
    return found[0] if len(found) == 1 else None


def _resolve_shape(
    full: str, shapes: dict[str, tuple[Any, ...]]
) -> tuple[str, tuple[Any, ...]] | None:
    """Resolve *full* (uppercased, without leading `:`) against *shapes*."""
    if full in shapes:
        return full, shapes[full]
    if "." not in full:
        return None
    *quals, leaf = full.split(".")
    dotted = [k for k in shapes if "." in k]
    matches = [shapes[k] for k in dotted if _path_matches(quals, leaf, k)]
    if len(matches) == 1:
        return full, matches[0]
    if any(k.rpartition(".")[2] == leaf for k in dotted):
        return None
    bare = shapes.get(leaf)
    return (leaf, bare) if bare is not None else None


def _shapes_text(names: Sequence[str], shapes: dict[str, tuple[Any, ...]]) -> str:
    """``NAME:N:3:0,NAME2:X:5`` for the *names* with a known shape."""
    parts: dict[str, str] = {}
    for name in names:
        resolved = _resolve_shape(name.upper().lstrip(":"), shapes)
        if resolved is not None:
            key, shape = resolved
            parts.setdefault(key, ":".join([key, *map(str, shape)]))
    return ",".join(parts.values())


def _is_numeric(name: str, numeric: Collection[str]) -> bool:
    """True when host variable *name* resolves to a numeric item in *numeric*.

    Checks exact/qualified paths before falling back to bare leaf names so a
    qualified alphanumeric item (``WS-STR-GRP.VAL``) does not collide with a
    numeric item sharing its leaf name (``WS-NUM-GRP.VAL``).
    """
    full = name.upper().lstrip(":")
    upper = {entry.upper() for entry in numeric}
    if full in upper:
        return True
    if "." not in full:
        return False
    *quals, leaf = full.split(".")
    dotted = [entry for entry in upper if "." in entry]
    if any(_path_matches(quals, leaf, entry) for entry in dotted):
        return True
    if any(entry.rpartition(".")[2] == leaf for entry in dotted):
        return False
    return leaf in upper


def _literal_lines(text: str) -> list[str]:
    """*text* as STRING operands, a piece per line (a long SQL statement
    would pass the compiler's line limit as one literal)."""
    return string_literal_pieces(
        text, chunk_size=_LITERAL_CHUNK, indent="               "
    )


def _send_lines(
    field_name: str,
    varchars: dict[str, tuple[str, str]],
    numeric: Collection[str],
    untrimmed: Collection[str],
    *,
    decimal_comma: bool = False,
) -> tuple[list[str], bool]:
    """The lines sending one input field, and whether they keep trailing
    blanks (a VARCHAR's text, an untrimmed LIKE pattern)."""
    parts = _varchar(field_name, varchars)
    if parts is not None:
        return _send_varchar_lines(field_name, parts), True
    numeric_field = _is_numeric(field_name, numeric)
    if not numeric_field and field_name.upper().lstrip(":") in untrimmed:
        return _send_untrimmed_lines(field_name), True
    return _send_field_lines(
        field_name, numeric_field, decimal_comma=decimal_comma
    ), False


def _send_untrimmed_lines(field_name: str) -> list[str]:
    """Add one `|NAME=text` with the field's trailing blanks: a LIKE
    pattern in a fixed-length variable keeps them in Db2 (the request's
    closing "|" stops the final TRIM TRAILING)."""
    return [
        "           STRING",
        f'               "|{field_name.upper()}=" DELIMITED BY SIZE',
        f"               FUNCTION SUBSTITUTE({_cobol_ref(field_name)}",
        f"                   {_ENCODE_OPERANDS})",
        "                   DELIMITED BY SIZE",
        "               INTO UT-BROKER-REQ WITH POINTER UT-BROKER-PTR",
        "           END-STRING",
    ]


def _send_field_lines(
    field_name: str, numeric: bool, *, decimal_comma: bool = False
) -> list[str]:
    """Add one `|NAME=value` to the request, the value encoded as
    `broker.encode_value` encodes it. A text field keeps its leading
    spaces; a numeric one goes as a signed decimal under a marked name."""
    ref = _cobol_ref(field_name)
    wire = field_name.upper()
    if numeric:
        num_expr = (
            'FUNCTION SUBSTITUTE(FUNCTION TRIM(UT-BROKER-NUM) "," ".")'
            if decimal_comma
            else "FUNCTION TRIM(UT-BROKER-NUM)"
        )
        return [
            f"           MOVE {ref} TO UT-BROKER-NUM",
            "           STRING",
            f'               "|{wire}{NUMERIC_MARK}=" DELIMITED BY SIZE',
            f"               {num_expr} DELIMITED BY SIZE",
            "               INTO UT-BROKER-REQ WITH POINTER UT-BROKER-PTR",
            "           END-STRING",
        ]
    return [
        "           STRING",
        f'               "|{wire}=" DELIMITED BY SIZE',
        f"               FUNCTION SUBSTITUTE(FUNCTION TRIM({ref} TRAILING)",
        f"                   {_ENCODE_OPERANDS})",
        "                   DELIMITED BY SIZE",
        "               INTO UT-BROKER-REQ WITH POINTER UT-BROKER-PTR",
        "           END-STRING",
    ]


def _send_varchar_lines(field_name: str, parts: tuple[str, str]) -> list[str]:
    """Add one `|NAME=text` for a VARCHAR host variable: the first LEN
    characters of its text (none for a length of 0 or less), never its
    binary length bytes."""
    ref = _cobol_ref(field_name)
    length, text = (f"{part} OF {ref}" for part in parts)
    return [
        "           STRING",
        f'               "|{field_name.upper()}=" DELIMITED BY SIZE',
        "               INTO UT-BROKER-REQ WITH POINTER UT-BROKER-PTR",
        "           END-STRING",
        f"           IF {length} > 0",
        "               STRING",
        f"                   FUNCTION SUBSTITUTE({text}(1:FUNCTION MIN(",
        f"                       {length} FUNCTION LENGTH({text})))",
        f"                       {_ENCODE_OPERANDS})",
        "                       DELIMITED BY SIZE",
        "                   INTO UT-BROKER-REQ WITH POINTER UT-BROKER-PTR",
        "               END-STRING",
        "           END-IF",
    ]


def _receive_varchar_lines(
    field_name: str, parts: tuple[str, str], *, decimal_comma: bool = False
) -> list[str]:
    """A VARCHAR host variable gets the column's text in its text item and
    the text's length, which the handler sends, in its length item; a
    length past what the text item holds is cut to it, as the text was."""
    ref = _cobol_ref(field_name)
    length, text = (f"{part} OF {ref}" for part in parts)
    wire = field_name.upper()
    return [
        *_receive_field_lines(wire, text, False, decimal_comma=decimal_comma),
        *_receive_field_lines(
            f"{wire}{VARCHAR_LENGTH_MARK}",
            length,
            True,
            # only a length the handler sent: no row or a null leaves it
            then=[
                f"               IF {length} > FUNCTION LENGTH({text})",
                f"                   MOVE FUNCTION LENGTH({text}) TO {length}",
                "               END-IF",
            ],
            decimal_comma=decimal_comma,
        ),
    ]


def _receive_field_lines(
    wire_name: str,
    target: str,
    numeric: bool,
    then: Sequence[str] = (),
    *,
    decimal_comma: bool = False,
) -> list[str]:
    """Assign the response's `|NAME=value` segment to *target*, by name:
    the order the handler sent its fields in does not matter, and a field
    it did not send (a null's host variable) leaves *target* as it was.
    *then* runs after the assignment, only when the field was sent."""
    if numeric and decimal_comma:
        assign = [
            "               MOVE FUNCTION NUMVAL(",
            "                   FUNCTION SUBSTITUTE(",
            '                       FUNCTION TRIM(UT-BROKER-PART TRAILING) "." ","))',
            f"                   TO {target}",
        ]
    elif numeric:
        assign = [f"               MOVE FUNCTION NUMVAL(UT-BROKER-PART) TO {target}"]
    else:
        assign = [
            "               MOVE FUNCTION SUBSTITUTE(",
            "                   FUNCTION TRIM(UT-BROKER-PART TRAILING)",
            f"                   {_DECODE_OPERANDS})",
            f"                   TO {target}",
        ]
    return [
        "           MOVE 0 TO UT-BROKER-CNT",
        "           MOVE SPACES TO UT-BROKER-VAL UT-BROKER-PART",
        f'           UNSTRING UT-BROKER-RES DELIMITED BY "|{wire_name.upper()}="',
        "               INTO UT-BROKER-SKIP UT-BROKER-VAL",
        "               TALLYING IN UT-BROKER-CNT",
        "           END-UNSTRING",
        "           IF UT-BROKER-CNT > 1",
        '               UNSTRING UT-BROKER-VAL DELIMITED BY "|"',
        "                   INTO UT-BROKER-PART",
        "               END-UNSTRING",
        *assign,
        *then,
        "           END-IF",
    ]


def _overflow_checked(lines: list[str]) -> list[str]:
    """*lines* (the request being built) with each STRING into the request
    noting an overflow, then a stop when one happened: a request cut at
    `BROKER_BUFFER_SIZE` bytes would reach the broker without its later
    inputs, which it would bind as NULL and answer as if nothing were wrong."""
    out: list[str] = []
    for line in lines:
        if line.strip() == "END-STRING":
            out.append('               ON OVERFLOW MOVE "Y" TO UT-BROKER-OVF')
        out.append(line)
    return [
        *out,
        '           IF UT-BROKER-OVF = "Y"',
        '               DISPLAY "lucille mock: the request for this statement"',
        f'                   " is over {BROKER_BUFFER_SIZE} bytes; its inputs cannot all be"',
        '                   " sent" UPON SYSERR',
        "               MOVE 16 TO RETURN-CODE",
        "               STOP RUN",
        "           END-IF",
    ]


def _receive_chunked_response_lines() -> list[str]:
    """Reassemble ``__LUCILLE_RES_PART__|`` / ``__LUCILLE_RES_LAST__|`` frames
    into ``UT-BROKER-RES`` when the response exceeded ``BROKER_RES_CHUNK``."""
    plen = len(RES_PART_PREFIX)
    len_pos = plen + 1
    data_pos = plen + 6
    return [
        f'           IF UT-BROKER-RES(1:{plen}) = "{RES_PART_PREFIX}"',
        "               MOVE UT-BROKER-RES(1:4096) TO UT-BROKER-LINE",
        "               MOVE SPACES TO UT-BROKER-RES",
        "               MOVE 1 TO UT-BROKER-RPTR",
        '               MOVE "N" TO UT-BROKER-DONE',
        '               MOVE "N" TO UT-BROKER-OVF',
        '               PERFORM UNTIL UT-BROKER-DONE = "Y"',
        f"                   MOVE FUNCTION NUMVAL(UT-BROKER-LINE({len_pos}:4))",
        "                       TO UT-BROKER-CLEN",
        "                   IF UT-BROKER-CLEN > 0",
        '                       AND UT-BROKER-OVF = "N"',
        "                       AND UT-BROKER-RPTR + UT-BROKER-CLEN - 1",
        f"                           <= {BROKER_BUFFER_SIZE}",
        f"                       MOVE UT-BROKER-LINE({data_pos}:UT-BROKER-CLEN)",
        "                           TO UT-BROKER-RES(",
        "                               UT-BROKER-RPTR:UT-BROKER-CLEN)",
        "                       ADD UT-BROKER-CLEN TO UT-BROKER-RPTR",
        "                   ELSE",
        "                       IF UT-BROKER-CLEN > 0",
        '                           MOVE "Y" TO UT-BROKER-OVF',
        "                       END-IF",
        "                   END-IF",
        f'                   IF UT-BROKER-LINE(1:{plen}) = "{RES_LAST_PREFIX}"',
        '                       MOVE "Y" TO UT-BROKER-DONE',
        "                   ELSE",
        "                       MOVE SPACES TO UT-BROKER-LINE",
        "                       ACCEPT UT-BROKER-LINE",
        f"                       IF UT-BROKER-LINE(1:{plen}) NOT =",
        f'                               "{RES_PART_PREFIX}"',
        f"                           AND UT-BROKER-LINE(1:{plen}) NOT =",
        f'                               "{RES_LAST_PREFIX}"',
        '                           MOVE "Y" TO UT-BROKER-DONE',
        "                       END-IF",
        "                   END-IF",
        "               END-PERFORM",
        '               IF UT-BROKER-OVF = "Y"',
        '                   DISPLAY "LUCILLE: broker response exceeded "',
        f'                       "{BROKER_BUFFER_SIZE} bytes"',
        "                       UPON SYSERR",
        "                   MOVE 16 TO RETURN-CODE",
        "                   STOP RUN",
        "               END-IF",
        "           END-IF",
    ]


def broker_dispatch_lines(
    category: str,
    key: str,
    *,
    in_fields: Sequence[str] = (),
    out_fields: Sequence[str] = (),
    status_field: str | None = None,
    numeric: Collection[str] = (),
    named_outputs: Sequence[tuple[str, str, bool]] = (),
    case_id: str | None = None,
    no_answer_status: str | None = None,
    varchars: dict[str, tuple[str, str]] | None = None,
    shapes: dict[str, tuple[Any, ...]] | None = None,
    untrimmed: Collection[str] = (),
    decimal_comma: bool = False,
) -> list[str]:
    """Emit COBOL lines that send one broker request and unpack the response.

    The request's key and field values are percent-encoded as
    :func:`lucille.mock.runtime.broker.encode_value` does. The response's
    status goes to *status_field*; each of *out_fields* is assigned from the
    ``NAME=value`` segment that carries its name. *numeric* names the fields
    (upper case) that hold numbers. *named_outputs* adds ``(wire name,
    COBOL target, numeric)`` assignments for response fields that are not
    host variables (``SQLSTATE``, ``SQLERRD3``). *case_id* tells the handler
    which test case is asking. *no_answer_status* is the status to report
    when no broker answered. *varchars* maps a VARCHAR host variable's
    name (upper case) to its (length, text) items: its text travels, not
    its bytes. *shapes* gives each host variable's room (`io_copy.item_shape`),
    sent so the handler can check what fits. *untrimmed* names the text
    fields (upper case) sent with their trailing blanks (LIKE patterns).
    *decimal_comma* adapts numeric wire encoding/decoding for programs with
    ``SPECIAL-NAMES. DECIMAL-POINT IS COMMA.``.
    """
    varchars = varchars or {}
    head = f"|{encode_value(category.upper())}|{encode_value(key)}"
    if case_id is not None:
        head += f"|{CASE_FIELD}={encode_value(case_id)}"
    back = [name.upper() for name in out_fields if _varchar(name, varchars)]
    if back:
        head += f"|{VARCHAR_FIELD}={encode_value(','.join(back))}"
    sized = _shapes_text([*out_fields, *in_fields], shapes or {})
    if sized:
        head += f"|{SHAPES_FIELD}={encode_value(sized)}"
    lines = [
        "           ADD 1 TO UT-BROKER-SEQ",
        "           MOVE SPACE TO UT-BROKER-OVF",
        "           MOVE SPACES TO UT-BROKER-REQ",
        "           MOVE 1 TO UT-BROKER-PTR",
        "           STRING",
        f'               "{REQ_PREFIX}" DELIMITED BY SIZE',
        "               UT-BROKER-SEQ DELIMITED BY SIZE",
        *_literal_lines(head),
        f'               "|{RES_CHUNK_FIELD}={BROKER_RES_CHUNK}" DELIMITED BY SIZE',
        "               INTO UT-BROKER-REQ WITH POINTER UT-BROKER-PTR",
        "           END-STRING",
    ]
    sent_varchar = False
    for field_name in in_fields:
        sent, keeps_blanks = _send_lines(
            field_name, varchars, numeric, untrimmed, decimal_comma=decimal_comma
        )
        lines.extend(sent)
        sent_varchar = sent_varchar or keeps_blanks
    if sent_varchar:
        # A closing "|" (an empty segment, which the handler skips) keeps a
        # VARCHAR's trailing blanks from the request's TRIM TRAILING.
        lines += [
            "           STRING",
            '               "|" DELIMITED BY SIZE',
            "               INTO UT-BROKER-REQ WITH POINTER UT-BROKER-PTR",
            "           END-STRING",
        ]
    lines = _overflow_checked(lines)
    lines += [
        "           DISPLAY FUNCTION TRIM(UT-BROKER-REQ TRAILING)",
        "           MOVE SPACES TO UT-BROKER-RES",
        "           ACCEPT UT-BROKER-RES",
        *_receive_chunked_response_lines(),
        '           UNSTRING UT-BROKER-RES DELIMITED BY "|" INTO',
        "               UT-BROKER-TAG",
        "               UT-BROKER-RSEQ",
        "               UT-BROKER-STATUS",
        "           END-UNSTRING",
    ]
    if no_answer_status is not None:
        # Run with nothing on the other side of the pipe (a pipeline that
        # starts no broker), the ACCEPT reads nothing: that is a failure,
        # not a blank status that reads as success.
        lines += [
            f'           IF UT-BROKER-TAG NOT = "{RES_PREFIX.rstrip("|")}"',
            f'               MOVE "{no_answer_status}" TO UT-BROKER-STATUS',
            "           END-IF",
        ]
    if status_field:
        lines.append(
            f"           MOVE FUNCTION NUMVAL(UT-BROKER-STATUS) TO {status_field.upper()}"
        )
    for wire_name, target, is_number in named_outputs:
        lines.extend(
            _receive_field_lines(
                wire_name, target, is_number, decimal_comma=decimal_comma
            )
        )
    for field_name in out_fields:
        parts = _varchar(field_name, varchars)
        if parts is not None:
            lines.extend(
                _receive_varchar_lines(field_name, parts, decimal_comma=decimal_comma)
            )
            continue
        lines.extend(
            _receive_field_lines(
                field_name,
                _cobol_ref(field_name),
                _is_numeric(field_name, numeric),
                decimal_comma=decimal_comma,
            )
        )
    return lines


def _directive_key_pairs(directives: Sequence[Any]) -> set[tuple[str, str]]:
    pairs: set[tuple[str, str]] = set()
    for directive in directives:
        cat = str(getattr(directive, "category", "") or "").upper()
        if hasattr(getattr(directive, "category", None), "value"):
            cat = str(directive.category.value).upper()
        key = str(getattr(directive, "key", "") or "").upper()
        if cat and key:
            pairs.add((cat, key))
    return pairs


def hybrid_broker_sites(
    sites: Sequence[Any], directives: Sequence[Any]
) -> tuple[list[Any], list[Any]]:
    """Partition boundary *sites* into ``(static_mocked, brokered)``.

    Explicit static ``MOCK`` directives in *directives* always take precedence
    over live broker dispatch so a test case can override one statement while
    running the rest against the broker.
    """
    static_keys = _directive_key_pairs(directives)
    static_sites: list[Any] = []
    broker_sites: list[Any] = []
    for site in sites:
        cat_obj = getattr(site, "category", "")
        cat = str(cat_obj.value if hasattr(cat_obj, "value") else cat_obj).upper()
        keys = [str(k).upper() for k in (getattr(site, "keys", None) or ())]
        if any((cat, k) in static_keys for k in keys):
            static_sites.append(site)
        else:
            broker_sites.append(site)
    return static_sites, broker_sites
