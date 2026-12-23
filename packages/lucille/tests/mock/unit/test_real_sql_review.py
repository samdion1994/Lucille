"""The DB2 emulator, the broker and the `USE REAL SQL` splice: what the
review of phases 2 to 4 found (PR 86, fourth round)."""

from __future__ import annotations

import sys
import threading

import pytest

from lucille.mock.runtime.broker import (
    BrokerRequest,
    BrokerResponse,
    decode_value,
    parse_request,
    run_brokered_process,
)
from lucille.mock.runtime.db2_sqlite import (
    SQLCODE_NOT_FOUND,
    SQLCODE_NULL_WITHOUT_INDICATOR,
    SQLCODE_OK,
    Db2SqliteBrokerHandler,
    Db2SqliteEngine,
    UnsupportedDdl,
    declared_cursors,
    translate_db2_sql,
    validate_db2_sql,
)
from lucille.mock.splicer.broker_splice import broker_dispatch_lines

DDL = """\
CREATE TABLE BANK.ACCOUNT (
    ACCT_ID CHAR(4) NOT NULL,
    CUST_NAME VARCHAR(20) NOT NULL,
    BIG DECIMAL(17,0),
    NOTE VARCHAR(30),
    OPENED DATE NOT NULL WITH DEFAULT CURRENT DATE,
    STAMP TIMESTAMP NOT NULL WITH DEFAULT CURRENT TIMESTAMP,
    PRIMARY KEY (ACCT_ID)
);
"""


@pytest.fixture
def engine():
    eng = Db2SqliteEngine(current_date="20260704")
    eng.load_ddl(DDL)
    yield eng
    eng.close()


def _insert(engine, acct, name, **more):
    row = {"ACCT_ID": acct, "CUST_NAME": name, **more}
    engine.seed_rows("BANK.ACCOUNT", [row])


# -- the emulator -------------------------------------------------------------


def test_fetch_reports_one_row_and_none_at_end(engine):
    _insert(engine, "0001", "ALICE")
    engine.execute_sql("DECLARE C1 CURSOR FOR SELECT ACCT_ID FROM BANK.ACCOUNT")
    engine.execute_sql("OPEN C1")
    first = engine.execute_sql("FETCH C1 INTO :WS-ID")
    assert (first.sqlcode, first.sqlerrd3) == (SQLCODE_OK, 1)
    end = engine.execute_sql("FETCH C1 INTO :WS-ID")
    assert (end.sqlcode, end.sqlerrd3) == (SQLCODE_NOT_FOUND, 0)


def test_null_needs_an_indicator_and_leaves_the_host_variable(engine):
    _insert(engine, "0001", "ALICE", NOTE=None)
    bare = engine.execute_sql(
        "SELECT NOTE INTO :WS-NOTE FROM BANK.ACCOUNT WHERE ACCT_ID = '0001'"
    )
    assert bare.sqlcode == SQLCODE_NULL_WITHOUT_INDICATOR
    assert bare.outputs == {}
    held = engine.execute_sql(
        "SELECT NOTE INTO :WS-NOTE :WS-IND FROM BANK.ACCOUNT WHERE ACCT_ID = '0001'"
    )
    assert held.sqlcode == SQLCODE_OK
    assert held.indicators == {"WS-IND": -1}
    assert "WS-NOTE" not in held.outputs

    engine.execute_sql("DECLARE C2 CURSOR FOR SELECT NOTE FROM BANK.ACCOUNT")
    engine.execute_sql("OPEN C2")
    fetched = engine.execute_sql("FETCH C2 INTO :WS-NOTE")
    assert fetched.sqlcode == SQLCODE_NULL_WITHOUT_INDICATOR


def test_into_inside_a_literal_is_not_the_clause(engine):
    _insert(engine, "0001", "ALICE")
    translated = translate_db2_sql(
        "SELECT 'A INTO B' INTO :X FROM BANK.ACCOUNT", engine.schema_map
    )
    assert translated.out_vars == (("X", None),)
    assert "'A INTO B'" in translated.sql
    result = engine.execute_sql("SELECT 'A INTO B' INTO :X FROM BANK.ACCOUNT")
    assert result.outputs == {"X": "A INTO B"}
    # The parser's statement text joins INTO to the colon.
    joined = engine.execute_sql("SELECT CUST_NAME INTO:X FROM BANK.ACCOUNT")
    assert joined.outputs == {"X": "ALICE"}


