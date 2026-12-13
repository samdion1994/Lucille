"""COBOL for a program that runs as one task of a CICS session.

`lu mock screens` runs each online program compiled, once per task, against
a `runtime.cics_session.CicsSession`. Every EXEC CICS command a case does
not mock is replaced by the lines built here: they send the command and its
operands through the runtime broker (`runtime.cics_wire.CicsTask`
answers), then take back the response code and whatever the command
returns.

The exchange is a few small requests per command, so no line limit of the
compiler's ACCEPT (8,191 characters in GnuCOBOL 3.2) or of a request buffer
bounds an operand:

* ``PUT``  one operand the command reads: its bytes as hex (``X=``, in
  10,000-byte pieces), or a number (``V=``).
* the command itself: its verb, its source line (``LINE=``, which no
  ``PUT`` or ``GET`` of the wire has, so EXEC CICS PUT CONTAINER is told
  from them), its literal operands and flags, and the data name behind each operand (``OPTION@=NAME``). The
  response's status is the command's RESP.
* ``GET`` / ``GETN``  one operand the command wrote, in 1,000-byte pieces
  of hex, or as a number.

Bytes travel as hex because a COMMAREA or a record holds binary fields and
LOW-VALUES, which a text line would not carry.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass

from lucille.mock.analysis.cics_handle import label_in_state
from lucille.mock.runtime.broker import REQ_PREFIX, RES_PREFIX, encode_value
from lucille.mock.runtime.cics_resp_codes import DFHRESP_VALUES

#: The request field naming the test case that sent it.
CASE_FIELD = "__CASE"
#: The key of the request that starts a task (the session answers with the
#: EIB values and the COMMAREA the task starts with).
TASK_KEY = "TASK"
#: The number the task starts with that says the program runs at a LINKed
#: level, and the operand its RETURN then sends: the COMMAREA it holds,
#: which under CICS is its caller's storage.
LINKED_KEY = "LINKED"
LINK_AREA = "LINKAREA"
#: Bytes of an operand per GET response (2,000 hex characters).
GET_CHUNK = 1000
#: Bytes of an operand per PUT request: the broker reads a line of at most
#: 64 KiB at once, and this keeps a request well under it.
PUT_CHUNK = 10000
#: The largest operand the scratch fields hold, CICS's own COMMAREA limit.
MAX_OPERAND = 32767

#: Options whose operand is a number, whatever the item's own type.
NUMERIC_OPTIONS = frozenset(
    {
        "LENGTH",
        "FLENGTH",
        "KEYLENGTH",
        "ITEM",
        "NUMITEMS",
        "ABSTIME",
        "MAXLENGTH",
        "NUMREC",
        "REQID",
    }
)
#: Options that say how a failure is reported, not what the command does.
_HANDLING_OPTIONS = frozenset({"RESP", "RESP2", "NOHANDLE"})
#: Commands whose operands are paragraph labels (`HANDLE ABEND LABEL(p)`,
#: `HANDLE CONDITION NOTFND(p)`, `HANDLE AID PF3(p)`), never data: only
#: their names travel.
_LABEL_COMMANDS = frozenset({"HANDLE", "IGNORE", "PUSH", "POP"})
#: command verb -> the options the command may write (its other options
#: are only read).
_WRITTEN: dict[str, frozenset[str]] = {
    "READ": frozenset({"INTO", "SET", "LENGTH", "RIDFLD"}),
    "READNEXT": frozenset({"INTO", "SET", "LENGTH", "RIDFLD"}),
    "READPREV": frozenset({"INTO", "SET", "LENGTH", "RIDFLD"}),
    "READQ": frozenset({"INTO", "SET", "LENGTH", "NUMITEMS"}),
    "DELETE": frozenset({"NUMREC"}),
    "WRITEQ": frozenset({"ITEM", "NUMITEMS"}),
    "RECEIVE": frozenset({"INTO", "SET", "LENGTH"}),
    "LINK": frozenset({"COMMAREA"}),
    "GET": frozenset({"INTO", "SET", "FLENGTH"}),
    "ASKTIME": frozenset({"ABSTIME"}),
}
#: Options a command that writes them never reads.
_WRITE_ONLY = frozenset({"INTO", "SET", "NUMITEMS", "NUMREC"})
#: With SET (CICS hands back the address of its own copy), the length is
#: an output only: there is no area of the program's to say the size of.
_SET_LENGTHS = frozenset({"LENGTH", "FLENGTH"})
#: FORMATTIME reads these and writes every other operand.
_FORMATTIME_READ = frozenset({"ABSTIME", "DATESEP", "TIMESEP"})

_WORD_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]*")
_EXEC_RE = re.compile(r"\bEXEC\s+CICS\b(.*?)(?:\bEND-EXEC\b|\Z)", re.I | re.S)
_LENGTH_OF_RE = re.compile(r"^LENGTH\s+OF\b", re.I)
#: A whole numeric literal: `1-RECORD` is a data name, not a number.
_NUMBER_RE = re.compile(r"^[+-]?(\d+([.,]\d+)?|[.,]\d+)$")


@dataclass(frozen=True)
class CicsOperand:
    """One option of an EXEC CICS command as the program wrote it. `text`
    is the operand between the parentheses (None for a flag such as
    ERASE)."""

    option: str
    text: str | None = None

    @property
    def kind(self) -> str:
        """ "flag", "text" (a quoted literal), "number" (a numeric literal
        or a `LENGTH OF` expression) or "data" (a data reference)."""
        if self.text is None:
            return "flag"
        if self.text[:1] in "\"'":
            return "text"
        if _NUMBER_RE.match(self.text) or _LENGTH_OF_RE.match(self.text):
            return "number"
        return "data"

    @property
    def literal(self) -> str:
        """A quoted literal's own text, with doubled COBOL quotes unescaped."""
        text = self.text or ""
        if len(text) >= 2 and text[0] in "\"'" and text[0] == text[-1]:
            return text[1:-1].replace(text[0] * 2, text[0])
        return text

    @property
    def data_name(self) -> str:
        """The data name a data reference starts with, upper case."""
        match = _WORD_RE.match(self.text or "")
        return match.group(0).upper() if match else ""


