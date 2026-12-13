"""`CicsTask` (`lucille.mock.runtime.cics_wire`): the session's side of a
compiled program's EXEC CICS commands, driven here without a compiler."""

import struct
from datetime import datetime
from pathlib import Path

import pytest

from lucille.mock.runtime.broker import BrokerRequest
from lucille.mock.runtime.cics_session import CicsSession, CicsUserTurn
from lucille.mock.runtime.cics_wire import GET_CHUNK, CicsJournal, CicsTask, _map_area
from lucille.mock.runtime.vsam_store import VsamFileSpec, VsamKeySpec, VsamStore

EXAMPLE = Path(__file__).parents[3] / "examples" / "mock" / "screens"
#: SIGNMAPI / SIGNMAPO as BANKSET.cpy lays them out.
SIGN_IN = [("USERIDL", 12, 2), ("USERIDI", 15, 8), ("PASSWDL", 23, 2)]
SIGN_IN += [("PASSWDI", 26, 8), ("MSGL", 34, 2), ("MSGI", 37, 40)]
SIGN_OUT = [("USERIDO", 15, 8), ("PASSWDO", 26, 8), ("MSGO", 37, 40)]
LAYOUTS = {"SIGNMAPI": SIGN_IN, "SIGNMAPO": SIGN_OUT}


class Wire:
    """Sends what the spliced program would."""

    def __init__(self, session: CicsSession | None = None, **options):
        self.session = session or CicsSession()
        self.journal = CicsJournal()
        self.task = CicsTask(
            self.session, "prog", self.journal, layout=LAYOUTS.get, **options
        )
        self.seq = 0

    def send(self, key: str, **fields: str):
        self.seq += 1
        fields = {name.rstrip("_"): value for name, value in fields.items()}
        return self.task.handle(BrokerRequest(self.seq, "CICS", key, fields))

    def put(self, name: str, data: bytes):
        return self.send("PUT", N=name, X=data.hex())

    def command(self, verb: str, **fields: str) -> int:
        return int(self.send(verb, LINE="7", **fields).status)

    def get(self, name: str, limit: int = 100) -> bytes:
        answer = self.send("GET", N=name, O="0", M=str(limit))
        assert answer.status == "0"
        return bytes.fromhex(answer.fields["X"])[: int(answer.fields["T"])]

    def number(self, name: str) -> int | None:
        answer = self.send("GETN", N=name)
        return int(answer.fields["V"]) if answer.status == "0" else None


@pytest.fixture
def bank() -> Wire:
    session = CicsSession()
    session.load_bms(EXAMPLE / "bms" / "BANKSET.bms")
    store = VsamStore()
    store.define_file(VsamFileSpec("USERS", 36, VsamKeySpec("PRIMARY", 0, 8)))
    store.stage_records(
        "USERS", [b"ALICE   SESAME  Alice Martin        ", b"BOB".ljust(36)]
    )
    session.vsam_store = store
    return Wire(session)


def test_a_task_starts_with_the_key_and_the_commarea():
    wire = Wire()
    wire.session.commarea = "ALICE"
    wire.session.eibaid = "DFHPF3"
    wire.session.eibtrnid = "SGON"
    wire.session.clock = lambda: datetime(2026, 1, 15, 10, 30, 0)

    assert wire.send("TASK").status == "0"

    assert wire.get("EIBAID") == b"3"
    assert wire.get("EIBTRNID", 4) == b"SGON"
    assert wire.get("COMMAREA") == b"ALICE"
    assert wire.number("EIBCALEN") == 5
    assert wire.number("EIBDATE") == 126015
    assert wire.number("EIBTIME") == 103000
    assert wire.number("NOTHING") is None
    assert wire.send("GET", N="NOTHING").status == "1"
    assert wire.send("GET", N="EIBAID", O="x").status == "1"


def test_send_map_shows_the_fields_and_receive_map_fills_the_area(bank: Wire):
    area = bytearray(77)
    area[37:51] = b"Wrong password"
    bank.put("FROM", bytes(area))
    resp = bank.command(
        "SEND", MAP="SIGNMAP", MAPSET="BANKSET", ERASE="1", **{"FROM@": "signmapo"}
    )
    assert resp == 0
    screen = bank.session.screens[-1]
    assert screen.map_name == "SIGNMAP"
    assert screen.fields["MSGO"] == "Wrong password"
    # A field of LOW-VALUES is not sent.
    assert "USERIDO" not in screen.fields

    bank.session.set_turn_input(CicsUserTurn("DFHENTER", {"USERID": "ALICE"}))
    resp = bank.command(
        "RECEIVE", MAP="SIGNMAP", MAPSET="BANKSET", **{"INTO@": "SIGNMAPI"}
    )
    assert resp == 0
    received = bank.get("INTO")
    assert received[15:23] == b"ALICE   "
    assert struct.unpack(">h", received[12:14]) == (5,)
    assert received[26:34] == bytes(8)
    assert bank.journal.problems == []
    assert bank.journal.commands == [("PROG", 7, "SEND", 0), ("PROG", 7, "RECEIVE", 0)]


