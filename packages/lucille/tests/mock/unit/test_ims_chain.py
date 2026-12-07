"""What `prepare_ims_session` finds wrong in an IMS scenario's setup lines,
before anything is compiled (`lucille.mock.engine.ims_chain`)."""

import shutil
from pathlib import Path

from lucille.mock.dsl.screen_script import parse_screens
from lucille.mock.engine.ims_chain import prepare_ims_session

EXAMPLE = Path(__file__).parents[3] / "examples" / "mock" / "ims-screens"


def _prepare(tmp_path: Path, replace: tuple[str, str] = ("", "")):
    shutil.copytree(EXAMPLE, tmp_path / "app")
    text = (tmp_path / "app" / "accounts.screens").read_text()
    return prepare_ims_session(parse_screens(text.replace(*replace)), tmp_path / "app")


def test_the_example_sets_up_cleanly(tmp_path: Path):
    session, problems = _prepare(tmp_path)
    assert problems == []
    assert session.transactions["ACCTUPD"].spa == 80
    assert session.transactions["ACCTINQ"].program == "ACCTINQ"
    assert session.screen.mod == "ACCTOUT"
    assert "ACCTDB" in session.databases


def test_a_missing_folder(tmp_path: Path):
    _, problems = _prepare(tmp_path, ('MFS "mfs"', 'MFS "nowhere"'))
    assert "MFS 'nowhere': no such folder or file" in problems


def test_a_database_with_no_dbd_or_no_file(tmp_path: Path):
    _, problems = _prepare(
        tmp_path,
        (
            'DATABASE ACCTDB FROM "data/acctdb.txt"',
            'DATABASE OTHERDB FROM "data/acctdb.txt"\n'
            'DATABASE ACCTDB FROM "data/none.txt"',
        ),
    )
    assert any("DATABASE OTHERDB: no DBD OTHERDB" in p for p in problems)
    assert any("DATABASE ACCTDB: no 'data/none.txt'" in p for p in problems)


def test_no_transaction_and_an_unknown_start_format(tmp_path: Path):
    _, problems = _prepare(
        tmp_path,
        ('RESOURCES "ims/ACCTGEN.gen"\n', ""),
    )
    assert any(p.startswith("no transaction is known") for p in problems)
    _, problems = _prepare(
        tmp_path / "again", ("START FORMAT ACCTOUT", "START FORMAT NOSUCH")
    )
    assert any("NOSUCH" in p for p in problems)


def test_what_a_turn_types_must_be_what_the_screen_can_send(tmp_path: Path):
    from lucille.mock.engine.ims_chain import _unknown_fields
    from lucille.mock.runtime.ims_session import unformatted

    session, _ = _prepare(tmp_path)
    script = parse_screens(
        'SCREENS "s"\nMFS "m"\nSTART FORMAT ACCTOUT\n'
        'TURN "a"\n    TYPE "x" INTO NAME\n    TYPE "100001" INTO ACCTNO\n'
        'TURN "b"\n    TYPE "free text"\n'
    )
    protected, free = script.turns

    assert _unknown_fields(protected, session) == [
        "line 4: TYPE INTO NAME: field NAME of format ACCTF is protected "
        "(ATTR=PROT), so no one can type in it"
    ]
    assert _unknown_fields(free, session)[0].startswith(
        'line 7: TYPE "<text>" with no INTO: the screen sends its input message'
    )
    session.screen = unformatted(["HELLO"])
    assert _unknown_fields(free, session) == []
    assert "has no input message (MID)" in _unknown_fields(protected, session)[0]


class _Entry:
    def __init__(self, name: str, using: list[str]):
        self.entry_name, self.using_parameters = name, using


class _Program:
    def __init__(self, entries, using):
        self._entries, self._using = entries, using

    def get_entry_statements(self):
        return self._entries

    def get_division(self, name):
        return self

    def get_metadata(self, key):
        return self._using


def test_the_pcbs_come_from_dlitcbl_else_the_procedure_division():
    from lucille.mock.engine.screen_chain import ims_entry_using

    dlitcbl = _Program([_Entry("DLITCBL", ["io-pcb", "db-pcb"])], ["X"])
    other = _Program([_Entry("UTILITY", ["OTHER-PCB"])], ["IO-PCB", "DB-PCB"])

    assert ims_entry_using(dlitcbl) == ("IO-PCB", "DB-PCB")
    assert ims_entry_using(other) == ("IO-PCB", "DB-PCB")


def test_an_ims_program_with_exec_cics_is_refused_before_it_runs(tmp_path: Path):
    from lucille.mock.engine.screen_chain import ProgramBuilder

    source = tmp_path / "MIXED.cbl"
    source.write_text(
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. MIXED.\n"
        "       PROCEDURE DIVISION.\n"
        "       MAIN-PARA.\n"
        "           EXEC CICS RETURN END-EXEC.\n"
        "           GOBACK.\n"
    )
    work = tmp_path / "work"
    work.mkdir()

    def check(ims: bool) -> object:
        builder = ProgramBuilder(None, work, [tmp_path], [], ims=ims)  # type: ignore[arg-type]
        return builder._check("MIXED", source, work)

    assert not isinstance(check(False), list)  # a CICS task answers it
    problems = check(True)
    assert isinstance(problems, list)
    assert any("CICS" in line for line in problems)
