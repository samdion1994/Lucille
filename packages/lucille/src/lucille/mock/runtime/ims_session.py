"""One user's IMS terminal session, for `lu mock screens`.

An IMS transaction is driven by messages, not by a screen a program sends.
What the user types on an MFS screen goes through the screen's input message
definition (the MID) and becomes an input message, queued for the
transaction its first field names. IMS schedules the transaction's program,
which reads the message with ``GU`` / ``GN`` on its I/O PCB and answers
with ``ISRT``; the answer goes back through the output message definition it
names (the MOD) onto the screen. A program can also queue a message for
another transaction through an alternate PCB (``CHNG`` + ``ISRT``), and a
conversational transaction carries its scratch pad area (SPA) from one
input to the next.

`ImsSession` keeps what lasts between programs: the screen, the message
queue, the conversation, the databases. `runtime.ims_wire.ImsTask` answers
one program's DL/I calls against it, and `run_turn` runs everything one key
press sets off: the program the input message goes to, then whatever that
program queued, until the queue is empty.

A sync point (the next ``GU`` to the I/O PCB, or the program's normal end)
commits: database changes stay, output messages go out. An abend, or
``ROLB``, backs them out to the last sync point, as IMS does.
"""

from __future__ import annotations

import datetime
from collections import deque
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from lucille.mock.runtime.dli_store import DliDatabase
from lucille.mock.runtime.executor import fixed_now

#: The terminal's logical terminal name (what an I/O PCB's first field holds).
LTERM = "LTERM01"
#: What an input field's value is when the user leaves it alone and its
#: message field gives no literal: MFS's FILL default.
_SPACE = " "
#: The most programs one key press may set off: a message switch loop
#: would otherwise never end.
MAX_SCHEDULES = 50
#: The abend IMS gives a task whose program cannot be loaded.
NOT_LOADED_ABEND = "S806"
#: The abend of a program that ends with a run-time error (LE's U4038).
RUNTIME_ABEND = "U4038"
#: ROLL: IMS abends the program with U0778.
ROLL_ABEND = "U0778"

#: Attention keys and the PF key number each one is.
_PF_NUMBER = {f"PF{n}": n for n in range(1, 25)}


@dataclass
class ImsTransaction:
    code: str
    program: str
    #: SPA size for a conversational transaction (0: not conversational).
    spa: int = 0
    line: int = 0


@dataclass
class ImsMessage:
    """A message on the queue or on its way out."""

    destination: str
    segments: list[bytes] = field(default_factory=list)
    #: A conversational message: the SPA it carries (before `segments`).
    spa: bytes | None = None
    #: The MOD an output message is formatted with.
    mod: str | None = None
    #: Typed at the terminal (not queued by a program).
    from_terminal: bool = False


@dataclass
class ImsScreen:
    """What the terminal shows."""

    rows: int = 24
    columns: int = 80
    #: The MOD that painted it, and its format (None: unformatted).
    mod: str | None = None
    format: str | None = None
    #: The MID the next input is read with.
    mid: str | None = None
    #: Device field -> what it shows.
    fields: dict[str, str] = field(default_factory=dict)
    #: Device fields whose modified tag is on (ATTR=MOD, or set by the MOD).
    modified: set[str] = field(default_factory=set)
    #: Device fields the MOD made dark.
    dark: set[str] = field(default_factory=set)
    #: Lines of an unformatted screen.
    lines: list[str] = field(default_factory=list)
    grid: list[str] = field(default_factory=list)

    def text(self) -> str:
        return "\n".join(self.grid)

    @property
    def map_name(self) -> str:
        """The MOD on screen (the name `EXPECT FORMAT` checks)."""
        return self.mod or ""


@dataclass
class ImsUserTurn:
    aid: str = "ENTER"
    inputs: dict[str, str] = field(default_factory=dict)
    #: What the user typed on an unformatted screen (`TYPE "..."`).
    text: str | None = None


