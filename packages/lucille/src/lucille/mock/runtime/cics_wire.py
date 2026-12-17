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

from lucille.mock.runtime.cics_session import (
    RESP_FILENOTFOUND,
    RESP_INVREQ,
    RESP_LENGERR,
    RESP_NORMAL,
    RESP_PGMIDERR,
    CicsSession,
)
from lucille.mock.runtime.wire_task import (
    GET_CHUNK,
    MAX_OPERAND,
    CicsJournal,
    WireTask,
    _Command,
    _text,
)

__all__ = ["GET_CHUNK", "MAX_OPERAND", "CicsJournal", "CicsTask", "TaskAbended"]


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
#: The options of HANDLE AID: the attention keys.
_AID_OPTIONS = frozenset(
    {"ANYKEY", "CLEAR", "CLRPARTN", "ENTER", "LIGHTPEN", "OPERID", "TRIGGER"}
    | {f"PA{n}" for n in range(1, 4)}
    | {f"PF{n}" for n in range(1, 25)}
)
_FILE_COMMANDS = frozenset(
    {
        "READ",
        "WRITE",
        "REWRITE",
        "DELETE",
        "STARTBR",
        "RESETBR",
        "READNEXT",
        "READPREV",
        "ENDBR",
        "UNLOCK",
    }
)
#: The flags of a file command the session reads.
_FILE_FLAGS = ("EQUAL", "GTEQ", "GENERIC", "UPDATE")
#: Commands that end the program that issues them (at its own level).
_ENDING = frozenset({"RETURN", "XCTL", "ABEND"})
_QUEUE_COMMANDS = frozenset({"WRITEQ", "READQ", "DELETEQ"})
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


