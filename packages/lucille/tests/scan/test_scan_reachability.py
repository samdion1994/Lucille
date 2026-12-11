"""Tests for ``lucille.scan.reachability``."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from dataclasses import FrozenInstanceError
from pathlib import Path

import pytest

from lucille.scan import flows, reachability, store
from lucille.scan.api import scan_repository
from lucille.scan.reachability import (
    EntryRef,
    Unreachable,
    has_flows,
    reached_by,
    unreachable,
)

COPYBOOK = """\
       01  WORK-REC.
           05  WORK-ID             PIC 9(6).
"""

MAINPGM = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. MAINPGM.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       COPY WORKREC.
       PROCEDURE DIVISION.
       MAIN-PARA.
           CALL 'MIDPGM'
           STOP RUN.
"""

MIDPGM = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. MIDPGM.
       PROCEDURE DIVISION.
       MAIN-PARA.
           CALL 'DEEPPGM'
           CALL 'SHAREDPGM'
           GOBACK.
"""

DEEPPGM = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. DEEPPGM.
       PROCEDURE DIVISION.
       MAIN-PARA.
           GOBACK.
"""

SHAREDPGM = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SHAREDPGM.
       PROCEDURE DIVISION.
       MAIN-PARA.
           GOBACK.
"""

CYC1 = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. CYC1.
       PROCEDURE DIVISION.
       MAIN-PARA.
           CALL 'CYC2'
           GOBACK.
"""

CYC2 = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. CYC2.
       PROCEDURE DIVISION.
       MAIN-PARA.
           CALL 'CYC1'
           GOBACK.
"""

DEAD1 = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. DEAD1.
       PROCEDURE DIVISION.
       MAIN-PARA.
           CALL 'DEAD2'
           GOBACK.
"""

DEAD2 = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. DEAD2.
       PROCEDURE DIVISION.
       MAIN-PARA.
           CALL 'DEAD1'
           GOBACK.
"""

ORPHAN = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. ORPHAN.
       PROCEDURE DIVISION.
       MAIN-PARA.
           STOP RUN.
"""

CICSOWN = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. CICSOWN.
       PROCEDURE DIVISION.
       MAIN-PARA.
           EXEC CICS RETURN END-EXEC.