def test_a_map_area_that_is_no_group_is_a_problem(bank: Wire):
    bank.put("FROM", b"x")
    assert bank.command("SEND", MAP="SIGNMAP", **{"FROM@": "WS-TEXT"}) != 0
    bank.session.set_turn_input(CicsUserTurn("DFHENTER", {"USERID": "ALICE"}))
    assert bank.command("RECEIVE", MAP="SIGNMAP", MAPSET="BANKSET") != 0
    assert bank.command("RECEIVE") != 0
    text = "\n".join(bank.journal.problems)
    assert "SEND MAP FROM(WS-TEXT)" in text
    assert "RECEIVE MAP INTO(?)" in text
    assert "RECEIVE with no MAP is not emulated" in text


def test_send_text_shows_the_text():
    wire = Wire()
    wire.put("FROM", b"Goodbye\x00\x00 and more")
    assert wire.command("SEND", TEXT="1", ERASE="1", LENGTH="9") == 0
    assert wire.session.screens[-1].grid[0].rstrip() == "Goodbye"


def test_program_control_hands_the_commarea_on():
    wire = Wire()
    wire.session.commarea = "OLD"
    wire.put("COMMAREA", b"ALICE   ")
    assert wire.command("XCTL", PROGRAM="bankmenu", LENGTH="5") == 0
    moved = wire.session.pending_transition
    assert (moved.kind, moved.to_program) == ("XCTL", "BANKMENU")
    assert wire.session.commarea == "ALICE"

    # With no COMMAREA the next program gets none.
    wire = Wire(wire.session)
    assert wire.command("RETURN", TRANSID="MENU") == 0
    assert wire.session.pending_transition.transid == "MENU"
    assert wire.session.commarea == ""

    wire = Wire(wire.session)
    assert wire.command("ABEND", ABCODE="BANK") == 0
    assert wire.session.pending_transition.abend_code == "BANK"
    assert wire.command("SYNCPOINT", ROLLBACK="1") == 0


def test_file_commands_read_the_scenario_files(bank: Wire):
    bank.put("RIDFLD", b"ALICE   ")
    assert bank.command("READ", FILE="USERS", RESP="1", HANDLED="1") == 0
    assert bank.get("INTO").startswith(b"ALICE   SESAME  Alice Martin")
    assert bank.number("LENGTH") == 36

    bank.put("RIDFLD", b"CAROL   ")
    assert bank.command("READ", FILE="USERS", HANDLED="1") == 13
    assert bank.journal.problems == []

    bank.put("RIDFLD", bytes(8))
    assert bank.command("STARTBR", FILE="USERS", HANDLED="1") == 0
    assert bank.command("READNEXT", FILE="USERS", HANDLED="1") == 0
    assert bank.get("RIDFLD") == b"ALICE   "
    assert bank.command("ENDBR", FILE="USERS", HANDLED="1") == 0


def test_a_failure_the_program_does_not_handle_is_a_problem(bank: Wire):
    bank.put("RIDFLD", b"CAROL   ")
    assert bank.command("READ", FILE="USERS") == 13
    assert "READ ended with RESP 13" in bank.journal.problems[0]


def test_a_file_the_scenario_does_not_give_is_a_problem():
    wire = Wire()
    wire.put("RIDFLD", b"ALICE   ")
    assert wire.command("READ", DATASET="USERS", HANDLED="1") != 0
    assert "the scenario gives no FILE USERS" in wire.journal.problems[0]


def test_queues_and_containers_keep_what_was_written():
    wire = Wire()
    wire.put("FROM", b"first row")
    assert wire.command("WRITEQ", TS="1", QUEUE="NOTES") == 0
    assert wire.number("ITEM") == 1
    assert wire.command("READQ", TS="1", QUEUE="NOTES", ITEM="1") == 0
    assert wire.get("INTO") == b"first row"
    assert wire.number("LENGTH") == 9
    assert wire.command("READQ", TS="1", QUEUE="NOTES", ITEM="9", HANDLED="1") != 0
    assert wire.command("DELETEQ", TS="1", QUEUE="NOTES") == 0

    wire.put("FROM", b"payload")
    assert wire.command("PUT", CONTAINER="BOX", CHANNEL="CH", FLENGTH="7") == 0
    assert wire.command("GET", CONTAINER="BOX", CHANNEL="CH") == 0
    assert wire.get("INTO") == b"payload"
    assert wire.number("FLENGTH") == 7


