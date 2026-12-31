"""Stateful CICS session & multi-screen chain runner (`lucille.mock.runtime`).

Extends the Phase 2 runtime broker with an in-memory CICS transaction context:

* ``COMMAREA`` and ``CHANNEL`` / ``CONTAINER`` state carried across ``XCTL``,
  ``LINK``, and pseudo-conversational ``RETURN TRANSID``.
* ``TSQ`` and ``TDQ`` queues (``WRITEQ`` / ``READQ`` / ``DELETEQ``).
* ``ASSIGN``, ``ASKTIME``, and ``FORMATTIME`` honoring
  ``LUCILLE_MOCK_CURRENT_DATE``.
* BMS ``SEND MAP`` / ``RECEIVE MAP`` driven by :func:`lucille.defs.api.parse_bms`
  and resource resolution driven by :func:`lucille.defs.api.parse_csd`.
* Optional CICS File Control (``READ`` / ``WRITE`` / ``REWRITE`` / ``DELETE`` /
  ``STARTBR`` / ``READNEXT`` / ``READPREV`` / ``ENDBR``) delegated to
  :class:`~lucille.mock.runtime.vsam_store.VsamStore`.
* :class:`CicsChainRunner` stepping scripted user turns across multiple CICS
  programs end to end while recording broker events for ``lu mock carve``.
"""

from __future__ import annotations

import datetime as _dt
from collections import deque
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from lucille.defs.api import BmsField, BmsMap, parse_bms, parse_csd
from lucille.mock.runtime.broker import (
    BrokerHandler,
    BrokerRequest,
    BrokerResponse,
    RecordedEvent,
    RecordingBrokerHandler,
)
from lucille.mock.runtime.cics_recovery import Recoverable, UnitOfWork, ascii_upper
from lucille.mock.runtime.executor import fixed_now
from lucille.mock.runtime.vsam_store import VsamResult, VsamStore

#: Standard CICS EIBRESP numeric codes.
RESP_NORMAL = 0
RESP_ERROR = 1
RESP_FILENOTFOUND = 12
RESP_NOTFND = 13
RESP_DUPREC = 14
RESP_DUPKEY = 15
RESP_INVREQ = 16
RESP_NOTOPEN = 19
RESP_ENDFILE = 20
RESP_LENGERR = 22
RESP_QZERO = 23
RESP_ITEMERR = 26
RESP_PGMIDERR = 27
RESP_TRANSIDERR = 28
RESP_MAPFAIL = 36
RESP_QIDERR = 44
RESP_CONTAINERERR = 110
RESP_CHANNELERR = 122

_ABSTIME_EPOCH = _dt.datetime(1900, 1, 1, 0, 0, 0)

#: The abend a chain gets when it is stopped at its hop limit with a
#: transfer still to run (CICS's own code for a runaway task).
HOP_LIMIT_ABEND = "AICA"

#: The commands a REQID names one of a file's browses for.
_BROWSE_COMMANDS = frozenset({"STARTBR", "RESETBR", "READNEXT", "READPREV", "ENDBR"})
#: Joins a file's name and a REQID into the name of one browse.
_REQID_MARK = "#REQID"
#: A file request CICS answers INVREQ (an ENDBR with no browse to end).
_INVALID_REQUEST = VsamResult("90", message="invalid request")
#: A WRITE / REWRITE longer than the file's record: CICS answers LENGERR
#: and writes nothing.
_TOO_LONG = VsamResult("44", message="record longer than the file's")
#: Commands that change a file or a queue: what a backout may put back.
_CHANGES = frozenset(
    {
        "WRITE",
        "REWRITE",
        "DELETE",
        "WRITEQ TS",
        "DELETEQ TS",
        "WRITEQ TD",
        "READQ TD",
        "DELETEQ TD",
    }
)


def _item_index(raw: str, count: int) -> int | None:
    """The zero-based index of queue item *raw* (one-based), or None when
    it is not a number of an item the queue holds."""
    try:
        index = int(raw.strip()) - 1
    except ValueError:
        return None
    return index if 0 <= index < count else None


_VSAM_TO_CICS_RESP: dict[str, int] = {
    "00": RESP_NORMAL,
    "02": RESP_DUPKEY,
    "10": RESP_ENDFILE,
    "22": RESP_DUPREC,
    "23": RESP_NOTFND,
    "47": RESP_NOTOPEN,
    "48": RESP_NOTOPEN,
    "49": RESP_NOTOPEN,
}


@dataclass(frozen=True)
class CicsUserTurn:
    """One scripted terminal user interaction (AID key + input field values)."""

    aid: str = "DFHENTER"
    inputs: dict[str, str] = field(default_factory=dict)
    transid: str | None = None


@dataclass(frozen=True)
class CicsScreenState:
    """Rendered BMS screen snapshot captured by ``SEND MAP``."""

    mapset: str
    map_name: str
    rows: int
    cols: int
    fields: dict[str, str] = field(default_factory=dict)
    grid: tuple[str, ...] = ()

    def text(self) -> str:
        return "\n".join(self.grid)


@dataclass(frozen=True)
class CicsTransition:
    """Control-transfer instruction recorded by ``XCTL``, ``LINK``, ``RETURN``, or ``ABEND``."""

    kind: str  # "XCTL", "LINK", "RETURN", "ABEND"
    from_program: str
    to_program: str | None = None
    transid: str | None = None
    commarea: str = ""
    channel: str | None = None
    abend_code: str | None = None


@dataclass(frozen=True)
class CicsTurnTranscript:
    """Trace of one user turn across one or more chained CICS programs."""

    turn_index: int
    transid: str
    programs: tuple[str, ...]
    aid: str
    inputs: dict[str, str]
    screens: tuple[CicsScreenState, ...]
    transitions: tuple[CicsTransition, ...]
    abend_code: str | None = None


@dataclass(frozen=True)
class CicsChainResult:
    """Complete result of running a multi-turn CICS scenario."""

    turns: tuple[CicsTurnTranscript, ...]
    final_commarea: str
    final_transid: str | None
    abend_code: str | None = None
    recorded_events: tuple[RecordedEvent, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "final_transid": self.final_transid,
            "final_commarea": self.final_commarea,
            "abend_code": self.abend_code,
            "turns": [
                {
                    "turn": t.turn_index,
                    "transid": t.transid,
                    "programs": list(t.programs),
                    "aid": t.aid,
                    "inputs": dict(t.inputs),
                    "screens": [
                        {
                            "mapset": s.mapset,
                            "map": s.map_name,
                            "fields": dict(s.fields),
                        }
                        for s in t.screens
                    ],
                    "transitions": [
                        {
                            "kind": tr.kind,
                            "from": tr.from_program,
                            "to": tr.to_program,
                            "transid": tr.transid,
                            "abend_code": tr.abend_code,
                        }
                        for tr in t.transitions
                    ],
                    "abend_code": t.abend_code,
                }
                for t in self.turns
            ],
            "event_count": len(self.recorded_events),
        }


def _resolve_cics_clock(current_date: str | None) -> _dt.datetime:
    return fixed_now(current_date, hour=12)


def _abstime_from_dt(moment: _dt.datetime) -> int:
    delta = moment - _ABSTIME_EPOCH
    return int(delta.total_seconds() * 1000)


def _dt_from_abstime(abstime_ms: int) -> _dt.datetime:
    return _ABSTIME_EPOCH + _dt.timedelta(milliseconds=abstime_ms)


def _modified_tag(attributes: Sequence[str], attribute_byte: str | None) -> bool:
    """Whether a sent field's modified data tag is on: the attribute byte
    the program set (an EBCDIC code, held as the ASCII character of the
    same letter, low bit is the tag), else FSET in the map."""
    if attribute_byte:
        try:
            return bool(attribute_byte.encode("cp037")[0] & 0x01)
        except UnicodeEncodeError:
            return False
    return "FSET" in attributes


