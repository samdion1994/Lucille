"""Regression tests for the 2026-12-14 `lu mock` bug hunt: child processes
stopped so they clean up, atomic .cut rewrites, USE REAL SQL date formats
and INTEGER overflow, swept sandboxes, MIDNIGHT_SECONDS and DECIMAL text."""

from __future__ import annotations

import argparse
import inspect
import os
import signal
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

from lucille.mock.runtime import sandbox
from lucille.mock.runtime.db2_sqlite import Db2SqliteEngine

posix_only = pytest.mark.skipif(sys.platform == "win32", reason="POSIX signals")

#: A stand-in for a child `lu mock run`: on SIGTERM it "cleans up" (writes
#: a mark) and exits 143, as lu mock's own termination handler does.
_CHILD = textwrap.dedent(
    """
    import signal, sys, time
    from pathlib import Path
    mark = Path(sys.argv[1])
    def stop(signum, frame):
        mark.write_text("cleaned")
        sys.exit(143)
    signal.signal(signal.SIGTERM, stop)
    Path(sys.argv[2]).write_text("started")
    time.sleep(120)
    """
)

_PARENT = textwrap.dedent(
    """
    import sys
    from pathlib import Path
    from lucille.core import interrupt
    which, child, mark, started = sys.argv[1:5]
    argv = [sys.executable, "-c", Path(child).read_text(), mark, started]

    def command():
        if which == "run_child":
            from lucille.mock.runtime._proc import run_child
            run_child(argv, timeout=600)
        else:
            from lucille.mock.runner.jobs import _run_step_timed
            _run_step_timed(argv[:3], argv[3:], Path("."), 600)
        return 0

    sys.exit(interrupt.guard(command, "lu mock"))
    """
)


def _wait_for(path: Path, seconds: float = 20) -> None:
    deadline = time.monotonic() + seconds
    while not path.exists():
        if time.monotonic() > deadline:
            raise AssertionError(f"{path} never appeared")
        time.sleep(0.05)


