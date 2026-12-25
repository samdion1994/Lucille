"""Tier 1 isolated feature tests for M2 Runtime Emulators (DB2, VSAM, CICS, IMS/DL/I).

Covers M2 features:
  F08, F09, F10, F19, F24, F27, F36, F41, F44 (context managers & ts_pos),
  F47 (emulator EBCDIC deduplication).
"""

from __future__ import annotations

import copy
import datetime
import inspect
import sqlite3
import struct
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from pathlib import Path

import pytest

from lucille.mock.runtime import _ebcdic, db2_functions, vsam_store
from lucille.mock.runtime.cics_recovery import UnitOfWork
from lucille.mock.runtime.cics_session import (
    HOP_LIMIT_ABEND,
    RESP_INVREQ,
    RESP_LENGERR,
    RESP_NORMAL,
    CicsChainRunner,
    CicsSession,
    CicsUserTurn,
)
from lucille.mock.runtime.db2_functions import add_duration
from lucille.mock.runtime.db2_sqlite import (
    SQLCODE_DATETIME_ARITHMETIC,
    SQLCODE_DIVIDE_BY_ZERO,
    SQLCODE_NUMERIC_RANGE,
    SQLCODE_OK,
    Db2SqliteEngine,
    validate_db2_sql,
)
from lucille.mock.runtime.dli_store import (
    OK as DLI_OK,
)
from lucille.mock.runtime.dli_store import (
    DliDatabase,
    DliPcb,
    DliSegment,
    DliSegmentType,
)
from lucille.mock.runtime.ims_session import (
    ImsRun,
    ImsSession,
    ImsTransaction,
)
from lucille.mock.runtime.vsam_store import VsamFileSpec, VsamKeySpec, VsamStore
from tests.mock.e2e_improvements.conftest import (
    EXAMPLES_DIR,
    CicsWireDriver,
    ImsWireDriver,
)


def _build_two_level_dli_db() -> DliDatabase:
    root_type = DliSegmentType(
        name="ROOT",
        parent=None,
        length=10,
        level=1,
        key=(0, 4, True),
        fields={"KEY": (0, 4, "C")},
    )
    child_type = DliSegmentType(
        name="CHILD",
        parent="ROOT",
        length=12,
        level=2,
        key=(0, 4, True),
        fields={"KEY": (0, 4, "C")},
    )
    db = DliDatabase("TESTDB", [root_type, child_type])
    r1 = DliSegment("ROOT", bytearray(b"R001DATA1 "))
    assert db.insert(r1, None)
    assert db.insert(DliSegment("CHILD", bytearray(b"C001FIRST   ")), r1)
    assert db.insert(DliSegment("CHILD", bytearray(b"C002SECOND  ")), r1)
    assert db.insert(DliSegment("CHILD", bytearray(b"C003THIRD   ")), r1)
    r2 = DliSegment("ROOT", bytearray(b"R002DATA2 "))
    assert db.insert(r2, None)
    assert db.insert(DliSegment("CHILD", bytearray(b"C004FOURTH  ")), r2)
    assert db.insert(DliSegment("CHILD", bytearray(b"C005FIFTH   ")), r2)
    return db


