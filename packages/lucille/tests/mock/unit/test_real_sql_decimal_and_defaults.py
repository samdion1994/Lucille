"""USE REAL SQL keeps fixed-point columns to their scale and precision, and
a quoted DDL default stays a string (issues 99 and 100)."""

from __future__ import annotations

import pytest

from lucille.defs.api import parse_ddl
from lucille.mock.runtime.db2_sqlite import (
    SQLCODE_NUMERIC_RANGE,
    Db2SqliteEngine,
)

_ACCT = (
    "CREATE TABLE ACCT (ID INTEGER NOT NULL PRIMARY KEY, "
    "BAL DECIMAL(9,2) NOT NULL, QTY DEC(3));"
)


@pytest.fixture
def engine() -> Db2SqliteEngine:
    eng = Db2SqliteEngine()
    eng.load_ddl(_ACCT)
    return eng


def _one(engine: Db2SqliteEngine, sql: str) -> dict[str, str]:
    result = engine.execute_sql(sql)
    assert result.sqlcode == 0, result.message
    return result.outputs


def test_money_arithmetic_reaches_exactly_zero(engine: Db2SqliteEngine) -> None:
    assert (
        engine.execute_sql("INSERT INTO ACCT (ID, BAL) VALUES (1, 0.30)").sqlcode == 0
    )
    for amount in (0.10, 0.20):
        result = engine.execute_sql(
            "UPDATE ACCT SET BAL = BAL - :WS-AMT WHERE ID = 1", {"WS-AMT": amount}
        )
        assert (result.sqlcode, result.sqlerrd3) == (0, 1)
    assert _one(engine, "SELECT BAL INTO :B FROM ACCT WHERE ID = 1") == {"B": "0"}
    assert _one(engine, "SELECT ID INTO :I FROM ACCT WHERE BAL = 0") == {"I": "1"}


def test_decimals_past_the_scale_are_cut(engine: Db2SqliteEngine) -> None:
    engine.execute_sql("INSERT INTO ACCT (ID, BAL, QTY) VALUES (2, 100.059, 12.7)")
    assert _one(engine, "SELECT BAL, QTY INTO :B, :Q FROM ACCT WHERE ID = 2") == {
        "B": "100.05",
        "Q": "12",
    }
    engine.execute_sql("UPDATE ACCT SET BAL = BAL * 1.1 WHERE ID = 2")
    assert _one(engine, "SELECT BAL INTO :B FROM ACCT WHERE ID = 2") == {"B": "110.05"}


def test_seeded_rows_are_brought_to_scale(engine: Db2SqliteEngine) -> None:
    engine.seed_rows("ACCT", [{"ID": 3, "BAL": "5.129"}])
    assert engine.dump_table("ACCT") == [{"ID": 3, "BAL": 5.12, "QTY": None}]


@pytest.mark.parametrize(
    "sql",
    [
        "INSERT INTO ACCT (ID, BAL) VALUES (4, 12345678901.239)",
        "INSERT INTO ACCT (ID, BAL, QTY) VALUES (4, 1, 1000)",
        "UPDATE ACCT SET BAL = BAL * 100000000 WHERE ID = 9",
    ],
)
def test_too_many_whole_digits_is_refused(engine: Db2SqliteEngine, sql: str) -> None:
    engine.execute_sql("INSERT INTO ACCT (ID, BAL) VALUES (9, 1.00)")
    assert engine.execute_sql(sql).sqlcode == SQLCODE_NUMERIC_RANGE
    assert _one(engine, "SELECT BAL INTO :B FROM ACCT WHERE ID = 9") == {"B": "1"}


def test_null_in_a_decimal_column_is_kept(engine: Db2SqliteEngine) -> None:
    engine.execute_sql("INSERT INTO ACCT (ID, BAL, QTY) VALUES (5, 1, 7)")
    assert engine.execute_sql("UPDATE ACCT SET QTY = NULL WHERE ID = 5").sqlcode == 0
    assert engine.dump_table("ACCT")[0]["QTY"] is None


