"""Unit tests for persistent DB2 batch runtime and `run_suite` broker plumbing.

Covers:
* Persistent SQLite file mode across engine restarts (`Db2SqliteEngine`)
* Idempotent `load_ddl(..., if_not_exists=True)` preserving existing rows & metadata
* Step/UOW transaction lifecycle (`begin_step`, `commit_step`, `rollback_step`,
  in-step `EXEC SQL COMMIT` + post-commit rollback, savepoints, cursor cleanup)
* Authorizer-based `tables_read` / `tables_written` lineage tracking
* Deterministic `snapshot_tables` / `dump_tables` and `diff_table_snapshots`
* Bare `USE REAL SQL` hybrid `MOCK SQL` coexistence, `RealSqlCaseRouter` with
  `shared_engine`, and `build_shared_sql_handler`
* `RunSuiteRequest` external `broker_handler`, `prepare_broker`, and `real_ims`
  through `SuiteEngine.run(request, out=...)` without breaking request parity
"""

from __future__ import annotations

import io
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from lucille.core.exit_codes import OK
from lucille.mock.engine.checks import StaticCheckResult, run_static_checks
from lucille.mock.engine.real_sql import (
    RealSqlCaseRouter,
    build_shared_sql_handler,
)
from lucille.mock.engine.run_suite import (
    RunSuiteRequest,
    _can_rerun_left_over_cases,
    run_suite,
)
from lucille.mock.engine.suite_engine import ENGINE
from lucille.mock.runtime.broker import BrokerRequest, BrokerResponse
from lucille.mock.runtime.db2_sqlite import (
    SQLCODE_NOT_FOUND,
    SQLCODE_OK,
    Db2SqliteEngine,
    declared_cursors,
    diff_table_snapshots,
)
from lucille.mock.runtime.executor import ExecutionResult

_DDL = """\
CREATE TABLE BANK.ACCOUNT (
    ACCT_ID   INTEGER NOT NULL,
    CUST_NAME CHAR(10) NOT NULL,
    BALANCE   DECIMAL(9, 2) NOT NULL,
    OPEN_DATE DATE,
    PRIMARY KEY (ACCT_ID)
);
CREATE TABLE BANK.LEDGER (
    SEQ_NO  INTEGER NOT NULL,
    ACCT_ID INTEGER NOT NULL,
    AMOUNT  DECIMAL(9, 2) NOT NULL,
    PRIMARY KEY (SEQ_NO)
);
"""


def _fixed(lines: list[str]) -> str:
    return "\n".join(f"       {line}" for line in lines) + "\n"


def test_persistent_sqlite_survives_reopen_with_ddl_metadata(tmp_path: Path) -> None:
    db_file = tmp_path / "nested" / "catalog" / "db2.sqlite"
    assert not db_file.parent.exists()

    with Db2SqliteEngine(db_file) as eng1:
        assert eng1.db_path == db_file
        assert not eng1.is_closed
        created = eng1.load_ddl(_DDL)
        assert created == ["ACCOUNT", "LEDGER"]
        # Calling load_ddl a second time on the same engine is idempotent.
        assert eng1.load_ddl(_DDL, if_not_exists=True) == ["ACCOUNT", "LEDGER"]

        eng1.begin_step()
        res = eng1.execute_sql(
            "INSERT INTO BANK.ACCOUNT (ACCT_ID, CUST_NAME, BALANCE, OPEN_DATE) "
            "VALUES (:ID, :NAME, :BAL, :DT)",
            {"ID": 20, "NAME": "BOB", "BAL": 150.5, "DT": "06/15/2025"},
        )
        assert res.sqlcode == SQLCODE_OK
        eng1.commit_step()
    assert eng1.is_closed
    assert db_file.is_file()

    # Reopen from disk and re-register DB2 metadata without clobbering rows.
    with Db2SqliteEngine(db_file) as eng2:
        eng2.load_ddl(_DDL, if_not_exists=True)
        assert eng2.table_names() == ["BANK.ACCOUNT", "BANK.LEDGER"]
        rows = eng2.dump_table("BANK.ACCOUNT")
        assert len(rows) == 1
        # CHAR(10) blank-padding and USA->ISO date normalization persisted.
        assert rows[0]["ACCT_ID"] == 20
        assert rows[0]["CUST_NAME"] == "BOB       "
        assert rows[0]["BALANCE"] == 150.5
        assert rows[0]["OPEN_DATE"] == "2025-06-15"

        # DB2 DECIMAL scale/rounding & DATE metadata still active after reopen.
        eng2.begin_step()
        upd = eng2.execute_sql(
            "UPDATE BANK.ACCOUNT SET BALANCE = BALANCE + 0.25 WHERE OPEN_DATE = '06/15/2025'"
        )
        assert upd.sqlcode == SQLCODE_OK
        assert upd.sqlerrd3 == 1
        eng2.commit_step()
        assert eng2.dump_table("ACCOUNT")[0]["BALANCE"] == 150.75