def test_f08_cics_abend_aica_and_top_level_return_invoke_db2_hooks() -> None:
    """[F08] CICS ABEND, AICA hop limit, and top-level RETURN call rollback/syncpoint hooks."""
    syncpoints: list[int] = []
    rollbacks: list[int] = []
    session = CicsSession(
        on_syncpoint=lambda: syncpoints.append(1),
        on_rollback=lambda: rollbacks.append(1),
    )

    # Direct EXEC CICS ABEND invokes on_rollback exactly once.
    session.execute_command("ABEND", {"ABCODE": "E100"})
    assert len(rollbacks) == 1
    assert len(syncpoints) == 0

    # Top-level RETURN invokes on_syncpoint exactly once.
    session2_sync: list[int] = []
    session2_rb: list[int] = []
    session2 = CicsSession(
        on_syncpoint=lambda: session2_sync.append(1),
        on_rollback=lambda: session2_rb.append(1),
    )
    session2.execute_command("RETURN", {})
    assert len(session2_sync) == 1
    assert len(session2_rb) == 0

    # CicsChainRunner: AICA hop-limit abend invokes on_rollback once; normal turn invokes on_syncpoint once.
    aica_sync: list[int] = []
    aica_rb: list[int] = []
    aica_session = CicsSession(
        on_syncpoint=lambda: aica_sync.append(1),
        on_rollback=lambda: aica_rb.append(1),
    )
    aica_session.transid_to_program["LOOP"] = "LOOPPGM"

    def xctl_forever(program: str, sess: CicsSession, _broker: object) -> None:
        sess.execute_command("XCTL", {"PROGRAM": "LOOPPGM"})

    runner = CicsChainRunner(aica_session, xctl_forever, max_hops_per_turn=3)
    res = runner.run("LOOP", [CicsUserTurn("DFHENTER")])
    assert res.abend_code == HOP_LIMIT_ABEND
    assert len(aica_rb) == 1
    assert len(aica_sync) == 0

    norm_sync: list[int] = []
    norm_rb: list[int] = []
    norm_session = CicsSession(
        on_syncpoint=lambda: norm_sync.append(1),
        on_rollback=lambda: norm_rb.append(1),
    )
    norm_session.load_csd("DEFINE TRANSACTION(MAIN) GROUP(G1) PROGRAM(MAINPGM)\n")

    def finish_ok(program: str, sess: CicsSession, _broker: object) -> None:
        sess.execute_command("RETURN", {})

    norm_runner = CicsChainRunner(norm_session, finish_ok)
    norm_res = norm_runner.run("MAIN", [CicsUserTurn("DFHENTER")])
    assert norm_res.abend_code is None
    assert len(norm_sync) == 1
    assert len(norm_rb) == 0


def test_f09_dli_command_code_f_rewinds_gn_gnp_ghn_ghnp_and_preserves_gu() -> None:
    """[F09] DL/I *F backs up to first occurrence under parent on GN/GNP/GHN/GHNP."""
    db = _build_two_level_dli_db()
    pcb = DliPcb(db, procopt="A")

    # GU to R001, walk forward to C002, then GNP with *F must return C001.
    assert pcb.call("GU", b"", [b"ROOT    (KEY     = R001)"]).status == DLI_OK
    r1 = pcb.call("GNP", b"", [b"CHILD   "])
    assert (
        r1.status == DLI_OK
        and r1.io_area is not None
        and r1.io_area.startswith(b"C001")
    )
    r2 = pcb.call("GNP", b"", [b"CHILD   "])
    assert (
        r2.status == DLI_OK
        and r2.io_area is not None
        and r2.io_area.startswith(b"C002")
    )

    rewound = pcb.call("GNP", b"", [b"CHILD   *F "])
    assert rewound.status == DLI_OK
    assert rewound.io_area is not None and rewound.io_area.startswith(b"C001")

    # Advance again, then GN with *F backs up to first CHILD under current parent.
    pcb.call("GN", b"", [b"CHILD   "])
    gn_first = pcb.call("GN", b"", [b"CHILD   *F "])
    assert gn_first.status == DLI_OK
    assert gn_first.io_area is not None and gn_first.io_area.startswith(b"C001")

    # GHNP with *F holds the first child so REPL succeeds.
    pcb.call("GNP", b"", [b"CHILD   "])  # at C002
    held = pcb.call("GHNP", b"", [b"CHILD   *F "])
    assert held.status == DLI_OK
    assert held.io_area is not None and held.io_area.startswith(b"C001")
    repl = pcb.call("REPL", b"C001UPDATED ", [])
    assert repl.status == DLI_OK

    # GU with *F continues to retrieve first matching segment.
    gu_f = pcb.call("GU", b"", [b"ROOT    (KEY     = R001)", b"CHILD   *F "])
    assert gu_f.status == DLI_OK
    assert gu_f.io_area == b"C001UPDATED "