@dataclass
class ImsTurnTranscript:
    """What one key press set off."""

    transid: str = ""
    programs: list[str] = field(default_factory=list)
    screens: list[ImsScreen] = field(default_factory=list)
    abend_code: str | None = None
    #: The conversation's transaction once the turn ended (None: none).
    conversation: str | None = None
    problems: list[str] = field(default_factory=list)


#: Runs one program for one scheduled transaction (`engine.ims_chain`).
Executor = Callable[[str, "ImsRun"], None]


@dataclass
class ImsRun:
    """One scheduling of a program: what it may read, what it wrote since
    the last sync point, and how it ended."""

    transaction: ImsTransaction
    session: ImsSession
    #: The message being processed (None before the first GU, or after QC).
    current: ImsMessage | None = None
    segment_index: int = 0
    spa_given: bool = False
    #: Output since the last sync point.
    pending: list[ImsMessage] = field(default_factory=list)
    pending_spa: bytes | None = None
    #: The output message being built for each PCB (by PCB position).
    building: dict[int, ImsMessage] = field(default_factory=dict)
    #: The PCBs (by position) a conversational SPA went out through.
    spa_sent: set[int] = field(default_factory=set)
    snapshots: dict[str, Any] = field(default_factory=dict)
    abend_code: str | None = None
    abend_detail: str = ""
    messages_taken: int = 0
    #: A call was not run as IMS would (`ImsTask.ended`): nothing commits.
    failed: bool = False
    #: Whether a message it took came from the terminal.
    from_terminal: bool = False

    def snapshot_before_write(self, database_name: str) -> None:
        """Capture a copy-on-write snapshot of `database_name` before its
        first mutating call in the current unit of work."""
        if (
            database_name not in self.snapshots
            and database_name in self.session.databases
        ):
            self.snapshots[database_name] = self.session.databases[
                database_name
            ].snapshot()

    # -- the queue --------------------------------------------------------------

    def next_message(self) -> ImsMessage | None:
        """Sync point, then the next message for this transaction."""
        self.sync_point()
        message = self.session.take(self.transaction.code)
        self.current = message
        self.segment_index = 0
        self.spa_given = False
        if message is not None:
            self.messages_taken += 1
            self.from_terminal = self.from_terminal or message.from_terminal
        return message

    def sync_point(self) -> None:
        if self.failed:
            self.backout()
            return
        self.session.commit(self)
        self.pending = []
        self.pending_spa = None
        self.building = {}
        self.spa_sent = set()
        self.snapshots = {}

    def backout(self) -> None:
        self.session.restore(self.snapshots)
        self.pending = []
        self.pending_spa = None
        self.building = {}
        self.spa_sent = set()
        self.snapshots = {}

    def abend(self, code: str, detail: str = "") -> None:
        if self.abend_code is None:
            self.abend_code = code
            self.abend_detail = detail


