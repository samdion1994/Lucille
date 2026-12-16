"""The plumbing every session task shares: the wire of `splicer.cics_wire`.

A program spliced for `lu mock screens` talks to the session over the
runtime broker in small requests: ``PUT`` one operand the next command
reads, the command itself (its verb, its source line and its literal
operands), ``GET`` / ``GETN`` one operand the command wrote. `WireTask`
holds the operands between those requests; a subclass says what a command
does (`runtime.cics_wire.CicsTask` for EXEC CICS, `runtime.ims_wire.ImsTask`
for DL/I calls).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field

from lucille.mock.runtime.broker import BrokerRequest, BrokerResponse
from lucille.mock.runtime.cics_recovery import ascii_upper

#: Bytes of an operand per GET response, as `splicer.cics_wire.GET_CHUNK`.
GET_CHUNK = 1000
#: The largest operand the spliced program sends, as
#: `splicer.cics_wire.MAX_OPERAND`.
MAX_OPERAND = 32767
#: The request that starts a task, as `splicer.cics_wire.TASK_KEY`.
TASK_KEY = "TASK"
_REQUEST_FIELDS = frozenset({"LINE", "HANDLED", "__CASE"})


def _text(data: bytes) -> str:
    """Bytes as the text a terminal shows: LOW-VALUES are blanks."""
    return data.decode("latin-1").replace("\x00", " ")


@dataclass
class CicsJournal:
    """What the tasks of one scenario did, and what could not be answered
    as CICS would have."""

    commands: list[tuple[str, int, str, int]] = field(default_factory=list)
    """(program, source line, command, RESP) per command, in order."""
    problems: list[str] = field(default_factory=list)

    def problem(self, text: str) -> None:
        if text not in self.problems:
            self.problems.append(text)


@dataclass
class _Command:
    """One command as it arrived: its literal operands and flags (`text`),
    its data operands (`data`), and the data name behind each (`names`)."""

    verb: str
    line: int
    handled: bool
    text: dict[str, str]
    data: dict[str, bytes]
    names: dict[str, str]

    def has(self, option: str) -> bool:
        return option in self.text or option in self.data or option in self.names

    def name(self, *options: str) -> str:
        """A resource name (a map, a program, a file), from the first of
        `options` the command has."""
        for option in options:
            if option in self.data:
                return ascii_upper(_text(self.data[option]).strip())
            if option in self.text:
                return ascii_upper(self.text[option].strip())
        return ""

    def number(self, option: str) -> int | None:
        raw = self.text.get(option, "").strip()
        try:
            return int(float(raw)) if raw else None
        except ValueError:
            return None

    def bytes_of(self, option: str, length_option: str | None = None) -> bytes:
        """A data operand, cut to the length its length option gives."""
        data = self.data.get(option)
        if data is None:
            data = self.text.get(option, "").encode("latin-1", errors="replace")
        length = self.number(length_option) if length_option else None
        return data[:length] if length is not None and length >= 0 else data


class WireTask:
    """One run of one program: the broker handler of its binary. A
    subclass gives `_start` (what the task starts with) and `_execute` (one
    command, returning its response code)."""

    def __init__(self, program: str, journal: CicsJournal) -> None:
        self.program = program.upper()
        self.journal = journal
        self._pending_bytes: dict[str, bytearray] = {}
        self._pending_text: dict[str, str] = {}
        #: What the last command wrote: option -> (bytes, pad to the item).
        self._out: dict[str, tuple[bytes, bool]] = {}
        self._numbers: dict[str, int] = {}

    def _start(self) -> None:
        raise NotImplementedError

    def _execute(self, command: _Command) -> int:
        raise NotImplementedError

    def _finish(self, command: _Command, resp: int) -> None:
        self.journal.commands.append((self.program, command.line, command.verb, resp))

    def _taken(self, name: str) -> None:
        """The program reads operand `name` back (a GET)."""

    # -- the wire ------------------------------------------------------------

    def handle(self, request: BrokerRequest) -> BrokerResponse:
        key = request.key.upper()
        fields = request.fields
        if "LINE" in fields:
            # A command always carries its source line, which is what
            # tells EXEC CICS PUT / GET CONTAINER from the wire's own
            # PUT and GET.
            return self._run(key, request)
        if key == "PUT":
            return self._put(request)
        if key == "GET":
            return self._get(request)
        if key == "GETN":
            number = self._numbers.get(fields.get("N", "").upper())
            if number is None:
                return BrokerResponse(seq=request.seq, status="1")
            return BrokerResponse(
                seq=request.seq, status="0", fields={"V": str(number)}
            )
        if key == TASK_KEY:
            self._start()
            return BrokerResponse(seq=request.seq, status="0")
        return self._run(key, request)

    def _run(self, verb: str, request: BrokerRequest) -> BrokerResponse:
        command = self._command(verb, request.fields)
        self.ended()
        self._out, self._numbers = {}, {}
        resp = self._execute(command)
        self._finish(command, resp)
        return BrokerResponse(seq=request.seq, status=str(resp))

    def ended(self) -> None:
        """Called before each command and once the program has ended."""

    def _put(self, request: BrokerRequest) -> BrokerResponse:
        name = request.fields.get("N", "").upper()
        if "L" in request.fields:
            # The spliced program holds more than the wire carries.
            self.journal.problem(
                f"{self.program}: the {name} operand of a command is longer than "
                f"{MAX_OPERAND:,} bytes, the most a scenario carries; it was cut"
            )
        elif "V" in request.fields:
            self._pending_text[name] = request.fields["V"]
        else:
            try:
                piece = bytes.fromhex(request.fields.get("X", ""))
            except ValueError:
                self.journal.problem(
                    f"{self.program}: invalid hexadecimal data sent for the {name} "
                    f"operand of a command"
                )
                return BrokerResponse(seq=request.seq, status="1")
            held = self._pending_bytes.setdefault(name, bytearray())
            if len(held) + len(piece) > MAX_OPERAND:
                # Never more than the wire's own limit, whatever is sent.
                self.journal.problem(
                    f"{self.program}: more than {MAX_OPERAND:,} bytes were sent "
                    f"for the {name} operand of a command; the rest was dropped"
                )
                return BrokerResponse(seq=request.seq, status="1")
            held.extend(piece)
        return BrokerResponse(seq=request.seq, status="0")

    def _get(self, request: BrokerRequest) -> BrokerResponse:
        fields = request.fields
        self._taken(fields.get("N", "").upper())
        held = self._out.get(fields.get("N", "").upper())
        if held is None:
            return BrokerResponse(seq=request.seq, status="1")
        value, pad = held
        try:
            offset, limit = int(fields.get("O", "0")), int(fields.get("M", "0"))
        except ValueError:
            return BrokerResponse(seq=request.seq, status="1")
        # Never more than an operand, whatever length is asked for.
        offset = max(0, offset)
        limit = max(0, min(limit, MAX_OPERAND))
        value = value[:limit]
        if pad:
            value = value.ljust(limit, b" ")
        piece = value[offset : offset + GET_CHUNK]
        return BrokerResponse(
            seq=request.seq,
            status="0",
            fields={
                "T": str(len(value)),
                "X": piece.hex().upper().ljust(GET_CHUNK * 2, "0"),
            },
        )

    def _command(self, verb: str, fields: Mapping[str, str]) -> _Command:
        text = dict(self._pending_text)
        names: dict[str, str] = {}
        for name, value in fields.items():
            upper = name.upper()
            if upper in _REQUEST_FIELDS:
                continue
            if upper.endswith("@"):
                names[upper[:-1]] = value.upper()
            else:
                text[upper] = value
        data = {name: bytes(value) for name, value in self._pending_bytes.items()}
        self._pending_bytes, self._pending_text = {}, {}
        try:
            line = int(fields.get("LINE", "0"))
        except ValueError:
            line = 0
        return _Command(verb, line, "HANDLED" in fields, text, data, names)