def _without_comment(line: str) -> str:
    """`line` up to an inline `*>` comment that is outside a literal."""
    quote = ""
    for index, char in enumerate(line):
        if quote:
            if char == quote:
                quote = ""
        elif char in "\"'":
            quote = char
        elif line.startswith("*>", index):
            return line[:index]
    return line


def _balanced(text: str, start: int) -> int:
    """The index after the parenthesis closing the one at `start`, quotes
    respected (the end of the text when it never closes)."""
    depth = 0
    quote = ""
    for index in range(start, len(text)):
        char = text[index]
        if quote:
            if char == quote:
                quote = ""
        elif char in "\"'":
            quote = char
        elif char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
            if depth == 0:
                return index + 1
    return len(text)


def _normalize_operand(raw: str) -> str:
    """Collapse whitespace outside quoted literals while preserving literal spaces."""
    stripped = raw.strip()
    if stripped[:1] in "\"'" and len(stripped) >= 2 and stripped[-1] == stripped[0]:
        return stripped
    return " ".join(stripped.split())


def parse_cics_command(statement_text: str) -> tuple[str, list[CicsOperand]]:
    """(verb, options) of the EXEC CICS command in `statement_text`, the
    statement's own source lines. Read from the source and not from the
    parsed statement, whose option values have lost their quotes: a
    literal `'COSGN0A'` and a data name `COSGN0A` are the same there."""
    text = " ".join(_without_comment(line) for line in statement_text.splitlines())
    match = _EXEC_RE.search(text)
    body = match.group(1) if match else text
    operands: list[CicsOperand] = []
    index = 0
    while index < len(body):
        word = _WORD_RE.match(body, index)
        if word is None:
            index += 1
            continue
        index = word.end()
        rest = len(body) - len(body[index:].lstrip())
        operand: str | None = None
        if rest < len(body) and body[rest] == "(":
            index = _balanced(body, rest)
            operand = _normalize_operand(body[rest + 1 : index - 1])
        operands.append(CicsOperand(word.group(0).upper(), operand))
    if not operands:
        return "", []
    return operands[0].option, operands[1:]


def _is_written(verb: str, option: str) -> bool:
    if verb == "ASSIGN":
        return True
    if verb == "FORMATTIME":
        return option not in _FORMATTIME_READ
    return option in _WRITTEN.get(verb, frozenset())