class ImsSession:
    """The terminal, its conversation, the message queue and the databases."""

    def __init__(self) -> None:
        self.transactions: dict[str, ImsTransaction] = {}
        self.formats: dict[str, Any] = {}
        self.messages: dict[str, Any] = {}
        self.psbs: dict[str, Any] = {}
        self.dbds: dict[str, Any] = {}
        self.databases: dict[str, DliDatabase] = {}
        self.screen = ImsScreen()
        self.queue: deque[ImsMessage] = deque()
        #: Conversation: its transaction and SPA (None: no conversation).
        self.conversation: tuple[str, bytes] | None = None
        #: Output messages for the terminal not yet shown (PA1 shows next).
        self.terminal_queue: deque[ImsMessage] = deque()
        self.clock: Callable[[], datetime.datetime] = fixed_now
        self._shown_this_turn: list[ImsScreen] = []
        self.problems: list[str] = []

    # -- setup --------------------------------------------------------------------

    def load_mfs(self, path: Path) -> list[str]:
        from lucille.defs.api import parse_mfs_messages

        report = parse_mfs_messages(path.read_text(encoding="latin-1"))
        for item in report.formats:
            self.formats[item.name] = item
        for message in report.messages:
            self.messages[message.name] = message
        return [
            f"{path.name} line {w['line']}: {w['message']}" for w in report.warnings
        ]

    def load_psb(self, path: Path) -> None:
        from lucille.core.lines import blank_jcl_records
        from lucille.defs.api import parse_psb

        report = parse_psb(blank_jcl_records(path.read_text(encoding="latin-1")))
        for psb in report.psbs:
            if psb.name:
                self.psbs[psb.name.upper()] = psb

    def load_dbd(self, path: Path) -> None:
        from lucille.core.lines import blank_jcl_records
        from lucille.defs.api import parse_dbd

        report = parse_dbd(blank_jcl_records(path.read_text(encoding="latin-1")))
        for database in report.databases:
            self.dbds[database.name.upper()] = database
            self.databases.setdefault(
                database.name.upper(), DliDatabase.from_dbd(database)
            )

    def load_stage1(self, path: Path) -> None:
        """APPLCTN / TRANSACT macros of an IMS system definition: which
        program (the APPLCTN's PSB) each transaction runs, and its SPA."""
        from lucille.defs.api import parse_ims_transactions

        for found in parse_ims_transactions(path.read_text(encoding="latin-1")):
            self.transactions[found.code] = ImsTransaction(
                found.code, found.program, found.spa, found.line
            )

    # -- the queue ----------------------------------------------------------------

    def take(self, code: str) -> ImsMessage | None:
        for message in self.queue:
            if message.destination == code:
                self.queue.remove(message)
                return message
        return None

    def snapshot(self) -> dict[str, Any]:
        return {name: db.snapshot() for name, db in self.databases.items()}

    def restore(self, snapshots: Mapping[str, Any]) -> None:
        for name, roots in snapshots.items():
            self.databases[name].restore(roots)

    def commit(self, run: ImsRun) -> None:
        """A sync point of `run`: its output goes out, its SPA stands."""
        for message in [*run.pending, *run.building.values()]:
            if message.destination == LTERM:
                if message.segments:
                    self.terminal_queue.append(message)
            elif message.segments or message.spa is not None:
                self.queue.append(message)
        if run.pending_spa is not None:
            code = run.pending_spa[6:14].decode("latin-1").strip().upper()
            self.conversation = (code, run.pending_spa) if code else None

    # -- a key press ----------------------------------------------------------------

    def input_message(self, turn: ImsUserTurn) -> tuple[ImsMessage | None, str]:
        """The message `turn` sends, and the transaction code it names (""
        when it sends none, a system message on screen instead)."""
        if turn.aid == "CLEAR":
            self.screen = blank_screen(self.screen)
            return None, ""
        if self.screen.mid and self.screen.mid in self.messages:
            segments = self._formatted_input(turn)
        else:
            text = (turn.text or "").encode("latin-1", errors="replace")
            segments = [text] if text else []
        if not segments:
            return None, ""
        first = segments[0].decode("latin-1")
        code = first.split(" ", 1)[0].strip().upper()[:8]
        if self.conversation is not None:
            code = self.conversation[0]
        return ImsMessage(code, segments, from_terminal=True), code

    def _formatted_input(self, turn: ImsUserTurn) -> list[bytes]:
        mid = self.messages[self.screen.mid or ""]
        fmt = self.formats.get(mid.format or "")
        typed = {name.upper(): value for name, value in turn.inputs.items()}
        pfk_field = fmt.pfk_field if fmt is not None else None
        pfk_value: str | None = None
        number = _PF_NUMBER.get(turn.aid)
        if fmt is not None and number is not None:
            pfk_value = fmt.pfk_literals.get(number)
        segments: list[bytes] = []
        for segment in mid.segments:
            data = ""
            for item in segment.fields:
                data += _input_field(item, self, typed, pfk_field, pfk_value)
            segments.append(data.encode("latin-1", errors="replace"))
        return segments

    def system_message(self, text: str) -> None:
        """An IMS message (DFS...) to the terminal: into the format's SYSMSG
        field when it has one, else on an unformatted screen."""
        screen = self.screen
        fmt = self.formats.get(screen.format or "")
        if fmt is not None and fmt.sysmsg_field:
            fields = dict(screen.fields)
            fields[fmt.sysmsg_field] = text
            # The attributes the MOD set stay: a dark field stays dark, a
            # modified one is still sent.
            self.screen = paint(
                fmt,
                screen.mod,
                screen.mid,
                fields,
                set(screen.modified),
                set(screen.dark),
            )
        else:
            self.screen = unformatted([text])
        self._shown_this_turn.append(self.screen)

    def show_next_output(self) -> bool:
        if not self.terminal_queue:
            return False
        message = self.terminal_queue.popleft()
        self.screen = self.format_output(message)
        self._shown_this_turn.append(self.screen)
        return True

    def format_output(self, message: ImsMessage) -> ImsScreen:
        mod = self.messages.get((message.mod or "").upper())
        if mod is None or mod.type != "OUTPUT":
            lines = [
                segment.decode("latin-1").replace("\x00", " ").rstrip()
                for segment in message.segments
            ]
            if message.mod:
                self.problems.append(
                    f"output message names MOD {message.mod}, which no MFS "
                    f"source defines: shown unformatted"
                )
            return unformatted(lines)
        fmt = self.formats.get(mod.format or "")
        fields: dict[str, str] = {}
        modified: set[str] = set()
        dark: set[str] = set()
        for segment, data in zip(mod.segments, message.segments, strict=False):
            at = 0
            for item in segment.fields:
                if item.system or (item.literal is not None and not item.source):
                    # MFS supplies a system literal (DATE2, TIME...) or a
                    # literal itself: the program's segment has no room for
                    # it, so nothing of the message is read for it
                    if item.source and item.system:
                        fields[item.source] = _system_literal(item.system, self)
                    continue
                attributes = data[at : at + item.attribute_bytes]
                at += item.attribute_bytes
                value = data[at : at + item.length]
                at += item.length
                if not item.source:
                    continue
                _attribute_effect(item.source, attributes, modified, dark)
                fields[item.source] = (
                    value.decode("latin-1").replace("\x00", " ").rstrip()
                )
        if fmt is None:
            self.problems.append(
                f"MOD {mod.name} maps format {mod.format}, which no MFS source defines"
            )
            return unformatted(list(fields.values()))
        return paint(fmt, mod.name, mod.next, fields, modified, dark)

    def start_format(self, mod_name: str) -> str | None:
        """``/FORMAT mod``: the screen the MOD paints with no data. What is
        wrong, or None."""
        mod = self.messages.get(mod_name.upper())
        if mod is None or mod.type != "OUTPUT":
            return f"START FORMAT {mod_name}: no MSG TYPE=OUTPUT {mod_name} in MFS"
        fmt = self.formats.get(mod.format or "")
        if fmt is None:
            return f"START FORMAT {mod_name}: its format {mod.format} is not defined"
        self.screen = paint(fmt, mod.name, mod.next, {}, set(), set())
        return None

    def run_turn(self, turn: ImsUserTurn, executor: Executor) -> ImsTurnTranscript:
        transcript = ImsTurnTranscript()
        self._shown_this_turn = []
        self.problems = []
        self._play(turn, transcript, executor)
        transcript.screens = list(self._shown_this_turn) or [self.screen]
        # Whatever the key did, the conversation still on is what the next
        # input goes to (CLEAR and PA1 leave it on).
        transcript.conversation = self.conversation[0] if self.conversation else None
        transcript.problems += self.problems
        return transcript

    def _play(
        self, turn: ImsUserTurn, transcript: ImsTurnTranscript, executor: Executor
    ) -> None:
        if turn.aid == "PA1":
            if not self.show_next_output():
                self.problems.append("PA1 with no output message waiting")
            return
        if turn.aid in ("PA2", "PA3"):
            transcript.problems.append(f"{turn.aid} is not emulated")
            return
        message, code = self.input_message(turn)
        transcript.transid = code
        if message is None:
            return
        transaction = self.transactions.get(code)
        if transaction is None:
            self.system_message(f"DFS064 {code} TRANSACTION CODE NOT DEFINED")
            transcript.abend_code = "DFS064"
            return
        if transaction.spa:
            message.spa = self._spa_for(transaction)
        self.queue.append(message)
        self._schedule(transcript, executor)

    def _spa_for(self, transaction: ImsTransaction) -> bytes:
        """The SPA a conversational message carries: the conversation's, or
        a new one (binary zeros after the transaction code)."""
        if self.conversation is not None:
            return self.conversation[1]
        size = max(transaction.spa, 14)
        return (
            size.to_bytes(2, "big")
            + b"\x00" * 4
            + transaction.code.encode("latin-1").ljust(8)
            + b"\x00" * (size - 14)
        )

    def _schedule(self, transcript: ImsTurnTranscript, executor: Executor) -> None:
        runs = 0
        while self.queue:
            runs += 1
            if runs > MAX_SCHEDULES:
                self.problems.append(
                    f"more than {MAX_SCHEDULES} programs were scheduled by one key "
                    f"press: the messages they queue for each other never end"
                )
                self.queue.clear()
                return
            code = self.queue[0].destination
            transaction = self.transactions.get(code)
            if transaction is None:
                self.queue.popleft()
                self.problems.append(
                    f"a message was queued for {code}, which is no transaction"
                )
                continue
            run = ImsRun(transaction, self)
            transcript.programs.append(transaction.program)
            executor(transaction.program, run)
            if run.abend_code is not None:
                self._abended(run, transcript)
                continue
            if run.failed:
                # The journal fails the scenario; the run's work is not kept.
                run.backout()
                continue
            run.sync_point()
            self._deliver()
            if run.messages_taken == 0:
                # It never read its message: take it off, as IMS would
                # after the program ended.
                self.take(code)
                self.problems.append(
                    f"{transaction.program} ended without reading its message ({code})"
                )

    def _deliver(self) -> None:
        """The first output message of the turn reaches the screen as soon
        as it is committed; IMS keeps the rest for PA1."""
        if not self._shown_this_turn:
            self.show_next_output()

    def _abended(self, run: ImsRun, transcript: ImsTurnTranscript) -> None:
        run.backout()
        self._deliver()
        if run.messages_taken == 0:
            # It abended before reading its message: IMS dequeues it.
            taken = self.take(run.transaction.code)
            run.from_terminal = bool(taken is not None and taken.from_terminal)
        code = run.abend_code or RUNTIME_ABEND
        if transcript.abend_code is None:
            transcript.abend_code = code
        # IMS ends the conversation of an abended transaction (only the
        # terminal's: a message queued through an alternate PCB, even for the
        # same transaction, does not end it).
        if (
            self.conversation is not None
            and self.conversation[0] == run.transaction.code
            and run.from_terminal
        ):
            self.conversation = None
        detail = f"; {run.abend_detail}" if run.abend_detail else ""
        self.system_message(f"DFS555I TRAN {run.transaction.code} ABEND {code}{detail}")


