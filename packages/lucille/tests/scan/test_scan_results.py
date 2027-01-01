"""The scan stores each COBOL program's analysis results
(``lucille.scan.results``), and the commands that read every program
answer from them."""

from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from lucille.cobol.api import RESULTS_TABLE
from lucille.scan import results, runner

PROGRAM = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. {name}.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       COPY CUSTREC.
       01  WS-TOTAL            PIC 9(7).
       01  WS-COPY             PIC 9(7).
       PROCEDURE DIVISION.
       MAIN-PARA.
           MOVE CUST-BALANCE TO WS-TOTAL.
           MOVE WS-TOTAL TO WS-COPY.
           GOBACK.
"""

COPYBOOK = """\
       01  CUST-RECORD.
           05  CUST-ID         PIC X(6).
           05  CUST-BALANCE    PIC 9(7).
"""


def _checkout(tmp_path: Path) -> Path:
    root = tmp_path / "shop"
    (root / "src").mkdir(parents=True)
    (root / "copy").mkdir()
    for name in ("PROGA", "PROGB"):
        (root / "src" / f"{name}.cbl").write_text(PROGRAM.format(name=name))
    (root / "copy" / "CUSTREC.cpy").write_text(COPYBOOK)
    (root / "lucille.toml").write_text(
        '[cobol]\nversion = 1\n\n[cobol.project]\ncopybook_path = ["copy"]\n'
    )
    return root


def _rows(db: Path, sql: str) -> list[tuple[Any, ...]]:
    con = sqlite3.connect(db)
    try:
        return con.execute(sql).fetchall()
    finally:
        con.close()


def _reach(root: Path, *extra: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-P", "-m", "lucille", "cobol", "analyze", "reach"]
        + ["--all-paths", "CUST-BALANCE", ".", *extra],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.fixture(scope="module")
def scanned(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Path]:
    root = _checkout(tmp_path_factory.mktemp("results"))
    db = root / ".lucille" / "lucille-connections.db"
    summary = runner.scan_repository(root, db, jobs=1, store_results=True)
    assert summary.results["error"] is None
    assert summary.results["data_items"] and summary.results["field_flows"]
    return root, db


def test_the_scan_stores_data_items_and_field_flows(
    scanned: tuple[Path, Path],
) -> None:
    _root, db = scanned
    items = _rows(
        db,
        "SELECT program, qualified_name, level, offset, length FROM data_items"
        " WHERE name = 'CUST-BALANCE' ORDER BY program",
    )
    assert items == [
        ("PROGA", "CUST-RECORD.CUST-BALANCE", 5, 6, 7),
        ("PROGB", "CUST-RECORD.CUST-BALANCE", 5, 6, 7),
    ]
    flows = _rows(
        db,
        "SELECT program, source_field, target_field, kind, statement, paragraph"
        " FROM field_flows WHERE source_field = 'CUST-BALANCE' ORDER BY program",
    )
    assert flows == [
        ("PROGA", "CUST-BALANCE", "WS-TOTAL", "move", "MOVE", "MAIN-PARA"),
        ("PROGB", "CUST-BALANCE", "WS-TOTAL", "move", "MOVE", "MAIN-PARA"),
    ]
    stored = dict(_rows(db, "SELECT namespace, count(*) FROM file_results GROUP BY 1"))
    assert stored == {"graph": 2, "scan": 2}


def test_completed_cobol_results_allow_fresh_scan_reuse(
    scanned: tuple[Path, Path],
) -> None:
    root, db = scanned
    assert runner.scan_is_current(root, db, require_results=True)


def test_reach_answers_from_the_stored_results(scanned: tuple[Path, Path]) -> None:
    root, db = scanned
    parsed = _reach(root, "--no-disk-cache")
    before = _rows(db, "SELECT digest FROM file_results ORDER BY 1")
    stored = _reach(root)
    assert (stored.returncode, stored.stdout, stored.stderr) == (
        parsed.returncode,
        parsed.stdout,
        parsed.stderr,
    )
    assert "WS-COPY" in stored.stdout
    # Nothing new was stored: every program's result was already there,
    # under the settings this question used.
    assert _rows(db, "SELECT digest FROM file_results ORDER BY 1") == before


def test_an_incremental_scan_keeps_the_rows_of_unchanged_programs(
    tmp_path: Path,
) -> None:
    root = _checkout(tmp_path)
    db = root / ".lucille" / "lucille-connections.db"
    runner.scan_repository(root, db, jobs=1, store_results=True)
    changed = root / "src" / "PROGB.cbl"
    changed.write_text(changed.read_text().replace("WS-COPY", "WS-OTHER"))
    os.utime(changed, (2_000_000_000, 2_000_000_000))
    runner.scan_repository(root, db, jobs=1, incremental=True)
    # Without store_results the changed program has no rows; the other's
    # were carried over.
    programs = _rows(db, "SELECT DISTINCT program FROM field_flows")
    assert programs == [("PROGA",)]
    summary = runner.scan_repository(
        root, db, jobs=1, incremental=True, store_results=True
    )
    targets = _rows(
        db,
        "SELECT program, target_field FROM field_flows"
        " WHERE source_field = 'WS-TOTAL' ORDER BY program",
    )
    assert targets == [("PROGA", "WS-COPY"), ("PROGB", "WS-OTHER")]
    assert summary.results["error"] is None


def test_the_call_graph_command_runs_after_the_facts_are_stored(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``change-scope`` keeps each program's call-graph part as it goes, so
    ``copybook-impact`` is started only once it has ended."""
    from lucille.scan import results

    events: list[str] = []

    class Process:
        def __init__(self, command: list[str], **_: Any) -> None:
            self.name = command[6]
            events.append(f"start {self.name}")

        def wait(self, timeout: float | None = None) -> int:
            if f"end {self.name}" not in events:
                events.append(f"end {self.name}")
            return 0

    monkeypatch.setattr(results.subprocess, "Popen", Process)
    monkeypatch.setattr(results, "write_tables", lambda db, root, **_: {})
    assert results.fill(tmp_path, tmp_path / "x.db") == {"error": None}
    assert events.index("end change-scope") < events.index("start copybook-impact")
    assert events.index("start reach") < events.index("start change-scope")
    assert events[-1] == "end copybook-impact"


