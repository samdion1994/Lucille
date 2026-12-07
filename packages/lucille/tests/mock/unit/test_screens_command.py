"""`lu mock screens` without a compiler: the command line, the report, and
the engine with a stand-in toolchain that sends what the compiled programs
would (`lucille.mock.engine.screen_chain`)."""

import json
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest

from lucille.mock.cli.commands.screens import _text_report
from lucille.mock.cli.main import main
from lucille.mock.dsl.screen_script import parse_screens
from lucille.mock.engine.screen_chain import ProgramBuilder, _records, run_screens
from lucille.mock.project.discovery import with_system_copybooks
from lucille.mock.runtime.broker import BrokerRequest

EXAMPLE = Path(__file__).parents[3] / "examples" / "mock" / "screens"


@pytest.fixture
def bank(tmp_path: Path) -> Path:
    shutil.copytree(EXAMPLE, tmp_path / "bank")
    return tmp_path / "bank"


def test_a_missing_or_unreadable_file_is_a_usage_error(tmp_path: Path, capsys):
    assert main(["screens", str(tmp_path / "none.screens")]) == 2
    assert "no such file" in capsys.readouterr().err
    bad = tmp_path / "bad.screens"
    bad.write_text('SCREENS "s"\nSTART SGON\nTURN "t"\n    PRESS F3\n')
    assert main(["screens", str(bad)]) == 2
    assert "bad.screens: line 4: PRESS takes ENTER" in capsys.readouterr().err


def test_what_the_file_names_is_checked_before_any_compiler(bank: Path, capsys):
    scenario = bank / "signon.screens"
    text = scenario.read_text()
    scenario.write_text(
        text.replace("data/users.txt", "data/nobody.txt").replace(
            "START SGON", "START NOPE"
        )
    )
    assert main(["screens", str(scenario)]) == 1
    out = capsys.readouterr().out
    assert "FILE USERS: no 'data/nobody.txt'" in out
    assert "START NOPE: no program runs transaction NOPE" in out
    assert out.endswith("the scenario did not run\n")

    scenario.write_text(
        'SCREENS "s"\nRESOURCES "none.csd"\nSTART SGON\n'
        'FILE X FROM "none.txt" RECORD 7 KEY 1 2\nTURN "t"\n'
    )
    assert main(["screens", str(scenario), "--format", "json"]) == 1
    document = json.loads(capsys.readouterr().out)
    assert document["passed"] is False
    assert "RESOURCES 'none.csd': no such file" in document["problems"]
    assert any("no transaction is known" in p for p in document["problems"])
    assert any("FILE X" in p for p in document["problems"])


def test_a_path_that_is_not_there_is_said_not_skipped(bank: Path, capsys):
    scenario = bank / "signon.screens"
    scenario.write_text(
        scenario.read_text()
        .replace('MAPS "bms"', 'MAPS "bsm"')
        .replace('PROGRAMS "src"', 'PROGRAMS "source"')
    )
    assert main(["screens", str(scenario)]) == 1
    out = capsys.readouterr().out
    assert "MAPS 'bsm': no such folder or file" in out
    assert "PROGRAMS 'source': no such folder or file" in out


def test_a_file_is_read_as_lines_or_blocks_and_never_guessed():
    assert _records(b"AB  \nC\n", 4) == [b"AB  ", b"C   "]
    assert _records(b"ABCDEFGH", 4) == [b"ABCD", b"EFGH"]
    # 12 bytes: three lines that fit, or three blocks holding the newlines.
    both = b"AB\nCDE\nFGHI\n"
    with pytest.raises(ValueError, match="LINES or FIXED"):
        _records(both, 4)
    assert _records(both, 4, "FIXED") == [b"AB\nC", b"DE\nF", b"GHI\n"]
    assert _records(both, 4, "LINES") == [b"AB  ", b"CDE ", b"FGHI"]
    with pytest.raises(ValueError, match="line 2 is longer"):
        _records(b"AB\nCDEFG\n", 4, "LINES")
    with pytest.raises(ValueError, match="not a whole number"):
        _records(b"ABCDE", 4, "FIXED")