def test_reopen_without_load_ddl_discovers_tables_and_pk_from_sqlite(
    tmp_path: Path,
) -> None:
    db_file = tmp_path / "persisted.sqlite"
    with Db2SqliteEngine(db_file) as eng1:
        eng1.load_ddl(_DDL)
        eng1.seed_rows(
            "BANK.ACCOUNT",
            [
                {"ACCT_ID": 30, "CUST_NAME": "CAROL", "BALANCE": 30.0},
                {"ACCT_ID": 10, "CUST_NAME": "ALICE", "BALANCE": 10.0},
            ],
        )

    # Reopen without load_ddl: table_names and snapshot_tables still work and exclude SYSDUMMY1.
    with Db2SqliteEngine(db_file) as eng2:
        assert eng2.table_names() == ["ACCOUNT", "LEDGER"]
        snap = eng2.snapshot_tables()
        assert list(snap.keys()) == ["ACCOUNT", "LEDGER"]
        assert [r["ACCT_ID"] for r in snap["ACCOUNT"]] == [10, 30]


def test_default_none_db_path_uses_memory() -> None:
    with Db2SqliteEngine(None) as eng:
        assert eng.db_path == ":memory:"
        eng.load_ddl(_DDL)
        assert eng.table_names() == ["BANK.ACCOUNT", "BANK.LEDGER"]


def test_step_commit_rollback_and_mid_step_commit_semantics(tmp_path: Path) -> None:
    db_file = tmp_path / "txn.sqlite"
    with Db2SqliteEngine(db_file) as eng:
        eng.load_ddl(_DDL)
        eng.seed_rows(
            "BANK.ACCOUNT",
            [{"ACCT_ID": 1, "CUST_NAME": "ALICE", "BALANCE": 100.0}],
        )

        # Step 1: uncommitted insert -> rollback_step reverts it.
        eng.begin_step()
        assert eng.in_transaction
        assert (
            eng.execute_sql(
                "INSERT INTO BANK.ACCOUNT (ACCT_ID, CUST_NAME, BALANCE) "
                "VALUES (2, 'TEMP', 50.00)"
            ).sqlcode
            == SQLCODE_OK
        )
        eng.rollback_step()
        assert not eng.in_transaction
        assert [r["ACCT_ID"] for r in eng.dump_table("ACCOUNT")] == [1]

        # Step 2: mid-step EXEC SQL COMMIT persists first write; abend rolls back only second write.
        eng.begin_step()
        assert (
            eng.execute_sql(
                "INSERT INTO BANK.ACCOUNT (ACCT_ID, CUST_NAME, BALANCE) "
                "VALUES (2, 'COMMITTED', 200.00)"
            ).sqlcode
            == SQLCODE_OK
        )
        assert eng.execute_sql("COMMIT").sqlcode == SQLCODE_OK
        assert not eng.in_transaction
        assert (
            eng.execute_sql(
                "INSERT INTO BANK.ACCOUNT (ACCT_ID, CUST_NAME, BALANCE) "
                "VALUES (3, 'ABENDED', 300.00)"
            ).sqlcode
            == SQLCODE_OK
        )
        assert eng.in_transaction
        eng.rollback_step()
        assert not eng.in_transaction
        assert [r["ACCT_ID"] for r in eng.dump_table("ACCOUNT")] == [1, 2]

        # Step 3: mid-step EXEC SQL COMMIT then clean exit -> commit_step is safe no-op.
        eng.begin_step()
        assert (
            eng.execute_sql(
                "UPDATE BANK.ACCOUNT SET BALANCE = 250.00 WHERE ACCT_ID = 2"
            ).sqlcode
            == SQLCODE_OK
        )
        assert eng.execute_sql("COMMIT").sqlcode == SQLCODE_OK
        eng.commit_step()
        assert not eng.in_transaction

        # Step 4: read-only step -> commit_step & rollback_step are safe.
        eng.begin_step()
        sel = eng.execute_sql(
            "SELECT BALANCE INTO :WS-BAL FROM BANK.ACCOUNT WHERE ACCT_ID = 2"
        )
        assert sel.sqlcode == SQLCODE_OK
        assert sel.outputs["WS-BAL"] == "250"
        eng.commit_step()
        assert not eng.in_transaction