def _is_read(verb: str, option: str) -> bool:
    if not _is_written(verb, option):
        return True
    return verb not in ("ASSIGN", "FORMATTIME") and option not in _WRITE_ONLY


def _is_number(operand: CicsOperand, numeric: Collection[str]) -> bool:
    if operand.kind == "number" or operand.option in NUMERIC_OPTIONS:
        return True
    # A record key travels as the bytes the item holds: sent as a number,
    # `0007` in a PIC 9(4) would reach the file as `7`.
    return operand.option != "RIDFLD" and operand.data_name in numeric


def _implied_map_area(
    verb: str, operands: Sequence[CicsOperand], known: Collection[str]
) -> CicsOperand | None:
    """The map area BMS implies when SEND MAP names no FROM and RECEIVE MAP
    no INTO: the literal map name followed by O, or by I."""
    option, suffix = ("FROM", "O") if verb == "SEND" else ("INTO", "I")
    if verb not in ("SEND", "RECEIVE") or any(op.option == option for op in operands):
        return None
    if any(op.option == "MAPONLY" for op in operands):
        return None
    for operand in operands:
        if operand.option == "MAP" and operand.kind == "text":
            name = f"{operand.literal.strip().upper()}{suffix}"
            return CicsOperand(option, name) if name in known else None
    return None


def _into_length(verb: str, operands: Sequence[CicsOperand]) -> list[CicsOperand]:
    """GET CONTAINER INTO(area): the area's length, which the session
    needs for the LENGERR CICS gives when the container is longer."""
    if verb != "GET" or not any(op.option == "CONTAINER" for op in operands):
        return []
    into = next((op for op in operands if op.option == "INTO"), None)
    if into is None or into.kind != "data":
        return []
    return [CicsOperand("INTOLEN", f"LENGTH OF {into.text}")]


def _command_text(
    verb: str,
    line: int,
    operands: Sequence[CicsOperand],
    handled: bool,
    ignored: Sequence[int] = (),
    aids: Sequence[str] = (),
) -> str:
    """The command request's key and literal fields, as the wire carries
    them (values percent-encoded)."""
    fields = [("LINE", str(line))]
    if handled:
        fields.append(("HANDLED", "1"))
    if ignored:
        fields.append(("IGNORED", ",".join(str(code) for code in ignored)))
    if aids:
        fields.append(("AIDS", ",".join(aids)))
    for operand in operands:
        kind = operand.kind
        if kind == "flag":
            fields.append((operand.option, "1"))
        elif kind == "text":
            fields.append((operand.option, operand.literal))
        elif kind == "number" and not _LENGTH_OF_RE.match(operand.text or ""):
            fields.append((operand.option, operand.text or ""))
        elif kind == "data":
            fields.append((f"{operand.option}@", operand.data_name))
    return "|".join(
        [
            encode_value(verb),
            *(f"{name}={encode_value(value)}" for name, value in fields),
        ]
    )


def _move_literal(text: str, target: str) -> list[str]:
    """MOVE a long literal to `target`, a piece per line."""
    pieces = [text[at : at + 50] for at in range(0, len(text), 50)] or [""]
    lines = [f"MOVE SPACES TO {target}", "STRING"]
    lines += [
        '    "' + piece.replace('"', '""') + '" DELIMITED BY SIZE' for piece in pieces
    ]
    return [*lines, f"    INTO {target}", "END-STRING"]


#: The option that says how much of a data area a command takes.
_AREA_LENGTH = {"FROM": ("FLENGTH", "LENGTH"), "COMMAREA": ("LENGTH",)}


def _area_length(operand: CicsOperand, operands: Sequence[CicsOperand]) -> str:
    """What the command gives as the length of `operand`'s area, or ""."""
    for option in _AREA_LENGTH.get(operand.option, ()):
        for other in operands:
            if other.option == option and other.text:
                return other.text
    return ""


def _put_lines(operand: CicsOperand, number: bool, length: str = "") -> list[str]:
    text = operand.text or ""
    name = f'MOVE "{operand.option}" TO UT-CICS-NAME'
    if number:
        return [name, f"MOVE {text} TO UT-CICS-NUMV", "PERFORM UT-CICS-PUTN"]
    # The command's own length, when shorter than the item, is all that
    # travels: a 10-byte FLENGTH of a large buffer is 10 bytes.
    shorter = (
        [
            f"IF {length} >= 0 AND {length} < UT-CICS-LEN",
            f"    MOVE {length} TO UT-CICS-LEN",
            "END-IF",
        ]
        if length
        else []
    )
    return [
        name,
        f"MOVE LENGTH OF {text} TO UT-CICS-LEN",
        *shorter,
        f"MOVE FUNCTION HEX-OF({text}) TO UT-CICS-HEX",
        "PERFORM UT-CICS-PUT",
    ]