def test_system_commands_answer_from_the_session():
    wire = Wire()
    assert wire.command("ASKTIME", **{"ABSTIME@": "WS-TIME"}) == 0
    stamp = wire.number("ABSTIME")
    assert stamp is not None
    resp = wire.command(
        "FORMATTIME",
        ABSTIME=str(stamp),
        DATESEP="1",
        TIMESEP="-",
        **{"ABSTIME@": "WS-TIME", "MMDDYYYY@": "WS-DATE", "TIME@": "WS-CLOCK"},
    )
    assert resp == 0
    assert wire.get("MMDDYYYY", 10).count(b"/") == 2
    assert wire.get("TIME", 8).count(b"-") == 2
    assert wire.command("ASSIGN", **{"NOSUCH@": "WS-X"}, HANDLED="1") != 0
    assert "EXEC CICS ASSIGN NOSUCH is not emulated" in wire.journal.problems[0]


def test_what_is_only_set_up_is_accepted_and_the_rest_is_a_problem():
    wire = Wire(program_known=lambda name: name == "BANKMENU")
    assert wire.command("HANDLE", ABEND="1") == 0
    assert wire.command("INQUIRE", PROGRAM="BANKMENU") == 0
    assert wire.command("INQUIRE", PROGRAM="NOWHERE", HANDLED="1") == 27
    assert wire.journal.problems == []
    assert wire.command("START", TRANSID="X", HANDLED="1") != 0
    assert wire.journal.problems == ["PROG line 7: EXEC CICS START is not emulated"]
    wire.put("COMMAREA", b"x")
    assert wire.command("LINK", PROGRAM="BANKMENU", HANDLED="1") != 0
    assert wire.journal.problems[-1] == "PROG line 7: EXEC CICS LINK is not emulated"
    wire.journal.problems.pop()
    # The same problem is kept once.
    wire.command("START", TRANSID="X", HANDLED="1")
    assert len(wire.journal.problems) == 1
    # A request that is no command and has no line is run as one, at line 0.
    assert wire.send("WAIT", HANDLED="1").status != "0"
    assert "PROG line 0: EXEC CICS WAIT" in wire.journal.problems[-1]


def test_a_long_operand_arrives_in_pieces_and_leaves_in_chunks():
    wire = Wire()
    data = bytes(range(256)) * 6
    wire.put("COMMAREA", data[:1000])
    wire.put("COMMAREA", data[1000:])
    wire.send("PUT", N="COMMAREA", X="zz")
    assert wire.command("RETURN", TRANSID="MENU") == 0
    assert wire.session.commarea.encode("latin-1") == data

    wire.send("TASK")
    first = wire.send("GET", N="COMMAREA", O="0", M="2000")
    assert first.fields["T"] == str(len(data))
    assert len(first.fields["X"]) == GET_CHUNK * 2
    second = wire.send("GET", N="COMMAREA", O=str(GET_CHUNK), M="2000")
    whole = bytes.fromhex(first.fields["X"]) + bytes.fromhex(second.fields["X"])
    assert whole[: len(data)] == data
    # An item shorter than the value takes its first bytes; a padded one
    # is filled with spaces.
    assert wire.get("COMMAREA", 4) == data[:4]
    assert wire.get("EIBTRMID", 6) == b"T001  "


def test_map_area_leaves_an_empty_field_as_low_values():
    area = _map_area(SIGN_IN, {"USERIDI": "TOOLONGNAME", "PASSWDI": ""})
    assert area[15:23] == b"TOOLONGN"
    assert struct.unpack(">h", area[12:14]) == (8,)
    assert area[23:34] == bytes(11)
    assert _map_area([], {}) == b""


def test_an_abend_a_handler_would_take_is_a_problem():
    wire = Wire()
    assert wire.command("HANDLE", ABEND="1", CANCEL="1") == 0
    assert wire.command("ABEND", ABCODE="A001") == 0
    assert wire.journal.problems == []

    wire = Wire(wire.session)
    assert wire.command("HANDLE", ABEND="1", **{"LABEL@": "ERR-PARA"}) == 0
    assert wire.command("ABEND", ABCODE="A002") == 0
    assert "ABEND with a HANDLE ABEND in effect" in wire.journal.problems[0]
    assert wire.session.pending_transition.abend_code == "A002"


def test_a_file_the_scenario_does_not_give_is_a_problem_beside_one_it_gives(
    bank: Wire,
):
    bank.put("RIDFLD", b"ALICE   ")
    assert bank.command("READ", FILE="OTHER", HANDLED="1") == 12
    assert "the scenario gives no FILE OTHER" in bank.journal.problems[0]


