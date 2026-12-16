"""Comprehensive unit tests for Sub-Milestone M2a (DB2-on-SQLite Emulator).

Covers:
- F10: Thread-safe DB2 UDF error flags & pre-execute reset
- F24.1: DECIMAL(p, 0) decimal division preserving 16-18 digit integer storage
- F24.2: _ebcdic_compares depth-0 UPDATE WHERE, IN (...) lists, LHS literals/params
- F24.3: _FOR_UPDATE_RE vs _FETCH_FIRST_RE ordering & bounded grammar
- F24.4: WITH and WITH RECURSIVE CTEs (SELECT, SELECT INTO, DML, cursors, changes())
- F24.5: rewrite_durations bare alias disambiguation
- F24.6: add_duration invalid unit/type & overflow rejection -> SQLCODE -182 / 42816
- F24.7: seed_rows immediate commit semantics (including under active txn)
- F41 (DB2): Consolidated table triggers (<= 2 triggers per table)
- F44 (DB2): Db2SqliteEngine context manager & idempotent close
- F47 (DB2): Deduplicated EBCDIC table shared via runtime._ebcdic
"""

from __future__ import annotations

import inspect
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from lucille.mock.runtime import _ebcdic, db2_exact, db2_functions, db2_sqlite
from lucille.mock.runtime.broker import BrokerRequest
from lucille.mock.runtime.db2_exact import (
    DDIV,
    DIV,
    exact_binary,
    rewrite_arithmetic,
    take_divide_error,
)
from lucille.mock.runtime.db2_functions import (
    add_duration,
    decimal,
    hex_text,
    rewrite_durations,
    rewrite_syntax,
    take_duration_error,
    take_range_error,
    translate,
)
from lucille.mock.runtime.db2_sqlite import (
    SQLCODE_CARDINALITY,
    SQLCODE_DATETIME_ARITHMETIC,
    SQLCODE_DIVIDE_BY_ZERO,
    SQLCODE_DUPLICATE_KEY,
    SQLCODE_FK_DELETE_VIOLATION,
    SQLCODE_NO_SUCH_COLUMN,
    SQLCODE_NOT_FOUND,
    SQLCODE_NUMERIC_RANGE,
    SQLCODE_OK,
    SQLCODE_UNTRANSLATABLE,
    SQLSTATE_BY_SQLCODE,
    Db2SqliteBrokerHandler,
    Db2SqliteEngine,
    SeedError,
    UnsupportedDdl,
    translate_db2_sql,
    validate_db2_sql,
)

# ---------------------------------------------------------------------------
# F10 — Thread-safe DB2 UDF error flags & pre-execute reset
# ---------------------------------------------------------------------------


class TestF10ThreadSafeUdfFlags:
    def test_flags_are_isolated_across_threads(self) -> None:
        assert not hasattr(db2_functions, "_RANGE_ERROR")
        assert not hasattr(db2_exact, "_DIVIDE_ERROR")
        # Clear any pre-existing state on main thread
        take_range_error()
        take_divide_error()
        take_duration_error()

        barrier = threading.Barrier(2)
        other_saw: dict[str, bool] = {}

        def worker() -> None:
            with pytest.raises(ValueError):
                decimal("1e30", 5, 2)
            with pytest.raises(ZeroDivisionError):
                exact_binary(DIV)(1, 0)
            with pytest.raises(ValueError):
                add_duration("2026-01-15", 1, "HOUR")
            barrier.wait()  # main thread checks its own flags while worker flags are set
            barrier.wait()  # wait for main thread check to complete
            other_saw["range"] = take_range_error()
            other_saw["divide"] = take_divide_error()
            other_saw["duration"] = take_duration_error()
            other_saw["range_after"] = take_range_error()

        t = threading.Thread(target=worker)
        t.start()
        barrier.wait()
        # Main thread MUST NOT see worker's flags
        assert take_range_error() is False
        assert take_divide_error() is False
        assert take_duration_error() is False
        barrier.wait()
        t.join()

        assert other_saw == {
            "range": True,
            "divide": True,
            "duration": True,
            "range_after": False,
        }

    def test_stale_flags_cleared_before_every_execute_path(self) -> None:
        with Db2SqliteEngine() as db:
            db.load_ddl(
                "CREATE TABLE T (ID INTEGER NOT NULL PRIMARY KEY, BAL DECIMAL(9, 2), D DATE);"
            )
            db.seed_rows("T", [{"ID": 1, "BAL": 10.0, "D": "2026-01-15"}])

            # 1) Dirty range flag before divide-by-zero in SELECT INTO -> must be -802, not -406
            with pytest.raises(ValueError):
                decimal("1e30", 5, 2)
            res = db.execute_sql("SELECT 1 / 0 INTO :X FROM SYSIBM.SYSDUMMY1")
            assert res.sqlcode == SQLCODE_DIVIDE_BY_ZERO

            # 2) Dirty divide flag before range error in SELECT INTO -> must be -406, not -802
            with pytest.raises(ZeroDivisionError):
                exact_binary(DIV)(1, 0)
            res = db.execute_sql(
                "SELECT DECIMAL(999999, 3, 0) INTO :X FROM SYSIBM.SYSDUMMY1"
            )
            assert res.sqlcode == SQLCODE_NUMERIC_RANGE

            # 3) Dirty range flag before invalid duration -> must be -182, not -406
            with pytest.raises(ValueError):
                decimal("1e30", 5, 2)
            res = db.execute_sql("SELECT D + 2 HOURS INTO :X FROM T WHERE ID = 1")
            assert res.sqlcode == SQLCODE_DATETIME_ARITHMETIC

            # 4) Dirty flags before cursor OPEN
            db.execute_sql("DECLARE C1 CURSOR FOR SELECT 1 / 0 FROM SYSIBM.SYSDUMMY1")
            with pytest.raises(ValueError):
                decimal("1e30", 5, 2)
            res = db.execute_sql("OPEN C1")
            assert res.sqlcode == SQLCODE_DIVIDE_BY_ZERO

            # 5) Dirty flags before UPDATE
            with pytest.raises(ValueError):
                decimal("1e30", 5, 2)
            res = db.execute_sql("UPDATE T SET BAL = 1 / 0 WHERE ID = 1")
            assert res.sqlcode == SQLCODE_DIVIDE_BY_ZERO

            # 6) Dirty flags before seed_rows duplicate key error -> must be -803, not -406
            with pytest.raises(ValueError):
                decimal("1e30", 5, 2)
            with pytest.raises(SeedError, match="-803"):
                db.seed_rows("T", [{"ID": 1, "BAL": 5.0, "D": "2026-01-15"}])

            # 7) Dirty flags before succeeding query
            with pytest.raises(ValueError):
                decimal("1e30", 5, 2)
            res = db.execute_sql("SELECT ID INTO :X FROM T WHERE ID = 1")
            assert res.sqlcode == SQLCODE_OK
            assert res.outputs == {"X": "1"}

    def test_multithreaded_barrier_stress(self) -> None:
        n_threads = 8
        iters = 100
        start_barrier = threading.Barrier(n_threads)

        def run_role(role: int) -> list[int]:
            codes: list[int] = []
            with Db2SqliteEngine() as db:
                db.load_ddl(
                    "CREATE TABLE T (ID INTEGER NOT NULL PRIMARY KEY, BAL DECIMAL(9, 2), D DATE);"
                )
                db.seed_rows("T", [{"ID": 1, "BAL": 100.0, "D": "2026-01-15"}])
                start_barrier.wait()
                for _ in range(iters):
                    mod = role % 4
                    if mod == 0:
                        r = db.execute_sql(
                            "SELECT DECIMAL(999999, 3, 0) INTO :X FROM T"
                        )
                    elif mod == 1:
                        r = db.execute_sql("SELECT 10 / 0 INTO :X FROM T")
                    elif mod == 2:
                        r = db.execute_sql("SELECT D + 3 HOURS INTO :X FROM T")
                    else:
                        r = db.execute_sql("SELECT NOSUCH INTO :X FROM T")
                    codes.append(r.sqlcode)
            return codes

        with ThreadPoolExecutor(max_workers=n_threads) as pool:
            results = list(pool.map(run_role, range(n_threads)))

        expected = {
            0: SQLCODE_NUMERIC_RANGE,
            1: SQLCODE_DIVIDE_BY_ZERO,
            2: SQLCODE_DATETIME_ARITHMETIC,
            3: SQLCODE_NO_SUCH_COLUMN,
        }
        for role, codes in enumerate(results):
            assert codes == [expected[role % 4]] * iters


# ---------------------------------------------------------------------------
# F24.1 — DECIMAL(p, 0) decimal division preserving 16-18 digit integer storage
# ---------------------------------------------------------------------------


class TestF241DecimalZeroDivision:
    DDL = """
    CREATE TABLE NUMS (
        ID INTEGER NOT NULL PRIMARY KEY,
        DEC0 DECIMAL(5, 0),
        DEC17 DECIMAL(17, 0),
        DEC2 DECIMAL(9, 2),
        I_SMALL SMALLINT,
        I_INT INTEGER,
        I_BIG BIGINT
    );
    """

    def _engine(self) -> Db2SqliteEngine:
        db = Db2SqliteEngine()
        db.load_ddl(self.DDL)
        db.seed_rows(
            "NUMS",
            [
                {
                    "ID": 1,
                    "DEC0": 5,
                    "DEC17": 10000000000000001,
                    "DEC2": 10.0,
                    "I_SMALL": 5,
                    "I_INT": 5,
                    "I_BIG": 5,
                },
                {
                    "ID": 2,
                    "DEC0": 2,
                    "DEC17": 10000000000000002,
                    "DEC2": 1.0,
                    "I_SMALL": 7,
                    "I_INT": 7,
                    "I_BIG": 7,
                },
            ],
        )
        return db

    def test_decimal0_divides_as_decimal_while_integers_truncate(self) -> None:
        with self._engine() as db:
            # DECIMAL(5, 0) / int -> decimal division
            r = db.execute_sql("SELECT DEC0 / 2 INTO :X FROM NUMS WHERE ID = 1")
            assert r.sqlcode == SQLCODE_OK and r.outputs == {"X": "2.5"}

            # Unary minus on DECIMAL(5, 0)
            r = db.execute_sql("SELECT -DEC0 / 2 INTO :X FROM NUMS WHERE ID = 1")
            assert r.sqlcode == SQLCODE_OK and r.outputs == {"X": "-2.5"}

            # DECIMAL(5, 0) on RHS
            r = db.execute_sql("SELECT 5 / DEC0 INTO :X FROM NUMS WHERE ID = 2")
            assert r.sqlcode == SQLCODE_OK and r.outputs == {"X": "2.5"}

            # Compound expression & mixed DECIMAL / INTEGER
            r = db.execute_sql(
                "SELECT (DEC0 + 2) / 2, DEC0 / I_INT, I_INT / DEC0 INTO :A, :B, :C "
                "FROM NUMS WHERE ID = 2"
            )
            assert r.sqlcode == SQLCODE_OK
            assert r.outputs["A"] == "2"
            assert r.outputs["C"] == "3.5"

            # Repeating decimal quotient (not truncated to 0)
            r = db.execute_sql("SELECT DEC0 / 6 INTO :X FROM NUMS WHERE ID = 2")
            assert r.sqlcode == SQLCODE_OK
            assert r.outputs["X"].startswith("0.333333")

            # Divide by zero on DECIMAL(p, 0) still returns -802
            r = db.execute_sql("SELECT DEC0 / 0 INTO :X FROM NUMS WHERE ID = 1")
            assert r.sqlcode == SQLCODE_DIVIDE_BY_ZERO

            # True binary integers retain truncating integer division
            r = db.execute_sql(
                "SELECT I_SMALL / 2, I_INT / 2, I_BIG / 2, -I_INT / 2 "
                "INTO :A, :B, :C, :D FROM NUMS WHERE ID = 1"
            )
            assert r.sqlcode == SQLCODE_OK
            assert r.outputs == {"A": "2", "B": "2", "C": "2", "D": "-2"}

            r = db.execute_sql("SELECT -I_INT / 2 INTO :X FROM NUMS WHERE ID = 2")
            assert r.sqlcode == SQLCODE_OK and r.outputs == {"X": "-3"}

            # Integer literals stay integer division
            r = db.execute_sql("SELECT 5 / 2 INTO :X FROM SYSIBM.SYSDUMMY1")
            assert r.sqlcode == SQLCODE_OK and r.outputs == {"X": "2"}

    def test_17_digit_exact_storage_and_division(self) -> None:
        with self._engine() as db:
            # Exact 17-digit INTEGER storage preserved
            r = db.execute_sql("SELECT DEC17 INTO :X FROM NUMS WHERE ID = 1")
            assert r.sqlcode == SQLCODE_OK and r.outputs == {"X": "10000000000000001"}

            # Subtraction stays exact integer before decimal division
            r = db.execute_sql(
                "SELECT (DEC17 - 10000000000000000) / 2 INTO :X FROM NUMS WHERE ID = 1"
            )
            assert r.sqlcode == SQLCODE_OK and r.outputs == {"X": "0.5"}

            # Exact 16-18 digit integral quotient stays exact int
            r = db.execute_sql("SELECT DEC17 / 2 INTO :X FROM NUMS WHERE ID = 2")
            assert r.sqlcode == SQLCODE_OK and r.outputs == {"X": "5000000000000001"}

    def test_casts_functions_case_subquery_update_cursor_cte_and_schemas(self) -> None:
        with self._engine() as db:
            # CAST(... AS DECIMAL(5, 0)) / 2 -> 2.5
            r = db.execute_sql(
                "SELECT CAST(5 AS DECIMAL(5, 0)) / 2 INTO :X FROM SYSIBM.SYSDUMMY1"
            )
            assert r.sqlcode == SQLCODE_OK and r.outputs == {"X": "2.5"}

            # CAST(DEC0 AS INTEGER) / 2 -> 2
            r = db.execute_sql(
                "SELECT CAST(DEC0 AS INTEGER) / 2 INTO :X FROM NUMS WHERE ID = 1"
            )
            assert r.sqlcode == SQLCODE_OK and r.outputs == {"X": "2"}

            # Decimal-preserving functions
            r = db.execute_sql(
                "SELECT COALESCE(DEC0, 0) / 2, ABS(DEC0) / 2 INTO :A, :B "
                "FROM NUMS WHERE ID = 1"
            )
            assert r.sqlcode == SQLCODE_OK and r.outputs == {"A": "2.5", "B": "2.5"}

            # CASE: WHEN DEC0 does NOT taint THEN integer; THEN DEC0 DOES propagate
            r = db.execute_sql(
                "SELECT CASE WHEN DEC0 > 0 THEN 5 ELSE 1 END / 2, "
                "CASE WHEN I_INT > 0 THEN DEC0 ELSE 1 END / 2 "
                "INTO :A, :B FROM NUMS WHERE ID = 1"
            )
            assert r.sqlcode == SQLCODE_OK and r.outputs == {"A": "2", "B": "2.5"}

            # Scalar subquery: WHERE DEC0 does NOT taint SELECT I_INT
            r = db.execute_sql(
                "SELECT (SELECT I_INT FROM NUMS WHERE ID = 1 AND DEC0 > 0) / 2, "
                "(SELECT DEC0 FROM NUMS WHERE ID = 1) / 2 "
                "INTO :A, :B FROM SYSIBM.SYSDUMMY1"
            )
            assert r.sqlcode == SQLCODE_OK and r.outputs == {"A": "2", "B": "2.5"}

            # UPDATE SET using DEC0 / 2 (no FROM clause!)
            r = db.execute_sql("UPDATE NUMS SET DEC2 = DEC0 / 2 WHERE ID = 1")
            assert r.sqlcode == SQLCODE_OK and r.sqlerrd3 == 1
            r = db.execute_sql("SELECT DEC2 INTO :X FROM NUMS WHERE ID = 1")
            assert r.outputs == {"X": "2.5"}

            # Cursor DECLARE
            db.execute_sql(
                "DECLARE C1 CURSOR FOR SELECT DEC0 / 2 FROM NUMS WHERE ID = 1"
            )
            assert db.execute_sql("OPEN C1").sqlcode == SQLCODE_OK
            assert db.execute_sql("FETCH C1 INTO :X").outputs == {"X": "2.5"}
            db.execute_sql("CLOSE C1")

            # CTE qualified column
            r = db.execute_sql(
                "WITH C AS (SELECT DEC0 FROM NUMS WHERE ID = 1) "
                "SELECT C.DEC0 / 2 INTO :X FROM C"
            )
            assert r.sqlcode == SQLCODE_OK and r.outputs == {"X": "2.5"}

    def test_multi_schema_and_alias_disambiguation(self) -> None:
        with Db2SqliteEngine() as db:
            db.load_ddl(
                """
                CREATE TABLE S1.T (ID INTEGER PRIMARY KEY, V INTEGER);
                CREATE TABLE S2.T (ID INTEGER PRIMARY KEY, V DECIMAL(5, 0));
                """
            )
            db.seed_rows("S1.T", [{"ID": 1, "V": 5}])
            db.seed_rows("S2.T", [{"ID": 1, "V": 5}])

            r1 = db.execute_sql("SELECT V / 2 INTO :X FROM S1.T")
            r2 = db.execute_sql('SELECT A1."V" / 2 INTO :X FROM S2.T A1')
            assert r1.outputs == {"X": "2"}
            assert r2.outputs == {"X": "2.5"}

    def test_rewrite_arithmetic_emits_ddiv_for_decimal_column(self) -> None:
        sql = rewrite_arithmetic(
            "SELECT A / 2, B / 2 FROM T",
            is_decimal_column=lambda c: c == "A",
        )
        assert f"{DDIV}(A, 2)" in sql
        assert f"{DIV}(B, 2)" in sql


# ---------------------------------------------------------------------------
# F24.2 — _ebcdic_compares: depth-0 UPDATE WHERE, IN (...), LHS literals/vars
# ---------------------------------------------------------------------------