def _input_field(
    item: Any,
    session: ImsSession,
    typed: Mapping[str, str],
    pfk_field: str | None,
    pfk_value: str | None,
) -> str:
    """One MFLD of an input message: what the screen sends for it."""
    value: str | None
    if item.system:
        value = _system_literal(item.system, session)
    elif item.source and item.source == pfk_field:
        value = pfk_value if pfk_value is not None else item.literal
    elif item.source:
        value = _device_value(item.source, session, typed)
        if value is None:
            value = item.literal
    else:
        value = item.literal
    text = value or ""
    if item.fill == "\x00":
        # FILL=NULL: IMS compresses the field out of the message, so what
        # was entered goes in unpadded and an empty field takes no room
        return text.rstrip("\x00")[: item.length]
    if item.justify == "R":
        text = text.strip()[-item.length :].rjust(item.length, item.fill)
    else:
        text = text[: item.length].ljust(item.length, item.fill)
    return text


def _device_value(
    name: str, session: ImsSession, typed: Mapping[str, str]
) -> str | None:
    """What device field `name` sends: what the user typed, or what it
    shows when its modified tag is on; None when it sends nothing."""
    if name in typed:
        return typed[name]
    screen = session.screen
    if name in screen.modified:
        return screen.fields.get(name, "")
    fmt = session.formats.get(screen.format or "")
    item = fmt.device_field(name) if fmt is not None else None
    if item is not None and "MOD" in item.attributes:
        return screen.fields.get(name, "")
    return None


