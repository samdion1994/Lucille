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
from lucille.mock.engine.screen_testdata import MANIFEST, save_files, served_files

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
        (
            {"file": "../app.csd"},
            "../app.csd in testdata.json is not a plain file name",
        ),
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


# -- alternate index paths --------------------------------------------------

PATH_CSD = CSD + ("DEFINE FILE(ACCTAIX) GROUP(APP)\n       DSNAME(APP.ACCT.PATH)\n")


def _path_folder(tmp_path: Path, unique: bool = False) -> Path:
    base = _folder(
        tmp_path,
        paths=[
            {
                "dataset": "APP.ACCT.PATH",
                "base": "APP.ACCT.KSDS",
                "key": [6, 1],
                "unique": unique,
            }
        ],
    )
    (base / "app.csd").write_text(PATH_CSD)
    return base


def test_a_path_is_served_from_its_base_by_the_alternate_key(tmp_path: Path) -> None:
    base = _path_folder(tmp_path, unique=True)
    data: list[str] = []
    session, problems = build_session(parse_screens(SCENARIO), base, data=data)
    assert problems == []
    assert (
        "ACCTAIX: 2 records of APP.ACCT.KSDS by the unique alternate key at 7 "
        "for 1 (path APP.ACCT.PATH) from APP.ACCT.PS (lu testdata)"
    ) in data
    # Both CICS files read one store file: a change through one shows in the other.
    assert session.file_to_dsname["ACCTAIX"] == session.file_to_dsname["ACCTS"]
    resp, out = session.execute_command("READ", {"FILE": "ACCTAIX", "RIDFLD": "C"})
    assert resp == 0 and out["INTO"].encode("latin-1") == ACCOUNTS[17:]
    assert session.record_key("ACCTAIX", ACCOUNTS[17:]) == b"C"
    assert session.record_key("ACCTS", ACCOUNTS[17:]) == b"000002"


def test_a_path_over_a_file_the_folder_lacks_is_not_served(tmp_path: Path) -> None:
    base = _folder(
        tmp_path,
        paths=[{"dataset": "APP.ACCT.PATH", "base": "APP.OTHER", "key": [6, 1]}],
    )
    (base / "app.csd").write_text(PATH_CSD)
    data: list[str] = []
    _, problems = build_session(parse_screens(SCENARIO), base, data=data)
    assert problems == [] and len(data) == 1


def test_an_alternate_key_past_the_record_is_a_problem(tmp_path: Path) -> None:
    base = _folder(
        tmp_path,
        paths=[{"dataset": "APP.ACCT.PATH", "base": "APP.ACCT.KSDS", "key": [10, 9]}],
    )
    (base / "app.csd").write_text(PATH_CSD)
    problems = _problems(base)
    assert len(problems) == 1 and "does not fit a record" in problems[0]


def test_a_malformed_path_entry_is_left_out(tmp_path: Path) -> None:
    base = _folder(
        tmp_path,
        paths=[
            {"dataset": "APP.ACCT.PATH", "base": "APP.ACCT.KSDS", "key": [6, 0]},
            "not an entry",
        ],
    )
    (base / "app.csd").write_text(PATH_CSD)
    data: list[str] = []
    build_session(parse_screens(SCENARIO), base, data=data)
    assert len(data) == 1


# -- --save-data ------------------------------------------------------------


def _changed_session(tmp_path: Path) -> object:
    base = _folder(tmp_path)
    (base / "data" / "README.md").write_text("notes\n")
    session, problems = build_session(parse_screens(SCENARIO), base)
    assert problems == []
    resp, _ = session.execute_command(
        "WRITE", {"FILE": "ACCTS", "FROM": "000003N..........", "RIDFLD": "000003"}
    )
    assert resp == 0
    return session