def test_whitespace_inside_a_literal_is_kept(engine):
    _insert(engine, "0001", "ALICE", NOTE="A  B")
    found = engine.execute_sql(
        "SELECT ACCT_ID   INTO :X FROM BANK.ACCOUNT -- which\n WHERE NOTE = 'A  B'"
    )
    assert found.outputs == {"X": "0001"}
    assert "'A  B'" in translate_db2_sql("UPDATE T SET N = 'A  B'  WHERE K = 1").sql


def test_large_fixed_point_values_stay_exact(engine):
    _insert(engine, "0001", "ALICE", BIG="9007199254740993")
    read = engine.execute_sql("SELECT BIG INTO :X FROM BANK.ACCOUNT")
    assert read.outputs == {"X": "9007199254740993"}
    # A number the handler binds from a marked field is exact too.
    handler = Db2SqliteBrokerHandler(engine)
    response = handler.handle(
        BrokerRequest(
            seq=1,
            category="SQL",
            key="SELECT ACCT_ID INTO :ID FROM BANK.ACCOUNT WHERE BIG = :WS-BIG",
            fields={"WS-BIG#N": "9007199254740993.000000000", "__CASE": "001"},
        )
    )
    assert response.fields["ID"] == "0001"


@pytest.mark.parametrize("column", ["DECIMAL(31,0)", "DECIMAL(17,2)"])
def test_a_decimal_sqlite_cannot_keep_exactly_is_refused(column):
    eng = Db2SqliteEngine()
    try:
        with pytest.raises(UnsupportedDdl, match="cannot be kept exactly"):
            eng.load_ddl(f"CREATE TABLE T (A {column});")
    finally:
        eng.close()


def test_partial_rollback_is_refused_and_plain_rollback_is_not():
    issue = validate_db2_sql("ROLLBACK TO SAVEPOINT S")
    assert issue is not None and "ROLLBACK TO SAVEPOINT" in issue.reason
    assert validate_db2_sql("ROLLBACK WORK TO SAVEPOINT S") is not None
    assert validate_db2_sql("ROLLBACK") is None
    assert validate_db2_sql("ROLLBACK WORK") is None


def test_date_and_timestamp_defaults_come_from_the_clock(engine):
    engine.execute_sql(
        "INSERT INTO BANK.ACCOUNT (ACCT_ID, CUST_NAME) VALUES ('0009', 'NEW')"
    )
    row = engine.dump_table("BANK.ACCOUNT")[0]
    assert row["OPENED"] == "2026-07-04"
    assert row["STAMP"].startswith("2026-07-04-00.00.00")


def test_every_table_gets_its_own_sqlite_name():
    eng = Db2SqliteEngine()
    try:
        eng.load_ddl(
            "CREATE TABLE BANK.ACCOUNT (K CHAR(1));"
            "CREATE TABLE AUDIT.ACCOUNT (K CHAR(1));"
            "CREATE TABLE AUDIT__ACCOUNT (K CHAR(1));"
        )
        names = [
            eng.schema_map[name]
            for name in ("BANK.ACCOUNT", "AUDIT.ACCOUNT", "AUDIT__ACCOUNT")
        ]
        assert len(set(names)) == 3
        eng.execute_sql("INSERT INTO AUDIT.ACCOUNT (K) VALUES ('A')")
        eng.execute_sql("INSERT INTO AUDIT__ACCOUNT (K) VALUES ('B')")
        assert eng.dump_table("AUDIT.ACCOUNT") == [{"K": "A"}]
        assert eng.dump_table("AUDIT__ACCOUNT") == [{"K": "B"}]
        assert eng.dump_table("BANK.ACCOUNT") == []
    finally:
        eng.close()


def test_handler_sends_sqlstate_with_the_code(engine):
    handler = Db2SqliteBrokerHandler(engine)
    response = handler.handle(
        BrokerRequest(seq=1, category="SQL", key="SELECT K INTO :X FROM BANK.ACCOUNT")
    )
    assert response.fields["SQLCODE"] == "-206"
    assert response.fields["SQLSTATE"] == "42703"
    none = handler.handle(
        BrokerRequest(
            seq=2, category="SQL", key="SELECT ACCT_ID INTO :X FROM BANK.ACCOUNT"
        )
    )
    assert (none.fields["SQLCODE"], none.fields["SQLSTATE"]) == ("100", "02000")


def test_cursor_declarations_are_read_from_the_program():
    lines = [
        "       EXEC SQL DECLARE C1 CURSOR FOR",
        "           SELECT A FROM T WHERE K = :WS-K",
        "       END-EXEC.",
        "* EXEC SQL DECLARE GONE CURSOR FOR SELECT 1 FROM T END-EXEC.",
    ]
    cursors = declared_cursors(lines)
    assert list(cursors) == ["C1"]
    assert translate_db2_sql(cursors["C1"]).in_vars == (("WS-K", None),)


