"""A scan database keeps every index, even after bulk writes drop them."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

# -- a scan database's indexes ---------------------------------------------


PROGRAM = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SPEEDY.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT IN-FILE ASSIGN TO INDD.
       DATA DIVISION.
       FILE SECTION.
       FD  IN-FILE.
       01  IN-REC.
           05  IN-AMT          PIC 9(5).
       WORKING-STORAGE SECTION.
       01  WS-PGM              PIC X(8) VALUE 'SUBPGM'.
       01  WS-AMT              PIC 9(5).
       LINKAGE SECTION.
       01  LK-AMT              PIC 9(5).
       PROCEDURE DIVISION USING LK-AMT.
       MAIN-PARA.
           OPEN INPUT IN-FILE
           READ IN-FILE
           MOVE IN-AMT TO WS-AMT
           ADD WS-AMT TO LK-AMT
           CALL WS-PGM USING WS-AMT
           CLOSE IN-FILE
           GOBACK.
"""


def _indexes(db: Path) -> set[str]:
    con = sqlite3.connect(db)
    try:
        return {
            row[0]
            for row in con.execute(
                "SELECT name FROM sqlite_master WHERE type = 'index'"
                " AND name LIKE 'ix_%'"
            )
        }
    finally:
        con.close()


def test_a_scan_database_has_every_index(tmp_path: Path) -> None:
    from lucille.scan import results, store
    from lucille.scan.api import scan_repository

    (tmp_path / "SPEEDY.cbl").write_text(PROGRAM)
    db = tmp_path / "out.db"
    scan_repository(tmp_path, db, jobs=1)
    named = {
        part.split()[2]
        for part in (store.SCHEMA + ";" + results.SCHEMA).split(";")
        if part.strip().upper().startswith("CREATE INDEX")
    }
    assert named <= _indexes(db)
    # no temporary left (the scan lock file stays, empty, by design)
    assert [p.name for p in tmp_path.glob("out.db.*")] in ([], ["out.db.lock"])


def test_write_tables_rebuilds_its_indexes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from lucille.scan import results

    monkeypatch.setattr(results, "_BULK_FILES", -1)  # always the bulk path
    db = tmp_path / "out.db"
    con = sqlite3.connect(db)
    con.executescript(results.SCHEMA)
    con.execute("CREATE TABLE files (id INTEGER PRIMARY KEY, path TEXT, language TEXT)")
    con.execute("INSERT INTO files VALUES (1, 'A.cbl', 'cobol')")
    con.execute("DROP INDEX ix_data_items_name")  # as a stopped write left it
    con.commit()
    con.close()
    assert results.write_tables(db, tmp_path) == {"data_items": 0, "field_flows": 0}
    assert {
        "ix_data_items_name",
        "ix_data_items_file",
        "ix_field_flows_source",
        "ix_field_flows_target",
        "ix_field_flows_file",
    } <= _indexes(db)
