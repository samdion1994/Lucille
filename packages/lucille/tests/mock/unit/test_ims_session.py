"""`ImsSession` and `ImsTask` (`lucille.mock.runtime.ims_session`,
`ims_wire`): IMS messages, MFS screens, conversations and backout, driven
here without a compiler: each "program" is Python sending what a spliced
program would over the wire."""

from collections.abc import Callable
from pathlib import Path

import pytest

from lucille.mock.runtime.broker import BrokerRequest
from lucille.mock.runtime.dli_store import DliDatabase
from lucille.mock.runtime.ims_session import (
    LTERM,
    MAX_SCHEDULES,
    ImsRun,
    ImsSession,
    ImsTransaction,
    ImsUserTurn,
)
from lucille.mock.runtime.ims_wire import ImsTask
from lucille.mock.runtime.wire_task import CicsJournal

EXAMPLE = Path(__file__).parents[3] / "examples" / "mock" / "ims-screens"
IO, ALT, DB = "IO-PCB", "ALT-PCB", "ACCT-PCB"


class Program:
    """Sends DL/I calls the way `splicer.dli_wire` splices them."""

    def __init__(self, run: ImsRun, name: str, using: tuple[str, ...], journal=None):
        self.journal = journal or CicsJournal()
        self.task = ImsTask(run, name, self.journal, using=using)
        self.seq = 0
        assert self._send("TASK").status == "0"

    def _send(self, key: str, **fields: str):
        self.seq += 1
        return self.task.handle(BrokerRequest(self.seq, "CICS", key, fields))

    def call(self, *args: tuple[str, bytes], interface: str = "CBLTDLI"):
        """`args`: (data name, bytes) per USING operand. Returns the status
        response and what came back, by data name."""
        fields = {"LINE": "9", "IFACE": interface, "ARGS": str(len(args))}
        for index, (name, data) in enumerate(args, 1):
            if isinstance(data, int):
                self._send("PUT", N=f"A{index}", V=str(data))
                continue
            self._send("PUT", N=f"A{index}", X=data.hex())
            fields[f"A{index}@"] = name
        response = self._send("DLI", **fields)
        back = {}
        for index, (name, data) in enumerate(args, 1):
            if isinstance(data, int):
                continue
            answer = self._send("GET", N=f"A{index}", O="0", M=str(len(data)))
            if answer.status == "0":
                back[name] = bytes.fromhex(answer.fields["X"])[
                    : int(answer.fields["T"])
                ]
        return int(response.status), back

    def status(self, back: dict[str, bytes], pcb: str = IO) -> str:
        return back[pcb][10:12].decode()


def _area(size: int) -> bytes:
    return b" " * size


def _message(text: bytes) -> bytes:
    return (len(text) + 4).to_bytes(2, "big") + b"\x00\x00" + text


@pytest.fixture
def session() -> ImsSession:
    session = ImsSession()
    session.load_mfs(EXAMPLE / "mfs" / "ACCTMFS.mfs")
    for name in ("ACCTINQ", "ACCTDEP", "ACCTUPD"):
        session.load_psb(EXAMPLE / "psb" / f"{name}.psb")
    session.load_dbd(EXAMPLE / "dbd" / "ACCTDB.dbd")
    session.load_stage1(EXAMPLE / "ims" / "ACCTGEN.gen")
    lines = (EXAMPLE / "data" / "acctdb.txt").read_bytes().split(b"\n")
    assert session.databases["ACCTDB"].load_segments(lines) == []
    return session


def _executor(programs: dict[str, Callable[[ImsRun], None]]):
    def run(name: str, scheduled: ImsRun) -> None:
        programs[name](scheduled)

    return run


def test_the_system_definition_names_programs_and_spa(session: ImsSession):
    assert session.transactions["ACCTINQ"] == ImsTransaction("ACCTINQ", "ACCTINQ", 0, 3)
    assert session.transactions["ACCTUPD"].spa == 80
    assert set(session.psbs) == {"ACCTINQ", "ACCTDEP", "ACCTUPD"}