class TestF242EbcdicCompares:
    DDL = """
    CREATE TABLE ITEMS (
        ID CHAR(4) NOT NULL PRIMARY KEY,
        NOTE VARCHAR(20),
        QTY INTEGER
    );
    CREATE TABLE LOOKUP (
        K CHAR(4) NOT NULL PRIMARY KEY,
        VAL VARCHAR(20)
    );
    """

    def _engine(self) -> Db2SqliteEngine:
        db = Db2SqliteEngine()
        db.load_ddl(self.DDL)
        db.seed_rows(
            "ITEMS",
            [
                {"ID": "a001", "NOTE": "lower", "QTY": 1},
                {"ID": "A001", "NOTE": "upper", "QTY": 2},
                {"ID": "1001", "NOTE": "digit", "QTY": 3},
            ],
        )
        db.seed_rows(
            "LOOKUP",
            [
                {"K": "a001", "VAL": "from-lower"},
                {"K": "1001", "VAL": "from-digit"},
            ],
        )
        return db

    def test_update_set_subquery_and_case_do_not_break_set_assignments(self) -> None:
        with self._engine() as db:
            # Subquery in SET has an inner WHERE; outer SET NOTE2 = 'X' must NOT be mangled!
            r = db.execute_sql(
                "UPDATE ITEMS "
                "SET NOTE = (SELECT U.VAL FROM LOOKUP U WHERE SUBSTR(U.K, 1, 1) > 'A'), "
                "QTY = 9 "
                "WHERE SUBSTR(ID, 1, 1) > 'A'"
            )
            assert r.sqlcode == SQLCODE_OK and r.sqlerrd3 == 1
            rows = {row["ID"].strip(): row for row in db.dump_table("ITEMS")}
            # In EBCDIC: 'a' < 'A' < '1', so only '1001' matches > 'A'
            assert rows["1001"]["NOTE"] == "from-digit"
            assert rows["1001"]["QTY"] == 9
            assert rows["a001"]["NOTE"] == "lower"
            assert rows["A001"]["NOTE"] == "upper"

            # UPDATE with NO outer WHERE but with subquery WHERE + CASE in SET
            r = db.execute_sql(
                "UPDATE ITEMS SET NOTE = CASE WHEN SUBSTR(ID, 1, 1) > 'A' "
                "THEN 'DIGIT' ELSE 'ALPHA' END"
            )
            assert r.sqlcode == SQLCODE_OK and r.sqlerrd3 == 3
            rows = {row["ID"].strip(): row["NOTE"] for row in db.dump_table("ITEMS")}
            assert rows == {"a001": "ALPHA", "A001": "ALPHA", "1001": "DIGIT"}

    def test_in_and_not_in_lists_use_ebcdic_collation(self) -> None:
        with self._engine() as db:
            # Blank-padded EBCDIC equality on SUBSTR(...) IN (...)
            r = db.execute_sql(
                "SELECT ID INTO :X FROM ITEMS "
                "WHERE SUBSTR(ID, 1, 4) IN ('A001  ', 'ZZZZ  ')"
            )
            assert r.sqlcode == SQLCODE_OK and r.outputs == {"X": "A001"}

            # NOT IN (...)
            r = db.execute_sql(
                "SELECT ID INTO :X FROM ITEMS "
                "WHERE SUBSTR(ID, 1, 4) NOT IN ('A001  ', '1001  ')"
            )
            assert r.sqlcode == SQLCODE_OK and r.outputs == {"X": "a001"}

            # Host variables inside IN (...)
            r = db.execute_sql(
                "SELECT ID INTO :X FROM ITEMS WHERE SUBSTR(ID, 1, 4) IN (:P1, :P2)",
                {"P1": "A001   ", "P2": "NONE"},
            )
            assert r.sqlcode == SQLCODE_OK and r.outputs == {"X": "A001"}

            # Host variable on LHS of IN (...)
            r = db.execute_sql(
                "SELECT ID INTO :X FROM ITEMS WHERE :P1 IN (SUBSTR(ID, 1, 4), 'NONE')",
                {"P1": "A001   "},
            )
            assert r.sqlcode == SQLCODE_OK and r.outputs == {"X": "A001"}

            # Numeric IN stays numeric
            r = db.execute_sql("SELECT COUNT(*) INTO :N FROM ITEMS WHERE QTY IN (1, 3)")
            assert r.sqlcode == SQLCODE_OK and r.outputs == {"N": "2"}

            # IN (SELECT ... WHERE ...) subquery uncorrupted while inner WHERE collated
            r = db.execute_sql(
                "SELECT ID INTO :X FROM ITEMS "
                "WHERE ID IN (SELECT K FROM LOOKUP WHERE SUBSTR(K, 1, 1) > 'A')"
            )
            assert r.sqlcode == SQLCODE_OK and r.outputs == {"X": "1001"}

            # Row-value tuple guard: no SQLite syntax error
            r = db.execute_sql(
                "SELECT COUNT(*) INTO :N FROM ITEMS "
                "WHERE (ID, QTY) IN (('A001', 2), ('1001', 3))"
            )
            assert r.sqlcode == SQLCODE_OK and r.outputs == {"N": "2"}

    def test_left_hand_literals_and_host_vars_use_ebcdic(self) -> None:
        with self._engine() as db:
            # In EBCDIC: 'a' < 'A' < '1' < '9' -> all 3 rows have SUBSTR < '9'
            r = db.execute_sql(
                "SELECT COUNT(*) INTO :N FROM ITEMS WHERE '9' > SUBSTR(ID, 1, 1)"
            )
            assert r.sqlcode == SQLCODE_OK and r.outputs == {"N": "3"}

            # 'A' < SUBSTR(ID, 1, 1) matches only '1001' (digits > uppercase in EBCDIC)
            r = db.execute_sql(
                "SELECT COUNT(*) INTO :N FROM ITEMS WHERE 'A' < SUBSTR(ID, 1, 1)"
            )
            assert r.sqlcode == SQLCODE_OK and r.outputs == {"N": "1"}

            # Host var on LHS
            r = db.execute_sql(
                "SELECT COUNT(*) INTO :N FROM ITEMS WHERE :BOUND > SUBSTR(ID, 1, 1)",
                {"BOUND": "9"},
            )
            assert r.sqlcode == SQLCODE_OK and r.outputs == {"N": "3"}

            # Host var blank-padded equality on LHS
            r = db.execute_sql(
                "SELECT ID INTO :X FROM ITEMS WHERE :P = SUBSTR(ID, 1, 4)",
                {"P": "A001   "},
            )
            assert r.sqlcode == SQLCODE_OK and r.outputs == {"X": "A001"}

            # Host var vs host var (no double COLLATE EBCDIC)
            translated = translate_db2_sql(
                "SELECT COUNT(*) INTO :N FROM ITEMS WHERE :LO < :HI"
            )
            assert "COLLATE EBCDIC COLLATE EBCDIC" not in translated.sql
            r = db.execute_sql(
                "SELECT COUNT(*) INTO :N FROM ITEMS WHERE :LO < :HI",
                {"LO": "A", "HI": "1"},
            )
            assert r.sqlcode == SQLCODE_OK and r.outputs == {"N": "3"}

            # Left-hand BETWEEN / NOT BETWEEN
            r = db.execute_sql(
                "SELECT COUNT(*) INTO :N FROM ITEMS "
                "WHERE :V BETWEEN SUBSTR(ID, 1, 1) AND '9'",
                {"V": "A"},
            )
            assert r.sqlcode == SQLCODE_OK and r.outputs == {"N": "2"}

            r = db.execute_sql(
                "SELECT COUNT(*) INTO :N FROM ITEMS "
                "WHERE 'A' NOT BETWEEN SUBSTR(ID, 1, 1) AND '9'"
            )
            assert r.sqlcode == SQLCODE_OK and r.outputs == {"N": "1"}


# ---------------------------------------------------------------------------
# F24.3 — _FOR_UPDATE_RE vs _FETCH_FIRST_RE
# ---------------------------------------------------------------------------


class TestF243ForUpdateFetchFirst:
    def _engine(self) -> Db2SqliteEngine:
        db = Db2SqliteEngine()
        db.load_ddl(
            "CREATE TABLE ACCT (ID INTEGER PRIMARY KEY, BAL DECIMAL(9, 2), NAME CHAR(6));"
        )
        db.seed_rows(
            "ACCT",
            [
                {"ID": 1, "BAL": 10.0, "NAME": "ONE"},
                {"ID": 2, "BAL": 20.0, "NAME": "TWO"},
                {"ID": 3, "BAL": 30.0, "NAME": "THREE"},
            ],
        )
        return db

    @pytest.mark.parametrize(
        ("clause", "expected_ids"),
        [
            ("FOR UPDATE FETCH FIRST 2 ROWS ONLY", ["1", "2"]),
            ("FOR UPDATE OF BAL FETCH FIRST 2 ROWS ONLY", ["1", "2"]),
            ("FOR UPDATE OF BAL, NAME FETCH FIRST 1 ROW ONLY", ["1"]),
            ("FETCH FIRST 2 ROWS ONLY FOR UPDATE OF BAL", ["1", "2"]),
            ("FOR UPDATE OF BAL FETCH FIRST 1 ROW ONLY WITH UR", ["1"]),
            ("FOR UPDATE WITH RS FETCH FIRST 2 ROWS ONLY", ["1", "2"]),
            ("FOR READ ONLY FETCH FIRST 2 ROWS ONLY", ["1", "2"]),
        ],
    )
    def test_cursor_for_update_preserves_fetch_first_limit(
        self, clause: str, expected_ids: list[str]
    ) -> None:
        with self._engine() as db:
            db.execute_sql(
                f"DECLARE C1 CURSOR FOR SELECT ID FROM ACCT ORDER BY ID {clause}"
            )
            assert db.execute_sql("OPEN C1").sqlcode == SQLCODE_OK
            got: list[str] = []
            while True:
                res = db.execute_sql("FETCH C1 INTO :ID")
                if res.sqlcode == SQLCODE_NOT_FOUND:
                    break
                assert res.sqlcode == SQLCODE_OK
                got.append(res.outputs["ID"])
            assert got == expected_ids

    def test_rewrite_syntax_for_update_is_bounded_and_preserves_literals(self) -> None:
        assert (
            rewrite_syntax("SELECT A FROM T FOR UPDATE OF A, B LIMIT 5", [])
            == "SELECT A FROM T LIMIT 5"
        )
        assert (
            rewrite_syntax('SELECT A FROM T FOR UPDATE OF T.A, "B" LIMIT 3', [])
            == "SELECT A FROM T LIMIT 3"
        )
        translated = translate_db2_sql(
            "SELECT 'FOR UPDATE OF A' FROM T FOR UPDATE OF B FETCH FIRST 2 ROWS ONLY"
        )
        assert "'FOR UPDATE OF A'" in translated.sql
        assert "LIMIT 2" in translated.sql
        assert "FOR UPDATE" not in translated.sql.replace("'FOR UPDATE OF A'", "")


# ---------------------------------------------------------------------------
# F24.4 — WITH and WITH RECURSIVE CTEs
# ---------------------------------------------------------------------------


class TestF244WithCtes:
    DDL = """
    CREATE TABLE PARENT (
        ID CHAR(4) NOT NULL PRIMARY KEY,
        NAME CHAR(8),
        BAL DECIMAL(9, 2)
    );
    CREATE TABLE CHILD (
        CID INTEGER NOT NULL PRIMARY KEY,
        PID CHAR(4) NOT NULL,
        FOREIGN KEY (PID) REFERENCES PARENT (ID)
    );
    CREATE TABLE ARCHIVE (
        ID CHAR(4) NOT NULL PRIMARY KEY,
        BAL DECIMAL(9, 2)
    );
    """

    def _engine(self) -> Db2SqliteEngine:
        db = Db2SqliteEngine()
        db.load_ddl(self.DDL)
        db.seed_rows(
            "PARENT",
            [
                {"ID": "0001", "NAME": "ALICE", "BAL": 100.0},
                {"ID": "0002", "NAME": "BOB", "BAL": 250.0},
                {"ID": "0003", "NAME": "CAROL", "BAL": 500.0},
            ],
        )
        db.seed_rows("CHILD", [{"CID": 1, "PID": "0001"}])
        return db

    def test_validate_db2_sql_cte_accept_and_fail_closed(self) -> None:
        assert validate_db2_sql("WITH C AS (SELECT 1 FROM T) SELECT * FROM C") is None
        assert (
            validate_db2_sql(
                "WITH RECURSIVE S(N) AS (SELECT 1 UNION ALL SELECT N+1 FROM S WHERE N < 5) "
                "SELECT SUM(N) INTO :X FROM S"
            )
            is None
        )
        assert (
            validate_db2_sql(
                "DECLARE C1 CURSOR FOR WITH C AS (SELECT ID FROM T) SELECT ID FROM C"
            )
            is None
        )
        # Fail closed on malformed CTEs, disallowed main verbs, and forbidden constructs
        assert validate_db2_sql("WITH") is not None
        assert validate_db2_sql("WITH C AS (SELECT 1)") is not None
        assert validate_db2_sql("WITH C AS (SELECT 1") is not None
        assert validate_db2_sql("WITH C AS (SELECT 1) MERGE INTO T") is not None
        assert validate_db2_sql("WITH C AS (SELECT 1) DROP TABLE T") is not None
        assert (
            validate_db2_sql("WITH C AS (SELECT 1) SELECT ROW_NUMBER() OVER () FROM C")
            is not None
        )
        assert (
            validate_db2_sql("DECLARE C1 CURSOR FOR WITH C AS (SELECT 1) DROP TABLE T")
            is not None
        )

    def test_with_select_into_host_var_order_multiple_ctes_and_recursive(self) -> None:
        with self._engine() as db:
            # Host vars in both CTE body and outer query preserve left-to-right binding
            r = db.execute_sql(
                "WITH RICH AS (SELECT ID, BAL FROM PARENT WHERE BAL > :MIN_BAL) "
                "SELECT ID, BAL INTO :OUT_ID, :OUT_BAL FROM RICH WHERE ID = :TARGET",
                {"MIN_BAL": 150, "TARGET": "0002"},
            )
            assert r.sqlcode == SQLCODE_OK
            assert r.outputs == {"OUT_ID": "0002", "OUT_BAL": "250"}

            # 0 rows -> 100; >1 row -> -811
            r0 = db.execute_sql(
                "WITH RICH AS (SELECT ID FROM PARENT WHERE BAL > 9999) "
                "SELECT ID INTO :X FROM RICH"
            )
            assert r0.sqlcode == SQLCODE_NOT_FOUND

            rm = db.execute_sql(
                "WITH ALL_P AS (SELECT ID FROM PARENT) SELECT ID INTO :X FROM ALL_P"
            )
            assert rm.sqlcode == SQLCODE_CARDINALITY

            # Multiple CTEs + CTE named CS (must NOT be stripped as isolation clause!)
            r_cs = db.execute_sql(
                "WITH CS AS (SELECT ID, BAL FROM PARENT WHERE BAL >= 250), "
                "B(ID2) AS (SELECT ID FROM CS WHERE BAL <= 300) "
                "SELECT ID2 INTO :X FROM B"
            )
            assert r_cs.sqlcode == SQLCODE_OK and r_cs.outputs == {"X": "0002"}

            # WITH RECURSIVE
            r_rec = db.execute_sql(
                "WITH RECURSIVE SEQ(N) AS ("
                "SELECT 1 FROM SYSIBM.SYSDUMMY1 "
                "UNION ALL SELECT N + 1 FROM SEQ WHERE N < 5"
                ") SELECT SUM(N) INTO :TOTAL FROM SEQ"
            )
            assert r_rec.sqlcode == SQLCODE_OK and r_rec.outputs == {"TOTAL": "15"}

            # DB2-style recursive CTE without RECURSIVE keyword
            r_rec2 = db.execute_sql(
                "WITH SEQ(N) AS ("
                "SELECT 1 FROM SYSIBM.SYSDUMMY1 "
                "UNION ALL SELECT N + 1 FROM SEQ WHERE N < 4"
                ") SELECT SUM(N) INTO :TOTAL FROM SEQ"
            )
            assert r_rec2.sqlcode == SQLCODE_OK and r_rec2.outputs == {"TOTAL": "10"}

    def test_with_dml_exact_rowcount_triggers_fk_and_cursor_and_broker(self) -> None:
        with self._engine() as db:
            # WITH ... INSERT (table ARCHIVE has CHAR+DECIMAL normalization triggers!)
            r_ins = db.execute_sql(
                "WITH HIGH AS (SELECT ID, BAL FROM PARENT WHERE BAL >= 250) "
                "INSERT INTO ARCHIVE (ID, BAL) SELECT ID, BAL FROM HIGH"
            )
            assert r_ins.sqlcode == SQLCODE_OK and r_ins.sqlerrd3 == 2

            # 0-row WITH ... INSERT -> SQLCODE 100
            r_ins0 = db.execute_sql(
                "WITH NONE_P AS (SELECT ID, BAL FROM PARENT WHERE BAL > 9999) "
                "INSERT INTO ARCHIVE (ID, BAL) SELECT ID, BAL FROM NONE_P"
            )
            assert r_ins0.sqlcode == SQLCODE_NOT_FOUND and r_ins0.sqlerrd3 == 0

            # WITH ... UPDATE (verifies _ebcdic_compares does NOT mangle SET!)
            r_upd = db.execute_sql(
                "WITH TARGET AS (SELECT ID FROM PARENT WHERE BAL >= 250) "
                "UPDATE PARENT SET NAME = 'VIP' WHERE ID IN (SELECT ID FROM TARGET)"
            )
            assert r_upd.sqlcode == SQLCODE_OK and r_upd.sqlerrd3 == 2
            names = {r["ID"].strip(): r["NAME"] for r in db.dump_table("PARENT")}
            assert names["0002"] == "VIP     "
            assert names["0003"] == "VIP     "
            assert names["0001"] == "ALICE   "

            # 0-row WITH ... UPDATE -> SQLCODE 100
            r_upd0 = db.execute_sql(
                "WITH EMPTY AS (SELECT ID FROM PARENT WHERE BAL > 9999) "
                "UPDATE PARENT SET NAME = 'NO' WHERE ID IN (SELECT ID FROM EMPTY)"
            )
            assert r_upd0.sqlcode == SQLCODE_NOT_FOUND and r_upd0.sqlerrd3 == 0

            # WITH ... DELETE -> exact rowcount, 0-row -> 100, FK violation -> -532
            r_del = db.execute_sql(
                "WITH DEAD AS (SELECT ID FROM PARENT WHERE ID = '0003') "
                "DELETE FROM PARENT WHERE ID IN (SELECT ID FROM DEAD)"
            )
            assert r_del.sqlcode == SQLCODE_OK and r_del.sqlerrd3 == 1

            r_del0 = db.execute_sql(
                "WITH DEAD AS (SELECT ID FROM PARENT WHERE ID = '9999') "
                "DELETE FROM PARENT WHERE ID IN (SELECT ID FROM DEAD)"
            )
            assert r_del0.sqlcode == SQLCODE_NOT_FOUND and r_del0.sqlerrd3 == 0

            r_fk = db.execute_sql(
                "WITH LOCKED AS (SELECT ID FROM PARENT WHERE ID = '0001') "
                "DELETE FROM PARENT WHERE ID IN (SELECT ID FROM LOCKED)"
            )
            assert r_fk.sqlcode == SQLCODE_FK_DELETE_VIOLATION

            # DECLARE cursor FOR WITH ... SELECT ...
            db.execute_sql(
                "DECLARE C_CTE CURSOR FOR "
                "WITH P AS (SELECT ID FROM PARENT ORDER BY ID) SELECT ID FROM P"
            )
            assert db.execute_sql("OPEN C_CTE").sqlcode == SQLCODE_OK
            fetched: list[str] = []
            while True:
                fr = db.execute_sql("FETCH C_CTE INTO :ID")
                if fr.sqlcode == SQLCODE_NOT_FOUND:
                    break
                fetched.append(fr.outputs["ID"])
            assert fetched == ["0001", "0002"]
            assert db.execute_sql("CLOSE C_CTE").sqlcode == SQLCODE_OK

            # Broker handler round-trip
            handler = Db2SqliteBrokerHandler(db)
            resp = handler.handle(
                BrokerRequest(
                    seq=1,
                    category="SQL",
                    key="CTE",
                    fields={
                        "SQL": (
                            "WITH P AS (SELECT BAL FROM PARENT WHERE ID = '0002') "
                            "SELECT BAL INTO :OUT FROM P"
                        )
                    },
                )
            )
            assert resp.fields["SQLCODE"] == "0"
            assert resp.fields["OUT"] == "250"


# ---------------------------------------------------------------------------
# F24.5 — rewrite_durations bare alias disambiguation
# ---------------------------------------------------------------------------


class TestF245DurationBareAliases:
    DDL = """
    CREATE TABLE EVENTS (
        ID INTEGER PRIMARY KEY,
        AMT DECIMAL(9, 2),
        QTY INTEGER,
        D DATE,
        TM TIME,
        TS TIMESTAMP
    );
    """

    def _engine(self) -> Db2SqliteEngine:
        db = Db2SqliteEngine(current_date="2026-01-15")
        db.load_ddl(self.DDL)
        db.seed_rows(
            "EVENTS",
            [
                {
                    "ID": 1,
                    "AMT": 100.0,
                    "QTY": 10,
                    "D": "2026-01-31",
                    "TM": "10.30.00",
                    "TS": "2026-01-31-10.30.00.000500",
                }
            ],
        )
        return db

    def test_bare_aliases_not_rewritten_as_durations(self) -> None:
        # Direct rewrite_durations without DDL
        assert "__LU_ADD_DURATION" not in rewrite_durations(
            "SELECT AMT - 1 DAY FROM T", []
        )
        assert "__LU_ADD_DURATION" not in rewrite_durations(
            "SELECT COUNT(*) + 1 YEAR, X FROM T", []
        )
        assert "__LU_ADD_DURATION" not in rewrite_durations(
            "SELECT A - 1 MONTHS FROM T", []
        )

        with self._engine() as db:
            # Literal arithmetic with bare alias
            r = db.execute_sql("SELECT 1 + 2 DAY INTO :X FROM SYSIBM.SYSDUMMY1")
            assert r.sqlcode == SQLCODE_OK and r.outputs == {"X": "3"}

            r = db.execute_sql("SELECT 10 - 3 YEAR INTO :X FROM SYSIBM.SYSDUMMY1")
            assert r.sqlcode == SQLCODE_OK and r.outputs == {"X": "7"}

            # Aggregate / numeric functions with bare alias
            r = db.execute_sql("SELECT COUNT(*) + 1 DAY INTO :X FROM EVENTS")
            assert r.sqlcode == SQLCODE_OK and r.outputs == {"X": "2"}

            r = db.execute_sql("SELECT YEAR(D) - 1 YEAR INTO :X FROM EVENTS")
            assert r.sqlcode == SQLCODE_OK and r.outputs == {"X": "2025"}

            # Numeric DDL columns with bare alias
            r = db.execute_sql("SELECT QTY + 1 DAY INTO :X FROM EVENTS")
            assert r.sqlcode == SQLCODE_OK and r.outputs == {"X": "11"}

            r = db.execute_sql("SELECT AMT - 10 MONTHS INTO :X FROM EVENTS")
            assert r.sqlcode == SQLCODE_OK and r.outputs == {"X": "90"}

            # CTE preserving bare alias DAY
            r = db.execute_sql(
                "WITH C AS (SELECT AMT - 1 DAY FROM EVENTS) SELECT DAY INTO :X FROM C"
            )
            assert r.sqlcode == SQLCODE_OK and r.outputs == {"X": "99"}

            # Mixed: skipped alias + legitimate duration (no early break!)
            r = db.execute_sql(
                "SELECT -1 DAY, AMT - 1 DAY, D + 1 DAY INTO :A, :B, :C FROM EVENTS"
            )
            assert r.sqlcode == SQLCODE_OK
            assert r.outputs == {"A": "-1", "B": "99", "C": "2026-02-01"}

            # Numeric host variable with bare alias
            r = db.execute_sql(
                "SELECT :AMT + :N DAYS INTO :X FROM SYSIBM.SYSDUMMY1",
                {"AMT": 5, "N": 2},
            )
            assert r.sqlcode == SQLCODE_OK and r.outputs == {"X": "7"}

    def test_legitimate_durations_still_rewritten(self) -> None:
        with self._engine() as db:
            cases = [
                (
                    "SELECT CURRENT DATE - 30 DAYS INTO :X FROM SYSIBM.SYSDUMMY1",
                    "2025-12-16",
                ),
                ("SELECT D + 1 DAY INTO :X FROM EVENTS", "2026-02-01"),
                ("SELECT D + 1 MONTH - 2 DAYS INTO :X FROM EVENTS", "2026-02-26"),
                (
                    "SELECT '2026-01-15' + 10 DAYS INTO :X FROM SYSIBM.SYSDUMMY1",
                    "2026-01-25",
                ),
                ("SELECT D + 1 YEAR AS NEXT_YR INTO :X FROM EVENTS", "2027-01-31"),
                (
                    "SELECT TS - 500 MICROSECONDS INTO :X FROM EVENTS",
                    "2026-01-31-10.30.00.000000",
                ),
                ("SELECT TM + 2 HOURS + 30 MINUTES INTO :X FROM EVENTS", "13.00.00"),
                ("SELECT (D + 1 DAY) + 1 MONTH INTO :X FROM EVENTS", "2026-03-01"),
                (
                    "SELECT DATE ('2026-01-01') + 1 DAY INTO :X FROM SYSIBM.SYSDUMMY1",
                    "2026-01-02",
                ),
                ("SELECT ID INTO :X FROM EVENTS WHERE D + 1 DAY > '2026-01-31'", "1"),
            ]
            for sql, expected in cases:
                r = db.execute_sql(sql)
                assert r.sqlcode == SQLCODE_OK, f"{sql} failed: {r}"
                assert r.outputs == {"X": expected}, f"{sql} -> {r.outputs}"

            # SET :HV = and VALUES ... INTO with datetime host var
            r_set = db.execute_sql("SET :X = :HD - 1 DAY", {"HD": "2026-02-01"})
            assert r_set.sqlcode == SQLCODE_OK and r_set.outputs == {"X": "2026-01-31"}

            r_val = db.execute_sql("VALUES (:HD - 1 DAY) INTO :X", {"HD": "2026-02-01"})
            assert r_val.sqlcode == SQLCODE_OK and r_val.outputs == {"X": "2026-01-31"}

            # SELECT :HD + :N DAYS with datetime host var
            r_hv = db.execute_sql(
                "SELECT :HD + :N DAYS INTO :X FROM SYSIBM.SYSDUMMY1",
                {"HD": "2026-01-15", "N": 5},
            )
            assert r_hv.sqlcode == SQLCODE_OK and r_hv.outputs == {"X": "2026-01-20"}


