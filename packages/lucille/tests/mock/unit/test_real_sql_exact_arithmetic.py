"""USE REAL SQL computes fixed-point arithmetic exactly, inside a statement
too (issue 102): SQLite's own is binary floating point."""

from __future__ import annotations

import math
import random
import sqlite3
from decimal import Decimal

import pytest

from lucille.mock.runtime.broker import BrokerRequest
from lucille.mock.runtime.db2_exact import (
    ADD,
    DIV,
    MUL,
    SUB,
    exact_binary,
    register_exact_arithmetic,
    rewrite_arithmetic,
    take_divide_error,
)
from lucille.mock.runtime.db2_sqlite import (
    SQLCODE_NOT_FOUND,
    Db2SqliteBrokerHandler,
    Db2SqliteEngine,
    translate_db2_sql,
)


def _engine(bal_type: str = "DECIMAL(15,2)") -> Db2SqliteEngine:
    eng = Db2SqliteEngine()
    eng.load_ddl(
        "CREATE TABLE ACCT (ID INTEGER NOT NULL PRIMARY KEY, "
        f"BAL {bal_type} NOT NULL, RATE DECIMAL(5,4), QTY INTEGER);"
    )
    return eng


def _one(engine: Db2SqliteEngine, sql: str, **host: object) -> dict[str, str]:
    result = engine.execute_sql(sql, host)
    assert result.sqlcode == 0, result.message
    return result.outputs


@pytest.mark.parametrize(
    "bal_type", ["DECIMAL(13,2)", "DECIMAL(14,2)", "DECIMAL(15,2)", "DECIMAL(15,5)"]
)
def test_a_subtraction_keeps_its_cent_on_a_wide_column(bal_type: str) -> None:
    """9438.38 - 7588.91 is 1849.4699999999993 in floating point."""
    eng = _engine(bal_type)
    eng.execute_sql("INSERT INTO ACCT (ID, BAL) VALUES (1, 9438.38)")
    eng.execute_sql(
        "UPDATE ACCT SET BAL = BAL - :WS-AMT WHERE ID = 1", {"WS-AMT": "7588.91"}
    )
    assert _one(eng, "SELECT BAL INTO :B FROM ACCT WHERE ID = 1") == {"B": "1849.47"}
    assert _one(eng, "SELECT ID INTO :I FROM ACCT WHERE BAL = 1849.47") == {"I": "1"}


def test_an_addition_keeps_its_cent() -> None:
    eng = _engine()
    eng.execute_sql("INSERT INTO ACCT (ID, BAL) VALUES (1, 6089.65)")
    eng.execute_sql("UPDATE ACCT SET BAL = BAL + 383.44 WHERE ID = 1")
    assert _one(eng, "SELECT BAL INTO :B FROM ACCT WHERE ID = 1") == {"B": "6473.09"}


@pytest.mark.parametrize("top", [10**6, 10**14])
def test_random_amounts_add_and_subtract_exactly(top: int) -> None:
    rng = random.Random(102)
    eng = _engine()
    eng.execute_sql("INSERT INTO ACCT (ID, BAL) VALUES (1, 0)")
    for step in range(400):
        first = Decimal(rng.randrange(top)) / 100
        second = Decimal(rng.randrange(top)) / 100
        if first + second >= 10**13:
            continue
        sign, back = ("+", "-") if step % 2 else ("-", "+")
        want = first + second if sign == "+" else first - second
        host = {"A": float(first), "B": float(second)}
        eng.execute_sql("UPDATE ACCT SET BAL = :A WHERE ID = 1", host)
        eng.execute_sql(f"UPDATE ACCT SET BAL = BAL {sign} :B WHERE ID = 1", host)
        got = _one(eng, "SELECT BAL INTO :X FROM ACCT WHERE ID = 1")["X"]
        assert Decimal(got) == want, (first, sign, second)
        # The same arithmetic inside a predicate finds the row.
        found = eng.execute_sql(
            f"SELECT ID INTO :I FROM ACCT WHERE BAL {back} :B = :A", host
        )
        assert found.sqlcode == 0, (first, sign, second)


