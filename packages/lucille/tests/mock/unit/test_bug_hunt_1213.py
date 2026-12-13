"""Regression tests for the `lu mock` findings of the 2026-12-13 bug hunt:
HIGH-VALUES in EBCDIC order (real SQL, the CICS file store, DL/I), division
by zero, WITH DEFAULT dates, exact ROUND, TIME() and the other missing Db2
functions and clauses, multi-row FETCH, CICS REQID browses and the note on
a real indexed file's key order."""

from __future__ import annotations

from pathlib import Path

import pytest

from lucille.defs.api import parse_dbd
from lucille.mock.cli.commands.run import indexed_fixture_notes
from lucille.mock.runtime.cics_session import CicsSession
from lucille.mock.runtime.db2_sqlite import Db2SqliteEngine, validate_db2_sql
from lucille.mock.runtime.dli_store import DliDatabase, DliPcb
from lucille.mock.runtime.vsam_store import (
    VsamFileSpec,
    VsamKeySpec,
    VsamStore,
    ebcdic_order,
)

DDL = """
CREATE TABLE ACCT
  (ACCT_ID   CHAR(4)       NOT NULL,
   BAL       DECIMAL(9,3),
   CNT       INTEGER,
   OPENED    DATE          NOT NULL WITH DEFAULT,
   LAST_TS   TIMESTAMP,
   NM        VARCHAR(10),
   PRIMARY KEY (ACCT_ID));
"""


@pytest.fixture
def engine() -> Db2SqliteEngine:
    db = Db2SqliteEngine(current_date="2026-01-15")
    db.load_ddl(DDL)
    db.seed_rows(
        "ACCT",
        [
            {
                "ACCT_ID": "0001",
                "BAL": 2.675,
                "CNT": 0,
                "OPENED": "2025-12-31",
                "LAST_TS": "2026-01-01-10.20.30.000000",
                "NM": "ALICE",
            },
            {"ACCT_ID": "0002", "BAL": 1.005, "CNT": 4, "OPENED": "2025-11-30"},
            {"ACCT_ID": "A001", "BAL": 0.5, "CNT": 1, "OPENED": "2025-10-01"},
        ],
    )
    return db


def _one(engine: Db2SqliteEngine, sql: str, **host: object) -> tuple[int, object]:
    result = engine.execute_sql(sql, host)
    return result.sqlcode, result.outputs.get("X")


def test_low_to_high_values_range_finds_every_row(engine: Db2SqliteEngine) -> None:
    code, count = _one(
        engine,
        "SELECT COUNT(*) INTO :X FROM ACCT WHERE ACCT_ID BETWEEN :LO AND :HI",
        LO="\x00" * 4,
        HI="\xff" * 4,
    )
    assert (code, count) == (0, "3")


@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE ACCT SET CNT = 100 / CNT WHERE ACCT_ID = '0001'",
        "SELECT BAL / CNT INTO :X FROM ACCT WHERE ACCT_ID = '0001'",
        "SELECT COUNT(*) INTO :X FROM ACCT WHERE BAL / CNT > 0",
    ],
)
def test_division_by_zero_is_sqlcode_802(engine: Db2SqliteEngine, sql: str) -> None:
    assert _one(engine, sql)[0] == -802
    assert _one(engine, "SELECT CNT INTO :X FROM ACCT WHERE ACCT_ID = '0001'") == (
        0,
        "0",
    )


def test_with_default_date_is_the_current_date(engine: Db2SqliteEngine) -> None:
    sql = "INSERT INTO ACCT (ACCT_ID, BAL, CNT) VALUES ('0003', 0, 0)"
    assert _one(engine, sql)[0] == 0
    found = _one(engine, "SELECT OPENED INTO :X FROM ACCT WHERE ACCT_ID = '0003'")
    assert found == (0, "2026-01-15")