RECOVERABLE_CSD = """\
DEFINE FILE(USERS) GROUP(BANK) DSNAME(USERS) RECOVERY(BACKOUTONLY)
DEFINE TDQUEUE(LOGQ) GROUP(BANK) RECOVSTATUS(LOGICAL)
DEFINE TSMODEL(SAVED) GROUP(BANK) PREFIX(SAV+) RECOVERY(YES)
"""


@pytest.fixture
def recoverable(bank: Wire) -> Wire:
    bank.session.load_csd(RECOVERABLE_CSD)
    return bank


def _write_carol(wire: Wire) -> None:
    wire.put("RIDFLD", b"CAROL   ")
    wire.put("FROM", b"CAROL   OPEN    Carol Roy".ljust(36))
    assert wire.command("WRITE", FILE="USERS", HANDLED="1") == 0


def _users(wire: Wire) -> list[bytes]:
    store = wire.session.vsam_store
    assert store is not None
    return [record[:8] for record in store.unload_records("USERS")]


def test_a_rollback_backs_out_a_recoverable_file(recoverable: Wire):
    _write_carol(recoverable)
    recoverable.put("RIDFLD", b"ALICE   ")
    assert recoverable.command("DELETE", FILE="USERS", HANDLED="1") == 0
    assert recoverable.command("SYNCPOINT", ROLLBACK="1") == 0
    assert _users(recoverable) == [b"ALICE   ", b"BOB     "]
    assert recoverable.journal.problems == []


def test_a_syncpoint_commits_what_came_before(recoverable: Wire):
    _write_carol(recoverable)
    assert recoverable.command("SYNCPOINT") == 0
    assert recoverable.command("SYNCPOINT", ROLLBACK="1") == 0
    assert _users(recoverable) == [b"ALICE   ", b"BOB     ", b"CAROL   "]


def test_a_file_with_no_recovery_keeps_its_change_as_cics_does(bank: Wire):
    # RECOVERY(NONE) is CICS's default, and CardDemo's.
    _write_carol(bank)
    assert bank.command("SYNCPOINT", ROLLBACK="1") == 0
    assert _users(bank) == [b"ALICE   ", b"BOB     ", b"CAROL   "]
    assert bank.journal.problems == []


def test_an_abend_backs_out_the_unit_of_work(recoverable: Wire):
    _write_carol(recoverable)
    recoverable.command("ABEND", ABCODE="ABCD")
    assert _users(recoverable) == [b"ALICE   ", b"BOB     "]
    assert recoverable.journal.problems == []


def test_a_rollback_keeps_a_container_as_cics_does(bank: Wire):
    bank.put("FROM", b"hello")
    assert bank.command("PUT", CONTAINER="BOX", HANDLED="1") == 0
    assert bank.command("DELETE", CONTAINER="BOX", HANDLED="1") == 0
    assert bank.command("SYNCPOINT", ROLLBACK="1") == 0
    assert bank.journal.problems == []


def test_a_rollback_puts_back_what_a_recoverable_td_read_took(recoverable: Wire):
    recoverable.put("FROM", b"line one")
    assert recoverable.command("WRITEQ", TD="1", QUEUE="LOGQ", HANDLED="1") == 0
    assert recoverable.command("SYNCPOINT") == 0
    assert recoverable.command("READQ", TD="1", QUEUE="LOGQ", HANDLED="1") == 0
    assert recoverable.command("SYNCPOINT", ROLLBACK="1") == 0
    assert list(recoverable.session.tdq["LOGQ"]) == ["line one"]


def test_a_recoverable_ts_queue_is_put_back_and_a_new_one_removed(
    recoverable: Wire,
):
    recoverable.put("FROM", b"kept")
    assert recoverable.command("WRITEQ", TS="1", QUEUE="SAVE1", HANDLED="1") == 0
    recoverable.put("FROM", b"scratch")
    assert recoverable.command("WRITEQ", TS="1", QUEUE="TEMP", HANDLED="1") == 0
    assert recoverable.session.backout() == ["TS queue SAVE1"]
    assert "SAVE1" not in recoverable.session.tsq
    assert recoverable.session.tsq["TEMP"] == ["scratch"]


def test_a_path_over_a_recoverable_file_backs_out_its_base(recoverable: Wire):
    session = recoverable.session
    session.file_to_dsname.update({"USERS": "USERS", "USERAIX": "USERS"})
    recoverable.put("FROM", b"DAVE    OPEN    Dave".ljust(36))
    assert recoverable.command("WRITE", FILE="USERAIX", HANDLED="1") == 0
    assert session.backout() == ["file USERS"]
    assert _users(recoverable) == [b"ALICE   ", b"BOB     "]


def test_a_return_of_the_task_commits(recoverable: Wire):
    _write_carol(recoverable)
    assert recoverable.command("RETURN") == 0
    assert recoverable.session.backout() == []


