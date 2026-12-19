"""Regression tests for the 2026-12-17 bug hunt in `lu mock`: VSAM READ
PREVIOUS at start, CICS RECEIVE MAP of an unknown map, invalid ISO calendar
dates in DB2 datetime functions, SQL comments inside quoted identifiers,
DIGITS of literals/CAST/DECIMAL calls, and CRLF line-sequential datasets."""

from __future__ import annotations

import pytest

from lucille.mock.jobstream.utilities import (
    control_statements,
    line_framed,
    sort_data,
    split_records,
)
from lucille.mock.runtime.broker import BrokerRequest
from lucille.mock.runtime.cics_session import (
    RESP_INVREQ,
    RESP_NORMAL,
    CicsSession,
)
from lucille.mock.runtime.db2_functions import digits, digits_text, rewrite_syntax
from lucille.mock.runtime.db2_sqlite import (
    SQLCODE_DATETIME_INVALID,
    Db2SqliteBrokerHandler,
    Db2SqliteEngine,
    _strip_sql_comments,
)
from lucille.mock.runtime.vsam_store import (
    VsamBrokerHandler,
    VsamFileSpec,
    VsamKeySpec,
    VsamStore,
)

from .test_cics_wire_task import Wire

# -- 1: VSAM READ PREVIOUS at the start of the file --------------------------


def _vsam_store() -> VsamStore:
    store = VsamStore()
    store.define_file(VsamFileSpec("KEYS", 10, VsamKeySpec("PK", 0, 4)))
    assert store.open("KEYS", "OUTPUT").status == "00"
    assert store.write("KEYS", b"KEY1      ").status == "00"
    assert store.write("KEYS", b"KEY2      ").status == "00"
    assert store.close("KEYS").status == "00"
    return store


def test_vsam_read_previous_at_start_is_at_end() -> None:
    store = _vsam_store()
    assert store.open("KEYS", "INPUT").status == "00"
    assert store.read_previous("KEYS").status == "10"


def test_vsam_read_previous_after_first_read_is_at_end() -> None:
    store = _vsam_store()
    assert store.open("KEYS", "INPUT").status == "00"
    assert store.read_next("KEYS").record == b"KEY1      "
    assert store.read_previous("KEYS").status == "10"


def test_vsam_read_next_from_start_returns_records_in_order() -> None:
    store = _vsam_store()
    assert store.open("KEYS", "INPUT").status == "00"
    assert store.read_next("KEYS").record == b"KEY1      "
    assert store.read_next("KEYS").record == b"KEY2      "
    assert store.read_next("KEYS").status == "10"


def test_vsam_broker_read_previous_at_start_is_at_end() -> None:
    store = _vsam_store()
    handler = VsamBrokerHandler(store)
    opened = handler.handle(
        BrokerRequest(1, "VSAM", "KEYS", {"OP": "OPEN", "MODE": "INPUT"})
    )
    assert opened.status == "00"
    response = handler.handle(
        BrokerRequest(2, "VSAM", "KEYS", {"OP": "READ", "FORM": "PREVIOUS"})
    )
    assert response.status == "10"
    assert "RECORD_HEX" not in response.fields


# -- 2: CICS RECEIVE MAP of an unknown map/mapset ----------------------------


def test_cics_receive_map_of_unknown_map_is_invreq() -> None:
    session = CicsSession()
    resp, out = session.execute_command(
        "RECEIVE MAP", {"MAP": "NOSUCH", "MAPSET": "NOPE"}
    )
    assert resp == RESP_INVREQ
    assert out == {"UNKNOWN MAP": "NOPE(NOSUCH)"}


def test_cics_wire_receive_map_of_unknown_map_journals_a_problem() -> None:
    wire = Wire()
    resp = wire.command("RECEIVE", MAP="NOSUCH", MAPSET="NOPE", HANDLED="1")
    assert resp == RESP_INVREQ
    assert any("RECEIVE MAP names NOPE(NOSUCH)" in p for p in wire.journal.problems)


CICS_MAP_BMS = """\
LIST     DFHMSD TYPE=MAP,MODE=INOUT,LANG=COBOL
LISTA    DFHMDI SIZE=(24,80)
SEL1     DFHMDF POS=(5,2),LENGTH=1,ATTRB=(UNPROT)
         DFHMSD TYPE=FINAL
"""