def _workers_of(command: list[str]) -> int:
    return int(command[command.index("--workers") + 1])


def test_the_started_together_commands_share_the_workers() -> None:
    """``reach`` and ``change-scope`` start together, so each gets half
    the scan's workers; ``copybook-impact``, started alone, gets them all."""
    from lucille.scan import results

    first, then = results._commands("x.db", workers=16)
    assert [_workers_of(command) for command in first] == [8, 8]
    assert [_workers_of(command) for command in then] == [16]


def test_the_worker_split_defaults_to_the_cpu_count(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from lucille.scan import results

    monkeypatch.setattr(os, "cpu_count", lambda: 10)
    first, then = results._commands("x.db")
    assert [_workers_of(command) for command in first] == [5, 5]
    assert [_workers_of(command) for command in then] == [10]


def test_the_worker_split_never_goes_below_one() -> None:
    from lucille.scan import results

    first, then = results._commands("x.db", workers=1)
    assert [_workers_of(command) for command in first] == [1, 1]
    assert [_workers_of(command) for command in then] == [1]


def test_a_command_that_cannot_start_is_told_and_the_rest_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from lucille.scan import results

    started: list[str] = []

    class Process:
        def __init__(self, command: list[str], **_: Any) -> None:
            if command[6] == "change-scope":
                raise OSError("no such interpreter")
            started.append(command[6])

        def wait(self, timeout: float | None = None) -> int:
            return 0

    monkeypatch.setattr(results.subprocess, "Popen", Process)
    monkeypatch.setattr(results, "write_tables", lambda db, root, **_: {})
    told = results.fill(tmp_path, tmp_path / "x.db")
    assert told["error"] == "cobol analyze change-scope: no such interpreter"
    assert started == ["reach", "copybook-impact"]


def test_the_scan_parses_each_program_for_the_call_graph_once(
    scanned: tuple[Path, Path],
) -> None:
    """After the scan the call-graph command finds every program's part."""
    root, db = scanned
    held = _rows(db, "SELECT path FROM file_results WHERE namespace = 'graph'")
    assert sorted(Path(p).name for (p,) in held) == ["PROGA.cbl", "PROGB.cbl"]


def test_no_results_leaves_the_tables_empty(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from lucille.scan.cli import main

    root = _checkout(tmp_path)
    db = root / ".lucille" / "lucille-connections.db"
    assert main([str(root), "--db", str(db), "--no-progress", "--no-results"]) == 0
    assert "results:" not in capsys.readouterr().out
    assert _rows(db, "SELECT count(*) FROM field_flows") == [(0,)]
    assert main([str(root), "--db", str(db), "--no-progress"]) == 0
    assert "results: " in capsys.readouterr().out
    assert _rows(db, "SELECT count(*) FROM field_flows")[0][0] > 0


def test_carry_keeps_the_two_newest_results_of_a_file(tmp_path: Path) -> None:
    old, new = tmp_path / "old.db", tmp_path / "new.db"
    con = sqlite3.connect(old)
    con.execute(RESULTS_TABLE)
    con.executemany(
        "INSERT INTO file_results VALUES (?, 'scan', '/shop/A.cbl', '{}', x'00')",
        [(f"digest-{index}",) for index in range(4)],
    )
    con.commit()
    con.close()
    con = sqlite3.connect(new)
    con.executescript(
        "CREATE TABLE files (id INTEGER PRIMARY KEY, path TEXT, sha256 TEXT,"
        " context TEXT);" + results.SCHEMA
    )
    results.carry(con, old)
    con.close()
    kept = _rows(new, "SELECT digest FROM file_results ORDER BY rowid")
    assert kept == [("digest-2",), ("digest-3",)]


def test_carry_from_a_database_without_pictures_keeps_its_results(
    tmp_path: Path,
) -> None:
    """A schema 8 database has no ``data_items.picture``: its unchanged
    files' items come over with an empty one, and the stored results with
    them (a failed item copy took both back)."""
    old, new = tmp_path / "old.db", tmp_path / "new.db"
    con = sqlite3.connect(old)
    con.execute(RESULTS_TABLE)
    con.execute(
        "INSERT INTO file_results VALUES ('d', 'scan', '/shop/A.cbl', '{}', x'00')"
    )
    con.executescript(
        "CREATE TABLE files (id INTEGER PRIMARY KEY, path TEXT, sha256 TEXT,"
        " context TEXT);"
        "INSERT INTO files VALUES (1, 'A.cbl', 'h', 'c');"
        "CREATE TABLE data_items (id INTEGER PRIMARY KEY, file_id INTEGER,"
        " program TEXT, qualified_name TEXT, name TEXT, level INTEGER,"
        " is_group INTEGER, record TEXT, offset INTEGER, length INTEGER,"
        " usage TEXT);"
        "INSERT INTO data_items VALUES (1, 1, 'A', 'R.X', 'X', 5, 0, 'R', 0, 2,"
        " 'DISPLAY');"
    )
    con.commit()
    con.close()
    con = sqlite3.connect(new)
    con.executescript(
        "CREATE TABLE files (id INTEGER PRIMARY KEY, path TEXT, sha256 TEXT,"
        " context TEXT);"
        "INSERT INTO files VALUES (7, 'A.cbl', 'h', 'c');" + results.SCHEMA
    )
    results.carry(con, old)
    con.close()
    assert _rows(new, "SELECT digest FROM file_results") == [("d",)]
    assert _rows(new, "SELECT file_id, name, picture FROM data_items") == [(7, "X", "")]


def _scope_db(path: Path, scope_id: int, statement_id: int, kept: bool) -> None:
    con = sqlite3.connect(path)
    con.executescript(results.SCHEMA)
    con.execute(
        "INSERT INTO scope_files"
        " (id, path, key, stamps, usable, is_copybook, units, unresolved)"
        " VALUES (?, '/shop/A.cbl', 'k', '{}', 1, 0, '[]', '[]')",
        (scope_id,),
    )
    con.execute(
        "INSERT INTO statements"
        " (id, file, seq, program, source_file, line, verb, verb_words, text,"
        " operands) VALUES (?, ?, 1, 'A', 'A.cbl', 1, 'MOVE', 'MOVE', 'MOVE', '[]')",
        (statement_id, scope_id),
    )
    con.execute(
        "INSERT INTO statement_operands VALUES (?, 'X', 'X', '[]')", (statement_id,)
    )
    con.execute("INSERT INTO scope_names VALUES (?, 'X')", (scope_id,))
    if kept:
        con.execute(
            "INSERT INTO scope_files"
            " (id, path, key, stamps, usable, is_copybook, units, unresolved)"
            " VALUES (2, '/shop/KEEP.cbl', 'k', '{}', 1, 0, '[]', '[]')"
        )
        con.execute(
            "INSERT INTO statements"
            " (id, file, seq, program, source_file, line, verb, verb_words, text,"
            " operands) VALUES (2, 2, 1, 'KEEP', 'KEEP.cbl', 1, 'MOVE', 'MOVE',"
            " 'MOVE', '[]')"
        )
        con.execute("INSERT INTO scope_names VALUES (2, 'KEEP-NAME')")
    con.commit()
    con.close()


def test_merge_sidecar_replaces_scope_rows_by_path_and_dedupes_results(
    tmp_path: Path,
) -> None:
    main, sidecar = tmp_path / "main.db", tmp_path / "sidecar.db"
    _scope_db(main, scope_id=1, statement_id=1, kept=True)
    _scope_db(sidecar, scope_id=5, statement_id=9, kept=False)
    con = sqlite3.connect(main)
    con.execute(
        "INSERT INTO file_results VALUES ('shared', 'scan', '/shop/A.cbl', '{}', x'00')"
    )
    con.commit()
    con.close()
    con = sqlite3.connect(sidecar)
    con.execute(
        "INSERT INTO file_results VALUES ('shared', 'scan', '/shop/A.cbl', '{}', x'01')"
    )
    con.execute(
        "INSERT INTO file_results VALUES ('fresh', 'scan', '/shop/A.cbl', '{}', x'02')"
    )
    con.commit()
    con.close()
    con = sqlite3.connect(main)
    results.merge_sidecar(con, sidecar)
    con.close()
    assert _rows(main, "SELECT digest FROM file_results ORDER BY digest") == [
        ("fresh",),
        ("shared",),
    ]
    # The sidecar's rows for A.cbl win; the carried KEEP.cbl rows stay.
    assert _rows(main, "SELECT id, path FROM scope_files ORDER BY path") == [
        (5, "/shop/A.cbl"),
        (2, "/shop/KEEP.cbl"),
    ]
    assert _rows(main, "SELECT id, file FROM statements ORDER BY id") == [
        (2, 2),
        (9, 5),
    ]
    assert _rows(main, "SELECT statement FROM statement_operands") == [(9,)]
    assert _rows(main, "SELECT file FROM scope_names ORDER BY file") == [(2,), (5,)]


def test_finalize_tables_records_a_command_error(tmp_path: Path) -> None:
    from lucille.scan import store

    db = tmp_path / "scan.db"
    con = sqlite3.connect(db)
    con.executescript(store.SCHEMA)
    con.executescript(results.SCHEMA)
    con.execute(
        "INSERT INTO scans (repo_root, mode, started_at, finished_at,"
        " lucille_version, detail_json) VALUES ('/shop', 'rebuild', 0, 0, '0', '{}')"
    )
    con.execute(
        "INSERT INTO files (path, name, language, kind, sha256, mtime, parse_status)"
        " VALUES ('A.cbl', 'A', 'cobol', 'program', 'h', 0, 'ok')"
    )
    con.commit()
    con.close()
    counts = results.finalize_tables(db, tmp_path, None, "reach: exited 1")
    assert counts["data_items"] == 0 and counts["field_flows"] == 0
    assert counts["error"] == "reach: exited 1"
    detail = _rows(db, "SELECT detail_json FROM scans ORDER BY id DESC LIMIT 1")[0][0]
    assert "reach: exited 1" in detail