"""

REXX_ORPHAN = """\
/* REXX */
say "unused"
exit 0
"""

JOB1 = """\
//JOB1     JOB (ACCT),'MAIN'
//S1       EXEC PGM=MAINPGM
//INDD     DD DSN=PROD.IN,DISP=SHR
"""

JOB2 = """\
//JOB2     JOB (ACCT),'SHARED'
//S1       EXEC PGM=SHAREDPGM
"""

JOBCYC = """\
//JOBCYC   JOB (ACCT),'CYCLE'
//S1       EXEC PGM=CYC1
"""

UTIL_PROC = """\
//UTILPROC PROC
//S1       EXEC PGM=IEFBR14
//         PEND
"""

CSD = """\
DEFINE TRANSACTION(TXN1) GROUP(APP) PROGRAM(SHAREDPGM)
"""


def _write(root: Path, rel: str, text: str) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _file_id(con: sqlite3.Connection, path: str) -> int:
    row = con.execute("SELECT id FROM files WHERE path = ?", (path,)).fetchone()
    assert row is not None, f"missing file {path}"
    return int(row[0])


@pytest.fixture(scope="module")
def scanned_db(tmp_path_factory: pytest.TempPathFactory) -> Path:
    root = tmp_path_factory.mktemp("reach_repo")
    _write(root, "copy/WORKREC.cpy", COPYBOOK)
    _write(root, "src/MAINPGM.cbl", MAINPGM)
    _write(root, "src/MIDPGM.cbl", MIDPGM)
    _write(root, "src/DEEPPGM.cbl", DEEPPGM)
    _write(root, "src/SHAREDPGM.cbl", SHAREDPGM)
    _write(root, "src/CYC1.cbl", CYC1)
    _write(root, "src/CYC2.cbl", CYC2)
    _write(root, "src/DEAD1.cbl", DEAD1)
    _write(root, "src/DEAD2.cbl", DEAD2)
    _write(root, "src/ORPHAN.cbl", ORPHAN)
    _write(root, "src/CICSOWN.cbl", CICSOWN)
    _write(root, "rexx/ORPHANRX.rexx", REXX_ORPHAN)
    _write(root, "jcl/JOB1.jcl", JOB1)
    _write(root, "jcl/JOB2.jcl", JOB2)
    _write(root, "jcl/JOBCYC.jcl", JOBCYC)
    _write(root, "jcl/UTILPROC.proc", UTIL_PROC)
    _write(root, "defs/APP.csd", CSD)
    db_path = tmp_path_factory.mktemp("reach_db") / "scan.db"
    scan_repository(root, db_path)
    return db_path


def test_unreachable_lists_only_unreached_program_files_sorted(
    scanned_db: Path,
) -> None:
    with closing(sqlite3.connect(scanned_db)) as con:
        assert has_flows(con) is True
        found = unreachable(con)
        assert [(u.path, u.name) for u in found] == [
            ("rexx/ORPHANRX.rexx", "ORPHANRX"),
            ("src/DEAD1.cbl", "DEAD1"),
            ("src/DEAD2.cbl", "DEAD2"),
            ("src/ORPHAN.cbl", "ORPHAN"),
        ]
        for item in found:
            assert item.file_id == _file_id(con, item.path)
        assert reached_by(con, _file_id(con, "src/ORPHAN.cbl")) == []
        assert reached_by(con, _file_id(con, "src/DEAD1.cbl")) == []
        assert reached_by(con, _file_id(con, "src/DEAD2.cbl")) == []


def test_reached_by_multiple_entry_points_sorted_by_kind_name_path(
    scanned_db: Path,
) -> None:
    with closing(sqlite3.connect(scanned_db)) as con:
        fid = _file_id(con, "src/SHAREDPGM.cbl")
        assert reached_by(con, fid) == [
            EntryRef(kind="batch_job", name="JOB1", path="jcl/JOB1.jcl"),
            EntryRef(kind="batch_job", name="JOB2", path="jcl/JOB2.jcl"),
            EntryRef(kind="cics_transaction", name="TXN1", path="defs/APP.csd"),
        ]


def test_reached_by_nested_call(scanned_db: Path) -> None:
    with closing(sqlite3.connect(scanned_db)) as con:
        fid = _file_id(con, "src/DEEPPGM.cbl")
        assert reached_by(con, fid) == [
            EntryRef(kind="batch_job", name="JOB1", path="jcl/JOB1.jcl"),
        ]


def test_reached_call_cycle_is_safe_and_deduplicated(scanned_db: Path) -> None:
    with closing(sqlite3.connect(scanned_db)) as con:
        expected = [EntryRef(kind="batch_job", name="JOBCYC", path="jcl/JOBCYC.jcl")]
        assert reached_by(con, _file_id(con, "src/CYC1.cbl")) == expected
        assert reached_by(con, _file_id(con, "src/CYC2.cbl")) == expected


def test_entry_point_own_program_file_is_reached_by_itself(scanned_db: Path) -> None:
    with closing(sqlite3.connect(scanned_db)) as con:
        fid = _file_id(con, "src/CICSOWN.cbl")
        assert all(u.file_id != fid for u in unreachable(con))
        assert reached_by(con, fid) == [
            EntryRef(kind="cics_program", name="CICSOWN", path="src/CICSOWN.cbl"),
        ]


def test_db_without_flows_tables_returns_empty() -> None:
    with closing(sqlite3.connect(":memory:")) as con:
        con.executescript(store.SCHEMA)
        con.execute(
            "INSERT INTO files (path, language, kind, name, sha256, mtime,"
            " parse_status) VALUES ('src/A.cbl', 'cobol', 'program', 'A',"
            " 'abc', 0.0, 'ok')"
        )
        assert has_flows(con) is False
        assert unreachable(con) == []
        assert reached_by(con, 1) == []


def test_empty_entry_points_table_returns_empty() -> None:
    with closing(sqlite3.connect(":memory:")) as con:
        con.executescript(store.SCHEMA)
        con.executescript(flows.SCHEMA)
        con.execute(
            "INSERT INTO files (path, language, kind, name, sha256, mtime,"
            " parse_status) VALUES ('src/A.cbl', 'cobol', 'program', 'A',"
            " 'abc', 0.0, 'ok')"
        )
        assert reachability.has_flow_tables(con) is True
        assert has_flows(con) is False
        assert unreachable(con) == []
        assert reached_by(con, 1) == []


def test_partial_flow_schema_returns_false() -> None:
    with closing(sqlite3.connect(":memory:")) as con:
        con.execute(
            "CREATE TABLE entry_points (id INTEGER PRIMARY KEY, kind TEXT,"
            " name TEXT, file_id INTEGER, programs_json TEXT, detail_json TEXT)"
        )
        con.execute(
            "INSERT INTO entry_points VALUES (1, 'batch_job', 'J1', 1, '[]', '{}')"
        )
        assert reachability.has_flow_tables(con) is False
        assert has_flows(con) is False
        assert unreachable(con) == []
        assert reached_by(con, 1) == []


def test_hand_built_dedup_sorting_null_leaves_and_row_factory() -> None:
    with closing(sqlite3.connect(":memory:")) as con:
        con.executescript(store.SCHEMA)
        con.executescript(flows.SCHEMA)
        files = [
            (1, "jcl/B.jcl", "jcl", "job", "JOBB"),
            (2, "jcl/A.jcl", "jcl", "job", "JOBB"),
            (3, "src/OWN.cbl", "cobol", "program", "OWN"),
            (4, "src/TARGET.cbl", "cobol", "program", "TARGET"),
            (5, "src/Z_ORPHAN.cbl", "cobol", "program", "Z_ORPHAN"),
            (6, "src/A_ORPHAN.cbl", "cobol", "program", "A_ORPHAN"),
            (7, "copy/BOOK.cpy", "cobol", "copybook", "BOOK"),
            (8, "jcl/P.proc", "jcl", "proc", "P"),
        ]
        con.executemany(
            "INSERT INTO files (id, path, language, kind, name, sha256, mtime,"
            " parse_status) VALUES (?, ?, ?, ?, ?, 'sha', 0.0, 'ok')",
            files,
        )
        # Two jobs with the same name in different files, plus a program entry
        # point whose file_id also shows up as a member row (must deduplicate).
        con.executemany(
            "INSERT INTO entry_points (id, kind, name, file_id, programs_json,"
            " detail_json) VALUES (?, ?, ?, ?, '[]', '{}')",
            [
                (1, "batch_job", "JOBB", 1),
                (2, "batch_job", "JOBB", 2),
                (3, "cics_program", "OWN", 3),
                (4, "cics_program", "OWN", 3),
            ],
        )
        con.executemany(
            "INSERT INTO flow_nodes (id, entry_point_id, parent_id, depth, name,"
            " kind, via, file_id, resolution, seen, category, detail_json)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'resolved', 0, ?, '{}')",
            [
                (1, 1, None, 0, "JOBB", "job", None, 1, None),
                (2, 1, 1, 1, "TARGET", "program", "executes", 4, "programs"),
                # Leaf with file_id=NULL must not break NOT EXISTS in unreachable().
                (
                    3,
                    1,
                    2,
                    2,
                    "PROD.DS",
                    "dataset",
                    "depends_on_dataset",
                    None,
                    "datasets",
                ),
                (4, 2, None, 0, "JOBB", "job", None, 2, None),
                (5, 2, 4, 1, "TARGET", "program", "executes", 4, "programs"),
                (6, 3, None, 0, "OWN", "program", None, 3, None),
                (7, 3, 6, 1, "OWN", "program", "calls", 3, "programs"),
                (8, 3, 6, 1, "TARGET", "program", "calls", 4, "programs"),
                (9, 4, None, 0, "OWN", "program", None, 3, None),
            ],
        )
        con.row_factory = sqlite3.Row

        assert has_flows(con) is True
        assert unreachable(con) == [
            Unreachable(file_id=6, name="A_ORPHAN", path="src/A_ORPHAN.cbl"),
            Unreachable(file_id=5, name="Z_ORPHAN", path="src/Z_ORPHAN.cbl"),
        ]
        assert reached_by(con, 4) == [
            EntryRef(kind="batch_job", name="JOBB", path="jcl/A.jcl"),
            EntryRef(kind="batch_job", name="JOBB", path="jcl/B.jcl"),
            EntryRef(kind="cics_program", name="OWN", path="src/OWN.cbl"),
        ]
        # Entry point's own file_id deduplicated across duplicate entry_points and member row.
        assert reached_by(con, 3) == [
            EntryRef(kind="cics_program", name="OWN", path="src/OWN.cbl"),
        ]
        # Unknown file_id returns empty list.
        assert reached_by(con, 9999) == []


def test_dataclasses_are_frozen() -> None:
    ref = EntryRef(kind="batch_job", name="JOB1", path="jcl/JOB1.jcl")
    item = Unreachable(file_id=1, name="ORPHAN", path="src/ORPHAN.cbl")
    with pytest.raises(FrozenInstanceError):
        ref.name = "OTHER"  # type: ignore[misc]
    with pytest.raises(FrozenInstanceError):
        item.name = "OTHER"  # type: ignore[misc]
    assert reachability.EntryRef is EntryRef
    assert reachability.Unreachable is Unreachable