def test_cics_explicit_wrong_mapset_does_not_fall_back_by_map_name() -> None:
    session = CicsSession()
    session.load_bms(CICS_MAP_BMS)
    for verb in ("SEND MAP", "RECEIVE MAP"):
        resp, out = session.execute_command(verb, {"MAP": "LISTA", "MAPSET": "OTHER"})
        assert resp == RESP_INVREQ
        assert out == {"UNKNOWN MAP": "OTHER(LISTA)"}
    resp, out = session.execute_command("SEND MAP", {"MAP": "LISTA"})
    assert resp == RESP_NORMAL
    assert out == {"MAP": "LISTA", "MAPSET": "LIST"}
    assert session.execute_command("SEND MAP", {"MAP": "LISTA", "MAPSET": "LIST"}) == (
        RESP_NORMAL,
        {"MAP": "LISTA", "MAPSET": "LIST"},
    )


# -- 3: invalid ISO calendar dates in DB2 datetime functions -----------------


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT YEAR('2025-13-01') INTO :X FROM SYSIBM.SYSDUMMY1",
        "SELECT DATE('2024-02-30') INTO :X FROM SYSIBM.SYSDUMMY1",
        "SELECT MONTH('0000-00-00') INTO :X FROM SYSIBM.SYSDUMMY1",
    ],
)
def test_invalid_iso_calendar_date_is_minus_181(sql: str) -> None:
    with Db2SqliteEngine() as db:
        result = db.execute_sql(sql)
        assert result.sqlcode == SQLCODE_DATETIME_INVALID


def test_invalid_iso_calendar_date_reports_sqlstate_22007() -> None:
    with Db2SqliteEngine() as db:
        response = Db2SqliteBrokerHandler(db).handle(
            BrokerRequest(
                1,
                "SQL",
                "BADDATE",
                {"SQL": "SELECT YEAR('2025-13-01') INTO :X FROM SYSIBM.SYSDUMMY1"},
            )
        )
    assert response.fields["SQLCODE"] == "-181"
    assert response.fields["SQLSTATE"] == "22007"


# -- 4: SQL comments inside double-quoted identifiers ------------------------


def test_strip_sql_comments_keeps_double_quoted_identifiers() -> None:
    assert (
        _strip_sql_comments('SELECT "A--B" INTO :X FROM T')
        == 'SELECT "A--B" INTO :X FROM T'
    )
    assert (
        _strip_sql_comments('SELECT "C/*D*/E" INTO :X FROM T')
        == 'SELECT "C/*D*/E" INTO :X FROM T'
    )
    assert _strip_sql_comments('SELECT  "A  B"  FROM  T') == 'SELECT "A  B" FROM T'
    assert _strip_sql_comments('SELECT "A""B--C" FROM T') == 'SELECT "A""B--C" FROM T'
    assert (
        _strip_sql_comments("SELECT 'A -- B' /* gone */ FROM T")
        == "SELECT 'A -- B' FROM T"
    )


def test_strip_sql_comments_ignores_quotes_inside_comments() -> None:
    assert (
        _strip_sql_comments("SELECT /* don't */ 1 -- can't\nFROM T")
        == "SELECT 1 FROM T"
    )
    assert _strip_sql_comments('SELECT /* " */ 1 -- " */\nFROM T') == "SELECT 1 FROM T"


def test_quoted_identifier_with_comment_markers_executes() -> None:
    with Db2SqliteEngine() as db:
        db.load_ddl('CREATE TABLE T ("A--B" INTEGER, "C/*D*/E" INTEGER);')
        db.seed_rows("T", [{"A--B": 5, "C/*D*/E": 7}])
        first = db.execute_sql('SELECT "A--B" INTO :X FROM T')
        assert first.sqlcode == 0, first.message
        assert first.outputs == {"X": "5"}
        second = db.execute_sql('SELECT "C/*D*/E" INTO :X FROM T')
        assert second.sqlcode == 0, second.message
        assert second.outputs == {"X": "7"}


# -- 5: DIGITS of literals, CAST and DECIMAL calls ---------------------------