def test_save_data_writes_the_records_the_scenario_left(tmp_path: Path) -> None:
    session = _changed_session(tmp_path)
    out = tmp_path / "saved"
    lines = save_files(tmp_path / "data", out, session.vsam_store, session.data_sources)
    assert lines == ["saved APP.ACCT.PS: 3 records"]
    assert (out / "APP.ACCT.PS").read_bytes() == ACCOUNTS + b"000003N.........."
    assert (out / "README.md").read_text() == "notes\n"
    manifest = json.loads((out / MANIFEST).read_text())
    assert manifest["files"][0]["records"] == 3
    # The folder it read is left as it was.
    assert (tmp_path / "data" / "APP.ACCT.PS").read_bytes() == ACCOUNTS
    # A folder it wrote can be written again.
    assert save_files(tmp_path / "data", out, session.vsam_store, session.data_sources)


def test_save_data_refuses_the_folder_itself_and_a_foreign_one(tmp_path: Path) -> None:
    session = _changed_session(tmp_path)
    store, sources = session.vsam_store, session.data_sources
    same = save_files(tmp_path / "data", tmp_path / "data", store, sources)
    assert isinstance(same, str) and "that is the TESTDATA folder" in same
    other = tmp_path / "other"
    other.mkdir()
    (other / "mine.txt").write_text("keep")
    foreign = save_files(tmp_path / "data", other, store, sources)
    assert isinstance(foreign, str) and "would not write" in foreign
    assert sorted(p.name for p in other.iterdir()) == ["mine.txt"]


def test_save_data_needs_a_testdata_line(tmp_path: Path) -> None:
    base = _folder(tmp_path)
    text = SCENARIO.replace('TESTDATA "data"\n', "")
    script = base / "s.screens"
    script.write_text(text)
    code = main(["screens", str(script), "--save-data", str(base / "out")])
    assert code != 0
    assert not (base / "out").exists()


def test_the_command_adds_what_it_saved_to_the_report(tmp_path: Path) -> None:
    from types import SimpleNamespace

    from lucille.mock.cli.commands.screens import _save_data

    session = _changed_session(tmp_path)
    script = parse_screens(SCENARIO)
    result = SimpleNamespace(problems=[], data=["served"], passed=True)
    args = SimpleNamespace(save_data=str(tmp_path / "saved"))
    _save_data(args, script, tmp_path, session, result)
    assert result.data == ["served", "saved APP.ACCT.PS: 3 records"]
    args = SimpleNamespace(save_data=str(tmp_path / "data"))
    _save_data(args, script, tmp_path, session, result)
    assert len(result.problems) == 1 and "TESTDATA folder" in result.problems[0]


# -- CodeRabbit round 1 on PR 120 ---------------------------------------------


def test_a_path_and_its_base_browse_apart(tmp_path: Path) -> None:
    # One store file, two CICS files: a browse through the path does not move
    # the browse through the base.
    session, problems = build_session(parse_screens(SCENARIO), _path_folder(tmp_path))
    assert problems == []
    run = session.execute_command
    assert run("STARTBR", {"FILE": "ACCTS", "RIDFLD": "000001"})[0] == 0
    assert run("STARTBR", {"FILE": "ACCTAIX", "RIDFLD": "C"})[0] == 0
    resp, out = run("READNEXT", {"FILE": "ACCTS"})
    assert resp == 0 and out["INTO"].encode("latin-1") == ACCOUNTS[:17]
    resp, out = run("READNEXT", {"FILE": "ACCTAIX"})
    assert resp == 0 and out["INTO"].encode("latin-1") == ACCOUNTS[17:]
    assert run("ENDBR", {"FILE": "ACCTAIX"})[0] == 0
    resp, out = run("READNEXT", {"FILE": "ACCTS"})
    assert resp == 0 and out["INTO"].encode("latin-1") == ACCOUNTS[17:]


