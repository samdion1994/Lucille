"""Regression tests for the `lu mock` findings of the 2026-12-08 bug hunt:
USE REAL SQL (dates, functions, -304, SQLWARN1, DIGITS, FOR UPDATE OF,
SYSDUMMY1, SET :hv) and screens (XCTL PGMIDERR, READQ LENGERR,
skip-sequential READNEXT, DELETE GENERIC)."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from lucille.mock.analysis.io_copy import item_shape
from lucille.mock.runtime.broker import BrokerRequest
from lucille.mock.runtime.cics_session import (
    RESP_LENGERR,
    RESP_NORMAL,
    RESP_NOTFND,
    RESP_PGMIDERR,
    CicsSession,
)
from lucille.mock.runtime.db2_sqlite import (
    Db2SqliteBrokerHandler,
    Db2SqliteEngine,
    validate_db2_sql,
)
from lucille.mock.runtime.vsam_store import VsamFileSpec, VsamKeySpec, VsamStore
from lucille.mock.splicer.broker_splice import broker_dispatch_lines

from .test_cics_wire_task import Wire

DDL = """
CREATE TABLE T (
  ID CHAR(4) NOT NULL,
  D DATE,
  AMT DECIMAL(9,2),
  BAL DECIMAL(9,2),
  NAME VARCHAR(20),
  PRIMARY KEY (ID)
);
"""


@pytest.fixture
def engine() -> Db2SqliteEngine:
    db = Db2SqliteEngine(current_date="2026-01-15")
    db.load_ddl(DDL)
    db.seed_rows(
        "T",
        [{"ID": "A", "D": "2026-01-31", "AMT": 5, "BAL": 250, "NAME": "ALEXANDRA S"}],
    )
    return db


def _one(engine: Db2SqliteEngine, sql: str, **host: object) -> str:
    result = engine.execute_sql(sql, host)
    assert result.sqlcode == 0, result.message
    (value,) = result.outputs.values()
    return value


# -- 1: labeled durations -----------------------------------------------------


@pytest.mark.parametrize(
    ("sql", "expected"),
    [
        ("SELECT CURRENT DATE - 30 DAYS INTO :X FROM SYSIBM.SYSDUMMY1", "2025-12-16"),
        ("SELECT D + 1 DAY INTO :X FROM T", "2026-02-01"),
        ("SELECT D + 1 MONTH INTO :X FROM T", "2026-02-28"),
        ("SELECT D + 1 MONTH - 2 DAYS INTO :X FROM T", "2026-02-26"),
        ("SELECT D - 1 YEAR INTO :X FROM T", "2025-01-31"),
    ],
)
def test_labeled_durations_are_date_arithmetic(
    engine: Db2SqliteEngine, sql: str, expected: str
) -> None:
    assert _one(engine, sql) == expected


def test_a_duration_in_a_where_clause_and_on_a_host_variable(
    engine: Db2SqliteEngine,
) -> None:
    sql = "SELECT COUNT(*) INTO :N FROM T WHERE D > CURRENT DATE - 30 DAYS"
    assert _one(engine, sql) == "1"
    sql = "SELECT ID INTO :X FROM T WHERE D = :HD - 1 DAY"
    assert _one(engine, sql, HD="2026-02-01") == "A   "  # CHAR(4) comes back padded


# -- 2: -304 when a number does not fit its host variable ---------------------


def test_a_number_too_big_for_its_host_variable_is_minus_304(
    engine: Db2SqliteEngine,
) -> None:
    result = engine.execute_sql(
        "SELECT BAL * 100 INTO :WS-SMALL FROM T", {}, {"WS-SMALL": ("N", 3, 0)}
    )
    assert result.sqlcode == -304 and result.outputs == {}
    fits = engine.execute_sql(
        "SELECT BAL INTO :WS-SMALL FROM T", {}, {"WS-SMALL": ("N", 3, 0)}
    )
    assert fits.sqlcode == 0 and fits.outputs == {"WS-SMALL": "250"}


# -- 6: DB2 functions ---------------------------------------------------------


@pytest.mark.parametrize(
    ("sql", "expected"),
    [
        ("SELECT YEAR(D) INTO :X FROM T", "2026"),
        ("SELECT MONTH(D) INTO :X FROM T", "1"),
        ("SELECT DAY(D) INTO :X FROM T", "31"),
        ("SELECT DAYS(D) - DAYS('2026-01-01') INTO :X FROM T", "30"),
        (
            "SELECT TIMESTAMP('2026-01-01-10.00.00.000000') INTO :X FROM T",
            "2026-01-01-10.00.00.000000",
        ),
        (
            "SELECT DECIMAL(AMT, 9, 2) INTO :X FROM T",
            "5.00",
        ),  # scale kept (bug hunt 1214)
        ("SELECT CHAR(D, ISO) INTO :X FROM T", "2026-01-31"),
        ("SELECT CHAR(D, USA) INTO :X FROM T", "01/31/2026"),
        ("SELECT ID CONCAT 'X' INTO :X FROM T", "A   X"),  # CHAR(4) is padded
    ],
)
def test_common_db2_functions(engine: Db2SqliteEngine, sql: str, expected: str) -> None:
    assert _one(engine, sql) == expected


# -- 7: FOR UPDATE OF ---------------------------------------------------------


def test_a_cursor_for_update_of_opens(engine: Db2SqliteEngine) -> None:
    engine.execute_sql("DECLARE C1 CURSOR FOR SELECT ID FROM T FOR UPDATE OF AMT")
    assert engine.execute_sql("OPEN C1").sqlcode == 0
    assert engine.execute_sql("FETCH C1 INTO :X").outputs == {"X": "A   "}


# -- 8: truncation indicator and SQLWARN1 -------------------------------------


def test_a_string_cut_to_fit_sets_its_indicator_and_sqlwarn1(
    engine: Db2SqliteEngine,
) -> None:
    result = engine.execute_sql(
        "SELECT NAME INTO :WS-SHORT :WS-IND FROM T", {}, {"WS-SHORT": ("X", 5)}
    )
    assert result.sqlcode == 0
    assert result.indicators == {"WS-IND": 11}
    assert result.sqlwarn1 == "W"
    handler = Db2SqliteBrokerHandler(engine)
    answer = handler.handle(
        BrokerRequest(
            1,
            "SQL",
            "SELECT NAME INTO :WS-SHORT :WS-IND FROM T",
            {"__SHAPES": "WS-SHORT:X:5"},
        )
    )
    assert answer.fields["SQLWARN1"] == "W" and answer.fields["WS-IND"] == "11"


# -- 9: DIGITS pads to the precision ------------------------------------------


def test_digits_pads_to_the_precision(engine: Db2SqliteEngine) -> None:
    result = engine.execute_sql(
        "SELECT DIGITS(:WS-NUM) INTO :X FROM T",
        {"WS-NUM": 42},
        {"WS-NUM": ("N", 5, 0)},
    )
    assert result.outputs == {"X": "00042"}
    assert _one(engine, "SELECT DIGITS(AMT) INTO :X FROM T") == "000000500"


# -- 11: SYSDUMMY1 and SET :hv ------------------------------------------------


def test_sysdummy1_is_there_and_set_assigns(engine: Db2SqliteEngine) -> None:
    assert _one(engine, "SELECT IBMREQD INTO :X FROM SYSIBM.SYSDUMMY1") == "Y"
    assert validate_db2_sql("SET :WS-DATE = CURRENT DATE") is None
    assert _one(engine, "SET :WS-DATE = CURRENT DATE") == "2026-01-15"
    assert validate_db2_sql("SET CURRENT SQLID = 'X'") is not None


def test_the_parser_keeps_the_space_before_a_host_variable() -> None:
    from lucille.cobol.api import parse_cobol

    source = (
        "       IDENTIFICATION DIVISION.\n       PROGRAM-ID. P.\n"
        "       PROCEDURE DIVISION.\n"
        "           EXEC SQL SET :WS-DATE = CURRENT DATE END-EXEC\n"
        "           EXEC SQL SELECT A INTO :X:I FROM T WHERE C=:Z END-EXEC\n"
        "           GOBACK.\n"
    )
    found: list[str] = []

    def walk(node: object) -> None:
        if hasattr(node, "sql_text"):
            found.append(node.sql_text)
        for child in getattr(node, "children", []) or []:
            walk(child)

    walk(parse_cobol(source).ast)
    assert "SET :WS-DATE = CURRENT DATE" in found
    assert "SELECT A INTO :X:I FROM T WHERE C =:Z" in found


# -- the splice sends each host variable's room -------------------------------


def test_the_splice_sends_shapes_and_the_layout_reads_them() -> None:
    pic = SimpleNamespace
    assert item_shape(pic(picture_clause=pic(pattern="S9(3)V99"))) == ("N", 3, 2)
    assert item_shape(pic(picture_clause=pic(pattern="X(5)"))) == ("X", 5)
    assert item_shape(pic(picture_clause=pic(pattern="ZZ9.99"))) is None
    lines = broker_dispatch_lines(
        "SQL",
        "SELECT A INTO :WS-SMALL FROM T",
        out_fields=["WS-SMALL"],
        shapes={"WS-SMALL": ("N", 3, 0)},
    )
    assert any("__SHAPES=WS-SMALL:N:3:0" in line for line in lines)


# -- 3, 4, 5, 10: screens -----------------------------------------------------


def test_xctl_to_an_unknown_program_is_pgmiderr() -> None:
    wire = Wire(program_known=lambda name: name == "KNOWN")
    assert wire.command("XCTL", PROGRAM="NOSUCH", RESP="1", HANDLED="1") == (
        RESP_PGMIDERR
    )
    assert wire.session.pending_transition is None
    assert wire.command("XCTL", PROGRAM="KNOWN") == RESP_NORMAL


@pytest.mark.parametrize("kind", ["TS", "TD"])
def test_readq_into_a_short_area_is_lengerr(kind: str) -> None:
    wire = Wire()
    wire.put("FROM", b"0123456789")
    assert wire.command("WRITEQ", QUEUE="Q", **{kind: "1"}) == RESP_NORMAL
    extra = {"ITEM": "1"} if kind == "TS" else {}
    resp = wire.command(
        "READQ", QUEUE="Q", LENGTH="4", HANDLED="1", **extra, **{kind: "1"}
    )
    assert resp == RESP_LENGERR
    assert wire.get("INTO") == b"0123"
    assert wire.number("LENGTH") == 10


def _people() -> Wire:
    store = VsamStore()
    store.define_file(VsamFileSpec("USERS", 8, VsamKeySpec("PRIMARY", 0, 5)))
    store.stage_records(
        "USERS", [b"ALICE111", b"BOB  222", b"CAROL333", b"CARL 444", b"DAVE 555"]
    )
    return Wire(CicsSession(vsam_store=store))


def test_readnext_follows_a_ridfld_the_program_changed() -> None:
    wire = _people()
    wire.put("RIDFLD", b"ALICE")
    assert wire.command("STARTBR", FILE="USERS", HANDLED="1") == RESP_NORMAL
    assert wire.command("READNEXT", FILE="USERS", HANDLED="1") == RESP_NORMAL
    assert wire.get("INTO") == b"ALICE111"
    wire.put("RIDFLD", b"DAVE ")
    assert wire.command("READNEXT", FILE="USERS", HANDLED="1") == RESP_NORMAL
    assert wire.get("INTO") == b"DAVE 555"
    # unchanged RIDFLD: the browse goes on
    wire.put("RIDFLD", b"ALICE")
    wire = _people()
    wire.put("RIDFLD", b"ALICE")
    wire.command("STARTBR", FILE="USERS", HANDLED="1")
    wire.command("READNEXT", FILE="USERS", HANDLED="1")
    assert wire.command("READNEXT", FILE="USERS", HANDLED="1") == RESP_NORMAL
    assert wire.get("INTO") == b"BOB  222"


def test_delete_generic_deletes_every_record_of_the_generic_key() -> None:
    wire = _people()
    wire.put("RIDFLD", b"C    ")
    resp = wire.command(
        "DELETE", FILE="USERS", KEYLENGTH="1", GENERIC="1", HANDLED="1", NUMREC="1"
    )
    assert resp == RESP_NORMAL
    assert wire.number("NUMREC") == 2
    wire.put("RIDFLD", b"CAROL")
    assert wire.command("READ", FILE="USERS", HANDLED="1") == RESP_NOTFND
    wire.put("RIDFLD", b"Z    ")
    resp = wire.command("DELETE", FILE="USERS", KEYLENGTH="1", GENERIC="1", HANDLED="1")
    assert resp == RESP_NOTFND


# -- review of PR 138 ---------------------------------------------------------


def test_delete_generic_leaves_the_programs_browse_in_place() -> None:
    wire = _people()
    wire.put("RIDFLD", b"ALICE")
    wire.command("STARTBR", FILE="USERS", HANDLED="1")
    wire.command("READNEXT", FILE="USERS", HANDLED="1")
    wire.put("RIDFLD", b"C    ")
    wire.command("DELETE", FILE="USERS", KEYLENGTH="1", GENERIC="1", HANDLED="1")
    wire.put("RIDFLD", b"ALICE")  # as the READNEXT left it: no reposition
    assert wire.command("READNEXT", FILE="USERS", HANDLED="1") == RESP_NORMAL
    assert wire.get("INTO") == b"BOB  222"


def test_a_ridfld_differing_only_in_a_nul_byte_has_moved() -> None:
    session = CicsSession()
    session._browse_key["B"] = b"A "
    assert session._moved("B", b"A\x00")
    assert not session._moved("B", b"A")


@pytest.mark.parametrize(
    ("sql", "sqlcode", "outputs"),
    [
        ("SELECT DECIMAL(1234, 3, 0) INTO :X FROM T", -406, {}),
        ("SELECT DECIMAL(123, 3, 0) INTO :X FROM T", 0, {"X": "123"}),
        ("SELECT DATE ('2026-01-01') + 1 DAY INTO :X FROM T", 0, {"X": "2026-01-02"}),
    ],
)
def test_decimal_precision_and_a_spaced_function_duration(
    engine: Db2SqliteEngine, sql: str, sqlcode: int, outputs: dict[str, str]
) -> None:
    result = engine.execute_sql(sql, {})
    assert (result.sqlcode, result.outputs) == (sqlcode, outputs)


def test_an_infinite_value_does_not_fit_a_numeric_host_variable(
    engine: Db2SqliteEngine,
) -> None:
    result = engine.execute_sql("SELECT 1e999 INTO :N FROM T", {}, {"N": ("N", 5, 0)})
    assert result.sqlcode == -304


def test_digits_takes_the_qualified_columns_precision() -> None:
    db = Db2SqliteEngine(current_date="2026-01-15")
    db.load_ddl("CREATE TABLE T1 (C DECIMAL(5,0));\nCREATE TABLE T2 (C DECIMAL(9,2));")
    db.seed_rows("T1", [{"C": 42}])
    assert _one(db, "SELECT DIGITS(T1.C) INTO :X FROM T1") == "00042"
    # the bare name is either table's: no precision is guessed
    assert _one(db, "SELECT DIGITS(C) INTO :X FROM T1") == "42"


def test_a_numeric_item_with_88_conditions_keeps_its_shape() -> None:
    from lucille.mock.analysis.io_copy import _collect_shapes

    flag = SimpleNamespace(
        name="WS-FLAG",
        level=5,
        picture_clause=SimpleNamespace(pattern="9(3)"),
        children=[SimpleNamespace(name="FLAG-ON", level=88, children=[])],
    )
    shapes: dict[str, tuple[object, ...]] = {}
    _collect_shapes(flag, shapes)
    assert shapes == {"WS-FLAG": ("N", 3, 0)}


def test_a_qualified_varchar_keeps_its_own_room(engine: Db2SqliteEngine) -> None:
    # review of PR 138: A.V and B.V of other sizes lost both rooms with the
    # bare name V, so a cut value set no indicator.
    lines = broker_dispatch_lines(
        "SQL",
        "SELECT NAME INTO :A.V :I FROM T",
        out_fields=["A.V"],
        shapes={"A.V": ("X", 3), "B.V": ("X", 8)},
    )
    assert any("__SHAPES=A.V:X:3" in line for line in lines)
    result = engine.execute_sql(
        "SELECT NAME INTO :A.V :I FROM T", {}, {"A.V": ("X", 3)}
    )
    assert result.indicators.get("I", 0) > 0 and result.sqlwarn1 == "W"


def test_the_layout_keeps_qualified_varchar_rooms_when_bare_names_clash() -> None:
    from lucille.mock.analysis.io_copy import data_layout

    def item(name: str, level: int, pic: str | None = None, children=()):
        clause = SimpleNamespace(pattern=pic) if pic else None
        return SimpleNamespace(
            name=name, level=level, picture_clause=clause, children=list(children)
        )

    def record(top: str, text: str, size: int) -> SimpleNamespace:
        varchar = item(
            "V",
            5,
            children=[item(f"{top}-LEN", 49, "S9(4)"), item(text, 49, f"X({size})")],
        )
        return item(top, 1, children=[varchar])

    section = SimpleNamespace(
        children=[record("A", "A-TEXT", 3), record("B", "B-TEXT", 8)]
    )
    data = SimpleNamespace(sections=[section], children=[section])
    program = SimpleNamespace(get_division=lambda name: data)
    shapes = data_layout(program).shapes
    assert shapes["A.V"] == ("X", 3) and shapes["B.V"] == ("X", 8)
    assert "V" not in shapes