def test_expression_results_lose_floating_point_noise(
    engine: Db2SqliteEngine,
) -> None:
    engine.execute_sql("INSERT INTO ACCT (ID, BAL) VALUES (6, 100.05)")
    assert _one(engine, "SELECT BAL * 1.1 INTO :B FROM ACCT WHERE ID = 6") == {
        "B": "110.055"
    }
    assert _one(engine, "SELECT BAL / 10000000 INTO :B FROM ACCT WHERE ID = 6") == {
        "B": "0.000010005"
    }


@pytest.mark.parametrize(
    ("written", "read_back"),
    [
        ("'007'", "007"),
        ("' '", " "),
        ("''", ""),
        ("'N/A'", "N/A"),
        ("'NOT SET'", "NOT SET"),
        ("'NULL'", "NULL"),
        ("'it''s'", "it's"),
        ("7", "7"),
    ],
)
def test_quoted_default_stays_a_string(written: str, read_back: str) -> None:
    eng = Db2SqliteEngine()
    eng.load_ddl(
        "CREATE TABLE T1 (ID INTEGER NOT NULL PRIMARY KEY, "
        f"V CHAR(8) NOT NULL WITH DEFAULT {written});"
    )
    assert eng.execute_sql("INSERT INTO T1 (ID) VALUES (1)").sqlcode == 0
    # V is CHAR(8): Db2 gives the value back padded to the column length.
    assert _one(eng, "SELECT V INTO :V FROM T1 WHERE ID = 1") == {
        "V": read_back.ljust(8)
    }


def test_ddl_tells_a_quoted_null_from_null() -> None:
    parsed = parse_ddl(
        "CREATE TABLE T1 (A CHAR(4) DEFAULT 'NULL', B CHAR(4) DEFAULT NULL, "
        "C CHAR(4) WITH DEFAULT, D INTEGER DEFAULT -1);"
    )
    columns = {col.name: col for col in parsed.tables[0].columns}
    assert (columns["A"].default, columns["A"].default_is_string) == ("NULL", True)
    assert (columns["B"].default, columns["B"].default_is_string) == ("NULL", False)
    assert columns["C"].default_is_string is False
    assert (columns["D"].default, columns["D"].default_is_string) == ("-1", False)
    assert columns["A"].to_dict()["default_is_string"] is True


def test_a_difference_just_under_a_cent_keeps_the_cent(
    engine: Db2SqliteEngine,
) -> None:
    """0.29 - 0.28 is 0.009999999999999953 in floating point: one cent,
    not zero once the decimals are cut."""
    engine.execute_sql("INSERT INTO ACCT (ID, BAL) VALUES (7, 0.29)")
    engine.execute_sql("UPDATE ACCT SET BAL = BAL - 0.28 WHERE ID = 7")
    assert _one(engine, "SELECT BAL INTO :B FROM ACCT WHERE ID = 7") == {"B": "0.01"}
    assert _one(engine, "SELECT ID INTO :I FROM ACCT WHERE BAL = 0.01") == {"I": "7"}


def test_decimal_overflow_has_its_sqlstate() -> None:
    from lucille.mock.runtime.db2_sqlite import SQLSTATE_BY_SQLCODE

    assert SQLSTATE_BY_SQLCODE[SQLCODE_NUMERIC_RANGE] == "22003"


def test_a_column_named_rowid_does_not_let_a_write_reach_other_rows() -> None:
    eng = Db2SqliteEngine()
    eng.load_ddl(
        "CREATE TABLE T (ID INTEGER NOT NULL PRIMARY KEY, ROWID INTEGER, "
        "BAL DECIMAL(9,2));"
    )
    eng.execute_sql("INSERT INTO T (ID, ROWID, BAL) VALUES (1, 7, 1.23)")
    eng.execute_sql("INSERT INTO T (ID, ROWID, BAL) VALUES (2, 7, 9.879)")
    assert [(r["ID"], r["BAL"]) for r in eng.dump_table("T")] == [(1, 1.23), (2, 9.87)]