def test_savepoint_and_with_hold_cursor_lifecycle() -> None:
    with Db2SqliteEngine() as eng:
        eng.load_ddl(_DDL)
        eng.seed_rows(
            "BANK.ACCOUNT",
            [
                {"ACCT_ID": 1, "CUST_NAME": "A", "BALANCE": 10.0},
                {"ACCT_ID": 2, "CUST_NAME": "B", "BALANCE": 20.0},
            ],
        )

        # Savepoint partial rollback inside an active transaction.
        eng.begin_step()
        eng.execute_sql(
            "INSERT INTO BANK.ACCOUNT (ACCT_ID, CUST_NAME, BALANCE) VALUES (3, 'C', 30.0)"
        )
        eng.savepoint("before_bad_write")
        eng.execute_sql(
            "INSERT INTO BANK.ACCOUNT (ACCT_ID, CUST_NAME, BALANCE) VALUES (4, 'D', 40.0)"
        )
        eng.rollback_to_savepoint("before_bad_write")
        eng.release_savepoint("before_bad_write")
        eng.commit()
        assert [r["ACCT_ID"] for r in eng.dump_table("ACCOUNT")] == [1, 2, 3]

        with pytest.raises(ValueError, match="invalid savepoint name"):
            eng.savepoint("bad; DROP TABLE ACCOUNT")

        # WITH HOLD cursor survives in-step commit() but closes on commit_step().
        eng.register_cursors(
            {
                "C1": "DECLARE C1 CURSOR WITH HOLD FOR "
                "SELECT ACCT_ID FROM BANK.ACCOUNT ORDER BY ACCT_ID"
            }
        )
        eng.begin_step()
        assert eng.execute_sql("OPEN C1").sqlcode == SQLCODE_OK
        r1 = eng.execute_sql("FETCH C1 INTO :WS-ID")
        assert r1.sqlcode == SQLCODE_OK and r1.outputs["WS-ID"] == "1"
        eng.commit()
        r2 = eng.execute_sql("FETCH C1 INTO :WS-ID")
        assert r2.sqlcode == SQLCODE_OK and r2.outputs["WS-ID"] == "2"
        eng.commit_step()
        # Cursor is closed after step ends.
        r3 = eng.execute_sql("FETCH C1 INTO :WS-ID")
        assert r3.sqlcode != SQLCODE_OK

        # Program 2 replaces C1 cleanly with its own declaration on LEDGER.
        eng.seed_rows("BANK.LEDGER", [{"SEQ_NO": 99, "ACCT_ID": 1, "AMOUNT": 5.0}])
        eng.register_cursors(
            {"C1": "DECLARE C1 CURSOR FOR SELECT SEQ_NO FROM BANK.LEDGER"},
            replace=True,
        )
        assert eng.execute_sql("OPEN C1").sqlcode == SQLCODE_OK
        r4 = eng.execute_sql("FETCH C1 INTO :WS-SEQ")
        assert r4.sqlcode == SQLCODE_OK and r4.outputs["WS-SEQ"] == "99"
        assert eng.execute_sql("FETCH C1 INTO :WS-SEQ").sqlcode == SQLCODE_NOT_FOUND
        eng.clear_cursors()
        assert eng.execute_sql("OPEN C1").sqlcode != SQLCODE_OK


