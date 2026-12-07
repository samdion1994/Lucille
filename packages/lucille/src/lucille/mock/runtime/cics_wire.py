"""The session's side of a compiled program's EXEC CICS commands.

A program spliced by `splicer.cics_wire` runs as one task: it asks what the
task starts with, then sends each command it reaches. `CicsTask` answers
from a `CicsSession`, which keeps the terminal, the COMMAREA, the queues
and the files across the tasks of a scenario.

The wire carries a command's data operands as the bytes the program holds,
so a COMMAREA or a record arrives exactly as it is in storage. A map is the
one operand read by field: `layout` gives each field's place in the map
area the program declares (BMS's symbolic map), so SEND MAP shows the
fields and RECEIVE MAP fills them, with the lengths, as BMS does.

Whatever cannot be answered as CICS would is written to the task's
`CicsJournal`, never passed over: a command this module does not emulate, a
map area with no layout, a failed command the program does not handle
(under CICS the task would abend). `lu mock screens` fails a scenario whose
journal holds a problem.
"""

from __future__ import annotations

import struct
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field

from lucille.mock.runtime.broker import BrokerRequest, BrokerResponse
from lucille.mock.runtime.cics_recovery import ascii_upper
from lucille.mock.runtime.cics_session import (
    RESP_FILENOTFOUND,
    RESP_INVREQ,
    RESP_NORMAL,
    RESP_PGMIDERR,
    CicsSession,
)

#: Bytes of an operand per GET response, as `splicer.cics_wire.GET_CHUNK`.
GET_CHUNK = 1000
#: The largest operand the spliced program sends, as
#: `splicer.cics_wire.MAX_OPERAND`.
MAX_OPERAND = 32767

#: The byte EIBAID holds for each attention key (DFHAID's values).
AID_BYTES: dict[str, str] = {
    "DFHNULL": " ",
    "DFHENTER": "'",
    "DFHCLEAR": "_",
    "DFHPA1": "%",
    "DFHPA2": ">",
    "DFHPA3": ",",
    "DFHPF1": "1",
    "DFHPF2": "2",
    "DFHPF3": "3",
    "DFHPF4": "4",
    "DFHPF5": "5",
    "DFHPF6": "6",
    "DFHPF7": "7",
    "DFHPF8": "8",
    "DFHPF9": "9",
    "DFHPF10": ":",
    "DFHPF11": "#",
    "DFHPF12": "@",
    "DFHPF13": "A",
    "DFHPF14": "B",
    "DFHPF15": "C",
    "DFHPF16": "D",
    "DFHPF17": "E",
    "DFHPF18": "F",
    "DFHPF19": "G",
    "DFHPF20": "H",
    "DFHPF21": "I",
    "DFHPF22": "J",
    "DFHPF23": ".",
    "DFHPF24": "<",
}

#: Commands that set up how a later failure is handled. They are accepted
#: and change nothing: a failure the program then leaves to them is a
#: journal problem (see `CicsTask._finish`).
_ACCEPTED = frozenset({"HANDLE", "IGNORE", "PUSH", "POP"})
_FILE_COMMANDS = frozenset(
    {"READ", "WRITE", "REWRITE", "DELETE", "STARTBR", "READNEXT", "READPREV", "ENDBR"}
)
_QUEUE_COMMANDS = frozenset({"WRITEQ", "READQ", "DELETEQ"})
_REQUEST_FIELDS = frozenset({"LINE", "HANDLED", "__CASE"})
#: What FORMATTIME reads; every other operand it writes.
_FORMATTIME_READ = frozenset({"ABSTIME", "DATESEP", "TIMESEP"})

#: One field of a map area: (name, offset, length).
MapField = tuple[str, int, int]
#: The fields of the group a program declares under a data name, or None.
LayoutLookup = Callable[[str], Sequence[MapField] | None]


class TaskAbended(Exception):
    """A program this task LINKed to abended: under CICS the whole task
    ends there, so the caller's binary is stopped (the runner catches it
    and the session's pending ABEND stands)."""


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