def test_the_mid_builds_the_input_message_from_the_screen(session: ImsSession):
    assert session.start_format("ACCTOUT") is None
    turn = ImsUserTurn("PF5", {"ACCTNO": "42", "AMOUNT": "1500"})

    message, code = session.input_message(turn)

    assert code == "ACCTINQ"
    assert message.segments == [b"ACCTINQ DEPOSIT 000042000001500"]
    enter, _ = session.input_message(ImsUserTurn("ENTER", {}))
    assert enter.segments == [b"ACCTINQ INQUIRE 000000000000000"]
    pf9, _ = session.input_message(ImsUserTurn("PF9", {}))
    assert pf9.segments == [b"ACCTINQ INQUIRE 000000000000000"]


def test_a_program_reads_its_message_and_paints_the_mod(session: ImsSession):
    session.start_format("ACCTOUT")
    seen: list[bytes] = []

    def acctinq(run: ImsRun) -> None:
        program = Program(run, "ACCTINQ", (IO, ALT, DB))
        _, back = program.call(("F", b"GU  "), (IO, _area(32)), ("IN", _area(40)))
        seen.append(back["IN"])
        assert back[IO][:8] == LTERM.encode().ljust(8)
        assert back[IO][12:16] == bytes.fromhex("0126015F")  # 2026, day 15
        assert program.status(back) == "  "
        assert (
            program.call(("F", b"GN  "), (IO, _area(32)), ("IN", _area(40)))[1][IO][
                10:12
            ]
            == b"QD"
        )
        output = _message(b"100001" + b"ALICE MARTIN".ljust(30) + b"1,250.00".rjust(12))
        program.call(
            ("F", b"ISRT"), (IO, _area(32)), ("OUT", output), ("MOD", b"ACCTOUT ")
        )
        _, back = program.call(("F", b"GU  "), (IO, _area(32)), ("IN", _area(40)))
        assert program.status(back) == "QC"

    transcript = session.run_turn(
        ImsUserTurn("ENTER", {"ACCTNO": "100001"}), _executor({"ACCTINQ": acctinq})
    )

    assert seen[0][:4] == (35).to_bytes(2, "big") + b"\x00\x00"
    assert seen[0][4:35] == b"ACCTINQ INQUIRE 100001000000000"
    assert seen[0][35:] == b"     "  # the rest of the I/O area is left alone
    assert transcript.programs == ["ACCTINQ"]
    screen = transcript.screens[-1]
    assert (screen.mod, screen.format, screen.mid) == ("ACCTOUT", "ACCTF", "ACCTIN")
    assert screen.fields["NAME"] == "ALICE MARTIN"
    assert screen.fields["BALANCE"].strip() == "1,250.00"
    assert screen.grid[4].startswith(" NAME:            ALICE MARTIN")


def test_a_conversation_carries_its_spa_and_ends_on_blank_code(session: ImsSession):
    spas: list[bytes] = []

    def acctupd(run: ImsRun) -> None:
        program = Program(run, "ACCTUPD", (IO, DB))
        _, back = program.call(("F", b"GU  "), (IO, _area(32)), ("SPA", _area(80)))
        spa = back["SPA"]
        spas.append(spa)
        program.call(("F", b"GN  "), (IO, _area(32)), ("IN", _area(80)))
        step = spa[14:15]
        if step == b"2":
            spa = spa[:6] + b" " * 8 + spa[14:]  # end the conversation
        else:
            spa = spa[:14] + b"2" + spa[15:]
        program.call(("F", b"ISRT"), (IO, _area(32)), ("SPA", spa))
        out = _message(b"100002" + b" " * 42 + b"STEP DONE".ljust(79))
        program.call(
            ("F", b"ISRT"), (IO, _area(32)), ("OUT", out), ("MOD", b"UPDOUT  ")
        )
        program.call(("F", b"GU  "), (IO, _area(32)), ("SPA", _area(80)))

    run = _executor({"ACCTUPD": acctupd})
    first = session.run_turn(ImsUserTurn(text="ACCTUPD"), run)
    second = session.run_turn(ImsUserTurn("ENTER", {"ACCTNO": "100002"}), run)

    assert int.from_bytes(spas[0][:2], "big") == 80
    assert spas[0][6:14] == b"ACCTUPD "
    assert spas[0][14:] == b"\x00" * 66  # a new SPA is binary zeros
    assert first.conversation == "ACCTUPD"
    assert spas[1][14:15] == b"2"
    assert first.screens[-1].fields["MSG"] == "STEP DONE"
    assert second.conversation is None


