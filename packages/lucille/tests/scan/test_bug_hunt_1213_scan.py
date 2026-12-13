"""Regression tests for the 2026-12-13 scan bug hunt (REXX, copybook
twins, ``[cobol.limits]``, unused execs; fixtures in
``fixtures/bug_hunt_1213_scan``)."""

from __future__ import annotations

import shutil
import sqlite3
from pathlib import Path
from typing import Any

from lucille.jcl.api import launched_programs
from lucille.scan import rexx, runner

FIXTURES = Path(__file__).parent / "fixtures" / "bug_hunt_1213_scan"


def _scan(tmp_path: Path, name: str) -> sqlite3.Connection:
    root = tmp_path / "repo"
    shutil.copytree(FIXTURES / name, root)
    db = tmp_path / "scan.db"
    runner.scan_repository(root, db, jobs=1, store_results=True)
    return sqlite3.connect(db)


def _rows(con: sqlite3.Connection, sql: str) -> set[tuple[Any, ...]]:
    return {tuple(r) for r in con.execute(sql)}


def test_execio_diskw_is_a_write_of_the_dd(tmp_path: Path) -> None:
    con = _scan(tmp_path, "01-rexx-execio-write")
    touches = _rows(con, "SELECT dataset, job, ddname, mode FROM dataset_touches")
    assert ("PROD.REPORT.OUT", "RUNW", "OUTDD", "write") in touches
    assert ("PROD.REPORT.OUT", "RUNW", "OUTDD", "read") not in touches
    rows = _rows(con, "SELECT type, target_name FROM connections")
    assert ("COBOL_DATASET_WRITES", "PROD.REPORT.ALLOC") in rows


def test_copybook_twins_give_the_row_and_the_fields_of_one_file(
    tmp_path: Path,
) -> None:
    for case, path, length in (
        ("across-folders", "cpy2/CUSTREC.cpy", 4),
        ("same-folder", "cpy/CUSTREC.cpy", 2),
    ):
        con = _scan(tmp_path / case, f"02-copybook-case-extension/{case}")
        included = _rows(
            con,
            "SELECT f.path FROM connections c JOIN files f"
            " ON f.id = c.target_file_id WHERE c.type = 'includes'",
        )
        assert included == {(path,)}
        items = _rows(con, "SELECT length FROM data_items WHERE name = 'CUST-ID'")
        assert items == {(length,)}


def test_dsnrexx_message_strings_are_no_sql(tmp_path: Path) -> None:
    con = _scan(tmp_path, "03-rexx-messages-as-sql")
    types = {t for (t,) in con.execute("SELECT type FROM connections")}
    assert types == {"accesses_database"}


def test_sql_shape_is_needed_for_an_exec_string() -> None:
    found = rexx.extract_exec(
        "/* REXX */\n"
        'address dsnrexx "CONNECT DB2P"\n'
        "msg = 'Update the record and press Enter'\n"
        "sq = 'UPDATE PROD.ACCT SET BAL = 0'\n"
        'address dsnrexx "EXECSQL EXECUTE IMMEDIATE :sq"\n',
        "X.rexx",
        "X",
    )
    tables = {c.target_name for c in found.connections if c.type == "writes_table"}
    assert "THE" not in tables


def test_rexx_word_in_a_pl1_comment_keeps_it_pl1(tmp_path: Path) -> None:
    con = _scan(tmp_path, "04-sniff-rexx-word-in-comment")
    assert _rows(con, "SELECT language, kind FROM files") == {("pl1", "program")}


def test_exec_alloc_datasets_are_in_the_dataset_rows(tmp_path: Path) -> None:
    con = _scan(tmp_path, "05-rexx-alloc-not-in-metrics")
    rows = _rows(con, "SELECT type, target_name FROM connections")
    assert ("COBOL_DATASET_WRITES", "PROD.NEW.C") in rows
    assert ("COBOL_DATASET_READS", "PROD.A.B") in rows


def test_cobol_limits_cap_the_scan(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    shutil.copytree(FIXTURES / "06-limits-ignored", root)
    config = root / "pyproject.toml"
    # the 0.001 s timeout could stop the copybook too on a busy machine
    config.write_text(config.read_text().replace("timeout_seconds = 0.001\n", ""))
    db = tmp_path / "scan.db"
    runner.scan_repository(root, db, jobs=1)
    con = sqlite3.connect(db)
    status = dict(con.execute("SELECT path, error FROM files"))
    assert "max_file_bytes" in (status["cbl/P1.cbl"] or "")
    assert status["cpy/CUSTX.cpy"] is None


def test_cobol_limits_timeout_stops_a_file(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    shutil.copytree(FIXTURES / "06-limits-ignored", root)
    config = root / "pyproject.toml"
    config.write_text(config.read_text().replace("= 100\n", "= 100000\n"))
    db = tmp_path / "scan.db"
    runner.scan_repository(root, db, jobs=1)
    con = sqlite3.connect(db)
    status = dict(con.execute("SELECT path, error FROM files"))
    assert "timed out" in (status["cbl/P1.cbl"] or "")


def test_an_exec_nothing_runs_is_unused(tmp_path: Path) -> None:
    con = _scan(tmp_path, "07-exec-unused-vs-unreachable")
    unused = {
        n for (n,) in con.execute("SELECT name FROM unused_code WHERE kind = 'program'")
    }
    assert {"PGMX", "NOBODY"} <= unused


def test_small_rexx_items(tmp_path: Path) -> None:
    con = _scan(tmp_path, "08-small")
    rows = _rows(
        con,
        "SELECT type, target_name, resolution FROM connections"
        " WHERE source_name = 'SMALL'",
    )
    names = {(t, n) for t, n, _ in rows}
    assert ("calls", "PGMQ") in names  # after a bare ADDRESS
    assert not any(n == "XRANGE" for _, n in names)
    assert ("depends_on_dataset", "PROD.IN.A") in names
    assert ("depends_on_dataset", "PROD.IN.B") in names
    assert ("names_dataset", "PROD.OLD.FILE") in names
    assert ("executes", "JOBA") in names


def test_return_transid_eibtrnid_is_the_programs_own_transaction(
    tmp_path: Path,
) -> None:
    con = _scan(tmp_path, "08-small")
    rows = _rows(
        con,
        "SELECT target_name, target_kind FROM connections WHERE source_name ="
        " 'ONL1' AND type = 'starts_transaction' AND line = 14",
    )
    assert rows == {("ON1A", "transaction"), ("ON1B", "transaction")}


def test_tso_parm_names_an_exec_without_percent(tmp_path: Path) -> None:
    con = _scan(tmp_path, "08-small")
    rows = _rows(
        con,
        "SELECT target_name FROM connections WHERE source_name = 'JOBB'"
        " AND type = 'executes' AND target_kind = 'exec'",
    )
    assert rows == {("E4",), ("E1",)}
    assert launched_programs("IKJEFT1B", parm="LISTCAT") == []