def _get_lines(
    option: str, target: str, number: bool, *, prefix_only: bool = False
) -> list[str]:
    name = f'MOVE "{option}" TO UT-CICS-NAME'
    if number:
        return [
            name,
            "PERFORM UT-CICS-GETN",
            'IF UT-CICS-FOUND = "Y"',
            f"    MOVE UT-CICS-NUMV TO {target}",
            "END-IF",
        ]
    # *prefix_only*: what came back fills only its own bytes, not the rest
    # of the item with spaces
    if not prefix_only:
        copy = [f"    MOVE UT-CICS-BUF(1:UT-CICS-LEN) TO {target}"]
    elif "(" not in target:
        copy = [f"    MOVE UT-CICS-BUF(1:UT-CICS-LEN) TO {target}(1:UT-CICS-LEN)"]
    else:
        # a reference-modified or subscripted item takes no second
        # reference modification: its bytes are kept aside, overlaid with
        # what came back, and moved back whole
        copy = [
            f"    MOVE {target} TO UT-CICS-KEEP",
            "    MOVE UT-CICS-BUF(1:UT-CICS-LEN) TO UT-CICS-KEEP(1:UT-CICS-LEN)",
            f"    MOVE UT-CICS-KEEP(1:UT-CICS-MAX) TO {target}",
        ]
    return [
        name,
        f"MOVE LENGTH OF {target} TO UT-CICS-MAX",
        "PERFORM UT-CICS-GET",
        'IF UT-CICS-FOUND = "Y" AND UT-CICS-LEN > 0',
        *copy,
        "END-IF",
    ]


_ADDRESS_OF_RE = re.compile(r"^ADDRESS\s+OF\s+(.+)$", re.I)


def _response_lines(
    eib_names: Sequence[str], responses: Mapping[str, str | None]
) -> list[str]:
    """EIBRESP / EIBRESP2 and the command's RESP / RESP2 items: the
    response code, and the RESP2 the session gives (0 when it knows none)."""
    resp2 = [
        target
        for target in (
            "EIBRESP2" if "EIBRESP2" in eib_names else "",
            responses.get("RESP2") or "",
        )
        if target
    ]
    lines: list[str] = []
    if resp2:
        lines += [
            "MOVE 0 TO UT-CICS-RESP2",
            *_get_lines("RESP2", "UT-CICS-RESP2", True),
        ]
    if "EIBRESP" in eib_names:
        lines.append("MOVE UT-CICS-RESP TO EIBRESP")
    if responses.get("RESP"):
        lines.append(f"MOVE UT-CICS-RESP TO {responses['RESP']}")
    return lines + [f"MOVE UT-CICS-RESP2 TO {target}" for target in resp2]


def _set_lines(target: str) -> list[str]:
    """SET(ptr) / SET(ADDRESS OF item): the data the command returns (sent
    as INTO) in storage of its own, whose address goes to *target*, as CICS
    hands back the address of its copy of the record. A LINKAGE item the
    test folds into WORKING-STORAGE (`splicer.linkage`) has storage of its
    own and cannot be re-addressed, so `ADDRESS OF item` gets the data
    moved into the item instead."""
    item = _ADDRESS_OF_RE.match(" ".join(target.split()))
    if item is not None:
        return [
            'MOVE "INTO" TO UT-CICS-NAME',
            f"MOVE LENGTH OF {item.group(1)} TO UT-CICS-MAX",
            "PERFORM UT-CICS-GET",
            'IF UT-CICS-FOUND = "Y"',
            f"    MOVE LOW-VALUES TO {item.group(1)}",
            "    IF UT-CICS-LEN > 0",
            f"        MOVE UT-CICS-BUF(1:UT-CICS-LEN) TO {item.group(1)}",
            "    END-IF",
            "END-IF",
        ]
    return [
        'MOVE "INTO" TO UT-CICS-NAME',
        f"MOVE {MAX_OPERAND} TO UT-CICS-MAX",
        "PERFORM UT-CICS-GET",
        'IF UT-CICS-FOUND = "Y"',
        "    ALLOCATE UT-CICS-MAX CHARACTERS RETURNING UT-CICS-PTR",
        "    SET ADDRESS OF UT-CICS-SETAREA TO UT-CICS-PTR",
        "    MOVE LOW-VALUES TO UT-CICS-SETAREA(1:UT-CICS-MAX)",
        "    IF UT-CICS-LEN > 0",
        "        MOVE UT-CICS-BUF(1:UT-CICS-LEN) TO UT-CICS-SETAREA(1:UT-CICS-LEN)",
        "    END-IF",
        f"    SET {target} TO UT-CICS-PTR",
        "END-IF",
    ]


