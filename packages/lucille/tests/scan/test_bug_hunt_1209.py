"""Regression tests for the copybook / scan database / lucille.toml findings
of the 2026-12-09 bug hunt (fixtures in ``fixtures/bug_hunt_1209``)."""

from __future__ import annotations

import shutil
import sqlite3
import time
from pathlib import Path
from typing import Any

import pytest

from lucille.core.config import migrate_command
from lucille.scan import cli as scan_cli
from lucille.scan import runner

FIXTURES = Path(__file__).parent / "fixtures" / "bug_hunt_1209"


def _copy(tmp_path: Path, name: str) -> Path:
    target = tmp_path / name
    shutil.copytree(FIXTURES / name, target)
    return target


def _rows(db: Path, sql: str, *args: Any) -> list[tuple[Any, ...]]:
    con = sqlite3.connect(db)
    try:
        return con.execute(sql, args).fetchall()
    finally:
        con.close()


def _scan(root: Path, results: bool = True) -> Path:
    db = root / "lucille-connections.db"
    runner.scan_repository(root, db, jobs=1, store_results=results)
    return db


def test_external_copybook_folder_is_searched_and_fingerprinted(tmp_path: Path) -> None:
    # 1
    base = _copy(tmp_path, "01-external-copybook-path")
    root = base / "checkout"
    db = _scan(root)
    assert _rows(db, "SELECT resolution FROM connections WHERE type='includes'") == [
        ("external",)
    ]
    assert _rows(db, "SELECT parse_status FROM files WHERE kind='program'") == [("ok",)]
    member = base / "shared" / "copy" / "EXTREC.cpy"
    time.sleep(0.01)
    member.write_text(member.read_text() + "           05 EX-C   PIC X(20).\n")
    db = _scan(root)
    sql = "SELECT length FROM data_items WHERE qualified_name = 'EX-REC'"
    assert _rows(db, sql) == [(27,)]


@pytest.mark.parametrize(
    ("case", "member"), [("free", "FREC"), ("debug", "DBGREC"), ("define", "PRODREC")]
)
def test_config_parse_settings_reach_the_copy_rows(
    tmp_path: Path, case: str, member: str
) -> None:
    # 2
    root = _copy(tmp_path, "02-config-parse-settings") / case
    db = _scan(root, results=False)
    includes = _rows(db, "SELECT target_name FROM connections WHERE type='includes'")
    assert includes == [(member,)]
    unused = _rows(db, "SELECT name FROM unused_code WHERE kind='copybook'")
    assert (member,) not in unused


def test_migrated_cobol_yml_is_read(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # 3
    root = _copy(tmp_path, "03-migrated-config-rejected")
    assert migrate_command([str(root)]) == 0
    text = (root / "lucille.toml").read_text()
    assert "[cobol.project]" in text and 'copybook_path = ["copy"]' in text
    from lucille.cobol.api import load_project_config

    assert load_project_config(root).copybook_path


def test_unreadable_config_fails_the_scan(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # 3: an unknown key emptied every field and the scan still exited 0
    root = _copy(tmp_path, "03-migrated-config-rejected")
    (root / "lucille.toml").write_text('[cobol]\ncopybook_paths = ["copy"]\n')
    code = scan_cli.main([str(root), "--no-progress", "--no-results"])
    out = capsys.readouterr()
    assert code == 1
    assert "config: NOT READ" in out.out and "copybook_paths" in out.err


def test_copybook_folders_the_config_leaves_out_still_count(tmp_path: Path) -> None:
    # 4
    root = _copy(tmp_path, "04-partial-copybook-path")
    db = _scan(root)
    names = {n for (n,) in _rows(db, "SELECT qualified_name FROM data_items")}
    assert {"RA-REC", "RB-REC"} <= names


def test_missing_copybook_does_not_inline_a_program(tmp_path: Path) -> None:
    # 5
    root = _copy(tmp_path, "05-copy-resolves-to-program")
    db = _scan(root)
    caller = _rows(
        db,
        "SELECT d.qualified_name FROM data_items d JOIN files f ON f.id = d.file_id"
        " WHERE f.path = 'src/CALLER.cbl'",
    )
    assert caller == []
    calls = _rows(
        db,
        "SELECT t.path FROM connections c JOIN files t ON t.id = c.target_file_id"
        " WHERE c.type = 'calls'",
    )
    assert calls == [("src/CUSTMNT.cbl",)]


def test_same_named_programs_keep_their_own_starters(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # 7
    from lucille.scan import metrics_cli

    root = _copy(tmp_path, "06-duplicate-program-names")
    db = _scan(root, results=False)
    texts = dict(
        _rows(
            db,
            "SELECT f.path, s.text FROM summaries s JOIN files f ON f.id = s.file_id"
            " WHERE f.name = 'UTIL'",
        )
    )
    assert "Started by job J2" not in texts["app1/cbl/UTIL.cbl"]
    assert "Started by job J2" in texts["app2/cbl/UTIL.cbl"]
    assert metrics_cli.main(["UTIL", "--db", str(db)]) == 0
    assert "2 files are named UTIL" in capsys.readouterr().out


def test_copy_of_library_takes_the_library_folder(tmp_path: Path) -> None:
    # 8
    root = _copy(tmp_path, "07-copy-of-library")
    db = _scan(root)
    target = _rows(
        db,
        "SELECT t.path FROM connections c JOIN files t ON t.id = c.target_file_id"
        " WHERE c.type = 'includes'",
    )
    assert target == [("LIBB/RECA.cpy",)]
    assert _rows(db, "SELECT length FROM data_items WHERE qualified_name='RB-TWO'") == [
        (9,)
    ]


def test_bundled_cics_copybooks_expand(tmp_path: Path) -> None:
    # 6
    root = _copy(tmp_path, "08-bundled-cics-copybooks")
    db = _scan(root, results=False)
    assert _rows(db, "SELECT parse_status, error FROM files WHERE kind='program'") == [
        ("ok", None)
    ]