@posix_only
@pytest.mark.parametrize("which", ["run_child", "runner_step"])
def test_a_stopped_parent_stops_its_child_lu_mock_so_it_cleans_up(
    tmp_path: Path, which: str
) -> None:
    child = tmp_path / "child.py"
    child.write_text(_CHILD)
    mark, started = tmp_path / "cleaned", tmp_path / "started"
    parent = subprocess.Popen(
        [sys.executable, "-c", _PARENT, which, str(child), str(mark), str(started)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        _wait_for(started)
        began = time.monotonic()
        parent.send_signal(signal.SIGTERM)
        parent.wait(timeout=30)
        assert time.monotonic() - began < 8  # not the child's whole run
        assert parent.returncode == 143
        assert mark.read_text() == "cleaned"
    finally:
        if parent.poll() is None:
            parent.kill()


@posix_only
def test_run_child_on_timeout_lets_the_child_clean_up(tmp_path: Path) -> None:
    from lucille.mock.runtime._proc import run_child

    child = tmp_path / "child.py"
    child.write_text(_CHILD)
    mark, started = tmp_path / "cleaned", tmp_path / "started"
    with pytest.raises(subprocess.TimeoutExpired):
        run_child(
            [sys.executable, "-c", child.read_text(), str(mark), str(started)],
            timeout=3,
        )
    assert mark.read_text() == "cleaned"


def test_runner_exits_130_on_ctrl_c(monkeypatch: pytest.MonkeyPatch) -> None:
    import lucille.mock.runner as runner_pkg
    from lucille.mock.cli.commands.runner import _cmd_runner

    def interrupted(*_args: object, **_kwargs: object) -> int:
        raise KeyboardInterrupt

    monkeypatch.setattr(runner_pkg, "serve", interrupted)
    monkeypatch.setenv("RUNNER_TOKEN", "x")
    args = argparse.Namespace(
        log_level="error",
        log_format="text",
        log_file=None,
        url="http://localhost:1",
        token_env="RUNNER_TOKEN",
        work_dir=None,
        name="t",
        once=True,
        poll_interval=1.0,
        suite_timeout=1.0,
        keep=False,
    )
    assert _cmd_runner(args) == 130


def test_cut_rewrites_are_atomic() -> None:
    from lucille.mock.engine import run_suite
    from lucille.mock.jobstream import carve
    from lucille.mock.jobstream import runner as jobstream_runner

    for module in (run_suite, carve, jobstream_runner):
        source = inspect.getsource(module)
        assert "atomic_write.write_text(" in source, module.__name__
    assert "cut_path.write_text(" not in inspect.getsource(run_suite)


def _engine() -> Db2SqliteEngine:
    engine = Db2SqliteEngine(current_date="2026-01-15")
    engine.load_ddl(
        "CREATE TABLE T (ID CHAR(4) NOT NULL, CNT INTEGER, SM SMALLINT,"
        " BIG BIGINT, D DATE, TM TIME, TXT CHAR(10), PRIMARY KEY(ID));"
    )
    engine.seed_rows(
        "T",
        [
            {
                "ID": "0001",
                "CNT": 2147483,
                "SM": 32767,
                "BIG": 3000000000,
                "D": "2025-01-31",
                "TM": "13.45.00",
                "TXT": "01/31/2025",
            }
        ],
    )
    return engine


@pytest.mark.parametrize(
    "value", ["2025-01-31", "01/31/2025", "31.01.2025"], ids=["iso", "usa", "eur"]
)
def test_real_sql_compares_a_date_given_in_any_db2_format(value: str) -> None:
    result = _engine().execute_sql(
        "SELECT ID INTO :X FROM T WHERE D = :H", {"H": value}
    )
    assert (result.sqlcode, result.outputs) == (0, {"X": "0001"})


@pytest.mark.parametrize("value", ["01:45 PM", "13:45:00", "13.45.00"])
def test_real_sql_compares_a_time_given_in_any_db2_format(value: str) -> None:
    result = _engine().execute_sql(
        "SELECT ID INTO :X FROM T WHERE TM = :H", {"H": value}
    )
    assert result.sqlcode == 0


def test_real_sql_stores_a_usa_date_as_iso() -> None:
    engine = _engine()
    assert (
        engine.execute_sql(
            "UPDATE T SET D = :H WHERE ID = '0001'", {"H": "06/15/2025"}
        ).sqlcode
        == 0
    )
    result = engine.execute_sql(
        "SELECT COUNT(*) INTO :N FROM T WHERE D >= '2025-01-01' AND D < '2026-01-01'"
    )
    assert result.outputs == {"N": "1"}
    assert engine.execute_sql("SELECT D INTO :X FROM T").outputs == {"X": "2025-06-15"}
    # a character column keeps the text it was given
    assert engine.execute_sql(
        "SELECT ID INTO :X FROM T WHERE TXT = :H", {"H": "01/31/2025"}
    ).outputs == {"X": "0001"}
    assert engine.execute_sql(
        "SELECT DATE(:H) INTO :X FROM T", {"H": "01/31/2025"}
    ).outputs == {"X": "2025-01-31"}


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT CNT * 10000 INTO :X FROM T",
        "SELECT 2147483647 + 1 INTO :X FROM T",
        "SELECT SUM(CNT) * 10000 INTO :X FROM T",
        "UPDATE T SET CNT = CNT * 10000",
    ],
)
def test_real_sql_integer_overflow_is_802(sql: str) -> None:
    assert _engine().execute_sql(sql).sqlcode == -802


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT SM * SM INTO :X FROM T",  # INTEGER, fits
        "SELECT BIG * 2 INTO :X FROM T",  # BIGINT
        "SELECT CNT * :H INTO :X FROM T",  # a host variable: type unknown
    ],
)
def test_real_sql_arithmetic_that_fits_its_type_is_kept(sql: str) -> None:
    assert _engine().execute_sql(sql, {"H": 3000}).sqlcode == 0


def test_real_sql_midnight_seconds_and_decimal_text() -> None:
    engine = _engine()
    assert engine.execute_sql("SELECT MIDNIGHT_SECONDS(TM) INTO :X FROM T").outputs == {
        "X": "49500"
    }
    engine.execute_sql("UPDATE T SET CNT = 4")
    assert engine.execute_sql("SELECT DECIMAL(CNT, 5, 2) INTO :X FROM T").outputs == {
        "X": "4.00"
    }
    assert (
        engine.execute_sql(
            "SELECT ID INTO :X FROM T WHERE DECIMAL(CNT, 5, 2) > 3"
        ).sqlcode
        == 0
    )