def test_arithmetic_in_a_predicate_reaches_zero() -> None:
    """0.30 - 0.10 - 0.20 is 2.7e-17 in floating point, not zero."""
    eng = _engine("DECIMAL(9,2)")
    eng.execute_sql("INSERT INTO ACCT (ID, BAL) VALUES (1, 0.30)")
    assert _one(
        eng,
        "SELECT ID INTO :I FROM ACCT WHERE BAL - :P1 - :P2 = 0",
        P1=0.10,
        P2=0.20,
    ) == {"I": "1"}
    assert _one(eng, "SELECT BAL - 0.1 - 0.2 INTO :D FROM ACCT WHERE ID = 1") == {
        "D": "0"
    }
    miss = eng.execute_sql("DELETE FROM ACCT WHERE BAL - 0.29 = 0")
    assert miss.sqlcode == SQLCODE_NOT_FOUND


def test_a_product_is_exact_then_cut_to_the_column() -> None:
    eng = _engine()
    eng.execute_sql("INSERT INTO ACCT (ID, BAL, RATE) VALUES (1, 1.15, 0.0525)")
    # 1.15 * 100 is 114.99999999999999 in floating point.
    assert _one(eng, "SELECT BAL * 100 INTO :P FROM ACCT WHERE ID = 1") == {"P": "115"}
    assert _one(eng, "SELECT ID INTO :I FROM ACCT WHERE BAL * 100 = 115") == {"I": "1"}
    assert _one(eng, "SELECT BAL * RATE INTO :P FROM ACCT WHERE ID = 1") == {
        "P": "0.060375"
    }
    eng.execute_sql("UPDATE ACCT SET BAL = BAL + BAL * RATE WHERE ID = 1")
    assert _one(eng, "SELECT BAL INTO :B FROM ACCT WHERE ID = 1") == {"B": "1.21"}


def test_a_cursor_predicate_is_exact_too() -> None:
    eng = _engine()
    eng.execute_sql("INSERT INTO ACCT (ID, BAL) VALUES (1, 9438.38)")
    eng.execute_sql(
        "DECLARE C1 CURSOR FOR SELECT ID, BAL - :AMT FROM ACCT "
        "WHERE BAL - :AMT = 1849.47"
    )
    assert eng.execute_sql("OPEN C1", {"AMT": 7588.91}).sqlcode == 0
    fetched = eng.execute_sql("FETCH C1 INTO :I, :D")
    assert (fetched.sqlcode, fetched.outputs) == (0, {"I": "1", "D": "1849.47"})


def test_sum_and_avg_are_exact() -> None:
    eng = _engine("DECIMAL(9,2)")
    for row, amount in enumerate(("0.10", "0.20", "0.30"), start=1):
        eng.execute_sql(f"INSERT INTO ACCT (ID, BAL, QTY) VALUES ({row}, {amount}, 7)")
    assert _one(eng, "SELECT ID INTO :I FROM ACCT WHERE ID = 3 AND BAL = 0.3")
    # 0.1 + 0.2 + 0.3 is 0.6000000000000001 in floating point.
    assert _one(
        eng,
        "SELECT COUNT(*) INTO :N FROM ACCT "
        "WHERE (SELECT SUM(BAL) FROM ACCT) = 0.6 "
        "AND (SELECT AVG(BAL) FROM ACCT) = 0.2",
    ) == {"N": "3"}
    assert _one(eng, "SELECT SUM(QTY), AVG(QTY) INTO :S, :A FROM ACCT") == {
        "S": "21",
        "A": "7",
    }
    nothing = eng.execute_sql(
        "SELECT SUM(BAL), AVG(BAL) INTO :S :SI, :A :AI FROM ACCT WHERE ID > 9"
    )
    assert nothing.indicators == {"SI": -1, "AI": -1}