def test_a_reply_is_never_longer_than_an_operand(bank: Wire):
    bank.send("TASK")
    answer = bank.send("GET", N="EIBTRMID", O="0", M="999999999")
    assert int(answer.fields["T"]) <= 32767


def test_a_popped_abend_handler_is_in_effect_again(bank: Wire):
    assert bank.command("HANDLE", ABEND="1", LABEL="1") == 0
    assert bank.command("PUSH", HANDLE="1") == 0
    assert bank.command("HANDLE", ABEND="1", CANCEL="1") == 0
    assert bank.command("POP", HANDLE="1") == 0
    bank.command("ABEND", ABCODE="ABCD")
    assert "ABEND with a HANDLE ABEND in effect" in bank.journal.problems[0]


def test_a_pushed_abend_handler_is_set_aside(bank: Wire):
    assert bank.command("HANDLE", ABEND="1", LABEL="1") == 0
    assert bank.command("PUSH", HANDLE="1") == 0
    bank.command("ABEND", ABCODE="ABCD")
    assert bank.journal.problems == []


def test_no_more_than_an_operand_is_kept_whatever_is_sent(bank: Wire):
    for _ in range(40):
        bank.put("FROM", b"x" * 1000)
    assert len(bank.task._pending_bytes["FROM"]) == 32000
    assert "more than 32,767 bytes were sent" in bank.journal.problems[0]


def test_a_separator_held_in_a_data_item_is_read_not_written():
    wire = Wire()
    wire.put("DATESEP", b"-")
    resp = wire.command(
        "FORMATTIME",
        ABSTIME="0",
        **{"DATESEP@": "WS-SEP", "YYYYMMDD@": "WS-DATE", "ABSTIME@": "WS-ABS"},
    )
    assert resp == 0
    assert wire.get("YYYYMMDD", 10).count(b"-") == 2
    assert wire.journal.problems == []


def test_an_operand_too_long_for_the_wire_is_a_problem():
    wire = Wire()
    assert wire.send("PUT", N="FROM", L="1").status == "0"
    assert (
        "the FROM operand of a command is longer than 32,767 bytes"
        in (wire.journal.problems[0])
    )


def test_a_commarea_never_taken_by_a_program_with_no_command_is_a_problem():
    wire = Wire()
    wire.session.commarea = "ALICE"
    wire.send("TASK")
    assert wire.journal.problems == []
    wire.task.ended()
    assert "started with a COMMAREA of 5 bytes" in wire.journal.problems[0]


def test_a_commarea_the_program_cannot_receive_is_a_problem():
    wire = Wire()
    wire.session.commarea = "ALICE"
    wire.send("TASK")
    wire.number("EIBCALEN")
    assert wire.command("RETURN") == 0
    assert (
        "started with a COMMAREA of 5 bytes but declares no DFHCOMMAREA"
        in (wire.journal.problems[0])
    )

    taken = Wire()
    taken.session.commarea = "ALICE"
    taken.send("TASK")
    taken.get("COMMAREA")
    assert taken.command("RETURN") == 0
    assert taken.journal.problems == []


def test_send_text_wraps_and_overlays_until_erased():
    wire = Wire()
    wire.put("FROM", b"A" * 80 + b"second row")
    assert wire.command("SEND", TEXT="1") == 0
    first = wire.session.screens[-1]
    assert first.grid[:2] == ("A" * 80, "second row".ljust(80))

    wire.put("FROM", b"B\x00C")
    assert wire.command("SEND", TEXT="1") == 0
    overlay = wire.session.screens[-1]
    assert overlay.grid[:2] == ("B C" + "A" * 77, first.grid[1])
    assert first.grid[0] == "A" * 80  # Earlier screens remain in the transcript.

    wire.put("FROM", b"clear")
    assert wire.command("SEND", TEXT="1", ERASE="1") == 0
    assert wire.session.screens[-1].grid == ("clear".ljust(80),) + (" " * 80,) * 23


@pytest.mark.parametrize(
    ("separator", "expected"),
    [
        ({}, (b"02292024", b"29022024", b"240229")),
        ({"DATESEP": "-"}, (b"02-29-2024", b"29-02-2024", b"24-02-29")),
    ],
)
def test_formattime_returns_each_new_date_order_on_leap_day(separator, expected):
    wire = Wire(CicsSession(current_date="2024-02-29"))
    assert wire.command("ASKTIME", **{"ABSTIME@": "WS-NOW"}) == 0
    # ABSTIME should still win even if the session clock has moved on.
    stamp = wire.number("ABSTIME")
    assert stamp is not None
    wire.session.current_date = "2024-03-01"

    options = ("MMDDYYYY", "DDMMYYYY", "YYMMDD")
    outputs = {f"{option}@": f"WS-{option}" for option in options}
    assert wire.command("FORMATTIME", ABSTIME=str(stamp), **separator, **outputs) == 0
    assert (
        tuple(
            wire.get(option, len(value))
            for option, value in zip(options, expected, strict=True)
        )
        == expected
    )
    assert wire.journal.problems == []