# -- the broker ---------------------------------------------------------------


class _Echo:
    def handle(self, request: BrokerRequest) -> BrokerResponse:
        return BrokerResponse(seq=request.seq, status="OK")


def test_broker_keeps_bounded_output_and_goes_on_answering(tmp_path, monkeypatch):
    from lucille.mock.runtime import broker

    monkeypatch.setattr(broker, "STDOUT_CAPTURE_BYTES", 1000)
    monkeypatch.setattr(broker, "STDERR_CAPTURE_BYTES", 500)
    script = tmp_path / "loud.py"
    script.write_text(
        "import sys\n"
        "for i in range(2000):\n"
        "    print('x' * 50)\n"
        "    print('e' * 50, file=sys.stderr)\n"
        "print('__LUCILLE_REQ__|1|SQL|K', flush=True)\n"
        "answer = sys.stdin.readline()\n"
        "print('__LUCILLE__ SUMMARY ' + answer.strip(), flush=True)\n",
        encoding="utf-8",
    )
    result, events = run_brokered_process(
        [sys.executable, str(script)], cwd=tmp_path, handler=_Echo()
    )
    assert result.exit_code == 0
    assert len(events) == 1  # answered past the cap
    assert "__LUCILLE__ SUMMARY __LUCILLE_RES__|1|OK" in result.stdout
    assert len(result.stdout) < 2000
    assert result.stderr.count("eeeee") <= 100
    assert "more bytes of output" in result.stderr


def test_broker_kills_the_binary_when_the_handler_fails(tmp_path):
    marker = tmp_path / "alive.txt"
    script = tmp_path / "stubborn.py"
    script.write_text(
        "import sys, time, pathlib\n"
        "print('__LUCILLE_REQ__|1|SQL|K', flush=True)\n"
        "sys.stdin.readline()\n"  # end of input: goes on regardless
        "time.sleep(3)\n"
        f"pathlib.Path({str(marker)!r}).write_text('still here')\n",
        encoding="utf-8",
    )

    class _Broken:
        def handle(self, request: BrokerRequest) -> BrokerResponse:
            raise RuntimeError("handler broke")

    with pytest.raises(RuntimeError, match="handler broke"):
        run_brokered_process(
            [sys.executable, str(script)], cwd=tmp_path, handler=_Broken()
        )
    threading.Event().wait(3.5)
    assert not marker.exists()


def test_broker_stops_a_binary_whose_trace_passes_its_disk_limit(tmp_path):
    trace = tmp_path / "run.trace"
    script = tmp_path / "tracing.py"
    script.write_text(
        "import time\n"
        f"with open({str(trace)!r}, 'w') as out:\n"
        "    while True:\n"
        "        out.write('x' * 4096)\n"
        "        out.flush()\n"
        "        time.sleep(0.01)\n",
        encoding="utf-8",
    )
    result, _ = run_brokered_process(
        [sys.executable, str(script)],
        cwd=tmp_path,
        handler=_Echo(),
        timeout_seconds=20,
        file_cap=(trace, 20_000),
        file_cap_note="trace limit reached\n",
    )
    assert result.exit_code != 124
    assert "trace limit reached" in result.stderr


# -- the splice ---------------------------------------------------------------


def test_splice_sends_encoded_values_and_reads_outputs_by_name():
    key = "SELECT A INTO :WS-NAME FROM T WHERE K = :WS-ID AND N = 'x|y'"
    lines = broker_dispatch_lines(
        "SQL",
        key,
        in_fields=["WS-ID", "WS-AMT"],
        out_fields=["WS-NAME", "WS-AMT"],
        status_field="SQLCODE",
        numeric={"WS-AMT"},
        named_outputs=[("SQLERRD3", "SQLERRD(3)", True)],
        case_id="001",
    )
    text = "\n".join(lines)
    # The key is on the wire as the Python side decodes it.
    sent = "".join(
        line.split('"', 1)[1].rsplit('"', 1)[0]
        for line in lines
        if line.strip().startswith('"|SQL|')
        or "DELIMITED BY SIZE" in line
        and line.strip().startswith('"')
        and "__LUCILLE_REQ__" not in line
        and not line.strip().startswith('"|WS-')
    ).replace('""', '"')
    request = parse_request("__LUCILLE_REQ__|1" + sent)
    assert request is not None
    assert request.key == key
    assert request.fields["__CASE"] == "001"
    assert decode_value("x%7Cy") == "x|y"
    # A text value is encoded, not cut at a delimiter; a number is marked.
    assert "FUNCTION SUBSTITUTE(FUNCTION TRIM(WS-ID TRAILING)" in text
    assert '"|" "%7C"' in text
    assert '"|WS-AMT#N="' in text
    # Outputs are found by name, wherever SQLCODE and SQLERRD3 sit.
    assert 'DELIMITED BY "|WS-NAME="' in text
    assert 'DELIMITED BY "|SQLERRD3="' in text
    assert "MOVE FUNCTION NUMVAL(UT-BROKER-PART) TO SQLERRD(3)" in text
    assert "MOVE FUNCTION NUMVAL(UT-BROKER-PART) TO WS-AMT" in text
    unstring = text[text.index("UNSTRING UT-BROKER-RES") :]
    assert "WS-NAME" not in unstring.split("END-UNSTRING")[0]