def _system_literal(name: str, session: ImsSession) -> str:
    moment = session.clock()
    return {
        "LTNAME": LTERM,
        "TIME": moment.strftime("%H:%M:%S"),
        "DATE1": moment.strftime("%y.%j"),
        "DATE2": moment.strftime("%m/%d/%y"),
        "DATE3": moment.strftime("%d/%m/%y"),
        "DATE4": moment.strftime("%y/%m/%d"),
        "YYDDD": moment.strftime("%y%j"),
        "MMDDYY": moment.strftime("%m%d%y"),
        "DDMMYY": moment.strftime("%d%m%y"),
        "YYMMDD": moment.strftime("%y%m%d"),
        "LPAGENO": "1",  # only the first LPAGE is read
        "MODNAME": session.screen.mod or "",
    }.get(name, "")


def _attribute_effect(
    name: str, attributes: bytes, modified: set[str], dark: set[str]
) -> None:
    """Dynamic attributes (``ATTR=YES``): the second byte holds a 3270
    attribute when the first byte's high bit says it replaces the format's.
    Modified tag (X'01') and non-display (X'0C') are what a test sees."""
    if len(attributes) < 2 or not attributes[0] & 0x80:
        return
    byte = attributes[1]
    if byte & 0x01:
        modified.add(name)
    if byte & 0x0C == 0x0C:
        dark.add(name)