def test_a_deferred_switch_sends_the_next_input_to_another_transaction(
    session: ImsSession,
):
    session.transactions["NEXTSTEP"] = ImsTransaction("NEXTSTEP", "NEXTPGM", 80)
    ran: list[str] = []

    def acctupd(run: ImsRun) -> None:
        program = Program(run, "ACCTUPD", (IO, DB))
        _, back = program.call(("F", b"GU  "), (IO, _area(32)), ("SPA", _area(80)))
        spa = back["SPA"][:6] + b"NEXTSTEP" + back["SPA"][14:]
        program.call(("F", b"ISRT"), (IO, _area(32)), ("SPA", spa))
        ran.append("ACCTUPD")

    def nextpgm(run: ImsRun) -> None:
        program = Program(run, "NEXTPGM", (IO,))
        _, back = program.call(("F", b"GU  "), (IO, _area(32)), ("SPA", _area(80)))
        ran.append(back["SPA"][6:14].decode())

    run = _executor({"ACCTUPD": acctupd, "NEXTPGM": nextpgm})
    assert session.run_turn(ImsUserTurn(text="ACCTUPD"), run).conversation == "NEXTSTEP"
    assert session.run_turn(ImsUserTurn(text="ANYTHING"), run).programs == ["NEXTPGM"]
    assert ran == ["ACCTUPD", "NEXTSTEP"]


def test_a_message_switch_queues_a_transaction_after_the_first(session: ImsSession):
    def acctinq(run: ImsRun) -> None:
        program = Program(run, "ACCTINQ", (IO, ALT, DB))
        program.call(("F", b"GU  "), (IO, _area(32)), ("IN", _area(40)))
        _, back = program.call(("F", b"ISRT"), (ALT, _area(12)), ("M", _message(b"X")))
        assert back[ALT][10:12] == b"A3"  # no destination yet
        _, back = program.call(("F", b"CHNG"), (ALT, _area(12)), ("D", b"NOWHERE "))
        assert back[ALT][10:12] == b"A1"
        _, back = program.call(("F", b"CHNG"), (ALT, _area(12)), ("D", b"ACCTDEP "))
        assert back[ALT][:8] == b"ACCTDEP "
        deposit = _message(b"ACCTDEP 100002000001500")
        program.call(("F", b"ISRT"), (ALT, _area(12)), ("M", deposit))
        program.call(("F", b"PURG"), (ALT, _area(12)))
        _, back = program.call(("F", b"CHNG"), (IO, _area(32)), ("D", b"ACCTDEP "))
        assert program.status(back) == "AD"

    received: list[bytes] = []

    def acctdep(run: ImsRun) -> None:
        program = Program(run, "ACCTDEP", (IO, DB))
        _, back = program.call(("F", b"GU  "), (IO, _area(32)), ("IN", _area(27)))
        received.append(back["IN"][4:])

    transcript = session.run_turn(
        ImsUserTurn(text="ACCTINQ"), _executor({"ACCTINQ": acctinq, "ACCTDEP": acctdep})
    )

    assert transcript.programs == ["ACCTINQ", "ACCTDEP"]
    assert received == [b"ACCTDEP 100002000001500"]


def test_an_immediate_switch_hands_the_spa_to_another_program(session: ImsSession):
    session.transactions["STEP2"] = ImsTransaction("STEP2", "STEP2PGM", 80)
    session.psbs["ACCTUPD"].pcbs.insert(0, _tp_pcb())
    received: list[bytes] = []

    def acctupd(run: ImsRun) -> None:
        program = Program(run, "ACCTUPD", (IO, ALT, DB))
        _, back = program.call(("F", b"GU  "), (IO, _area(32)), ("SPA", _area(80)))
        program.call(("F", b"CHNG"), (ALT, _area(12)), ("D", b"STEP2   "))
        spa = back["SPA"][:6] + b"STEP2   " + b"HANDED".ljust(66)
        program.call(("F", b"ISRT"), (ALT, _area(12)), ("SPA", spa))

    def step2(run: ImsRun) -> None:
        program = Program(run, "STEP2PGM", (IO,))
        _, back = program.call(("F", b"GU  "), (IO, _area(32)), ("SPA", _area(80)))
        received.append(back["SPA"][14:20])

    transcript = session.run_turn(
        ImsUserTurn(text="ACCTUPD"), _executor({"ACCTUPD": acctupd, "STEP2PGM": step2})
    )

    assert transcript.programs == ["ACCTUPD", "STEP2PGM"]
    assert received == [b"HANDED"]