def test_f10_db2_udf_error_flags_are_thread_safe() -> None:
    """[F10] Concurrent DB2 divide-by-zero and range errors never leak across threads."""
    errors: list[str] = []

    def worker(kind: str) -> None:
        eng = Db2SqliteEngine()
        try:
            for _ in range(40):
                if kind == "div0":
                    res = eng.execute_sql("SELECT 1 / 0 INTO :X FROM SYSIBM.SYSDUMMY1")
                    if res.sqlcode != SQLCODE_DIVIDE_BY_ZERO:
                        errors.append(f"div0 got {res.sqlcode}")
                elif kind == "range":
                    res = eng.execute_sql(
                        "SELECT DECIMAL(999999, 3, 0) INTO :X FROM SYSIBM.SYSDUMMY1"
                    )
                    if res.sqlcode != SQLCODE_NUMERIC_RANGE:
                        errors.append(f"range got {res.sqlcode}")
                else:
                    res = eng.execute_sql("SELECT 42 INTO :X FROM SYSIBM.SYSDUMMY1")
                    if res.sqlcode != SQLCODE_OK:
                        errors.append(f"ok got {res.sqlcode}")
        finally:
            eng.close()

    with ThreadPoolExecutor(max_workers=6) as pool:
        list(pool.map(worker, ["div0", "range", "ok", "div0", "range", "ok"]))
    assert errors == []


def test_f19_wire_edge_cases_negative_offset_invalid_hex_container_and_ims() -> None:
    """[F19] WireTask clamps negative offset/room, flags invalid hex, surfaces DliCall.problem & DISPLAY abend."""
    # (a) WireTask._get negative offset must not leak tail bytes via negative slice.
    wire = CicsWireDriver()
    wire.session.commarea = "ABCDEFGH"
    assert wire.start_task().status == "0"
    neg_resp = wire.send("GET", N="COMMAREA", O="-3", M="8")
    if neg_resp.status == "0":
        raw = bytes.fromhex(neg_resp.fields["X"])[: int(neg_resp.fields["T"])]
        assert raw != b"FGH"
        assert raw.startswith(b"ABC")
    else:
        assert neg_resp.status != "0"

    # (b) WireTask._put invalid hex must not silently succeed with 0 problems.
    wire2 = CicsWireDriver()
    assert wire2.start_task().status == "0"
    bad_put = wire2.send("PUT", N="FROM", X="ZZZZ")
    assert bad_put.status != "0" or len(wire2.journal.problems) > 0

    # (c) CicsTask GET CONTAINER with negative INTOLEN must not negative-slice.
    wire3 = CicsWireDriver()
    assert wire3.start_task().status == "0"
    wire3.put("FROM", b"HELLO_WORLD")
    assert (
        wire3.command("PUT", CONTAINER="C1", CHANNEL="CH1", FROMLENGTH="11")
        == RESP_NORMAL
    )
    resp_neg = wire3.command("GET", CONTAINER="C1", CHANNEL="CH1", INTOLEN="-3")
    if resp_neg in (RESP_NORMAL, RESP_LENGERR):
        got = wire3.get("INTO", limit=50)
        assert got != b"HELLO_WO"
        assert got in (b"", b"HELLO_WORLD")
    else:
        assert resp_neg == RESP_INVREQ

    # (d) ImsTask surfaces non-"not emulated" DliCall.problem (e.g. AM on PROCOPT=G ISRT)
    # and (e) decodes DISPLAY numeric ABEND code on ILBOABN0 while keeping binary intact.
    ims_example = EXAMPLES_DIR / "ims-screens"
    sess = ImsSession()
    sess.load_mfs(ims_example / "mfs" / "ACCTMFS.mfs")
    sess.load_psb(ims_example / "psb" / "ACCTINQ.psb")
    sess.load_dbd(ims_example / "dbd" / "ACCTDB.dbd")
    sess.load_stage1(ims_example / "ims" / "ACCTGEN.gen")

    run_prob = ImsRun(ImsTransaction("ACCTINQ", "ACCTINQ"), sess)
    drv_prob = ImsWireDriver(
        run_prob, program="ACCTINQ", using=("IO-PCB", "ALT-PCB", "ACCT-PCB")
    )
    # ACCTINQ's ACCT-PCB has PROCOPT=G (read-only); ISRT returns AM with a diagnostic problem.
    drv_prob.call(
        ("FUNC", b"ISRT"),
        ("ACCT-PCB", b" " * 46),
        ("IOAREA", b"100099NEW ACCOUNT"),
        ("SSA", b"ACCOUNT "),
    )
    assert len(drv_prob.journal.problems) > 0

    # DISPLAY numeric abend code "0100" -> "U0100"
    run_disp = ImsRun(ImsTransaction("ACCTINQ", "ACCTINQ"), sess)
    drv_disp = ImsWireDriver(run_disp, program="ACCTINQ", using=("IO-PCB",))
    drv_disp.call(("CODE", b"0100"), interface="ILBOABN0")
    assert run_disp.abend_code == "U0100"

    # Binary 4-byte big-endian abend code 100 -> "U0100"
    run_bin = ImsRun(ImsTransaction("ACCTINQ", "ACCTINQ"), sess)
    drv_bin = ImsWireDriver(run_bin, program="ACCTINQ", using=("IO-PCB",))
    drv_bin.call(("CODE", struct.pack(">i", 100)), interface="ILBOABN0")
    assert run_bin.abend_code == "U0100"