def test_a_delete_through_a_path_finds_the_record_by_the_alternate_key(
    tmp_path: Path,
) -> None:
    base = _path_folder(tmp_path, unique=True)
    session, problems = build_session(parse_screens(SCENARIO), base)
    assert problems == []
    assert session.execute_command("DELETE", {"FILE": "ACCTAIX", "RIDFLD": "C"})[0] == 0
    assert (
        session.execute_command("READ", {"FILE": "ACCTS", "RIDFLD": "000002"})[0] == 13
    )
    assert (
        session.execute_command("READ", {"FILE": "ACCTS", "RIDFLD": "000001"})[0] == 0
    )
    # A primary key is no alternate key: nothing has the alternate key "0".
    assert (
        session.execute_command("DELETE", {"FILE": "ACCTAIX", "RIDFLD": "0"})[0] == 13
    )


def test_a_delete_by_a_non_unique_key_takes_the_first_and_says_dupkey(
    tmp_path: Path,
) -> None:
    base = _path_folder(tmp_path)
    (base / "data" / "APP.ACCT.PS").write_bytes(ACCOUNTS + b"000003C..........")
    session, problems = build_session(parse_screens(SCENARIO), base)
    assert problems == []
    assert (
        session.execute_command("DELETE", {"FILE": "ACCTAIX", "RIDFLD": "C"})[0] == 15
    )
    assert (
        session.execute_command("READ", {"FILE": "ACCTS", "RIDFLD": "000002"})[0] == 13
    )
    assert (
        session.execute_command("READ", {"FILE": "ACCTS", "RIDFLD": "000003"})[0] == 0
    )


def test_save_data_refuses_a_saved_folder_holding_another_file(tmp_path: Path) -> None:
    session = _changed_session(tmp_path)
    store, sources = session.vsam_store, session.data_sources
    out = tmp_path / "saved"
    assert not isinstance(save_files(tmp_path / "data", out, store, sources), str)
    (out / "mine.txt").write_text("keep")
    refused = save_files(tmp_path / "data", out, store, sources)
    assert isinstance(refused, str) and "mine.txt" in refused
    assert (out / "mine.txt").read_text() == "keep"


def test_save_data_refuses_a_link_in_the_folder(tmp_path: Path) -> None:
    session = _changed_session(tmp_path)
    store, sources = session.vsam_store, session.data_sources
    out = tmp_path / "saved"
    out.mkdir()
    victim = tmp_path / "victim.txt"
    victim.write_text("keep")
    try:
        (out / "APP.ACCT.PS").symlink_to(victim)
    except OSError:
        pytest.skip("symbolic links need a privilege here")
    refused = save_files(tmp_path / "data", out, store, sources)
    assert isinstance(refused, str) and "APP.ACCT.PS" in refused
    assert victim.read_text() == "keep"


def test_save_data_writes_under_the_manifest_name_of_a_linked_file(
    tmp_path: Path,
) -> None:
    base = _folder(tmp_path)
    data = base / "data"
    (data / "APP.ACCT.PS").rename(data / "real.dat")
    try:
        (data / "APP.ACCT.PS").symlink_to("real.dat")
    except OSError:
        pytest.skip("symbolic links need a privilege here")
    session, problems = build_session(parse_screens(SCENARIO), base)
    assert problems == []
    run = session.execute_command
    assert (
        run(
            "WRITE", {"FILE": "ACCTS", "FROM": "000003N..........", "RIDFLD": "000003"}
        )[0]
        == 0
    )
    out = tmp_path / "saved"
    lines = save_files(data, out, session.vsam_store, session.data_sources)
    assert lines == ["saved APP.ACCT.PS: 3 records"]
    assert (out / "APP.ACCT.PS").read_bytes() == ACCOUNTS + b"000003N.........."
    assert not (out / "real.dat").exists()


def test_save_data_leaves_out_files_the_manifest_does_not_name(tmp_path: Path) -> None:
    session = _changed_session(tmp_path)
    (tmp_path / "data" / "scratch.bin").write_bytes(b"x")
    out = tmp_path / "saved"
    save_files(tmp_path / "data", out, session.vsam_store, session.data_sources)
    assert sorted(p.name for p in out.iterdir()) == [
        "APP.ACCT.PS",
        "README.md",
        MANIFEST,
    ]