class CicsTask:
    """One run of one program against `session`: the broker handler of its
    binary."""

    def __init__(
        self,
        session: CicsSession,
        program: str,
        journal: CicsJournal,
        *,
        layout: LayoutLookup | None = None,
        program_known: Callable[[str], bool] | None = None,
    ) -> None:
        self.session = session
        self.program = program.upper()
        self.journal = journal
        self._layout = layout or (lambda _name: None)
        self._program_known = program_known or (lambda _name: True)
        self._pending_bytes: dict[str, bytearray] = {}
        self._pending_text: dict[str, str] = {}
        #: What the last command wrote: option -> (bytes, pad to the item).
        self._out: dict[str, tuple[bytes, bool]] = {}
        self._numbers: dict[str, int] = {}
        #: A HANDLE ABEND LABEL / PROGRAM is in effect: an ABEND would go
        #: to it, which is not emulated.
        self._abend_handler = False
        #: What PUSH HANDLE set aside, for POP HANDLE to bring back.
        self._pushed_handlers: list[bool] = []
        #: The task started with a COMMAREA the program has not taken yet.
        self._commarea_waiting = False
        self._commarea_waiting_length = 0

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
        if key == "TASK":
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
        """Report a COMMAREA the program never took. Called before each
        command, and by the runner once the program has ended (a program
        that issues no command at all would otherwise pass unnoticed)."""
        if self._commarea_waiting:
            self._commarea_waiting = False
            self.journal.problem(
                f"{self.program} was started with a COMMAREA of "
                f"{self._commarea_waiting_length} bytes but declares no "
                f"DFHCOMMAREA to receive it: it ran as if it had none"
            )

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
                piece = b""
            held = self._pending_bytes.setdefault(name, bytearray())
            if len(held) + len(piece) > MAX_OPERAND:
                # Never more than the wire's own limit, whatever is sent.
                self.journal.problem(
                    f"{self.program}: more than {MAX_OPERAND:,} bytes were sent "
                    f"for the {name} operand of a command; the rest was dropped"
                )
            else:
                held.extend(piece)
        return BrokerResponse(seq=request.seq, status="0")

    def _get(self, request: BrokerRequest) -> BrokerResponse:
        fields = request.fields
        if fields.get("N", "").upper() == "COMMAREA":
            self._commarea_waiting = False
        held = self._out.get(fields.get("N", "").upper())
        if held is None:
            return BrokerResponse(seq=request.seq, status="1")
        value, pad = held
        try:
            offset, limit = int(fields.get("O", "0")), int(fields.get("M", "0"))
        except ValueError:
            return BrokerResponse(seq=request.seq, status="1")
        # Never more than an operand, whatever length is asked for.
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

    def _finish(self, command: _Command, resp: int) -> None:
        self.journal.commands.append((self.program, command.line, command.verb, resp))
        if resp != RESP_NORMAL and not command.handled:
            self.journal.problem(
                f"{self.program} line {command.line}: {command.verb} ended with "
                f"RESP {resp} and the command names no RESP or NOHANDLE; under "
                f"CICS the task would abend there or take a HANDLE CONDITION "
                f"label, which is not emulated"
            )

    def _handlers(self, command: _Command) -> None:
        """Whether an ABEND would go to a handler, through HANDLE ABEND and
        the PUSH HANDLE / POP HANDLE that set it aside and bring it back."""
        verb = command.verb
        if verb == "HANDLE" and command.has("ABEND"):
            self._abend_handler = command.has("LABEL") or command.has("PROGRAM")
        elif verb == "PUSH":
            self._pushed_handlers.append(self._abend_handler)
            self._abend_handler = False
        elif verb == "POP" and self._pushed_handlers:
            self._abend_handler = self._pushed_handlers.pop()

    def _not_emulated(self, command: _Command, what: str) -> int:
        self.journal.problem(
            f"{self.program} line {command.line}: {what} is not emulated"
        )
        return RESP_INVREQ

    # -- task start ----------------------------------------------------------

    def _start(self) -> None:
        session = self.session
        moment = session.clock()
        commarea = session.commarea.encode("latin-1", errors="replace")
        aid = AID_BYTES.get(session.eibaid, session.eibaid[:1] or " ")
        self._out = {
            "EIBAID": (aid.encode("latin-1"), False),
            "EIBTRNID": (session.eibtrnid.encode("latin-1"), True),
            "EIBTRMID": (b"T001", True),
            "COMMAREA": (commarea, False),
        }
        if not session.link_depth:
            session.task_number = len(self.journal.commands) + 1
        self._numbers = {
            "EIBCALEN": len(commarea),
            "EIBDATE": (moment.year - 1900) * 1000 + moment.timetuple().tm_yday,
            "EIBTIME": moment.hour * 10000 + moment.minute * 100 + moment.second,
            # A LINKed program runs in its caller's task.
            "EIBTASKN": session.task_number,
            # A linked program sends the COMMAREA it holds when it RETURNs:
            # its caller's storage under CICS.
            "LINKED": 1 if session.link_depth else 0,
        }
        self._commarea_waiting = bool(commarea)
        self._commarea_waiting_length = len(commarea)

    # -- commands ------------------------------------------------------------

    def _execute(self, command: _Command) -> int:
        verb = command.verb
        if verb in _ACCEPTED:
            self._handlers(command)
            return RESP_NORMAL
        if verb == "LINK":
            return self._link(command)
        if verb == "SEND":
            return self._send(command)
        if verb == "RECEIVE":
            return self._receive(command)
        if verb in ("RETURN", "XCTL", "ABEND", "SYNCPOINT"):
            return self._control(command)
        if verb in ("ASSIGN", "ASKTIME", "FORMATTIME"):
            return self._system(command)
        if command.has("CONTAINER") and verb in ("PUT", "GET", "DELETE"):
            return self._container(command)
        if verb in _FILE_COMMANDS:
            return self._file(command)
        if verb in _QUEUE_COMMANDS:
            return self._queue(command)
        if verb == "INQUIRE" and command.has("PROGRAM"):
            known = self._program_known(command.name("PROGRAM"))
            return RESP_NORMAL if known else RESP_PGMIDERR
        return self._not_emulated(command, f"EXEC CICS {verb}")

    def _send(self, command: _Command) -> int:
        if not command.has("MAP"):
            text = _text(command.bytes_of("FROM", "LENGTH"))
            self.session.send_text(text, erase=command.has("ERASE"))
            return RESP_NORMAL
        args = {
            "MAP": command.name("MAP"),
            "MAPSET": command.name("MAPSET") or command.name("MAP"),
        }
        if command.has("ERASE"):
            args["ERASE"] = "1"
        if "FROM" in command.data:
            fields = self._layout(command.names.get("FROM", ""))
            if fields is None:
                return self._not_emulated(
                    command,
                    f"SEND MAP FROM({command.names.get('FROM', '?')}), whose "
                    f"fields the program does not declare as a group,",
                )
            area = command.bytes_of("FROM", "LENGTH")
            for name, offset, length in fields:
                value = area[offset : offset + length]
                # BMS sends no field that holds only LOW-VALUES: the
                # screen keeps what it shows there.
                if name.endswith("O") and value.strip(b"\x00"):
                    args[name] = _text(value).rstrip()
            args.update(self._attributes(command.names.get("FROM", ""), area))
        resp, _ = self.session.execute_command("SEND MAP", args)
        return resp

    def _attributes(self, area_name: str, area: bytes) -> dict[str, str]:
        """The attribute bytes the program set in the map area it sends
        (`<field>A` of the input structure the output one redefines), by
        field: they replace the map's own attributes, the modified tag too."""
        name = area_name.upper()
        fields = self._layout(f"{name[:-1]}I") if name.endswith("O") else None
        names = {item for item, _, _ in fields or ()}
        found: dict[str, str] = {}
        for item, offset, length in fields or ():
            byte = area[offset : offset + 1]
            if (
                length == 1
                and item.endswith("A")
                and f"{item[:-1]}I" in names
                and byte not in (b"", b"\x00")
            ):
                found[item] = byte.decode("latin-1")
        return found

    def _receive(self, command: _Command) -> int:
        if not command.has("MAP"):
            return self._not_emulated(command, "RECEIVE with no MAP")
        resp, out = self.session.execute_command(
            "RECEIVE MAP",
            {
                "MAP": command.name("MAP"),
                "MAPSET": command.name("MAPSET") or command.name("MAP"),
            },
        )
        if resp != RESP_NORMAL:
            return resp
        target = command.names.get("INTO", "")
        fields = self._layout(target) if target else None
        if fields is None:
            return self._not_emulated(
                command,
                f"RECEIVE MAP INTO({target or '?'}), a map area the program "
                f"does not declare as a group,",
            )
        self._out["INTO"] = (_map_area(fields, out), False)
        return resp

    def _control(self, command: _Command) -> int:
        verb = command.verb
        args: dict[str, str] = {}
        if verb == "SYNCPOINT":
            # The session backs out or commits what the CSD makes
            # recoverable (`cics_recovery`).
            if command.has("ROLLBACK"):
                args["ROLLBACK"] = "1"
        elif verb == "ABEND":
            if command.has("ABCODE"):
                args["ABCODE"] = command.name("ABCODE")
            if self._abend_handler:
                self.journal.problem(
                    f"{self.program} line {command.line}: ABEND with a HANDLE "
                    f"ABEND in effect: under CICS control goes to the handler, "
                    f"which is not emulated"
                )
        elif verb == "RETURN" and self.session.link_depth:
            return self._linked_return(command)
        else:
            # With no COMMAREA the next program starts with none: the
            # session must not hand on the one this task was given.
            area = command.bytes_of("COMMAREA", "LENGTH")
            args["COMMAREA"] = area.decode("latin-1") if command.has("COMMAREA") else ""
            for option in ("PROGRAM", "TRANSID", "CHANNEL"):
                if command.has(option):
                    args[option] = command.name(option)
        resp, _ = self.session.execute_command(verb, args)
        return resp

    def _linked_return(self, command: _Command) -> int:
        """RETURN from a LINKed program: back to its caller, with the
        COMMAREA it holds (`LINKAREA`, which the spliced program sends).
        TRANSID and COMMAREA belong to the task's first level: CICS answers
        INVREQ."""
        if command.has("TRANSID") or command.has("COMMAREA"):
            return RESP_INVREQ
        held = command.data.get("LINKAREA")
        # "" (not None): the program RETURNed, holding no COMMAREA to send.
        self.session.link_return = "" if held is None else held.decode("latin-1")
        resp, _ = self.session.execute_command("RETURN", {})
        return resp

    def _link(self, command: _Command) -> int:
        """LINK: run the program as a level of this task, then go on with
        the COMMAREA as it left it. Its abend ends the whole task."""
        session = self.session
        if not session.can_link:
            # No runner to start the program: only a scenario has one.
            return self._not_emulated(command, "EXEC CICS LINK")
        name = command.name("PROGRAM")
        if not name or not self._program_known(name):
            return RESP_PGMIDERR
        passed = (
            command.bytes_of("COMMAREA", "LENGTH") if command.has("COMMAREA") else b""
        )
        args = {"PROGRAM": name, "COMMAREA": passed.decode("latin-1")}
        if command.has("CHANNEL"):
            args["CHANNEL"] = command.name("CHANNEL")
        # The caller goes on with its own COMMAREA and current channel; what
        # the linked program put in the passed channel's containers stays.
        saved, channel = session.commarea, session.current_channel
        # This level's own RETURN slot: a program it LINKs to fills the slot
        # for this call only, never for the level that LINKed here.
        outer_return = session.link_return
        try:
            resp, _ = session.execute_command("LINK", args)
        finally:
            session.commarea, session.current_channel = saved, channel
            returned, session.link_return = session.link_return, outer_return
        pending = session.pending_transition
        if pending is not None and pending.kind == "ABEND":
            if self._abend_handler:
                self.journal.problem(
                    f"{self.program} line {command.line}: {name}, which it "
                    f"LINKed to, abended with a HANDLE ABEND in effect: under "
                    f"CICS control goes to the handler, which is not emulated"
                )
            raise TaskAbended(name)
        if resp == RESP_NORMAL and passed:
            if session.link_hops > 1:
                self.journal.problem(
                    f"{self.program} line {command.line}: {name}, which it "
                    f"LINKed to with a COMMAREA, XCTLed on: what the caller's "
                    f"COMMAREA holds then depends on the storage each XCTL "
                    f"passes, which is not emulated (it was given back as "
                    f"sent)"
                )
                back = passed
            elif returned is None:
                self.journal.problem(
                    f"{self.program} line {command.line}: {name}, which it "
                    f"LINKed to with a COMMAREA, ended without EXEC CICS "
                    f"RETURN (GOBACK or the end of the program): the COMMAREA "
                    f"it then holds does not reach the caller, which is not "
                    f"emulated (it was given back as sent)"
                )
                back = passed
            else:
                held = returned.encode("latin-1")[: len(passed)]
                back = held + passed[len(held) :]
            self._out["COMMAREA"] = (back, False)
        return resp

    def _system(self, command: _Command) -> int:
        args: dict[str, str] = {}
        if command.verb == "FORMATTIME":
            if command.has("ABSTIME"):
                args["ABSTIME"] = str(command.number("ABSTIME") or 0)
            for option, default in (("DATESEP", "/"), ("TIMESEP", ":")):
                if option in command.data:
                    # A separator the program holds in a data item.
                    args[option] = _text(command.data[option])[:1] or default
                elif command.has(option):
                    given = command.text.get(option, "1")
                    args[option] = default if given == "1" else given
        resp, out = self.session.execute_command(command.verb, args)
        if resp != RESP_NORMAL:
            return resp
        for option in command.names:
            if option not in out:
                if command.verb == "FORMATTIME" and option in _FORMATTIME_READ:
                    continue
                return self._not_emulated(command, f"EXEC CICS {command.verb} {option}")
            self._write(option, out[option], pad=True)
        return resp

    def _write(self, option: str, value: str, *, pad: bool) -> None:
        self._out[option] = (value.encode("latin-1", errors="replace"), pad)
        digits = value.strip()
        if digits.lstrip("+-").isdigit():
            self._numbers[option] = int(digits)

    def _container(self, command: _Command) -> int:
        args = {"CONTAINER": command.name("CONTAINER")}
        if command.has("CHANNEL"):
            args["CHANNEL"] = command.name("CHANNEL")
        if command.verb == "PUT":
            args["FROM"] = command.bytes_of("FROM", "FLENGTH").decode("latin-1")
        resp, out = self.session.execute_command(f"{command.verb} CONTAINER", args)
        if resp == RESP_NORMAL and "INTO" in out:
            self._write("INTO", out["INTO"], pad=False)
            self._numbers["FLENGTH"] = len(out["INTO"])
        return resp

    def _file(self, command: _Command) -> int:
        session = self.session
        name = command.name("FILE", "DATASET")
        args = {
            "FILE": name,
            "RIDFLD": command.bytes_of("RIDFLD", "KEYLENGTH").decode("latin-1"),
            "FROM": command.bytes_of("FROM", "LENGTH").decode("latin-1"),
        }
        if command.has("EQUAL"):
            args["EQUAL"] = "1"
        resp, out = session.execute_command(command.verb, args)
        if session.vsam_store is None or "ERROR" in out or resp == RESP_FILENOTFOUND:
            self.journal.problem(
                f"{self.program} line {command.line}: {command.verb} of file "
                f"{name or '?'}: the scenario gives no FILE {name or '?'}, so "
                f"the program was told the file is not there"
            )
        record = out.get("INTO")
        if record is not None:
            self._write("INTO", record, pad=False)
            self._numbers["LENGTH"] = len(record)
            if command.verb in ("READNEXT", "READPREV") and session.vsam_store:
                key = session.record_key(name, record.encode("latin-1"))
                if key is not None:
                    self._out["RIDFLD"] = (key, False)
        return resp

    def _queue(self, command: _Command) -> int:
        kind = "TD" if command.has("TD") else "TS"
        args = {"QUEUE": command.name("QUEUE", "QNAME")}
        if command.verb == "WRITEQ":
            args["FROM"] = command.bytes_of("FROM", "LENGTH").decode("latin-1")
            if command.has("REWRITE"):
                args["REWRITE"] = "1"
        item = command.number("ITEM")
        if item is not None and (command.verb == "READQ" or command.has("REWRITE")):
            args["ITEM"] = str(item)
        resp, out = self.session.execute_command(f"{command.verb} {kind}", args)
        if resp != RESP_NORMAL:
            return resp
        if "INTO" in out:
            self._write("INTO", out["INTO"], pad=False)
            self._numbers["LENGTH"] = len(out["INTO"])
        for option in ("ITEM", "NUMITEMS"):
            if option in out:
                self._numbers[option] = int(out[option])
        return resp


def _map_area(fields: Sequence[MapField], received: Mapping[str, str]) -> bytes:
    """The map area a RECEIVE MAP fills: LOW-VALUES, then each field the
    terminal sent as BMS lays it out -- its length in the L field (a
    binary halfword) and its text, blank padded, in the I field. A field
    the user left empty stays LOW-VALUES with length 0."""
    size = max((offset + length for _, offset, length in fields), default=0)
    area = bytearray(size)
    places = {name: (offset, length) for name, offset, length in fields}
    for name, (offset, length) in places.items():
        if not name.endswith("I"):
            continue
        value = received.get(name, "")
        if not value:
            continue
        data = value.encode("latin-1", errors="replace")[:length]
        area[offset : offset + length] = data.ljust(length, b" ")
        length_place = places.get(f"{name[:-1]}L")
        if length_place is not None and length_place[1] == 2:
            area[length_place[0] : length_place[0] + 2] = struct.pack(">h", len(data))
    return bytes(area)