def test_file_writes_preserve_binary_records_and_report_duplicate_keys(bank: Wire):
    record = b"CAROL   " + bytes(range(28))
    key = record[:8]
    options = {"FILE": "USERS", "HANDLED": "1"}

    bank.put("FROM", record + b"outside the record")
    assert bank.command("WRITE", LENGTH="36", **options) == 0

    bank.put("FROM", key + b"x" * 28)
    assert bank.command("WRITE", **options) == 14  # DUPREC
    bank.put("RIDFLD", key)
    assert bank.command("READ", UPDATE="1", **options) == 0
    assert bank.get("INTO", 36) == record

    replacement = key + b"\xff" * 28
    bank.put("FROM", replacement)
    assert bank.command("REWRITE", **options) == 0
    bank.put("RIDFLD", key)
    assert bank.command("READ", **options) == 0
    assert bank.get("INTO", 36) == replacement
    assert bank.journal.problems == []


def test_an_abend_backs_out_a_delete_that_said_dupkey(tmp_path: Path):
    # A DELETE by a non-unique alternate key that answers DUPKEY did delete,
    # so a backout of a recoverable file puts the record back.
    from lucille.mock.dsl.screen_script import parse_screens
    from lucille.mock.engine.screen_chain import build_session
    from tests.mock.unit.test_screen_testdata import SCENARIO, _path_folder

    base = _path_folder(tmp_path)
    (base / "data" / "APP.ACCT.PS").write_bytes(
        b"000001A..........000002C..........000003C.........."
    )
    csd = (base / "app.csd").read_text()
    (base / "app.csd").write_text(
        csd.replace(
            "DSNAME(APP.ACCT.KSDS)", "DSNAME(APP.ACCT.KSDS) RECOVERY(BACKOUTONLY)"
        )
    )
    session, problems = build_session(parse_screens(SCENARIO), base)
    assert problems == []
    wire = Wire(session)
    wire.put("RIDFLD", b"C")
    assert wire.command("DELETE", FILE="ACCTAIX", HANDLED="1") == 15
    wire.command("ABEND", ABCODE="ABCD")
    resp, _ = session.execute_command("READ", {"FILE": "ACCTS", "RIDFLD": "000002"})
    assert resp == 0


# -- LINK -------------------------------------------------------------------


def _linking(callee) -> Wire:
    """A caller whose session runs `callee(wire)` as the LINKed program."""
    caller = Wire()
    caller.session.commarea = "CALLER-OWN"

    def run(program: str) -> None:
        callee(Wire(caller.session), program)

    caller.session._link_runner = run
    return caller


def test_a_linked_program_changes_the_callers_commarea():
    seen: dict[str, object] = {}

    def callee(wire: Wire, program: str) -> None:
        wire.send("TASK")
        seen["program"] = program
        seen["commarea"] = wire.get("COMMAREA")
        seen["linked"] = wire.number("LINKED")
        # Its DFHCOMMAREA is longer than what was passed: only that much
        # goes back.
        wire.put("LINKAREA", b"DONE!-EXTRA")
        assert wire.command("RETURN") == 0

    caller = _linking(callee)
    caller.put("COMMAREA", b"HELLO")
    assert caller.command("LINK", PROGRAM="sub") == 0
    assert seen == {"program": "SUB", "commarea": b"HELLO", "linked": 1}
    assert caller.get("COMMAREA") == b"DONE!"
    # The caller's own COMMAREA and level are as they were.
    assert caller.session.commarea == "CALLER-OWN"
    assert caller.session.link_depth == 0
    assert caller.session.pending_transition is None
    assert caller.journal.problems == []


def test_a_task_at_its_first_level_is_not_linked():
    wire = Wire()
    wire.send("TASK")
    assert wire.number("LINKED") == 0


def test_a_linked_program_that_sends_nothing_back_leaves_the_commarea():
    def callee(wire: Wire, _program: str) -> None:
        wire.send("TASK")
        assert wire.command("RETURN") == 0

    caller = _linking(callee)
    caller.put("COMMAREA", b"HELLO")
    assert caller.command("LINK", PROGRAM="SUB") == 0
    assert caller.get("COMMAREA") == b"HELLO"