def test_the_text_report_shows_a_failed_turn_and_its_screen():
    document = {
        "name": "s",
        "passed": False,
        "problems": ["BANKSGN line 9: EXEC CICS START is not emulated"],
        "turns": [
            {
                "name": "one",
                "ran": True,
                "passed": False,
                "transaction": "SGON",
                "programs": [],
                "abend": "ASRA",
                "screen": ["  BANK  ", "", "  x", "", ""],
                "checks": [
                    {"line": 3, "passed": True, "text": "map SIGNMAP"},
                    {"line": 4, "passed": False, "text": "no abend, got ASRA"},
                ],
            },
            {"name": "two", "ran": False, "passed": False},
        ],
    }
    assert _text_report(document, show_screens=False).splitlines() == [
        'SCREENS "s"',
        '  FAIL  TURN "one" (SGON: no program)',
        "          ok    line 3: map SIGNMAP",
        "          FAIL  line 4: no abend, got ASRA",
        "          +------+",
        "          |  BANK|",
        "          |      |",
        "          |  x   |",
        "          +------+",
        '  SKIP  TURN "two" (the session ended before it)',
        "problems:",
        "  BANKSGN line 9: EXEC CICS START is not emulated",
        "2 turns, 0 passed, 2 failed (1 never ran)",
    ]


class Programs:
    """A toolchain that compiles nothing and "runs" a program by sending
    the session what the compiled BANKSGN / BANKMENU would."""

    WORK_ROOT = None

    def __init__(self, compiles: bool = True, exit_code: int = 0):
        self.compiles, self.exit_code = compiles, exit_code
        self.seq = 0
        self.compiled: list[str] = []
        self.options: dict = {}

    def compile_source(self, path: Path, **options):
        self.compiled.append(path.stem)
        self.options = options
        assert "UT-CICS-EXEC" in path.read_text()
        return SimpleNamespace(
            success=self.compiles,
            binary_path=path.with_suffix(""),
            stderr="BANK.cbl:1: error: no",
        )

    def ask(self, task, key: str, **fields: str):
        self.seq += 1
        fields = {name.replace("_AT", "@"): value for name, value in fields.items()}
        return task.handle(BrokerRequest(self.seq, "CICS", key, fields))

    def put(self, task, name: str, data: bytes) -> None:
        self.ask(task, "PUT", N=name, X=data.hex())

    def run_binary(self, binary: Path, *, timeout_seconds: int, broker_handler):
        task = broker_handler
        self.ask(task, "TASK")
        length = int(self.ask(task, "GETN", N="EIBCALEN").fields["V"])
        area = self.ask(task, "GET", N="COMMAREA", O="0", M="28").fields["X"]
        commarea = bytes.fromhex(area)[:length]
        aid = bytes.fromhex(self.ask(task, "GET", N="EIBAID", O="0", M="1").fields["X"])
        getattr(self, binary.name.lower())(task, commarea, aid[:1])
        return SimpleNamespace(
            exit_code=self.exit_code,
            stderr="libcob: boom",
            stdout="x\n__LUCILLE__ FAIL: a check\n" if self.exit_code else "",
        )

    def banksgn(self, task, commarea: bytes, aid: bytes) -> None:
        if commarea:
            got = self.ask(
                task,
                "RECEIVE",
                LINE="40",
                MAP="SIGNMAP",
                MAPSET="BANKSET",
                INTO_AT="SIGNMAPI",
                HANDLED="1",
            )
            assert got.status == "0"
            area = bytes.fromhex(
                self.ask(task, "GET", N="INTO", O="0", M="77").fields["X"]
            )
            self.put(task, "RIDFLD", area[15:23])
            found = self.ask(task, "READ", LINE="46", FILE="USERS", HANDLED="1")
            if found.status == "0":
                record = bytes.fromhex(
                    self.ask(task, "GET", N="INTO", O="0", M="36").fields["X"]
                )
                self.put(task, "COMMAREA", record[:8] + record[16:36])
                self.ask(task, "XCTL", LINE="64", PROGRAM="BANKMENU")
                return
            message = b"User not found"
        else:
            message = b""
        out = bytearray(77)
        out[37 : 37 + len(message)] = message
        self.put(task, "FROM", bytes(out))
        self.ask(
            task,
            "SEND",
            LINE="72",
            MAP="SIGNMAP",
            MAPSET="BANKSET",
            FROM_AT="SIGNMAPO",
            ERASE="1",
        )
        self.put(task, "COMMAREA", b" " * 28)
        self.ask(task, "RETURN", LINE="33", TRANSID="SGON")

    def bankmenu(self, task, commarea: bytes, aid: bytes) -> None:
        out = bytearray(35)
        out[15:35] = commarea[8:28]
        self.put(task, "FROM", bytes(out))
        self.ask(
            task,
            "SEND",
            LINE="30",
            MAP="MENUMAP",
            MAPSET="BANKSET",
            FROM_AT="MENUMAPO",
            ERASE="1",
        )
        self.put(task, "COMMAREA", commarea)
        self.ask(task, "RETURN", LINE="36", TRANSID="MENU")