def test_integers_stay_integers() -> None:
    eng = _engine()
    eng.execute_sql("INSERT INTO ACCT (ID, BAL, QTY) VALUES (1, 1, 7)")
    assert _one(
        eng,
        "SELECT QTY / 2, -QTY / 2, QTY * 3 - 1 INTO :H, :N, :M FROM ACCT WHERE ID = 1",
    ) == {"H": "3", "N": "-3", "M": "20"}
    # By zero is Db2's -802, not SQLite's null (bug hunt 1213).
    zero = eng.execute_sql("SELECT QTY / 0 INTO :Z :ZI FROM ACCT WHERE ID = 1")
    assert zero.sqlcode == -802
    big = 999999999999999999
    assert _one(eng, "SELECT :BIG - 1 INTO :B FROM ACCT WHERE ID = 1", BIG=big) == {
        "B": "999999999999999998"
    }


def test_the_broker_handler_computes_marked_numbers_exactly() -> None:
    eng = _engine()
    eng.execute_sql("INSERT INTO ACCT (ID, BAL) VALUES (1, 9438.38)")
    handler = Db2SqliteBrokerHandler(eng)
    response = handler.handle(
        BrokerRequest(
            seq=1,
            category="SQL",
            key="UPDATE",
            fields={
                "SQL": "UPDATE ACCT SET BAL = BAL - :WS-AMT WHERE ID = :WS-ID",
                "WS-AMT#N": "+7588.91",
                "WS-ID#N": "+1",
            },
        )
    )
    assert response.status == "0"
    assert eng.dump_table("ACCT")[0]["BAL"] == 1849.47


# -- the functions ----------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "left", "right", "want"),
    [
        (SUB, 9438.38, 7588.91, 1849.47),
        (ADD, 0.1, 0.2, 0.3),
        (MUL, 1.15, 100, 115.0),
        (DIV, 1, 8.0, 0.125),
        (DIV, 7, 2, 3),
        (DIV, -7, 2, -3),
        (ADD, None, 1, None),
        (ADD, 1, None, None),
        (SUB, "7588.91", "7588", 0.91),
        (ADD, "12abc", "x", 12),
        (ADD, b"1.5", 1, 2.5),
        (SUB, -0.5, -0.5, 0.0),
        (ADD, 2**62, 2**62, float(2**63)),
        (ADD, math.inf, 1, math.inf),
        (SUB, math.inf, math.inf, None),
    ],
)
def test_exact_binary(name: str, left: object, right: object, want: object) -> None:
    got = exact_binary(name)(left, right)
    assert got == want
    assert type(got) is type(want)
    assert str(got) != "-0.0"


@pytest.mark.parametrize("left", [7.5, math.inf, 3])
def test_dividing_by_zero_is_an_error_as_in_db2(left: object) -> None:
    # Db2 answers SQLCODE -802; SQLite's null would hide it.
    with pytest.raises(ZeroDivisionError):
        exact_binary(DIV)(left, 0)
    assert take_divide_error()
    assert not take_divide_error()


def test_a_third_is_cut_as_a_db2_decimal_is() -> None:
    third = exact_binary(DIV)(1.0, 3)
    assert third == 0.3333333333333333
    assert exact_binary(MUL)(third, 3) == 0.999999999999999


def test_sum_over_a_value_that_is_not_finite() -> None:
    conn = sqlite3.connect(":memory:")
    register_exact_arithmetic(conn)
    conn.execute("CREATE TABLE T (V)")
    conn.executemany("INSERT INTO T VALUES (?)", [(1.5,), (math.inf,), (None,)])
    assert conn.execute("SELECT SUM(V), AVG(V) FROM T").fetchone() == (
        math.inf,
        math.inf,
    )
    conn.execute("INSERT INTO T VALUES (?)", (-math.inf,))
    assert conn.execute("SELECT SUM(V) FROM T").fetchone() == (None,)


# -- the rewriter -----------------------------------------------------------