def test_tables_read_and_written_lineage_tracking() -> None:
    with Db2SqliteEngine() as eng:
        eng.load_ddl(_DDL)
        eng.seed_rows(
            "BANK.ACCOUNT",
            [{"ACCT_ID": 1, "CUST_NAME": "ALICE", "BALANCE": 100.0}],
        )
        # Seeding and snapshotting do not pollute step lineage.
        assert eng.tables_read == set()
        assert eng.tables_written == set()
        _ = eng.snapshot_tables()
        assert eng.tables_read == set()
        assert eng.tables_written == set()

        eng.begin_step()
        # SYSDUMMY1 is excluded from lineage tracking.
        assert (
            eng.execute_sql("SELECT IBMREQD INTO :X FROM SYSIBM.SYSDUMMY1").sqlcode
            == SQLCODE_OK
        )
        assert eng.tables_read == set()

        # SELECT records read only.
        assert (
            eng.execute_sql(
                "SELECT BALANCE INTO :B FROM BANK.ACCOUNT WHERE ACCT_ID = 1"
            ).sqlcode
            == SQLCODE_OK
        )
        assert eng.tables_read == {"BANK.ACCOUNT"}
        assert eng.tables_written == set()

        # INSERT into LEDGER records write on LEDGER.
        assert (
            eng.execute_sql(
                "INSERT INTO BANK.LEDGER (SEQ_NO, ACCT_ID, AMOUNT) VALUES (1, 1, 25.00)"
            ).sqlcode
            == SQLCODE_OK
        )
        assert eng.tables_written == {"BANK.LEDGER"}
        eng.commit_step()

        # Next step starts with fresh tracking sets.
        eng.begin_step()
        assert eng.tables_read == set()
        assert eng.tables_written == set()
        eng.commit_step()


def test_deterministic_snapshot_and_diff_table_snapshots() -> None:
    ddl_no_pk = """\
CREATE TABLE NOTES (
    TAG   VARCHAR(10),
    SCORE INTEGER,
    BODY  VARCHAR(20)
);
"""
    with Db2SqliteEngine() as eng_a, Db2SqliteEngine() as eng_b:
        for eng in (eng_a, eng_b):
            eng.load_ddl(_DDL)
            eng.load_ddl(ddl_no_pk)

        eng_a.seed_rows(
            "BANK.ACCOUNT",
            [
                {"ACCT_ID": 3, "CUST_NAME": "C", "BALANCE": 30.0},
                {"ACCT_ID": 1, "CUST_NAME": "A", "BALANCE": 10.0},
                {"ACCT_ID": 2, "CUST_NAME": "B", "BALANCE": 20.0},
            ],
        )
        eng_b.seed_rows(
            "BANK.ACCOUNT",
            [
                {"ACCT_ID": 2, "CUST_NAME": "B", "BALANCE": 20.0},
                {"ACCT_ID": 3, "CUST_NAME": "C", "BALANCE": 30.0},
                {"ACCT_ID": 1, "CUST_NAME": "A", "BALANCE": 10.0},
            ],
        )
        # Heterogeneous types including None in non-PK table sort deterministically.
        rows_no_pk = [
            {"TAG": "Z", "SCORE": 2, "BODY": "last"},
            {"TAG": None, "SCORE": None, "BODY": "nulls"},
            {"TAG": "A", "SCORE": 1, "BODY": "first"},
        ]
        eng_a.seed_rows("NOTES", rows_no_pk)
        eng_b.seed_rows("NOTES", list(reversed(rows_no_pk)))

        snap_a = eng_a.snapshot_tables()
        snap_b = eng_b.dump_tables()
        assert snap_a == snap_b
        assert "SYSIBM.SYSDUMMY1" not in snap_a
        assert "SYSDUMMY1" not in snap_a
        assert [r["ACCT_ID"] for r in snap_a["BANK.ACCOUNT"]] == [1, 2, 3]
        # Must be JSON-serializable.
        json.dumps(snap_a)

        assert (
            diff_table_snapshots(snap_a["BANK.ACCOUNT"], snap_b["BANK.ACCOUNT"]) is None
        )

        # Value change diff.
        mutated = [dict(r) for r in snap_a["BANK.ACCOUNT"]]
        mutated[1]["BALANCE"] = 999.99
        diff_val = diff_table_snapshots(
            mutated, snap_a["BANK.ACCOUNT"], table="BANK.ACCOUNT"
        )
        assert diff_val is not None
        assert "table BANK.ACCOUNT:" in diff_val
        assert "row 2:" in diff_val
        assert "BALANCE" in diff_val

        # Extra row diff.
        with_extra = [
            *snap_a["BANK.ACCOUNT"],
            {"ACCT_ID": 4, "CUST_NAME": "D", "BALANCE": 40.0},
        ]
        diff_extra = diff_table_snapshots(with_extra, snap_a["BANK.ACCOUNT"])
        assert diff_extra is not None
        assert "expected 3 row(s), got 4 row(s)" in diff_extra
        assert "extra row 4:" in diff_extra

        # Missing row diff.
        diff_missing = diff_table_snapshots(
            snap_a["BANK.ACCOUNT"][:2], snap_a["BANK.ACCOUNT"]
        )
        assert diff_missing is not None
        assert "expected 3 row(s), got 2 row(s)" in diff_missing
        assert "missing row 3:" in diff_missing