SCENARIO = """SCREENS "bank"
PROGRAMS "src"
COPYBOOKS "copybooks"
MAPS "bms"
TRANSACTION SGON RUNS BANKSGN
TRANSACTION MENU RUNS BANKMENU
FILE USERS FROM "data/users.txt" RECORD 36 KEY 1 8
START SGON

TURN "the sign-on screen"
    EXPECT MAP SIGNMAP
    EXPECT MAP MENUMAP
    EXPECT FIELD MSG TO BE ""
    EXPECT FIELD NOSUCH TO BE "x"
    EXPECT SCREEN TO CONTAIN "USER ID:"
    EXPECT NO NEXT TRANSACTION
    EXPECT ABEND ASRA

TURN "an unknown user"
    TYPE "CAROL" INTO USERID
    EXPECT FIELD MSG TO CONTAIN "not found"
    EXPECT FIELD MSG NOT TO CONTAIN "not found"
    EXPECT PROGRAMS BANKMENU

TURN "Alice signs on"
    TYPE "ALICE" INTO USERID
    EXPECT PROGRAMS BANKSGN BANKMENU
    EXPECT FIELD UNAME TO BE "Alice Martin"
    EXPECT NEXT TRANSACTION MENU
    EXPECT NO ABEND
"""


def _run(bank: Path, toolchain: Programs, tmp_path: Path, text: str = SCENARIO):
    script = parse_screens(text)
    builder = ProgramBuilder(
        toolchain,
        tmp_path / "work",
        [bank / "src"],
        with_system_copybooks([str(bank / "copybooks")]),
        mainframe_signs=True,
    )
    return run_screens(script, bank, builder).to_dict()


def test_a_scenario_runs_turn_by_turn_and_checks_each_expect(
    bank: Path, tmp_path: Path
):
    toolchain = Programs()
    document = _run(bank, toolchain, tmp_path)

    assert document["problems"] == []
    assert toolchain.compiled == ["BANKSGN", "BANKMENU"]
    assert toolchain.options == {"mainframe_signs": True}
    first, second, third = document["turns"]
    assert [(c["passed"], c["text"]) for c in first["checks"]] == [
        (True, "map SIGNMAP"),
        (False, "map MENUMAP, got SIGNMAP"),
        (True, "field MSG to be ''"),
        (False, "field NOSUCH: the screen has no such field"),
        (True, "screen to contain 'USER ID:'"),
        (False, "no next transaction, got SGON"),
        (False, "abend ASRA, got none"),
    ]
    assert first["map"] == "SIGNMAP" and first["next_transaction"] == "SGON"
    assert [(c["passed"], c["text"]) for c in second["checks"]] == [
        (True, "field MSG to contain 'not found'"),
        (False, "field MSG not to contain 'not found', got 'User not found'"),
        (False, "programs BANKMENU, got BANKSGN"),
    ]
    assert third["passed"] is True
    assert third["programs"] == ["BANKSGN", "BANKMENU"]
    assert any("Alice Martin" in row for row in third["screen"])
    assert document["passed"] is False