def test_f24_db2_translation_decimal_division_ebcdic_cte_for_update_durations_seed() -> (
    None
):
    """[F24] DB2-on-SQLite fixes DECIMAL(p,0) division, EBCDIC UPDATE/IN, FOR UPDATE+FETCH FIRST, WITH CTE, duration aliases/units, and seed_rows commit."""
    eng = Db2SqliteEngine()
    try:
        eng.load_ddl(
            """
            CREATE TABLE T_DEC (
                ID INTEGER NOT NULL,
                A DECIMAL(5, 0),
                B DECIMAL(5, 0),
                CODE CHAR(4)
            );
            CREATE TABLE T_REF (
                K CHAR(4),
                V INTEGER
            );
            """
        )
        eng.seed_rows(
            "T_DEC",
            [
                {"ID": 1, "A": 5, "B": 2, "CODE": "A001"},
                {"ID": 2, "A": 7, "B": 2, "CODE": "9001"},
                {"ID": 3, "A": 9, "B": 2, "CODE": "B001"},
            ],
        )
        eng.seed_rows("T_REF", [{"K": "A001", "V": 100}])

        # 1. DECIMAL(5,0) division preserves fractional result (2.5, not integer 2).
        r_div = eng.execute_sql("SELECT A / B INTO :RES FROM T_DEC WHERE ID = 1")
        assert r_div.sqlcode == SQLCODE_OK
        assert Decimal(str(r_div.outputs["RES"])) == Decimal("2.5")

        # 2. WITH CTE passes validation and executes.
        cte_sql = (
            "WITH POS AS (SELECT ID, A FROM T_DEC WHERE A > 5) "
            "SELECT SUM(A) INTO :TOT FROM POS"
        )
        assert validate_db2_sql(cte_sql) is None
        r_cte = eng.execute_sql(cte_sql)
        assert r_cte.sqlcode == SQLCODE_OK
        assert Decimal(str(r_cte.outputs["TOT"])) == Decimal("16")

        # 3. FOR UPDATE + FETCH FIRST 2 ROWS ONLY preserves LIMIT 2.
        r_cur = eng.execute_sql(
            "DECLARE C1 CURSOR FOR SELECT ID FROM T_DEC ORDER BY ID "
            "FOR UPDATE FETCH FIRST 2 ROWS ONLY"
        )
        assert r_cur.sqlcode == SQLCODE_OK
        assert eng.execute_sql("OPEN C1").sqlcode == SQLCODE_OK
        fetched: list[int] = []
        for _ in range(5):
            fr = eng.execute_sql("FETCH C1 INTO :VID")
            if fr.sqlcode != SQLCODE_OK:
                break
            fetched.append(int(fr.outputs["VID"]))
        assert fetched == [1, 2]

        # 4. Alias named DAY / YEAR (both AS and bare alias) not corrupted by rewrite_durations.
        r_alias = eng.execute_sql(
            "SELECT ID + 1 AS DAY, ID - 1 AS YEAR INTO :D, :Y FROM T_DEC WHERE ID = 2"
        )
        assert r_alias.sqlcode == SQLCODE_OK
        assert int(r_alias.outputs["D"]) == 3
        assert int(r_alias.outputs["Y"]) == 1

        r_bare_alias = eng.execute_sql(
            "SELECT ID + 1 DAY, ID - 1 YEAR INTO :D, :Y FROM T_DEC WHERE ID = 2"
        )
        assert r_bare_alias.sqlcode == SQLCODE_OK
        assert int(r_bare_alias.outputs["D"]) == 3
        assert int(r_bare_alias.outputs["Y"]) == 1

        # 5. EBCDIC compare on UPDATE with subquery WHERE & left-hand literal ('9' > 'A' in EBCDIC).
        r_upd = eng.execute_sql(
            "UPDATE T_DEC SET A = (SELECT MAX(V) FROM T_REF WHERE K = 'A001') "
            "WHERE '9' > SUBSTR(CODE, 1, 1)"
        )
        assert r_upd.sqlcode == SQLCODE_OK
        rows = {row["ID"]: row["A"] for row in eng.dump_table("T_DEC")}
        assert int(rows[1]) == 100  # 'A' < '9' in EBCDIC -> updated
        assert int(rows[2]) == 7  # '9' == '9' -> untouched
        assert int(rows[3]) == 100  # 'B' < '9' in EBCDIC -> updated

        # 6. add_duration rejects invalid unit/type combinations with ValueError -> SQLCODE -182.
        with pytest.raises(ValueError):
            add_duration("10.30.00", 1, "YEAR")
        with pytest.raises(ValueError):
            add_duration("2026-01-15", 1, "HOUR")
        assert (
            eng.execute_sql(
                "SELECT TIME('10.30.00') + 1 YEAR INTO :V FROM SYSIBM.SYSDUMMY1"
            ).sqlcode
            == SQLCODE_DATETIME_ARITHMETIC
        )
        assert (
            eng.execute_sql(
                "SELECT DATE('2026-01-15') + 1 HOUR INTO :V FROM SYSIBM.SYSDUMMY1"
            ).sqlcode
            == SQLCODE_DATETIME_ARITHMETIC
        )

        # 7. seed_rows commits even when called while engine has an active transaction.
        eng.execute_sql("INSERT INTO T_REF (K, V) VALUES ('UNCM', 1)")
        eng.seed_rows("T_REF", [{"K": "SEED", "V": 99}])
        eng.execute_sql("ROLLBACK")
        ref_keys = {row["K"].strip() for row in eng.dump_table("T_REF")}
        assert "SEED" in ref_keys
    finally:
        eng.close()