def test_return_transid_or_commarea_at_a_linked_level_is_invreq():
    answers: list[int] = []

    def callee(wire: Wire, _program: str) -> None:
        wire.send("TASK")
        answers.append(wire.command("RETURN", TRANSID="MENU", HANDLED="1"))
        wire.put("COMMAREA", b"x")
        answers.append(wire.command("RETURN", HANDLED="1"))
        answers.append(wire.command("RETURN"))

    caller = _linking(callee)
    assert caller.command("LINK", PROGRAM="SUB") == 0
    assert answers == [16, 16, 0]


def test_an_unknown_program_is_pgmiderr():
    wire = Wire(program_known=lambda name: False)
    wire.session._link_runner = lambda program: None
    assert wire.command("LINK", PROGRAM="NOWHERE", HANDLED="1") == 27


def test_a_linked_abend_ends_the_whole_task_and_backs_out():
    from lucille.mock.runtime.cics_wire import TaskAbended

    def callee(wire: Wire, _program: str) -> None:
        wire.send("TASK")
        wire.put("FROM", b"logged")
        assert wire.command("WRITEQ", TD="1", QUEUE="LOGQ", HANDLED="1") == 0
        wire.command("ABEND", ABCODE="SUBX")

    caller = _linking(callee)
    caller.session.load_csd("DEFINE TDQUEUE(LOGQ) GROUP(G) RECOVSTATUS(LOGICAL)\n")
    assert caller.command("HANDLE", ABEND="1", LABEL="1") == 0
    with pytest.raises(TaskAbended):
        caller.command("LINK", PROGRAM="SUB")
    assert caller.session.pending_transition.abend_code == "SUBX"
    assert "LOGQ" not in caller.session.tdq
    assert "abended with a HANDLE ABEND in effect" in caller.journal.problems[0]


def test_a_linked_level_that_xctls_with_a_commarea_is_a_problem():
    def first(wire: Wire, program: str) -> None:
        wire.send("TASK")
        if program == "SUB":
            assert wire.command("XCTL", PROGRAM="NEXT") == 0
        else:
            wire.put("LINKAREA", b"CHANGED")
            assert wire.command("RETURN") == 0

    caller = _linking(first)
    caller.put("COMMAREA", b"HELLO")
    assert caller.command("LINK", PROGRAM="SUB") == 0
    assert caller.get("COMMAREA") == b"HELLO"
    assert "XCTLed on" in caller.journal.problems[0]


# -- CodeRabbit round 1 on PR 125 ---------------------------------------------


def test_a_queue_a_backout_removes_is_read_from_its_start_again(recoverable: Wire):
    recoverable.put("FROM", b"one")
    assert recoverable.command("WRITEQ", TS="1", QUEUE="SAVE1", HANDLED="1") == 0
    assert recoverable.command("READQ", TS="1", QUEUE="SAVE1", NEXT="1") == 0
    recoverable.session.backout()
    recoverable.put("FROM", b"two")
    assert recoverable.command("WRITEQ", TS="1", QUEUE="SAVE1", HANDLED="1") == 0
    assert recoverable.command("READQ", TS="1", QUEUE="SAVE1", NEXT="1") == 0
    assert recoverable.get("INTO", 3) == b"two"


def test_the_caller_keeps_its_channel_after_a_link():
    def callee(wire: Wire, _program: str) -> None:
        wire.send("TASK")
        wire.put("FROM", b"from sub")
        assert wire.command("PUT", CONTAINER="OUT", FLENGTH="8") == 0
        assert wire.command("RETURN") == 0

    caller = _linking(callee)
    caller.session.current_channel = "MINE"
    assert caller.command("LINK", PROGRAM="SUB", CHANNEL="PASSED") == 0
    assert caller.session.current_channel == "MINE"
    # What the linked program put in the passed channel stays there.
    assert caller.command("GET", CONTAINER="OUT", CHANNEL="PASSED") == 0
    assert caller.get("INTO", 8) == b"from sub"


def test_a_linked_program_that_ends_without_return_is_a_problem():
    def callee(wire: Wire, _program: str) -> None:
        wire.send("TASK")  # then GOBACK: no EXEC CICS RETURN

    caller = _linking(callee)
    caller.put("COMMAREA", b"HELLO")
    assert caller.command("LINK", PROGRAM="SUB") == 0
    assert caller.get("COMMAREA") == b"HELLO"
    assert "ended without EXEC CICS RETURN" in caller.journal.problems[0]


# -- CodeRabbit round 2 on PR 125 ---------------------------------------------


def test_a_rollback_puts_the_read_position_of_a_queue_back(recoverable: Wire):
    recoverable.put("FROM", b"one")
    assert recoverable.command("WRITEQ", TS="1", QUEUE="SAVE1", HANDLED="1") == 0
    recoverable.session.commit()
    recoverable.put("FROM", b"two")
    assert recoverable.command("WRITEQ", TS="1", QUEUE="SAVE1", HANDLED="1") == 0
    assert recoverable.command("READQ", TS="1", QUEUE="SAVE1", ITEM="2") == 0
    recoverable.session.backout()
    assert recoverable.command("READQ", TS="1", QUEUE="SAVE1", NEXT="1") == 0
    assert recoverable.get("INTO", 3) == b"one"