def _tp_pcb():
    from lucille.defs.api import parse_psb

    source = "         PCB   TYPE=TP,MODIFY=YES\n         PSBGEN PSBNAME=X\n"
    return parse_psb(source).psbs[0].pcbs[0]


def _balance(session: ImsSession, number: bytes) -> bytes:
    for line in session.databases["ACCTDB"].dump():
        if line.startswith(b"ACCOUNT " + number):
            return line[8 + 48 : 8 + 57]
    raise AssertionError(number)


def _post(program: Program, amount: bytes) -> None:
    ssa = b"ACCOUNT (ACCTNO  = 100002)"
    _, back = program.call(
        ("F", b"GHU "), (DB, _area(46)), ("SEG", _area(60)), ("S", ssa)
    )
    segment = back["SEG"][:48] + amount + back["SEG"][57:]
    program.call(("F", b"REPL"), (DB, _area(46)), ("SEG", segment))


def test_rolb_backs_out_the_database_and_the_output(session: ImsSession):
    def acctdep(run: ImsRun) -> None:
        program = Program(run, "ACCTDEP", (IO, DB))
        program.call(("F", b"GU  "), (IO, _area(32)), ("IN", _area(30)))
        _post(program, b"999999999")
        program.call(("F", b"ISRT"), (IO, _area(32)), ("OUT", _message(b"NOT SEEN")))
        _, back = program.call(("F", b"ROLB"), (IO, _area(32)), ("IN", _area(30)))
        assert back["IN"][4:11] == b"ACCTDEP"  # ROLB gives the message again
        program.call(("F", b"ISRT"), (IO, _area(32)), ("OUT", _message(b"ROLLED BACK")))

    transcript = session.run_turn(
        ImsUserTurn(text="ACCTDEP 100002"), _executor({"ACCTDEP": acctdep})
    )

    assert _balance(session, b"100002") == b"000004250"
    assert transcript.screens[-1].grid[0].startswith("ROLLED BACK")


def test_an_abend_backs_out_ends_the_conversation_and_says_dfs555i(
    session: ImsSession,
):
    session.start_format("UPDOUT")
    session.conversation = (
        "ACCTUPD",
        b"\x00\x50" + b"\x00" * 4 + b"ACCTUPD " + b" " * 66,
    )

    def acctupd(run: ImsRun) -> None:
        program = Program(run, "ACCTUPD", (IO, DB))
        program.call(("F", b"GU  "), (IO, _area(32)), ("SPA", _area(80)))
        _post(program, b"999999999")
        status, _ = program.call(("CODE", 3001), ("WHEN", 0), interface="CEE3ABD")
        assert status == 99  # the spliced program stops here

    transcript = session.run_turn(
        ImsUserTurn("ENTER", {}), _executor({"ACCTUPD": acctupd})
    )

    assert transcript.abend_code == "U3001"
    assert transcript.conversation is None
    assert _balance(session, b"100002") == b"000004250"
    assert (
        transcript.screens[-1]
        .fields["MSG"]
        .startswith("DFS555I TRAN ACCTUPD ABEND U3001")
    )


def test_roll_abends_with_u0778(session: ImsSession):
    def acctinq(run: ImsRun) -> None:
        program = Program(run, "ACCTINQ", (IO, ALT, DB))
        status, _ = program.call(("F", b"ROLL"))
        assert status == 99

    transcript = session.run_turn(
        ImsUserTurn(text="ACCTINQ"), _executor({"ACCTINQ": acctinq})
    )

    assert transcript.abend_code == "U0778"
    assert transcript.screens[-1].grid[0].startswith("DFS555I TRAN ACCTINQ ABEND U0778")


def test_pa1_shows_the_next_waiting_output(session: ImsSession):
    def acctinq(run: ImsRun) -> None:
        program = Program(run, "ACCTINQ", (IO, ALT, DB))
        program.call(("F", b"GU  "), (IO, _area(32)), ("IN", _area(40)))
        program.call(("F", b"ISRT"), (IO, _area(32)), ("OUT", _message(b"FIRST")))
        program.call(("F", b"PURG"), (IO, _area(32)), ("OUT", _message(b"SECOND")))

    run = _executor({"ACCTINQ": acctinq})
    first = session.run_turn(ImsUserTurn(text="ACCTINQ"), run)
    second = session.run_turn(ImsUserTurn("PA1"), run)
    third = session.run_turn(ImsUserTurn("PA1"), run)

    assert first.screens[-1].grid[0].startswith("FIRST")
    assert second.screens[-1].grid[0].startswith("SECOND")
    assert third.problems == ["PA1 with no output message waiting"]
    assert session.run_turn(ImsUserTurn("PA2"), run).problems == ["PA2 is not emulated"]


