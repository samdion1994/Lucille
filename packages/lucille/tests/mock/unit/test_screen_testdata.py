"""A scenario's `TESTDATA "<folder>"` line (`lucille.mock.engine.screen_testdata`):
which CICS files a `lu testdata --encoding ascii` folder answers, and what
makes the folder a problem. No compiler."""

import json
from pathlib import Path

import pytest

from lucille.mock.cli.commands.screens import _text_report
from lucille.mock.cli.main import main
from lucille.mock.dsl.screen_script import ScreenScriptError, parse_screens
from lucille.mock.engine.screen_chain import build_session
from lucille.mock.engine.screen_testdata import MANIFEST, served_files

CSD = """\
DEFINE TRANSACTION(ACCT) GROUP(APP) PROGRAM(ACCTPGM)
DEFINE FILE(ACCTS) GROUP(APP)
       DSNAME(APP.ACCT.KSDS)
DEFINE FILE(USERS) GROUP(APP)
       DSNAME(APP.USERS.KSDS)
"""

SCENARIO = """\
SCREENS "accounts"
RESOURCES "app.csd"
TESTDATA "data"
START ACCT

TURN "the first screen"
"""

ACCOUNTS = b"000001A.........." + b"000002C.........."


def _folder(tmp_path: Path, **changes: object) -> Path:
    (tmp_path / "app.csd").write_text(CSD)
    data = tmp_path / "data"
    data.mkdir()
    (data / "APP.ACCT.PS").write_bytes(ACCOUNTS)
    entry = {
        "file": "APP.ACCT.PS",
        "dataset": "APP.ACCT.KSDS",
        "records": 2,
        "record_length": 17,
        "key": [0, 6],
    }
    document = {"version": 1, "encoding": "ascii", "files": [entry]}
    for name, value in changes.items():
        (entry if name in entry else document)[name] = value
    (data / MANIFEST).write_text(json.dumps(document))
    return tmp_path


def _problems(tmp_path: Path, text: str = SCENARIO, **options: bool) -> list[str]:
    return build_session(parse_screens(text), tmp_path, **options)[1]


def test_a_file_the_csd_names_takes_the_folders_records(tmp_path: Path) -> None:
    base = _folder(tmp_path)
    data: list[str] = []
    session, problems = build_session(parse_screens(SCENARIO), base, data=data)
    assert problems == []
    assert data == ["ACCTS: 2 records of APP.ACCT.KSDS from APP.ACCT.PS (lu testdata)"]
    store = session.vsam_store
    assert store is not None
    store.open("APP.ACCT.KSDS", "INPUT")
    assert store.read_key("APP.ACCT.KSDS", b"000002").record == ACCOUNTS[17:]


def test_a_file_line_keeps_its_own_data(tmp_path: Path) -> None:
    base = _folder(tmp_path)
    (base / "mine.dat").write_bytes(b"000009Z..........")
    text = SCENARIO.replace(
        "START", 'FILE ACCTS FROM "mine.dat" RECORD 17 KEY 1 6 FIXED\nSTART'
    )
    session, problems = build_session(parse_screens(text), base)
    # The folder then answers no file, which is said.
    assert len(problems) == 1 and "gives the session no data" in problems[0]
    store = session.vsam_store
    assert store is not None
    store.open("APP.ACCT.KSDS", "INPUT")
    assert store.read_key("APP.ACCT.KSDS", b"000009").record is not None


def test_a_file_line_keeps_its_dataset_for_every_cics_file_over_it(
    tmp_path: Path,
) -> None:
    base = _folder(tmp_path)
    (base / "app.csd").write_text(
        CSD + "DEFINE FILE(ACCTALT) GROUP(APP)\n       DSNAME(APP.ACCT.KSDS)\n"
    )
    (base / "mine.dat").write_bytes(b"000009Z..........")
    text = SCENARIO.replace(
        "START", 'FILE ACCTS FROM "mine.dat" RECORD 17 KEY 1 6 FIXED\nSTART'
    )
    session, problems = build_session(parse_screens(text), base)
    assert len(problems) == 1 and "gives the session no data" in problems[0]
    store = session.vsam_store
    assert store is not None
    store.open("APP.ACCT.KSDS", "INPUT")
    assert store.read_key("APP.ACCT.KSDS", b"000009").record is not None
    assert store.read_key("APP.ACCT.KSDS", b"000001").record is None


def test_two_records_with_one_key_are_a_problem_not_a_crash(tmp_path: Path) -> None:
    base = _folder(tmp_path)
    (base / "data" / "APP.ACCT.PS").write_bytes(ACCOUNTS[:17] * 2)
    problems = _problems(base)
    assert len(problems) == 1
    assert problems[0].startswith("line 3: TESTDATA 'data': ACCTS: ")