def _protected(attributes: Sequence[str], attribute_byte: str | None) -> bool:
    """Whether a field is protected: the attribute byte the program set
    (bit X'20'; LOW-VALUES keeps the map's, a space is DFHBMUNP, the
    unprotect value), else PROT / ASKIP or no ATTRB in the map."""
    if attribute_byte and attribute_byte.strip("\x00"):
        try:
            return bool(attribute_byte.encode("cp037")[0] & 0x20)
        except UnicodeEncodeError:
            return False
    return not attributes or "PROT" in attributes or "ASKIP" in attributes


def _dark(attributes: Sequence[str], attribute_byte: str | None) -> bool:
    """Whether a field is nondisplay: the attribute byte the program set
    (intensity bits X'0C' both on, as DFHBMDAR), else DRK in the map. A
    terminal shows nothing there, so neither does the screen a check reads."""
    if attribute_byte:
        try:
            return attribute_byte.encode("cp037")[0] & 0x0C == 0x0C
        except UnicodeEncodeError:
            return False
    return "DRK" in attributes


def _overlay(
    screen: CicsScreenState | None, bms_map: BmsMap | None, sent: dict[str, str]
) -> dict[str, str]:
    """A SEND MAP without ERASE over the same map: what the screen holds,
    with every field the program names replaced, whichever key it uses
    (`NAME` or `NAMEO`), so what the user typed there earlier does not win."""
    if screen is None:
        return sent
    names = {f.name.upper() for f in (bms_map.fields if bms_map else []) if f.name}
    named = {_owner(key.upper(), names) for key in sent}
    merged = {
        key: value
        for key, value in screen.fields.items()
        if _owner(key.upper(), names) not in named
    }
    merged.update(sent)
    return merged


def _owner(key: str, names: set[str]) -> str:
    """The map field a key holds: `NAMEO` is the output of NAME, else the
    key is a field's bare name (a map with fields ITEM and ITEMO gives
    ITEMO to ITEM and ITEMOO to ITEMO)."""
    if key.endswith("O") and key[:-1] in names:
        return key[:-1]
    return key


def _justified(fld: BmsField, value: str) -> str:
    """*value* as RECEIVE MAP gives it for a field with JUSTIFY: right
    aligned (or left), padded to the field's length with blanks or zeros."""
    if not fld.justify or not value.strip() or not fld.length:
        return value
    fill = "0" if "ZERO" in fld.justify else " "
    text = value.strip(" \x00")[: fld.length]
    if "RIGHT" in fld.justify:
        return text.rjust(fld.length, fill)
    return text.ljust(fld.length, fill)


_SEND_MAP_OPTIONS = frozenset(
    {"MAP", "MAPSET", "ERASE", "MAPONLY", "DATAONLY", "CURSOR", "FRSET"}
)


def _render_bms_grid(
    bms_map: BmsMap | None,
    field_values: Mapping[str, str],
    base: Sequence[str] | None = None,
    *,
    data_only: bool | None = None,
) -> tuple[int, int, tuple[str, ...]]:
    """The screen *bms_map* paints with *field_values*. With *base* (a
    SEND MAP DATAONLY over another map's screen) only the data fields the
    program sent are written over what the screen shows: no constants,
    no INITIAL values, unless *data_only* is False (a SEND MAP with no
    ERASE over another map: the whole map is painted over it)."""
    if data_only is None:
        data_only = base is not None
    rows = bms_map.rows if bms_map is not None else 24
    cols = bms_map.columns if bms_map is not None else 80
    canvas = [[" "] * cols for _ in range(rows)]
    if base is not None:
        rows, cols = max(rows, len(base)), max(cols, *(len(r) for r in base), 0)
        canvas = [list(row.ljust(cols)) for row in base]
        canvas += [[" "] * cols for _ in range(rows - len(canvas))]
    if bms_map is None:
        return rows, cols, tuple("".join(r) for r in canvas)
    upper_vals = {k.upper(): v for k, v in field_values.items()}
    for fld in bms_map.fields:
        if fld.row is None or fld.column is None:
            continue
        r = fld.row - 1
        c = fld.column - 1
        if not (0 <= r < rows and 0 <= c < cols):
            continue
        text = _field_text(fld, upper_vals, data_only=data_only)
        if text is None:
            continue
        max_len = fld.length if fld.length is not None else len(text)
        # the whole field is painted: shorter text leaves blanks, not what
        # a DATAONLY base showed there
        clipped = text[:max_len].ljust(max_len)
        for idx, ch in enumerate(clipped):
            rr, cc = divmod(r * cols + c + idx, cols)
            if rr >= rows:
                break
            canvas[rr][cc] = ch
    return rows, cols, tuple("".join(r) for r in canvas)


def _field_text(
    fld: BmsField, upper_vals: Mapping[str, str], *, data_only: bool
) -> str | None:
    """What one map field paints, None for nothing (DATAONLY leaves a
    constant, and a field the program did not send, as the screen has it)."""
    if not fld.name:
        return None if data_only else (fld.initial or "")
    name_up = fld.name.upper()
    sent = upper_vals.get(f"{name_up}O", upper_vals.get(name_up))
    if sent is None and data_only:
        return None
    text = sent if sent is not None else (fld.initial or "")
    if _dark(fld.attributes, upper_vals.get(f"{name_up}A")):
        return ""
    return text