def ignored_codes(state: Mapping[str, str | None]) -> list[int]:
    """The EIBRESP numbers an IGNORE CONDITION in force covers, under one
    condition map (`analysis.cics_handle.handle_states`): a condition's
    own entry first, then ERROR's, as in CICS."""
    codes = {
        code
        for name, code in DFHRESP_VALUES.items()
        if code and label_in_state(dict(state), name) == (None, True)
    }
    return sorted(codes)


def real_cics_site_lines(
    statement_text: str,
    line: int,
    *,
    numeric: Collection[str] = (),
    known: Collection[str] = (),
    eib_names: Sequence[str] = (),
    handle_state: Mapping[str, str | None] | None = None,
    aid_state: Mapping[str, str] | None = None,
) -> list[str]:
    """The lines that run one EXEC CICS command against the session, with
    no indentation: send what the command reads, the command, then take
    its response code and what it wrote.

    `numeric` names the program's numeric items, `known` every data name
    it declares (to find the map area a SEND MAP or RECEIVE MAP implies),
    `eib_names` whichever of EIBRESP / EIBRESP2 it has, `handle_state` the
    HANDLE / IGNORE CONDITION map in force at the command (the session goes
    on, with no problem, after a condition it ignores), `aid_state` the
    HANDLE AID keys in force (a RECEIVE with no RESP / NOHANDLE goes to the
    pressed key's label, as under CICS)."""
    verb, operands = parse_cics_command(statement_text)
    implied = _implied_map_area(verb, operands, known)
    if implied is not None:
        operands = [*operands, implied]
    operands = [*operands, *_into_length(verb, operands)]
    handled = any(op.option in _HANDLING_OPTIONS for op in operands)
    responses = {
        op.option: op.text
        for op in operands
        if op.option in ("RESP", "RESP2") and op.text
    }
    operands = [op for op in operands if op.option not in _HANDLING_OPTIONS]
    aid_labels = dict(aid_state or {}) if verb == "RECEIVE" and not handled else {}
    data_operands = [] if verb in _LABEL_COMMANDS else operands
    lines: list[str] = []
    sets = any(op.option == "SET" for op in data_operands)
    for operand in data_operands:
        if operand.kind in ("flag", "text") or not _is_read(verb, operand.option):
            continue
        if sets and operand.option in _SET_LENGTHS:
            continue
        is_length_of = bool(_LENGTH_OF_RE.match(operand.text or ""))
        if operand.kind == "number" and not is_length_of:
            continue  # a numeric literal travels with the command
        lines.extend(
            _put_lines(
                operand,
                _is_number(operand, numeric),
                _area_length(operand, operands),
            )
        )
    if verb == "RETURN":
        lines.append("PERFORM UT-CICS-RETURN-AREA")
    lines.extend(
        _move_literal(
            _command_text(
                verb,
                line,
                operands,
                handled,
                ignored_codes(handle_state or {}),
                [key if label else f"-{key}" for key, label in aid_labels.items()],
            ),
            "UT-CICS-CMD",
        )
    )
    lines.append("PERFORM UT-CICS-EXEC")
    lines += _response_lines(eib_names, responses)
    for operand in data_operands:
        if operand.kind != "data" or not _is_written(verb, operand.option):
            continue
        if operand.option == "SET":
            lines.extend(_set_lines(operand.text or ""))
            continue
        lines.extend(
            _get_lines(
                operand.option,
                operand.text or "",
                _is_number(operand, numeric),
                # LINK ... LENGTH(n): the bytes past n stay the caller's own
                prefix_only=verb == "LINK" and operand.option == "COMMAREA",
            )
        )
    return lines + _aid_go_lines(list(aid_labels.values()))