def test_bare_use_real_sql_hybrid_override_and_shared_router(tmp_path: Path) -> None:
    prog = tmp_path / "BATCHSQL.cbl"
    prog.write_text(
        _fixed(
            [
                "IDENTIFICATION DIVISION.",
                "PROGRAM-ID. BATCHSQL.",
                "DATA DIVISION.",
                "WORKING-STORAGE SECTION.",
                "    EXEC SQL INCLUDE SQLCA END-EXEC.",
                "01  WS-ID    PIC S9(9) COMP VALUE 1.",
                "01  WS-BAL   PIC S9(7)V99 VALUE 0.",
                "PROCEDURE DIVISION.",
                "MAIN-PARA.",
                "    EXEC SQL",
                "        SELECT BALANCE INTO :WS-BAL",
                "        FROM BANK.ACCOUNT",
                "        WHERE ACCT_ID = :WS-ID",
                "    END-EXEC",
                "    EXEC SQL",
                "        CALL MY_STORED_PROC(:WS-ID)",
                "    END-EXEC",
                "    STOP RUN.",
            ]
        ),
        encoding="utf-8",
    )

    # Without a MOCK SQL override for the untranslatable CALL, bare USE REAL SQL refuses fail-closed.
    cut_refused = tmp_path / "refused.cut"
    cut_refused.write_text(
        'TESTSUITE "BATCHSQL"\nTESTCASE "step 1"\n'
        "    USE REAL SQL\n"
        "    PERFORM MAIN-PARA\n",
        encoding="utf-8",
    )
    checked_refused = run_static_checks(prog, cut_refused, [])
    assert not checked_refused.ok
    assert any("UNTRANSLATABLE_SQL" in p for p in checked_refused.problems)

    # With a targeted MOCK SQL override for CALL, SELECT routes to real DB2 while CALL stays mocked.
    cut_hybrid = tmp_path / "hybrid.cut"
    cut_hybrid.write_text(
        'TESTSUITE "BATCHSQL"\nTESTCASE "step 1"\n'
        "    USE REAL SQL\n"
        '    MOCK SQL "CALL MY_STORED_PROC"\n'
        "        MOVE 0 TO SQLCODE\n"
        "    END-MOCK\n"
        "    PERFORM MAIN-PARA\n",
        encoding="utf-8",
    )
    checked = run_static_checks(prog, cut_hybrid, [])
    assert checked.ok, checked.problems
    assert checked.uses_broker
    assert checked.suite is not None
    real_directives = [d for d in checked.suite.test_cases[0].mocks if d.real_sql]
    mock_directives = [d for d in checked.suite.test_cases[0].mocks if not d.real_sql]
    assert len(real_directives) == 1
    assert "SELECT BALANCE" in real_directives[0].key
    assert len(mock_directives) == 1
    assert "CALL MY_STORED_PROC" in mock_directives[0].key

    # Shared engine survives router.close() and serves subsequent steps.
    with Db2SqliteEngine() as shared:
        shared.load_ddl(_DDL)
        shared.seed_rows(
            "BANK.ACCOUNT",
            [{"ACCT_ID": 1, "CUST_NAME": "ALICE", "BALANCE": 123.45}],
        )
        router = RealSqlCaseRouter(
            checked.suite,
            tmp_path,
            declared_cursors(checked.lines or []),
            shared_engine=shared,
        )
        resp = router.handle(
            BrokerRequest(
                seq=1,
                category="SQL",
                key="SELECT",
                fields={
                    "__CASE": "001",
                    "SQL": "SELECT BALANCE INTO :WS-BAL FROM BANK.ACCOUNT WHERE ACCT_ID = :WS-ID",
                    "WS-ID#N": "1",
                },
            )
        )
        assert resp.status == "0"
        assert resp.fields["WS-BAL"] == "123.45"
        router.close()
        assert not shared.is_closed

        # build_shared_sql_handler wraps the same persistent engine and registers cursors.
        handler = build_shared_sql_handler(
            shared,
            {"C_ACCT": "DECLARE C_ACCT CURSOR FOR SELECT ACCT_ID FROM BANK.ACCOUNT"},
        )
        open_resp = handler.handle(
            BrokerRequest(
                seq=2, category="SQL", key="OPEN", fields={"SQL": "OPEN C_ACCT"}
            )
        )
        assert open_resp.status == "0"
        fetch_resp = handler.handle(
            BrokerRequest(
                seq=3,
                category="SQL",
                key="FETCH",
                fields={"SQL": "FETCH C_ACCT INTO :WS-ID"},
            )
        )
        assert fetch_resp.status == "0"
        assert fetch_resp.fields["WS-ID"] == "1"