class CicsTask(WireTask):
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
        super().__init__(program, journal)
        self.session = session
        self._layout = layout or (lambda _name: None)
        self._program_known = program_known or (lambda _name: True)
        #: A HANDLE ABEND LABEL / PROGRAM is in effect: an ABEND would go
        #: to it, which is not emulated.
        self._abend_handler = False
        #: What PUSH HANDLE set aside, for POP HANDLE to bring back.
        self._pushed_handlers: list[bool] = []
        #: The task started with a COMMAREA the program has not taken yet.
        self._commarea_waiting = False
        self._commarea_waiting_length = 0
        #: The RETURN / XCTL / ABEND that ended this program, with its line.
        self._ended_by: str | None = None
        #: The keys a HANDLE AID names (PF5, CLEAR, ANYKEY...), for a
        #: program whose HANDLE AID the splicer could not follow.
        self._aid_handlers: set[str] = set()
        #: The last RECEIVE went to a HANDLE AID label.
        self._aid_hit = False

    # -- the wire ------------------------------------------------------------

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

    def _taken(self, name: str) -> None:
        if name == "COMMAREA":
            self._commarea_waiting = False

    def _finish(self, command: _Command, resp: int) -> None:
        super()._finish(command, resp)
        if resp == RESP_LENGERR and not self.session.last_resp2:
            self.session.last_resp2 = 11  # area shorter than the data
        self._numbers["RESP2"] = 0 if resp == RESP_NORMAL else self.session.last_resp2
        if (
            resp != RESP_NORMAL
            and not command.handled
            and not self._is_ignored(command, resp)
        ):
            self.journal.problem(
                f"{self.program} line {command.line}: {command.verb} ended with "
                f"RESP {resp} and the command names no RESP or NOHANDLE; under "
                f"CICS the task would abend there or take a HANDLE CONDITION "
                f"label, which is not emulated"
            )

    def _handlers(self, command: _Command) -> None:
        """Whether an ABEND would go to a handler, through HANDLE ABEND and
        the PUSH HANDLE / POP HANDLE that set it aside and bring it back;
        and the keys a HANDLE AID names."""
        verb = command.verb
        if verb == "HANDLE" and command.has("AID"):
            for key in _AID_OPTIONS:
                if key in command.names or key in command.data:
                    self._aid_handlers.add(key)  # PF5(LABEL)
                elif key in command.text:
                    self._aid_handlers.discard(key)  # a bare PF5 cancels it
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
            "EIBTRMID": (session.termid.encode("latin-1", errors="replace"), True),
            "COMMAREA": (commarea, False),
        }
        if not session.link_depth:
            session.next_task_number()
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
        # RESP2 is each command's own: one answered here without the session
        # (INQUIRE PROGRAM, an unknown one) must not report the last one's
        self.session.last_resp2 = 0
        verb = command.verb
        if self._ended_by is not None or verb in _ENDING:
            return self._end(command)
        if verb in _ACCEPTED:
            self._handlers(command)
            return RESP_NORMAL
        if verb == "LINK":
            return self._link(command)
        if verb == "SEND":
            return self._send(command)
        if verb == "RECEIVE":
            resp = self._receive(command)
            # a HANDLE AID label taken wins over the condition (CICS)
            return RESP_NORMAL if self._aid_hit else resp
        if verb == "SYNCPOINT":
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

    def _end(self, command: _Command) -> int:
        """RETURN, XCTL or ABEND, or any command after one of them."""
        verb = command.verb
        if self._ended_by is not None:
            # Under CICS nothing runs after the command that ended the
            # program; a splice that could not stop it must not let a later
            # command (a second RETURN with a COMMAREA) change the task.
            self.journal.problem(
                f"{self.program} line {command.line}: {verb} ran after "
                f"{self._ended_by}, which ends the program under CICS; it "
                f"was ignored"
            )
            return RESP_NORMAL
        resp = self._control(command)
        # An ABEND a HANDLE ABEND label takes goes on in the program.
        handled = verb == "ABEND" and self._abend_handler
        if resp == RESP_NORMAL and not handled:
            self._ended_by = f"the {verb} at line {command.line}"
        return resp

    def _send(self, command: _Command) -> int:
        if not command.has("MAP"):
            text = _text(command.bytes_of("FROM", "LENGTH"))
            self.session.send_text(text, erase=command.has("ERASE"))
            return RESP_NORMAL
        args = {
            "MAP": command.name("MAP"),
            "MAPSET": command.name("MAPSET") or command.name("MAP"),
        }
        for flag in ("ERASE", "DATAONLY", "MAPONLY", "FRSET"):
            if command.has(flag):
                args[flag] = "1"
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
        resp, out = self.session.execute_command("SEND MAP", args)
        if "UNKNOWN MAP" in out:
            self.journal.problem(
                f"{self.program} line {command.line}: SEND MAP names "
                f"{out['UNKNOWN MAP']}, which no BMS source in MAPS defines; "
                "under CICS the mapset load fails (abend APCT)"
            )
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

    @staticmethod
    def _is_ignored(command: _Command, resp: int) -> bool:
        """Whether an IGNORE CONDITION in force at the command covers
        *resp*: the program goes on after it, as it asked. The splicer
        sends the ignored EIBRESP numbers (`IGNORED=13,20`), worked out
        from the HANDLE / IGNORE CONDITION statements before the command."""
        ignored = command.text.get("IGNORED", "").split(",")
        return str(resp) in ignored

    def _aid_handled(self, command: _Command) -> None:
        """A RECEIVE with no RESP / NOHANDLE after HANDLE AID for the key
        pressed: CICS goes to the key's label, not the next statement. The
        splicer sends the keys in force (`AIDS=PF5,ANYKEY`); the session
        answers AIDGO, the place of the one that applies (the key's own
        entry before ANYKEY, which covers every key but ENTER). A key sent
        as ``-PF10`` was cancelled while ANYKEY has a label: the program
        goes on after the RECEIVE, conditions raised as usual."""
        self._aid_hit = False
        if command.handled:
            return
        key = self.session.eibaid.upper().removeprefix("DFH")
        if "AIDS" in command.text:
            listed = command.text["AIDS"].split(",")
            if f"-{key}" in listed:
                return
            for name in (key, "ANYKEY" if key != "ENTER" else ""):
                if name and name in listed:
                    self._numbers["AIDGO"] = listed.index(name) + 1
                    self._aid_hit = True
                    return
            return
        names = {key}
        if key != "ENTER":
            names.add("ANYKEY")
        hit = sorted(names & self._aid_handlers)
        if hit:
            self.journal.problem(
                f"{self.program} line {command.line}: RECEIVE with {key} "
                f"pressed: HANDLE AID {hit[0]} sends CICS to its label here, "
                "which is not emulated (the program went on with the next "
                "statement); test the key with EIBAID, or code RESP"
            )

    def _receive(self, command: _Command) -> int:
        self._aid_handled(command)
        if not command.has("MAP"):
            return self._not_emulated(command, "RECEIVE with no MAP")
        resp, out = self.session.execute_command(
            "RECEIVE MAP",
            {
                "MAP": command.name("MAP"),
                "MAPSET": command.name("MAPSET") or command.name("MAP"),
            },
        )
        for warning in self.session.scenario_warnings:
            self.journal.problem(f"{self.program} line {command.line}: {warning}")
        self.session.scenario_warnings.clear()
        if "UNKNOWN MAP" in out:
            self.journal.problem(
                f"{self.program} line {command.line}: RECEIVE MAP names "
                f"{out['UNKNOWN MAP']}, which no BMS source in MAPS defines; "
                "under CICS the mapset load fails (abend APCT)"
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
        elif verb == "XCTL" and not self._program_known(command.name("PROGRAM")):
            # As LINK: a program CICS cannot find is PGMIDERR, which the
            # program gets back (with RESP) instead of the task abending
            return RESP_PGMIDERR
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
            # LENGTH(n) shorter than the area: the bytes past n are the
            # caller's own, which CICS never touches
            whole = command.bytes_of("COMMAREA")
            self._out["COMMAREA"] = (back + whole[len(back) :], False)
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
        room = command.number("INTOLEN")
        if room is not None:
            room = max(0, room)
            args["INTOLEN"] = str(room)
        resp, out = self.session.execute_command(f"{command.verb} CONTAINER", args)
        if resp in (RESP_NORMAL, RESP_LENGERR) and "INTO" in out:
            data = out["INTO"]
            self._write("INTO", data[:room] if room is not None else data, pad=False)
            self._numbers["FLENGTH"] = len(data)
        return resp

    def _file(self, command: _Command) -> int:
        session = self.session
        name = command.name("FILE", "DATASET")
        args = {
            "FILE": name,
            "RIDFLD": command.bytes_of("RIDFLD", "KEYLENGTH").decode("latin-1"),
            "FROM": command.bytes_of("FROM", "LENGTH").decode("latin-1"),
        }
        for flag in _FILE_FLAGS:
            if command.has(flag):
                args[flag] = "1"
        keylength = command.number("KEYLENGTH")
        if keylength is not None:
            args["KEYLENGTH"] = str(keylength)
        reqid = command.number("REQID")
        if reqid is not None:
            args["REQID"] = str(reqid)
        resp, out = session.execute_command(command.verb, args)
        if session.vsam_store is None or "ERROR" in out or resp == RESP_FILENOTFOUND:
            self.journal.problem(
                f"{self.program} line {command.line}: {command.verb} of file "
                f"{name or '?'}: the scenario gives no FILE {name or '?'}, so "
                f"the program was told the file is not there"
            )
        record = out.get("INTO")
        if record is not None:
            room = command.number("LENGTH") if command.has("INTO") else None
            # A record longer than LENGTH says the area is: CICS fills the
            # area, sets LENGTH to the record's length and answers LENGERR
            # (a browse still moves RIDFLD to the record read).
            # Every record returned is cut to LENGTH, DUPKEY's too; only a
            # NORMAL answer turns into LENGERR.
            cut = room is not None and 0 <= room < len(record)
            self._write("INTO", record[:room] if cut else record, pad=False)
            self._numbers["LENGTH"] = len(record)
            if command.verb in ("READNEXT", "READPREV") and session.vsam_store:
                key = session.record_key(name, record.encode("latin-1"))
                if key is not None:
                    self._out["RIDFLD"] = (key, False)
            if cut and resp == RESP_NORMAL:
                return RESP_LENGERR
        if "NUMREC" in out and command.has("NUMREC"):
            self._numbers["NUMREC"] = int(out["NUMREC"])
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
        for option in ("ITEM", "NUMITEMS"):
            if option in out:
                self._numbers[option] = int(out[option])
        if "INTO" in out:
            data: str = out["INTO"]
            # An item longer than LENGTH says the area is: CICS fills the
            # area, sets LENGTH to the item's length and answers LENGERR.
            room = command.number("LENGTH") if command.has("LENGTH") else None
            cut = room is not None and 0 <= room < len(data)
            self._write("INTO", data[:room] if cut else data, pad=False)
            self._numbers["LENGTH"] = len(data)
            if cut:
                return RESP_LENGERR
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