def _aid_go_lines(labels: Sequence[str]) -> list[str]:
    """The GO TO a HANDLE AID label: the session answers AIDGO, the place
    in the AIDS list of the key that applies (0 for none). A key listed
    with no label (cancelled while ANYKEY has one, sent as ``-PF10``) goes
    on with the next statement."""
    if not any(labels):
        return []
    lines = ["MOVE 0 TO UT-CICS-AIDGO"]
    lines += _get_lines("AIDGO", "UT-CICS-AIDGO", number=True)
    lines.append("EVALUATE UT-CICS-AIDGO")
    for place, label in enumerate(labels, start=1):
        if label:
            lines += [f"    WHEN {place}", f"        GO TO {label}"]
    return [*lines, "END-EVALUATE"]


def working_storage_lines() -> list[str]:
    """The scratch fields the lines above and the paragraphs below use, on
    top of `broker_splice.broker_working_storage_lines`."""
    return [
        "01  UT-CICS-CMD            PIC X(2048) VALUE SPACES.",
        "01  UT-CICS-NAME           PIC X(40) VALUE SPACES.",
        "01  UT-CICS-LEN            PIC 9(9) VALUE 0.",
        "01  UT-CICS-MAX            PIC 9(9) VALUE 0.",
        "01  UT-CICS-TOT            PIC 9(9) VALUE 0.",
        "01  UT-CICS-GOT            PIC 9(9) VALUE 0.",
        "01  UT-CICS-AIDGO          PIC 9(4) VALUE 0.",
        "01  UT-CICS-NUMV           PIC S9(18) VALUE 0.",
        "01  UT-CICS-NUMED          PIC -(18)9.",
        "01  UT-CICS-EDIT           PIC Z(8)9.",
        "01  UT-CICS-EDIT2          PIC Z(8)9.",
        "01  UT-CICS-RESP           PIC S9(9) VALUE 0.",
        "01  UT-CICS-RESP2          PIC S9(9) VALUE 0.",
        "01  UT-CICS-LINKED         PIC 9 VALUE 0.",
        "01  UT-CICS-CALEN          PIC 9(9) VALUE 0.",
        '01  UT-CICS-FOUND          PIC X VALUE "N".',
        "01  UT-CICS-TOTX           PIC X(40) VALUE SPACES.",
        f"01  UT-CICS-PART           PIC X({GET_CHUNK * 2 + 2}) VALUE SPACES.",
        f"01  UT-CICS-HEXIN          PIC X({GET_CHUNK * 2}) VALUE SPACES.",
        f"01  UT-CICS-CHUNK          PIC X({GET_CHUNK}) VALUE SPACES.",
        f"01  UT-CICS-HEX            PIC X({MAX_OPERAND * 2}) VALUE SPACES.",
        f"01  UT-CICS-BUF            PIC X({MAX_OPERAND}) VALUE SPACES.",
        f"01  UT-CICS-KEEP           PIC X({MAX_OPERAND}) VALUE SPACES.",
        "01  UT-CICS-PTR            USAGE POINTER.",
        f"01  UT-CICS-SETAREA        PIC X({MAX_OPERAND}) BASED.",
    ]


_REQUEST = f'DISPLAY "{REQ_PREFIX}" UT-BROKER-SEQ "|CICS|'
_CASE = f'"|{CASE_FIELD}=" FUNCTION TRIM(UT-CURRENT-CASE)'
_ANSWERED = f'UT-BROKER-TAG = "{RES_PREFIX.rstrip("|")}"'


def _paragraph(name: str, body: Sequence[str]) -> list[str]:
    lines = [f"       {name}."]
    lines += [f"           {text}" for text in body[:-1]]
    return [*lines, f"           {body[-1]}.", ""]