def test_run_suite_external_broker_and_prepare_broker_not_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    prog = tmp_path / "STEP1.cbl"
    prog.write_text(
        _fixed(
            [
                "IDENTIFICATION DIVISION.",
                "PROGRAM-ID. STEP1.",
                "DATA DIVISION.",
                "WORKING-STORAGE SECTION.",
                "    EXEC SQL INCLUDE SQLCA END-EXEC.",
                "01  WS-BAL   PIC S9(7)V99 VALUE 0.",
                "PROCEDURE DIVISION.",
                "MAIN-PARA.",
                "    EXEC SQL",
                "        SELECT BALANCE INTO :WS-BAL",
                "        FROM BANK.ACCOUNT WHERE ACCT_ID = 1",
                "    END-EXEC",
                "    STOP RUN.",
            ]
        ),
        encoding="utf-8",
    )
    cut = tmp_path / "STEP1.cut"
    cut.write_text(
        'TESTSUITE "STEP1"\nTESTCASE "step S1"\n'
        "    USE REAL SQL\n"
        "    PERFORM MAIN-PARA\n",
        encoding="utf-8",
    )

    seen_brokers: list[Any] = []
    closed_calls: list[str] = []

    class FakeExternalBroker:
        def handle(self, request: BrokerRequest) -> BrokerResponse:
            return BrokerResponse(seq=request.seq, status="0")

        def close(self) -> None:
            closed_calls.append("closed")

    def fake_compile(src: Path, **_kwargs: Any) -> Any:
        bin_path = src.with_suffix(".bin")
        bin_path.write_bytes(b"")
        return SimpleNamespace(
            success=True, binary_path=bin_path, stderr="", returncode=0
        )

    def fake_run_binary(
        _bin: Path,
        *,
        timeout_seconds: int = 30,
        trace_path: Path | None = None,
        broker_handler: Any = None,
    ) -> ExecutionResult:
        seen_brokers.append(broker_handler)
        stdout = (
            "__LUCILLE__ TESTSUITE: STEP1\n"
            "__LUCILLE__ CASE 001 START: step S1\n"
            "__LUCILLE__ RC 001: 0\n"
            "__LUCILLE__ CASE 001 END\n"
            "__LUCILLE__ SUMMARY: RUN=1 FAILURES=0\n"
        )
        return ExecutionResult(exit_code=0, stdout=stdout, stderr="")

    fake_toolchain = SimpleNamespace(
        WORK_ROOT=None,
        ToolchainNotAvailableError=RuntimeError,
        ensure_toolchain=lambda: None,
        compile_source=fake_compile,
        run_binary=fake_run_binary,
    )
    monkeypatch.setattr("lucille.mock.runtime.toolchain.active", lambda: fake_toolchain)

    # 1. Direct broker_handler on RunSuiteRequest (2-arg ENGINE.run preserved).
    ext = FakeExternalBroker()
    req1 = RunSuiteRequest(
        program=str(prog), cut=str(cut), return_codes=True, broker_handler=ext
    )
    assert not _can_rerun_left_over_cases(req1)
    buf1 = io.StringIO()
    res1 = ENGINE.run(req1, out=buf1)
    assert res1.exit_code == OK, buf1.getvalue()
    assert seen_brokers == [ext]
    assert closed_calls == []

    # 2. prepare_broker factory receives StaticCheckResult and returns broker (not closed).
    seen_checked: list[StaticCheckResult] = []
    ext2 = FakeExternalBroker()

    def make_broker(checked: StaticCheckResult) -> FakeExternalBroker:
        seen_checked.append(checked)
        assert checked.uses_broker
        assert checked.lines is not None
        assert checked.parse_result is not None
        return ext2

    req2 = RunSuiteRequest(
        program=str(prog), cut=str(cut), return_codes=True, prepare_broker=make_broker
    )
    assert not _can_rerun_left_over_cases(req2)
    buf2 = io.StringIO()
    res2 = run_suite(req2, out=buf2)
    assert res2.exit_code == OK, buf2.getvalue()
    assert len(seen_checked) == 1
    assert seen_brokers == [ext, ext2]
    assert closed_calls == []