# ---------------------------------------------------------------------------
# F24.6 — add_duration invalid unit/type & overflow rejection
# ---------------------------------------------------------------------------


class TestF246AddDurationValidation:
    @pytest.mark.parametrize("unit", ["HOUR", "MINUTE", "SECOND", "MICROSECOND"])
    def test_time_units_rejected_on_date(self, unit: str) -> None:
        take_duration_error()
        with pytest.raises(ValueError, match="not valid for date"):
            add_duration("2026-01-15", 1, unit)
        assert take_duration_error() is True

    @pytest.mark.parametrize("unit", ["YEAR", "MONTH", "DAY", "MICROSECOND"])
    def test_date_and_micro_units_rejected_on_time(self, unit: str) -> None:
        take_duration_error()
        with pytest.raises(ValueError, match="not valid for time"):
            add_duration("10.00.00", 1, unit)
        assert take_duration_error() is True

    @pytest.mark.parametrize("unit", ["WEEK", "DECADE", "", None])
    def test_unknown_or_none_unit_raises_value_error(self, unit: object) -> None:
        take_duration_error()
        with pytest.raises(ValueError):
            add_duration("2026-01-15", 1, unit)
        assert take_duration_error() is True

    def test_calendar_overflow_and_valid_combos(self) -> None:
        take_duration_error()
        with pytest.raises(ValueError, match="overflow"):
            add_duration("9999-12-31", 1, "YEAR")
        assert take_duration_error() is True

        with pytest.raises(ValueError, match="overflow"):
            add_duration("0001-01-01", -1, "DAY")
        assert take_duration_error() is True

        # Valid combinations + plural units + NULL input
        assert add_duration("2026-01-15", 2, "DAYS") == "2026-01-17"
        assert add_duration("10.00.00", 30, "MINUTES") == "10.30.00"
        assert add_duration("2026-01-15-10.00.00.000000", 5, "MICROSECONDS") == (
            "2026-01-15-10.00.00.000005"
        )
        assert add_duration(None, 1, "DAY") is None

    def test_engine_maps_invalid_duration_to_sqlcode_minus_182(self) -> None:
        assert SQLSTATE_BY_SQLCODE[SQLCODE_DATETIME_ARITHMETIC] == "42816"
        with Db2SqliteEngine() as db:
            db.load_ddl("CREATE TABLE DT (ID INT PRIMARY KEY, D DATE, TM TIME);")
            db.seed_rows("DT", [{"ID": 1, "D": "2026-01-15", "TM": "10.00.00"}])

            r1 = db.execute_sql("SELECT D + 5 HOURS INTO :X FROM DT WHERE ID = 1")
            assert r1.sqlcode == SQLCODE_DATETIME_ARITHMETIC

            r2 = db.execute_sql("SELECT TM + 1 DAY INTO :X FROM DT WHERE ID = 1")
            assert r2.sqlcode == SQLCODE_DATETIME_ARITHMETIC

            handler = Db2SqliteBrokerHandler(db)
            resp = handler.handle(
                BrokerRequest(
                    seq=1,
                    category="SQL",
                    key="BAD_DUR",
                    fields={"SQL": "SELECT D + 5 HOURS INTO :X FROM DT WHERE ID = 1"},
                )
            )
            assert resp.fields["SQLCODE"] == "-182"
            assert resp.fields["SQLSTATE"] == "42816"


# ---------------------------------------------------------------------------
# F24.7 — seed_rows immediate commit semantics
# ---------------------------------------------------------------------------


class TestF247SeedRowsCommit:
    def test_seed_rows_under_open_txn_survives_rollback_and_keeps_cursors(self) -> None:
        with Db2SqliteEngine() as db:
            db.load_ddl(
                "CREATE TABLE T (ID INTEGER NOT NULL PRIMARY KEY, V VARCHAR(10));"
            )
            db.seed_rows("T", [{"ID": 1, "V": "INIT"}])

            # Open a cursor and start an uncommitted DML transaction
            db.execute_sql("DECLARE C1 CURSOR FOR SELECT ID FROM T ORDER BY ID")
            assert db.execute_sql("OPEN C1").sqlcode == SQLCODE_OK
            assert (
                db.execute_sql("INSERT INTO T VALUES (2, 'DML')").sqlcode == SQLCODE_OK
            )
            assert db._in_txn is True

            # seed_rows commits immediately without closing open cursors
            assert db.seed_rows("T", [{"ID": 3, "V": "SEEDED"}]) == 1
            assert db._in_txn is False
            assert db.execute_sql("FETCH C1 INTO :ID").outputs == {"ID": "1"}

            # Subsequent ROLLBACK does NOT wipe the seeded rows
            assert db.execute_sql("ROLLBACK").sqlcode == SQLCODE_OK
            ids = [row["ID"] for row in db.dump_table("T")]
            assert 3 in ids

    def test_seed_rows_failure_rolls_back_atomically_preserving_prior_txn(self) -> None:
        with Db2SqliteEngine() as db:
            db.load_ddl(
                "CREATE TABLE T (ID INTEGER NOT NULL PRIMARY KEY, SECRET VARCHAR(20));"
            )
            db.seed_rows("T", [{"ID": 1, "SECRET": "EXISTING"}])

            # Failing batch outside txn rolls back row 1 atomically
            with pytest.raises(SeedError) as exc_info:
                db.seed_rows(
                    "T",
                    [
                        {"ID": 10, "SECRET": "BATCH1"},
                        {"ID": 1, "SECRET": "123456789"},
                    ],
                )
            assert "row 2" in str(exc_info.value)
            assert str(SQLCODE_DUPLICATE_KEY) in str(exc_info.value)
            assert "123456789" not in str(exc_info.value)
            assert db._in_txn is False
            assert [r["ID"] for r in db.dump_table("T")] == [1]

            # Failing batch inside open txn rolls back only the seed savepoint
            assert (
                db.execute_sql("INSERT INTO T VALUES (2, 'IN_TXN')").sqlcode
                == SQLCODE_OK
            )
            assert db._in_txn is True
            with pytest.raises(SeedError, match="-803"):
                db.seed_rows(
                    "T",
                    [
                        {"ID": 20, "SECRET": "ROLLME"},
                        {"ID": 1, "SECRET": "DUP"},
                    ],
                )
            assert db._in_txn is True
            assert [r["ID"] for r in db.dump_table("T")] == [1, 2]
            # Prior txn can still be rolled back cleanly
            assert db.execute_sql("ROLLBACK").sqlcode == SQLCODE_OK
            assert [r["ID"] for r in db.dump_table("T")] == [1]


# ---------------------------------------------------------------------------
# F41 (DB2) — Consolidated table triggers (<= 2 per table)
# ---------------------------------------------------------------------------


class TestF41ConsolidatedTriggers:
    def _triggers_for(self, db: Db2SqliteEngine, tbl_name: str) -> list[str]:
        rows = db._conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'trigger' AND tbl_name = ?",
            (tbl_name,),
        ).fetchall()
        return [r[0] for r in rows]

    def test_trigger_counts_and_combined_normalization(self) -> None:
        with Db2SqliteEngine() as db:
            db.load_ddl(
                """
                CREATE TABLE PLAIN (
                    ID INTEGER NOT NULL PRIMARY KEY,
                    AMT BIGINT
                );
                CREATE TABLE WIDE (
                    ID CHAR(4) NOT NULL PRIMARY KEY,
                    C1 CHAR(6),
                    C2 CHAR(5),
                    V1 VARCHAR(4),
                    V2 VARCHAR(6),
                    D1 DECIMAL(9, 2),
                    D2 DECIMAL(7, 3),
                    D3 DECIMAL(5, 0),
                    N1 INTEGER
                );
                CREATE TABLE WIDE_CHILD (
                    CID INTEGER PRIMARY KEY,
                    WID CHAR(4) REFERENCES WIDE(ID)
                );
                """
            )
            assert self._triggers_for(db, "PLAIN") == []
            wide_triggers = self._triggers_for(db, "WIDE")
            assert len(wide_triggers) == 2

            # Works even with recursive_triggers = ON
            db._conn.execute("PRAGMA recursive_triggers = ON")

            # INSERT normalizes all CHAR, VARCHAR, and DECIMAL columns in one shot
            r = db.execute_sql(
                "INSERT INTO WIDE (ID, C1, C2, V1, V2, D1, D2, D3, N1) "
                "VALUES ('A', 'HI', NULL, 'AB   ', NULL, 12.349, 5.6789, 12.7, 42)"
            )
            assert r.sqlcode == SQLCODE_OK
            row = db.dump_table("WIDE")[0]
            assert row == {
                "ID": "A   ",
                "C1": "HI    ",
                "C2": None,
                "V1": "AB  ",
                "V2": None,
                "D1": 12.34,
                "D2": 5.678,
                "D3": 12,
                "N1": 42,
            }

            # FK child referencing CHAR(4) parent PK
            assert (
                db.execute_sql("INSERT INTO WIDE_CHILD VALUES (1, 'A   ')").sqlcode
                == SQLCODE_OK
            )

            # UPDATE single DECIMAL column preserves sibling CHAR/NULL/FK
            assert (
                db.execute_sql("UPDATE WIDE SET D1 = 99.999 WHERE ID = 'A'").sqlcode
                == SQLCODE_OK
            )
            row = db.dump_table("WIDE")[0]
            assert row["D1"] == 99.99
            assert row["C1"] == "HI    "
            assert row["C2"] is None

            # UPDATE single CHAR column pads it without touching siblings
            assert (
                db.execute_sql("UPDATE WIDE SET C2 = 'OK' WHERE ID = 'A'").sqlcode
                == SQLCODE_OK
            )
            assert db.dump_table("WIDE")[0]["C2"] == "OK   "

            # UPDATE INTEGER-only column preserves everything
            assert (
                db.execute_sql("UPDATE WIDE SET N1 = 99 WHERE ID = 'A'").sqlcode
                == SQLCODE_OK
            )
            assert db.dump_table("WIDE")[0]["N1"] == 99

            # DECIMAL overflow still returns -406 on combined CHAR+DECIMAL INSERT
            r_ovf = db.execute_sql(
                "INSERT INTO WIDE (ID, C1, D1) VALUES ('B', 'TEST', 123456789.0)"
            )
            assert r_ovf.sqlcode == SQLCODE_NUMERIC_RANGE

    def test_rowid_fallback_and_shadowed_unsupported_ddl(self) -> None:
        with Db2SqliteEngine() as db:
            with pytest.raises(UnsupportedDdl):
                db.load_ddl(
                    "CREATE TABLE SHADOW (ROWID INT, _ROWID_ INT, OID INT, D DECIMAL(5, 2));"
                )


# ---------------------------------------------------------------------------
# F44 (DB2) — Context manager on Db2SqliteEngine
# ---------------------------------------------------------------------------


class TestF44ContextManager:
    def test_context_manager_normal_exception_and_idempotent_close(self) -> None:
        with Db2SqliteEngine() as db:
            assert db.execute_sql("SELECT 1 INTO :X FROM SYSIBM.SYSDUMMY1").outputs == {
                "X": "1"
            }
        with pytest.raises(sqlite3.ProgrammingError):
            db._conn.execute("SELECT 1")

        # Exception inside with-block still closes connection and propagates
        captured: Db2SqliteEngine | None = None
        with pytest.raises(RuntimeError, match="boom"):
            with Db2SqliteEngine() as db2:
                captured = db2
                raise RuntimeError("boom")
        assert captured is not None
        with pytest.raises(sqlite3.ProgrammingError):
            captured._conn.execute("SELECT 1")

        # Explicit close inside with-block is idempotent
        with Db2SqliteEngine() as db3:
            db3.close()
            db3.close()


# ---------------------------------------------------------------------------
# F47 (DB2) — Deduplicated EBCDIC table
# ---------------------------------------------------------------------------


class TestF47SharedEbcdicTable:
    def test_db2_modules_share_ebcdic_table_without_duplication(self) -> None:
        assert not hasattr(db2_functions, "_ebcdic_bytes")
        assert not hasattr(db2_functions, "_EBCDIC_BYTES")
        assert db2_functions.EBCDIC_TABLE is _ebcdic.EBCDIC_TABLE
        assert db2_sqlite.EBCDIC_TABLE is _ebcdic.EBCDIC_TABLE
        assert "vsam_store" not in inspect.getsource(db2_sqlite)

        assert hex_text("0001") == "F0F0F0F1"
        assert hex_text("\x00") == "00"
        assert hex_text("\xff") == "FF"
        assert hex_text("A\u2603\xff0") == "C16FFFF0"
        # 2-arg TRANSLATE uses EBCDIC code point index into `to`
        table = "".join("*" if i == 0xC1 else "." for i in range(256))
        assert translate("A0", table) == "*."


# ---------------------------------------------------------------------------
# Iter 2 Regression Tests — All 12 Challenger Defects
# ---------------------------------------------------------------------------