def blank_screen(screen: ImsScreen) -> ImsScreen:
    return ImsScreen(
        rows=screen.rows,
        columns=screen.columns,
        grid=[" " * screen.columns] * screen.rows,
    )


def unformatted(lines: Sequence[str], rows: int = 24, columns: int = 80) -> ImsScreen:
    grid = [line[:columns].ljust(columns) for line in lines[:rows]]
    grid += [" " * columns] * (rows - len(grid))
    return ImsScreen(rows=rows, columns=columns, lines=list(lines), grid=grid)


def paint(
    fmt: Any,
    mod: str | None,
    mid: str | None,
    fields: Mapping[str, str],
    modified: set[str],
    dark: set[str],
) -> ImsScreen:
    """The screen `fmt` shows with `fields` in its device fields."""
    rows, columns = fmt.rows, fmt.columns
    grid = [[" "] * columns for _ in range(rows)]
    shown: dict[str, str] = {}
    for item in fmt.fields:
        if item.row is None or item.column is None:
            continue
        if item.literal is not None:
            text = item.literal
        elif item.name:
            text = fields.get(item.name, "")
            shown[item.name] = text
            if item.name in dark or "NODISP" in item.attributes:
                text = ""
        else:
            continue
        length = item.length if item.length is not None else len(text)
        text = text[:length].ljust(length)
        row = item.row - 1
        for offset, char in enumerate(text):
            column = item.column - 1 + offset
            if 0 <= row < rows and 0 <= column < columns:
                grid[row][column] = char
    return ImsScreen(
        rows=rows,
        columns=columns,
        mod=mod,
        format=fmt.name,
        mid=mid,
        fields=shown,
        modified=set(modified),
        dark=set(dark),
        grid=["".join(line) for line in grid],
    )
