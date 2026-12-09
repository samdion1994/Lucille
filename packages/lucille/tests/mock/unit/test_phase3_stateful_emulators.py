"""Unit & broker-protocol tests for Phase 3 stateful boundary emulators:

* 3.1 SQLite-backed DB2 engine (`db2_sqlite.py`) + `USE REAL SQL` DSL, lint
  fail-closed gate, hybrid `MOCK SQL` override, and splicer codegen.
* 3.2 Stateful CICS session (`cics_session.py`), BMS/CSD integration,
  COMMAREA/CHANNEL/TSQ/TDQ/ASKTIME/FORMATTIME, VSAM file control, and
  multi-screen `CicsChainRunner`.
* 3.3 SQLite-backed VSAM KSDS & duplicate-key AIX store (`vsam_store.py`),
  broker handler, and IDCAMS AIX / `BLDINDEX` validation.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from lucille.mock.dsl.parser import parse_cut
from lucille.mock.engine.build import BuildOptions, build_instrumented
from lucille.mock.engine.checks import run_static_checks
from lucille.mock.engine.real_sql import build_real_sql_handler
from lucille.mock.jobstream.idcams import Idcams, VsamAlternateIndex, VsamCluster
from lucille.mock.runtime.broker import (
    BrokerRequest,
    RouterBrokerHandler,
    run_brokered_process,
)
from lucille.mock.runtime.cics_session import (
    RESP_CHANNELERR,
    RESP_CONTAINERERR,
    RESP_DUPKEY,
    RESP_ENDFILE,
    RESP_INVREQ,
    RESP_ITEMERR,
    RESP_MAPFAIL,
    RESP_NORMAL,
    RESP_NOTFND,
    RESP_QIDERR,
    RESP_QZERO,
    CicsBrokerHandler,
    CicsChainRunner,
    CicsSession,
    CicsUserTurn,
)
from lucille.mock.runtime.db2_sqlite import (
    SQLCODE_CARDINALITY,
    SQLCODE_CURSOR_NOT_OPEN,
    SQLCODE_DUPLICATE_KEY,
    SQLCODE_FK_DELETE_VIOLATION,
    SQLCODE_FK_VIOLATION,
    SQLCODE_NOT_FOUND,
    SQLCODE_NOT_NULL,
    SQLCODE_OK,
    Db2SqliteBrokerHandler,
    Db2SqliteEngine,
    validate_db2_sql,
)
from lucille.mock.runtime.vsam_store import (
    VsamBrokerHandler,
    VsamFileSpec,
    VsamKeySpec,
    VsamStore,
)

# ---------------------------------------------------------------------------
# 3.1 SQLite-backed DB2 & USE REAL SQL
# ---------------------------------------------------------------------------

BANK_DDL = """\
CREATE TABLE BANK.ACCOUNT (
    ACCT_ID CHAR(4) NOT NULL,
    CUST_NAME VARCHAR(20) NOT NULL,
    BALANCE DECIMAL(9,2) NOT NULL DEFAULT 0,
    NOTE VARCHAR(30),
    PRIMARY KEY (ACCT_ID)
);
CREATE TABLE BANK.TXN (
    TXN_ID INTEGER NOT NULL,
    ACCT_ID CHAR(4) NOT NULL,
    AMOUNT DECIMAL(9,2) NOT NULL,
    TXN_DATE CHAR(10),
    PRIMARY KEY (TXN_ID),
    FOREIGN KEY (ACCT_ID) REFERENCES BANK.ACCOUNT (ACCT_ID)
);
CREATE INDEX BANK.IX_TXN_ACCT ON BANK.TXN (ACCT_ID);
"""


def test_db2_sqlite_ddl_seeding_sqlcodes_and_null_indicators(tmp_path: Path) -> None:
    engine = Db2SqliteEngine(current_date="20260704")
    try:
        tables = engine.load_ddl(BANK_DDL)
        assert "ACCOUNT" in tables
        assert "TXN" in tables

        csv_path = tmp_path / "account.csv"
        csv_path.write_text(
            "ACCT_ID,CUST_NAME,BALANCE,NOTE\n0001,ALICE,100,VIP\n0002,BOB,250,\n",
            encoding="utf-8",
        )
        assert engine.seed_csv("BANK.ACCOUNT", csv_path) == 2

        seed_json = tmp_path / "txn.json"
        seed_json.write_text(
            json.dumps(
                {
                    "BANK.TXN": [
                        {
                            "TXN_ID": 1,
                            "ACCT_ID": "0001",
                            "AMOUNT": 25,
                            "TXN_DATE": "2026-07-04",
                        }
                    ]
                }
            ),
            encoding="utf-8",
        )
        assert engine.seed_json(seed_json) == {"BANK.TXN": 1}

        # SELECT INTO 1 row with NULL indicator + VALUE() + CURRENT DATE + WITH UR
        res = engine.execute_sql(
            "SELECT CUST_NAME, VALUE(NOTE, 'NONE'), NOTE, CURRENT DATE "
            "INTO :WS-NAME, :WS-COALESCED, :WS-NOTE :WS-NOTE-IND, :WS-TODAY "
            "FROM BANK.ACCOUNT WHERE ACCT_ID = :WS-ID FETCH FIRST 1 ROW ONLY WITH UR",
            {"WS-ID": "0002"},
        )
        assert res.sqlcode == SQLCODE_OK
        assert res.outputs["WS-NAME"] == "BOB"
        assert res.outputs["WS-COALESCED"] == "NONE"
        # A null leaves its host variable alone: only the indicator is sent.
        assert "WS-NOTE" not in res.outputs
        assert res.indicators["WS-NOTE-IND"] == -1
        assert res.outputs["WS-TODAY"] == "2026-07-04"

        # Non-null indicator is 0
        res_nn = engine.execute_sql(
            "SELECT NOTE INTO :WS-NOTE:WS-IND FROM BANK.ACCOUNT WHERE ACCT_ID = :WS-ID",
            {"WS-ID": "0001"},
        )
        assert res_nn.sqlcode == SQLCODE_OK
        assert res_nn.outputs["WS-NOTE"] == "VIP"
        assert res_nn.indicators["WS-IND"] == 0

        # 0 rows -> SQLCODE 100
        res_nf = engine.execute_sql(
            "SELECT CUST_NAME INTO :WS-NAME FROM BANK.ACCOUNT WHERE ACCT_ID = :WS-ID",
            {"WS-ID": "9999"},
        )
        assert res_nf.sqlcode == SQLCODE_NOT_FOUND

        # >1 row -> SQLCODE -811
        res_many = engine.execute_sql(
            "SELECT CUST_NAME INTO :WS-NAME FROM BANK.ACCOUNT",
        )
        assert res_many.sqlcode == SQLCODE_CARDINALITY

        # Duplicate PK -> -803
        res_dup = engine.execute_sql(
            "INSERT INTO BANK.ACCOUNT (ACCT_ID, CUST_NAME, BALANCE) VALUES (:A, :N, :B)",
            {"A": "0001", "N": "DUP", "B": 10},
        )
        assert res_dup.sqlcode == SQLCODE_DUPLICATE_KEY

        # FK violation on INSERT -> -530
        res_fk = engine.execute_sql(
            "INSERT INTO BANK.TXN (TXN_ID, ACCT_ID, AMOUNT) VALUES (:T, :A, :M)",
            {"T": 2, "A": "9999", "M": 50},
        )
        assert res_fk.sqlcode == SQLCODE_FK_VIOLATION

        # FK violation on DELETE -> -532
        res_fk_del = engine.execute_sql(
            "DELETE FROM BANK.ACCOUNT WHERE ACCT_ID = :A",
            {"A": "0001"},
        )
        assert res_fk_del.sqlcode == SQLCODE_FK_DELETE_VIOLATION

        # NOT NULL violation -> -407 (negative input null indicator passes NULL)
        res_null = engine.execute_sql(
            "INSERT INTO BANK.ACCOUNT (ACCT_ID, CUST_NAME, BALANCE) "
            "VALUES (:A, :N :N-IND, :B)",
            {"A": "0003", "N": "IGNORED", "N-IND": -1, "B": 0},
        )
        assert res_null.sqlcode == SQLCODE_NOT_NULL

        # UPDATE row count (SQLERRD3) & 0-row UPDATE -> 100
        res_upd = engine.execute_sql(
            "UPDATE BANK.ACCOUNT SET BALANCE = BALANCE + :DELTA WHERE ACCT_ID = :A",
            {"DELTA": 50, "A": "0002"},
        )
        assert res_upd.sqlcode == SQLCODE_OK
        assert res_upd.sqlerrd3 == 1
        res_upd0 = engine.execute_sql(
            "UPDATE BANK.ACCOUNT SET BALANCE = 0 WHERE ACCT_ID = :A",
            {"A": "8888"},
        )
        assert res_upd0.sqlcode == SQLCODE_NOT_FOUND
        assert res_upd0.sqlerrd3 == 0
    finally:
        engine.close()


def test_db2_sqlite_cursors_with_hold_commit_and_rollback() -> None:
    engine = Db2SqliteEngine()
    try:
        engine.load_ddl(BANK_DDL)
        engine.seed_rows(
            "ACCOUNT",
            [
                {"ACCT_ID": "0001", "CUST_NAME": "ALICE", "BALANCE": 10},
                {"ACCT_ID": "0002", "CUST_NAME": "BOB", "BALANCE": 20},
            ],
        )
        assert (
            engine.execute_sql(
                "DECLARE C_HOLD CURSOR WITH HOLD FOR "
                "SELECT ACCT_ID FROM ACCOUNT ORDER BY ACCT_ID"
            ).sqlcode
            == SQLCODE_OK
        )
        assert (
            engine.execute_sql(
                "DECLARE C_PLAIN CURSOR FOR SELECT ACCT_ID FROM ACCOUNT ORDER BY ACCT_ID"
            ).sqlcode
            == SQLCODE_OK
        )
        assert engine.execute_sql("OPEN C_HOLD").sqlcode == SQLCODE_OK
        assert engine.execute_sql("OPEN C_PLAIN").sqlcode == SQLCODE_OK

        f1 = engine.execute_sql("FETCH C_HOLD INTO :WS-ID")
        assert f1.sqlcode == SQLCODE_OK and f1.outputs["WS-ID"] == "0001"
        p1 = engine.execute_sql("FETCH C_PLAIN INTO :WS-ID")
        assert p1.sqlcode == SQLCODE_OK and p1.outputs["WS-ID"] == "0001"

        # Write + COMMIT: WITH HOLD stays open, plain cursor closes
        assert (
            engine.execute_sql(
                "INSERT INTO ACCOUNT (ACCT_ID, CUST_NAME, BALANCE) VALUES ('0003', 'CAROL', 30)"
            ).sqlcode
            == SQLCODE_OK
        )
        assert engine.execute_sql("COMMIT WORK").sqlcode == SQLCODE_OK

        assert (
            engine.execute_sql("FETCH C_PLAIN INTO :WS-ID").sqlcode
            == SQLCODE_CURSOR_NOT_OPEN
        )
        f2 = engine.execute_sql("FETCH C_HOLD INTO :WS-ID")
        assert f2.sqlcode == SQLCODE_OK and f2.outputs["WS-ID"] == "0002"
        f3 = engine.execute_sql("FETCH C_HOLD INTO :WS-ID")
        assert f3.sqlcode == SQLCODE_NOT_FOUND
        assert engine.execute_sql("CLOSE C_HOLD").sqlcode == SQLCODE_OK

        # Uncommitted insert reverted on ROLLBACK
        assert (
            engine.execute_sql(
                "INSERT INTO ACCOUNT (ACCT_ID, CUST_NAME, BALANCE) VALUES ('0004', 'DAVE', 40)"
            ).sqlcode
            == SQLCODE_OK
        )
        assert len(engine.dump_table("ACCOUNT")) == 4
        assert engine.execute_sql("ROLLBACK").sqlcode == SQLCODE_OK
        assert [r["ACCT_ID"] for r in engine.dump_table("ACCOUNT")] == [
            "0001",
            "0002",
            "0003",
        ]
    finally:
        engine.close()


@pytest.mark.parametrize(
    "bad_sql",
    [
        "CALL MYPROC(:WS-X)",
        "MERGE INTO ACCOUNT USING S ON ACCOUNT.ACCT_ID = S.ID WHEN MATCHED THEN DELETE",
        "SELECT XMLQUERY('/a') INTO :X FROM ACCOUNT",
        "PREPARE S1 FROM :WS-STMT",
        "SELECT ACCT_ID, ROW_NUMBER() OVER (ORDER BY ACCT_ID) INTO :A, :N FROM ACCOUNT",
        "FETCH PRIOR C1 INTO :WS-ID",
        "UPDATE ACCOUNT SET BALANCE = 0 WHERE CURRENT OF C1",
    ],
)
def test_validate_db2_sql_refuses_untranslatable_constructs(bad_sql: str) -> None:
    issue = validate_db2_sql(bad_sql)
    assert issue is not None
    assert issue.code == "UNTRANSLATABLE_SQL"
    assert "MOCK SQL" in issue.suggestion


def test_db2_sqlite_broker_handler_over_live_process(tmp_path: Path) -> None:
    engine = Db2SqliteEngine()
    engine.load_ddl(BANK_DDL)
    engine.seed_rows(
        "ACCOUNT", [{"ACCT_ID": "0001", "CUST_NAME": "ALICE", "BALANCE": 500}]
    )
    router = RouterBrokerHandler()
    router.register("SQL", Db2SqliteBrokerHandler(engine))

    stub = tmp_path / "cobol_sql_stub.py"
    stub.write_text(
        "import sys\n"
        'print("__LUCILLE_REQ__|1|SQL|SELECT CUST_NAME INTO :WS-NAME FROM ACCOUNT WHERE ACCT_ID = :WS-ID|WS-ID=0001", flush=True)\n'
        "res = sys.stdin.readline().strip()\n"
        'print(f"GOT:{res}", flush=True)\n',
        encoding="utf-8",
    )
    result, events = run_brokered_process(
        [sys.executable, str(stub)], cwd=tmp_path, handler=router, timeout_seconds=10
    )
    engine.close()
    assert result.exit_code == 0
    assert len(events) == 1
    assert "SQLCODE=0" in result.stdout
    assert "WS-NAME=ALICE" in result.stdout


SQL_PROG_OK = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SQLOK.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
           EXEC SQL INCLUDE SQLCA END-EXEC.
       01  WS-ID    PIC X(4) VALUE "0001".
       01  WS-NAME  PIC X(20) VALUE SPACES.
       PROCEDURE DIVISION.
       MAIN-PARA.
           EXEC SQL
               SELECT CUST_NAME INTO :WS-NAME
               FROM BANK.ACCOUNT
               WHERE ACCT_ID = :WS-ID
           END-EXEC.
           GOBACK.
"""