@pytest.mark.parametrize(
    ("sql", "expected"),
    [
        ("SELECT DIGITS(5.00) INTO :X FROM SYSIBM.SYSDUMMY1", "500"),
        ("SELECT DIGITS(12.30) INTO :X FROM SYSIBM.SYSDUMMY1", "1230"),
        (
            "SELECT DIGITS(CAST(5 AS DECIMAL(5,0))) INTO :X FROM SYSIBM.SYSDUMMY1",
            "00005",
        ),
        (
            "SELECT DIGITS(DECIMAL(12.3,5,2)) INTO :X FROM SYSIBM.SYSDUMMY1",
            "01230",
        ),
    ],
)
def test_digits_of_literal_cast_and_decimal_keeps_precision(
    sql: str, expected: str
) -> None:
    with Db2SqliteEngine() as db:
        result = db.execute_sql(sql)
        assert result.sqlcode == 0, result.message
        assert result.outputs == {"X": expected}


def test_digits_fallback_does_not_concatenate_float_zero() -> None:
    assert digits_text(5.0) == "5"
    assert digits_text(12.3) == "123"
    assert digits_text(42) == "42"


@pytest.mark.parametrize(
    ("sql", "expected"),
    [
        (
            "SELECT DIGITS(DECIMAL(DIGITS(5.00), 5, 2)) INTO :X FROM SYSIBM.SYSDUMMY1",
            "50000",
        ),
        (
            "SELECT DIGITS(CAST(DIGITS(5.00) AS DECIMAL(6,2))) INTO :X "
            "FROM SYSIBM.SYSDUMMY1",
            "050000",
        ),
    ],
)
def test_digits_rewrites_nested_calls_in_arguments(sql: str, expected: str) -> None:
    rewritten = rewrite_syntax(sql, [])
    assert rewritten.count("__LU_DIGITS_SCALED") == 2
    with Db2SqliteEngine() as db:
        result = db.execute_sql(sql)
        assert result.sqlcode == 0, result.message
        assert result.outputs == {"X": expected}


def test_digits_handles_db2_max_precision_and_bounds_requested_precision() -> None:
    value = "1234567890123456789012345678901"
    assert digits(value, 31, 0) == value
    with pytest.raises(ValueError, match="precision/scale"):
        digits("5", 1_000_000, 0)
    assert "__LU_DIGITS_SCALED" not in rewrite_syntax(
        "SELECT DIGITS(CAST(1 AS DECIMAL(1000000,0)))", []
    )
    too_wide = "1" * 32
    assert "__LU_DIGITS_SCALED" not in rewrite_syntax(f"SELECT DIGITS({too_wide})", [])
    with Db2SqliteEngine() as db:
        result = db.execute_sql(
            "SELECT DIGITS(CAST(1 AS DECIMAL(1000000,0))) INTO :X FROM SYSIBM.SYSDUMMY1"
        )
        assert result.sqlcode == 0 and result.outputs == {"X": "1"}
        wide_lit = db.execute_sql(
            f"SELECT DIGITS({value}.) INTO :X FROM SYSIBM.SYSDUMMY1"
        )
        assert wide_lit.sqlcode == 0 and wide_lit.outputs == {"X": value}
        over_cap = db.execute_sql(
            f"SELECT DIGITS({too_wide}) INTO :X FROM SYSIBM.SYSDUMMY1"
        )
        assert over_cap.sqlcode == 0


# -- 6: CRLF line-sequential datasets ----------------------------------------


def test_crlf_lines_are_line_framed_and_split_without_cr() -> None:
    from lucille.mock.jobstream.real_data import _records_of

    data = b"AB\r\nCD\r\n"
    assert line_framed(data, 2) is True
    assert split_records(data, 2) == [b"AB\n", b"CD\n"]
    assert _records_of(b"A\r\r\nCD\r\n", 2, True) == [b"A\r\n", b"CD\n"]


def test_crlf_line_sequential_sort_uses_clean_keys() -> None:
    data = b"CCC\r\nAAA\r\nBBB\r\n"
    out = sort_data(data, control_statements(["  SORT FIELDS=(1,3,CH,A)"]), 3)
    assert out == b"AAA\nBBB\nCCC\n"