@pytest.mark.parametrize(
    ("sql", "want"),
    [
        ("SELECT ROUND(BAL, 2) INTO :X FROM ACCT WHERE ACCT_ID = '0001'", "2.68"),
        ("SELECT ROUND(BAL, 2) INTO :X FROM ACCT WHERE ACCT_ID = '0002'", "1.01"),
        ("SELECT TRUNCATE(BAL, 2) INTO :X FROM ACCT WHERE ACCT_ID = '0001'", "2.67"),
        ("SELECT TIME(LAST_TS) INTO :X FROM ACCT WHERE ACCT_ID = '0001'", "10.20.30"),
        ("SELECT HOUR(LAST_TS) INTO :X FROM ACCT WHERE ACCT_ID = '0001'", "10"),
        ("SELECT MINUTE(LAST_TS) INTO :X FROM ACCT WHERE ACCT_ID = '0001'", "20"),
        ("SELECT DAYOFWEEK(LAST_TS) INTO :X FROM ACCT WHERE ACCT_ID = '0001'", "5"),
        (
            "SELECT LAST_DAY(OPENED) INTO :X FROM ACCT WHERE ACCT_ID = '0002'",
            "2025-11-30",
        ),
        ("SELECT POSSTR(NM, 'IC') INTO :X FROM ACCT WHERE ACCT_ID = '0001'", "3"),
        ("SELECT TRANSLATE('abc') INTO :X FROM ACCT WHERE ACCT_ID = '0001'", "ABC"),
        (
            "SELECT TRANSLATE(NM, 'xy', 'AL') INTO :X FROM ACCT WHERE ACCT_ID = '0001'",
            "xyICE",
        ),
        ("SELECT HEX(ACCT_ID) INTO :X FROM ACCT WHERE ACCT_ID = '0001'", "F0F0F0F1"),
        (
            "SELECT VARCHAR_FORMAT(LAST_TS, 'YYYY-MM-DD HH24:MI') INTO :X "
            "FROM ACCT WHERE ACCT_ID = '0001'",
            "2026-01-01 10:20",
        ),
        (
            "SELECT CAST('12.345' AS DECIMAL(5,2)) INTO :X FROM ACCT "
            "WHERE ACCT_ID = '0001'",
            "12.34",
        ),
        (  # CodeRabbit on PR 154: an operand with parentheses of its own
            "SELECT CAST(TRUNCATE(12.345, 3) AS DECIMAL(5,2)) INTO :X FROM ACCT "
            "WHERE ACCT_ID = '0001'",
            "12.34",
        ),
        (
            "SELECT NM INTO :X FROM ACCT WHERE ACCT_ID = '0001' "
            "WITH CS KEEP UPDATE LOCKS",
            "ALICE",
        ),
        ("SELECT NM INTO :X FROM ACCT WHERE ACCT_ID = '0001' QUERYNO 5", "ALICE"),
        (
            "SELECT NM INTO :X FROM ACCT WHERE ACCT_ID = '0001' SKIP LOCKED DATA",
            "ALICE",
        ),
    ],
)
def test_db2_functions_and_clauses(
    engine: Db2SqliteEngine, sql: str, want: str
) -> None:
    assert _one(engine, sql) == (0, want)


def test_rowset_fetch_is_refused_as_such() -> None:
    issue = validate_db2_sql("FETCH NEXT ROWSET FROM C2 FOR 2 ROWS INTO :ARR")
    assert issue is not None
    assert "multi-row FETCH" in issue.reason
    assert validate_db2_sql("FETCH C1 INTO :ROWSET-COUNT") is None


# -- the CICS file store and DL/I ----------------------------------------------


def _users() -> CicsSession:
    store = VsamStore()
    store.define_file(VsamFileSpec("USERS", 8, VsamKeySpec("PRIMARY", 0, 5)))
    store.stage_records("USERS", [b"ALICExxx", b"BOB  yyy", b"CAROLzzz"])
    session = CicsSession()
    session.vsam_store = store
    return session


def test_low_and_high_values_keep_their_place_in_ebcdic_order() -> None:
    assert ebcdic_order(b"B\x00\x00\x00\x00") < ebcdic_order(b"BOB  ")
    assert ebcdic_order(b"B\xff\xff\xff\xff") > ebcdic_order(b"BOB  ")
    session = _users()
    session.execute_command(
        "STARTBR", {"FILE": "USERS", "RIDFLD": "B\x00\x00\x00\x00", "GTEQ": "1"}
    )
    assert session.execute_command("READNEXT", {"FILE": "USERS"})[1]["INTO"][:3] == (
        "BOB"
    )