@posix_only
def test_a_dead_runs_sandbox_is_swept_and_a_kept_one_is_not(tmp_path: Path) -> None:
    dead = subprocess.Popen([sys.executable, "-c", "pass"])
    dead.wait()
    orphan = tmp_path / "lucille-mock-orphan"
    orphan.mkdir()
    (orphan / sandbox.OWNER_MARK).write_text(str(dead.pid))
    kept = tmp_path / "lucille-mock-kept"
    kept.mkdir()
    (kept / sandbox.OWNER_MARK).write_text(str(dead.pid))
    (kept / sandbox.KEPT_MARK).write_text("x")
    unmarked = tmp_path / "lucille-mock-old"
    unmarked.mkdir()
    live = tmp_path / "lucille-mock-live"
    live.mkdir()
    (live / sandbox.OWNER_MARK).write_text(str(os.getpid()))
    with sandbox.sandbox_dir(tmp_path) as path:
        assert (path / sandbox.OWNER_MARK).read_text() == str(os.getpid())
    assert not orphan.exists()
    assert kept.exists() and unmarked.exists() and live.exists()


# ---- CodeRabbit review of PR 192 ----


def _dates() -> Db2SqliteEngine:
    engine = Db2SqliteEngine(current_date="2026-01-15")
    engine.load_ddl(
        "CREATE TABLE T (ID CHAR(4) NOT NULL, D DATE, C CHAR(10), CNT INTEGER,"
        " BIG BIGINT, V INTEGER, PRIMARY KEY(ID));"
    )
    engine.seed_rows(
        "T",
        [
            {"ID": "0001", "D": "06/15/2025", "C": "06/15/2025", "BIG": 3000000000},
            {"ID": "0002", "D": "2025-01-01", "C": "X", "BIG": 1},
        ],
    )
    return engine


def test_real_sql_datetime_literal_matches_the_stored_iso_value() -> None:
    engine = _dates()
    found = engine.execute_sql("SELECT ID INTO :X FROM T WHERE D = '06/15/2025'")
    assert (found.sqlcode, found.outputs) == (0, {"X": "0001"})
    between = engine.execute_sql(
        "SELECT ID INTO :X FROM T WHERE D BETWEEN '06/01/2025' AND '06/30/2025'"
    )
    assert between.outputs == {"X": "0001"}
    # a CHAR column keeps the literal as typed
    text = engine.execute_sql("SELECT ID INTO :X FROM T WHERE C = '06/15/2025'")
    assert text.outputs == {"X": "0001"}


def test_real_sql_renamed_column_is_not_taken_for_the_integer_one() -> None:
    result = _dates().execute_sql(
        "SELECT Q.CNT + 1 INTO :X FROM (SELECT BIG AS CNT FROM T WHERE ID = '0001') Q"
    )
    assert (result.sqlcode, result.outputs) == (0, {"X": "3000000001"})


def test_real_sql_decimal_item_too_big_for_its_host_variable_is_304() -> None:
    result = _dates().execute_sql(
        "SELECT DECIMAL(1234, 6, 2) INTO :X FROM SYSIBM.SYSDUMMY1",
        shapes={"X": ("N", 3, 0)},
    )
    assert result.sqlcode == -304


def test_decimal_items_stay_numbers_when_the_query_orders_them() -> None:
    from lucille.mock.runtime.db2_functions import text_decimal_items

    # ORDER BY 1 sorts by the number, the item keeps its scale as text
    ordered = text_decimal_items("SELECT DECIMAL(V, 5, 2) FROM T ORDER BY 1")
    assert ordered == (
        "SELECT __LU_DECIMAL_TEXT(V, 5, 2) FROM T ORDER BY DECIMAL(V, 5, 2)"
    )
    compound = "SELECT DECIMAL(V, 5, 2) FROM T UNION SELECT 1 FROM T ORDER BY 1"
    assert text_decimal_items(compound) == compound
    assert "__LU_DECIMAL_TEXT" in text_decimal_items("SELECT DECIMAL(V, 5, 2) FROM T")


def test_decimal_items_keep_scale_and_numeric_order_through_a_cursor() -> None:
    # CodeRabbit on PR 192: 2.00 before 10.00, both with their scale, and a
    # literal 'DISTINCT' is no DISTINCT clause
    engine = Db2SqliteEngine()
    engine.load_ddl("CREATE TABLE T (ID CHAR(1) NOT NULL, V INTEGER, C CHAR(8));")
    engine.seed_rows(
        "T", [{"ID": "A", "V": 10, "C": "DISTINCT"}, {"ID": "B", "V": 2, "C": "X"}]
    )
    engine.execute_sql("DECLARE C1 CURSOR FOR SELECT DECIMAL(V,5,2) FROM T ORDER BY 1")
    assert engine.execute_sql("OPEN C1").sqlcode == 0
    fetched = [engine.execute_sql("FETCH C1 INTO :X").outputs for _ in range(2)]
    assert fetched == [{"X": "2.00"}, {"X": "10.00"}]
    one = engine.execute_sql(
        "SELECT DECIMAL(V,5,2) INTO :X FROM T WHERE C = 'DISTINCT'"
    )
    assert one.outputs == {"X": "10.00"}


