"""``FactsCache`` with a SQLite database as its store, and ``scan_files``
reading held results before it starts a worker."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from lucille.cobol import portfolio
from lucille.cobol._facts_cache import FactsCache, is_database, stamp

PROGRAM = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. {name}.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-A                PIC 9(7).
       01  WS-B                PIC 9(7).
       PROCEDURE DIVISION.
       MAIN-PARA.
           MOVE WS-A TO WS-B.
           GOBACK.
"""


def test_a_db_path_is_a_database_and_a_folder_is_not(tmp_path: Path) -> None:
    assert is_database(tmp_path / "lucille-connections.db")
    assert not is_database(tmp_path)
    (tmp_path / "odd.db").mkdir()
    assert not is_database(tmp_path / "odd.db")


def test_the_cache_in_a_database_checks_stamps(tmp_path: Path) -> None:
    db = tmp_path / "results.db"
    source = tmp_path / "A.cbl"
    source.write_text("one")
    cache = FactsCache(db, "scan", ())
    assert cache.get(str(source)) is None
    cache.put(str(source), {"value": 1}, {str(source): stamp(str(source))})
    assert cache.get(str(source)) == {"value": 1}
    assert FactsCache(db, "graph", ()).get(str(source)) is None
    source.write_text("changed")
    assert cache.get(str(source)) is None
    # Unreadable content is a miss, never an error.
    con = sqlite3.connect(db)
    con.execute("UPDATE file_results SET facts = x'00'")
    con.commit()
    con.close()
    source.write_text("one")
    assert cache.get(str(source)) is None


@pytest.mark.parametrize("store", ["cache", "results.db"])
def test_a_run_with_every_result_stored_starts_no_worker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, store: str
) -> None:
    files = []
    for name in ("PROGA", "PROGB"):
        path = tmp_path / f"{name}.cbl"
        path.write_text(PROGRAM.format(name=name))
        files.append(str(path))
    options = portfolio.ScanOptions(
        analyzers=("lineage",), cache_dir=str(tmp_path / store)
    )
    first = portfolio.scan_files(files, options, workers=2)
    assert not any(f.from_cache for f in first.files)

    def no_workers(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("a worker was started although nothing changed")

    monkeypatch.setattr("lucille.cobol._file_limits.run_with_timeouts", no_workers)
    again = portfolio.scan_files(files, options, workers=2)
    assert all(f.from_cache for f in again.files)
    assert [f.units[0].reports for f in again.files] == [
        f.units[0].reports for f in first.files
    ]


def test_only_the_changed_file_goes_to_a_worker(tmp_path: Path) -> None:
    files = []
    for name in ("PROGA", "PROGB", "PROGC"):
        path = tmp_path / f"{name}.cbl"
        path.write_text(PROGRAM.format(name=name))
        files.append(str(path))
    options = portfolio.ScanOptions(
        analyzers=("lineage",), cache_dir=str(tmp_path / "results.db")
    )
    portfolio.scan_files(files, options, workers=2)
    Path(files[1]).write_text(PROGRAM.format(name="PROGB").replace("WS-B", "WS-Z"))
    again = portfolio.scan_files(files, options, workers=2)
    assert [f.from_cache for f in again.files] == [True, False, True]
    assert [f.units[0].program_name for f in again.files] == [
        "PROGA",
        "PROGB",
        "PROGC",
    ]