def test_a_program_that_cannot_run_abends_the_task_and_says_why(
    bank: Path, tmp_path: Path
):
    document = _run(bank, Programs(compiles=False), tmp_path)
    assert document["turns"][0]["abend"] == "AEI0"
    assert document["problems"][:2] == [
        "BANKSGN did not compile:",
        "BANK.cbl:1: error: no",
    ]

    (bank / "src" / "BANKSGN.cbl").unlink()
    document = _run(bank, Programs(), tmp_path)
    assert document["problems"] == ["no source for program BANKSGN under PROGRAMS"]

    (bank / "src" / "BANKSGN.cbl").write_text(
        "       IDENTIFICATION DIVISION.\n       PROGRAM-ID. BANKSGN.\n"
    )
    document = _run(bank, Programs(), tmp_path)
    assert document["turns"][0]["abend"] == "AEI0"
    assert document["problems"]


def test_an_abend_nobody_expected_fails_the_turn(bank: Path, tmp_path: Path):
    text = (
        SCENARIO.split("TURN")[0].replace("TRANSACTION SGON RUNS BANKSGN\n", "")
        + "TRANSACTION OPEN RUNS BANKSGN\n"
    ).replace("START SGON", "START OPEN")
    text += 'TURN "the sign-on screen"\n    EXPECT MAP SIGNMAP\nTURN "the next key"\n'
    document = _run(bank, Programs(), tmp_path, text)

    first, second = document["turns"]
    assert first["passed"] is True
    # BANKSGN returned TRANSID SGON, which nothing runs here.
    assert second["programs"] == [] and second["passed"] is False
    assert second["checks"][-1]["text"] == (
        "the task abended with ATNI, no program runs transaction SGON"
    )

    expected = text + "    EXPECT ABEND ATNI\n"
    assert _run(bank, Programs(), tmp_path, expected)["passed"] is True

    document = _run(bank, Programs(compiles=False), tmp_path, text)
    assert document["turns"][0]["checks"][-1]["text"] == (
        "the task abended with AEI0, which no EXPECT ABEND line expects"
    )


def test_a_program_that_ends_badly_is_a_problem(bank: Path, tmp_path: Path):
    document = _run(bank, Programs(exit_code=3), tmp_path)
    assert "BANKSGN ended with exit code 3 libcob: boom" in document["problems"]
    assert "BANKSGN:  FAIL: a check" in document["problems"]
    assert document["passed"] is False


def test_csd_routes_the_start_transaction_and_resolves_the_file_alias(
    bank: Path, tmp_path: Path
):
    (bank / "resources.csd").write_text(
        "DEFINE TRANSACTION(SGON) GROUP(BANK) PROGRAM(BANKSGN)\n"
        "DEFINE FILE(USERS) GROUP(BANK) DSNAME(BANK.USERS.KSDS)\n",
        encoding="utf-8",
    )
    setup = SCENARIO.split('TURN "the sign-on screen"')[0].replace(
        "TRANSACTION SGON RUNS BANKSGN", 'RESOURCES "resources.csd"'
    )
    document = _run(
        bank,
        Programs(),
        tmp_path,
        setup
        + 'TURN "open"\n    EXPECT MAP SIGNMAP\n'
        + 'TURN "sign on"\n    TYPE "ALICE" INTO USERID\n'
        + "    EXPECT PROGRAMS BANKSGN BANKMENU\n"
        + '    EXPECT FIELD UNAME TO BE "Alice Martin"\n',
    )

    assert document["problems"] == []
    assert document["passed"] is True


