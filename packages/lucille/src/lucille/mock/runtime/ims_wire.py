"""The session's side of a compiled IMS program's DL/I calls.

A program spliced for `lu mock screens` sends each ``CALL 'CBLTDLI'`` (or
``CEETDLI``) over the wire of `splicer.cics_wire` as a ``DLI`` command: its
arguments as the bytes the program holds (``A1`` the function, ``A2`` the
PCB, ``A3`` the I/O area, ``A4``... the SSAs or the MOD name), and the name of
each. `ImsTask` answers from the `ImsRun` the program was scheduled for, and
sends back the PCB mask and the I/O area as the call leaves them.

The PCB argument is found by its name among the items the program receives
(``ENTRY 'DLITCBL' USING`` or ``PROCEDURE DIVISION USING``): the first is
the I/O PCB, then the PCBs of the program's PSB in order (``TYPE=TP``
alternate PCBs, ``TYPE=DB`` database PCBs), as IMS passes them to a message
processing program.

A call this module does not emulate (``CHKP``, ``INQY``, the AIB interface,
...) is written to the journal and answered with status ``AD``; a scenario
whose journal holds a problem fails.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from lucille.mock.runtime.dli_store import DB_CALLS, DliPcb
from lucille.mock.runtime.ims_session import LTERM, ROLL_ABEND, ImsMessage, ImsRun
from lucille.mock.runtime.wire_task import CicsJournal, WireTask, _Command

#: What the session answers a call after which the program must stop (an
#: abend, ROLL), as `splicer.dli_wire.ENDED`.
ENDED = 99
#: The DL/I call interfaces whose arguments are (function, PCB, ...).
DLI_INTERFACES = frozenset({"CBLTDLI", "CEETDLI"})
#: Calls that abend the program: LE's CEE3ABD and the old ILBOABN0.
ABEND_INTERFACES = frozenset({"CEE3ABD", "ILBOABN0"})
_NOT_EMULATED = frozenset(
    {
        "CHKP",
        "XRST",
        "SYNC",
        "INQY",
        "SETO",
        "SETS",
        "SETU",
        "ROLS",
        "AUTH",
        "CMD",
        "GCMD",
        "ICAL",
        "LOG",
        "GSCD",
        "INIT",
        "STAT",
        "SNAP",
        "APSB",
        "DPSB",
    }
)
_MUTATING_CALLS = frozenset({"ISRT", "REPL", "DLET"})


@dataclass
class AltPcb:
    """An alternate (TP) PCB: where its messages go."""

    destination: str | None
    modifiable: bool
    status: str = "  "

    def mask(self, length: int) -> bytes:
        out = (self.destination or "").encode("latin-1").ljust(8)[:8]
        out += b"\x00\x00" + self.status.encode("latin-1")
        return out[:length].ljust(length, b" ") if length > len(out) else out[:length]


@dataclass
class IoPcb:
    status: str = "  "


@dataclass
class _Argument:
    name: str
    """The wire name (``A1``, ``A2``, ...)."""
    data: bytes
    data_name: str
    number: int | None = None


def _packed(digits: str) -> bytes:
    return bytes.fromhex(digits + "F")


class ImsTask(WireTask):
    """One run of one IMS program: the broker handler of its binary."""

    def __init__(
        self,
        run: ImsRun,
        program: str,
        journal: CicsJournal,
        *,
        using: Sequence[str] = (),
    ) -> None:
        super().__init__(program, journal)
        self.run = run
        self.session = run.session
        #: The journal's problems before this task: one more means a call
        #: was not run as IMS would, and the run must not commit.
        self._problems_before = len(journal.problems)
        #: Non-fatal DL/I runtime diagnostics (e.g. AM/AC/AJ/AK) recorded for
        #: observability without failing a program that handles the status code.
        self._non_fatal_problems = 0
        self.using = [name.upper() for name in using]
        self.pcbs: list[IoPcb | AltPcb | DliPcb] = [IoPcb()]
        self._build_pcbs()

    def _build_pcbs(self) -> None:
        psb = self.session.psbs.get(self.program)
        if psb is None:
            if len(self.using) > 1:
                self.journal.problem(
                    f"{self.program}: no PSB named {self.program} (add its PSBGEN "
                    f"source to a PSB folder): only its I/O PCB is known"
                )
            return
        for pcb in psb.pcbs:
            if not pcb.listed:
                continue
            if pcb.type.upper() == "TP":
                modifiable = str(pcb.keywords.get("MODIFY", "")).upper() == "YES"
                lterm = pcb.lterm or pcb.label
                self.pcbs.append(AltPcb(None if modifiable else lterm, modifiable))
            elif pcb.type.upper() == "DB":
                database = self.session.databases.get(str(pcb.dbdname or "").upper())
                if database is None:
                    self.journal.problem(
                        f"{self.program}: PSB PCB for {pcb.dbdname}, whose DBD is "
                        f"not under a DBD folder"
                    )
                    self.pcbs.append(IoPcb("AD"))
                    continue
                sensitive = [s.name for s in pcb.sensitive_segments]
                if not sensitive:
                    # PSBGEN needs a SENSEG under a DB PCB: none is no access,
                    # never every segment of the DBD.
                    self.journal.problem(
                        f"{self.program}: PSB PCB for {pcb.dbdname} names no SENSEG"
                    )
                    self.pcbs.append(IoPcb("AD"))
                    continue
                # A SENSEG's own PROCOPT= replaces the PCB's for that segment.
                options = {
                    s.name.upper(): s.procopt
                    for s in pcb.sensitive_segments
                    if s.procopt
                }
                self.pcbs.append(
                    DliPcb(
                        database,
                        pcb.procopt or "A",
                        sensitive,
                        pcb.label or "",
                        segment_options=options,
                    )
                )
            else:
                self.pcbs.append(IoPcb("AD"))

    # -- the wire hooks -----------------------------------------------------------

    def ended(self) -> None:
        """Before each call and at the end: once a call was not run as IMS
        would (an emulation gap), nothing the run does is committed."""
        fatal = (
            len(self.journal.problems)
            - self._problems_before
            - self._non_fatal_problems
        )
        if fatal > 0:
            self.run.failed = True

    def _start(self) -> None:
        self._out, self._numbers = {}, {"LINKED": 0}

    def _arguments(self, command: _Command) -> list[_Argument]:
        count = command.number("ARGS") or 0
        out: list[_Argument] = []
        for index in range(1, count + 1):
            name = f"A{index}"
            number = command.number(name) if name in command.text else None
            if name in command.data:
                out.append(
                    _Argument(name, command.data[name], command.names.get(name, ""))
                )
            elif number is not None and name not in command.names:
                out.append(_Argument(name, b"", "", number))
            else:
                text = command.text.get(name, "")
                out.append(
                    _Argument(name, text.encode("latin-1", errors="replace"), "")
                )
        return out

    def _execute(self, command: _Command) -> int:
        interface = command.text.get("IFACE", "").upper()
        args = self._arguments(command)
        if interface in ABEND_INTERFACES:
            code = _decode_abend_code(args)
            self.run.abend(f"U{abs(code):04d}", f"CALL '{interface}'")
            return ENDED
        if args and args[0].number is not None:
            args = args[1:]  # the parmcount form
        if not args:
            self.journal.problem(
                f"{self.program} line {command.line}: CALL with no function"
            )
            return 0
        function = args[0].data.decode("latin-1")[:4].strip().upper()
        if function == "ROLL":
            self.run.abend(ROLL_ABEND, "ROLL")
            return ENDED
        if len(args) < 2:
            self.journal.problem(
                f"{self.program} line {command.line}: DL/I {function} with no PCB"
            )
            return 0
        pcb_arg = args[1]
        index = self._pcb_index(pcb_arg)
        if index is None:
            self.journal.problem(
                f"{self.program} line {command.line}: DL/I {function} through "
                f"{pcb_arg.data_name or pcb_arg.name}, which is none of the PCBs "
                f"the program receives ({', '.join(self.using) or 'it receives none'})"
            )
            return 0
        if index >= len(self.pcbs):
            self.journal.problem(
                f"{self.program} line {command.line}: {pcb_arg.data_name} is PCB "
                f"{index + 1} of the program, but its PSB has {len(self.pcbs)} "
                f"(the I/O PCB counted)"
            )
            return 0
        pcb = self.pcbs[index]
        if function in _NOT_EMULATED:
            self.journal.problem(
                f"{self.program} line {command.line}: DL/I {function} is not emulated"
            )
            self._status(pcb, pcb_arg, "AD")
            return 0
        if isinstance(pcb, DliPcb):
            self._database(function, pcb, args)
        elif isinstance(pcb, AltPcb):
            self._alternate(function, pcb, index, args, command.line)
        else:
            self._io(function, pcb, args, command.line)
        return ENDED if self.run.abend_code else 0

    def _pcb_index(self, argument: _Argument) -> int | None:
        name = argument.data_name.split("(")[0].strip().upper()
        if name in self.using:
            return self.using.index(name)
        return None

    def _status(
        self, pcb: IoPcb | AltPcb | DliPcb, argument: _Argument, status: str
    ) -> None:
        pcb.status = status
        self._out[argument.name] = (self._mask(pcb, len(argument.data)), False)

    def _mask(self, pcb: IoPcb | AltPcb | DliPcb, length: int) -> bytes:
        if isinstance(pcb, DliPcb):
            return pcb.mask(length)
        if isinstance(pcb, AltPcb):
            return pcb.mask(length)
        moment = self.session.clock()
        date = _packed(f"0{moment.year // 100 - 19:01d}{moment:%y%j}")
        time = _packed(f"{moment:%H%M%S}0")
        out = (
            LTERM.encode("latin-1").ljust(8)
            + b"\x00\x00"
            + pcb.status.encode("latin-1")
            + date
            + time
            + self.run.messages_taken.to_bytes(4, "big")
            + (self.session.screen.mid or "").encode("latin-1").ljust(8)[:8]
            + b" " * 16
        )
        return out[:length].ljust(length, b" ")

    def _area(self, argument: _Argument, data: bytes) -> None:
        """Write `data` at the front of the I/O area `argument` names: the
        rest of the item is left as the program holds it, as IMS does."""
        original = argument.data
        out = data[: len(original)] + original[len(data) :]
        self._out[argument.name] = (out, False)

    # -- the I/O PCB ------------------------------------------------------------------

    def _io(self, function: str, pcb: IoPcb, args: list[_Argument], line: int) -> None:
        run = self.run
        pcb_arg = args[1]
        area = args[2] if len(args) > 2 else None
        status = "  "
        if function == "GU":
            # A sync point, whatever the queue holds: positions and holds go.
            self._reset_databases()
            message = run.next_message()
            if message is None:
                status = "QC"
            elif area is not None:
                status = self._first_segment(message, area)
        elif function == "GN":
            status = self._next_segment(area)
        elif function == "ISRT":
            if area is None:
                status = "AD"
            else:
                mod = self._mod(args)
                status = self._insert(
                    0, LTERM, area, mod, conversational=bool(run.transaction.spa)
                )
        elif function == "PURG":
            self._purge(0)
            if area is not None:
                status = self._insert(
                    0, LTERM, area, self._mod(args), conversational=False
                )
        elif function == "ROLB":
            run.backout()
            # The databases are the restored copies now: no old position.
            self._reset_databases()
            if area is not None and run.current is not None:
                status = self._first_segment(run.current, area)
        elif function == "CHNG":
            status = "AD"  # the I/O PCB's destination is the terminal
        else:
            self.journal.problem(
                f"{self.program} line {line}: DL/I {function} on the I/O PCB"
            )
            status = "AD"
        self._status(pcb, pcb_arg, status)

    def _first_segment(self, message: ImsMessage, area: _Argument) -> str:
        run = self.run
        if message.spa is not None:
            run.spa_given = True
            run.segment_index = 0
            self._area(area, message.spa)
            return "  "
        if not message.segments:
            return "QD"
        run.segment_index = 1
        self._area(area, _segment(message.segments[0]))
        return "  "

    def _next_segment(self, area: _Argument | None) -> str:
        run = self.run
        message = run.current
        if message is None:
            return "QD"
        if run.segment_index >= len(message.segments):
            return "QD"
        data = message.segments[run.segment_index]
        run.segment_index += 1
        if area is not None:
            self._area(area, _segment(data))
        return "  "

    def _mod(self, args: list[_Argument]) -> str | None:
        if len(args) > 3 and args[3].data.strip():
            return args[3].data.decode("latin-1").strip().upper()[:8]
        return None

    def _insert(
        self,
        index: int,
        destination: str,
        area: _Argument,
        mod: str | None,
        *,
        conversational: bool,
    ) -> str:
        run = self.run
        length = int.from_bytes(area.data[:2], "big") if len(area.data) >= 2 else 0
        if length < 4 or length > len(area.data):
            return "AD"
        building = run.building.get(index)
        if conversational and building is None and index not in run.spa_sent:
            # The first insert of a conversational message is its SPA.
            spa = area.data[:length]
            if index == 0:
                run.pending_spa = spa
            else:
                run.building[index] = ImsMessage(destination, spa=spa)
            run.spa_sent.add(index)
            return "  "
        if building is None:
            building = ImsMessage(destination, mod=mod)
            run.building[index] = building
        building.segments.append(area.data[4:length])
        return "  "

    def _purge(self, index: int) -> None:
        message = self.run.building.pop(index, None)
        if message is not None:
            self.run.pending.append(message)
        if index:
            # The next message through this alternate PCB starts with its
            # own SPA.
            self.run.spa_sent.discard(index)

    def _reset_databases(self) -> None:
        for pcb in self.pcbs:
            if isinstance(pcb, DliPcb):
                pcb.reset()

    # -- alternate PCBs ---------------------------------------------------------------

    def _alternate(
        self, function: str, pcb: AltPcb, index: int, args: list[_Argument], line: int
    ) -> None:
        pcb_arg = args[1]
        area = args[2] if len(args) > 2 else None
        status = "  "
        if function == "CHNG":
            destination = (
                area.data.decode("latin-1")[:8].strip().upper() if area else ""
            )
            if not pcb.modifiable:
                status = "AD"
            elif destination in self.session.transactions or destination == LTERM:
                self._purge(index)
                pcb.destination = destination
            else:
                status = "A1"
        elif function == "ISRT":
            if pcb.destination is None:
                status = "A3"
            elif area is None:
                status = "AD"
            else:
                target = self.session.transactions.get(pcb.destination)
                status = self._insert(
                    index,
                    pcb.destination,
                    area,
                    self._mod(args),
                    conversational=bool(target is not None and target.spa),
                )
        elif function == "PURG":
            self._purge(index)
            if area is not None and pcb.destination:
                status = self._insert(
                    index, pcb.destination, area, self._mod(args), conversational=False
                )
        else:
            self.journal.problem(
                f"{self.program} line {line}: DL/I {function} on an alternate PCB"
            )
            status = "AD"
        self._status(pcb, pcb_arg, status)

    # -- database PCBs ----------------------------------------------------------------

    def _database(self, function: str, pcb: DliPcb, args: list[_Argument]) -> None:
        pcb_arg = args[1]
        area = args[2] if len(args) > 2 else None
        if function not in DB_CALLS:
            self.journal.problem(
                f"{self.program}: DL/I {function} on database PCB {pcb.database.name}"
            )
            self._status(pcb, pcb_arg, "AD")
            return
        ssas = [arg.data for arg in args[3:]]
        if function in _MUTATING_CALLS:
            self.run.snapshot_before_write(pcb.database.name)
        result = pcb.call(function, area.data if area else b"", ssas)
        if result.problem:
            before = len(self.journal.problems)
            self.journal.problem(f"{self.program}: {result.problem}")
            if not result.emulation_gap and len(self.journal.problems) > before:
                self._non_fatal_problems += 1
        if result.io_area is not None and area is not None:
            self._area(area, result.io_area)
        self._out[pcb_arg.name] = (pcb.mask(len(pcb_arg.data)), False)


def _decode_abend_code(args: Sequence[_Argument]) -> int:
    """Decode an ABEND code from CEE3ABD / ILBOABN0: numeric wire value,
    ASCII DISPLAY digits (e.g. ``b'0100'``), or binary COMP integer."""
    if not args:
        return 0
    first = args[0]
    if first.number is not None:
        return first.number
    raw = first.data
    if not raw:
        return 0
    # Strip spaces only (never NUL bytes: b"\x00\x00\x000" is binary 48).
    stripped = raw.strip(b" ")
    if stripped and all(byte in b"0123456789+-" for byte in stripped):
        try:
            return int(stripped.decode("ascii"))
        except ValueError:
            pass
    big = int.from_bytes(raw[:4], "big", signed=True)
    if abs(big) > 4095 and len(raw) in (2, 4):
        little = int.from_bytes(raw[:4], "little", signed=True)
        if abs(little) <= 4095:
            return little
    return big


def _segment(data: bytes) -> bytes:
    """A message segment as a program reads it: LL, ZZ, then the data."""
    return (len(data) + 4).to_bytes(2, "big") + b"\x00\x00" + data