def test_a_save_cut_short_leaves_no_manifest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from lucille.mock.engine import screen_testdata

    session = _changed_session(tmp_path)
    store, sources = session.vsam_store, session.data_sources
    out = tmp_path / "saved"
    save_files(tmp_path / "data", out, store, sources)
    real = screen_testdata._write_atomic

    def failing(path: Path, data: bytes) -> None:
        if path.name == "APP.ACCT.PS":
            raise OSError("disk full")
        real(path, data)

    monkeypatch.setattr(screen_testdata, "_write_atomic", failing)
    with pytest.raises(OSError):
        save_files(tmp_path / "data", out, store, sources)
    assert not (out / MANIFEST).exists()
    assert (out / ".lu-saving").exists()
    monkeypatch.setattr(screen_testdata, "_write_atomic", real)
    # The next save writes the folder again.
    assert save_files(tmp_path / "data", out, store, sources) == [
        "saved APP.ACCT.PS: 3 records"
    ]


def test_a_save_that_cannot_write_keeps_the_scenario_report(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    from lucille.mock.cli.commands.screens import _save_data
    from lucille.mock.engine import screen_testdata

    def failing(*_: object) -> None:
        raise PermissionError("read-only")

    monkeypatch.setattr(screen_testdata, "save_files", failing)
    session = _changed_session(tmp_path)
    result = SimpleNamespace(problems=[], data=[], passed=True)
    args = SimpleNamespace(save_data=str(tmp_path / "out"))
    script = SimpleNamespace(testdata=("data", 3))
    # The error becomes a problem of the result, which is still reported.
    _save_data(args, script, tmp_path, session, result)
    assert result.problems == [
        f"--save-data {tmp_path / 'out'}: cannot write it: read-only"
    ]


# -- CodeRabbit round 2 on PR 120 ---------------------------------------------


@pytest.mark.parametrize("name", ["../APP.ACCT.PS", "sub/APP.ACCT.PS", "..", "a\\b"])
def test_a_manifest_file_name_with_a_folder_part_is_a_problem(
    tmp_path: Path, name: str
) -> None:
    # `--save-data` writes each file back under its manifest name.
    problems = _problems(_folder(tmp_path, file=name))
    assert any("is not a plain file name" in problem for problem in problems)


def test_a_save_takes_out_what_a_save_cut_short_left(tmp_path: Path) -> None:
    session = _changed_session(tmp_path)
    store, sources = session.vsam_store, session.data_sources
    out = tmp_path / "saved"
    save_files(tmp_path / "data", out, store, sources)
    (out / ".lu-save-abc123").write_bytes(b"half")
    assert save_files(tmp_path / "data", out, store, sources) == [
        "saved APP.ACCT.PS: 3 records"
    ]
    assert not (out / ".lu-save-abc123").exists()


def test_two_datasets_on_one_linked_file_are_staged_apart(tmp_path: Path) -> None:
    base = _folder(tmp_path)
    data = base / "data"
    try:
        (data / "APP.USERS.PS").symlink_to("APP.ACCT.PS")
    except OSError:
        pytest.skip("symbolic links need a privilege here")
    document = json.loads((data / MANIFEST).read_text())
    document["files"].append(
        dict(document["files"][0], file="APP.USERS.PS", dataset="APP.USERS.KSDS")
    )
    (data / MANIFEST).write_text(json.dumps(document))
    session, problems = build_session(parse_screens(SCENARIO), base)
    assert problems == []
    run = session.execute_command
    assert (
        run(
            "WRITE", {"FILE": "ACCTS", "FROM": "000003N..........", "RIDFLD": "000003"}
        )[0]
        == 0
    )
    assert run("READ", {"FILE": "USERS", "RIDFLD": "000003"})[0] == 13
    assert run("READ", {"FILE": "USERS", "RIDFLD": "000001"})[0] == 0


def test_a_keyless_delete_takes_what_its_own_file_read(tmp_path: Path) -> None:
    session, problems = build_session(parse_screens(SCENARIO), _path_folder(tmp_path))
    assert problems == []
    run = session.execute_command
    assert run("READ", {"FILE": "ACCTS", "RIDFLD": "000001", "UPDATE": ""})[0] == 0
    assert run("READ", {"FILE": "ACCTAIX", "RIDFLD": "C"})[0] == 0
    # The read through the path does not change what ACCTS deletes.
    assert run("DELETE", {"FILE": "ACCTS"})[0] == 0
    assert run("READ", {"FILE": "ACCTS", "RIDFLD": "000001"})[0] == 13
    assert run("READ", {"FILE": "ACCTS", "RIDFLD": "000002"})[0] == 0


def test_save_data_never_writes_over_a_folder_that_is_no_earlier_save(
    tmp_path: Path,
) -> None:
    session = _changed_session(tmp_path)
    store, sources = session.vsam_store, session.data_sources
    out = tmp_path / "saved"
    out.mkdir()
    (out / "README.md").write_text("mine")
    refused = save_files(tmp_path / "data", out, store, sources)
    assert isinstance(refused, str) and "no earlier save" in refused
    assert (out / "README.md").read_text() == "mine"


def test_a_finished_save_leaves_no_mark(tmp_path: Path) -> None:
    session = _changed_session(tmp_path)
    out = tmp_path / "saved"
    save_files(tmp_path / "data", out, session.vsam_store, session.data_sources)
    assert not (out / ".lu-saving").exists()


# -- CodeRabbit round 4 on PR 120 ---------------------------------------------


def test_two_clusters_loaded_from_one_file_are_staged_apart(tmp_path: Path) -> None:
    base = _folder(tmp_path)
    data = base / "data"
    document = json.loads((data / MANIFEST).read_text())
    document["files"].append(dict(document["files"][0], dataset="APP.USERS.KSDS"))
    (data / MANIFEST).write_text(json.dumps(document))
    session, problems = build_session(parse_screens(SCENARIO), base)
    assert problems == []
    run = session.execute_command
    assert (
        run(
            "WRITE", {"FILE": "ACCTS", "FROM": "000003N..........", "RIDFLD": "000003"}
        )[0]
        == 0
    )
    assert run("READ", {"FILE": "USERS", "RIDFLD": "000003"})[0] == 13
    # One file cannot hold both clusters once they differ: the save says so.
    refused = save_files(
        data, tmp_path / "saved", session.vsam_store, session.data_sources
    )
    assert isinstance(refused, str) and "one file cannot hold both" in refused
    assert not (tmp_path / "saved").exists()


@pytest.mark.parametrize("name", [".lu-saving", ".lu-save-x", MANIFEST])
def test_a_manifest_file_name_a_save_keeps_for_itself_is_a_problem(
    tmp_path: Path, name: str
) -> None:
    problems = _problems(_folder(tmp_path, file=name))
    assert any("is not a plain file name" in problem for problem in problems)


def test_a_file_name_with_a_folder_part_is_a_problem_even_when_not_served(
    tmp_path: Path,
) -> None:
    base = _folder(tmp_path)
    data = base / "data"
    document = json.loads((data / MANIFEST).read_text())
    document["files"].append(
        dict(document["files"][0], file="nested/B", dataset="APP.NOBODY.KSDS")
    )
    (data / MANIFEST).write_text(json.dumps(document))
    problems = _problems(base)
    assert len(problems) == 1 and "nested/B" in problems[0]


def test_a_save_stopped_before_any_file_can_be_finished(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from lucille.mock.engine import screen_testdata

    session = _changed_session(tmp_path)
    store, sources = session.vsam_store, session.data_sources
    out = tmp_path / "saved"

    def stopped(path: Path, data: bytes) -> None:
        (path.parent / ".lu-save-abc").write_bytes(data)
        raise OSError("killed")

    monkeypatch.setattr(screen_testdata, "_write_atomic", stopped)
    with pytest.raises(OSError):
        save_files(tmp_path / "data", out, store, sources)
    assert sorted(p.name for p in out.iterdir()) == [".lu-save-abc", ".lu-saving"]
    monkeypatch.undo()
    assert save_files(tmp_path / "data", out, store, sources) == [
        "saved APP.ACCT.PS: 3 records"
    ]


def test_a_keyless_delete_never_takes_a_record_another_file_deleted(
    tmp_path: Path,
) -> None:
    session, problems = build_session(
        parse_screens(SCENARIO), _path_folder(tmp_path, unique=True)
    )
    assert problems == []
    run = session.execute_command
    assert run("READ", {"FILE": "ACCTAIX", "RIDFLD": "C", "UPDATE": ""})[0] == 0
    assert run("DELETE", {"FILE": "ACCTS", "RIDFLD": "000002"})[0] == 0
    assert (
        run(
            "WRITE", {"FILE": "ACCTS", "FROM": "000002D..........", "RIDFLD": "000002"}
        )[0]
        == 0
    )
    # ACCTAIX read the deleted record, not the new one with its key.
    assert run("DELETE", {"FILE": "ACCTAIX"})[0] != 0
    assert run("READ", {"FILE": "ACCTS", "RIDFLD": "000002"})[0] == 0


# -- CodeRabbit round 5 on PR 120 ---------------------------------------------


def test_a_files_value_that_is_no_list_is_a_problem_not_a_crash(tmp_path: Path) -> None:
    problems = _problems(_folder(tmp_path, files=1))
    assert len(problems) == 1 and "does not list its files" in problems[0]


@pytest.mark.parametrize("name", [".LU-SAVING", "TestData.json"])
def test_a_reserved_name_in_another_case_is_a_problem(
    tmp_path: Path, name: str
) -> None:
    problems = _problems(_folder(tmp_path, file=name))
    assert any("is not a plain file name" in problem for problem in problems)


def test_two_layouts_of_one_unchanged_file_save_with_their_own_counts(
    tmp_path: Path,
) -> None:
    # 34 bytes: two records of 17, or one of 34.
    base = _folder(tmp_path)
    data = base / "data"
    document = json.loads((data / MANIFEST).read_text())
    document["files"].append(
        dict(
            document["files"][0],
            dataset="APP.USERS.KSDS",
            record_length=34,
            records=1,
        )
    )
    (data / MANIFEST).write_text(json.dumps(document))
    session, problems = build_session(parse_screens(SCENARIO), base)
    assert problems == []
    out = tmp_path / "saved"
    lines = save_files(data, out, session.vsam_store, session.data_sources)
    assert lines == ["saved APP.ACCT.PS: 2 records"]
    saved = json.loads((out / MANIFEST).read_text())
    assert [entry["records"] for entry in saved["files"]] == [2, 1]
    assert (out / "APP.ACCT.PS").read_bytes() == ACCOUNTS


def test_a_failed_scenario_is_not_saved(tmp_path: Path) -> None:
    from types import SimpleNamespace

    from lucille.mock.cli.commands.screens import _save_data

    session = _changed_session(tmp_path)
    result = SimpleNamespace(problems=["an abend"], data=[], passed=False)
    args = SimpleNamespace(save_data=str(tmp_path / "saved"))
    _save_data(args, parse_screens(SCENARIO), tmp_path, session, result)
    assert not (tmp_path / "saved").exists()
    assert result.problems == ["an abend"]
    assert result.data == [
        f"--save-data {tmp_path / 'saved'}: not written, the scenario failed"
    ]
