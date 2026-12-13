"""Regression tests for the 2026-12-13 scan bug hunt (REXX, copybook
twins, ``[cobol.limits]``, unused execs; fixtures in
``fixtures/bug_hunt_1213_scan``)."""

from __future__ import annotations

import shutil
import sqlite3
from pathlib import Path
from typing import Any

from lucille.jcl.api import launched_programs
from lucille.scan import resolve, rexx, runner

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
    # On a file system that ignores case (macOS, Windows) the expander's
    # probe for CUSTREC.cpy opens cpy1/custrec.cpy, the first folder's.
    (tmp_path / "Probe").mkdir()
    folds = (tmp_path / "pROBE").exists()
    across = ("cpy1/custrec.cpy", 9) if folds else ("cpy2/CUSTREC.cpy", 4)
    for case, path, length in (
        ("across-folders", *across),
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


def test_rexx_with_an_internal_procedure_is_still_rexx() -> None:
    # CodeRabbit on PR 154: `helper: PROCEDURE` read as a PL/I main
    from lucille.scan.discover import sniff

    text = "/* REXX */\nsay 'hi'\ncall helper\nexit\nhelper: PROCEDURE\n  return\n"
    assert sniff(text) == ("rexx", "exec")


def test_dsnrexx_sql_named_by_a_host_variable_whatever_its_case() -> None:
    # CodeRabbit on PR 154: 'Select ID FROM APP.T' was dropped as a sentence
    text = (
        '/* REXX */\naddress dsnrexx "CONNECT DB2P"\n'
        "msg = 'Update the record and press Enter'\n"
        "sql = 'Select ID FROM APP.T'\n"
        'address dsnrexx "EXECSQL PREPARE S1 FROM :sql"\n'
    )
    rows = rexx.extract_exec(text, "t.rexx", "T").connections
    tables = {(c.type, c.target_name) for c in rows if c.target_kind == "table"}
    assert tables == {("reads_table", "APP.T")}


def test_execio_uses_the_allocation_in_force_at_its_line() -> None:
    # CodeRabbit on PR 154: a DD freed and allocated again got both modes
    text = (
        "/* REXX */\n\"ALLOC FI(OUT) DA('A.IN') SHR\"\n"
        '"EXECIO * DISKR OUT (STEM L. FINIS"\n"FREE FI(OUT)"\n'
        "\"ALLOC FI(OUT) DA('B.OUT') OLD\"\n"
        '"EXECIO * DISKW OUT (STEM L. FINIS"\n'
    )
    rows = rexx.extract_exec(text, "t.rexx", "T").connections
    files = {
        (c.type, c.detail.get("assign_target")) for c in rows if c.target_kind == "file"
    }
    assert files == {("reads_file", "A.IN"), ("writes_file", "B.OUT")}


def test_a_folded_first_probe_takes_the_operand_as_written() -> None:
    # CodeRabbit on PR 154: COPY 'custrec.cpy' on a case-blind file system
    # ranked a bare CUSTREC first, though the expander opens CUSTREC.cpy
    found = ["cpy/CUSTREC", "cpy/CUSTREC.cpy"]
    order = resolve._expander_order(found, "custrec.cpy", fold_case=True)
    assert order[0] == "cpy/CUSTREC.cpy"


def test_execio_tells_two_allocations_on_one_line_apart() -> None:
    # CodeRabbit on PR 154: clauses `;` apart share their line
    text = (
        "/* REXX */\n\"ALLOC FI(OUT) DA('A.IN') SHR\"; "
        '"EXECIO * DISKR OUT (STEM L. FINIS"; "FREE FI(OUT)"; '
        "\"ALLOC FI(OUT) DA('B.OUT') OLD\"; "
        '"EXECIO * DISKW OUT (STEM L. FINIS"\n'
    )
    rows = rexx.extract_exec(text, "t.rexx", "T").connections
    files = {
        (c.type, c.detail.get("assign_target")) for c in rows if c.target_kind == "file"
    }
    assert files == {("reads_file", "A.IN"), ("writes_file", "B.OUT")}


def test_own_transactions_follow_the_csd_of_the_programs_own_application(
    tmp_path: Path,
) -> None:
    # CodeRabbit on PR 154: two applications with PROGRAM-ID ONL1 each got
    # both applications' transactions
    root = tmp_path / "repo"
    source = (FIXTURES / "08-small" / "cbl" / "ONL1.cbl").read_text()
    for app, transid in (("app1", "TA01"), ("app2", "TB01")):
        (root / app / "cbl").mkdir(parents=True)
        (root / app / "csd").mkdir()
        (root / app / "cbl" / "ONL1.cbl").write_text(source)
        (root / app / "csd" / "APP.csd").write_text(
            f"DEFINE TRANSACTION({transid}) GROUP(G1) PROGRAM(ONL1)\n"
        )
    db = tmp_path / "scan.db"
    runner.scan_repository(root, db, jobs=1)
    con = sqlite3.connect(db)
    rows = _rows(
        con,
        "SELECT f.path, c.target_name FROM connections c JOIN files f"
        " ON f.id = c.source_file_id WHERE c.type = 'starts_transaction' AND c.line = 14",
    )
    assert rows == {("app1/cbl/ONL1.cbl", "TA01"), ("app2/cbl/ONL1.cbl", "TB01")}


def test_an_oversize_file_is_not_read_while_preparing(tmp_path: Path) -> None:
    # CodeRabbit on PR 154: [cobol.limits] max_file_bytes applied only after
    # every file was read, so an oversize INCLUDE member still fed other jobs
    from lucille.scan.discover import discover

    root = tmp_path / "repo"
    shutil.copytree(
        Path(__file__).parent
        / "fixtures"
        / "bug_hunt_1213_jcl"
        / "01-scan-skips-include-members",
        root,
    )
    sources = discover(root)
    ctx = runner._prepare(sources, max_file_bytes=10)
    assert ctx.inputs.includes == {} and ctx.sha == {}
    assert runner._prepare(sources).inputs.includes


def test_no_worker_and_a_timeout_fails_the_files_left(tmp_path: Path) -> None:
    # CodeRabbit on PR 154: the in-process fallback ran with no deadline
    from lucille.scan.discover import discover

    root = tmp_path / "repo"
    shutil.copytree(FIXTURES / "08-small", root)
    sources = discover(root)
    ctx = runner._prepare(sources)
    ctx.inputs.timeout_seconds = 5.0
    done = runner._extract_left(sources, [0, 1], ctx, lambda: None)
    assert [r.parse_status for r in done] == [runner.FAILED, runner.FAILED]
    assert "timeout_seconds" in (done[0].error or "")


def test_a_member_spelled_as_the_copy_name_comes_first_in_its_folder(
    tmp_path: Path,
) -> None:
    root = tmp_path / "repo"
    shutil.copytree(FIXTURES / "02-copybook-case-extension/same-folder", root)
    (root / "cpy" / "CUSTREC").write_text(
        "       01  CUST-REC.\n           05  CUST-ID   PIC X(7).\n"
    )
    db = tmp_path / "scan.db"
    runner.scan_repository(root, db, jobs=1, store_results=True)
    con = sqlite3.connect(db)
    included = _rows(
        con,
        "SELECT f.path FROM connections c JOIN files f"
        " ON f.id = c.target_file_id WHERE c.type = 'includes'",
    )
    assert included == {("cpy/CUSTREC",)}
    items = _rows(con, "SELECT length FROM data_items WHERE name = 'CUST-ID'")
    assert items == {(7,)}


def test_a_case_twin_ranks_by_folder_where_case_is_ignored() -> None:
    twins = ["cpy1/custrec.cpy", "cpy2/CUSTREC.cpy"]
    assert resolve._expander_order(twins, "CUSTREC")[0] == "cpy2/CUSTREC.cpy"
    folded = resolve._expander_order(twins, "CUSTREC", fold_case=True)
    assert folded[0] == "cpy1/custrec.cpy"


def test_sql_a_dsnrexx_command_names_is_kept_whatever_its_shape() -> None:
    found = rexx.extract_exec(
        "/* REXX */\n"
        'address dsnrexx "CONNECT DB2P"\n'
        "sql = 'UPDATE APP.T AS X SET COL = 1'\n"
        'address dsnrexx "EXECSQL PREPARE S FROM :sql"\n',
        "X.rexx",
        "X",
    )
    tables = {c.target_name for c in found.connections if c.type == "writes_table"}
    assert tables == {"APP.T"}


def test_a_copy_spelling_its_suffix_takes_that_file(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    shutil.copytree(FIXTURES / "02-copybook-case-extension/same-folder", root)
    (root / "cpy" / "CUSTREC").write_text(
        "       01  CUST-REC.\n           05  CUST-ID   PIC X(7).\n"
    )
    program = root / "cbl" / "P1.cbl"
    text = program.read_text()
    assert "COPY CUSTREC." in text
    program.write_text(text.replace("COPY CUSTREC.", "COPY 'CUSTREC.cpy'."))
    db = tmp_path / "scan.db"
    runner.scan_repository(root, db, jobs=1, store_results=True)
    con = sqlite3.connect(db)
    included = _rows(
        con,
        "SELECT f.path FROM connections c JOIN files f"
        " ON f.id = c.target_file_id WHERE c.type = 'includes'",
    )
    assert included == {("cpy/CUSTREC.cpy",)}
    items = _rows(con, "SELECT length FROM data_items WHERE name = 'CUST-ID'")
    assert items == {(2,)}