class TestIter2AdversarialRegressions:
    def test_defect01_declare_cursor_for_with_dml_rejected_without_mutation(
        self,
    ) -> None:
        with Db2SqliteEngine() as db:
            db.load_ddl(
                "CREATE TABLE ACCT (ID CHAR(4) NOT NULL PRIMARY KEY, BAL INTEGER);"
            )
            db.seed_rows("ACCT", [{"ID": "A001", "BAL": 100}])

            for dml in (
                "DECLARE C1 CURSOR FOR WITH a AS (SELECT ID FROM ACCT) DELETE FROM ACCT WHERE ID IN (SELECT ID FROM a)",
                "DECLARE C1 CURSOR FOR WITH a AS (SELECT ID FROM ACCT) UPDATE ACCT SET BAL = 0 WHERE ID IN (SELECT ID FROM a)",
                "DECLARE C1 CURSOR FOR WITH a AS (SELECT 'B001' AS ID, 50 AS BAL FROM SYSIBM.SYSDUMMY1) INSERT INTO ACCT SELECT ID, BAL FROM a",
            ):
                assert validate_db2_sql(dml) is not None
                res = db.execute_sql(dml)
                assert res.sqlcode == db2_sqlite.SQLCODE_UNTRANSLATABLE

            assert db.dump_table("ACCT") == [{"ID": "A001", "BAL": 100}]

            # Valid DECLARE CURSOR FOR WITH ... SELECT still works
            sel = (
                "DECLARE C2 CURSOR FOR WITH a AS (SELECT ID FROM ACCT) SELECT ID FROM a"
            )
            assert validate_db2_sql(sel) is None
            assert db.execute_sql(sel).sqlcode == SQLCODE_OK
            assert db.execute_sql("OPEN C2").sqlcode == SQLCODE_OK
            assert db.execute_sql("FETCH C2 INTO :OUT").outputs == {"OUT": "A001"}

    def test_defect02_between_upper_bound_ebcdic_before_then_comma_etc(self) -> None:
        with Db2SqliteEngine() as db:
            db.load_ddl("CREATE TABLE T (ID CHAR(4) NOT NULL PRIMARY KEY, A CHAR(1));")
            db.seed_rows(
                "T",
                [
                    {"ID": "a001", "A": " "},
                    {"ID": "A001", "A": " "},
                    {"ID": "Z001", "A": " "},
                    {"ID": "1001", "A": " "},
                    {"ID": "9001", "A": " "},
                ],
            )
            # CASE WHEN ... BETWEEN 'a' AND 'Z' THEN ...
            r1 = db.execute_sql(
                "SELECT CASE WHEN SUBSTR(ID, 1, 1) BETWEEN 'a' AND 'Z' "
                "THEN 'Y' ELSE 'N' END INTO :OUT FROM T WHERE ID = '9001'"
            )
            assert r1.sqlcode == SQLCODE_OK and r1.outputs == {"OUT": "N"}

            # UPDATE SET A = CASE WHEN ... BETWEEN 'a' AND 'Z' THEN ...
            r2 = db.execute_sql(
                "UPDATE T SET A = CASE WHEN SUBSTR(ID, 1, 1) BETWEEN 'a' AND 'Z' "
                "THEN 'Y' ELSE 'N' END"
            )
            assert r2.sqlcode == SQLCODE_OK and r2.sqlerrd3 == 5
            got = {row["ID"]: row["A"] for row in db.dump_table("T")}
            assert got == {
                "a001": "Y",
                "A001": "Y",
                "Z001": "Y",
                "1001": "N",
                "9001": "N",
            }

            # NOT BETWEEN before THEN
            r3 = db.execute_sql(
                "SELECT CASE WHEN SUBSTR(ID, 1, 1) NOT BETWEEN 'a' AND 'Z' "
                "THEN 'Y' ELSE 'N' END INTO :OUT FROM T WHERE ID = '9001'"
            )
            assert r3.sqlcode == SQLCODE_OK and r3.outputs == {"OUT": "Y"}

            # BETWEEN followed by comma in SELECT list
            r4 = db.execute_sql(
                "SELECT SUBSTR(ID, 1, 1) BETWEEN 'a' AND 'Z', ID "
                "INTO :FLAG, :OID FROM T WHERE ID = '9001'"
            )
            assert r4.sqlcode == SQLCODE_OK
            assert r4.outputs == {"FLAG": "0", "OID": "9001"}

            # BETWEEN followed by FROM in SELECT list
            r5 = db.execute_sql(
                "SELECT SUBSTR(ID, 1, 1) BETWEEN 'a' AND 'Z' "
                "INTO :FLAG FROM T WHERE ID = '9001'"
            )
            assert r5.sqlcode == SQLCODE_OK and r5.outputs == {"FLAG": "0"}

    def test_defect03_for_update_escaped_double_quotes_in_ident(self) -> None:
        translated = translate_db2_sql(
            'SELECT "A""B" FROM T FOR UPDATE OF "A""B" FETCH FIRST 2 ROWS ONLY'
        )
        assert translated.sql == 'SELECT "A""B" FROM T LIMIT 2'
        assert (
            rewrite_syntax(
                'SELECT "A""B" FROM T FOR UPDATE OF "T"."A""B", "C""D" LIMIT 2', []
            )
            == 'SELECT "A""B" FROM T LIMIT 2'
        )

    def test_defect04_cte_escaped_double_quotes_in_name(self) -> None:
        with Db2SqliteEngine() as db:
            db.load_ddl("CREATE TABLE T (ID CHAR(4) NOT NULL PRIMARY KEY);")
            db.seed_rows("T", [{"ID": "A001"}])
            r = db.execute_sql(
                'WITH "MY""CTE" AS (SELECT ID FROM T) '
                'SELECT ID INTO :OUT FROM "MY""CTE"'
            )
            assert r.sqlcode == SQLCODE_OK and r.outputs == {"OUT": "A001"}

    def test_defect05_declared_cursor_retranslates_with_live_host_vars(self) -> None:
        with Db2SqliteEngine() as db:
            db.execute_sql(
                "DECLARE C_DT CURSOR FOR SELECT :HD + 1 DAY FROM SYSIBM.SYSDUMMY1"
            )
            assert (
                db.execute_sql("OPEN C_DT", {"HD": "2026-01-15"}).sqlcode == SQLCODE_OK
            )
            assert db.execute_sql("FETCH C_DT INTO :OUT").outputs == {
                "OUT": "2026-01-16"
            }
            assert db.execute_sql("CLOSE C_DT").sqlcode == SQLCODE_OK

            # Numeric host variable in cursor still respects bare alias DAY
            db.execute_sql(
                "DECLARE C_NUM CURSOR FOR SELECT :AMT - 1 DAY FROM SYSIBM.SYSDUMMY1"
            )
            assert db.execute_sql("OPEN C_NUM", {"AMT": 5}).sqlcode == SQLCODE_OK
            assert db.execute_sql("FETCH C_NUM INTO :OUT").outputs == {"OUT": "4"}
            assert db.execute_sql("CLOSE C_NUM").sqlcode == SQLCODE_OK

            # Re-opening C_DT with a numeric value switches cleanly to bare alias
            assert db.execute_sql("OPEN C_DT", {"HD": 10}).sqlcode == SQLCODE_OK
            assert db.execute_sql("FETCH C_DT INTO :OUT").outputs == {"OUT": "11"}
            assert db.execute_sql("CLOSE C_DT").sqlcode == SQLCODE_OK

    def test_defect06_coalesce_and_wrappers_track_host_var_indices(self) -> None:
        with Db2SqliteEngine() as db:
            r1 = db.execute_sql(
                "SELECT COALESCE(:HD, NULL) + 1 DAY INTO :R FROM SYSIBM.SYSDUMMY1",
                {"HD": "2026-01-15"},
            )
            assert r1.sqlcode == SQLCODE_OK and r1.outputs == {"R": "2026-01-16"}

            r2 = db.execute_sql(
                "SELECT COALESCE(NULL, :HD) + 1 DAY INTO :R FROM SYSIBM.SYSDUMMY1",
                {"HD": "2026-01-15"},
            )
            assert r2.sqlcode == SQLCODE_OK and r2.outputs == {"R": "2026-01-16"}

            r3 = db.execute_sql(
                "SELECT :X, COALESCE(:A, :HD) + 1 DAY INTO :OX, :R FROM SYSIBM.SYSDUMMY1",
                {"X": 7, "A": None, "HD": "2026-01-15"},
            )
            assert r3.sqlcode == SQLCODE_OK
            assert r3.outputs == {"OX": "7", "R": "2026-01-16"}

            r4 = db.execute_sql(
                "SELECT IFNULL(:HD, '2026-01-01') + 1 DAY INTO :R FROM SYSIBM.SYSDUMMY1",
                {"HD": "2026-01-15"},
            )
            assert r4.sqlcode == SQLCODE_OK and r4.outputs == {"R": "2026-01-16"}

            # Numeric COALESCE still preserves bare alias
            r5 = db.execute_sql(
                "SELECT COALESCE(:AMT, 0) - 1 DAY INTO :R FROM SYSIBM.SYSDUMMY1",
                {"AMT": 5},
            )
            assert r5.sqlcode == SQLCODE_OK and r5.outputs == {"R": "4"}

    def test_defect07_join_on_and_using_parens_preserve_subsequent_tables(
        self,
    ) -> None:
        with Db2SqliteEngine() as db:
            db.load_ddl(
                """
                CREATE TABLE T1 (ID INTEGER PRIMARY KEY);
                CREATE TABLE T2 (ID INTEGER PRIMARY KEY);
                CREATE TABLE T3 (ID INTEGER PRIMARY KEY, DCOL DECIMAL(5, 0), DT DATE);
                """
            )
            db.seed_rows("T1", [{"ID": 1}])
            db.seed_rows("T2", [{"ID": 1}])
            db.seed_rows("T3", [{"ID": 1, "DCOL": 5, "DT": "2026-01-15"}])

            r1 = db.execute_sql(
                "SELECT c.DCOL / 2 INTO :A "
                "FROM T1 a JOIN T2 b ON (a.ID = b.ID) JOIN T3 c ON b.ID = c.ID"
            )
            assert r1.sqlcode == SQLCODE_OK and r1.outputs == {"A": "2.5"}

            r2 = db.execute_sql(
                "SELECT c.DT + 1 DAY INTO :R "
                "FROM T1 a JOIN T2 b ON (a.ID = b.ID) JOIN T3 c ON b.ID = c.ID"
            )
            assert r2.sqlcode == SQLCODE_OK and r2.outputs == {"R": "2026-01-16"}

            r3 = db.execute_sql(
                "SELECT c.DCOL / 2, c.DT + 1 DAY INTO :A, :R "
                "FROM T1 a JOIN T2 b USING (ID) JOIN T3 c ON (b.ID = c.ID)"
            )
            assert r3.sqlcode == SQLCODE_OK
            assert r3.outputs == {"A": "2.5", "R": "2026-01-16"}

    def test_defect08_scalar_subquery_case_and_cte_aliased_datetime_durations(
        self,
    ) -> None:
        with Db2SqliteEngine() as db:
            db.load_ddl(
                """
                CREATE TABLE EVENTS (ID INTEGER PRIMARY KEY, D DATE, N INTEGER);
                CREATE TABLE OTHER (ID INTEGER PRIMARY KEY, D INTEGER);
                """
            )
            db.seed_rows("EVENTS", [{"ID": 1, "D": "2026-01-15", "N": 5}])
            db.seed_rows("OTHER", [{"ID": 1, "D": 10}])

            # Scalar subquery
            r1 = db.execute_sql(
                "SELECT (SELECT D FROM EVENTS) + 1 DAY INTO :R FROM SYSIBM.SYSDUMMY1"
            )
            assert r1.sqlcode == SQLCODE_OK and r1.outputs == {"R": "2026-01-16"}

            # Scalar subquery with shadowed column name (outer D is INT, inner D is DATE)
            r1b = db.execute_sql(
                "SELECT (SELECT D FROM EVENTS) + 1 DAY INTO :R FROM OTHER"
            )
            assert r1b.sqlcode == SQLCODE_OK and r1b.outputs == {"R": "2026-01-16"}

            # Parenthesized CASE
            r2 = db.execute_sql(
                "SELECT (CASE WHEN 1=1 THEN D ELSE '2026-01-01' END) + 1 DAY "
                "INTO :R FROM EVENTS"
            )
            assert r2.sqlcode == SQLCODE_OK and r2.outputs == {"R": "2026-01-16"}

            # Unparenthesized CASE
            r2b = db.execute_sql(
                "SELECT CASE WHEN 1=1 THEN D ELSE '2026-01-01' END + 1 DAY "
                "INTO :R FROM EVENTS"
            )
            assert r2b.sqlcode == SQLCODE_OK and r2b.outputs == {"R": "2026-01-16"}

            # Numeric CASE with date in WHEN still keeps bare alias
            r2c = db.execute_sql(
                "SELECT CASE WHEN D > '2026-01-01' THEN 5 ELSE 1 END - 1 DAY "
                "INTO :R FROM EVENTS"
            )
            assert r2c.sqlcode == SQLCODE_OK and r2c.outputs == {"R": "4"}

            # CTE-aliased datetime column
            r3 = db.execute_sql(
                "WITH C AS (SELECT D AS MY_DT FROM EVENTS) "
                "SELECT MY_DT + 1 DAY INTO :R FROM C"
            )
            assert r3.sqlcode == SQLCODE_OK and r3.outputs == {"R": "2026-01-16"}

            # Recursive CTE with date column duration
            r4 = db.execute_sql(
                "WITH RECURSIVE R(D_OUT) AS ("
                "SELECT D FROM EVENTS "
                "UNION ALL "
                "SELECT D_OUT + 1 DAY FROM R WHERE D_OUT < '2026-01-17'"
                ") SELECT MAX(D_OUT) INTO :R FROM R"
            )
            assert r4.sqlcode == SQLCODE_OK and r4.outputs == {"R": "2026-01-17"}

    def test_defect09_cte_column_alias_and_reverse_shadowing(self) -> None:
        with Db2SqliteEngine() as db:
            db.load_ddl(
                "CREATE TABLE NUMS (ID INTEGER PRIMARY KEY, D5 DECIMAL(5, 0), SINT SMALLINT);"
            )
            db.seed_rows("NUMS", [{"ID": 1, "D5": 5, "SINT": 5}])

            # Forward alias: DECIMAL(5, 0) AS X
            r1 = db.execute_sql(
                "WITH c AS (SELECT D5 AS X FROM NUMS) SELECT X / 2 INTO :A FROM c"
            )
            assert r1.sqlcode == SQLCODE_OK and r1.outputs == {"A": "2.5"}

            # Reverse shadowing: SMALLINT AS D5
            r2 = db.execute_sql(
                "WITH c AS (SELECT SINT AS D5 FROM NUMS) SELECT D5 / 2 INTO :A FROM c"
            )
            assert r2.sqlcode == SQLCODE_OK and r2.outputs == {"A": "2"}

            # Explicit CTE column list
            r3 = db.execute_sql(
                "WITH c(X, Y) AS (SELECT D5, SINT FROM NUMS) "
                "SELECT X / 2, Y / 2 INTO :A, :B FROM c"
            )
            assert r3.sqlcode == SQLCODE_OK and r3.outputs == {"A": "2.5", "B": "2"}

            # SELECT * and qualified SELECT n.* preserve decimal typing
            r4 = db.execute_sql(
                "WITH c AS (SELECT * FROM NUMS) SELECT D5 / 2, SINT / 2 INTO :A, :B FROM c"
            )
            assert r4.sqlcode == SQLCODE_OK and r4.outputs == {"A": "2.5", "B": "2"}

            r5 = db.execute_sql(
                "WITH c AS (SELECT n.* FROM NUMS n) SELECT D5 / 2 INTO :A FROM c"
            )
            assert r5.sqlcode == SQLCODE_OK and r5.outputs == {"A": "2.5"}

            # Chained CTEs preserve decimal arithmetic expressions
            r6 = db.execute_sql(
                "WITH c1 AS (SELECT D5 + 2 AS A FROM NUMS), "
                "c2 AS (SELECT A AS B FROM c1) "
                "SELECT B / 2 INTO :X FROM c2"
            )
            assert r6.sqlcode == SQLCODE_OK and r6.outputs == {"X": "3.5"}

    def test_defect10_scalar_subquery_column_shadowing_and_correlation(self) -> None:
        with Db2SqliteEngine() as db:
            db.load_ddl(
                """
                CREATE TABLE S1.T (ID INTEGER PRIMARY KEY, V INTEGER);
                CREATE TABLE S2.T (ID INTEGER PRIMARY KEY, V DECIMAL(5, 0));
                """
            )
            db.seed_rows("S1.T", [{"ID": 1, "V": 5}])
            db.seed_rows("S2.T", [{"ID": 1, "V": 5}])

            # Inner S2.T.V (DECIMAL) shadows outer S1.T.V (INT)
            r1 = db.execute_sql("SELECT (SELECT V FROM S2.T) / 2 INTO :A FROM S1.T")
            assert r1.sqlcode == SQLCODE_OK and r1.outputs == {"A": "2.5"}

            # Inner S1.T.V (INT) shadows outer S2.T.V (DECIMAL)
            r2 = db.execute_sql("SELECT (SELECT V FROM S1.T) / 2 INTO :A FROM S2.T")
            assert r2.sqlcode == SQLCODE_OK and r2.outputs == {"A": "2"}

            # Correlated outer alias falls back cleanly to outer DECIMAL column
            r3 = db.execute_sql(
                "SELECT (SELECT o.V / 2 FROM S1.T i WHERE i.ID = o.ID) "
                "INTO :A FROM S2.T o"
            )
            assert r3.sqlcode == SQLCODE_OK and r3.outputs == {"A": "2.5"}

    def test_defect11_cast_decimal_implicit_precision_and_num(self) -> None:
        with Db2SqliteEngine() as db:
            db.load_ddl("CREATE TABLE NUMS (ID INTEGER PRIMARY KEY, SINT SMALLINT);")
            db.seed_rows("NUMS", [{"ID": 1, "SINT": 5}])

            for cast_type in ("DECIMAL", "DEC", "NUMERIC", "NUM", "NUM(5, 0)"):
                r = db.execute_sql(
                    f"SELECT CAST(SINT AS {cast_type}) / 2 INTO :A FROM NUMS"
                )
                assert r.sqlcode == SQLCODE_OK, f"CAST AS {cast_type} failed: {r}"
                assert r.outputs == {"A": "2.5"}, f"CAST AS {cast_type} -> {r.outputs}"

    def test_defect12_add_duration_non_finite_amount_returns_minus_182(self) -> None:
        for bad_amount in (
            "Infinity",
            "-Infinity",
            "NaN",
            float("inf"),
            float("-inf"),
            float("nan"),
            "1e99999999",
        ):
            take_duration_error()
            with pytest.raises(ValueError, match="out of range"):
                add_duration("2026-01-15", bad_amount, "DAY")
            assert take_duration_error() is True

        with Db2SqliteEngine() as db:
            handler = Db2SqliteBrokerHandler(db)
            resp1 = handler.handle(
                BrokerRequest(
                    seq=1,
                    category="SQL",
                    key="INF1",
                    fields={
                        "SQL": "SELECT '2026-01-15' + (1e308 * 10) DAYS INTO :R FROM SYSIBM.SYSDUMMY1"
                    },
                )
            )
            assert resp1.fields["SQLCODE"] == "-182"
            assert resp1.fields["SQLSTATE"] == "42816"

            r2 = db.execute_sql(
                "SELECT '2026-01-15' + :N DAYS INTO :R FROM SYSIBM.SYSDUMMY1",
                {"N": float("inf")},
            )
            assert r2.sqlcode == SQLCODE_DATETIME_ARITHMETIC


# ---------------------------------------------------------------------------
# Iter 3 — Unified Recursive Scoping & 5 Surgical Non-Scoping Regressions
# ---------------------------------------------------------------------------