def test_unknown_codes_clear_and_programs_that_never_read(session: ImsSession):
    run = _executor({"ACCTINQ": lambda scheduled: None})

    unknown = session.run_turn(ImsUserTurn(text="NOSUCH DATA"), run)
    cleared = session.run_turn(ImsUserTurn("CLEAR"), run)
    lazy = session.run_turn(ImsUserTurn(text="ACCTINQ"), run)

    assert unknown.abend_code == "DFS064"
    assert unknown.screens[-1].grid[0].startswith("DFS064 NOSUCH TRANSACTION CODE")
    assert cleared.programs == [] and cleared.screens[-1].text().strip() == ""
    assert lazy.problems == ["ACCTINQ ended without reading its message (ACCTINQ)"]
    assert not session.queue


def test_a_message_loop_is_cut_off(session: ImsSession):
    def acctinq(run: ImsRun) -> None:
        program = Program(run, "ACCTINQ", (IO, ALT, DB))
        program.call(("F", b"GU  "), (IO, _area(32)), ("IN", _area(40)))
        program.call(("F", b"CHNG"), (ALT, _area(12)), ("D", b"ACCTINQ "))
        program.call(
            ("F", b"ISRT"), (ALT, _area(12)), ("M", _message(b"ACCTINQ AGAIN"))
        )

    transcript = session.run_turn(
        ImsUserTurn(text="ACCTINQ"), _executor({"ACCTINQ": acctinq})
    )

    assert len(transcript.programs) == MAX_SCHEDULES
    assert transcript.problems[0].startswith(f"more than {MAX_SCHEDULES} programs")


def test_what_the_task_cannot_answer_goes_to_the_journal(session: ImsSession):
    journal = CicsJournal()

    def acctinq(run: ImsRun) -> None:
        program = Program(run, "ACCTINQ", (IO, ALT, DB), journal)
        program.call(("F", b"GU  "), ("OTHER", _area(32)), ("IN", _area(40)))
        _, back = program.call(("F", b"CHKP"), (IO, _area(32)), ("ID", b"CHKP0001"))
        assert program.status(back) == "AD"
        _, back = program.call(("F", b"ISRT"), (IO, _area(32)), ("OUT", b"\x00\x02"))
        assert program.status(back) == "AD"  # LL below 4
        program.call(("F", b"GU  "), (IO, _area(32)), ("IN", _area(40)))
        program.call(("F", b"GU  "), ("X", _area(8)), interface="CBLTDLI")

    session.run_turn(ImsUserTurn(text="ACCTINQ"), _executor({"ACCTINQ": acctinq}))

    assert journal.problems == [
        "ACCTINQ line 9: DL/I GU through OTHER, which is none of the PCBs the "
        "program receives (IO-PCB, ALT-PCB, ACCT-PCB)",
        "ACCTINQ line 9: DL/I CHKP is not emulated",
        "ACCTINQ line 9: DL/I GU through X, which is none of the PCBs the program "
        "receives (IO-PCB, ALT-PCB, ACCT-PCB)",
    ]


def test_a_program_with_no_psb_has_only_its_io_pcb(session: ImsSession):
    session.transactions["LONELY"] = ImsTransaction("LONELY", "LONELY")
    journal = CicsJournal()

    def lonely(run: ImsRun) -> None:
        program = Program(run, "LONELY", (IO, DB), journal)
        program.call(("F", b"GU  "), (IO, _area(32)), ("IN", _area(40)))
        program.call(("F", b"GU  "), (DB, _area(46)), ("SEG", _area(60)))

    session.run_turn(ImsUserTurn(text="LONELY"), _executor({"LONELY": lonely}))

    assert journal.problems == [
        "LONELY: no PSB named LONELY (add its PSBGEN source to a PSB folder): only "
        "its I/O PCB is known",
        "LONELY line 9: ACCT-PCB is PCB 2 of the program, but its PSB has 1 (the "
        "I/O PCB counted)",
    ]