SQL_PROG_WITH_CALL = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SQLMIX.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
           EXEC SQL INCLUDE SQLCA END-EXEC.
       01  WS-ID    PIC X(4) VALUE "0001".
       01  WS-NAME  PIC X(20) VALUE SPACES.
       PROCEDURE DIVISION.
       MAIN-PARA.
           EXEC SQL
               SELECT CUST_NAME INTO :WS-NAME
               FROM BANK.ACCOUNT
               WHERE ACCT_ID = :WS-ID
           END-EXEC.
           EXEC SQL
               CALL STORED_PROC (:WS-ID)
           END-EXEC.
           GOBACK.
"""


def test_use_real_sql_dsl_lint_hybrid_override_and_splicer(tmp_path: Path) -> None:
    ddl = tmp_path / "schema.sql"
    ddl.write_text(BANK_DDL, encoding="utf-8")
    seed = tmp_path / "seed.json"
    seed.write_text(
        json.dumps(
            {"ACCOUNT": [{"ACCT_ID": "0001", "CUST_NAME": "ALICE", "BALANCE": 1}]}
        ),
        encoding="utf-8",
    )

    # 1. Clean translatable program passes lint & splices broker dispatch
    prog_ok = tmp_path / "SQLOK.cbl"
    prog_ok.write_text(SQL_PROG_OK, encoding="utf-8")
    cut_ok = tmp_path / "SQLOK.cut"
    cut_ok.write_text(
        'TESTSUITE "SQLOK"\n'
        "BEFORE-EACH\n"
        '    USE REAL SQL FROM "schema.sql" SEED "seed.json"\n'
        "END-BEFORE\n"
        'TESTCASE "reads account"\n'
        "    PERFORM MAIN-PARA\n"
        "    EXPECT SQLCODE TO BE 0\n",
        encoding="utf-8",
    )
    parsed = parse_cut(cut_ok.read_text(encoding="utf-8"))
    assert parsed.test_cases[0].real_sql is not None
    assert parsed.test_cases[0].real_sql.ddl == "schema.sql"
    assert parsed.test_cases[0].real_sql.seed == "seed.json"

    checked = run_static_checks(prog_ok, cut_ok, None)
    assert checked.ok, checked.problems
    assert checked.uses_broker is True
    built = build_instrumented(checked, BuildOptions())
    full_source = "\n".join(built.source())
    assert "UT-BROKER-REQ" in full_source
    assert "__LUCILLE_REQ__|" in full_source

    # Helper builds ready-to-run handler directly from RealSql
    handler = build_real_sql_handler(parsed.test_cases[0].real_sql, tmp_path)
    resp = handler.handle(
        BrokerRequest(
            seq=1,
            category="SQL",
            key="SELECT CUST_NAME INTO :WS-NAME FROM BANK.ACCOUNT WHERE ACCT_ID = :WS-ID",
            fields={"WS-ID": "0001"},
        )
    )
    handler.engine.close()
    assert resp.status == "0"
    assert resp.fields["WS-NAME"] == "ALICE"

    # 2. Untranslatable SQL refuses fail-closed unless overridden with MOCK SQL
    prog_mix = tmp_path / "SQLMIX.cbl"
    prog_mix.write_text(SQL_PROG_WITH_CALL, encoding="utf-8")
    cut_fail = tmp_path / "SQLMIX_fail.cut"
    cut_fail.write_text(
        'TESTSUITE "SQLMIX"\n'
        'TESTCASE "fails on CALL"\n'
        '    USE REAL SQL FROM "schema.sql"\n'
        "    PERFORM MAIN-PARA\n"
        "    EXPECT SQLCODE TO BE 0\n",
        encoding="utf-8",
    )
    checked_fail = run_static_checks(prog_mix, cut_fail, None)
    assert not checked_fail.ok
    assert any("UNTRANSLATABLE_SQL" in p for p in checked_fail.problems)

    # 3. Hybrid override: targeted MOCK SQL overrides CALL while SELECT stays real SQL
    cut_hybrid = tmp_path / "SQLMIX_hybrid.cut"
    cut_hybrid.write_text(
        'TESTSUITE "SQLMIX"\n'
        'TESTCASE "hybrid override"\n'
        '    USE REAL SQL FROM "schema.sql"\n'
        '    MOCK SQL "CALL STORED_PROC"\n'
        "        MOVE 0 TO SQLCODE\n"
        "    END-MOCK\n"
        "    PERFORM MAIN-PARA\n"
        "    EXPECT SQLCODE TO BE 0\n",
        encoding="utf-8",
    )
    checked_hybrid = run_static_checks(prog_mix, cut_hybrid, None)
    assert checked_hybrid.ok, checked_hybrid.problems
    assert checked_hybrid.uses_broker is True


def test_use_real_sql_path_guardrails(tmp_path: Path) -> None:
    prog = tmp_path / "SQLOK.cbl"
    prog.write_text(SQL_PROG_OK, encoding="utf-8")
    cut_missing = tmp_path / "missing.cut"
    cut_missing.write_text(
        'TESTSUITE "M"\nTESTCASE "a"\n    USE REAL SQL FROM "nope.sql"\n    PERFORM MAIN-PARA\n',
        encoding="utf-8",
    )
    checked = run_static_checks(prog, cut_missing, None)
    assert any("REAL_SQL_DDL_NOT_FOUND" in p for p in checked.problems)

    cut_escape = tmp_path / "escape.cut"
    cut_escape.write_text(
        'TESTSUITE "E"\nTESTCASE "a"\n    USE REAL SQL FROM "../outside.sql"\n    PERFORM MAIN-PARA\n',
        encoding="utf-8",
    )
    checked_esc = run_static_checks(prog, cut_escape, None)
    assert any("REAL_SQL_PATH_OUTSIDE_ROOT" in p for p in checked_esc.problems)


# ---------------------------------------------------------------------------
# 3.2 Stateful CICS Session & Multi-Screen Chain Runner
# ---------------------------------------------------------------------------

SAMPLE_CSD = """\
DEFINE TRANSACTION(CC00) GROUP(CARDDEMO) PROGRAM(COSGN00C)
DEFINE TRANSACTION(CM00) GROUP(CARDDEMO) PROGRAM(COMEN01C)
DEFINE TRANSACTION(CA01) GROUP(CARDDEMO) PROGRAM(COACTVWC)
DEFINE FILE(ACCTDAT) GROUP(CARDDEMO) DSNAME(PROD.ACCT.KSDS)
"""

SAMPLE_BMS = """\
COSGN00  DFHMSD TYPE=MAP,MODE=INOUT,LANG=COBOL
COSGN0A  DFHMDI SIZE=(24,80)
         DFHMDF POS=(1,1),LENGTH=12,ATTRB=(ASKIP),INITIAL='CARDDEMO APP'