def test_broker_splice_decimal_point_is_comma_normalizes_wire_decimals() -> None:
    from lucille.mock.splicer.broker_splice import broker_working_storage_lines

    ws_default = "\n".join(broker_working_storage_lines())
    ws_comma = "\n".join(broker_working_storage_lines(decimal_comma=True))
    assert "PIC -(18)9.9(9)." in ws_default
    assert "PIC -(18)9,9(9)." in ws_comma

    dispatched = "\n".join(
        broker_dispatch_lines(
            "SQL",
            "SELECT AMT INTO :WS-GOT FROM AMTS WHERE AMT = :WS-AMT",
            in_fields=["WS-AMT"],
            out_fields=["WS-GOT"],
            status_field="SQLCODE",
            numeric={"WS-AMT", "WS-GOT"},
            decimal_comma=True,
        )
    )
    assert 'FUNCTION SUBSTITUTE(FUNCTION TRIM(UT-BROKER-NUM) "," ".")' in dispatched
    assert 'FUNCTION TRIM(UT-BROKER-PART TRAILING) "." ","' in dispatched


def test_qualified_alphanumeric_host_var_does_not_collide_with_numeric_leaf() -> None:
    from lucille.mock.analysis.io_copy import data_layout
    from tests.cobol._builders import FAIL_FAST, parse

    src = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. COLLIDE.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-NUM-GRP.
           05  VAL              PIC 9(4) VALUE 42.
       01  WS-STR-GRP.
           05  VAL              PIC X(4) VALUE "ABCD".
       01  WS-DEEP.
           05  WS-MID.
               10  VAL          PIC S9(5)V99 COMP-3.
       PROCEDURE DIVISION.
           GOBACK.
"""
    layout = data_layout(parse(src, recovery=FAIL_FAST, filename="collide.cbl").ast)
    assert "WS-NUM-GRP.VAL" in layout.numeric
    assert "WS-DEEP.WS-MID.VAL" in layout.numeric
    assert "WS-STR-GRP.VAL" not in layout.numeric
    assert "VAL" not in layout.numeric
    assert layout.shapes["WS-NUM-GRP.VAL"] == ("N", 4, 0)
    assert layout.shapes["WS-STR-GRP.VAL"] == ("X", 4)
    assert "VAL" not in layout.shapes

    dispatched = "\n".join(
        broker_dispatch_lines(
            "SQL",
            "INSERT INTO T (ID, CNT, D) VALUES (:WS-STR-GRP.VAL, :WS-NUM-GRP.VAL, :WS-DEEP.VAL)",
            in_fields=["WS-STR-GRP.VAL", "WS-NUM-GRP.VAL", "WS-DEEP.VAL"],
            out_fields=["WS-STR-GRP.VAL", "WS-NUM-GRP.VAL"],
            numeric=layout.numeric,
            shapes=layout.shapes,
        )
    )
    from lucille.mock.splicer.broker_splice import _shapes_text

    assert '"|WS-STR-GRP.VAL="' in dispatched
    assert '"|WS-STR-GRP.VAL#N="' not in dispatched
    assert '"|WS-NUM-GRP.VAL#N="' in dispatched
    assert '"|WS-DEEP.VAL#N="' in dispatched
    assert "MOVE FUNCTION NUMVAL(UT-BROKER-PART) TO VAL OF WS-NUM-GRP" in dispatched
    assert "MOVE FUNCTION NUMVAL(UT-BROKER-PART) TO VAL OF WS-STR-GRP" not in dispatched
    assert "TO VAL OF WS-STR-GRP" in dispatched
    shapes_wire = _shapes_text(
        ["WS-STR-GRP.VAL", "WS-NUM-GRP.VAL", "WS-DEEP.VAL"], layout.shapes
    )
    assert "WS-STR-GRP.VAL:X:4" in shapes_wire
    assert "WS-NUM-GRP.VAL:N:4:0" in shapes_wire
    assert "WS-DEEP.VAL:N:5:2" in shapes_wire