def test_the_flat_file_name_is_found_too(tmp_path: Path) -> None:
    base = _folder(tmp_path)
    served, problems = served_files(
        "data", 3, base, {"LOAD": "app.acct.ps"}, set(), mainframe_signs=False
    )
    assert problems == [] and [item.cics_file for item in served] == ["LOAD"]


@pytest.mark.parametrize(
    ("changes", "said"),
    [
        ({"encoding": "ebcdic"}, "written for z/OS (EBCDIC)"),
        ({"version": 2}, "is not one this version reads"),
        ({"key": None}, "has no record key"),
        ({"key": [12, 6]}, "has no record key"),
        ({"record_length": 0}, "does not give its file name and record length"),
        ({"file": "GONE"}, "no file GONE in the folder"),
        ({"file": "../app.csd"}, "no file ../app.csd in the folder"),
        ({"record_length": 16, "key": [0, 6]}, "not a whole number of 16-byte"),
        ({"dataset": "APP.OTHER", "file": "APP.ACCT.PS"}, "no data"),
    ],
)
def test_what_makes_the_folder_a_problem(
    tmp_path: Path, changes: dict[str, object], said: str
) -> None:
    problems = _problems(_folder(tmp_path, **changes))
    assert len(problems) == 1
    assert said in problems[0] and "line 3: TESTDATA 'data'" in problems[0]


def test_a_folder_that_is_missing_or_has_no_manifest(tmp_path: Path) -> None:
    (tmp_path / "app.csd").write_text(CSD)
    assert "no such folder" in _problems(tmp_path)[0]
    (tmp_path / "data").mkdir()
    assert "lu testdata --encoding ascii --out" in _problems(tmp_path)[0]
    (tmp_path / "data" / MANIFEST).write_text("{not json")
    assert "cannot be read" in _problems(tmp_path)[0]
    (tmp_path / "data" / MANIFEST).write_text(
        json.dumps({"version": 1, "encoding": "ascii", "files": ["x", {"file": 1}]})
    )
    assert "no data" in _problems(tmp_path)[0]


def test_mainframe_signs_cannot_read_the_folder(tmp_path: Path) -> None:
    problems = _problems(_folder(tmp_path), mainframe_signs=True)
    assert len(problems) == 1 and "--signs mainframe" in problems[0]


def test_one_testdata_line(tmp_path: Path) -> None:
    script = parse_screens(SCENARIO)
    assert script.testdata == ("data", 3)
    with pytest.raises(ScreenScriptError, match="line 4: one TESTDATA"):
        parse_screens(SCENARIO.replace("START", 'TESTDATA "more"\nSTART'))
    with pytest.raises(ScreenScriptError, match="line 3: one TESTDATA"):
        parse_screens(SCENARIO.replace('TESTDATA "data"', "TESTDATA"))


def test_the_command_reports_the_folder_before_any_compiler(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    base = _folder(tmp_path, encoding="ebcdic")
    scenario = base / "a.screens"
    scenario.write_text(SCENARIO)
    assert main(["screens", str(scenario)]) == 1
    assert "written for z/OS (EBCDIC)" in capsys.readouterr().out
    assert main(["screens", str(scenario), "--signs", "mainframe"]) == 1
    capsys.readouterr()


def test_the_report_lists_the_files_served() -> None:
    text = _text_report(
        {"name": "s", "turns": [], "problems": [], "data": ["ACCTS: 2 records"]},
        False,
    )
    assert "  data  ACCTS: 2 records" in text


def test_a_link_that_cannot_resolve_is_a_problem_not_a_crash(tmp_path: Path) -> None:
    base = _folder(tmp_path, file="LOOP")
    (base / "data" / "LOOP").symlink_to("LOOP")
    served, problems = served_files(
        "data", 3, base, {"ACCTS": "LOOP"}, set(), mainframe_signs=False
    )
    assert served == []
    assert len(problems) == 1 and "LOOP" in problems[0]


def test_the_folders_names_reach_the_report_as_one_plain_line(tmp_path: Path) -> None:
    base = _folder(tmp_path, file="APP.ACCT.PS", dataset="FAKE\nPASS\x1b[2J")
    served, problems = served_files(
        "data", 3, base, {"ACCTS": "APP.ACCT.PS"}, set(), mainframe_signs=False
    )
    assert problems == []
    assert [item.note(2) for item in served] == [
        "ACCTS: 2 records of FAKE?PASS?[2J from APP.ACCT.PS (lu testdata)"
    ]
    (tmp_path / "b").mkdir()
    base2 = _folder(tmp_path / "b", file="GONE\x1b[2J")
    _, problems = served_files(
        "data", 3, base2, {"ACCTS": "GONE\x1b[2J"}, set(), mainframe_signs=False
    )
    assert problems == [
        "line 3: TESTDATA 'data': ACCTS: no file GONE?[2J in the folder"
    ]