class TestIter3AdversarialRegressions:
    def test_iter3_01_duration_inside_subqueries_and_reverse_shadowing(self) -> None:
        with Db2SqliteEngine() as db:
            db.load_ddl(
                """
                CREATE TABLE EVENTS (ID INTEGER PRIMARY KEY, D DATE);
                CREATE TABLE T1 (ID INTEGER PRIMARY KEY, CREATED DATE);
                CREATE TABLE T2 (ID INTEGER PRIMARY KEY, DT DATE);
                CREATE TABLE S1.T (ID INTEGER PRIMARY KEY, D INTEGER);
                CREATE TABLE S2.T (ID INTEGER PRIMARY KEY, D DATE);
                """
            )
            db.seed_rows("EVENTS", [{"ID": 1, "D": "2026-01-15"}])
            db.seed_rows("T1", [{"ID": 1, "CREATED": "2026-01-01"}])
            db.seed_rows(
                "T2", [{"ID": 1, "DT": "2026-01-15"}, {"ID": 2, "DT": "2026-01-16"}]
            )
            db.seed_rows("S1.T", [{"ID": 1, "D": 100}])
            db.seed_rows("S2.T", [{"ID": 1, "D": "2026-01-15"}])

            # (a) Scalar subquery in SELECT
            r_a = db.execute_sql(
                "SELECT (SELECT D + 1 DAY FROM EVENTS) INTO :R FROM SYSIBM.SYSDUMMY1"
            )
            assert r_a.sqlcode == SQLCODE_OK and r_a.outputs == {"R": "2026-01-16"}

            # (b) Derived table in FROM
            r_b = db.execute_sql(
                "SELECT * INTO :R FROM (SELECT D + 1 DAY FROM EVENTS) sub"
            )
            assert r_b.sqlcode == SQLCODE_OK and r_b.outputs == {"R": "2026-01-16"}

            # (c) WHERE = (subquery) and WHERE IN (subquery)
            r_c1 = db.execute_sql(
                "SELECT ID INTO :ID FROM T2 WHERE DT = (SELECT D + 1 DAY FROM EVENTS)"
            )
            assert r_c1.sqlcode == SQLCODE_OK and r_c1.outputs == {"ID": "2"}

            r_c2 = db.execute_sql(
                "SELECT ID INTO :ID FROM T2 WHERE DT IN (SELECT D + 1 DAY FROM EVENTS)"
            )
            assert r_c2.sqlcode == SQLCODE_OK and r_c2.outputs == {"ID": "2"}

            # (d) UPDATE SET col = (subquery with duration)
            r_d = db.execute_sql(
                "UPDATE T1 SET CREATED = (SELECT DT + 1 DAY FROM T2 WHERE ID = 1) "
                "WHERE ID = 1"
            )
            assert r_d.sqlcode == SQLCODE_OK
            r_d_chk = db.execute_sql("SELECT CREATED INTO :C FROM T1 WHERE ID = 1")
            assert r_d_chk.sqlcode == SQLCODE_OK and r_d_chk.outputs == {
                "C": "2026-01-16"
            }

            # (e) Forward shadowing: outer INT, inner DATE
            r_e = db.execute_sql(
                "SELECT (SELECT D + 1 DAY FROM S2.T) INTO :R FROM S1.T"
            )
            assert r_e.sqlcode == SQLCODE_OK and r_e.outputs == {"R": "2026-01-16"}

            # (f) Reverse shadowing: outer DATE, inner INT with bare alias DAY
            r_f = db.execute_sql(
                "SELECT (SELECT D - 1 DAY FROM S1.T) INTO :R FROM S2.T"
            )
            assert r_f.sqlcode == SQLCODE_OK and r_f.outputs == {"R": "99"}

            # (g) Chained outer duration on inner duration
            r_g = db.execute_sql(
                "SELECT (SELECT D + 1 DAY FROM EVENTS) + 1 MONTH INTO :R "
                "FROM SYSIBM.SYSDUMMY1"
            )
            assert r_g.sqlcode == SQLCODE_OK and r_g.outputs == {"R": "2026-02-16"}

    def test_iter3_02_derived_table_decimal_and_datetime_metadata(self) -> None:
        with Db2SqliteEngine() as db:
            db.load_ddl(
                """
                CREATE TABLE T1 (ID INTEGER PRIMARY KEY, D1 DECIMAL(5, 0), DT1 DATE);
                CREATE TABLE T3 (ID INTEGER PRIMARY KEY, D3 DECIMAL(5, 0), DT3 DATE);
                """
            )
            db.seed_rows("T1", [{"ID": 1, "D1": 5, "DT1": "2026-01-10"}])
            db.seed_rows("T3", [{"ID": 1, "D3": 5, "DT3": "2026-01-15"}])

            # (a) Solo derived table, unqualified outer refs
            r_a = db.execute_sql(
                "SELECT D1 / 2, DT1 + 1 DAY INTO :A, :D "
                "FROM (SELECT D1, DT1 FROM T1) sub"
            )
            assert r_a.sqlcode == SQLCODE_OK and r_a.outputs == {
                "A": "2.5",
                "D": "2026-01-11",
            }

            # (b) Qualified outer refs
            r_b = db.execute_sql(
                "SELECT sub.D1 / 2, sub.DT1 + 1 DAY INTO :A, :D "
                "FROM (SELECT D1, DT1 FROM T1) sub"
            )
            assert r_b.sqlcode == SQLCODE_OK and r_b.outputs == {
                "A": "2.5",
                "D": "2026-01-11",
            }

            # (c) Joined derived table with base table
            r_c = db.execute_sql(
                "SELECT sub.D1 / 2, sub.DT1 + 1 DAY, c.D3 / 2, c.DT3 + 1 DAY "
                "INTO :A1, :D1, :A3, :D3 "
                "FROM (SELECT ID, D1, DT1 FROM T1) sub "
                "JOIN T3 c ON sub.ID = c.ID"
            )
            assert r_c.sqlcode == SQLCODE_OK and r_c.outputs == {
                "A1": "2.5",
                "D1": "2026-01-11",
                "A3": "2.5",
                "D3": "2026-01-16",
            }

            # (d) Aliased columns in derived table
            r_d = db.execute_sql(
                "SELECT sub.X / 2, sub.Y + 1 DAY INTO :A, :D "
                "FROM (SELECT D1 AS X, DT1 AS Y FROM T1) AS sub"
            )
            assert r_d.sqlcode == SQLCODE_OK and r_d.outputs == {
                "A": "2.5",
                "D": "2026-01-11",
            }

            # (e) Unaliased derived table
            r_e = db.execute_sql(
                "SELECT D1 / 2, DT1 + 1 DAY INTO :A, :D FROM (SELECT D1, DT1 FROM T1)"
            )
            assert r_e.sqlcode == SQLCODE_OK and r_e.outputs == {
                "A": "2.5",
                "D": "2026-01-11",
            }

    def test_iter3_03_recursive_cte_anchor_duration_no_hang(self) -> None:
        with Db2SqliteEngine() as db:
            db.load_ddl("CREATE TABLE EVENTS (ID INTEGER PRIMARY KEY, D DATE);")
            db.seed_rows("EVENTS", [{"ID": 1, "D": "2026-01-15"}])

            # (a) Column anchor duration terminating on date comparison (no infinite loop)
            r_a = db.execute_sql(
                "WITH RECURSIVE R(D_OUT) AS ("
                "  SELECT D + 1 DAY FROM EVENTS "
                "  UNION ALL "
                "  SELECT D_OUT + 1 DAY FROM R WHERE D_OUT < '2026-01-18'"
                ") SELECT MAX(D_OUT) INTO :R FROM R"
            )
            assert r_a.sqlcode == SQLCODE_OK and r_a.outputs == {"R": "2026-01-18"}

            # (b) Literal anchor duration
            r_b = db.execute_sql(
                "WITH RECURSIVE r(N, DT) AS ("
                "  SELECT 1, '2026-01-15' + 1 DAY FROM SYSIBM.SYSDUMMY1 "
                "  UNION ALL "
                "  SELECT N + 1, DT + 1 DAY FROM r WHERE N < 3"
                ") SELECT MAX(DT) INTO :R FROM r"
            )
            assert r_b.sqlcode == SQLCODE_OK and r_b.outputs == {"R": "2026-01-18"}

            # (c) Column anchor with numeric counter
            r_c = db.execute_sql(
                "WITH RECURSIVE r(N, DT) AS ("
                "  SELECT 1, D + 1 DAY FROM EVENTS "
                "  UNION ALL "
                "  SELECT N + 1, DT + 1 DAY FROM r WHERE N < 2"
                ") SELECT MAX(DT) INTO :R FROM r"
            )
            assert r_c.sqlcode == SQLCODE_OK and r_c.outputs == {"R": "2026-01-17"}

    def test_iter3_04_declare_cursor_rejects_non_query_and_paren_with_dml(self) -> None:
        bad_cursors = [
            "DECLARE C1 CURSOR FOR DELETE FROM ACCT",
            "DECLARE C1 CURSOR WITH HOLD FOR DELETE FROM ACCT",
            "DECLARE C1 CURSOR FOR UPDATE ACCT SET NAME = 'X'",
            "DECLARE C1 CURSOR FOR INSERT INTO ACCT VALUES ('b', 'B')",
            "DECLARE C1 CURSOR FOR DROP TABLE ACCT",
            "DECLARE C1 CURSOR FOR CREATE TABLE EVIL (X INTEGER)",
            "DECLARE C1 CURSOR FOR (WITH a AS (SELECT ID FROM ACCT) DELETE FROM ACCT)",
            "DECLARE C1 CURSOR FOR ((DELETE FROM ACCT))",
            "DECLARE C1 CURSOR FOR ()",
            "DECLARE C1 CURSOR FOR WITHHOLD",
        ]
        with Db2SqliteEngine() as db:
            db.load_ddl(
                """
                CREATE TABLE ACCT (ID CHAR(4) PRIMARY KEY, NAME CHAR(10));
                CREATE TABLE QTAB ("A)B" CHAR(4) PRIMARY KEY);
                """
            )
            db.seed_rows("ACCT", [{"ID": "a001", "NAME": "ALICE"}])
            db.seed_rows("QTAB", [{"A)B": "q001"}])

            for stmt in bad_cursors:
                issue = validate_db2_sql(stmt)
                assert issue is not None, f"expected rejection for: {stmt}"
                assert issue.code == "UNTRANSLATABLE_SQL"
                res = db.execute_sql(stmt)
                assert res.sqlcode == SQLCODE_UNTRANSLATABLE, f"{stmt} -> {res}"

            # Verify table remained completely untouched
            chk = db.execute_sql("SELECT ID, NAME INTO :ID, :NM FROM ACCT")
            assert chk.sqlcode == SQLCODE_OK
            assert chk.outputs == {"ID": "a001", "NM": "ALICE     "}

            # Valid parenthesized SELECT, quoted ')' ident, comment, WITH, UNION, VALUES
            valid_cases = [
                ("C2", "DECLARE C2 CURSOR FOR (SELECT ID FROM ACCT)", "a001"),
                ("C2B", 'DECLARE C2B CURSOR FOR ((SELECT "A)B" FROM QTAB))', "q001"),
                (
                    "C2C",
                    "DECLARE C2C CURSOR FOR (/* keep */ SELECT ID FROM ACCT)",
                    "a001",
                ),
                (
                    "C2D",
                    "DECLARE C2D CURSOR FOR (WITH a AS (SELECT ID FROM ACCT) SELECT ID FROM a)",
                    "a001",
                ),
                (
                    "C3",
                    "DECLARE C3 CURSOR FOR SELECT ID FROM ACCT UNION SELECT ID FROM ACCT",
                    "a001",
                ),
                ("C4", "DECLARE C4 CURSOR FOR VALUES (1)", "1"),
                ("C4B", "DECLARE C4B CURSOR FOR (VALUES (1))", "1"),
                ("C4C", "DECLARE C4C CURSOR FOR VALUES(1)", "1"),
            ]
            for name, decl, expected in valid_cases:
                assert validate_db2_sql(decl) is None, f"unexpectedly rejected: {decl}"
                assert db.execute_sql(decl).sqlcode == SQLCODE_OK
                assert db.execute_sql(f"OPEN {name}").sqlcode == SQLCODE_OK
                f = db.execute_sql(f"FETCH {name} INTO :OUT")
                assert f.sqlcode == SQLCODE_OK and f.outputs == {"OUT": expected}
                assert db.execute_sql(f"CLOSE {name}").sqlcode == SQLCODE_OK

    def test_iter3_05_parenthesized_join_preserves_inner_tables(self) -> None:
        with Db2SqliteEngine() as db:
            db.load_ddl(
                """
                CREATE TABLE T1 (ID INTEGER PRIMARY KEY, D1 DECIMAL(5, 0), DT1 DATE);
                CREATE TABLE T2 (ID INTEGER PRIMARY KEY, V INTEGER);
                CREATE TABLE T3 (ID INTEGER PRIMARY KEY, D3 DECIMAL(5, 0), DT3 DATE);
                """
            )
            db.seed_rows("T1", [{"ID": 1, "D1": 5, "DT1": "2026-01-10"}])
            db.seed_rows("T2", [{"ID": 1, "V": 10}])
            db.seed_rows("T3", [{"ID": 1, "D3": 5, "DT3": "2026-01-15"}])

            # (a) Parenthesized join group
            r_a = db.execute_sql(
                "SELECT a.D1 / 2, a.DT1 + 1 DAY, c.D3 / 2, c.DT3 + 1 DAY "
                "INTO :A1, :DT1, :A3, :DT3 "
                "FROM (T1 a JOIN T2 b ON a.ID = b.ID) JOIN T3 c ON b.ID = c.ID"
            )
            assert r_a.sqlcode == SQLCODE_OK and r_a.outputs == {
                "A1": "2.5",
                "DT1": "2026-01-11",
                "A3": "2.5",
                "DT3": "2026-01-16",
            }

            # (b) Nested parenthesized joins with parenthesized ON
            r_b = db.execute_sql(
                "SELECT a.D1 / 2, a.DT1 + 1 DAY, c.D3 / 2, c.DT3 + 1 DAY "
                "INTO :A1, :DT1, :A3, :DT3 "
                "FROM ((T1 a JOIN T2 b ON (a.ID = b.ID)) JOIN T3 c ON b.ID = c.ID)"
            )
            assert r_b.sqlcode == SQLCODE_OK and r_b.outputs == {
                "A1": "2.5",
                "DT1": "2026-01-11",
                "A3": "2.5",
                "DT3": "2026-01-16",
            }

            # (c) Derived table inside parenthesized join
            r_c = db.execute_sql(
                "SELECT a.D1 / 2, sub.D3 / 2, sub.DT3 + 1 DAY INTO :A1, :A3, :DT3 "
                "FROM (T1 a JOIN (SELECT ID, D3, DT3 FROM T3) sub ON a.ID = sub.ID)"
            )
            assert r_c.sqlcode == SQLCODE_OK and r_c.outputs == {
                "A1": "2.5",
                "A3": "2.5",
                "DT3": "2026-01-16",
            }

    def test_iter3_06_between_ebcdic_before_bare_alias_is_where_join_offset(
        self,
    ) -> None:
        with Db2SqliteEngine() as db:
            db.load_ddl(
                """
                CREATE TABLE T (ID CHAR(4) PRIMARY KEY, "A AND B" CHAR(1));
                CREATE TABLE J2 (ID CHAR(4) PRIMARY KEY);
                """
            )
            # In EBCDIC: 'a' (0x81) < 'm' (0x94) < 'Z' (0xE9) < '9' (0xF9).
            # In ASCII:  '9' (0x39) < 'Z' (0x5A) < 'a' (0x61) < 'm' (0x6D).
            db.seed_rows(
                "T",
                [
                    {"ID": "a001", "A AND B": "a"},
                    {"ID": "m001", "A AND B": "a"},
                    {"ID": "Z001", "A AND B": "a"},
                    {"ID": "9001", "A AND B": "a"},
                ],
            )
            db.seed_rows("J2", [{"ID": "a001"}, {"ID": "9001"}])

            # (a) Bare unquoted alias FLAG after BETWEEN ... AND 'Z'
            r_a = db.execute_sql(
                "SELECT FLAG INTO :OUT FROM ("
                "  SELECT SUBSTR(ID, 1, 1) BETWEEN 'a' AND 'Z' FLAG "
                "  FROM T WHERE ID = '9001'"
                ")"
            )
            assert r_a.sqlcode == SQLCODE_OK and r_a.outputs == {"OUT": "0"}

            # (b) Bare quoted alias "FLAG"
            r_b = db.execute_sql(
                'SELECT "FLAG" INTO :OUT FROM ('
                "  SELECT SUBSTR(ID, 1, 1) BETWEEN 'a' AND 'Z' \"FLAG\" "
                "  FROM T WHERE ID = '9001'"
                ")"
            )
            assert r_b.sqlcode == SQLCODE_OK and r_b.outputs == {"OUT": "0"}

            # (c) IS TRUE and IS NOT NULL after BETWEEN upper bound
            r_c1 = db.execute_sql(
                "SELECT COUNT(*) INTO :CNT FROM T "
                "WHERE SUBSTR(ID, 1, 1) BETWEEN 'a' AND 'Z' IS TRUE"
            )
            assert r_c1.sqlcode == SQLCODE_OK and r_c1.outputs == {"CNT": "3"}

            r_c2 = db.execute_sql(
                "SELECT COUNT(*) INTO :CNT FROM T "
                "WHERE (SUBSTR(ID, 1, 1) BETWEEN 'a' AND 'Z') IS NOT NULL "
                "AND SUBSTR(ID, 1, 1) BETWEEN 'a' AND 'Z' IS TRUE"
            )
            assert r_c2.sqlcode == SQLCODE_OK and r_c2.outputs == {"CNT": "3"}

            # (d) JOIN ... ON ... BETWEEN 'a' AND 'Z' WHERE ...
            r_d = db.execute_sql(
                "SELECT COUNT(*) INTO :CNT FROM T J1 "
                "JOIN J2 ON SUBSTR(J1.ID, 1, 1) BETWEEN 'a' AND 'Z' "
                "WHERE J1.ID = J2.ID"
            )
            assert r_d.sqlcode == SQLCODE_OK and r_d.outputs == {"CNT": "1"}

            # (e) OFFSET, CASE-in-lo, subquery-in-lo, quoted "A AND B", host vars
            r_e1 = db.execute_sql(
                "SELECT COUNT(*) INTO :CNT FROM ("
                "  SELECT ID FROM T WHERE SUBSTR(ID, 1, 1) BETWEEN 'a' AND 'Z' "
                "  LIMIT 10 OFFSET 0"
                ")"
            )
            assert r_e1.sqlcode == SQLCODE_OK and r_e1.outputs == {"CNT": "3"}

            r_e2 = db.execute_sql(
                "SELECT COUNT(*) INTO :CNT FROM T "
                "WHERE SUBSTR(ID, 1, 1) BETWEEN "
                "CASE WHEN ID <> '0' AND ID <> '1' THEN 'a' ELSE 'b' END AND 'Z'"
            )
            assert r_e2.sqlcode == SQLCODE_OK and r_e2.outputs == {"CNT": "3"}

            r_e3 = db.execute_sql(
                "SELECT COUNT(*) INTO :CNT FROM T "
                "WHERE SUBSTR(ID, 1, 1) BETWEEN \"A AND B\" AND 'Z'"
            )
            assert r_e3.sqlcode == SQLCODE_OK and r_e3.outputs == {"CNT": "3"}

            r_e4 = db.execute_sql(
                "SELECT FLAG INTO :OUT FROM ("
                "  SELECT SUBSTR(ID, 1, 1) NOT BETWEEN :LO AND :HI FLAG "
                "  FROM T WHERE ID = '9001'"
                ")",
                {"LO": "a", "HI": "Z"},
            )
            assert r_e4.sqlcode == SQLCODE_OK and r_e4.outputs == {"OUT": "1"}

            # (f) Negative checks: zero false COLLATE EBCDIC and zero double COLLATE
            t1 = translate_db2_sql("SELECT ID FROM T WHERE A = '1' AND '2' = B").sql
            assert "COLLATE EBCDIC COLLATE EBCDIC" not in t1
            assert t1 == (
                "SELECT ID FROM T WHERE A = '1' COLLATE EBCDIC "
                "AND '2' COLLATE EBCDIC = B"
            )

            t2 = translate_db2_sql(
                "SELECT ID FROM T WHERE A = '1' AND 'a' || B = 'aX'"
            ).sql
            assert "AND 'a' COLLATE EBCDIC" not in t2

            t3 = translate_db2_sql(
                "SELECT ID FROM T WHERE SUBSTR(ID, 1, 1) BETWEEN 'a' AND 'Z' = 1"
            ).sql
            assert "COLLATE EBCDIC COLLATE EBCDIC" not in t3

    def test_iter3_07_cte_explicit_column_list_with_select_star(self) -> None:
        with Db2SqliteEngine() as db:
            db.load_ddl(
                """
                CREATE TABLE NUMS (D5 DECIMAL(5, 0), SINT SMALLINT);
                CREATE TABLE EVENTS (D DATE);
                """
            )
            db.seed_rows("NUMS", [{"D5": 5, "SINT": 5}])
            db.seed_rows("EVENTS", [{"D": "2026-01-15"}])

            # (a) Explicit column list over SELECT *
            r_a = db.execute_sql(
                "WITH c(A, B) AS (SELECT * FROM NUMS) "
                "SELECT A / 2, B / 2 INTO :R1, :R2 FROM c"
            )
            assert r_a.sqlcode == SQLCODE_OK and r_a.outputs == {"R1": "2.5", "R2": "2"}

            # (b) Aliased table in SELECT * (no column duplication)
            r_b = db.execute_sql(
                "WITH c(A, B) AS (SELECT * FROM NUMS n) "
                "SELECT A / 2, B / 2 INTO :R1, :R2 FROM c"
            )
            assert r_b.sqlcode == SQLCODE_OK and r_b.outputs == {"R1": "2.5", "R2": "2"}

            # (c) Date column via SELECT *
            r_c = db.execute_sql(
                "WITH c(MY_DT) AS (SELECT * FROM EVENTS) "
                "SELECT MY_DT + 1 DAY INTO :R FROM c"
            )
            assert r_c.sqlcode == SQLCODE_OK and r_c.outputs == {"R": "2026-01-16"}

            # (d) Mixed literal + *
            r_d = db.execute_sql(
                "WITH c(K, A, B) AS (SELECT 1, * FROM NUMS) "
                "SELECT K / 2, A / 2, B / 2 INTO :RK, :R1, :R2 FROM c"
            )
            assert r_d.sqlcode == SQLCODE_OK and r_d.outputs == {
                "RK": "0",
                "R1": "2.5",
                "R2": "2",
            }

    def test_iter3_08_cte_union_all_type_widening_and_branch_scoping(self) -> None:
        with Db2SqliteEngine() as db:
            db.load_ddl(
                """
                CREATE TABLE NUMS (ID INTEGER PRIMARY KEY, D5 DECIMAL(5, 0), SINT SMALLINT);
                CREATE TABLE EVENTS (ID INTEGER PRIMARY KEY, D DATE);
                CREATE TABLE T_INT (ID INTEGER PRIMARY KEY, D INTEGER);
                """
            )
            db.seed_rows("NUMS", [{"ID": 1, "D5": 5, "SINT": 5}])
            db.seed_rows("EVENTS", [{"ID": 1, "D": "2026-01-15"}])
            db.seed_rows("T_INT", [{"ID": 1, "D": 100}])

            # (a) INT UNION ALL DECIMAL widens to DECIMAL
            r_a = db.execute_sql(
                "WITH u AS ("
                "  SELECT 1 AS K, SINT AS X FROM NUMS "
                "  UNION ALL "
                "  SELECT 2 AS K, D5 AS X FROM NUMS"
                ") SELECT X / 2 INTO :R FROM u WHERE K = 2"
            )
            assert r_a.sqlcode == SQLCODE_OK and r_a.outputs == {"R": "2.5"}

            # (b) NULL UNION ALL DATE widens to DATE
            r_b = db.execute_sql(
                "WITH u AS ("
                "  SELECT 1 AS K, NULL AS DT FROM SYSIBM.SYSDUMMY1 "
                "  UNION ALL "
                "  SELECT 2 AS K, D AS DT FROM EVENTS"
                ") SELECT DT + 1 DAY INTO :R FROM u WHERE K = 2"
            )
            assert r_b.sqlcode == SQLCODE_OK and r_b.outputs == {"R": "2026-01-16"}

            # (c) Cross-branch independent scoping (DATE vs INT bare alias DAY)
            assert (
                db.execute_sql(
                    "DECLARE U1 CURSOR FOR "
                    "SELECT D + 1 DAY FROM EVENTS "
                    "UNION ALL "
                    "SELECT D - 1 DAY FROM T_INT"
                ).sqlcode
                == SQLCODE_OK
            )
            assert db.execute_sql("OPEN U1").sqlcode == SQLCODE_OK
            f1 = db.execute_sql("FETCH U1 INTO :V")
            f2 = db.execute_sql("FETCH U1 INTO :V")
            assert f1.sqlcode == SQLCODE_OK and f1.outputs == {"V": "2026-01-16"}
            assert f2.sqlcode == SQLCODE_OK and f2.outputs == {"V": "99"}
            assert db.execute_sql("CLOSE U1").sqlcode == SQLCODE_OK

    def test_iter3_09_multilevel_correlated_subquery_scope_chain(self) -> None:
        with Db2SqliteEngine() as db:
            db.load_ddl(
                """
                CREATE TABLE S1.T (ID INTEGER PRIMARY KEY, V INTEGER, D INTEGER);
                CREATE TABLE S2.T (ID INTEGER PRIMARY KEY, V DECIMAL(5, 0), D DATE);
                CREATE TABLE NUMS (ID INTEGER PRIMARY KEY, D5 DECIMAL(5, 0));
                """
            )
            db.seed_rows("S1.T", [{"ID": 1, "V": 5, "D": 100}])
            db.seed_rows("S2.T", [{"ID": 1, "V": 5, "D": "2026-01-15"}])
            db.seed_rows("NUMS", [{"ID": 1, "D5": 5}])

            # (a) 2-level correlated decimal reference to middle scope
            r_a = db.execute_sql(
                "SELECT ("
                "  SELECT ("
                "    SELECT m.V / 2 FROM S1.T i WHERE i.ID = m.ID"
                "  ) FROM S2.T m WHERE m.ID = o.ID"
                ") INTO :A FROM S1.T o"
            )
            assert r_a.sqlcode == SQLCODE_OK and r_a.outputs == {"A": "2.5"}

            # (b) 2-level correlated datetime reference to middle scope
            r_b = db.execute_sql(
                "SELECT ("
                "  SELECT ("
                "    SELECT m.D + 1 DAY FROM S1.T i WHERE i.ID = m.ID"
                "  ) FROM S2.T m WHERE m.ID = o.ID"
                ") INTO :D FROM S1.T o"
            )
            assert r_b.sqlcode == SQLCODE_OK and r_b.outputs == {"D": "2026-01-16"}

            # (c) Correlated scalar subquery referencing sibling derived table
            r_c = db.execute_sql(
                "SELECT (SELECT sub.D5 / 2 FROM S1.T) INTO :A "
                "FROM (SELECT D5 FROM NUMS) sub"
            )
            assert r_c.sqlcode == SQLCODE_OK and r_c.outputs == {"A": "2.5"}

    def test_iter3_10_scalar_subquery_containing_with_cte(self) -> None:
        with Db2SqliteEngine() as db:
            db.load_ddl(
                """
                CREATE TABLE NUMS (ID INTEGER PRIMARY KEY, D5 DECIMAL(5, 0));
                CREATE TABLE EVENTS (ID INTEGER PRIMARY KEY, DT DATE);
                """
            )
            db.seed_rows("NUMS", [{"ID": 1, "D5": 5}])
            db.seed_rows("EVENTS", [{"ID": 1, "DT": "2026-01-15"}])

            # (a) Outer division on CTE scalar subquery
            r_a = db.execute_sql(
                "SELECT (WITH c AS (SELECT D5 AS X FROM NUMS) SELECT X FROM c) / 2 "
                "INTO :A FROM SYSIBM.SYSDUMMY1"
            )
            assert r_a.sqlcode == SQLCODE_OK and r_a.outputs == {"A": "2.5"}

            # (b) Inner division inside CTE scalar subquery
            r_b = db.execute_sql(
                "SELECT (WITH c AS (SELECT D5 AS X FROM NUMS) SELECT X / 2 FROM c) "
                "INTO :A FROM SYSIBM.SYSDUMMY1"
            )
            assert r_b.sqlcode == SQLCODE_OK and r_b.outputs == {"A": "2.5"}

            # (c) Outer duration on CTE scalar subquery
            r_c = db.execute_sql(
                "SELECT (WITH c AS (SELECT DT AS MY_DT FROM EVENTS) SELECT MY_DT FROM c) "
                "+ 1 DAY INTO :D FROM SYSIBM.SYSDUMMY1"
            )
            assert r_c.sqlcode == SQLCODE_OK and r_c.outputs == {"D": "2026-01-16"}

            # (d) Inner duration inside CTE scalar subquery
            r_d = db.execute_sql(
                "SELECT (WITH c AS (SELECT DT AS MY_DT FROM EVENTS) "
                "SELECT MY_DT + 1 DAY FROM c) INTO :D FROM SYSIBM.SYSDUMMY1"
            )
            assert r_d.sqlcode == SQLCODE_OK and r_d.outputs == {"D": "2026-01-16"}

    def test_iter3_11_for_update_of_three_part_schema_table_column(self) -> None:
        # (a) 3-part unquoted identifier
        t1 = translate_db2_sql(
            "SELECT ID, BAL FROM BANK.ACCT "
            "FOR UPDATE OF BANK.ACCT.BAL FETCH FIRST 2 ROWS ONLY"
        )
        assert t1.sql == "SELECT ID, BAL FROM BANK.ACCT LIMIT 2"

        # (b) Quoted 3-part identifier with escaped quotes
        t2 = translate_db2_sql(
            'SELECT "A""B" FROM "S""1"."T""1" '
            'FOR UPDATE OF "S""1"."T""1"."A""B" FETCH FIRST 2 ROWS ONLY'
        )
        assert t2.sql == 'SELECT "A""B" FROM "S""1"."T""1" LIMIT 2'

        # (c) Mixed 1/2/3-part comma list
        t3 = translate_db2_sql(
            "SELECT ID, BAL, NAME FROM BANK.ACCT "
            "FOR UPDATE OF ID, ACCT.NAME, BANK.ACCT.BAL FETCH FIRST 5 ROWS ONLY"
        )
        assert t3.sql == "SELECT ID, BAL, NAME FROM BANK.ACCT LIMIT 5"

    def test_iter3_12_with_ur_cte_quoted_col_containing_close_paren(self) -> None:
        with Db2SqliteEngine() as db:
            db.load_ddl("CREATE TABLE ACCT (ID CHAR(4) PRIMARY KEY, NAME CHAR(10));")
            db.seed_rows("ACCT", [{"ID": "a001", "NAME": "ALICE"}])

            r1 = db.execute_sql(
                "WITH UR (\"A)B\") AS (SELECT ID FROM ACCT WHERE ID = 'a001') "
                'SELECT "A)B" INTO :OUT FROM UR'
            )
            assert r1.sqlcode == SQLCODE_OK and r1.outputs == {"OUT": "a001"}

            r2 = db.execute_sql(
                'WITH CS ("X)Y", "Z"")1") AS '
                "(SELECT ID, NAME FROM ACCT WITH UR) "
                'SELECT "X)Y" INTO :OUT FROM CS WITH RR'
            )
            assert r2.sqlcode == SQLCODE_OK and r2.outputs == {"OUT": "a001"}

            # Trailing WITH UR isolation clause is still stripped
            t = translate_db2_sql("SELECT ID FROM ACCT WITH UR")
            assert t.sql == "SELECT ID FROM ACCT"

    def test_iter3_13_cte_bare_alias_named_day_preserves_decimal(self) -> None:
        with Db2SqliteEngine() as db:
            db.load_ddl("CREATE TABLE NUMS (ID INTEGER PRIMARY KEY, D5 DECIMAL(5, 0));")
            db.seed_rows("NUMS", [{"ID": 1, "D5": 6}])

            for alias in ("DAY", "YEAR", "MONTH"):
                r = db.execute_sql(
                    f"WITH c AS (SELECT D5 - 1 {alias} FROM NUMS) "
                    f"SELECT {alias} / 2 INTO :R FROM c"
                )
                assert r.sqlcode == SQLCODE_OK and r.outputs == {"R": "2.5"}

    def test_iter3_14_nested_cte_inside_cte_param_offset(self) -> None:
        with Db2SqliteEngine() as db:
            sql = (
                "WITH outer_c AS ("
                "  WITH inner_c AS (SELECT :P0 AS K FROM SYSIBM.SYSDUMMY1) "
                "  SELECT :P1 AS MY_DT FROM inner_c"
                ") SELECT MY_DT + 1 DAY INTO :R FROM outer_c"
            )
            # P0 = 42, P1 = date -> MY_DT is datetime -> duration arithmetic
            r1 = db.execute_sql(sql, {"P0": 42, "P1": "2026-01-15"})
            assert r1.sqlcode == SQLCODE_OK and r1.outputs == {"R": "2026-01-16"}

            # Reverse: P0 = date, P1 = 42 -> MY_DT is numeric -> bare alias DAY
            r2 = db.execute_sql(sql, {"P0": "2026-01-15", "P1": 42})
            assert r2.sqlcode == SQLCODE_OK and r2.outputs == {"R": "43"}

    def test_iter3_15_add_duration_invalid_calendar_date_minus_182(self) -> None:
        # (a) Direct add_duration raises ValueError and sets duration_error
        for bad_val, unit in (
            ("2026-02-30", "DAY"),
            ("25.00.00", "HOUR"),
            ("2026-02-30-10.00.00.000000", "SECOND"),
        ):
            take_duration_error()
            with pytest.raises(ValueError, match="invalid datetime value"):
                add_duration(bad_val, 1, unit)
            assert take_duration_error() is True

        # Non-datetime text still returns None cleanly
        take_duration_error()
        assert add_duration("not-a-date", 1, "DAY") is None
        assert take_duration_error() is False

        # (b) & (c) Engine execution maps invalid calendar date/time to -182 / 42816
        with Db2SqliteEngine() as db:
            handler = Db2SqliteBrokerHandler(db)
            resp = handler.handle(
                BrokerRequest(
                    seq=1,
                    category="SQL",
                    key="BADDATE1",
                    fields={"SQL": "SET :R = '2026-02-30' + 1 DAY"},
                )
            )
            assert resp.fields["SQLCODE"] == str(SQLCODE_DATETIME_ARITHMETIC)
            assert resp.fields["SQLSTATE"] == "42816"

            r_where = db.execute_sql(
                "SELECT 1 INTO :X FROM SYSIBM.SYSDUMMY1 "
                "WHERE '2026-02-30' + 1 DAY > '2026-01-01'"
            )
            assert r_where.sqlcode == SQLCODE_DATETIME_ARITHMETIC

    def test_iter3_16_subquery_with_host_vars_before_duration_and_unnamed_subq(
        self,
    ) -> None:
        with Db2SqliteEngine() as db:
            db.load_ddl(
                """
                CREATE TABLE T (ID INTEGER PRIMARY KEY, N INTEGER);
                CREATE TABLE NUMS (ID INTEGER PRIMARY KEY, D5 DECIMAL(5, 0));
                CREATE TABLE EVENTS (ID INTEGER PRIMARY KEY, D DATE);
                """
            )
            db.seed_rows("T", [{"ID": 1, "N": 3}])
            db.seed_rows("NUMS", [{"ID": 1, "D5": 6}])
            db.seed_rows("EVENTS", [{"ID": 1, "D": "2026-01-15"}])

            # (a) Top-level ? offset past preceding subquery containing ?
            q_a = (
                "SELECT (SELECT ID FROM T WHERE ID = :P0), :HD + 1 DAY "
                "INTO :A :IA, :B FROM SYSIBM.SYSDUMMY1"
            )
            r_a1 = db.execute_sql(q_a, {"P0": 1, "HD": "2026-01-15"})
            assert r_a1.sqlcode == SQLCODE_OK and r_a1.outputs == {
                "A": "1",
                "B": "2026-01-16",
            }
            r_a2 = db.execute_sql(q_a, {"P0": "2026-01-15", "HD": 10})
            assert r_a2.sqlcode == SQLCODE_OK
            assert r_a2.indicators == {"IA": -1}
            assert r_a2.outputs == {"B": "11"}

            # (b) Inside COALESCE with preceding subquery containing ?
            q_b = (
                "SELECT COALESCE((SELECT NULL FROM T WHERE ID = :P0), :HD) + 1 DAY "
                "INTO :R FROM SYSIBM.SYSDUMMY1"
            )
            r_b = db.execute_sql(q_b, {"P0": 1, "HD": "2026-01-15"})
            assert r_b.sqlcode == SQLCODE_OK and r_b.outputs == {"R": "2026-01-16"}
            r_b2 = db.execute_sql(q_b, {"P0": "2026-01-15", "HD": 10})
            assert r_b2.sqlcode == SQLCODE_OK and r_b2.outputs == {"R": "11"}

            # (c) Inside CASE with preceding subquery containing ?
            q_c = (
                "SELECT CASE WHEN (SELECT ID FROM T WHERE ID = :P0) = 1 "
                "THEN :HD ELSE 20 END + 1 DAY "
                "INTO :R FROM SYSIBM.SYSDUMMY1"
            )
            r_c = db.execute_sql(q_c, {"P0": 1, "HD": "2026-01-15"})
            assert r_c.sqlcode == SQLCODE_OK and r_c.outputs == {"R": "2026-01-16"}
            r_c2 = db.execute_sql(q_c, {"P0": "2026-01-15", "HD": 10})
            assert r_c2.sqlcode == SQLCODE_OK and r_c2.outputs == {"R": "21"}

            # (e) Unnamed scalar subquery expression (D5 + 1)
            r_e = db.execute_sql(
                "SELECT (SELECT D5 + 1 FROM NUMS) / 2 INTO :A FROM SYSIBM.SYSDUMMY1"
            )
            assert r_e.sqlcode == SQLCODE_OK and r_e.outputs == {"A": "3.5"}

            # (f) Subquery as duration count
            r_f = db.execute_sql(
                "SELECT D + (SELECT N FROM T WHERE ID = :P0) DAYS INTO :R FROM EVENTS",
                {"P0": 1},
            )
            assert r_f.sqlcode == SQLCODE_OK and r_f.outputs == {"R": "2026-01-18"}

        # (d) Zero-DDL engine: scalar subqueries with literal date / CAST decimal
        with Db2SqliteEngine() as empty_db:
            r_d1 = empty_db.execute_sql(
                "SELECT (SELECT '2026-01-15' FROM SYSIBM.SYSDUMMY1) + 1 DAY "
                "INTO :R FROM SYSIBM.SYSDUMMY1"
            )
            assert r_d1.sqlcode == SQLCODE_OK and r_d1.outputs == {"R": "2026-01-16"}

            r_d2 = empty_db.execute_sql(
                "SELECT (SELECT CAST(5 AS DECIMAL) FROM SYSIBM.SYSDUMMY1) / 2 "
                "INTO :A FROM SYSIBM.SYSDUMMY1"
            )
            assert r_d2.sqlcode == SQLCODE_OK and r_d2.outputs == {"A": "2.5"}