USERID   DFHMDF POS=(5,10),LENGTH=8,ATTRB=(UNPROT,IC)
ERRMSG   DFHMDF POS=(22,1),LENGTH=30,ATTRB=(ASKIP)
         DFHMSD TYPE=FINAL
"""


def test_cics_session_bms_queues_containers_clock_and_vsam() -> None:
    vsam = VsamStore()
    vsam.define_file(
        VsamFileSpec(
            name="PROD.ACCT.KSDS",
            record_length=16,
            primary_key=VsamKeySpec("PK", 0, 4),
            alternate_keys=(VsamKeySpec("BRANCH", 4, 2, duplicates=True),),
        )
    )
    vsam.stage_records("PROD.ACCT.KSDS", [b"0001NYALICE     ", b"0002NYBOB       "])

    session = CicsSession(
        userid="ADMIN01",
        current_date="20260704",
        vsam_store=vsam,
    )
    txs = session.load_csd(SAMPLE_CSD)
    assert txs["CC00"] == "COSGN00C"
    maps = session.load_bms(SAMPLE_BMS)
    assert ("COSGN00", "COSGN0A") in maps

    # SEND MAP renders 24x80 grid with constants + dynamic fields
    resp, _ = session.execute_command(
        "SEND MAP",
        {"MAP": "COSGN0A", "MAPSET": "COSGN00", "ERASE": "1", "ERRMSGO": "WELCOME"},
    )
    assert resp == RESP_NORMAL
    grid = session.screens[-1].grid
    assert len(grid) == 24
    assert grid[0].startswith("CARDDEMO APP")
    assert grid[21].startswith("WELCOME")

    # RECEIVE MAP populates symbolic <FIELD>I and <FIELD>L; CLEAR -> MAPFAIL
    session.set_turn_input(CicsUserTurn(aid="DFHCLEAR", inputs={}))
    resp_mf, _ = session.execute_command(
        "RECEIVE MAP", {"MAP": "COSGN0A", "MAPSET": "COSGN00"}
    )
    assert resp_mf == RESP_MAPFAIL

    session.set_turn_input(CicsUserTurn(aid="DFHENTER", inputs={"USERID": "SAM01"}))
    resp_ok, rec_out = session.execute_command(
        "RECEIVE MAP", {"MAP": "COSGN0A", "MAPSET": "COSGN00"}
    )
    assert resp_ok == RESP_NORMAL
    assert rec_out["USERIDI"] == "SAM01"
    assert rec_out["USERIDL"] == "5"

    # CHANNEL / CONTAINER
    assert (
        session.execute_command(
            "GET CONTAINER", {"CHANNEL": "MISSING", "CONTAINER": "C"}
        )[0]
        == RESP_CHANNELERR
    )
    assert (
        session.execute_command(
            "PUT CONTAINER", {"CHANNEL": "CH1", "CONTAINER": "C1", "FROM": "HELLO"}
        )[0]
        == RESP_NORMAL
    )
    assert (
        session.execute_command(
            "GET CONTAINER", {"CHANNEL": "CH1", "CONTAINER": "NOPE"}
        )[0]
        == RESP_CONTAINERERR
    )
    r_get, out_get = session.execute_command(
        "GET CONTAINER", {"CHANNEL": "CH1", "CONTAINER": "C1"}
    )
    assert r_get == RESP_NORMAL and out_get["INTO"] == "HELLO"

    # TSQ / TDQ
    assert session.execute_command("READQ TS", {"QUEUE": "Q1"})[0] == RESP_QIDERR
    assert (
        session.execute_command("WRITEQ TS", {"QUEUE": "Q1", "FROM": "ONE"})[0]
        == RESP_NORMAL
    )
    assert (
        session.execute_command("WRITEQ TS", {"QUEUE": "Q1", "FROM": "TWO"})[0]
        == RESP_NORMAL
    )
    assert (
        session.execute_command(
            "WRITEQ TS",
            {"QUEUE": "Q1", "ITEM": "1", "REWRITE": "1", "FROM": "ONE-EDITED"},
        )[0]
        == RESP_NORMAL
    )
    r_ts1, ts1 = session.execute_command("READQ TS", {"QUEUE": "Q1"})
    assert r_ts1 == RESP_NORMAL and ts1["INTO"] == "ONE-EDITED"
    r_ts2, ts2 = session.execute_command("READQ TS", {"QUEUE": "Q1"})
    assert r_ts2 == RESP_NORMAL and ts2["INTO"] == "TWO"
    assert session.execute_command("READQ TS", {"QUEUE": "Q1"})[0] == RESP_ITEMERR

    assert (
        session.execute_command("WRITEQ TD", {"QUEUE": "LOGQ", "FROM": "EVT1"})[0]
        == RESP_NORMAL
    )
    r_td, td_out = session.execute_command("READQ TD", {"QUEUE": "LOGQ"})
    assert r_td == RESP_NORMAL and td_out["INTO"] == "EVT1"
    assert session.execute_command("READQ TD", {"QUEUE": "LOGQ"})[0] == RESP_QZERO

    # ASSIGN / ASKTIME / FORMATTIME honoring LUCILLE_MOCK_CURRENT_DATE
    _, assign_out = session.execute_command("ASSIGN")
    assert assign_out["USERID"] == "ADMIN01"
    _, ask_out = session.execute_command("ASKTIME")
    _, fmt_out = session.execute_command(
        "FORMATTIME", {"ABSTIME": ask_out["ABSTIME"], "DATESEP": "-", "TIMESEP": ":"}
    )
    assert fmt_out["YYYYMMDD"] == "2026-07-04"
    assert fmt_out["YYDDD"] == "26185"

    # CICS File Control over CSD FILE -> DSNAME -> VsamStore (duplicate AIX returns DUPKEY=15)
    r_rd, rd_out = session.execute_command(
        "READ", {"FILE": "ACCTDAT", "RIDFLD": "NY", "KEY_NAME": "BRANCH"}
    )
    assert r_rd == RESP_DUPKEY
    assert rd_out["INTO"].startswith("0001NYALICE")
    # READNEXT with no STARTBR is INVREQ (bug hunt 2026-12-09)
    assert session.execute_command("READNEXT", {"FILE": "ACCTDAT"})[0] == RESP_INVREQ
    browse = {"FILE": "ACCTDAT", "RIDFLD": "NY", "KEY_NAME": "BRANCH"}
    assert session.execute_command("STARTBR", browse)[0] == RESP_NORMAL
    r_rn, rn_out = session.execute_command("READNEXT", {"FILE": "ACCTDAT"})
    assert r_rn in (RESP_NORMAL, RESP_DUPKEY)
    assert rn_out["INTO"].startswith("0001NYALICE")
    r_rn, rn_out = session.execute_command("READNEXT", {"FILE": "ACCTDAT"})
    assert r_rn == RESP_NORMAL
    assert rn_out["INTO"].startswith("0002NYBOB")
    assert session.execute_command("READNEXT", {"FILE": "ACCTDAT"})[0] == RESP_ENDFILE
    assert (
        session.execute_command("READ", {"FILE": "ACCTDAT", "RIDFLD": "9999"})[0]
        == RESP_NOTFND
    )
    vsam.close_store()


def test_cics_chain_runner_multi_turn_signon_menu_link_inquiry() -> None:
    session = CicsSession(current_date="20260704")
    session.load_csd(SAMPLE_CSD)
    session.load_bms(SAMPLE_BMS)

    seq = [0]

    def send(broker, cmd: str, **params: str):
        seq[0] += 1
        return broker.handle(
            BrokerRequest(seq=seq[0], category="CICS", key=cmd, fields=params)
        )

    def executor(program: str, sess: CicsSession, broker) -> None:
        if program == "COSGN00C":
            if sess.eibcalen == 0:
                send(broker, "SEND MAP", MAP="COSGN0A", MAPSET="COSGN00", ERASE="1")
                send(broker, "RETURN", TRANSID="CC00", COMMAREA="AWAIT-LOGIN")
            else:
                rec = send(broker, "RECEIVE MAP", MAP="COSGN0A", MAPSET="COSGN00")
                user = rec.fields["USERIDI"]
                send(broker, "XCTL", PROGRAM="COMEN01C", COMMAREA=f"USER={user}")
        elif program == "COMEN01C":
            send(broker, "LINK", PROGRAM="COAUD01C", COMMAREA=sess.commarea)
            send(
                broker,
                "SEND MAP",
                MAP="COMEN1A",
                MAPSET="COMEN00",
                ERASE="1",
                USER=sess.commarea,
            )
            send(broker, "RETURN", TRANSID="CA01", COMMAREA=sess.commarea)
        elif program == "COAUD01C":
            send(broker, "WRITEQ TS", QUEUE="AUDITLOG", FROM=f"AUDITED:{sess.commarea}")
            send(broker, "RETURN", COMMAREA=f"{sess.commarea}|AUDITED")
        elif program == "COACTVWC":
            send(
                broker,
                "SEND MAP",
                MAP="COACTVA",
                MAPSET="COACTVW",
                ERASE="1",
                STATE=sess.commarea,
            )
            send(broker, "RETURN")

    runner = CicsChainRunner(session, executor)
    result = runner.run(
        "CC00",
        [
            CicsUserTurn(aid="DFHENTER"),
            CicsUserTurn(aid="DFHENTER", inputs={"USERID": "SAM01"}),
            CicsUserTurn(aid="DFHENTER", inputs={"ACCT": "0001"}),
        ],
    )
    assert result.abend_code is None
    assert result.final_transid is None
    assert result.final_commarea == "USER=SAM01|AUDITED"
    assert len(result.turns) == 3
    assert result.turns[0].programs == ("COSGN00C",)
    # A LINKed program is one the turn ran, after its caller.
    assert result.turns[1].programs == ("COSGN00C", "COMEN01C", "COAUD01C")
    assert result.turns[2].programs == ("COACTVWC",)
    assert session.tsq["AUDITLOG"] == ["AUDITED:USER=SAM01"]
    assert len(result.recorded_events) >= 8
    assert result.to_dict()["final_commarea"] == "USER=SAM01|AUDITED"


def test_cics_broker_handler_over_live_process(tmp_path: Path) -> None:
    session = CicsSession(userid="BROKER1")
    router = RouterBrokerHandler()
    router.register("CICS", CicsBrokerHandler(session))
    stub = tmp_path / "cobol_cics_stub.py"
    stub.write_text(
        "import sys\n"
        'print("__LUCILLE_REQ__|1|CICS|WRITEQ TS|QUEUE=MYQ|FROM=PAYLOAD1", flush=True)\n'
        "r1 = sys.stdin.readline().strip()\n"
        'print("__LUCILLE_REQ__|2|CICS|READQ TS|QUEUE=MYQ", flush=True)\n'
        "r2 = sys.stdin.readline().strip()\n"
        'print(f"R1:{r1}\\nR2:{r2}", flush=True)\n',
        encoding="utf-8",
    )
    res, events = run_brokered_process(
        [sys.executable, str(stub)], cwd=tmp_path, handler=router, timeout_seconds=10
    )
    assert res.exit_code == 0
    assert len(events) == 2
    assert "INTO=PAYLOAD1" in res.stdout


# ---------------------------------------------------------------------------
# 3.3 VSAM KSDS & Duplicate-Key AIX Fidelity
# ---------------------------------------------------------------------------


def test_vsam_store_ksds_duplicate_key_aix_and_staging(tmp_path: Path) -> None:
    store = VsamStore()
    spec = VsamFileSpec(
        name="CUST-KSDS",
        record_length=12,
        primary_key=VsamKeySpec("CUST-ID", offset=0, length=4),
        alternate_keys=(
            VsamKeySpec("BRANCH", offset=4, length=2, duplicates=True),
            VsamKeySpec("SSN", offset=6, length=6, duplicates=False),
        ),
    )
    store.define_file(spec)

    # Stage from fixed-length file (records intentionally out of order)
    in_file = tmp_path / "cust.dat"
    in_file.write_bytes(b"0003NY333333" + b"0001NY111111" + b"0002CA222222")
    assert store.stage_from_file("CUST-KSDS", in_file) == 3

    # Unload in primary-key order vs AIX order
    out_pk = tmp_path / "out_pk.dat"
    store.unload_to_file("CUST-KSDS", out_pk)
    assert out_pk.read_bytes() == b"0001NY111111" + b"0002CA222222" + b"0003NY333333"

    out_aix = tmp_path / "out_aix.dat"
    store.unload_to_file("CUST-KSDS", out_aix, key_name="BRANCH")
    # CA first, then the NY duplicates by primary key: a loaded KSDS holds
    # its records in key order, whatever order the file had.
    assert out_aix.read_bytes() == b"0002CA222222" + b"0001NY111111" + b"0003NY333333"

    assert store.open("CUST-KSDS", "I-O").status == "00"

    # Duplicate PK rejected with "22"; duplicate unique SSN rejected with "22"
    assert store.write("CUST-KSDS", b"0001TX999999").status == "22"
    assert store.write("CUST-KSDS", b"0004TX111111").status == "22"

    # Duplicate non-unique BRANCH returns "02"
    assert store.write("CUST-KSDS", b"0004NY444444").status == "02"

    # START + READ NEXT along duplicate-key AIX returns "02" while more NY follow, then "00"
    assert store.start("CUST-KSDS", b"NY", op="=", key_name="BRANCH").status == "00"
    r1 = store.read_next("CUST-KSDS")
    r2 = store.read_next("CUST-KSDS")
    r3 = store.read_next("CUST-KSDS")
    r4 = store.read_next("CUST-KSDS")
    assert (r1.status, r1.record) == ("02", b"0001NY111111")
    assert (r2.status, r2.record) == ("02", b"0003NY333333")
    assert (r3.status, r3.record) == ("00", b"0004NY444444")
    assert r4.status == "10"

    # READ PREVIOUS walks backward across duplicates with "02"
    assert store.start("CUST-KSDS", b"NY", op="<=", key_name="BRANCH").status == "00"
    p1 = store.read_previous("CUST-KSDS")
    assert (p1.status, p1.record) == ("02", b"0004NY444444")

    # REWRITE updates AIX index & DELETE removes from base + AIX
    assert store.rewrite("CUST-KSDS", b"0004CA444444").status == "02"
    assert store.delete("CUST-KSDS", b"0003").status == "00"
    assert [r[:4] for r in store.unload_records("CUST-KSDS")] == [
        b"0001",
        b"0002",
        b"0004",
    ]
    assert store.close("CUST-KSDS").status == "00"
    store.close_store()


def test_vsam_broker_handler_over_live_process(tmp_path: Path) -> None:
    store = VsamStore()
    store.define_file(
        VsamFileSpec(
            name="CUST-KSDS",
            record_length=8,
            primary_key=VsamKeySpec("PK", 0, 4),
            alternate_keys=(VsamKeySpec("GRP", 4, 2, duplicates=True),),
        )
    )
    store.stage_records("CUST-KSDS", [b"0001AA\x00\x1c", b"0002AA\x00\x2c"])
    router = RouterBrokerHandler()
    handler = VsamBrokerHandler(store)
    for cat in ("OPEN", "READ", "CLOSE"):
        router.register(cat, handler)

    stub = tmp_path / "cobol_vsam_stub.py"
    stub.write_text(
        "import sys\n"
        'print("__LUCILLE_REQ__|1|OPEN|CUST-KSDS|MODE=INPUT", flush=True)\n'
        "sys.stdin.readline()\n"
        'print("__LUCILLE_REQ__|2|READ|CUST-KSDS|FORM=KEY|KEY=AA|KEY_NAME=GRP", flush=True)\n'
        "r1 = sys.stdin.readline().strip()\n"
        'print("__LUCILLE_REQ__|3|READ|CUST-KSDS|FORM=NEXT", flush=True)\n'
        "r2 = sys.stdin.readline().strip()\n"
        'print(f"R1:{r1}\\nR2:{r2}", flush=True)\n',
        encoding="utf-8",
    )
    res, events = run_brokered_process(
        [sys.executable, str(stub)], cwd=tmp_path, handler=router, timeout_seconds=10
    )
    store.close_store()
    assert res.exit_code == 0
    assert len(events) == 3
    assert "FILE_STATUS=02" in res.stdout
    assert "RECORD_HEX=303030314141001c" in res.stdout
    assert "RECORD_HEX=303030324141002c" in res.stdout


class _FakeCatalog:
    def __init__(self) -> None:
        self.vsam: dict[str, VsamCluster] = {}
        self.data: dict[str, list[bytes]] = {}
        self.paths: dict[str, str] = {}
        self.input_lrecl: int | None = None

    def exists(self, dataset: str) -> bool:
        return dataset.upper() in self.data

    def names(self) -> list[str]:
        return list(self.data)

    def delete(self, dataset: str) -> None:
        self.data.pop(dataset.upper(), None)
        self.vsam.pop(dataset.upper(), None)

    def read_records(self, dataset: str) -> list[bytes]:
        return list(self.data[dataset.upper()])

    def store(self, dataset: str, records: list[bytes], cluster: VsamCluster) -> None:
        key = dataset.upper()
        self.data[key] = list(records)
        self.vsam[key] = cluster

    def relate(self, name: str, target: str) -> None:
        self.paths[name.upper()] = target.upper()

    def dd_records(self, ddname: str) -> tuple[str, list[bytes]]:
        return ddname, []

    def dd_exists(self, ddname: str) -> bool:
        return False

    def dd_write(self, ddname: str, records: list[bytes], replace: bool) -> str:
        return ddname

    def dd_dataset(self, ddname: str) -> str:
        return ddname


def test_idcams_aix_metadata_and_bldindex_uniquekey_validation() -> None:
    cat = _FakeCatalog()
    idc = Idcams(cat)
    cc = idc.run(
        [
            "DEFINE CLUSTER (NAME(PROD.CUST) INDEXED -",
            "  KEYS(4 0) RECORDSIZE(10 10))",
            "DEFINE ALTERNATEINDEX (NAME(PROD.CUST.BR) -",
            "  RELATE(PROD.CUST) KEYS(2 4) NONUNIQUEKEY)",
            "DEFINE PATH (NAME(PROD.CUST.BRP) PATHENTRY(PROD.CUST.BR))",
            "DEFINE ALTERNATEINDEX (NAME(PROD.CUST.UNIQ) -",
            "  RELATE(PROD.CUST) KEYS(2 4) UNIQUEKEY)",
        ]
    )
    assert cc == 0
    cluster = cat.vsam["PROD.CUST"]
    assert len(cluster.alternate_indexes) == 2
    br = cluster.find_alternate_index("PROD.CUST.BRP")
    assert br == VsamAlternateIndex(
        "PROD.CUST.BR", 4, 2, unique=False, path_name="PROD.CUST.BRP"
    )

    # Round-trip serialization preserves alternate_indexes
    rt = VsamCluster.from_dict(cluster.to_dict())
    assert rt == cluster

    # Duplicate branch keys: NONUNIQUEKEY BLDINDEX returns 0, UNIQUEKEY BLDINDEX returns 4
    cat.data["PROD.CUST"] = [b"0001NYAAAA", b"0002NYBBBB"]
    assert (
        Idcams(cat).run(["BLDINDEX INDATASET(PROD.CUST) OUTDATASET(PROD.CUST.BR)"]) == 0
    )
    idc_uniq = Idcams(cat)
    assert (
        idc_uniq.run(["BLDINDEX INDATASET(PROD.CUST) OUTDATASET(PROD.CUST.UNIQ)"]) == 4
    )
    assert any("UNIQUEKEY" in n for n in idc_uniq.notes)