def test_f27_ims_clock_uses_fixed_now_and_cics_reqid_eibtaskn_parity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """[F27] ImsSession.clock honors LUCILLE_MOCK_CURRENT_DATE; non-int REQID -> INVREQ; EIBTASKN increments & EIBTRMID is configurable."""
    monkeypatch.setenv("LUCILLE_MOCK_CURRENT_DATE", "2027/06/20 14:45:00.00")
    ims_sess = ImsSession()
    assert ims_sess.clock() == datetime.datetime(2027, 6, 20, 14, 45, 0)

    store = VsamStore()
    store.define_file(VsamFileSpec("CUSTF", 20, VsamKeySpec("PK", 0, 4)))
    store.stage_records("CUSTF", [b"0001ALICE".ljust(20)])
    sess = CicsSession(vsam_store=store)
    resp, _ = sess.execute_command(
        "STARTBR", {"FILE": "CUSTF", "RIDFLD": "0001", "REQID": "NOTANINT"}
    )
    assert resp == RESP_INVREQ

    # Two consecutive top-level tasks with 0 commands executed must have distinct incrementing EIBTASKN.
    w1 = CicsWireDriver(sess, program="P1")
    assert w1.start_task().status == "0"
    t1 = w1.number("EIBTASKN")

    w2 = CicsWireDriver(sess, program="P2")
    assert w2.start_task().status == "0"
    t2 = w2.number("EIBTASKN")

    assert t1 is not None and t2 is not None
    assert t2 > t1

    # Default EIBTRMID is a 4-byte terminal ID and must be configurable via CicsSession (not hardcoded).
    assert w1.get("EIBTRMID", limit=4) == b"T001"
    init_params = inspect.signature(CicsSession.__init__).parameters
    term_candidates = ("termid", "terminal_id", "eibtrmid", "trmid")
    term_param = next((p for p in term_candidates if p in init_params), None)
    if term_param is not None:
        sess_term = CicsSession(**{term_param: "T999"})  # type: ignore[arg-type]
    else:
        sess_term = CicsSession()
        term_attr = next((a for a in term_candidates if hasattr(sess_term, a)), None)
        assert term_attr is not None, (
            "CicsSession must expose a configurable terminal ID for EIBTRMID"
        )
        setattr(sess_term, term_attr, "T999")
    w_term = CicsWireDriver(sess_term, program="P3")
    assert w_term.start_task().status == "0"
    assert w_term.get("EIBTRMID", limit=4) == b"T999"


