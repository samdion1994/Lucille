"""The incremental scan's caches: copybook COPY lists kept in the database
(``copy_members``) and each directory's copybook search order."""

from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path

import pytest

from lucille.scan import api, context, runner, store
from lucille.scan.discover import Source

PROGRAM = """       IDENTIFICATION DIVISION.
       PROGRAM-ID. {name}.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       COPY OUTER.
       PROCEDURE DIVISION.
           GOBACK.
"""


def _write(root: Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    _write(root, "cbl/PROGA.cbl", PROGRAM.format(name="PROGA"))
    _write(root, "cbl/PROGB.cbl", PROGRAM.format(name="PROGB"))
    _write(root, "cpy/OUTER.cpy", "       COPY INNER.\n")
    _write(root, "cpy/INNER.cpy", "       01  A PIC X.\n")
    return root


def _members(db: Path) -> dict[str, list[str]]:
    con = sqlite3.connect(db)
    try:
        return {s: json.loads(m) for s, m in con.execute("SELECT * FROM copy_members")}
    finally:
        con.close()


def test_the_scan_keeps_what_each_copybook_names(repo: Path, tmp_path: Path) -> None:
    db = tmp_path / "scan.db"
    api.scan_repository(repo, db, jobs=1)
    assert sorted(map(sorted, _members(db).values())) == [[], ["INNER"]]
    tag = runner._members_tag()
    assert all(key.startswith(f"{tag}:") for key in _members(db))
    loaded = store.load_copy_members(db, tag)
    assert {f"{tag}:{k}": v for k, v in loaded.items()} == _members(db)


def test_lists_another_lucille_stored_are_read_again(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = tmp_path / "scan.db"
    api.scan_repository(repo, db, jobs=1)
    assert store.load_copy_members(db, "x0:0.0.0") == {}
    monkeypatch.setattr(runner, "_members_tag", lambda: "x0:0.0.0")
    parsed: list[str] = []
    real = context.members
    monkeypatch.setattr(
        context, "members", lambda text, rel: parsed.append(rel) or real(text, rel)
    )
    api.scan_repository(repo, db, incremental=True, jobs=1)
    # The scan keys a file by ``context.file_key`` (normcase: lower case on
    # Windows), and that key is the path it reads the member from.
    assert sorted(Path(p).name for p in parsed) == sorted(
        map(os.path.normcase, ["INNER.cpy", "OUTER.cpy"])
    )
    assert all(key.startswith("x0:0.0.0:") for key in _members(db))


def test_a_rescan_parses_only_changed_copybooks(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = tmp_path / "scan.db"
    api.scan_repository(repo, db, jobs=1)
    parsed: list[str] = []
    real = context.members

    def counting(text: str, rel: str) -> list[str]:
        parsed.append(Path(rel).name)
        return real(text, rel)

    monkeypatch.setattr(context, "members", counting)
    again = api.scan_repository(repo, db, incremental=True, jobs=1)
    assert again.detail["reused"] == 4
    assert parsed == []
    _write(repo, "cpy/OUTER.cpy", "       COPY INNER.\n       COPY OTHER.\n")
    edited = api.scan_repository(repo, db, incremental=True, jobs=1)
    assert parsed == [os.path.normcase("OUTER.cpy")]
    assert edited.detail["extracted"] == 3  # OUTER and both programs
    assert ["INNER", "OTHER"] in _members(db).values()


def test_a_database_without_the_table_is_still_reused(
    repo: Path, tmp_path: Path
) -> None:
    db = tmp_path / "scan.db"
    api.scan_repository(repo, db, jobs=1)
    con = sqlite3.connect(db)
    con.execute("DROP TABLE copy_members")
    con.commit()
    con.close()
    assert store.load_copy_members(db, runner._members_tag()) == {}
    again = api.scan_repository(repo, db, incremental=True, jobs=1)
    assert again.detail["reused"] == 4
    assert _members(db)


def test_unreadable_copy_members_are_ignored(tmp_path: Path) -> None:
    assert store.load_copy_members(tmp_path / "none.db") == {}
    db = tmp_path / "bad.db"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE copy_members (sha256 TEXT, members_json TEXT)")
    con.execute("INSERT INTO copy_members VALUES ('a', 'not json')")
    con.commit()
    con.close()
    assert store.load_copy_members(db) == {}


def test_a_directory_works_out_its_search_order_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []
    real = runner.nearest_dirs

    def counting(origin: str, dirs: list[str]) -> list[str]:
        calls.append(origin)
        return real(origin, dirs)

    monkeypatch.setattr(runner, "nearest_dirs", counting)
    inputs = runner._Inputs(copybook_dirs=[str(tmp_path / "a"), str(tmp_path / "b")])
    first = Source(tmp_path / "b" / "P1.cbl", "b/P1.cbl", "cobol", "program")
    second = Source(tmp_path / "b" / "P2.cbl", "b/P2.cbl", "cobol", "program")
    order = runner._copybook_dirs(first, inputs)
    order.append("changed by a caller")
    assert runner._copybook_dirs(second, inputs) == [
        str(tmp_path / "b"),
        str(tmp_path / "a"),
    ]
    assert calls == [str(tmp_path / "b")]