class TestIter4AdversarialRegressions:
    """Regression suite for all 13 Iter 3 Challenger defects."""

    def test_iter4_01_cast_as_date_time_timestamp(self) -> None:
        with Db2SqliteEngine() as db:
            # Direct CAST expressions and duration arithmetic
            r1 = db.execute_sql(
                "SELECT CAST('2026-01-15' AS DATE) INTO :R FROM SYSIBM.SYSDUMMY1"
            )
            assert r1.sqlcode == SQLCODE_OK and r1.outputs == {"R": "2026-01-15"}

            r2 = db.execute_sql(
                "SELECT CAST('2026-01-15' AS DATE) + 1 DAY "
                "INTO :R FROM SYSIBM.SYSDUMMY1"
            )
            assert r2.sqlcode == SQLCODE_OK and r2.outputs == {"R": "2026-01-16"}

            r3 = db.execute_sql(
                "SELECT CAST('10.30.00' AS TIME) + 1 HOUR INTO :R FROM SYSIBM.SYSDUMMY1"
            )
            assert r3.sqlcode == SQLCODE_OK and r3.outputs == {"R": "11.30.00"}

            r4 = db.execute_sql(
                "SELECT CAST('2026-01-15-10.30.00.000000' AS TIMESTAMP) + 1 DAY "
                "INTO :R FROM SYSIBM.SYSDUMMY1"
            )
            assert r4.sqlcode == SQLCODE_OK and r4.outputs == {
                "R": "2026-01-16-10.30.00.000000"
            }

            # Zero-DDL scalar subquery with CAST AS DATE
            r5 = db.execute_sql(
                "SELECT (SELECT CAST('2026-01-15' AS DATE)) + 1 DAY "
                "INTO :D FROM SYSIBM.SYSDUMMY1"
            )
            assert r5.sqlcode == SQLCODE_OK and r5.outputs == {"D": "2026-01-16"}

            # Nested CAST expressions
            r6 = db.execute_sql(
                "SELECT CAST(CAST('2026-01-15' AS DATE) AS TIMESTAMP) + 1 HOUR "
                "INTO :R FROM SYSIBM.SYSDUMMY1"
            )
            assert r6.sqlcode == SQLCODE_OK and r6.outputs == {
                "R": "2026-01-15-01.00.00.000000"
            }

            r7 = db.execute_sql(
                "SELECT CAST(CAST('2026-01-15' AS DATE) + 1 DAY AS DATE) "
                "INTO :R FROM SYSIBM.SYSDUMMY1"
            )
            assert r7.sqlcode == SQLCODE_OK and r7.outputs == {"R": "2026-01-16"}

            # Quoted column containing ')' inside CAST
            db.load_ddl('CREATE TABLE QT (ID INTEGER PRIMARY KEY, "A)B" CHAR(10));')
            db.seed_rows("QT", [{"ID": 1, "A)B": "2026-01-15"}])
            r8 = db.execute_sql(
                'SELECT CAST("A)B" AS DATE) + 1 DAY INTO :R FROM QT WHERE ID = 1'
            )
            assert r8.sqlcode == SQLCODE_OK and r8.outputs == {"R": "2026-01-16"}

    def test_iter4_02_between_ebcdic_expression_bounds_and_precedence(self) -> None:
        with Db2SqliteEngine() as db:
            db.load_ddl(
                """
                CREATE TABLE BANK.ACCT (
                    ID CHAR(6) PRIMARY KEY,
                    NAME VARCHAR(10),
                    NINT INTEGER,
                    D5 DECIMAL(5, 0)
                );
                """
            )
            db.seed_rows(
                "BANK.ACCT",
                [
                    {"ID": "a001", "NAME": "orig", "NINT": 1, "D5": 10},
                    {"ID": "A001", "NAME": "orig", "NINT": 5, "D5": 10},
                    {"ID": "Z001", "NAME": "orig", "NINT": 7, "D5": 10},
                    {"ID": "0001", "NAME": "orig", "NINT": 9, "D5": 10},
                    {"ID": "9001", "NAME": "orig", "NINT": 12, "D5": 10},
                ],
            )

            # CASE ... WHEN A AND B ... END as lower bound
            r_lo = db.execute_sql(
                "SELECT COUNT(*) INTO :C FROM BANK.ACCT "
                "WHERE SUBSTR(ID, 1, 1) BETWEEN "
                "CASE WHEN NINT > 0 AND D5 > 0 THEN 'a' ELSE '0' END AND 'Z'"
            )
            assert r_lo.sqlcode == SQLCODE_OK and r_lo.outputs == {"C": "3"}

            # CASE ... END as upper bound
            r_hi = db.execute_sql(
                "SELECT COUNT(*) INTO :C FROM BANK.ACCT "
                "WHERE SUBSTR(ID, 1, 1) BETWEEN 'a' AND "
                "CASE WHEN NINT > 0 AND D5 > 0 THEN 'Z' ELSE '9' END"
            )
            assert r_hi.sqlcode == SQLCODE_OK and r_hi.outputs == {"C": "3"}

            # Parenthesized bounds ('a') and ('Z')
            for sql in (
                "SELECT COUNT(*) INTO :C FROM BANK.ACCT "
                "WHERE SUBSTR(ID, 1, 1) BETWEEN 'a' AND ('Z')",
                "SELECT COUNT(*) INTO :C FROM BANK.ACCT "
                "WHERE SUBSTR(ID, 1, 1) BETWEEN ('a') AND ('Z')",
                "SELECT COUNT(*) INTO :C FROM BANK.ACCT "
                "WHERE SUBSTR(ID, 1, 1) BETWEEN "
                "(SELECT 'a' FROM SYSIBM.SYSDUMMY1) AND "
                "(SELECT 'Z' FROM SYSIBM.SYSDUMMY1)",
                "SELECT COUNT(*) INTO :C FROM BANK.ACCT "
                "WHERE SUBSTR(ID, 1, 1) || '' BETWEEN 'a' AND 'Z'",
                "SELECT COUNT(*) INTO :C FROM BANK.ACCT "
                "WHERE '' || SUBSTR(ID, 1, 1) BETWEEN "
                "CASE WHEN NINT > 0 THEN 'a' ELSE '0' END AND 'Z'",
                "SELECT COUNT(*) INTO :C FROM BANK.ACCT "
                "WHERE SUBSTR(ID, 1, 1) || '' BETWEEN "
                "CASE WHEN NINT > 0 THEN 'a' ELSE '0' END AND "
                "CASE WHEN NINT > 0 THEN 'Z' ELSE '9' END",
            ):
                res = db.execute_sql(sql)
                assert res.sqlcode == SQLCODE_OK and res.outputs == {"C": "3"}, sql

            # NOT BETWEEN with parenthesized bounds
            r_not = db.execute_sql(
                "SELECT COUNT(*) INTO :C FROM BANK.ACCT "
                "WHERE SUBSTR(ID, 1, 1) NOT BETWEEN ('a') AND ('Z')"
            )
            assert r_not.sqlcode == SQLCODE_OK and r_not.outputs == {"C": "2"}

            # Numeric BETWEEN (literals and host-var arithmetic) unaffected
            r_num1 = db.execute_sql(
                "SELECT COUNT(*) INTO :C FROM BANK.ACCT WHERE NINT BETWEEN 5 AND 9"
            )
            assert r_num1.sqlcode == SQLCODE_OK and r_num1.outputs == {"C": "3"}

            r_num2 = db.execute_sql(
                "SELECT COUNT(*) INTO :C FROM BANK.ACCT "
                "WHERE NINT BETWEEN :LO AND :HI + 1",
                {"LO": 5, "HI": 8},
            )
            assert r_num2.sqlcode == SQLCODE_OK and r_num2.outputs == {"C": "3"}

            # Bare alias, IS TRUE, and UPDATE SET CASE with BETWEEN
            r_alias = db.execute_sql(
                "SELECT FLAG INTO :OUT FROM ("
                "  SELECT SUBSTR(ID, 1, 1) BETWEEN ('a') AND ('Z') FLAG "
                "  FROM BANK.ACCT WHERE ID = 'A001'"
                ")"
            )
            assert r_alias.sqlcode == SQLCODE_OK and r_alias.outputs == {"OUT": "1"}

            r_is = db.execute_sql(
                "SELECT COUNT(*) INTO :C FROM BANK.ACCT "
                "WHERE SUBSTR(ID, 1, 1) BETWEEN ('a') AND ('Z') IS TRUE"
            )
            assert r_is.sqlcode == SQLCODE_OK and r_is.outputs == {"C": "3"}

            r_upd = db.execute_sql(
                "UPDATE BANK.ACCT SET NAME = "
                "CASE WHEN SUBSTR(ID, 1, 1) BETWEEN "
                "CASE WHEN NINT > 0 AND D5 > 0 THEN 'a' ELSE '0' END AND 'Z' "
                "THEN 'LET' ELSE 'DIG' END"
            )
            assert r_upd.sqlcode == SQLCODE_OK
            r_chk = db.execute_sql(
                "SELECT NAME INTO :N FROM BANK.ACCT WHERE ID = 'A001'"
            )
            assert r_chk.sqlcode == SQLCODE_OK and r_chk.outputs == {"N": "LET"}

            # Row-value BETWEEN must not inject COLLATE EBCDIC (no row value misused)
            r_rv = db.execute_sql(
                "SELECT COUNT(*) INTO :C FROM BANK.ACCT "
                "WHERE (ID, ID) BETWEEN ('a001  ', 'a001  ') AND ('Z001  ', 'Z001  ')"
            )
            assert r_rv.sqlcode == SQLCODE_OK

            # Zero double COLLATE EBCDIC
            tr = translate_db2_sql(
                "SELECT ID FROM BANK.ACCT WHERE SUBSTR(ID, 1, 1) "
                "BETWEEN ('a') AND ('Z') AND 'A' NOT BETWEEN 'a' AND '9'"
            ).sql
            assert "COLLATE EBCDIC COLLATE EBCDIC" not in tr

    def test_iter4_03_operand_start_quoted_identifiers(self) -> None:
        with Db2SqliteEngine() as db:
            db.load_ddl(
                """
                CREATE TABLE QTAB (
                    ID INTEGER PRIMARY KEY,
                    "MY DATE" DATE,
                    "A)B" DATE,
                    "MY-DT" DATE
                );
                """
            )
            db.seed_rows(
                "QTAB",
                [
                    {
                        "ID": 1,
                        "MY DATE": "2026-01-15",
                        "A)B": "2026-02-10",
                        "MY-DT": "2026-03-01",
                    }
                ],
            )

            # Quoted identifiers with space, ')', '-', qualified, and inside COALESCE
            for sql, expected in (
                ('SELECT "MY DATE" + 1 DAY INTO :R FROM QTAB', "2026-01-16"),
                (
                    "SELECT ID INTO :R FROM QTAB WHERE \"MY DATE\" + 1 DAY = '2026-01-16'",
                    "1",
                ),
                (
                    'SELECT COALESCE(NULL, "A)B") + 1 DAY INTO :R FROM QTAB',
                    "2026-02-11",
                ),
                (
                    "SELECT ID INTO :R FROM QTAB "
                    "WHERE COALESCE(NULL, \"A)B\") + 1 DAY = '2026-02-11'",
                    "1",
                ),
                ('SELECT "MY-DT" + 1 DAY INTO :R FROM QTAB', "2026-03-02"),
                (
                    "SELECT ID INTO :R FROM QTAB WHERE \"MY-DT\" + 1 DAY = '2026-03-02'",
                    "1",
                ),
                ('SELECT c."MY DATE" + 1 DAY INTO :R FROM QTAB c', "2026-01-16"),
                (
                    'SELECT "S 1"."MY DATE" + 1 DAY INTO :R FROM QTAB "S 1"',
                    "2026-01-16",
                ),
                (
                    'SELECT COALESCE(NULL, "MY DATE") + 1 DAY INTO :R FROM QTAB',
                    "2026-01-16",
                ),
                (
                    "SELECT COALESCE('a)b', \"MY DATE\") INTO :R FROM QTAB",
                    "a)b",
                ),
                (
                    'WITH RS ("A""B)C", "D)E") AS '
                    '(SELECT ID, "A)B" FROM QTAB WHERE ID = 1) '
                    'SELECT "D)E" + 1 DAY INTO :R FROM RS WITH CS KEEP UPDATE LOCKS',
                    "2026-02-11",
                ),
            ):
                res = db.execute_sql(sql)
                assert res.sqlcode == SQLCODE_OK and res.outputs == {"R": expected}, (
                    sql,
                    res,
                )

    def test_iter4_04_values_cte_standalone_and_recursive(self) -> None:
        with Db2SqliteEngine() as db:
            # Standalone VALUES CTE
            r1 = db.execute_sql(
                "WITH c(X, DT) AS (VALUES (CAST(5 AS DECIMAL(5, 0)), DATE('2026-01-15'))) "
                "SELECT X / 2, DT + 1 DAY INTO :A, :D FROM c"
            )
            assert r1.sqlcode == SQLCODE_OK and r1.outputs == {
                "A": "2.5",
                "D": "2026-01-16",
            }

            # Multi-row VALUES CTE widens decimal/datetime flags across rows
            r2 = db.execute_sql(
                "WITH c(ID, X, DT) AS ("
                "  VALUES (1, 2, NULL), (2, CAST(5 AS DECIMAL(5, 0)), DATE('2026-01-15'))"
                ") SELECT X / 2, DT + 1 DAY INTO :A, :D FROM c WHERE ID = 2"
            )
            assert r2.sqlcode == SQLCODE_OK and r2.outputs == {
                "A": "2.5",
                "D": "2026-01-16",
            }

            # Recursive CTE with VALUES anchor
            r3 = db.execute_sql(
                "WITH RECURSIVE r(N, DT) AS ("
                "  VALUES (1, DATE('2026-01-15')) "
                "  UNION ALL "
                "  SELECT N + 1, DT + 1 DAY FROM r WHERE N < 3"
                ") SELECT DT INTO :D FROM r WHERE N = 3"
            )
            assert r3.sqlcode == SQLCODE_OK and r3.outputs == {"D": "2026-01-17"}

            # Recursive CTE with host-variable VALUES anchor
            r4 = db.execute_sql(
                "WITH RECURSIVE r(N, DT) AS ("
                "  VALUES (1, :START_DT) "
                "  UNION ALL "
                "  SELECT N + 1, DT + 1 DAY FROM r WHERE N < 3"
                ") SELECT DT INTO :D FROM r WHERE N = 3",
                {"START_DT": "2026-04-10"},
            )
            assert r4.sqlcode == SQLCODE_OK and r4.outputs == {"D": "2026-04-12"}

    def test_iter4_05_inner_aliased_table_does_not_shadow_outer_alias(self) -> None:
        with Db2SqliteEngine() as db:
            db.load_ddl(
                """
                CREATE TABLE T_INT (ID INTEGER PRIMARY KEY, V INTEGER, D INTEGER);
                CREATE TABLE T_DEC (ID INTEGER PRIMARY KEY, V DECIMAL(5, 0), D DATE);
                CREATE TABLE S1.T (ID INTEGER PRIMARY KEY, V INTEGER, D INTEGER);
                CREATE TABLE S2.T (ID INTEGER PRIMARY KEY, V DECIMAL(5, 0), D DATE);
                """
            )
            db.seed_rows("T_INT", [{"ID": 1, "V": 5, "D": 100}])
            db.seed_rows("T_DEC", [{"ID": 1, "V": 5, "D": "2026-01-15"}])
            db.seed_rows("S1.T", [{"ID": 1, "V": 5, "D": 100}])
            db.seed_rows("S2.T", [{"ID": 1, "V": 5, "D": "2026-01-15"}])

            r1 = db.execute_sql(
                "SELECT (SELECT T_INT.V / 2 FROM T_INT x WHERE x.ID = T_INT.ID), "
                "       (SELECT T_INT.D + 1 DAY FROM T_INT x WHERE x.ID = T_INT.ID) "
                "INTO :A, :DT FROM T_DEC T_INT"
            )
            assert r1.sqlcode == SQLCODE_OK and r1.outputs == {
                "A": "2.5",
                "DT": "2026-01-16",
            }

            r2 = db.execute_sql(
                "SELECT (SELECT T.V / 2 FROM S1.T x WHERE x.ID = T.ID), "
                "       (SELECT T.D + 1 DAY FROM S1.T x WHERE x.ID = T.ID) "
                "INTO :A, :DT FROM S2.T T"
            )
            assert r2.sqlcode == SQLCODE_OK and r2.outputs == {
                "A": "2.5",
                "DT": "2026-01-16",
            }

    def test_iter4_06_select_star_self_join_and_unnamed_projections(self) -> None:
        with Db2SqliteEngine() as db:
            db.load_ddl(
                """
                CREATE TABLE NUMS (
                    ID INTEGER PRIMARY KEY,
                    D5 DECIMAL(5, 0),
                    SINT SMALLINT,
                    IVAL INTEGER
                );
                CREATE TABLE EVENTS (ID INTEGER PRIMARY KEY, D DATE);
                """
            )
            db.seed_rows("NUMS", [{"ID": 1, "D5": 5, "SINT": 5, "IVAL": 5}])
            db.seed_rows("EVENTS", [{"ID": 1, "D": "2026-01-15"}])

            # Self-join SELECT * with explicit CTE column list
            r1 = db.execute_sql(
                "WITH c(ID1, A1, B1, C1, ID2, A2, B2, C2) AS ("
                "  SELECT * FROM NUMS n1 JOIN NUMS n2 ON n1.ID = n2.ID"
                ") SELECT A1 / 2, B1 / 2, A2 / 2, B2 / 2 INTO :R1, :R2, :R3, :R4 FROM c"
            )
            assert r1.sqlcode == SQLCODE_OK and r1.outputs == {
                "R1": "2.5",
                "R2": "2",
                "R3": "2.5",
                "R4": "2",
            }

            # Unnamed projections in CTE propagated through SELECT *
            r2 = db.execute_sql(
                "WITH c1 AS (SELECT D5 + 0, D + 1 DAY FROM NUMS, EVENTS), "
                "     c2(A, B) AS (SELECT * FROM c1) "
                "SELECT A / 2, B + 1 DAY INTO :R1, :R2 FROM c2"
            )
            assert r2.sqlcode == SQLCODE_OK and r2.outputs == {
                "R1": "2.5",
                "R2": "2026-01-17",
            }

            # Unnamed projections in derived table propagated through SELECT *
            r3 = db.execute_sql(
                "WITH c(A, B) AS ("
                "  SELECT * FROM (SELECT D5 + 0, D + 1 DAY FROM NUMS, EVENTS) sub"
                ") SELECT A / 2, B + 1 DAY INTO :R1, :R2 FROM c"
            )
            assert r3.sqlcode == SQLCODE_OK and r3.outputs == {
                "R1": "2.5",
                "R2": "2026-01-17",
            }

            # Unnamed VALUES CTE propagated through SELECT *
            r4 = db.execute_sql(
                "WITH c1 AS (VALUES (CAST(5 AS DECIMAL(5, 0)), DATE('2026-01-15'))), "
                "     c2(A, B) AS (SELECT * FROM c1) "
                "SELECT A / 2, B + 1 DAY INTO :R1, :R2 FROM c2"
            )
            assert r4.sqlcode == SQLCODE_OK and r4.outputs == {
                "R1": "2.5",
                "R2": "2026-01-16",
            }

    def test_iter4_07_double_quoted_question_mark_param_offsets(self) -> None:
        with Db2SqliteEngine() as db:
            db.load_ddl('CREATE TABLE QTAB (ID INTEGER PRIMARY KEY, "A?" INTEGER);')
            db.seed_rows("QTAB", [{"ID": 1, "A?": 7}])

            r1 = db.execute_sql(
                'SELECT 1 AS "A?", :HD + 1 DAY INTO :R1, :R2 FROM SYSIBM.SYSDUMMY1',
                {"HD": "2026-01-15"},
            )
            assert r1.sqlcode == SQLCODE_OK and r1.outputs == {
                "R1": "1",
                "R2": "2026-01-16",
            }

            r2 = db.execute_sql(
                'SELECT (SELECT 1 AS "A?" FROM SYSIBM.SYSDUMMY1), :HD + 1 DAY '
                "INTO :R1, :R2 FROM SYSIBM.SYSDUMMY1",
                {"HD": "2026-01-15"},
            )
            assert r2.sqlcode == SQLCODE_OK and r2.outputs == {
                "R1": "1",
                "R2": "2026-01-16",
            }

            r3 = db.execute_sql(
                'SELECT "A?", :HD + 1 DAY INTO :R1, :R2 FROM QTAB',
                {"HD": "2026-01-15"},
            )
            assert r3.sqlcode == SQLCODE_OK and r3.outputs == {
                "R1": "7",
                "R2": "2026-01-16",
            }

            # CTE with quoted '?' before main query host-var duration
            r4 = db.execute_sql(
                'WITH c AS (SELECT "A?" FROM QTAB) '
                'SELECT "A?", :HD + 1 DAY INTO :R1, :R2 FROM c',
                {"HD": "2026-01-15"},
            )
            assert r4.sqlcode == SQLCODE_OK and r4.outputs == {
                "R1": "7",
                "R2": "2026-01-16",
            }

            # UNION ALL branch with quoted '?' before second branch host-var duration
            r5 = db.execute_sql(
                'SELECT ID, "A?" AS VAL FROM QTAB WHERE ID = 99 '
                "UNION ALL "
                "SELECT ID, :HD + 1 DAY AS VAL FROM QTAB WHERE ID = 1",
                {"HD": "2026-01-15"},
            )
            assert r5.sqlcode == SQLCODE_OK
            r5_into = db.execute_sql(
                "SELECT VAL INTO :R FROM ("
                '  SELECT ID, "A?" AS VAL FROM QTAB WHERE ID = 99 '
                "  UNION ALL "
                "  SELECT ID, :HD + 1 DAY AS VAL FROM QTAB WHERE ID = 1"
                ")",
                {"HD": "2026-01-15"},
            )
            assert r5_into.sqlcode == SQLCODE_OK and r5_into.outputs == {
                "R": "2026-01-16"
            }

    def test_iter4_08_double_parenthesized_derived_table_alias(self) -> None:
        with Db2SqliteEngine() as db:
            db.load_ddl(
                "CREATE TABLE T1 (ID INTEGER PRIMARY KEY, D1 DECIMAL(5, 0), DT1 DATE);"
            )
            db.seed_rows("T1", [{"ID": 1, "D1": 5, "DT1": "2026-01-10"}])

            r1 = db.execute_sql(
                "SELECT sub.D1 / 2, sub.DT1 + 1 DAY INTO :A1, :D1 "
                "FROM ((SELECT D1, DT1 FROM T1)) sub"
            )
            assert r1.sqlcode == SQLCODE_OK and r1.outputs == {
                "A1": "2.5",
                "D1": "2026-01-11",
            }

            r2 = db.execute_sql(
                'SELECT "MY SUB".D1 / 2, "MY SUB".DT1 + 1 DAY INTO :A1, :D1 '
                'FROM (((SELECT D1, DT1 FROM T1))) AS "MY SUB"'
            )
            assert r2.sqlcode == SQLCODE_OK and r2.outputs == {
                "A1": "2.5",
                "D1": "2026-01-11",
            }

    def test_iter4_09_nested_paren_and_column_duration_counts(self) -> None:
        with Db2SqliteEngine() as db:
            db.load_ddl(
                """
                CREATE TABLE T2 (
                    ID INTEGER PRIMARY KEY,
                    DT2 DATE,
                    A INTEGER,
                    B INTEGER,
                    N INTEGER,
                    "MY N" INTEGER
                );
                """
            )
            db.seed_rows(
                "T2",
                [{"ID": 1, "DT2": "2026-01-12", "A": 10, "B": 4, "N": 3, "MY N": 5}],
            )

            for sql, expected in (
                ("SELECT DT2 + (1 + (2 * 3)) DAYS INTO :R FROM T2", "2026-01-19"),
                ("SELECT DT2 - (1 + (2 * 3)) DAYS INTO :R FROM T2", "2026-01-05"),
                ("SELECT DT2 + N DAYS INTO :R FROM T2", "2026-01-15"),
                ("SELECT DT2 - N DAYS INTO :R FROM T2", "2026-01-09"),
                ("SELECT DT2 + T2.N DAYS INTO :R FROM T2", "2026-01-15"),
                ('SELECT DT2 + "MY N" DAYS INTO :R FROM T2', "2026-01-17"),
                (
                    "SELECT ID INTO :R FROM T2 WHERE DT2 + N DAYS = '2026-01-15'",
                    "1",
                ),
                # Chained durations and duration + bare alias DAY
                (
                    "SELECT DT2 + 1 YEAR + 2 MONTHS + 3 DAYS INTO :R FROM T2",
                    "2027-03-15",
                ),
                ("SELECT DT2 + 1 DAY DAY INTO :R FROM T2", "2026-01-13"),
                ("SELECT DT2 + N DAYS DAY INTO :R FROM T2", "2026-01-15"),
                # Numeric bare aliases MUST NOT be treated as durations
                ("SELECT A + B DAY INTO :R FROM T2", "14"),
                ("SELECT 1 DAY INTO :R FROM T2", "1"),
                ("SELECT A + (1 + (2 * 3)) DAY INTO :R FROM T2", "17"),
            ):
                res = db.execute_sql(sql)
                assert res.sqlcode == SQLCODE_OK and res.outputs == {"R": expected}, (
                    sql,
                    res,
                )

    def test_iter4_10_row_value_in_with_quoted_paren_and_comma(self) -> None:
        with Db2SqliteEngine() as db:
            db.load_ddl(
                """
                CREATE TABLE RVT (
                    "A)B" VARCHAR(10),
                    "C" VARCHAR(10),
                    "A,B" VARCHAR(10)
                );
                """
            )
            db.seed_rows("RVT", [{"A)B": "x", "C": "y", "A,B": "A"}])

            r1 = db.execute_sql(
                "SELECT COUNT(*) INTO :C FROM RVT WHERE (\"A)B\", \"C\") IN (('x', 'y'))"
            )
            assert r1.sqlcode == SQLCODE_OK and r1.outputs == {"C": "1"}

            # Single quoted column containing comma inside parens is NOT a row-value
            r2 = db.execute_sql(
                "SELECT COUNT(*) INTO :C FROM RVT WHERE (\"A,B\") IN ('a', 'A')"
            )
            assert r2.sqlcode == SQLCODE_OK and r2.outputs == {"C": "1"}

    def test_iter4_11_order_by_quoted_identifiers(self) -> None:
        with Db2SqliteEngine() as db:
            db.load_ddl("CREATE TABLE BANK.ACCT (ID CHAR(6) PRIMARY KEY);")
            db.seed_rows(
                "BANK.ACCT",
                [{"ID": "a001"}, {"ID": "A001"}, {"ID": "Z001"}, {"ID": "9001"}],
            )

            for col in ('"A,B"', '"A)B"', '"LIMIT"', '"COLLATE"'):
                r = db.execute_sql(
                    f"WITH c ({col}) AS (SELECT ID FROM BANK.ACCT) "
                    f"SELECT {col} INTO :OUT FROM c "
                    f"ORDER BY {col} DESC FETCH FIRST 1 ROW ONLY"
                )
                assert r.sqlcode == SQLCODE_OK and r.outputs == {"OUT": "9001  "}, (
                    col,
                    r,
                )

            # Quoted column named "ORDER BY" in SELECT list does not confuse ORDER BY
            r_ob = db.execute_sql(
                'WITH c ("ORDER BY", "A,B") AS (SELECT ID, ID FROM BANK.ACCT) '
                'SELECT "ORDER BY" INTO :OUT FROM c '
                'ORDER BY "A,B" DESC FETCH FIRST 1 ROW ONLY'
            )
            assert r_ob.sqlcode == SQLCODE_OK and r_ob.outputs == {"OUT": "9001  "}

    def test_iter4_12_quoted_identifiers_protected_from_clause_and_register_rewrites(
        self,
    ) -> None:
        with Db2SqliteEngine() as db:
            db.load_ddl(
                """
                CREATE TABLE QCLAUSE (
                    ID INTEGER PRIMARY KEY,
                    "WITH UR" VARCHAR(10),
                    "FOR READ ONLY" VARCHAR(10),
                    "CURRENT DATE" VARCHAR(10),
                    "FOR UPDATE" VARCHAR(10)
                );
                """
            )
            db.seed_rows(
                "QCLAUSE",
                [
                    {
                        "ID": 1,
                        "WITH UR": "ok1",
                        "FOR READ ONLY": "ok2",
                        "CURRENT DATE": "ok3",
                        "FOR UPDATE": "ok4",
                    }
                ],
            )

            r1 = db.execute_sql(
                'SELECT "WITH UR", "FOR READ ONLY" INTO :A, :B FROM QCLAUSE WITH UR'
            )
            assert r1.sqlcode == SQLCODE_OK and r1.outputs == {"A": "ok1", "B": "ok2"}

            r2 = db.execute_sql(
                'SELECT "CURRENT DATE", "FOR UPDATE" INTO :A, :B FROM QCLAUSE'
            )
            assert r2.sqlcode == SQLCODE_OK and r2.outputs == {"A": "ok3", "B": "ok4"}

            # FOR UPDATE OF quoted multi-part identifier still stripped cleanly
            tr_fu = translate_db2_sql(
                'SELECT ID FROM QCLAUSE FOR UPDATE OF "S""1"."T""1"."A""B" '
                "FETCH FIRST 1 ROW ONLY"
            ).sql
            assert "FOR UPDATE" not in tr_fu and "LIMIT 1" in tr_fu

            # CTE named UR with quoted ')' column list still preserved
            r_ur = db.execute_sql(
                'WITH UR ("A)B") AS (SELECT ID FROM QCLAUSE) '
                'SELECT "A)B" INTO :R FROM UR WITH UR'
            )
            assert r_ur.sqlcode == SQLCODE_OK and r_ur.outputs == {"R": "1"}

    def test_iter4_13_select_paren_into_declare_trailing_clauses_and_dollar_idents(
        self,
    ) -> None:
        with Db2SqliteEngine() as db:
            db.load_ddl(
                """
                CREATE TABLE BANK.ACCT (ID CHAR(6) PRIMARY KEY);
                CREATE TABLE T$JOIN (ID INTEGER PRIMARY KEY, D5 DECIMAL(5, 0));
                """
            )
            db.seed_rows("BANK.ACCT", [{"ID": "a001"}, {"ID": "9001"}])
            db.seed_rows("T$JOIN", [{"ID": 1, "D5": 5}])

            # (6a) WITH ... SELECT(ID) INTO and standalone SELECT(ID) INTO
            r_cte = db.execute_sql(
                "WITH c AS (SELECT ID FROM BANK.ACCT WHERE ID = 'a001') "
                "SELECT(ID) INTO :OUT FROM c"
            )
            assert r_cte.sqlcode == SQLCODE_OK and r_cte.outputs == {"OUT": "a001  "}

            r_solo = db.execute_sql(
                "SELECT(ID) INTO :OUT FROM BANK.ACCT WHERE ID = 'a001'"
            )
            assert r_solo.sqlcode == SQLCODE_OK and r_solo.outputs == {"OUT": "a001  "}

            # (6b) DECLARE CURSOR FOR (SELECT ...) / (WITH ...) with trailing clauses
            for idx, decl_sql in enumerate(
                (
                    "DECLARE C1 CURSOR FOR (SELECT ID FROM BANK.ACCT ORDER BY ID) "
                    "FOR READ ONLY",
                    "DECLARE C2 CURSOR FOR (SELECT ID FROM BANK.ACCT ORDER BY ID) "
                    "WITH UR",
                    "DECLARE C3 CURSOR FOR (SELECT ID FROM BANK.ACCT ORDER BY ID) "
                    "FOR UPDATE OF BANK.ACCT.ID",
                    "DECLARE C4 CURSOR FOR "
                    "(WITH c AS (SELECT ID FROM BANK.ACCT) SELECT ID FROM c ORDER BY ID) "
                    "FOR READ ONLY",
                ),
                start=1,
            ):
                cname = f"C{idx}"
                assert validate_db2_sql(decl_sql) is None, decl_sql
                assert db.execute_sql(decl_sql).sqlcode == SQLCODE_OK
                assert db.execute_sql(f"OPEN {cname}").sqlcode == SQLCODE_OK
                rf = db.execute_sql(f"FETCH {cname} INTO :OUT")
                assert rf.sqlcode == SQLCODE_OK and rf.outputs == {"OUT": "a001  "}
                assert db.execute_sql(f"CLOSE {cname}").sqlcode == SQLCODE_OK

            # (6b) Invalid DML/empty bodies with trailing clauses MUST still be rejected
            for bad in (
                "DECLARE B1 CURSOR FOR (DELETE FROM BANK.ACCT) FOR READ ONLY",
                "DECLARE B2 CURSOR FOR (WITH c AS (SELECT 1) DELETE FROM BANK.ACCT) WITH UR",
                "DECLARE B3 CURSOR FOR () FOR READ ONLY",
                "DECLARE B4 CURSOR FOR FOR READ ONLY",
            ):
                issue = validate_db2_sql(bad)
                assert issue is not None and issue.code == "UNTRANSLATABLE_SQL", bad

            # Bonus: $#@ in table names does not split mid-identifier on JOIN/UNION
            r_dollar = db.execute_sql("SELECT D5 / 2 INTO :A FROM T$JOIN")
            assert r_dollar.sqlcode == SQLCODE_OK and r_dollar.outputs == {"A": "2.5"}