def test_dynamic_attributes_and_a_mod_with_no_source():
    session = ImsSession()
    from lucille.defs.api import parse_mfs_messages

    report = parse_mfs_messages(
        "F1       FMT\n         DEV   TYPE=(3270,2)\n"
        "A        DFLD  POS=(1,1),LTH=4\nB        DFLD  POS=(2,1),LTH=4\n"
        "         FMTEND\n"
        "O1       MSG   TYPE=OUTPUT,SOR=F1,NXT=I1\n"
        "         MFLD  A,LTH=4,ATTR=YES\n         MFLD  B,LTH=4,ATTR=YES\n"
        "         MSGEND\n"
        "I1       MSG   TYPE=INPUT,SOR=F1\n         MFLD  'T1 ',LTH=3\n"
        "         MFLD  A,LTH=4\n         MFLD  B,LTH=4\n         MSGEND\n"
    )
    session.formats = {f.name: f for f in report.formats}
    session.messages = {m.name: m for m in report.messages}
    from lucille.mock.runtime.ims_session import ImsMessage

    screen = session.format_output(
        ImsMessage(LTERM, [b"\x80\x01KEEP\x80\x0cDARK"], mod="O1")
    )
    session.screen = screen

    assert screen.fields == {"A": "KEEP", "B": "DARK"}
    assert screen.grid[0].startswith("KEEP") and screen.grid[1].strip() == ""
    message, code = session.input_message(ImsUserTurn("ENTER", {}))
    assert (code, message.segments) == ("T1", [b"T1 KEEP    "])
    plain = session.format_output(ImsMessage(LTERM, [b"HELLO"], mod="NOSUCH"))
    assert plain.grid[0].startswith("HELLO")
    assert session.problems == [
        "output message names MOD NOSUCH, which no MFS source defines: shown "
        "unformatted"
    ]
    assert session.start_format("I1").startswith("START FORMAT I1: no MSG TYPE=OUTPUT")


def test_a_system_literal_fills_an_input_field():
    session = ImsSession()
    from lucille.defs.api import parse_mfs_messages

    report = parse_mfs_messages(
        "F1       FMT\n         DEV   TYPE=(3270,2)\n"
        "A        DFLD  POS=(1,1),LTH=4,ATTR=MOD\n         FMTEND\n"
        "O1       MSG   TYPE=OUTPUT,SOR=F1,NXT=I1\n         MFLD  A,LTH=4\n"
        "         MSGEND\n"
        "I1       MSG   TYPE=INPUT,SOR=F1\n         MFLD  'T1 ',LTH=3\n"
        "         MFLD  (,LTNAME),LTH=8\n         MFLD  (,DATE2),LTH=8\n"
        "         MFLD  A,LTH=4\n         MSGEND\n"
    )
    session.formats = {f.name: f for f in report.formats}
    session.messages = {m.name: m for m in report.messages}
    session.screen = session.format_output(
        __import__(
            "lucille.mock.runtime.ims_session", fromlist=["ImsMessage"]
        ).ImsMessage(LTERM, [b"SENT"], mod="O1")
    )

    message, _ = session.input_message(ImsUserTurn("ENTER", {}))

    assert message.segments == [b"T1 LTERM01 01/15/26SENT"]


def test_a_database_pcb_needs_its_dbd(session: ImsSession):
    session.databases.clear()
    journal = CicsJournal()

    def acctinq(run: ImsRun) -> None:
        program = Program(run, "ACCTINQ", (IO, ALT, DB), journal)
        _, back = program.call(("F", b"GU  "), (DB, _area(46)), ("SEG", _area(60)))
        assert back[DB][10:12] == b"  "  # the placeholder answers nothing

    session.run_turn(ImsUserTurn(text="ACCTINQ"), _executor({"ACCTINQ": acctinq}))

    assert journal.problems[0] == (
        "ACCTINQ: PSB PCB for ACCTDB, whose DBD is not under a DBD folder"
    )


def test_database_snapshots_are_per_database():
    session = ImsSession()
    session.databases["X"] = DliDatabase("X", [])
    snapshot = session.snapshot()

    session.restore(snapshot)

    assert session.databases["X"].roots == []


def test_clear_in_a_conversation_keeps_it_going(session: ImsSession):
    def acctupd(run: ImsRun) -> None:
        program = Program(run, "ACCTUPD", (IO, DB))
        _, back = program.call(("F", b"GU  "), (IO, _area(32)), ("SPA", _area(80)))
        program.call(("F", b"ISRT"), (IO, _area(32)), ("SPA", back["SPA"]))

    run = _executor({"ACCTUPD": acctupd})
    assert session.run_turn(ImsUserTurn(text="ACCTUPD"), run).conversation == "ACCTUPD"
    cleared = session.run_turn(ImsUserTurn("CLEAR"), run)

    assert cleared.programs == []
    assert cleared.conversation == "ACCTUPD"