def test_insert_placeholders_map_to_their_own_columns() -> None:
    from lucille.mock.runtime.db2_sqlite import _param_columns

    assert _param_columns("INSERT INTO T (ID, C, D) VALUES ('0003', ?, ?)") == [
        "C",
        "D",
    ]
    assert _param_columns(
        "INSERT INTO T (ID, C, D) VALUES (COALESCE(?, 'X'), ?, ?)"
    ) == [None, "C", "D"]
    engine = _dates()
    engine.execute_sql(
        "INSERT INTO T (ID, C, D) VALUES ('0003', :A, :B)",
        {"A": "06/15/2025", "B": "07/04/2025"},
    )
    assert engine.execute_sql("SELECT C INTO :X FROM T WHERE ID = '0003'").outputs == {
        "X": "06/15/2025"
    }


def test_a_kept_sandbox_is_marked_kept_before_it_has_an_owner(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = Path.write_text

    def failing_owner(self: Path, *args: object, **kwargs: object) -> int:
        if self.name == sandbox.OWNER_MARK:
            raise OSError("disk full")
        return real(self, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(Path, "write_text", failing_owner)
    path = sandbox._make(tmp_path, kept=True)
    assert (path / sandbox.KEPT_MARK).exists()


def test_real_sql_implicitly_renamed_derived_column_stays_exact() -> None:
    # CodeRabbit on PR 192: BIG CNT (no AS) in a derived table is no INTEGER
    found = _dates().execute_sql(
        "SELECT Q.CNT + 1 INTO :X FROM (SELECT BIG CNT FROM T WHERE ID = '0001') Q"
    )
    assert (found.sqlcode, found.outputs) == (0, {"X": "3000000001"})


def test_real_sql_second_literal_after_equals_belongs_to_its_own_column() -> None:
    # CodeRabbit on PR 192: only BETWEEN takes a second literal for D
    found = _dates().execute_sql(
        "SELECT ID INTO :X FROM T WHERE D = '06/15/2025' AND '06/15/2025' = C"
    )
    assert (found.sqlcode, found.outputs) == (0, {"X": "0001"})


def test_real_sql_cte_scopes_keep_each_columns_own_type() -> None:
    # CodeRabbit on PR 195: every CTE body naming D keeps T's D physical,
    # a nested CTE's D is not, and "D.D" is not the column D_D
    engine = _dates()
    found = engine.execute_sql(
        "SELECT Q.ID INTO :X FROM (WITH R (ID, D) AS (SELECT ID, C FROM T),"
        " S (ID, D) AS (SELECT ID, C FROM T WHERE D = '06/15/2025')"
        " SELECT ID, D FROM S) Q"
    )
    assert (found.sqlcode, found.outputs) == (0, {"X": "0001"})
    found = engine.execute_sql(
        "SELECT Q.D INTO :X FROM (WITH R (D) AS (WITH S (D) AS"
        " (SELECT C FROM T) SELECT D FROM S WHERE D = '06/15/2025')"
        " SELECT D FROM R) Q"
    )
    assert (found.sqlcode, found.outputs) == (0, {"X": "06/15/2025"})
    # a sibling body reading R's renamed D, and a body with a nested
    # CTE that still reads T.D itself
    found = engine.execute_sql(
        "SELECT Q.D INTO :X FROM (WITH R (D) AS (SELECT C FROM T),"
        " S (D) AS (SELECT SUBSTR(D, 1, 10) FROM R WHERE D = '06/15/2025')"
        " SELECT D FROM S) Q"
    )
    assert (found.sqlcode, found.outputs) == (0, {"X": "06/15/2025"})
    found = engine.execute_sql(
        "SELECT Q.ID INTO :X FROM (WITH R (ID, D) AS (WITH S (D) AS"
        " (SELECT C FROM T) SELECT ID, C FROM T WHERE T.D = '06/15/2025')"
        " SELECT ID, D FROM R) Q"
    )
    assert (found.sqlcode, found.outputs) == (0, {"X": "0001"})
    # a select-list comma naming a renaming CTE (C) is not a read of it
    found = engine.execute_sql(
        "SELECT Q.ID INTO :X FROM (WITH C (D) AS (SELECT C FROM T),"
        " S (ID, D) AS (SELECT ID,C FROM T WHERE D = '06/15/2025')"
        " SELECT ID, D FROM S) Q"
    )
    assert (found.sqlcode, found.outputs) == (0, {"X": "0001"})
    engine.load_ddl("CREATE TABLE T2 (ID CHAR(4), D_D DATE, C CHAR(10));")
    engine.seed_rows("T2", [{"ID": "0001", "D_D": "2025-01-01", "C": "06/15/2025"}])
    found = engine.execute_sql(
        'SELECT Q.D_D INTO :X FROM (WITH R (D_D) AS (SELECT U."D.D" FROM'
        ' (SELECT C AS "D.D" FROM T2) U) SELECT D_D FROM R) Q'
        " WHERE Q.D_D = '06/15/2025'"
    )
    assert (found.sqlcode, found.outputs) == (0, {"X": "06/15/2025"})


def test_real_sql_derived_column_named_like_a_date_keeps_its_literal() -> None:
    # CodeRabbit on PR 192: Q.D is the CHAR column C, not T's DATE column D
    engine = _dates()
    for sql in (
        "SELECT Q.D INTO :X FROM (SELECT C AS D FROM T) Q WHERE Q.D = '06/15/2025'",
        "SELECT Q.D INTO :X FROM (SELECT C D FROM T) Q WHERE Q.D = '06/15/2025'",
    ):
        found = engine.execute_sql(sql)
        assert (found.sqlcode, found.outputs) == (0, {"X": "06/15/2025"}), sql
    # a physical DATE column in a derived statement is still normalised
    found = engine.execute_sql(
        "SELECT Q.ID INTO :X FROM (SELECT ID, D FROM T) Q WHERE Q.D = '06/15/2025'"
    )
    assert found.outputs == {"X": "0001"}
    # CodeRabbit on PR 192: a plain SELECT D is the column, not an alias
    found = engine.execute_sql(
        "SELECT Q.D INTO :X FROM (SELECT D FROM T WHERE ID = '0001') Q"
        " WHERE D = '06/15/2025'"
    )
    assert found.sqlcode == 0
    found = engine.execute_sql(
        "SELECT Q.ID INTO :X FROM (SELECT DISTINCT D, ID FROM T) Q"
        " WHERE Q.D = '06/15/2025'"
    )
    assert found.outputs == {"X": "0001"}
    # CodeRabbit on PR 192: a CTE column list names D after the CHAR C
    found = engine.execute_sql(
        "SELECT Q.D INTO :X FROM (WITH R (D) AS (SELECT C FROM T)"
        " SELECT D FROM R) Q WHERE Q.D = '06/15/2025'"
    )
    assert (found.sqlcode, found.outputs) == (0, {"X": "06/15/2025"})
    # ...but a CTE column that keeps T's own D is still the DATE column
    found = engine.execute_sql(
        "SELECT Q.ID INTO :X FROM (WITH R (ID, D) AS (SELECT ID, D FROM T"
        " WHERE D = '06/15/2025') SELECT ID, D FROM R) Q"
    )
    assert (found.sqlcode, found.outputs) == (0, {"X": "0001"})
    # CodeRabbit on PR 195: delimited names hold commas, blanks and dots
    for sql in (
        'SELECT Q.ID INTO :X FROM (WITH R (ID,D) AS (SELECT "a,b".ID,D'
        ' FROM T AS "a,b") SELECT R.ID,R.D FROM R) Q'
        " WHERE Q.D = '06/15/2025'",
        'SELECT Q.ID INTO :X FROM (WITH R (ID, D) AS (SELECT ID, "a b".D'
        ' FROM T AS "a b") SELECT R.ID, R.D FROM R) Q'
        " WHERE Q.D = '06/15/2025'",
        'SELECT Q.D INTO :X FROM (WITH R (D) AS (SELECT "FROM".D FROM T'
        " AS \"FROM\") SELECT R.D FROM R) Q WHERE Q.D = '06/15/2025'",
        'SELECT Q.E INTO :X FROM (WITH R ("ID,D", E) AS (SELECT ID, C FROM T'
        " WHERE D = '06/15/2025') SELECT E FROM R) Q",
    ):
        found = engine.execute_sql(sql)
        assert found.sqlcode == 0, sql
    # CodeRabbit on PR 195: inside the CTE body D is T's DATE column (the
    # literal is normalised), outside it R's D is the CHAR column C
    found = engine.execute_sql(
        "SELECT Q.ID INTO :X FROM (WITH R (ID, D) AS (SELECT ID, C FROM T"
        " WHERE D = '06/15/2025') SELECT ID, D FROM R) Q"
        " WHERE Q.D = '06/15/2025'"
    )
    assert (found.sqlcode, found.outputs) == (0, {"X": "0001"})