def test_a_quoted_default_that_reads_like_the_sentinel_is_text() -> None:
    eng = Db2SqliteEngine()
    eng.load_ddl(
        "CREATE TABLE T1 (ID INTEGER NOT NULL PRIMARY KEY, "
        "V CHAR(16) NOT NULL WITH DEFAULT '(type default)', "
        "W CHAR(4) NOT NULL WITH DEFAULT);"
    )
    eng.execute_sql("INSERT INTO T1 (ID) VALUES (1)")
    assert _one(eng, "SELECT V, W INTO :V, :W FROM T1 WHERE ID = 1") == {
        "V": "(type default)".ljust(16),
        "W": "    ",
    }


def test_a_wide_decimal_column_still_cuts_extra_decimals() -> None:
    """DECIMAL(15,2) has no spare digit by its own size; a small value
    still keeps its decimals long enough to be cut, not rounded."""
    eng = Db2SqliteEngine()
    eng.load_ddl("CREATE TABLE W (ID INTEGER NOT NULL PRIMARY KEY, BAL DECIMAL(15,2));")
    eng.execute_sql("INSERT INTO W (ID, BAL) VALUES (1, 100.059)")
    eng.execute_sql("INSERT INTO W (ID, BAL) VALUES (2, 0.29)")
    eng.execute_sql("UPDATE W SET BAL = BAL - 0.28 WHERE ID = 2")
    eng.execute_sql("INSERT INTO W (ID, BAL) VALUES (3, 1000000000000.059)")
    eng.execute_sql("INSERT INTO W (ID, BAL) VALUES (4, -1000000000000.059)")
    eng.execute_sql("INSERT INTO W (ID, BAL) VALUES (5, 9999999999999.99)")
    assert [r["BAL"] for r in eng.dump_table("W")] == [
        100.05,
        0.01,
        1000000000000.05,
        -1000000000000.05,
        9999999999999.99,
    ]


def test_a_wide_amount_one_step_under_a_cent_reads_as_the_cent() -> None:
    """At a trillion, binary64 steps by about 0.00012: the literal
    1000000000000.0599 and the result of 1000000000000.07 - 0.01 are the
    same stored number, so no rule can cut one and keep the other. The
    computed amount wins: both are 1000000000000.06."""
    assert 1000000000000.07 - 0.01 == 1000000000000.0599
    eng = Db2SqliteEngine()
    eng.load_ddl("CREATE TABLE W (ID INTEGER NOT NULL PRIMARY KEY, BAL DECIMAL(15,2));")
    eng.execute_sql("INSERT INTO W (ID, BAL) VALUES (1, 1000000000000.07)")
    eng.execute_sql("UPDATE W SET BAL = BAL - 0.01 WHERE ID = 1")
    eng.execute_sql("INSERT INTO W (ID, BAL) VALUES (2, 1000000000000.0599)")
    eng.execute_sql("INSERT INTO W (ID, BAL) VALUES (3, -1000000000000.0599)")
    assert [r["BAL"] for r in eng.dump_table("W")] == [
        1000000000000.06,
        1000000000000.06,
        -1000000000000.06,
    ]


def test_the_smallest_integer_is_refused_not_an_engine_error(
    engine: Db2SqliteEngine,
) -> None:
    result = engine.execute_sql(
        "INSERT INTO ACCT (ID, BAL, QTY) VALUES (8, 1, -9223372036854775808)"
    )
    assert result.sqlcode == SQLCODE_NUMERIC_RANGE


def test_a_whole_float_of_sixteen_digits_reads_back_exact() -> None:
    """A whole number is exact as stored, so the 15-digit noise cleanup
    must not touch it: 1234567890123456.0 is not 1234567890123460."""
    eng = Db2SqliteEngine()
    eng.load_ddl("CREATE TABLE T1 (ID INTEGER NOT NULL PRIMARY KEY, D DOUBLE);")
    eng.execute_sql("INSERT INTO T1 (ID, D) VALUES (1, 1234567890123456.0)")
    assert _one(eng, "SELECT D INTO :D FROM T1 WHERE ID = 1") == {
        "D": "1234567890123456"
    }
    eng.execute_sql("INSERT INTO T1 (ID, D) VALUES (2, 1e23)")
    assert _one(eng, "SELECT D INTO :D FROM T1 WHERE ID = 2") == {
        "D": "100000000000000000000000"
    }
