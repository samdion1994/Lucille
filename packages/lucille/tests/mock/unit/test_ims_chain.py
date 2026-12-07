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