class TestIter5AdversarialRegressions:
    """Regression suite for Iteration 4 challenger findings + Rev2 polish."""

    def test_iter5_1_quoted_identifiers_not_corrupted_by_ebcdic_compares(self) -> None:
        with Db2SqliteEngine() as db:
            db.load_ddl(
                'CREATE TABLE TQ2 ("?=B" VARCHAR(10), "A=?" VARCHAR(10), '
                '"X IN (?)" VARCHAR(10), "A,B" CHAR(4), "A)B" CHAR(4), "C" CHAR(4));'
            )
            db.seed_rows(
                "TQ2",
                [
                    {
                        "?=B": "v1",
                        "A=?": "v2",
                        "X IN (?)": "v3",
                        "A,B": "a",
                        "A)B": "a",
                        "C": "b",
                    },
                    {
                        "?=B": "w1",
                        "A=?": "w2",
                        "X IN (?)": "w3",
                        "A,B": "1",
                        "A)B": "1",
                        "C": "2",
                    },
                ],
            )
            for sql, expected in (
                ('SELECT "?=B" INTO :V FROM TQ2 WHERE "A=?" = \'v2\'', "v1"),
                ('SELECT "A=?" INTO :V FROM TQ2 WHERE "?=B" = \'v1\'', "v2"),
                ('SELECT "X IN (?)" INTO :V FROM TQ2 WHERE "A=?" = \'v2\'', "v3"),
                (
                    "SELECT \"?=B\" INTO :V FROM TQ2 WHERE \"A=?\" IN ('v2', 'z')",
                    "v1",
                ),
                (
                    'SELECT "?=B" INTO :V FROM TQ2 '
                    "WHERE (\"A)B\", \"C\") IN (('a   ', 'b   '))",
                    "v1",
                ),
                (
                    'SELECT "?=B" INTO :V FROM TQ2 '
                    "WHERE (\"A,B\") IN ('a   ', 'Z   ')",
                    "v1",
                ),
            ):
                tr = translate_db2_sql(sql)
                assert '"? COLLATE EBCDIC' not in tr.sql
                assert 'COLLATE EBCDIC"' not in tr.sql
                res = db.execute_sql(sql)
                assert res.sqlcode == SQLCODE_OK and res.outputs == {"V": expected}, sql

            # ORDER BY on quoted identifier with comma sorts in EBCDIC ('a' < '1')
            r_ord = db.execute_sql(
                'SELECT "?=B" INTO :V FROM TQ2 ORDER BY "A,B" FETCH FIRST 1 ROW ONLY'
            )
            assert r_ord.sqlcode == SQLCODE_OK and r_ord.outputs == {"V": "v1"}

    def test_iter5_2_order_by_nulls_first_last_without_asc_desc(self) -> None:
        with Db2SqliteEngine() as db:
            db.load_ddl('CREATE TABLE TOB (ID CHAR(4), "NULLS FIRST" CHAR(4));')
            db.seed_rows(
                "TOB",
                [
                    {"ID": "a", "NULLS FIRST": "1"},
                    {"ID": "1", "NULLS FIRST": "a"},
                    {"ID": None, "NULLS FIRST": None},
                ],
            )
            cases = (
                ("SELECT ID FROM TOB ORDER BY ID NULLS FIRST", [None, "a   ", "1   "]),
                ("SELECT ID FROM TOB ORDER BY ID NULLS LAST", ["a   ", "1   ", None]),
                ("SELECT ID FROM TOB ORDER BY 1 NULLS FIRST", [None, "a   ", "1   "]),
                ("SELECT ID FROM TOB ORDER BY 1 NULLS LAST", ["a   ", "1   ", None]),
                (
                    "SELECT ID FROM TOB ORDER BY UPPER(ID) NULLS FIRST",
                    [None, "a   ", "1   "],
                ),
                (
                    "SELECT ID FROM TOB ORDER BY ID DESC NULLS LAST",
                    ["1   ", "a   ", None],
                ),
                (
                    "SELECT ID FROM TOB ORDER BY 1 DESC NULLS LAST",
                    ["1   ", "a   ", None],
                ),
                (
                    'SELECT "NULLS FIRST" FROM TOB ORDER BY "NULLS FIRST"',
                    ["a   ", "1   ", None],
                ),
            )
            for sql, expected in cases:
                tr = translate_db2_sql(sql)
                rows = [r[0] for r in db._conn.execute(tr.sql).fetchall()]
                assert rows == expected, f"{sql} -> {tr.sql} -> {rows}"

    def test_iter5_3_sub_1000_years_zero_padded_to_four_digits(self) -> None:
        assert db2_functions.add_duration("0999-12-31", 0, "DAY") == "0999-12-31"
        assert db2_functions.date(1) == "0001-01-01"
        assert db2_functions.date("0001-01-01") == "0001-01-01"
        assert db2_functions.last_day("0001-02-05") == "0001-02-28"
        assert (
            db2_functions.last_day("0001-02-05-12.34.56.123456")
            == "0001-02-28-12.34.56.123456"
        )
        assert db2_functions.char("0001-01-01", "ISO") == "0001-01-01"
        assert db2_functions.char("0001-01-01", "JIS") == "0001-01-01"
        assert db2_functions.char("0001-01-01", "USA") == "01/01/0001"
        assert db2_functions.char("0001-01-01", "EUR") == "01.01.0001"
        assert db2_functions.varchar_format("0001-01-01", "YYYY-MM-DD") == "0001-01-01"

        with Db2SqliteEngine(current_date="0001-01-01") as db:
            r_cur = db.execute_sql("SELECT CURRENT DATE INTO :V FROM SYSIBM.SYSDUMMY1")
            assert r_cur.sqlcode == SQLCODE_OK and r_cur.outputs == {"V": "0001-01-01"}

            r_d = db.execute_sql(
                "SELECT DATE('0001-01-01') INTO :V FROM SYSIBM.SYSDUMMY1"
            )
            assert r_d.sqlcode == SQLCODE_OK and r_d.outputs == {"V": "0001-01-01"}

            r_add = db.execute_sql(
                "SELECT CAST('0001-01-01' AS DATE) + 1 DAY INTO :V "
                "FROM SYSIBM.SYSDUMMY1"
            )
            assert r_add.sqlcode == SQLCODE_OK and r_add.outputs == {"V": "0001-01-02"}

            r_under = db.execute_sql(
                "SELECT DATE('0001-01-01') - 1 DAY INTO :V FROM SYSIBM.SYSDUMMY1"
            )
            assert r_under.sqlcode == SQLCODE_DATETIME_ARITHMETIC

    def test_iter5_4_duration_function_call_and_unary_signed_counts(self) -> None:
        with Db2SqliteEngine() as db:
            db.load_ddl("CREATE TABLE T_D (DT DATE, N INTEGER, A INTEGER);")
            db.seed_rows("T_D", [{"DT": "2026-01-15", "N": 4, "A": 10}])

            cases = (
                ("SELECT DT + ABS(-3) DAYS INTO :V FROM T_D", "2026-01-18"),
                ("SELECT DT + COALESCE(N, 0) DAYS INTO :V FROM T_D", "2026-01-19"),
                ("SELECT DT + -1 DAY INTO :V FROM T_D", "2026-01-14"),
                ("SELECT DT - -1 DAY INTO :V FROM T_D", "2026-01-16"),
                ("SELECT DT + +2 DAYS INTO :V FROM T_D", "2026-01-17"),
                ("SELECT DT - +2 DAYS INTO :V FROM T_D", "2026-01-13"),
                ("SELECT DT + -N DAYS INTO :V FROM T_D", "2026-01-11"),
                ("SELECT DT - -ABS(-3) DAYS INTO :V FROM T_D", "2026-01-18"),
                ("SELECT DT + -1 DAY + -2 DAYS INTO :V FROM T_D", "2026-01-12"),
            )
            for sql, expected in cases:
                tr = translate_db2_sql(sql, datetime_columns=db._datetime_columns)
                assert "--" not in tr.sql, f"SQL comment emitted for {sql}: {tr.sql}"
                res = db.execute_sql(sql)
                assert res.sqlcode == SQLCODE_OK and res.outputs == {"V": expected}, (
                    f"{sql} -> {res}"
                )

            # Bare aliases on non-datetime expressions must NOT be rewritten
            for sql, expected in (
                ("SELECT A + ABS(-3) DAY INTO :V FROM T_D", "13"),
                ("SELECT A + -1 DAY INTO :V FROM T_D", "9"),
            ):
                res = db.execute_sql(sql)
                assert res.sqlcode == SQLCODE_OK and res.outputs == {"V": expected}, sql

    def test_iter5_5_order_end_re_dollar_hash_at_boundary(self) -> None:
        with Db2SqliteEngine() as db:
            db.load_ddl("CREATE TABLE T_ORD (LIMIT$1 CHAR(4));")
            db.seed_rows("T_ORD", [{"LIMIT$1": "a"}, {"LIMIT$1": "1"}])
            tr = translate_db2_sql(
                "SELECT LIMIT$1 FROM T_ORD ORDER BY LIMIT$1 || '' DESC"
            )
            assert "COLLATE EBCDIC DESC" in tr.sql, tr.sql
            rows = [r[0] for r in db._conn.execute(tr.sql).fetchall()]
            # In EBCDIC, '1' (0xF1) > 'a' (0x81), so DESC puts '1   ' first
            assert rows == ["1   ", "a   "]