def test_f36_vsam_indexed_order_key_and_cics_delete_generic_cursor_cleanup() -> None:
    """[F36] VsamStore maintains an indexed order_key BLOB column and DELETE GENERIC cleans up its scan cursor."""
    store = VsamStore()
    try:
        store.define_file(
            VsamFileSpec(
                "ACCTS",
                24,
                VsamKeySpec("PK", 0, 6),
                alternate_keys=(VsamKeySpec("ALT", 6, 4, duplicates=True),),
            )
        )
        # Verify order_key column exists in SQLite schema and is indexed.
        cols = {
            row[1]
            for row in store._conn.execute("PRAGMA table_info(vsam_records)").fetchall()
        }
        assert "order_key" in cols
        indexes = store._conn.execute(
            "SELECT sql FROM sqlite_master WHERE type='index' AND sql IS NOT NULL"
        ).fetchall()
        assert any("order_key" in str(row[0]).lower() for row in indexes)

        # Stage EBCDIC-sensitive keys and verify browse order ('A' < 'Z' < '0' < '9').
        records = [
            b"900001GRP1DATA".ljust(24),
            b"000001GRP1DATA".ljust(24),
            b"Z00001GRP2DATA".ljust(24),
            b"A00001GRP2DATA".ljust(24),
            b"AB0001GRP3DATA".ljust(24),
            b"AB0002GRP3DATA".ljust(24),
        ]
        store.stage_records("ACCTS", records)
        store.open("ACCTS", "I-O")
        assert store.start("ACCTS", b"\x00" * 6, op=">=").status == "00"
        ordered_keys: list[bytes] = []
        while True:
            res = store.read_next("ACCTS")
            if res.status != "00" or res.record is None:
                break
            ordered_keys.append(res.record[:6])
        # Code page 037 order: letters before digits, and within a key
        # "B" (X'C2') before "0" (X'F0'), so AB0001 comes before A00001.
        assert ordered_keys == [
            b"AB0001",
            b"AB0002",
            b"A00001",
            b"Z00001",
            b"000001",
            b"900001",
        ]

        # CICS DELETE GENERIC deletes matching records without leaking _GENERIC_SCAN cursor.
        sess = CicsSession(vsam_store=store)
        resp, out = sess.execute_command(
            "DELETE",
            {"FILE": "ACCTS", "RIDFLD": "AB", "GENERIC": "1", "KEYLENGTH": "2"},
        )
        assert resp == RESP_NORMAL
        assert int(out.get("NUMREC", "0")) == 2
        leaked = [
            k
            for k in store._cursors
            if any(
                isinstance(part, str) and "\x00generic-delete" in part.lower()
                for part in (k if isinstance(k, tuple) else (k,))
            )
        ]
        assert leaked == []
    finally:
        store.close_store()