def test_an_inner_return_does_not_answer_for_the_program_that_linked():
    def program(wire: Wire, name: str) -> None:
        wire.send("TASK")
        if name == "SUB":
            wire.put("COMMAREA", b"XY")
            assert wire.command("LINK", PROGRAM="INNER") == 0
            return  # then GOBACK: no EXEC CICS RETURN of its own
        wire.put("LINKAREA", b"IN")
        assert wire.command("RETURN") == 0

    caller = _linking(program)
    caller.put("COMMAREA", b"HELLO")
    assert caller.command("LINK", PROGRAM="SUB") == 0
    assert caller.get("COMMAREA") == b"HELLO"
    assert "SUB, which it LINKed to" in caller.journal.problems[-1]
    assert "ended without EXEC CICS RETURN" in caller.journal.problems[-1]


# -- CodeRabbit round 4 on PR 125 ---------------------------------------------


def test_a_backout_ends_the_browses_of_the_file_it_puts_back(recoverable: Wire):
    recoverable.put("RIDFLD", b"ALICE   ")
    assert recoverable.command("STARTBR", FILE="USERS", HANDLED="1") == 0
    _write_carol(recoverable)
    recoverable.session.backout()
    assert recoverable.command("ENDBR", FILE="USERS", HANDLED="1") == 16


# -- CodeRabbit round 5 on PR 125 ---------------------------------------------


def test_a_queue_named_with_a_character_upper_case_would_double_backs_out(
    recoverable: Wire,
):
    recoverable.session.load_csd(
        "DEFINE TSMODEL(SZ) GROUP(BANK) XPREFIX(59) RECOVERY(YES)\n"
    )
    recoverable.put("FROM", b"one")
    assert recoverable.command("WRITEQ", TS="1", QUEUE="ß1", HANDLED="1") == 0
    recoverable.session.backout()
    assert recoverable.session.tsq == {}


def test_a_refused_write_keeps_no_copy_and_leaves_the_browse(recoverable: Wire):
    recoverable.put("RIDFLD", b"ALICE   ")
    assert recoverable.command("STARTBR", FILE="USERS", HANDLED="1") == 0
    recoverable.put("RIDFLD", b"ALICE   ")
    recoverable.put("FROM", b"ALICE   again".ljust(36))
    assert recoverable.command("WRITE", FILE="USERS", HANDLED="1") == 14
    recoverable.session.backout()
    assert recoverable.command("ENDBR", FILE="USERS", HANDLED="1") == 0


def test_a_linked_program_runs_in_its_callers_task():
    seen: dict[str, int] = {}

    def callee(wire: Wire, _program: str) -> None:
        wire.send("TASK")
        seen["callee"] = wire.number("EIBTASKN")
        assert wire.command("RETURN") == 0

    caller = _linking(callee)
    caller.send("TASK")
    seen["caller"] = caller.number("EIBTASKN")
    assert caller.command("ASKTIME") == 0
    assert caller.command("LINK", PROGRAM="SUB") == 0
    assert seen["callee"] == seen["caller"]


def test_a_rollback_puts_back_a_read_position_set_before_the_first_change(
    recoverable: Wire,
):
    recoverable.put("FROM", b"one")
    assert recoverable.command("WRITEQ", TS="1", QUEUE="SAVE1", HANDLED="1") == 0
    recoverable.session.commit()
    assert recoverable.command("READQ", TS="1", QUEUE="SAVE1", ITEM="1") == 0
    recoverable.put("FROM", b"two")
    assert recoverable.command("WRITEQ", TS="1", QUEUE="SAVE1", HANDLED="1") == 0
    recoverable.session.backout()
    assert recoverable.command("READQ", TS="1", QUEUE="SAVE1", NEXT="1") == 0
    assert recoverable.get("INTO", 3) == b"one"


def test_a_rollback_ends_a_reqid_browse_of_the_file(recoverable: Wire):
    # CodeRabbit on PR 154: a browse by REQID over a restored data set ended
    # in the store but stayed open in the session (STARTBR then INVREQ 33)
    recoverable.put("RIDFLD", b"ALICE   ")
    assert recoverable.command("STARTBR", FILE="USERS", REQID="1", HANDLED="1") == 0
    _write_carol(recoverable)
    assert recoverable.command("SYNCPOINT", ROLLBACK="1") == 0
    recoverable.put("RIDFLD", b"ALICE   ")
    assert recoverable.command("STARTBR", FILE="USERS", REQID="1", HANDLED="1") == 0