class CicsSession:
    """In-memory stateful CICS transaction context."""

    def __init__(
        self,
        *,
        userid: str = "LUUSER",
        sysid: str = "CICS",
        applid: str = "LUCILLE",
        termid: str = "T001",
        current_date: str | None = None,
        vsam_store: VsamStore | None = None,
        on_syncpoint: Callable[[], None] | None = None,
        on_rollback: Callable[[], None] | None = None,
    ) -> None:
        self.userid = userid
        self.sysid = sysid
        self.applid = applid
        self.termid = termid
        self.current_date = current_date
        self.vsam_store = vsam_store
        self._on_syncpoint = on_syncpoint
        self._on_rollback = on_rollback

        # CSD registries
        self.transid_to_program: dict[str, str] = {}
        self.file_to_dsname: dict[str, str] = {}
        #: CICS file -> the alternate key it reads its dataset by (a file
        #: over an alternate index path); a file not here reads by the
        #: primary key.
        self.file_key_names: dict[str, str] = {}
        #: Store file -> the name, in a TESTDATA folder's manifest, of the
        #: file its records came from (`lu mock screens --save-data`
        #: writes them back under that name).
        self.data_sources: dict[str, str] = {}
        #: What the CSD makes recoverable, and the copies a backout puts
        #: back (`cics_recovery`).
        self.recoverable = Recoverable()
        self.unit_of_work = UnitOfWork()
        #: How many LINKs deep the running program is (0: the task's first
        #: level), how many programs the last LINK ran (XCTLs at its
        #: level), and the COMMAREA a linked program held when it RETURNed.
        self.link_depth = 0
        self.link_hops = 0
        self.link_return: str | None = None
        # BMS registry: (mapset, map_name) -> BmsMap
        self.bms_maps: dict[tuple[str, str], BmsMap] = {}

        # Transaction / EIB state
        self.eibtrnid: str = ""
        self.eibaid: str = "DFHENTER"
        self.commarea: str = ""
        self.current_channel: str | None = None
        self.current_program: str = ""
        self.invoking_program: str = ""
        self.channels: dict[str, dict[str, str]] = {}
        self.tsq: dict[str, list[str]] = {}
        self._tsq_pos: dict[str, int] = {}
        #: EIBTASKN of the task now running: a LINKed level is the same task.
        self.task_number = 0
        self._task_seq = 0
        #: True once ABEND or top-level RETURN already finalized the current task.
        self._task_ended: bool = False
        #: Files with a browse a STARTBR began and no ENDBR has ended.
        self._browsing: set[str] = set()
        #: Browse -> the key its STARTBR gave or its last read returned
        #: (a READNEXT with another RIDFLD skips to that one).
        self._browse_key: dict[str, bytes | None] = {}
        #: How many records the last DELETE GENERIC deleted.
        self.numrec: int | None = None
        #: Browse -> the way its last READNEXT (1) / READPREV (-1) read.
        self._browse_way: dict[str, int] = {}
        #: CICS file -> the record a READ UPDATE holds for the REWRITE or
        #: DELETE that must follow it: its primary key and how often that
        #: key was deleted then (VsamStore.generation), so a new record
        #: that reuses the key is not taken for it.
        self._held: dict[str, tuple[bytes, int]] = {}
        #: Programs a LINKed level may XCTL through before it is stopped.
        self.max_link_hops = 16
        self.tdq: dict[str, deque[str]] = {}
        self._active_inputs: dict[str, str] = {}
        self._active_screen: CicsScreenState | None = None
        #: Fields of the screen shown whose modified tag (MDT) the user's
        #: typing set: the terminal sends them on every later read until a
        #: SEND erases the screen, resets the tags (FRSET) or sends the
        #: field a new attribute byte.
        self._typed_mdt: set[str] = set()
        #: The RESP2 of the last command (EIBRESP2), when the session knows
        #: it: 11 LENGERR, 33 / 34 a browse out of order, 4 no channel.
        self.last_resp2 = 0
        #: What the scenario typed that a 3270 could not send (a protected
        #: field, more characters than the field holds), for the problems.
        self.scenario_warnings: list[str] = []
        self.screens: list[CicsScreenState] = []
        self.pending_transition: CicsTransition | None = None
        self._link_runner: Callable[[str], None] | None = None

    @property
    def can_link(self) -> bool:
        """Whether a LINK can run its program (a chain runner is running)."""
        return self._link_runner is not None

    @property
    def eibcalen(self) -> int:
        return len(self.commarea)

    def load_csd(self, csd_source: str | Path) -> dict[str, str]:
        """Parse a DFHCSDUP / table CSD deck and populate TRANSID & FILE maps."""
        text = (
            csd_source.read_text(encoding="utf-8", errors="replace")
            if isinstance(csd_source, Path)
            else csd_source
        )
        parsed = parse_csd(text)
        for tx in parsed.transactions():
            tid = str(tx.get("transid") or "").upper()
            prog = str(tx.get("program") or "").upper()
            if tid and prog:
                self.transid_to_program[tid] = prog
        for res in parsed.of_type("FILE"):
            dsname = str(res.attributes.get("DSNAME") or "").upper()
            if res.name and dsname:
                self.file_to_dsname[res.name.upper()] = dsname
        self.recoverable.read_csd(parsed.resources)
        return dict(self.transid_to_program)

    def load_bms(self, bms_source: str | Path) -> list[tuple[str, str]]:
        """Parse a BMS source member and register its mapsets & maps."""
        text = (
            bms_source.read_text(encoding="utf-8", errors="replace")
            if isinstance(bms_source, Path)
            else bms_source
        )
        parsed = parse_bms(text)
        loaded: list[tuple[str, str]] = []
        for mapset in parsed.mapsets:
            ms_name = mapset.name.upper()
            for bms_map in mapset.maps:
                key = (ms_name, bms_map.name.upper())
                self.bms_maps[key] = bms_map
                loaded.append(key)
        return loaded

    def resolve_transid(self, transid: str) -> str | None:
        return self.transid_to_program.get(transid.upper())

    def set_turn_input(self, turn: CicsUserTurn) -> None:
        self.eibaid = turn.aid.upper()
        self._active_inputs = {k.upper(): v for k, v in turn.inputs.items()}
        if turn.transid:
            self.eibtrnid = turn.transid.upper()
        if self.eibaid == "DFHCLEAR":
            # CLEAR erases the terminal: nothing it showed comes back.
            self._active_screen = None
            self._typed_mdt = set()

    def clear_pending_transition(self) -> None:
        self.pending_transition = None

    def take_pending_transition(self) -> CicsTransition | None:
        return self.pending_transition

    def execute_command(
        self, command: str, params: Mapping[str, str] | None = None
    ) -> tuple[int, dict[str, str]]:
        """Execute one CICS command and return ``(EIBRESP, output_fields)``."""
        cmd = " ".join(command.upper().split())
        args = {k.upper(): v for k, v in (params or {}).items()}
        self.last_resp2 = 0
        if cmd in ("SEND MAP", "SEND"):
            return self._send_map(args)
        if cmd in ("RECEIVE MAP", "RECEIVE"):
            return self._receive_map(args)
        if cmd in ("XCTL", "LINK", "RETURN", "ABEND", "SYNCPOINT"):
            return self._program_control(cmd, args)
        if cmd in ("PUT CONTAINER", "GET CONTAINER", "DELETE CONTAINER"):
            return self._container_op(cmd, args)
        if cmd in _CHANGES:
            return self._change(cmd, args)
        if cmd == "READQ TS":
            name = ascii_upper(args.get("QUEUE", ""))
            if self.recoverable.ts_queue(name):
                self.unit_of_work.before_ts_read(self._tsq_pos, name)
        if cmd in ("WRITEQ TS", "READQ TS", "DELETEQ TS"):
            return self._tsq_op(cmd, args)
        if cmd in ("WRITEQ TD", "READQ TD", "DELETEQ TD"):
            return self._tdq_op(cmd, args)
        if cmd in ("ASSIGN", "ASKTIME", "FORMATTIME"):
            return self._system_op(cmd, args)
        if cmd in (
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
        ):
            return self._file_op(cmd, args)
        return RESP_INVREQ, {"ERROR": f"unsupported CICS command {cmd!r}"}

    # -- BMS screen operations -----------------------------------------------

    def _resolve_map(
        self, map_name: str, mapset: str, *, allow_map_name_fallback: bool
    ) -> tuple[str, BmsMap | None]:
        bms_map = self.bms_maps.get((mapset, map_name))
        if bms_map is None and allow_map_name_fallback and self.bms_maps:
            found = next(
                ((ms, m) for (ms, mn), m in self.bms_maps.items() if mn == map_name),
                None,
            )
            if found is not None:
                mapset, bms_map = found
        return mapset, bms_map

    def _send_map(self, args: dict[str, str]) -> tuple[int, dict[str, str]]:
        map_name = args.get("MAP", "").upper()
        mapset = args.get("MAPSET", map_name).upper()
        mapset, bms_map = self._resolve_map(
            map_name, mapset, allow_map_name_fallback="MAPSET" not in args
        )
        if bms_map is None:
            # CICS cannot load the mapset (APCT) or find the map in it.
            return RESP_INVREQ, {"UNKNOWN MAP": f"{mapset}({map_name})"}
        previous = self._active_screen
        erase = bool(args.get("ERASE"))
        data_only = bool(args.get("DATAONLY"))
        map_only = bool(args.get("MAPONLY"))
        fields = (
            {}
            if map_only
            else {k: v for k, v in args.items() if k not in _SEND_MAP_OPTIONS}
        )
        same_map = self._shows(mapset, map_name)
        self._reset_typed_mdt(args, fields, mapset, map_name)
        if data_only and not erase and previous is not None and not same_map:
            # DATAONLY without ERASE sends the data fields alone: the other
            # map's constants stay on the screen, and so does that map.
            _, _, grid = _render_bms_grid(
                bms_map, fields, base=previous.grid, data_only=True
            )
            screen = replace(previous, fields={**previous.fields, **fields}, grid=grid)
            self._active_screen = screen
            self.screens.append(screen)
            return RESP_NORMAL, {"MAP": map_name, "MAPSET": mapset}
        base = None if erase or previous is None else previous.grid
        if not erase and not map_only and same_map:
            fields = _overlay(previous, bms_map, fields)
        rows, cols, grid = _render_bms_grid(
            bms_map, fields, base=base, data_only=data_only
        )
        screen = CicsScreenState(
            mapset=mapset,
            map_name=map_name,
            rows=rows,
            cols=cols,
            fields=fields,
            grid=grid,
        )
        self._active_screen = screen
        self.screens.append(screen)
        return RESP_NORMAL, {"MAP": map_name, "MAPSET": mapset}

    def send_text(self, text: str, *, erase: bool = True) -> CicsScreenState:
        """The screen a `SEND TEXT` (or a SEND with no map) leaves: the
        text from the top left, a row per 80 characters, over what was
        there unless *erase*."""
        rows, cols = 24, 80
        previous = self._active_screen
        if previous is not None and not erase:
            rows, cols = previous.rows, previous.cols
            canvas = [list(row.ljust(cols)[:cols]) for row in previous.grid]
            canvas += [[" "] * cols for _ in range(rows - len(canvas))]
        else:
            canvas = [[" "] * cols for _ in range(rows)]
        for index, char in enumerate(text[: rows * cols]):
            if char.isprintable():
                canvas[index // cols][index % cols] = char
        screen = CicsScreenState(
            mapset="",
            map_name="",
            rows=rows,
            cols=cols,
            fields={"TEXT": text},
            grid=tuple("".join(row) for row in canvas),
        )
        self._active_screen = screen
        self.screens.append(screen)
        return screen

    def clock(self) -> _dt.datetime:
        """The session's date and time: `current_date`, else the clock the
        compiled programs run on (`executor.fixed_now`)."""
        return _resolve_cics_clock(self.current_date)

    def _receive_map(self, args: dict[str, str]) -> tuple[int, dict[str, str]]:
        map_name = args.get("MAP", "").upper()
        mapset = args.get("MAPSET", map_name).upper()
        mapset, bms_map = self._resolve_map(
            map_name, mapset, allow_map_name_fallback="MAPSET" not in args
        )
        if bms_map is None:
            return RESP_INVREQ, {"UNKNOWN MAP": f"{mapset}({map_name})"}
        if self.eibaid in ("DFHCLEAR", "DFHPA1", "DFHPA2", "DFHPA3"):
            # a short read: the terminal sends no data, typed or not
            return RESP_MAPFAIL, {"EIBAID": self.eibaid}
        if not self._sends_data(bms_map, mapset, map_name):
            # Nothing typed and no field with its modified tag on: the
            # terminal sends no data, whatever key was pressed.
            return RESP_MAPFAIL, {"EIBAID": self.eibaid}
        out: dict[str, str] = {"EIBAID": self.eibaid}
        on_screen = self._shows(mapset, map_name)
        shown = self._shown_fields(mapset, map_name)
        typed_now: dict[str, str] = {}
        for fld in bms_map.fields:
            if not fld.name:
                continue
            fname = fld.name.upper()
            val = self._received_value(fld, shown, on_screen)
            if val is None:
                continue
            val = _justified(fld, val)
            if fname in self._active_inputs or f"{fname}I" in self._active_inputs:
                self._check_typed(fld, shown.get(f"{fname}A"), val)
                typed_now[f"{fname}O"] = val
            out[f"{fname}I"] = val
            out[f"{fname}L"] = str(len(val))
            out[fname] = val
        self._keep_typed(typed_now, on_screen)
        for key, val in self._active_inputs.items():
            out.setdefault(key, val)
            if not key.endswith(("I", "L", "F")):
                out.setdefault(f"{key}I", val)
                out.setdefault(f"{key}L", str(len(val)))
        return RESP_NORMAL, out

    def _reset_typed_mdt(
        self, args: Mapping[str, str], fields: Mapping[str, str], mapset: str, name: str
    ) -> None:
        """A SEND MAP that erases or replaces the screen, or says FRSET,
        turns off the modified tags typing set; a new attribute byte for a
        field decides that field's tag itself."""
        if args.get("ERASE") or args.get("FRSET") or args.get("MAPONLY"):
            self._typed_mdt = set()
            return
        if not self._shows(mapset, name) and not args.get("DATAONLY"):
            self._typed_mdt = set()
            return
        for key in fields:
            if key.upper().endswith("A"):
                self._typed_mdt.discard(key.upper()[:-1])

    def _check_typed(self, fld: BmsField, attribute: str | None, value: str) -> None:
        """Note what the scenario typed that a terminal could not."""
        name = (fld.name or "").upper()
        if _protected(fld.attributes, attribute):
            self.scenario_warnings.append(
                f"the scenario types into {name}, a protected field (the map "
                "and the program leave it PROT or ASKIP): a 3270 keyboard "
                "locks there, so this input cannot happen"
            )
        typed = self._active_inputs.get(name, self._active_inputs.get(f"{name}I", ""))
        if fld.length and len(typed) > fld.length:
            self.scenario_warnings.append(
                f"the scenario types {len(typed)} characters into {name}, which "
                f"holds {fld.length}: the terminal takes only the first "
                f"{fld.length}"
            )

    def _sends_data(self, bms_map: BmsMap, mapset: str, map_name: str) -> bool:
        """Whether the terminal sends any field of *bms_map*: one the user
        typed in, or one whose modified tag is on (FSET, or an attribute
        byte the program set)."""
        if self._active_inputs:
            return True
        if self._typed_mdt and self._shows(mapset, map_name):
            return True
        shown = self._shown_fields(mapset, map_name)
        return any(
            fld.name
            and _modified_tag(fld.attributes, shown.get(f"{fld.name.upper()}A"))
            for fld in bms_map.fields
        )

    def _received_value(
        self, fld: BmsField, shown: Mapping[str, str], on_screen: bool
    ) -> str | None:
        """What the terminal sends for *fld*, or None when it sends nothing."""
        fname = (fld.name or "").upper()
        # A field the map defines protected can be typed in: the program
        # may unprotect it through its attribute byte.
        if fname in self._active_inputs or f"{fname}I" in self._active_inputs:
            return self._active_inputs.get(
                fname, self._active_inputs.get(f"{fname}I", "")
            )
        if fname in self._typed_mdt and on_screen:
            # typed in earlier, its modified tag still on: sent again
            return shown.get(f"{fname}O", shown.get(fname, ""))
        if _modified_tag(fld.attributes, shown.get(f"{fname}A")):
            # FSET (or an attribute byte the program set with the modified
            # tag on) makes the terminal return what it shows; a map that is
            # not on the screen shows nothing, not even its INITIAL.
            initial = (fld.initial or "") if on_screen else ""
            return shown.get(f"{fname}O", shown.get(fname, initial))
        if fld.kind == "input":
            return ""
        return None

    def _keep_typed(self, typed: Mapping[str, str], on_screen: bool) -> None:
        """What the user typed is what the screen shows now: a later RECEIVE
        with nothing typed returns it, even after a SEND MAP without ERASE
        that leaves the field out. The snapshot in `screens` stays as sent."""
        screen = self._active_screen
        if not typed or not on_screen or screen is None:
            return
        self._typed_mdt.update(key[:-1] for key in typed)
        self._active_screen = replace(screen, fields={**screen.fields, **typed})

    def _shows(self, mapset: str, map_name: str) -> bool:
        screen = self._active_screen
        return (
            screen is not None
            and screen.map_name == map_name
            and screen.mapset == mapset
        )

    def _shown_fields(self, mapset: str, map_name: str) -> dict[str, str]:
        """What the screen shows in each field, when it shows *map_name*."""
        screen = self._active_screen
        if screen is None or not self._shows(mapset, map_name):
            return {}
        return {key.upper(): value for key, value in screen.fields.items()}

    # -- Program control -----------------------------------------------------

    def _change(self, cmd: str, args: dict[str, str]) -> tuple[int, dict[str, str]]:
        """Run a command that may change a recoverable resource, keeping a
        copy first; a refused change (DUPREC, NOTFND, ...) changed nothing,
        so its copy goes (a DUPKEY change was made)."""
        held = self.unit_of_work.held()
        self._before_change(cmd, args)
        if cmd.endswith(" TS"):
            resp, out = self._tsq_op(cmd, args)
        elif cmd.endswith(" TD"):
            resp, out = self._tdq_op(cmd, args)
        else:
            resp, out = self._file_op(cmd, args)
        if resp not in (RESP_NORMAL, RESP_DUPKEY):
            self.unit_of_work.forget_since(held)
        return resp, out

    def _before_change(self, cmd: str, args: dict[str, str]) -> None:
        """Keep a copy of the recoverable resource `cmd` is about to
        change, the first time the unit of work changes it."""
        recoverable = self.recoverable
        if cmd.endswith(" TS"):
            name = ascii_upper(args.get("QUEUE", ""))
            if recoverable.ts_queue(name):
                self.unit_of_work.before_ts(self.tsq, name, self._tsq_pos)
        elif cmd.endswith(" TD"):
            name = ascii_upper(args.get("QUEUE", ""))
            if name in recoverable.td_queues:
                self.unit_of_work.before_td(self.tdq, name)
        elif self.vsam_store is not None:
            cics_file = args.get("FILE", "").upper()
            target = self.file_to_dsname.get(cics_file, cics_file)
            # Recovery belongs to the data set: any CICS file over it that
            # the CSD makes recoverable makes every one recoverable.
            over = {cics_file} | {
                name for name, dsname in self.file_to_dsname.items() if dsname == target
            }
            if over & recoverable.files:
                try:
                    self.unit_of_work.before_file(self.vsam_store, target)
                except KeyError:
                    return  # an unknown file: the command fails on its own

    def next_task_number(self) -> int:
        """Advance and return the monotonic EIBTASKN for a new top-level task."""
        self._task_seq += 1
        self.task_number = self._task_seq
        return self.task_number

    def commit(self) -> None:
        """End the unit of work: its changes stay, and the records READ
        UPDATE held are let go."""
        self.unit_of_work.commit()
        self._held.clear()
        if self._on_syncpoint is not None:
            self._on_syncpoint()

    def backout(self) -> list[str]:
        """Put back every recoverable resource the unit of work changed, as
        CICS does when a task abends or rolls back; what was put back."""
        self._held.clear()
        datasets = set(self.unit_of_work.files)
        restored = self.unit_of_work.backout(
            self.vsam_store, self.tsq, self.tdq, self._tsq_pos
        )
        # Putting a data set back ends its browses in the store; end them
        # here too, so ENDBR answers INVREQ as for any browse not begun.
        self._browsing = {
            cics_file
            for cics_file in self._browsing
            if self._browse_dataset(cics_file) not in datasets
        }
        if self._on_rollback is not None:
            self._on_rollback()
        return restored

    def _browse_dataset(self, browse: str) -> str:
        """The data set a browse (``FILE`` or ``FILE#REQIDn``) reads."""
        cics_file = browse.split(_REQID_MARK, 1)[0]
        return self.file_to_dsname.get(cics_file, cics_file)

    def _program_control(
        self, cmd: str, args: dict[str, str]
    ) -> tuple[int, dict[str, str]]:
        if cmd == "SYNCPOINT":
            if args.get("ROLLBACK"):
                self.backout()
            else:
                self.commit()
            return RESP_NORMAL, {}
        if cmd == "ABEND":
            self.backout()
            self._task_ended = True
            code = args.get("ABCODE", "LUAB").upper()
            self.pending_transition = CicsTransition(
                kind="ABEND",
                from_program=self.current_program,
                abend_code=code,
            )
            return RESP_NORMAL, {"ABCODE": code}
        # A transfer with no program fails before it changes anything: the
        # caller keeps its own COMMAREA and channel.
        if cmd in ("XCTL", "LINK") and not args.get("PROGRAM", "").strip():
            return RESP_PGMIDERR, {}
        if "COMMAREA" in args:
            self.commarea = args["COMMAREA"]
        if "CHANNEL" in args:
            self.current_channel = args["CHANNEL"].upper()
        if cmd == "XCTL":
            target = args.get("PROGRAM", "").upper()
            self.pending_transition = CicsTransition(
                kind="XCTL",
                from_program=self.current_program,
                to_program=target,
                commarea=self.commarea,
                channel=self.current_channel,
            )
            return RESP_NORMAL, {"PROGRAM": target}
        if cmd == "LINK":
            return self._do_link(args)
        # RETURN [TRANSID(...)]: the end of the task, unless a LINKed
        # program returns to its caller.
        if self.link_depth == 0:
            self.commit()
            self._task_ended = True
            self._end_task_channels(args)
        next_tid = args.get("TRANSID", "").upper() or None
        self.pending_transition = CicsTransition(
            kind="RETURN",
            from_program=self.current_program,
            transid=next_tid,
            commarea=self.commarea,
            channel=self.current_channel,
        )
        return RESP_NORMAL, {"TRANSID": next_tid or ""}

    def _end_task_channels(self, args: Mapping[str, str]) -> None:
        """A channel lives as long as its task: at the task's end only the
        one `RETURN TRANSID ... CHANNEL` passes on is kept, as the next
        task's current channel."""
        kept = (args.get("CHANNEL") or "").upper()
        self.channels = {kept: self.channels.get(kept, {})} if kept else {}
        self.current_channel = kept or None

    def _do_link(self, args: dict[str, str]) -> tuple[int, dict[str, str]]:
        target = args.get("PROGRAM", "").upper()
        if not target:
            return RESP_PGMIDERR, {}
        if self._link_runner is None:
            self.pending_transition = CicsTransition(
                kind="LINK",
                from_program=self.current_program,
                to_program=target,
                commarea=self.commarea,
                channel=self.current_channel,
            )
            return RESP_NORMAL, {"PROGRAM": target, "COMMAREA": self.commarea}
        caller = self.current_program
        prev_invoking = self.invoking_program
        self.invoking_program = caller
        self.current_program = target
        self.link_depth += 1
        self.link_return = None
        try:
            self.pending_transition = None
            self._link_runner(target)
            # A linked program that XCTLs hands its logical level on: the
            # program it names runs there, and the caller resumes only when
            # that level RETURNs.
            hops = 1
            while (onward := self._pending_xctl_target()) is not None:
                if hops >= self.max_link_hops:
                    self.backout()
                    self._task_ended = True
                    self.pending_transition = CicsTransition(
                        kind="ABEND",
                        from_program=self.current_program,
                        abend_code=HOP_LIMIT_ABEND,
                    )
                    break
                hops += 1
                self.pending_transition = None
                self.invoking_program = self.current_program
                self.current_program = onward
                self._link_runner(onward)
            self.link_hops = hops
        finally:
            self.link_depth -= 1
            self.current_program = caller
            self.invoking_program = prev_invoking
            # Clear callee's RETURN transition so caller continues cleanly.
            if (
                self.pending_transition is not None
                and self.pending_transition.kind == "RETURN"
            ):
                self.pending_transition = None
        self.last_resp2 = 0
        return RESP_NORMAL, {"PROGRAM": target, "COMMAREA": self.commarea}

    def end_browses(self) -> None:
        """A new task: no browse is going on (a browse ends with the task
        that started it)."""
        self._browsing.clear()
        self._browse_key.clear()
        self._browse_way.clear()

    def _pending_xctl_target(self) -> str | None:
        """The program a pending XCTL names (the program just run sets it
        through its own commands), or None."""
        pending = self.pending_transition
        if pending is not None and pending.kind == "XCTL" and pending.to_program:
            return pending.to_program
        return None

    # -- Channels & Containers -----------------------------------------------

    def _container_op(
        self, cmd: str, args: dict[str, str]
    ) -> tuple[int, dict[str, str]]:
        name = args.get("CONTAINER", "").upper()
        if not name:
            return RESP_CONTAINERERR, {}
        if (
            cmd != "PUT CONTAINER"
            and not args.get("CHANNEL")
            and self.current_channel is None
        ):
            # no CHANNEL and no current channel (outside BTS): INVREQ 4
            self.last_resp2 = 4
            return RESP_INVREQ, {}
        channel = (args.get("CHANNEL") or self.current_channel or "DFHDEFAULT").upper()
        if cmd == "PUT CONTAINER":
            self.channels.setdefault(channel, {})[name] = args.get("FROM", "")
            self.current_channel = channel
            return RESP_NORMAL, {}
        bucket = self.channels.get(channel)
        if bucket is None:
            return RESP_CHANNELERR, {}
        if name not in bucket:
            return RESP_CONTAINERERR, {}
        if cmd == "DELETE CONTAINER":
            del bucket[name]
            return RESP_NORMAL, {}
        val = bucket[name]
        out = {"INTO": val, "FLENGTH": str(len(val))}
        room = args.get("INTOLEN", "")
        if room.isdigit() and int(room) < len(val):
            # INTO too short: CICS gives what fits, FLENGTH the whole
            # length, and LENGERR (RESP2 11).
            self.last_resp2 = 11
            return RESP_LENGERR, out
        return RESP_NORMAL, out

    # -- TSQ / TDQ -----------------------------------------------------------

    def _tsq_op(self, cmd: str, args: dict[str, str]) -> tuple[int, dict[str, str]]:
        qname = ascii_upper(args.get("QUEUE", ""))
        if not qname:
            return RESP_QIDERR, {}
        if cmd == "WRITEQ TS":
            data = args.get("FROM", "")
            if args.get("REWRITE") and "ITEM" in args:
                # A rewrite never makes the queue it does not find.
                if qname not in self.tsq:
                    return RESP_QIDERR, {}
                items = self.tsq[qname]
                idx = _item_index(args["ITEM"], len(items))
                if idx is None:
                    return RESP_ITEMERR, {}
                items[idx] = data
                return RESP_NORMAL, {"ITEM": str(idx + 1)}
            items = self.tsq.setdefault(qname, [])
            items.append(data)
            return RESP_NORMAL, {"ITEM": str(len(items)), "NUMITEMS": str(len(items))}
        if qname not in self.tsq:
            return RESP_QIDERR, {}
        if cmd == "DELETEQ TS":
            del self.tsq[qname]
            self._tsq_pos.pop(qname, None)
            return RESP_NORMAL, {}
        items = self.tsq[qname]
        if "ITEM" in args and args["ITEM"]:
            idx = _item_index(args["ITEM"], len(items))
            if idx is None:
                return RESP_ITEMERR, {}
            self._tsq_pos[qname] = idx + 1
            return RESP_NORMAL, {
                "INTO": items[idx],
                "ITEM": str(idx + 1),
                "NUMITEMS": str(len(items)),
            }
        pos = self._tsq_pos.get(qname, 0)
        if pos >= len(items):
            return RESP_ITEMERR, {}
        self._tsq_pos[qname] = pos + 1
        return RESP_NORMAL, {
            "INTO": items[pos],
            "ITEM": str(pos + 1),
            "NUMITEMS": str(len(items)),
        }

    def _tdq_op(self, cmd: str, args: dict[str, str]) -> tuple[int, dict[str, str]]:
        qname = ascii_upper(args.get("QUEUE", ""))
        if not qname:
            return RESP_QIDERR, {}
        if cmd == "WRITEQ TD":
            self.tdq.setdefault(qname, deque()).append(args.get("FROM", ""))
            return RESP_NORMAL, {}
        if cmd == "DELETEQ TD":
            if qname not in self.tdq:
                return RESP_QIDERR, {}
            del self.tdq[qname]
            return RESP_NORMAL, {}
        queue = self.tdq.get(qname)
        if queue is None:
            return RESP_QIDERR, {}
        if not queue:
            return RESP_QZERO, {}
        return RESP_NORMAL, {"INTO": queue.popleft()}

    # -- System inquiry & clock ----------------------------------------------

    def _system_op(self, cmd: str, args: dict[str, str]) -> tuple[int, dict[str, str]]:
        if cmd == "ASSIGN":
            return RESP_NORMAL, {
                "USERID": self.userid,
                "SYSID": self.sysid,
                "APPLID": self.applid,
                "FACILITY": self.termid,
                "NETNAME": "LUNETS01",
                "STARTCODE": "TD",
                "PROGRAM": self.current_program,
                "INVOKINGPROG": self.invoking_program,
                "TCTUALENG": "0",
                "CWALENG": "0",
            }
        if cmd == "ASKTIME":
            abstime = _abstime_from_dt(_resolve_cics_clock(self.current_date))
            return RESP_NORMAL, {"ABSTIME": str(abstime)}
        # FORMATTIME
        raw_abs = args.get("ABSTIME")
        if raw_abs:
            try:
                moment = _dt_from_abstime(int(raw_abs))
            except (ValueError, OverflowError):
                # Not a number, or a time no date can hold: the command's
                # ERROR condition, not a crash of the broker.
                return RESP_ERROR, {"ABSTIME": raw_abs}
        else:
            moment = _resolve_cics_clock(self.current_date)
        dsep = args.get("DATESEP", "")
        tsep = args.get("TIMESEP", "")
        julian = f"{moment.strftime('%y')}{moment.timetuple().tm_yday:03d}"
        return RESP_NORMAL, {
            "YYYYMMDD": f"{moment:%Y}{dsep}{moment:%m}{dsep}{moment:%d}",
            "MMDDYYYY": f"{moment:%m}{dsep}{moment:%d}{dsep}{moment:%Y}",
            "DDMMYYYY": f"{moment:%d}{dsep}{moment:%m}{dsep}{moment:%Y}",
            "YYMMDD": f"{moment:%y}{dsep}{moment:%m}{dsep}{moment:%d}",
            "MMDDYY": f"{moment:%m}{dsep}{moment:%d}{dsep}{moment:%y}",
            "DDMMYY": f"{moment:%d}{dsep}{moment:%m}{dsep}{moment:%y}",
            "YYDDD": julian,
            "TIME": f"{moment:%H}{tsep}{moment:%M}{tsep}{moment:%S}",
            "YEAR": f"{moment:%Y}",
            "MONTHOFYEAR": str(moment.month),
            "DAYOFMONTH": str(moment.day),
            "DAYOFWEEK": str((moment.weekday() + 1) % 7),
        }

    # -- File control via optional VsamStore ---------------------------------

    def _file_op(self, cmd: str, args: dict[str, str]) -> tuple[int, dict[str, str]]:
        if self.vsam_store is None:
            return RESP_FILENOTFOUND, {"ERROR": "no VsamStore attached to CicsSession"}
        cics_file = args.get("FILE", "").upper()
        target = self.file_to_dsname.get(cics_file, cics_file)
        if cics_file in self.file_key_names and not args.get("KEY_NAME"):
            args = {**args, "KEY_NAME": self.file_key_names[cics_file]}
        browse = cics_file or target
        if cmd in _BROWSE_COMMANDS:
            raw_reqid = args.get("REQID", "").strip()
            if raw_reqid:
                try:
                    reqid_num = int(raw_reqid)
                except ValueError:
                    return RESP_INVREQ, {}
                if reqid_num != 0:
                    # CICS keeps one browse of a file per REQID
                    browse = f"{browse}{_REQID_MARK}{reqid_num}"
        try:
            res = self._run_vsam_for_cics(cmd, target, args, browse)
        except KeyError:
            return RESP_FILENOTFOUND, {"FILE": cics_file}
        resp = (
            RESP_INVREQ
            if res is _INVALID_REQUEST
            else RESP_LENGERR
            if res is _TOO_LONG
            else _VSAM_TO_CICS_RESP.get(res.status, RESP_ERROR)
        )
        out: dict[str, str] = {"FILE_STATUS": res.status}
        if res.record is not None:
            out["INTO"] = res.record.decode("latin-1")
            out["RECORD_HEX"] = res.record.hex()
        if self.numrec is not None:
            out["NUMREC"] = str(self.numrec)
            self.numrec = None
        return resp, out

    def _run_vsam_for_cics(
        self, cmd: str, target: str, args: dict[str, str], browse: str
    ) -> Any:
        """Run file command `cmd` on store file `target` for CICS file
        `browse`: each CICS file has its own browse position, also where
        two (a base cluster and a path over it) share one store file."""
        assert self.vsam_store is not None
        store = self.vsam_store
        if cmd == "ENDBR":
            # Ends the browse and nothing else: the file stays open, and
            # with no browse to end the request is invalid (and opens
            # nothing).
            store._spec(target)  # an unknown file is still FILENOTFOUND
            if browse not in self._browsing:
                return _INVALID_REQUEST
            self._browsing.discard(browse)
            store.end_browse(target, browse=browse)
            return VsamResult("00")
        if target not in store._open_modes:
            store.open(target, "I-O")
        key_bytes = args.get("RIDFLD", "").encode("latin-1")
        key_name = args.get("KEY_NAME") or None
        if cmd == "READ":
            return self._read(target, key_bytes, key_name, args, browse)
        if cmd in ("WRITE", "REWRITE"):
            record = args.get("FROM", "").encode("latin-1")
            if len(record) > store._spec(target).record_length:
                return _TOO_LONG
            if cmd == "WRITE":
                return store.write(target, record)
            return self._rewrite(target, record, browse)
        if cmd == "DELETE":
            generic = _generic_length(args)
            if generic is not None and key_bytes:
                return self._delete_generic(target, key_bytes, key_name, generic)
            return self._delete(target, key_bytes, key_name, browse)
        if cmd in ("STARTBR", "RESETBR", "READNEXT", "READPREV"):
            return self._browse_command(cmd, target, key_bytes, key_name, args, browse)
        if cmd == "UNLOCK":
            self._held.pop(browse, None)
            return VsamResult("00")
        return _INVALID_REQUEST

    def _browse_command(
        self,
        cmd: str,
        target: str,
        key_bytes: bytes,
        key_name: str | None,
        args: dict[str, str],
        browse: str,
    ) -> Any:
        """STARTBR, READNEXT or READPREV: a second STARTBR with no ENDBR
        (RESP2 33), or a READNEXT / READPREV with no browse started (RESP2
        34), is an invalid request. RESETBR starts the browse again at a
        new key, as STARTBR would, and needs a browse begun (RESP2 35); a
        key it does not find leaves the browse for ENDBR to end."""
        if cmd == "RESETBR":
            if browse not in self._browsing:
                self.last_resp2 = 35
                return _INVALID_REQUEST
            self._browse_way.pop(browse, None)
            self._browsing.discard(browse)
            reset = self._start_browse(target, key_bytes, key_name, args, browse)
            self._browsing.add(browse)
            return reset
        if (cmd == "STARTBR") == (browse in self._browsing):
            self.last_resp2 = 33 if cmd == "STARTBR" else 34
            return _INVALID_REQUEST
        if cmd == "STARTBR":
            self._browse_way.pop(browse, None)
            return self._start_browse(target, key_bytes, key_name, args, browse)
        return self._browse_read(cmd, target, key_bytes, key_name, browse)

    def _browse_read(
        self,
        cmd: str,
        target: str,
        key_bytes: bytes,
        key_name: str | None,
        browse: str,
    ) -> Any:
        """READNEXT / READPREV in browse *browse*."""
        assert self.vsam_store is not None
        if cmd == "READNEXT" and self._moved(browse, key_bytes):
            # skip-sequential: the program changed RIDFLD during the
            # browse, so CICS goes on from the record at or after it
            moved = self.vsam_store.start(
                target, key_bytes, key_name=key_name, browse=browse
            )
            self._browse_way.pop(browse, None)
            if moved.status != "00":
                return VsamResult("10", message="no record at or after RIDFLD")
        result = self._read_on(target, 1 if cmd == "READNEXT" else -1, browse)
        if result.record is not None:
            self._browse_key[browse] = self.record_key(browse, result.record)
        return result

    def _delete(
        self, target: str, key: bytes, key_name: str | None, browse: str
    ) -> Any:
        """DELETE [RIDFLD]: with no RIDFLD, the record a READ UPDATE holds;
        with none held the request is invalid."""
        assert self.vsam_store is not None
        held = self._held.pop(browse, None)
        if key:
            return self.vsam_store.delete(target, key, key_name=key_name, browse=browse)
        if held is None:
            return _INVALID_REQUEST
        pk, generation = held
        if self.vsam_store.generation(target, pk) != generation:
            # deleted since, through this file or another over the store:
            # a new record with its key is not the one held
            return VsamResult("23", message="the held record was deleted")
        # the hold is the target, whatever a later plain READ moved to
        return self.vsam_store.delete(target, pk, key_name=None, browse=browse)

    def _read_on(self, target: str, way: int, browse: str) -> Any:
        """READNEXT (*way* 1) or READPREV (-1); a change of direction first
        turns the browse, so the record just read is read again."""
        assert self.vsam_store is not None
        store = self.vsam_store
        if self._browse_way.get(browse, way) != way:
            store.turn(target, browse=browse)
        self._browse_way[browse] = way
        if way > 0:
            return store.read_next(target, browse=browse)
        return store.read_previous(target, browse=browse)

    def _read(
        self,
        target: str,
        key: bytes,
        key_name: str | None,
        args: dict[str, str],
        browse: str,
    ) -> Any:
        """READ [GTEQ] [GENERIC KEYLENGTH(n)] [UPDATE]."""
        assert self.vsam_store is not None
        store = self.vsam_store
        result = store.read_key(
            target,
            key,
            key_name=key_name,
            browse=browse,
            gteq="GTEQ" in args,
            generic=_generic_length(args),
        )
        if "UPDATE" in args and result.record is not None:
            pk = store.key_of(target, result.record)
            if pk is not None:
                self._held[browse] = (pk, store.generation(target, pk))
        return result

    def _rewrite(self, target: str, record: bytes, browse: str) -> Any:
        """REWRITE: only of the record a READ UPDATE holds, and with its
        key unchanged; anything else is INVREQ, as under CICS."""
        assert self.vsam_store is not None
        store = self.vsam_store
        held = self._held.get(browse)
        if held is None or store.generation(target, held[0]) != held[1]:
            # none held, or the held record was deleted since (a new record
            # with its key is not it)
            return _INVALID_REQUEST
        spec = store._spec(target)
        if store.key_of(target, record.ljust(spec.record_length, b" ")) != held[0]:
            return _INVALID_REQUEST
        del self._held[browse]
        return store.rewrite(target, record)

    def record_key(self, cics_file: str, record: bytes) -> bytes | None:
        """The key of `record` as CICS file `cics_file` reads it: the
        alternate key of a file over a path, else the primary key."""
        store = self.vsam_store
        if store is None:
            return None
        name = cics_file.upper().split(_REQID_MARK, 1)[0]
        target = self.file_to_dsname.get(name, name)
        key_name = self.file_key_names.get(name)
        if key_name is None:
            return store.key_of(target, record)
        try:
            spec = store._spec(target).key_spec(key_name)
        except KeyError:
            return None
        return None if spec is None else spec.extract(record)

    def _start_browse(
        self,
        target: str,
        key: bytes,
        key_name: str | None,
        args: dict[str, str],
        browse: str,
    ) -> VsamResult:
        assert self.vsam_store is not None
        store = self.vsam_store
        op = "=" if args.get("EQUAL") else ">="
        started = store.start(
            target,
            key,
            op=op,
            key_name=key_name,
            browse=browse,
            generic=_generic_length(args),
        )
        if (
            started.status == "23"
            and op != "="
            and _all_high(key)
            and store.has_records(target)
        ):
            # A key of all X'FF' starts the browse at the end of a file
            # that has records, for a READPREV of the last one; an empty
            # file stays NOTFND.
            started = store.start_at_end(target, key_name=key_name, browse=browse)
        if started.status == "00":
            self._browsing.add(browse)
            self._browse_key[browse] = key
        return started

    def _moved(self, browse: str, given: bytes) -> bool:
        """The RIDFLD a READNEXT sends is not the key the browse last
        started at or read (the program moved a new key into it)."""
        last = self._browse_key.get(browse)
        if not given or last is None:
            return False
        # blank-padded to one width: a NUL is a byte of the key, not padding
        width = max(len(given), len(last))
        return given.ljust(width, b" ") != last.ljust(width, b" ")

    def _delete_generic(
        self, target: str, key: bytes, key_name: str | None, length: int
    ) -> VsamResult:
        """DELETE RIDFLD KEYLENGTH(n) GENERIC: every record whose key starts
        with the first *n* bytes; NUMREC says how many. None is NOTFND."""
        assert self.vsam_store is not None
        result, count = self.vsam_store.delete_generic(
            target, key, length, key_name=key_name
        )
        self.numrec = count
        return result


def _generic_length(args: Mapping[str, str]) -> int | None:
    """KEYLENGTH of a GENERIC request, else None (the whole key)."""
    if "GENERIC" not in args:
        return None
    try:
        return int(args.get("KEYLENGTH", ""))
    except ValueError:
        return len(args.get("RIDFLD", "")) or None


def _all_high(key: bytes) -> bool:
    return bool(key) and key.count(0xFF) == len(key)


class CicsBrokerHandler:
    """Phase 2 broker handler dispatching ``category="CICS"`` to :class:`CicsSession`."""

    def __init__(self, session: CicsSession) -> None:
        self.session = session

    def handle(self, request: BrokerRequest) -> BrokerResponse:
        cmd = request.fields.get("CMD") or request.key
        params = {k: v for k, v in request.fields.items() if k.upper() != "CMD"}
        resp, out = self.session.execute_command(cmd, params)
        resp2 = 0 if resp == RESP_NORMAL else self.session.last_resp2
        fields = {
            "EIBRESP": str(resp),
            "EIBRESP2": str(resp2),
            "EIBAID": self.session.eibaid,
            "EIBCALEN": str(self.session.eibcalen),
            "EIBTRNID": self.session.eibtrnid,
            "COMMAREA": self.session.commarea,
            **out,
        }
        return BrokerResponse(seq=request.seq, status=str(resp), fields=fields)


#: Executor callable for one CICS program step inside :class:`CicsChainRunner`.
ProgramExecutor = Callable[[str, CicsSession, BrokerHandler], None]


class CicsChainRunner:
    """Runs a scripted multi-turn user scenario across chained CICS programs."""

    def __init__(
        self,
        session: CicsSession,
        executor: ProgramExecutor,
        *,
        max_hops_per_turn: int = 16,
    ) -> None:
        self.session = session
        self.executor = executor
        self.max_hops_per_turn = max_hops_per_turn
        #: The programs the running turn has run, LINKed ones included.
        self._programs: list[str] = []

    def run(
        self,
        initial_transid: str,
        turns: Sequence[CicsUserTurn],
        *,
        initial_commarea: str = "",
    ) -> CicsChainResult:
        recorder = RecordingBrokerHandler(CicsBrokerHandler(self.session))
        self.session.commarea = initial_commarea
        self.session.eibtrnid = initial_transid.upper()
        self.session._link_runner = lambda prog: self._run_linked(prog, recorder)
        transcripts: list[CicsTurnTranscript] = []
        next_transid: str | None = initial_transid.upper()
        abend_code: str | None = None
        try:
            for idx, turn in enumerate(turns, start=1):
                if next_transid is None and not turn.transid:
                    break
                active_tid = (turn.transid or next_transid or "").upper()
                self.session.set_turn_input(turn)
                self.session.eibtrnid = active_tid
                transcript, next_transid, abend_code = self._run_turn(
                    idx, active_tid, turn, recorder
                )
                transcripts.append(transcript)
                if abend_code is not None:
                    break
        finally:
            self.session._link_runner = None
        return CicsChainResult(
            turns=tuple(transcripts),
            final_commarea=self.session.commarea,
            final_transid=next_transid,
            abend_code=abend_code,
            recorded_events=tuple(recorder.events),
        )

    def _run_linked(self, program: str, broker: BrokerHandler) -> None:
        """Run a LINKed program: it is one of the programs the turn ran."""
        self._programs.append(program)
        self.executor(program, self.session, broker)

    def _run_turn(
        self,
        turn_index: int,
        transid: str,
        turn: CicsUserTurn,
        broker: BrokerHandler,
    ) -> tuple[CicsTurnTranscript, str | None, str | None]:
        program = self.session.resolve_transid(transid)
        if program is None:
            unknown_abend = "ATNI"
            return (
                CicsTurnTranscript(
                    turn_index=turn_index,
                    transid=transid,
                    programs=(),
                    aid=turn.aid.upper(),
                    inputs=dict(turn.inputs),
                    screens=(),
                    transitions=(),
                    abend_code=unknown_abend,
                ),
                None,
                unknown_abend,
            )
        programs: list[str] = []
        self._programs = programs
        transitions: list[CicsTransition] = []
        screen_start = len(self.session.screens)
        next_transid: str | None = None
        abend_code: str | None = None
        current_prog: str | None = program
        hops = 0
        # A task's first program was started by no program.
        self.session.invoking_program = ""
        # Browses belong to the task that started them.
        self.session.end_browses()
        self.session._task_ended = False
        while current_prog is not None and hops < self.max_hops_per_turn:
            hops += 1
            programs.append(current_prog)
            self.session.current_program = current_prog
            self.session.clear_pending_transition()
            self.executor(current_prog, self.session, broker)
            tr = self.session.take_pending_transition()
            if tr is None:
                break
            transitions.append(tr)
            if tr.kind == "XCTL" and tr.to_program:
                if hops >= self.max_hops_per_turn:
                    # The limit stops a transfer that was still to run:
                    # the turn did not end, so it is not reported as a
                    # RETURN with no next transaction.
                    abend_code = HOP_LIMIT_ABEND
                    break
                # ASSIGN INVOKINGPROG names the program that XCTLed.
                self.session.invoking_program = tr.from_program or ""
                current_prog = tr.to_program
                continue
            if tr.kind == "RETURN":
                next_transid = tr.transid
                break
            if tr.kind == "ABEND":
                abend_code = tr.abend_code or "LUAB"
                break
            break
        # The task is over: an abend backs out its unit of work, any other
        # end commits it (skipped if ABEND or top-level RETURN already did).
        if not self.session._task_ended:
            if abend_code is not None:
                self.session.backout()
            else:
                self.session.commit()
        turn_screens = tuple(self.session.screens[screen_start:])
        return (
            CicsTurnTranscript(
                turn_index=turn_index,
                transid=transid,
                programs=tuple(programs),
                aid=turn.aid.upper(),
                inputs=dict(turn.inputs),
                screens=turn_screens,
                transitions=tuple(transitions),
                abend_code=abend_code,
            ),
            next_transid,
            abend_code,
        )