def test_f41_db2_consolidated_table_triggers_and_ims_lazy_cow_snapshots(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """[F41] DB2 uses <=2 triggers per table (not 2 per column); IMS defers deep-copy until mutation."""
    eng = Db2SqliteEngine()
    try:
        eng.load_ddl(
            """
            CREATE TABLE WIDE_T (
                C1 CHAR(6),
                C2 CHAR(8),
                V1 VARCHAR(10),
                V2 VARCHAR(12),
                D1 DECIMAL(7, 2),
                D2 DECIMAL(9, 3)
            );
            """
        )
        trig_count = eng._conn.execute(
            "SELECT COUNT(*) FROM sqlite_master WHERE type='trigger' AND tbl_name='WIDE_T'"
        ).fetchone()[0]
        assert trig_count <= 2

        # Verify column semantics still hold on INSERT and UPDATE.
        eng.execute_sql(
            "INSERT INTO WIDE_T (C1, C2, V1, V2, D1, D2) "
            "VALUES ('AB', 'XY', 'HELLO   ', 'WORLD  ', 12.349, 1.2349)"
        )
        row = eng.dump_table("WIDE_T")[0]
        assert row["C1"] == "AB    "
        assert row["C2"] == "XY      "
        assert Decimal(str(row["D1"])) == Decimal("12.34")
    finally:
        eng.close()

    # IMS lazy CoW: read-only sync_point cycles do not eagerly deepcopy untouched DliDatabase.
    ims_example = EXAMPLES_DIR / "ims-screens"
    sess = ImsSession()
    sess.load_mfs(ims_example / "mfs" / "ACCTMFS.mfs")
    sess.load_psb(ims_example / "psb" / "ACCTINQ.psb")
    sess.load_psb(ims_example / "psb" / "ACCTDEP.psb")
    sess.load_dbd(ims_example / "dbd" / "ACCTDB.dbd")
    sess.load_stage1(ims_example / "ims" / "ACCTGEN.gen")
    lines = (ims_example / "data" / "acctdb.txt").read_bytes().split(b"\n")
    assert sess.databases["ACCTDB"].load_segments(lines) == []
    sess.start_format("ACCTOUT")

    deepcopy_calls = 0
    real_deepcopy = copy.deepcopy

    def counting_deepcopy(obj: object, memo: object = None) -> object:
        nonlocal deepcopy_calls
        deepcopy_calls += 1
        return real_deepcopy(obj, memo)  # type: ignore[arg-type]

    monkeypatch.setattr(copy, "deepcopy", counting_deepcopy)
    for _ in range(10):
        run = ImsRun(ImsTransaction("ACCTINQ", "ACCTINQ"), sess)
        run.sync_point()
    assert deepcopy_calls == 0

    # Once a segment IS mutated through ImsTask/ImsWireDriver (write-capable PSB ACCTDEP),
    # backout() still restores exact pre-mutation database state under either CoW design.
    monkeypatch.undo()
    db = sess.databases["ACCTDB"]
    before_dump = db.dump()
    run_mut = ImsRun(ImsTransaction("ACCTDEP", "ACCTDEP"), sess)
    drv_mut = ImsWireDriver(run_mut, program="ACCTDEP", using=("IO-PCB", "ACCT-PCB"))
    rc_ins, ret_ins = drv_mut.call(
        ("FUNC", b"ISRT"),
        ("ACCT-PCB", b" " * 46),
        ("IOAREA", b"999999TEMP USER".ljust(60)),
        ("SSA", b"ACCOUNT "),
    )
    assert rc_ins == 0 and drv_mut.pcb_status(ret_ins, "ACCT-PCB") == DLI_OK
    assert db.dump() != before_dump
    run_mut.backout()
    assert db.dump() == before_dump


def test_f44_m2_context_managers_and_unit_of_work_ts_pos_backout() -> None:
    """[F44] Db2SqliteEngine and VsamStore support context managers; UnitOfWork.backout restores ts_pos."""
    with Db2SqliteEngine() as eng:
        res = eng.execute_sql("SELECT 7 INTO :V FROM SYSIBM.SYSDUMMY1")
        assert res.sqlcode == SQLCODE_OK
    with pytest.raises(sqlite3.ProgrammingError):
        eng._conn.execute("SELECT 1")

    with VsamStore() as store:
        store.define_file(VsamFileSpec("F1", 10, VsamKeySpec("PK", 0, 4)))
    with pytest.raises(sqlite3.ProgrammingError):
        store._conn.execute("SELECT 1")

    # UnitOfWork.backout accepts ts_positions (restoring it directly) and CicsSession restores TSQ read pos.
    sig = inspect.signature(UnitOfWork.backout)
    params = list(sig.parameters.values())
    assert len(params) >= 5  # self, store, ts_queues, td_queues, ts_positions
    uow = UnitOfWork()
    ts_queues: dict[str, list[str]] = {"RECQ": ["ITEM1", "ITEM2", "ITEM3"]}
    ts_pos: dict[str, int] = {"RECQ": 0}
    uow.before_ts_read(ts_pos, "RECQ")
    ts_pos["RECQ"] = 2
    ts_pos_param = params[4]
    if ts_pos_param.kind is inspect.Parameter.POSITIONAL_ONLY:
        uow.backout(None, ts_queues, {}, ts_pos)  # type: ignore[call-arg]
    else:
        uow.backout(None, ts_queues, {}, **{ts_pos_param.name: ts_pos})  # type: ignore[call-arg]
    assert ts_pos["RECQ"] == 0

    # Also verify opaque-box through CicsSession with recoverable TSMODEL + SYNCPOINT ROLLBACK.
    sess = CicsSession()
    sess.load_csd(
        "DEFINE TSMODEL(RECMOD) GROUP(G1) PREFIX(REC) LOCATION(AUXILIARY) RECOVERY(YES)\n"
    )
    assert (
        sess.execute_command("WRITEQ TS", {"QUEUE": "RECQ1", "FROM": "FIRST"})[0]
        == RESP_NORMAL
    )
    assert (
        sess.execute_command("WRITEQ TS", {"QUEUE": "RECQ1", "FROM": "SECOND"})[0]
        == RESP_NORMAL
    )
    assert sess.execute_command("SYNCPOINT", {})[0] == RESP_NORMAL
    rc1, out1 = sess.execute_command("READQ TS", {"QUEUE": "RECQ1", "NEXT": "1"})
    assert rc1 == RESP_NORMAL and out1["INTO"] == "FIRST"
    assert sess.execute_command("SYNCPOINT", {"ROLLBACK": "1"})[0] == RESP_NORMAL
    rc2, out2 = sess.execute_command("READQ TS", {"QUEUE": "RECQ1", "NEXT": "1"})
    assert rc2 == RESP_NORMAL and out2["INTO"] == "FIRST"


def test_f47_emulators_agree_with_shared_ebcdic_collation() -> None:
    """[F47] VsamStore and Db2SqliteEngine share runtime._ebcdic and agree identically on collation."""
    # Neither db2_functions nor vsam_store keeps a duplicate local EBCDIC cp037 table.
    assert not hasattr(db2_functions, "_EBCDIC_BYTES")
    assert not hasattr(db2_functions, "_ebcdic_bytes")
    assert db2_functions.EBCDIC_TABLE is _ebcdic.EBCDIC_TABLE
    assert not hasattr(vsam_store, "_ebcdic_table")
    vsam_src = Path(inspect.getfile(vsam_store)).read_text(encoding="utf-8")
    assert "runtime._ebcdic" in vsam_src or "._ebcdic" in vsam_src
    assert "def _ebcdic_table(" not in vsam_src
    if hasattr(vsam_store, "EBCDIC_TABLE"):
        assert vsam_store.EBCDIC_TABLE is _ebcdic.EBCDIC_TABLE

    samples = [b" ", b"a", b"z", b"A", b"Z", b"0", b"9"]
    expected_order = sorted(samples, key=_ebcdic.ebcdic_order)
    assert expected_order == [b" ", b"a", b"z", b"A", b"Z", b"0", b"9"]

    # VSAM ordering matches _ebcdic.
    store = VsamStore()
    try:
        store.define_file(VsamFileSpec("ORD", 4, VsamKeySpec("PK", 0, 1)))
        store.stage_records("ORD", [s.ljust(4) for s in reversed(samples)])
        vsam_order = [rec[:1] for rec in store.unload_records("ORD")]
        assert vsam_order == expected_order
    finally:
        store.close_store()

    # DB2 ORDER BY matches _ebcdic.
    eng = Db2SqliteEngine()
    try:
        eng.load_ddl("CREATE TABLE ORD_T (CH CHAR(1));")
        eng.seed_rows("ORD_T", [{"CH": s.decode("ascii")} for s in reversed(samples)])
        eng.execute_sql("DECLARE C_ORD CURSOR FOR SELECT CH FROM ORD_T ORDER BY CH")
        eng.execute_sql("OPEN C_ORD")
        db2_order: list[bytes] = []
        while True:
            r = eng.execute_sql("FETCH C_ORD INTO :V")
            if r.sqlcode != SQLCODE_OK:
                break
            db2_order.append(str(r.outputs["V"]).encode("ascii"))
        assert db2_order == expected_order
    finally:
        eng.close()