def test_run_suite_real_ims_forwards_to_static_checks_and_prepare_broker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    prog = tmp_path / "IMSBAT.cbl"
    prog.write_text(
        _fixed(
            [
                "IDENTIFICATION DIVISION.",
                "PROGRAM-ID. IMSBAT.",
                "DATA DIVISION.",
                "WORKING-STORAGE SECTION.",
                "01  WS-FUNC  PIC X(4) VALUE 'GU  '.",
                "01  WS-IO    PIC X(20) VALUE SPACES.",
                "LINKAGE SECTION.",
                "01  DB-PCB   PIC X(40).",
                "PROCEDURE DIVISION USING DB-PCB.",
                "MAIN-PARA.",
                "    CALL 'CBLTDLI' USING WS-FUNC DB-PCB WS-IO.",
                "    GOBACK.",
            ]
        ),
        encoding="utf-8",
    )
    cut = tmp_path / "IMSBAT.cut"
    cut.write_text(
        'TESTSUITE "IMSBAT"\nTESTCASE "step S1"\n    PERFORM MAIN-PARA\n',
        encoding="utf-8",
    )

    seen_checked: list[StaticCheckResult] = []
    seen_brokers: list[Any] = []

    class FakeImsBroker:
        def handle(self, request: BrokerRequest) -> BrokerResponse:
            return BrokerResponse(seq=request.seq, status="OK")

    ims_broker = FakeImsBroker()

    def make_broker(checked: StaticCheckResult) -> FakeImsBroker:
        seen_checked.append(checked)
        return ims_broker

    def fake_compile(src: Path, **_kwargs: Any) -> Any:
        bin_path = src.with_suffix(".bin")
        bin_path.write_bytes(b"")
        return SimpleNamespace(
            success=True, binary_path=bin_path, stderr="", returncode=0
        )

    def fake_run_binary(
        _bin: Path,
        *,
        timeout_seconds: int = 30,
        trace_path: Path | None = None,
        broker_handler: Any = None,
    ) -> ExecutionResult:
        seen_brokers.append(broker_handler)
        stdout = (
            "__LUCILLE__ TESTSUITE: IMSBAT\n"
            "__LUCILLE__ CASE 001 START: step S1\n"
            "__LUCILLE__ RC 001: 0\n"
            "__LUCILLE__ CASE 001 END\n"
            "__LUCILLE__ SUMMARY: RUN=1 FAILURES=0\n"
        )
        return ExecutionResult(exit_code=0, stdout=stdout, stderr="")

    fake_toolchain = SimpleNamespace(
        WORK_ROOT=None,
        ToolchainNotAvailableError=RuntimeError,
        ensure_toolchain=lambda: None,
        compile_source=fake_compile,
        run_binary=fake_run_binary,
    )
    monkeypatch.setattr("lucille.mock.runtime.toolchain.active", lambda: fake_toolchain)

    req = RunSuiteRequest(
        program=str(prog),
        cut=str(cut),
        return_codes=True,
        real_ims=True,
        prepare_broker=make_broker,
    )
    buf = io.StringIO()
    res = ENGINE.run(req, out=buf)
    assert res.exit_code == OK, buf.getvalue()
    assert len(seen_checked) == 1
    assert seen_checked[0].uses_broker
    assert seen_checked[0].uses_cics_session
    assert seen_brokers == [ims_broker]