def test_a_system_message_keeps_what_the_mod_made_dark():
    from lucille.defs.api import parse_mfs_messages
    from lucille.mock.runtime.ims_session import ImsMessage

    session = ImsSession()
    report = parse_mfs_messages(
        "F1       FMT\n         DEV   TYPE=(3270,2),SYSMSG=MSG\n"
        "A        DFLD  POS=(1,1),LTH=4\nMSG      DFLD  POS=(3,1),LTH=40\n"
        "         FMTEND\n"
        "O1       MSG   TYPE=OUTPUT,SOR=F1\n"
        "         MFLD  A,LTH=4,ATTR=YES\n         MSGEND\n"
    )
    session.formats = {f.name: f for f in report.formats}
    session.messages = {m.name: m for m in report.messages}
    session.screen = session.format_output(
        ImsMessage(LTERM, [b"\x80\x0dHIDE"], mod="O1")
    )

    session.system_message("DFS555I TRAN X ABEND U0001")

    assert session.screen.grid[0].strip() == ""
    assert "A" in session.screen.dark and "A" in session.screen.modified
    assert session.screen.grid[2].startswith("DFS555I")


def test_an_abend_of_a_switched_to_transaction_keeps_the_terminals_conversation(
    session: ImsSession,
):
    session.transactions["OTHER"] = ImsTransaction("OTHER", "OTHERPGM", 80)
    session.psbs["ACCTUPD"].pcbs.insert(0, _tp_pcb())

    def acctupd(run: ImsRun) -> None:
        program = Program(run, "ACCTUPD", (IO, ALT, DB))
        _, back = program.call(("F", b"GU  "), (IO, _area(32)), ("SPA", _area(80)))
        program.call(("F", b"ISRT"), (IO, _area(32)), ("SPA", back["SPA"]))
        program.call(("F", b"CHNG"), (ALT, _area(12)), ("D", b"OTHER   "))
        other = (80).to_bytes(2, "big") + b"\x00" * 4 + b"OTHER   " + b" " * 66
        program.call(("F", b"ISRT"), (ALT, _area(12)), ("SPA", other))

    def otherpgm(run: ImsRun) -> None:
        program = Program(run, "OTHERPGM", (IO,))
        program.call(("F", b"GU  "), (IO, _area(32)), ("SPA", _area(80)))
        program.call(("C", 77), interface="CEE3ABD")

    transcript = session.run_turn(
        ImsUserTurn(text="ACCTUPD"),
        _executor({"ACCTUPD": acctupd, "OTHERPGM": otherpgm}),
    )

    assert transcript.abend_code == "U0077"
    assert transcript.conversation == "ACCTUPD"


def test_sync_point_and_rolb_drop_database_holds(session: ImsSession):
    statuses: list[str] = []
    ssa = b"ACCOUNT (ACCTNO  = 100002)"

    def acctdep(run: ImsRun) -> None:
        program = Program(run, "ACCTDEP", (IO, DB))
        program.call(("F", b"GU  "), (IO, _area(32)), ("IN", _area(30)))
        _, back = program.call(
            ("F", b"GHU "), (DB, _area(46)), ("SEG", _area(60)), ("S", ssa)
        )
        program.call(("F", b"ROLB"), (IO, _area(32)))
        _, after = program.call(("F", b"REPL"), (DB, _area(46)), ("SEG", back["SEG"]))
        statuses.append(after[DB][10:12].decode())
        program.call(("F", b"GHU "), (DB, _area(46)), ("SEG", _area(60)), ("S", ssa))
        program.call(("F", b"GU  "), (IO, _area(32)), ("IN", _area(30)))
        _, after = program.call(("F", b"REPL"), (DB, _area(46)), ("SEG", back["SEG"]))
        statuses.append(after[DB][10:12].decode())

    session.run_turn(
        ImsUserTurn(text="ACCTDEP 100002"), _executor({"ACCTDEP": acctdep})
    )

    assert statuses == ["DJ", "DJ"]