def test_two_browses_of_one_file_by_reqid() -> None:
    session = _users()
    start = {"FILE": "USERS", "RIDFLD": "     ", "GTEQ": "1"}
    assert session.execute_command("STARTBR", {**start, "REQID": "1"})[0] == 0
    assert session.execute_command("STARTBR", {**start, "REQID": "2"})[0] == 0
    assert session.execute_command("STARTBR", {**start, "REQID": "2"})[0] == 16
    one = {"FILE": "USERS", "REQID": "1"}
    two = {"FILE": "USERS", "REQID": "2"}
    assert session.execute_command("READNEXT", one)[1]["INTO"][:5] == "ALICE"
    assert session.execute_command("READNEXT", one)[1]["INTO"][:5] == "BOB  "
    assert session.execute_command("READNEXT", two)[1]["INTO"][:5] == "ALICE"
    assert session.execute_command("ENDBR", one)[0] == 0
    assert session.execute_command("ENDBR", two)[0] == 0


EXAMPLE = Path(__file__).parents[3] / "examples" / "mock" / "ims-screens"


def test_dli_qualification_with_low_or_high_values() -> None:
    report = parse_dbd((EXAMPLE / "dbd" / "ACCTDB.dbd").read_text())
    database = DliDatabase.from_dbd(report.databases[0])
    extra = b"ACCOUNT A00001ZED" + b" " * 28 + b"555-0199    000000000\n"
    lines = (EXAMPLE / "data" / "acctdb.txt").read_bytes() + extra
    assert database.load_segments(lines.split(b"\n")) == []
    for ssa in (
        b"ACCOUNT (ACCTNO  >=A\x00\x00\x00\x00\x00)",
        b"ACCOUNT (ACCTNO  <=1\xff\xff\xff\xff\xff)",
    ):
        found = DliPcb(database, "A").call("GU", b"", [ssa])
        assert found.status.strip() == "", ssa
        assert bytes(found.io_area[:6]) == b"A00001"


# -- a real indexed file's key order --------------------------------------------


class _Key:
    offset, length = 0, 4


class _Layout:
    record_length = 8
    keys = (_Key(),)


def test_real_indexed_file_notes_ascii_key_order(tmp_path: Path) -> None:
    data = tmp_path / "mixed.dat"
    data.write_bytes(b"1001xxxxA001yyyy")
    notes = indexed_fixture_notes(
        {(1, "IXF"): (data, "ut-files/IXF")}, {"IXF": _Layout()}
    )
    assert any("ASCII key order" in n and "'1001'" in n for n in notes)
    data.write_bytes(b"1001xxxx2001yyyy")
    assert indexed_fixture_notes({(1, "IXF"): (data, "x")}, {"IXF": _Layout()}) == []


def test_a_binary_key_with_low_values_inside_keeps_its_byte_order() -> None:
    # CodeRabbit on PR 154: LOW-VALUES inside a key made a binary key text;
    # only a trailing run of them is read as a generic start (a key's type
    # is not known, so b"A\x00" still reads as text)
    assert ebcdic_order(b"A\x00B") == b"A\x00B"
    assert ebcdic_order(b"A\x00B") < ebcdic_order(b"\x80\x00\x00")
    assert ebcdic_order(b"\x00A") == b"\x00A"  # LOW-VALUES before text: binary
    assert ebcdic_order(b"B\xff\xff") > ebcdic_order(b"BOB")  # trailing fill


def test_nested_non_decimal_casts_are_rewritten_once() -> None:
    from lucille.mock.runtime.db2_functions import rewrite_syntax

    sql = "X"
    for _ in range(25):
        sql = f"CAST({sql} AS INTEGER)"
    assert rewrite_syntax(sql, []) == sql  # 2**25 passes before the fix
    mixed = "CAST(CAST(A AS INTEGER) AS DECIMAL(5,2)) + CAST(B AS DECIMAL(3))"
    assert rewrite_syntax(mixed, []) == (
        "DECIMAL(CAST(A AS INTEGER), 5, 2) + DECIMAL(B, 3, 0)"
    )