def test_cli_passes_timeout_and_reports_turns_skipped_after_return(
    bank: Path, tmp_path: Path, monkeypatch, capsys
):
    from lucille.mock.runtime import toolchain

    class ReturningPrograms(Programs):
        WORK_ROOT = tmp_path

        def ensure_toolchain(self):
            pass

        def run_binary(self, binary, *, timeout_seconds, broker_handler):
            assert timeout_seconds == 7
            return super().run_binary(
                binary, timeout_seconds=timeout_seconds, broker_handler=broker_handler
            )

        def banksgn(self, task, commarea, aid):
            if not commarea:
                super().banksgn(task, commarea, aid)
            else:
                assert self.ask(task, "RETURN", LINE="1").status == "0"

    programs = ReturningPrograms()
    monkeypatch.setattr(toolchain, "active", lambda: programs)
    scenario = bank / "return.screens"
    scenario.write_text(
        SCENARIO.split('TURN "the sign-on screen"')[0]
        + 'TURN "open"\n    EXPECT MAP SIGNMAP\n'
        + 'TURN "return without refreshing the screen"\n'
        + "    EXPECT MAP SIGNMAP\n    EXPECT NO NEXT TRANSACTION\n"
        + 'TURN "never reached"\n    EXPECT MAP SIGNMAP\n',
        encoding="utf-8",
    )

    assert main(["screens", str(scenario), "--json", "--timeout", "7"]) == 1
    document = json.loads(capsys.readouterr().out)
    first, second, third = document["turns"]
    assert document["problems"] == []
    assert document["passed"] is False
    assert first["passed"] and second["passed"]
    assert second["screen"] == first["screen"]
    assert second["next_transaction"] is None
    assert (third["ran"], third["passed"], third["checks"]) == (False, False, [])
    assert programs.compiled == ["BANKSGN"]


def test_the_calls_a_check_refused_are_named_once_in_order():
    from lucille.mock.analysis.refusal import RefusalReason
    from lucille.mock.engine.screen_chain import _suite_text, _unmocked_calls

    fix = '    MOCK CALL "{}"\n        MOVE 0 TO RETURN-CODE\n    END-MOCK'
    checked = SimpleNamespace(
        unmocked_reasons={
            0: [
                RefusalReason("UNMOCKED_CALL", "m", fix.format("DATECHK")),
                RefusalReason("UNMOCKED_CICS", "m", '    MOCK CICS "X"'),
                RefusalReason("UNMOCKED_CALL", "m", None),
            ]
        },
        problems=[
            "refused (UNMOCKED_CALL): TESTCASE 'task' runs the real program "
            '"DATECHK", but its CALL ...',
            fix.format("CEEDAYS"),
            fix.format("DATECHK"),
        ],
    )
    assert _unmocked_calls(checked) == ["DATECHK", "CEEDAYS"]
    assert _unmocked_calls(SimpleNamespace(unmocked_reasons={}, problems=[])) == []
    assert _suite_text("P", "A", "B", {"DATECHK": "DATECHK.cbl"}) == (
        'TESTSUITE "P"\n\nTESTCASE "task"\n'
        '    USE REAL CALL "DATECHK" FROM "DATECHK.cbl"\n'
        "    PERFORM A THRU B\n"
    )


def test_a_callee_linked_from_outside_the_programs_folder_is_not_copied(
    tmp_path: Path,
):
    programs = tmp_path / "src"
    programs.mkdir()
    outside = tmp_path / "elsewhere.cbl"
    outside.write_text("secret")
    try:
        (programs / "DATECHK.cbl").symlink_to(outside)
    except OSError:
        pytest.skip("symbolic links need a privilege here")
    (programs / "OWN.cbl").write_text("own")
    builder = ProgramBuilder(Programs(), tmp_path / "work", [programs], [])
    folder = tmp_path / "cut"
    folder.mkdir()
    linked: dict[str, str] = {}
    assert builder._link_calls(["DATECHK", "OWN"], linked, folder)
    assert linked == {"OWN": "OWN.cbl"}
    assert not (folder / "DATECHK.cbl").exists()


def test_a_callee_linked_inside_the_programs_folder_is_copied_from_its_target(
    tmp_path: Path,
):
    programs = tmp_path / "src"
    (programs / "lib").mkdir(parents=True)
    target = programs / "lib" / "real.cbl"
    target.write_text("real")
    try:
        (programs / "DATECHK.cbl").symlink_to(target)
    except OSError:
        pytest.skip("symbolic links need a privilege here")
    builder = ProgramBuilder(Programs(), tmp_path / "work", [programs], [])
    # The path the copy reads is the resolved one, so a link swapped after
    # the check is not followed.
    assert builder._own_source("DATECHK") == target.resolve()
    folder = tmp_path / "cut"
    folder.mkdir()
    linked: dict[str, str] = {}
    assert builder._link_calls(["DATECHK"], linked, folder)
    assert (folder / "DATECHK.cbl").read_text() == "real"