def test_purg_on_an_alternate_pcb_starts_the_next_message_with_its_spa(
    session: ImsSession,
):
    session.transactions["OTHER"] = ImsTransaction("OTHER", "OTHERPGM", 80)
    received: list[bytes] = []

    def acctinq(run: ImsRun) -> None:
        program = Program(run, "ACCTINQ", (IO, ALT, DB))
        program.call(("F", b"GU  "), (IO, _area(32)), ("IN", _area(40)))
        program.call(("F", b"CHNG"), (ALT, _area(12)), ("D", b"OTHER   "))
        for text in (b"FIRST ", b"SECOND"):
            spa = (80).to_bytes(2, "big") + b"\x00" * 4 + b"OTHER   " + text.ljust(66)
            program.call(("F", b"ISRT"), (ALT, _area(12)), ("SPA", spa))
            program.call(("F", b"PURG"), (ALT, _area(12)))

    def otherpgm(run: ImsRun) -> None:
        program = Program(run, "OTHERPGM", (IO,))
        while True:
            status, back = program.call(
                ("F", b"GU  "), (IO, _area(32)), ("SPA", _area(80))
            )
            if program.status(back) != "  ":
                return
            received.append(back["SPA"][14:20])

    session.run_turn(
        ImsUserTurn(text="ACCTINQ"),
        _executor({"ACCTINQ": acctinq, "OTHERPGM": otherpgm}),
    )

    assert received == [b"FIRST ", b"SECOND"]


def test_a_call_not_run_as_ims_would_keeps_nothing_the_run_did(session: ImsSession):
    journal = CicsJournal()

    def acctdep(run: ImsRun) -> None:
        program = Program(run, "ACCTDEP", (IO, DB), journal)
        program.call(("F", b"GU  "), (IO, _area(32)), ("IN", _area(30)))
        _post(program, b"999999999")
        program.call(("F", b"CHKP"), (IO, _area(32)), ("ID", b"CHKP0001"))
        program.call(("F", b"ISRT"), (IO, _area(32)), ("OUT", _message(b"KEPT?")))
        program.call(("F", b"GU  "), (IO, _area(32)), ("IN", _area(30)))

    transcript = session.run_turn(
        ImsUserTurn(text="ACCTDEP 100002"), _executor({"ACCTDEP": acctdep})
    )

    assert journal.problems == ["ACCTDEP line 9: DL/I CHKP is not emulated"]
    assert _balance(session, b"100002") == b"000004250"
    assert not any("KEPT?" in "".join(s.grid) for s in transcript.screens)


def test_a_queued_abend_of_the_same_transaction_keeps_the_conversation(
    session: ImsSession,
):
    session.psbs["ACCTUPD"].pcbs.insert(0, _tp_pcb())
    runs = []

    def acctupd(run: ImsRun) -> None:
        runs.append(run)
        program = Program(run, "ACCTUPD", (IO, ALT, DB))
        _, back = program.call(("F", b"GU  "), (IO, _area(32)), ("SPA", _area(80)))
        if len(runs) > 1:
            program.call(("C", 55), interface="CEE3ABD")
            return
        program.call(("F", b"ISRT"), (IO, _area(32)), ("SPA", back["SPA"]))
        program.call(("F", b"CHNG"), (ALT, _area(12)), ("D", b"ACCTUPD "))
        program.call(("F", b"ISRT"), (ALT, _area(12)), ("SPA", back["SPA"]))

    transcript = session.run_turn(
        ImsUserTurn(text="ACCTUPD"), _executor({"ACCTUPD": acctupd})
    )

    assert transcript.abend_code == "U0055"
    assert transcript.conversation == "ACCTUPD"


def test_a_database_pcb_with_no_senseg_has_no_access(session: ImsSession):
    db_pcb = next(p for p in session.psbs["ACCTINQ"].pcbs if p.type.upper() == "DB")
    db_pcb.sensitive_segments.clear()
    journal = CicsJournal()

    def acctinq(run: ImsRun) -> None:
        program = Program(run, "ACCTINQ", (IO, ALT, DB), journal)
        _, back = program.call(("F", b"GU  "), (DB, _area(46)), ("SEG", _area(60)))
        assert b"100001" not in back["SEG"]  # no account is read

    session.run_turn(ImsUserTurn(text="ACCTINQ"), _executor({"ACCTINQ": acctinq}))

    assert journal.problems[0] == "ACCTINQ: PSB PCB for ACCTDB names no SENSEG"