@pytest.mark.parametrize(
    ("written", "rewritten"),
    [
        ("A - B * C", "__LU_SUB(A, __LU_MUL(B, C))"),
        ("A - B - C", "__LU_SUB(__LU_SUB(A, B), C)"),
        ("(A + B) / 2", "__LU_DIV((__LU_ADD(A, B)), 2)"),
        ("X = -A + ?", "X = __LU_ADD(-A, ?)"),
        ("X = - 1", "X = - 1"),
        ("SELECT * FROM T", "SELECT * FROM T"),
        ("SELECT DISTINCT * FROM T", "SELECT DISTINCT * FROM T"),
        ("SELECT T.*, T.A * 2 FROM T", "SELECT T.*, __LU_MUL(T.A, 2) FROM T"),
        ("COUNT(*) * 2", "__LU_MUL(COUNT(*), 2)"),
        ("WHERE (A) - 1 > 0", "WHERE __LU_SUB((A), 1) > 0"),
        ("X IN (1, 2) AND Y + 1 = 2", "X IN (1, 2) AND __LU_ADD(Y, 1) = 2"),
        ("MAX(A + 1, B)", "MAX(__LU_ADD(A, 1), B)"),
        ('"S"."T"."A" + 1.50', '__LU_ADD("S"."T"."A", 1.50)'),
        ("A || B + 1", "__LU_ADD(A || B, 1)"),
        ("A || - 1", "A || - 1"),
        ("X + A || -B", "__LU_ADD(X, A || -B)"),
        ("A || -1 + 2", "__LU_ADD(A || -1, 2)"),
        ("X + A || FROM", "X + A || FROM"),
        ("- -A * 2", "__LU_MUL(- -A, 2)"),
        ("LEFT(N, 2 + 1)", "LEFT(N, __LU_ADD(2, 1))"),
        ("T LEFT JOIN U ON T.I = U.I + 1", "T LEFT JOIN U ON T.I = __LU_ADD(U.I, 1)"),
        (
            "CASE WHEN A > 0 THEN -1 ELSE A * 2 END + 1",
            "__LU_ADD(CASE WHEN A > 0 THEN -1 ELSE __LU_MUL(A, 2) END, 1)",
        ),
        (
            "CASE A WHEN 1 THEN CASE WHEN (B) THEN 2 END END * 3",
            "__LU_MUL(CASE A WHEN 1 THEN CASE WHEN (B) THEN 2 END END, 3)",
        ),
        ("NULL + 1", "__LU_ADD(NULL, 1)"),
        ("  A  +  B  ", "  __LU_ADD(A, B)  "),
        ("__LU_STR_0__ - 1", "__LU_SUB(__LU_STR_0__, 1)"),
        ("(SELECT MAX(A) FROM T) + 1", "__LU_ADD((SELECT MAX(A) FROM T), 1)"),
    ],
)
def test_rewrite_arithmetic(written: str, rewritten: str) -> None:
    assert rewrite_arithmetic(written) == rewritten


@pytest.mark.parametrize(
    "written",
    [
        "A = B",  # no arithmetic
        "A + B ~ C",  # a character this reader does not know
        "(A + B",  # parentheses that do not pair
        "A + B)",
        "CASE WHEN A THEN 1 + 2",  # a CASE with no END
    ],
)
def test_what_the_rewriter_cannot_follow_is_left_as_written(written: str) -> None:
    if "CASE" in written:
        # The arithmetic it does follow is still rewritten.
        assert rewrite_arithmetic(written) == "CASE WHEN A THEN __LU_ADD(1, 2)"
    else:
        assert rewrite_arithmetic(written) == written


def test_nesting_too_deep_to_follow_is_left_as_written() -> None:
    deep = "(" * 5000 + "A + 1" + ")" * 5000
    assert rewrite_arithmetic(deep) == deep