def _task_start_body(eib: bool, commarea: str | None) -> list[str]:
    body = [f'MOVE "{TASK_KEY}" TO UT-CICS-CMD', "PERFORM UT-CICS-EXEC"]
    body.extend(_get_lines(LINKED_KEY, "UT-CICS-LINKED", number=True))
    if eib:
        for name in ("EIBCALEN", "EIBDATE", "EIBTIME", "EIBTASKN"):
            body.extend(_get_lines(name, name, number=True))
        for name in ("EIBAID", "EIBTRNID", "EIBTRMID"):
            body.extend(_get_lines(name, name, number=False))
    if commarea:
        # How much COMMAREA the task was given, EIB or not: a LINKed
        # program's RETURN sends back no more (`UT-CICS-RETURN-AREA`).
        body.extend(_get_lines("EIBCALEN", "UT-CICS-CALEN", number=True))
        body.extend(_get_lines("COMMAREA", commarea, number=False))
    return body


def support_paragraphs(eib: bool, commarea: str | None) -> list[str]:
    """The paragraphs the site lines PERFORM, and `UT-CICS-TASK-START`,
    which a case PERFORMs before the program: it asks the session what the
    task starts with and sets the EIB (when the program has one, `eib`)
    and the COMMAREA (`commarea`, the name the program declares it by)."""
    exchange = [
        "MOVE SPACES TO UT-BROKER-RES UT-BROKER-TAG UT-BROKER-STATUS",
        "MOVE SPACES TO UT-CICS-TOTX UT-CICS-PART",
        "ACCEPT UT-BROKER-RES",
        'UNSTRING UT-BROKER-RES DELIMITED BY "|" INTO',
        "    UT-BROKER-TAG UT-BROKER-RSEQ UT-BROKER-STATUS",
        "    UT-CICS-TOTX UT-CICS-PART",
        "END-UNSTRING",
    ]
    lines: list[str] = []
    lines += _paragraph(
        "UT-CICS-EXEC",
        [
            "ADD 1 TO UT-BROKER-SEQ",
            f'{_REQUEST}" FUNCTION TRIM(UT-CICS-CMD)',
            f"    {_CASE}",
            *exchange,
            # With no session on the other side of the pipe the command
            # fails as an invalid request, never as a success.
            f"IF {_ANSWERED}",
            "    MOVE FUNCTION NUMVAL(UT-BROKER-STATUS) TO UT-CICS-RESP",
            "ELSE",
            "    MOVE 16 TO UT-CICS-RESP",
            "END-IF",
        ],
    )
    lines += _paragraph(
        "UT-CICS-PUT",
        [
            # More than the scratch fields hold: the session is told, and
            # fails the scenario, before the cut operand is sent.
            f"IF UT-CICS-LEN > {MAX_OPERAND}",
            f"    MOVE {MAX_OPERAND} TO UT-CICS-LEN",
            "    ADD 1 TO UT-BROKER-SEQ",
            f'    {_REQUEST}PUT" {_CASE}',
            '        "|N=" FUNCTION TRIM(UT-CICS-NAME) "|L=1"',
            *(f"    {line}" for line in exchange),
            "END-IF",
            "MOVE 0 TO UT-CICS-GOT",
            "PERFORM UT-CICS-PUT-PIECE WITH TEST AFTER",
            "    UNTIL UT-CICS-GOT >= UT-CICS-LEN",
        ],
    )
    lines += _paragraph(
        "UT-CICS-PUT-PIECE",
        [
            "ADD 1 TO UT-BROKER-SEQ",
            "COMPUTE UT-CICS-TOT = UT-CICS-LEN - UT-CICS-GOT",
            f"IF UT-CICS-TOT > {PUT_CHUNK}",
            f"    MOVE {PUT_CHUNK} TO UT-CICS-TOT",
            "END-IF",
            "IF UT-CICS-TOT = 0",
            f'    {_REQUEST}PUT" {_CASE}',
            '        "|N=" FUNCTION TRIM(UT-CICS-NAME) "|X="',
            "ELSE",
            f'    {_REQUEST}PUT" {_CASE}',
            '        "|N=" FUNCTION TRIM(UT-CICS-NAME) "|X="',
            "        UT-CICS-HEX(UT-CICS-GOT * 2 + 1:UT-CICS-TOT * 2)",
            "END-IF",
            "ADD UT-CICS-TOT TO UT-CICS-GOT",
            *exchange,
        ],
    )
    lines += _paragraph(
        "UT-CICS-PUTN",
        [
            "ADD 1 TO UT-BROKER-SEQ",
            "MOVE UT-CICS-NUMV TO UT-CICS-NUMED",
            f'{_REQUEST}PUT" {_CASE}',
            '    "|N=" FUNCTION TRIM(UT-CICS-NAME)',
            '    "|V=" FUNCTION TRIM(UT-CICS-NUMED)',
            *exchange,
        ],
    )
    lines += _paragraph(
        "UT-CICS-GETN",
        [
            "ADD 1 TO UT-BROKER-SEQ",
            'MOVE "N" TO UT-CICS-FOUND',
            f'{_REQUEST}GETN" {_CASE}',
            '    "|N=" FUNCTION TRIM(UT-CICS-NAME)',
            *exchange,
            f'IF {_ANSWERED} AND UT-BROKER-STATUS = "0"',
            '    MOVE "Y" TO UT-CICS-FOUND',
            "    MOVE FUNCTION NUMVAL(UT-CICS-TOTX(3:)) TO UT-CICS-NUMV",
            "END-IF",
        ],
    )
    lines += _paragraph(
        "UT-CICS-GET",
        [
            "MOVE 0 TO UT-CICS-LEN",
            'MOVE "N" TO UT-CICS-FOUND',
            f"IF UT-CICS-MAX > {MAX_OPERAND}",
            f"    MOVE {MAX_OPERAND} TO UT-CICS-MAX",
            "END-IF",
            "MOVE 1 TO UT-CICS-TOT",
            "PERFORM UT-CICS-GET-PIECE",
            "    UNTIL UT-CICS-LEN >= UT-CICS-TOT",
        ],
    )
    lines += _paragraph(
        "UT-CICS-GET-PIECE",
        [
            "ADD 1 TO UT-BROKER-SEQ",
            "MOVE UT-CICS-LEN TO UT-CICS-EDIT",
            "MOVE UT-CICS-MAX TO UT-CICS-EDIT2",
            f'{_REQUEST}GET" {_CASE}',
            '    "|N=" FUNCTION TRIM(UT-CICS-NAME)',
            '    "|O=" FUNCTION TRIM(UT-CICS-EDIT)',
            '    "|M=" FUNCTION TRIM(UT-CICS-EDIT2)',
            *exchange,
            f'IF {_ANSWERED} AND UT-BROKER-STATUS = "0"',
            '    MOVE "Y" TO UT-CICS-FOUND',
            "    MOVE FUNCTION NUMVAL(UT-CICS-TOTX(3:)) TO UT-CICS-TOT",
            "ELSE",
            "    MOVE UT-CICS-LEN TO UT-CICS-TOT",
            "END-IF",
            "IF UT-CICS-TOT > UT-CICS-LEN",
            "    COMPUTE UT-CICS-GOT = UT-CICS-TOT - UT-CICS-LEN",
            f"    IF UT-CICS-GOT > {GET_CHUNK}",
            f"        MOVE {GET_CHUNK} TO UT-CICS-GOT",
            "    END-IF",
            f"    MOVE UT-CICS-PART(3:{GET_CHUNK * 2}) TO UT-CICS-HEXIN",
            "    MOVE FUNCTION HEX-TO-CHAR(UT-CICS-HEXIN) TO UT-CICS-CHUNK",
            "    MOVE UT-CICS-CHUNK(1:UT-CICS-GOT)",
            "        TO UT-CICS-BUF(UT-CICS-LEN + 1:UT-CICS-GOT)",
            "    ADD UT-CICS-GOT TO UT-CICS-LEN",
            "END-IF",
        ],
    )
    lines += _paragraph("UT-CICS-TASK-START", _task_start_body(eib, commarea))
    lines += _paragraph("UT-CICS-RETURN-AREA", _return_area_body(commarea))
    return lines


def _return_area_body(commarea: str | None) -> list[str]:
    """Before a RETURN at a LINKed level, send the COMMAREA the program
    holds, no more than it was given (`UT-CICS-CALEN`, taken at task start
    whether or not the program has an EIB): the session gives its caller
    back as many bytes as it passed, and a large DFHCOMMAREA must not
    overflow the wire."""
    if not commarea:
        return ["CONTINUE"]
    put = _put_lines(
        CicsOperand(LINK_AREA, commarea), number=False, length="UT-CICS-CALEN"
    )
    return ["IF UT-CICS-LINKED = 1", *(f"    {line}" for line in put), "END-IF"]