# ---------------------------------------------------------------------------
# Iter 6 Regression Tests — Nested Function/Unary Durations & Chained Signs
# ---------------------------------------------------------------------------


class TestIter6AdversarialRegressions:
    def test_iter6_1_nested_durations_in_function_and_unary_counts(self) -> None:
        with Db2SqliteEngine() as db:
            db.load_ddl(
                "CREATE TABLE T_DUR (ID INTEGER PRIMARY KEY, DT DATE, A INTEGER);"
            )
            db.seed_rows("T_DUR", [{"ID": 1, "DT": "2026-03-10", "A": 10}])

            cases = (
                (
                    "SELECT DT + ABS(DAYS(DT + 2 DAYS) - DAYS(DT)) DAYS "
                    "INTO :V FROM T_DUR WHERE ID = 1",
                    "2026-03-12",
                ),
                (
                    "SELECT DT + COALESCE(DAYS(DT + 3 DAYS) - DAYS(DT), 0) DAYS "
                    "INTO :V FROM T_DUR WHERE ID = 1",
                    "2026-03-13",
                ),
                (
                    "SELECT DT + -(DAYS(DT + 1 DAY) - DAYS(DT)) DAYS "
                    "INTO :V FROM T_DUR WHERE ID = 1",
                    "2026-03-09",
                ),
                (
                    "SELECT DT + +(DAYS(DT + 2 DAYS) - DAYS(DT)) DAYS "
                    "INTO :V FROM T_DUR WHERE ID = 1",
                    "2026-03-12",
                ),
                (
                    "SELECT DT + -ABS(DAYS(DT + 1 DAY) - DAYS(DT)) DAYS "
                    "INTO :V FROM T_DUR WHERE ID = 1",
                    "2026-03-09",
                ),
                (
                    "SELECT DT + +ABS(DAYS(DT + 2 DAYS) - DAYS(DT)) DAYS "
                    "INTO :V FROM T_DUR WHERE ID = 1",
                    "2026-03-12",
                ),
                (
                    "SELECT DT + - -ABS(DAYS(DT + 1 DAY) - DAYS(DT)) DAYS "
                    "INTO :V FROM T_DUR WHERE ID = 1",
                    "2026-03-11",
                ),
                (
                    "SELECT DT + ABS(COALESCE(DAYS(DT + ABS(DAYS(DT + 2 DAYS) - DAYS(DT)) DAYS) "
                    "- DAYS(DT), 0)) DAYS INTO :V FROM T_DUR WHERE ID = 1",
                    "2026-03-12",
                ),
            )
            for sql, expected in cases:
                res = db.execute_sql(sql)
                assert res.sqlcode == SQLCODE_OK and res.outputs == {"V": expected}, (
                    f"{sql} -> {res}"
                )

    def test_iter6_1_host_var_offsets_inside_nested_function_and_unary_counts(
        self,
    ) -> None:
        # Direct rewrite_durations param_offset check:
        # param 0 is non-datetime, param 1 is datetime inside ABS(...) / -ABS(...);
        # using identifier count `N` forces `_is_datetime_param(left_param)` lookup.
        seen_indices: list[int] = []

        def _is_dt_param(idx: int) -> bool:
            seen_indices.append(idx)
            return idx == 1

        rw1 = rewrite_durations(
            "SELECT ? + 1, DT + ABS(DAYS(? + N DAYS) - DAYS(DT)) DAYS FROM T_DUR",
            [],
            is_datetime_column=lambda c: c.upper() == "DT",
            is_datetime_param=_is_dt_param,
        )
        assert rw1.count("__LU_ADD_DURATION(") == 2, rw1
        assert seen_indices == [1], seen_indices

        seen_indices.clear()
        rw2 = rewrite_durations(
            "SELECT ? + 1, DT + -ABS(DAYS(? + N DAYS) - DAYS(DT)) DAYS FROM T_DUR",
            [],
            is_datetime_column=lambda c: c.upper() == "DT",
            is_datetime_param=_is_dt_param,
        )
        assert rw2.count("__LU_ADD_DURATION(") == 2, rw2
        assert seen_indices == [1], seen_indices

        with Db2SqliteEngine() as db:
            db.load_ddl(
                "CREATE TABLE T_DUR (ID INTEGER PRIMARY KEY, DT DATE, N INTEGER);"
            )
            db.seed_rows("T_DUR", [{"ID": 1, "DT": "2026-03-10", "N": 2}])

            r1 = db.execute_sql(
                "SELECT :PAD, DT + ABS(DAYS(:HD + N DAYS) - DAYS(DT)) DAYS "
                "INTO :OPAD, :V FROM T_DUR WHERE ID = 1",
                {"PAD": 99, "HD": "2026-03-10"},
            )
            assert r1.sqlcode == SQLCODE_OK and r1.outputs == {
                "OPAD": "99",
                "V": "2026-03-12",
            }

            r2 = db.execute_sql(
                "SELECT :PAD, DT + -(DAYS(:HD + N DAYS) - DAYS(DT)) DAYS "
                "INTO :OPAD, :V FROM T_DUR WHERE ID = 1",
                {"PAD": 7, "HD": "2026-03-10"},
            )
            assert r2.sqlcode == SQLCODE_OK and r2.outputs == {
                "OPAD": "7",
                "V": "2026-03-08",
            }

            r3 = db.execute_sql(
                "SELECT :P0, :D0 + COALESCE(DAYS(:D1 + :N1 DAYS) - DAYS(:D0), :FB) DAYS "
                "INTO :O0, :V FROM SYSIBM.SYSDUMMY1",
                {
                    "P0": 1,
                    "D0": "2026-03-10",
                    "D1": "2026-03-10",
                    "N1": 4,
                    "FB": 0,
                },
            )
            assert r3.sqlcode == SQLCODE_OK and r3.outputs == {
                "O0": "1",
                "V": "2026-03-14",
            }

    def test_iter6_2_chained_unary_signs_comment_safety_and_bare_aliases(
        self,
    ) -> None:
        # SQL '--' comment must not be treated as chained unary minuses
        comment_sql = "SELECT DT + --1 DAY\n 1 FROM T_DUR"
        assert "__LU_ADD_DURATION" not in rewrite_durations(
            comment_sql, [], is_datetime_column=lambda c: c.upper() == "DT"
        )

        with Db2SqliteEngine() as db:
            db.load_ddl(
                "CREATE TABLE T_DUR (ID INTEGER PRIMARY KEY, DT DATE, A INTEGER);"
            )
            db.seed_rows("T_DUR", [{"ID": 1, "DT": "2026-03-10", "A": 10}])

            cases = (
                ("SELECT DT + - -1 DAY INTO :V FROM T_DUR WHERE ID = 1", "2026-03-11"),
                ("SELECT DT + +-1 DAY INTO :V FROM T_DUR WHERE ID = 1", "2026-03-09"),
                ("SELECT DT - - -1 DAY INTO :V FROM T_DUR WHERE ID = 1", "2026-03-09"),
                ("SELECT DT + ++2 DAYS INTO :V FROM T_DUR WHERE ID = 1", "2026-03-12"),
                (
                    "SELECT DT + - + 2 DAYS INTO :V FROM T_DUR WHERE ID = 1",
                    "2026-03-08",
                ),
                (
                    "SELECT DT + - - -1 DAY INTO :V FROM T_DUR WHERE ID = 1",
                    "2026-03-09",
                ),
            )
            for sql, expected in cases:
                tr = translate_db2_sql(sql, datetime_columns=db._datetime_columns)
                assert "--" not in tr.sql, f"SQL comment emitted for {sql}: {tr.sql}"
                res = db.execute_sql(sql)
                assert res.sqlcode == SQLCODE_OK and res.outputs == {"V": expected}, (
                    f"{sql} -> {res}"
                )

            # Bare aliases with chained unary signs on non-datetime columns stay preserved
            for sql, expected in (
                ("SELECT A + - -1 DAY INTO :V FROM T_DUR WHERE ID = 1", "11"),
                ("SELECT A + +-1 DAY INTO :V FROM T_DUR WHERE ID = 1", "9"),
                ("SELECT A - - -1 DAY INTO :V FROM T_DUR WHERE ID = 1", "9"),
                ("SELECT A + - -ABS(-1) DAY INTO :V FROM T_DUR WHERE ID = 1", "11"),
            ):
                res = db.execute_sql(sql)
                assert res.sqlcode == SQLCODE_OK and res.outputs == {"V": expected}, (
                    f"{sql} -> {res}"
                )

            # Verify bare alias name via cursor OPEN / FETCH as well
            assert (
                db.execute_sql(
                    "DECLARE C_ALIAS CURSOR FOR SELECT A + - -1 DAY FROM T_DUR WHERE ID = 1"
                ).sqlcode
                == SQLCODE_OK
            )
            assert db.execute_sql("OPEN C_ALIAS").sqlcode == SQLCODE_OK
            r_fetch = db.execute_sql("FETCH C_ALIAS INTO :V")
            assert r_fetch.sqlcode == SQLCODE_OK and r_fetch.outputs == {"V": "11"}
            assert db.execute_sql("CLOSE C_ALIAS").sqlcode == SQLCODE_OK