def test_a_whole_number_in_text_too_long_for_an_integer_is_a_decimal() -> None:
    long_text = "9" * 5000
    assert exact_binary(ADD)(long_text, 1) == math.inf
    assert exact_binary(ADD)("9" * 19, 1) == 1e19
    # Up to the widest 64-bit integer, text is still an integer.
    assert exact_binary(DIV)("0000000000000000005", 2) == 2
    assert exact_binary(ADD)("1234567890123456789", 1) == 1234567890123456790
    assert exact_binary(SUB)("-9223372036854775808", 0) == -(2**63)
    assert exact_binary(ADD)("9223372036854775808", 0) == float(2**63)
    assert exact_binary(DIV)("0" * 5000, 2) == 0
    conn = sqlite3.connect(":memory:")
    register_exact_arithmetic(conn)
    assert conn.execute("SELECT SUM(?)", (long_text,)).fetchone() == (math.inf,)
    conn.close()


def test_text_past_the_range_of_a_float_is_infinity_or_zero() -> None:
    assert exact_binary(ADD)("1e999999999", 1) == math.inf
    assert exact_binary(MUL)("1e-999999999", 5) == 0.0
    # Past the exponent Decimal itself can hold.
    assert exact_binary(ADD)("1e9999999999999999999", 1) == math.inf
    assert exact_binary(ADD)("-1e9999999999999999999", 1) == -math.inf
    assert exact_binary(ADD)("1e-9999999999999999999", 1) == 1.0
    assert exact_binary(ADD)("0e9999999999999999999", 1) == 1.0
    # It is still a decimal, not an integer: 5 / (0 + 2) is 2.5, not 2.
    sum_ = exact_binary(ADD)("1e-401", 2)
    assert (sum_, type(sum_)) == (2.0, float)
    assert exact_binary(DIV)(5, sum_) == 2.5
    conn = sqlite3.connect(":memory:")
    register_exact_arithmetic(conn)
    conn.execute("CREATE TABLE T (V)")
    conn.executemany("INSERT INTO T VALUES (?)", [("1e-999999999",), (1.5,), (2,)])
    assert conn.execute("SELECT SUM(V), AVG(V) FROM T").fetchone() == (3.5, 3.5 / 3)
    conn.execute("INSERT INTO T VALUES ('1e999999999')")
    assert conn.execute("SELECT SUM(V), AVG(V) FROM T").fetchone() == (
        math.inf,
        math.inf,
    )
    conn.close()


def test_aggregates_at_the_edge_of_a_float() -> None:
    conn = sqlite3.connect(":memory:")
    register_exact_arithmetic(conn)
    conn.execute("CREATE TABLE T (V)")
    # A finite total too large for a float does not cancel an infinity.
    conn.executemany("INSERT INTO T VALUES (?)", [(math.inf,), (-1e308,), (-1e308,)])
    assert conn.execute("SELECT SUM(V), AVG(V) FROM T").fetchone() == (
        math.inf,
        math.inf,
    )
    conn.execute("DELETE FROM T")
    # The average divides before it becomes a float.
    conn.executemany("INSERT INTO T VALUES (?)", [("1e-401",), (1e308,), (1e308,)])
    total, average = conn.execute("SELECT SUM(V), AVG(V) FROM T").fetchone()
    assert total == math.inf
    assert average == pytest.approx(6.666666666666667e307)
    conn.close()


def test_text_in_a_literal_is_not_arithmetic() -> None:
    translated = translate_db2_sql(
        "UPDATE T SET NOTE = 'A - B * C', N = N + :STEP WHERE K = 'x+y'"
    )
    assert translated.sql == (
        "UPDATE T SET NOTE = 'A - B * C', N = __LU_ADD(N, ?) "
        "WHERE K = 'x+y' COLLATE EBCDIC"
    )
    assert translated.in_vars == (("STEP", None),)


def test_host_variables_keep_their_order() -> None:
    translated = translate_db2_sql(
        "SELECT A INTO :OUT FROM T WHERE :P1 - A * :P2 > :P3 + 1"
    )
    assert translated.sql == (
        "SELECT A FROM T WHERE __LU_SUB(?, __LU_MUL(A, ?)) > __LU_ADD(?, 1)"
    )
    assert [name for name, _ in translated.in_vars] == ["P1", "P2", "P3"]
