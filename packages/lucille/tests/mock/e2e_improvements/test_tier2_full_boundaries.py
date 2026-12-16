"""Tier 2 boundary, malformed-input, concurrency, and error tests for M2–M6 features.

Covers edge cases across F08, F09, F10, F11, F12, F15, F18, F19, F20, F23, F24,
F27, F29, F30, F32, F35, F40, F52.
"""

from __future__ import annotations

import gc
import http.client
import inspect
import re
import socket
import struct
import subprocess
import sys
import threading
import time
import types
import weakref
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from pathlib import Path

import pytest

from lucille.cobol import parse_cobol
from lucille.cobol.api import normalize_fixed_format
from lucille.mock.agent import MockyToolError, MockyTools
from lucille.mock.analysis.mock_surface import MockSurface
from lucille.mock.analysis.refusal._gates import check_mock_body_line_length
from lucille.mock.analysis.refusal._reachability import (
    _flow_targets,
    _per_program,
)
from lucille.mock.cli.main import main as mock_main
from lucille.mock.dsl.parser import parse_cut
from lucille.mock.dsl.screen_script import parse_screens
from lucille.mock.jobstream.runner import JobOptions, run_job_stream
from lucille.mock.jobstream.utilities import control_statements, sort_data
from lucille.mock.model import MockTestSuite
from lucille.mock.report.l4_oracle import compare_mainframe_artifacts
from lucille.mock.report.results import parse_stdout
from lucille.mock.runtime import db2_exact, db2_functions
from lucille.mock.runtime.cics_session import (
    RESP_INVREQ,
    RESP_LENGERR,
    RESP_NORMAL,
    CicsChainRunner,
    CicsSession,
    CicsUserTurn,
)
from lucille.mock.runtime.db2_sqlite import (
    SQLCODE_DATETIME_ARITHMETIC,
    SQLCODE_DIVIDE_BY_ZERO,
    SQLCODE_NO_SUCH_TABLE,
    SQLCODE_NUMERIC_RANGE,
    SQLCODE_OK,
    Db2SqliteEngine,
)
from lucille.mock.runtime.dli_store import (
    GB as DLI_GB,
)
from lucille.mock.runtime.dli_store import (
    GE as DLI_GE,
)
from lucille.mock.runtime.dli_store import (
    GP as DLI_GP,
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
from lucille.mock.runtime.ims_session import ImsRun, ImsSession, ImsTransaction
from lucille.mock.runtime.vsam_store import VsamFileSpec, VsamKeySpec, VsamStore
from lucille.mock.runtime.wire_task import MAX_OPERAND
from lucille.mock.splicer.driver import build_driver
from lucille.mock.splicer.naming import TallyRegistry
from lucille.mock.splicer.orchestrator import _Splice
from lucille.mock.web import reports as web_reports
from lucille.mock.web import server as web_server
from tests.mock.e2e_improvements.conftest import (
    EXAMPLES_DIR,
    CicsWireDriver,
    ImsWireDriver,
    local_http_server,
)


def _dli_tree() -> DliDatabase:
    root_t = DliSegmentType("ROOT", None, 10, 1, (0, 4, True), {"KEY": (0, 4, "C")})
    child_t = DliSegmentType("CHILD", "ROOT", 10, 2, (0, 4, True), {"KEY": (0, 4, "C")})
    db = DliDatabase("B2DB", [root_t, child_t])
    r1 = DliSegment("ROOT", bytearray(b"R001DATA  "))
    assert db.insert(r1, None)
    assert db.insert(DliSegment("CHILD", bytearray(b"C001AAA   ")), r1)
    assert db.insert(DliSegment("CHILD", bytearray(b"C002BBB   ")), r1)
    assert db.insert(DliSegment("CHILD", bytearray(b"C003CCC   ")), r1)
    return db


def test_tier2_f08_cics_link_nested_return_no_early_syncpoint_and_abend_idempotency() -> (
    None
):
    """[F08] Nested LINK RETURN does not trigger on_syncpoint early; ABEND calls on_rollback once."""
    sync_calls: list[int] = []
    rb_calls: list[int] = []
    sess = CicsSession(
        on_syncpoint=lambda: sync_calls.append(1),
        on_rollback=lambda: rb_calls.append(1),
    )
    sess.transid_to_program["MAIN"] = "CALLER"

    # Simulate nested LINK depth > 0: inner RETURN must NOT invoke on_syncpoint.
    sess.link_depth = 1
    rc, _ = sess.execute_command("RETURN", {})
    assert rc == RESP_NORMAL
    assert sync_calls == []

    # Top-level RETURN now invokes on_syncpoint once.
    sess.link_depth = 0
    rc2, _ = sess.execute_command("RETURN", {})
    assert rc2 == RESP_NORMAL
    assert len(sync_calls) == 1

    # CicsChainRunner: program calls EXEC CICS ABEND -> on_rollback called ONCE (not twice!).
    rb_chain: list[int] = []
    sess_ab = CicsSession(on_rollback=lambda: rb_chain.append(1))
    sess_ab.transid_to_program["FAIL"] = "FAILPGM"

    def do_abend(program: str, s: CicsSession, _broker: object) -> None:
        s.execute_command("ABEND", {"ABCODE": "A999"})

    runner = CicsChainRunner(sess_ab, do_abend)
    res = runner.run("FAIL", [CicsUserTurn("DFHENTER")])
    assert res.abend_code == "A999"
    assert len(rb_chain) == 1


def test_tier2_f09_dli_f_unset_parentage_no_match_qualified_and_ghn_dlet() -> None:
    """[F09] DL/I *F boundary cases: unset parentage GP, no match GE/GB, qualified *F, GHN+DLET."""
    db = _dli_tree()
    pcb = DliPcb(db, procopt="A")

    # Unset parentage with GNP *F -> GP.
    assert pcb.call("GNP", b"", [b"CHILD   *F "]).status == DLI_GP

    # Position at C003 under R001, then qualified *F (KEY>=C002) rewinds to C002.
    assert pcb.call("GU", b"", [b"ROOT    (KEY     = R001)"]).status == DLI_OK
    pcb.call("GNP", b"", [b"CHILD   "])
    pcb.call("GNP", b"", [b"CHILD   "])
    pcb.call("GNP", b"", [b"CHILD   "])  # at C003
    q = pcb.call("GNP", b"", [b"CHILD   *F(KEY     >=C002)"])
    assert (
        q.status == DLI_OK and q.io_area is not None and q.io_area.startswith(b"C002")
    )

    # Qualified *F with no matching occurrence returns GE or GB.
    miss = pcb.call("GNP", b"", [b"CHILD   *F(KEY     = ZZZZ)"])
    assert miss.status in (DLI_GE, DLI_GB)

    # GHN *F holds first child C001 so DLET removes it cleanly.
    held = pcb.call("GHN", b"", [b"CHILD   *F "])
    assert (
        held.status == DLI_OK
        and held.io_area is not None
        and held.io_area.startswith(b"C001")
    )
    assert pcb.call("DLET", b"", []).status == DLI_OK
    # Now first child is C002.
    after = pcb.call("GNP", b"", [b"CHILD   *F "])
    assert (
        after.status == DLI_OK
        and after.io_area is not None
        and after.io_area.startswith(b"C002")
    )


def test_tier2_f10_db2_multithread_stress_and_stale_flag_isolation() -> None:
    """[F10] 4-thread x 30-iter stress plus direct stale UDF flag leak prevention."""
    # Trigger module-level UDF errors directly BEFORE running an unrelated failing SQL statement.
    with pytest.raises((ValueError, ArithmeticError, Exception)):
        db2_functions.decimal(999999, 2, 0)
    with pytest.raises((ZeroDivisionError, ValueError, ArithmeticError, Exception)):
        db2_exact.exact_binary("div")(1, 0)

    eng = Db2SqliteEngine()
    try:
        r_missing = eng.execute_sql("SELECT X INTO :V FROM NO_SUCH_TABLE_F10")
        assert r_missing.sqlcode == SQLCODE_NO_SUCH_TABLE
        assert r_missing.sqlcode not in (SQLCODE_DIVIDE_BY_ZERO, SQLCODE_NUMERIC_RANGE)
    finally:
        eng.close()

    mismatches: list[str] = []

    def stress(tid: int) -> None:
        local = Db2SqliteEngine()
        try:
            for i in range(30):
                mode = (tid + i) % 3
                if mode == 0:
                    r = local.execute_sql("SELECT 10 / 0 INTO :V FROM SYSIBM.SYSDUMMY1")
                    if r.sqlcode != SQLCODE_DIVIDE_BY_ZERO:
                        mismatches.append(f"t{tid}i{i}:div={r.sqlcode}")
                elif mode == 1:
                    r = local.execute_sql(
                        "SELECT DECIMAL(123456, 3, 0) INTO :V FROM SYSIBM.SYSDUMMY1"
                    )
                    if r.sqlcode != SQLCODE_NUMERIC_RANGE:
                        mismatches.append(f"t{tid}i{i}:rng={r.sqlcode}")
                else:
                    r = local.execute_sql("SELECT 9 INTO :V FROM SYSIBM.SYSDUMMY1")
                    if r.sqlcode != SQLCODE_OK:
                        mismatches.append(f"t{tid}i{i}:ok={r.sqlcode}")
        finally:
            local.close()

    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(stress, range(4)))
    assert mismatches == []


def test_tier2_f19_wire_overflow_negative_offset_intolen_and_ims_problem_decode() -> (
    None
):
    """[F19] MAX_OPERAND overflow, invalid hex, negative O/INTOLEN, IMS DISPLAY vs binary abend, DliCall.problem."""
    wire = CicsWireDriver()
    wire.session.commarea = "0123456789"
    assert wire.start_task().status == "0"

    # Negative offset never slices from end (use full M="10" so pre-fix returns b"89...").
    r_neg = wire.send("GET", N="COMMAREA", O="-2", M="10")
    if r_neg.status == "0":
        raw = bytes.fromhex(r_neg.fields["X"])[: int(r_neg.fields["T"])]
        assert not raw.startswith(b"89")
        assert raw.startswith(b"0123")
    else:
        assert r_neg.status != "0"

    # Overflowing MAX_OPERAND records a diagnostic problem instead of silent loss.
    big_chunk = b"A" * 8000
    for _ in range((MAX_OPERAND // 8000) + 2):
        wire.send("PUT", N="BIGBUF", X=big_chunk.hex())
    assert len(wire.journal.problems) > 0

    # Invalid hex recorded as problem or error.
    wire_hex = CicsWireDriver()
    assert wire_hex.start_task().status == "0"
    bad_hex = wire_hex.send("PUT", N="FROM", X="NOT_HEX!")
    assert bad_hex.status != "0" or len(wire_hex.journal.problems) > 0

    # Negative INTOLEN on GET CONTAINER does not negative-slice.
    wire_c = CicsWireDriver()
    assert wire_c.start_task().status == "0"
    wire_c.put("FROM", b"PAYLOAD123")
    assert (
        wire_c.command("PUT", CONTAINER="C", CHANNEL="CH", FROMLENGTH="10")
        == RESP_NORMAL
    )
    rc_c = wire_c.command("GET", CONTAINER="C", CHANNEL="CH", INTOLEN="-2")
    if rc_c in (RESP_NORMAL, RESP_LENGERR):
        got_c = wire_c.get("INTO", limit=50)
        assert got_c != b"PAYLOAD1"
        assert got_c in (b"", b"PAYLOAD123")
    else:
        assert rc_c == RESP_INVREQ

    # IMS CEE3ABD DISPLAY vs binary decode + unknown segment AC problem surfacing.
    ims_example = EXAMPLES_DIR / "ims-screens"
    sess = ImsSession()
    sess.load_mfs(ims_example / "mfs" / "ACCTMFS.mfs")
    sess.load_psb(ims_example / "psb" / "ACCTINQ.psb")
    sess.load_dbd(ims_example / "dbd" / "ACCTDB.dbd")
    sess.load_stage1(ims_example / "ims" / "ACCTGEN.gen")

    run_d = ImsRun(ImsTransaction("ACCTINQ", "ACCTINQ"), sess)
    drv_d = ImsWireDriver(
        run_d, program="ACCTINQ", using=("IO-PCB", "ALT-PCB", "ACCT-PCB")
    )
    drv_d.call(
        ("FUNC", b"GU  "),
        ("ACCT-PCB", b" " * 46),
        ("IOAREA", b" " * 40),
        ("SSA", b"NOSEG   "),
    )
    assert len(drv_d.journal.problems) > 0

    run_cee = ImsRun(ImsTransaction("ACCTINQ", "ACCTINQ"), sess)
    drv_cee = ImsWireDriver(run_cee, program="ACCTINQ", using=("IO-PCB",))
    drv_cee.call(("CODE", b"1234"), interface="CEE3ABD")
    assert run_cee.abend_code == "U1234"

    run_cee_bin = ImsRun(ImsTransaction("ACCTINQ", "ACCTINQ"), sess)
    drv_cee_bin = ImsWireDriver(run_cee_bin, program="ACCTINQ", using=("IO-PCB",))
    drv_cee_bin.call(("CODE", struct.pack(">i", 1234)), interface="CEE3ABD")
    assert run_cee_bin.abend_code == "U1234"


def test_tier2_f24_db2_decimal17_integer_trunc_nested_update_in_and_invalid_durations() -> (
    None
):
    """[F24] DECIMAL(17,0) exactness + INTEGER truncation + nested UPDATE/IN EBCDIC + FOR UPDATE OF + unknown duration unit."""
    eng = Db2SqliteEngine()
    try:
        eng.load_ddl(
            """
            CREATE TABLE BIGDEC (
                ID INTEGER,
                BIG17 DECIMAL(17, 0),
                DEC5 DECIMAL(5, 0),
                INT_A INTEGER,
                INT_B INTEGER,
                TAG CHAR(2)
            );
            CREATE TABLE AUX (
                K CHAR(2),
                VAL DECIMAL(5, 0)
            );
            """
        )
        eng.seed_rows(
            "BIGDEC",
            [
                {
                    "ID": 1,
                    "BIG17": 12345678901234567,
                    "DEC5": 5,
                    "INT_A": 5,
                    "INT_B": 2,
                    "TAG": "A1",
                },
                {
                    "ID": 2,
                    "BIG17": 12345678901234568,
                    "DEC5": 3,
                    "INT_A": 7,
                    "INT_B": 2,
                    "TAG": "91",
                },
                {
                    "ID": 3,
                    "BIG17": 12345678901234569,
                    "DEC5": 9,
                    "INT_A": 9,
                    "INT_B": 2,
                    "TAG": "B1",
                },
            ],
        )
        eng.seed_rows("AUX", [{"K": "A1", "VAL": 42}])

        # 17-digit DECIMAL(17,0) keeps exactness (no float64 rounding loss!).
        r17 = eng.execute_sql("SELECT BIG17 INTO :V FROM BIGDEC WHERE ID = 1")
        assert r17.sqlcode == SQLCODE_OK
        assert str(r17.outputs["V"]) == "12345678901234567"

        # INTEGER / INTEGER still truncates (5 / 2 == 2), while DECIMAL(5,0) / 2 == 2.5.
        r_int = eng.execute_sql("SELECT INT_A / INT_B INTO :V FROM BIGDEC WHERE ID = 1")
        assert r_int.sqlcode == SQLCODE_OK
        assert int(r_int.outputs["V"]) == 2
        r_dec = eng.execute_sql("SELECT DEC5 / 2 INTO :V FROM BIGDEC WHERE ID = 1")
        assert r_dec.sqlcode == SQLCODE_OK
        assert Decimal(str(r_dec.outputs["V"])) == Decimal("2.5")

        # UPDATE with subquery WHERE + IN (...) + left-hand literal EBCDIC.
        r_upd = eng.execute_sql(
            "UPDATE BIGDEC SET DEC5 = (SELECT VAL FROM AUX WHERE K = 'A1') "
            "WHERE TAG IN ('A1', 'B1') AND '9' > SUBSTR(TAG, 1, 1)"
        )
        assert r_upd.sqlcode == SQLCODE_OK
        rows = {r["ID"]: int(r["DEC5"]) for r in eng.dump_table("BIGDEC")}
        assert rows == {1: 42, 2: 3, 3: 42}

        # FOR UPDATE OF DEC5 FETCH FIRST 2 ROWS ONLY preserves LIMIT 2.
        assert (
            eng.execute_sql(
                "DECLARE C2 CURSOR FOR SELECT ID FROM BIGDEC ORDER BY ID "
                "FOR UPDATE OF DEC5 FETCH FIRST 2 ROWS ONLY"
            ).sqlcode
            == SQLCODE_OK
        )
        assert eng.execute_sql("OPEN C2").sqlcode == SQLCODE_OK
        got: list[int] = []
        while True:
            fr = eng.execute_sql("FETCH C2 INTO :VID")
            if fr.sqlcode != SQLCODE_OK:
                break
            got.append(int(fr.outputs["VID"]))
        assert got == [1, 2]

        # Unknown / incompatible duration units rejected with ValueError -> SQLCODE -182.
        with pytest.raises(ValueError):
            db2_functions.add_duration("2026-01-15", 1, "WEEK")
        with pytest.raises(ValueError):
            db2_functions.add_duration("10.00.00", 2, "DAYS")
        assert (
            eng.execute_sql(
                "SELECT TIME('10.00.00') + 2 DAYS INTO :V FROM SYSIBM.SYSDUMMY1"
            ).sqlcode
            == SQLCODE_DATETIME_ARITHMETIC
        )
    finally:
        eng.close()


def test_tier2_f27_non_int_reqid_variants_and_eibtaskn_across_link() -> None:
    """[F27] Non-integer REQID ('ABC', '1.5', '12X') returns RESP_INVREQ; empty REQID defaults to 0; LINK preserves caller EIBTASKN."""
    store = VsamStore()
    store.define_file(VsamFileSpec("F1", 10, VsamKeySpec("PK", 0, 4)))
    store.stage_records("F1", [b"0001DATA  "])
    sess = CicsSession(vsam_store=store)
    for bad_reqid in ("ABC", "1.5", "12X"):
        rc, _ = sess.execute_command(
            "STARTBR", {"FILE": "F1", "RIDFLD": "0001", "REQID": bad_reqid}
        )
        assert rc == RESP_INVREQ

    # Empty REQID defaults to REQID=0 (RESP_NORMAL); end browse before starting REQID="0".
    rc_empty, _ = sess.execute_command(
        "STARTBR", {"FILE": "F1", "RIDFLD": "0001", "REQID": ""}
    )
    assert rc_empty == RESP_NORMAL
    assert sess.execute_command("ENDBR", {"FILE": "F1"})[0] == RESP_NORMAL

    # Numeric "0" is valid.
    rc0, _ = sess.execute_command(
        "STARTBR", {"FILE": "F1", "RIDFLD": "0001", "REQID": "0"}
    )
    assert rc0 == RESP_NORMAL

    # Consecutive top-level tasks increment EIBTASKN; linked task (link_depth > 0) keeps caller's EIBTASKN.
    w1 = CicsWireDriver(sess, program="CALLER")
    assert w1.start_task().status == "0"
    n1 = w1.number("EIBTASKN")

    sess.link_depth = 1
    w_linked = CicsWireDriver(sess, program="CALLEE")
    assert w_linked.start_task().status == "0"
    n_linked = w_linked.number("EIBTASKN")
    assert n_linked == n1

    sess.link_depth = 0
    w2 = CicsWireDriver(sess, program="NEXT")
    assert w2.start_task().status == "0"
    n2 = w2.number("EIBTASKN")
    assert n1 is not None and n2 is not None and n2 > n1


def _make_splice(lines: list[str]) -> _Splice:
    suite = MockTestSuite(name="S")
    return _Splice(
        lines=list(lines),
        boundaries=[],
        surface=MockSurface(),
        suite=suite,
        registry=TallyRegistry(suite),
        file_status_fields=None,
        trace=False,
        column_offset=0,
        behaviour=False,
        site_markers=False,
    )


def test_tier2_f11_splice_overlap_and_midspan_insert_raise_value_error() -> None:
    """[F11] Overlapping spans [5,8]/[7,10] and mid-span insert at line 6 raise ValueError."""
    lines = [f"       LINE-{i}." for i in range(1, 15)]

    s1 = _make_splice(lines)
    s1.spans.append((5, 8, ["       REP-A."]))
    s1.spans.append((7, 10, ["       REP-B."]))
    with pytest.raises(ValueError):
        s1.apply()

    s2 = _make_splice(lines)
    s2.spans.append((5, 8, ["       REP-A."]))
    s2.insertions.append((6, ["       INS-MID."]))
    with pytest.raises(ValueError):
        s2.apply()


def test_tier2_f12_midline_value_end_and_spoofed_marker_with_token() -> None:
    """[F12] Multi-line continuation ending mid-line preserves prefix; spoofed VALUE-END ignored under token."""
    tok = "SEC88"
    suite = parse_cut(
        'TESTSUITE "S"\n'
        'TESTCASE "spoof"\n'
        "    PERFORM 0000-MAIN\n"
        '    EXPECT X TO BE "A"\n'
    )
    driver_sig = inspect.signature(build_driver)
    tok_param = (
        "token"
        if "token" in driver_sig.parameters
        else "frame_token"
        if "frame_token" in driver_sig.parameters
        else None
    )
    assert tok_param is not None, (
        f"build_driver missing 'token' parameter: {driver_sig}"
    )
    art = build_driver(suite, [], TallyRegistry(suite), **{tok_param: tok})  # type: ignore[arg-type]
    match = re.search(r'"([^"]*)TESTSUITE:', "\n".join(art.procedure_lines))
    assert match is not None and tok in match.group(1)
    prefix = match.group(1)

    stdout = (
        f"{prefix}TESTSUITE: S\n"
        f"{prefix}CASE 001 START: spoof\n"
        f'{prefix}CASE 001 FAIL: EXPECT X TO BE "A", GOT: part1\n'
        "__LUCILLE__ VALUE-END\n"
        f"part2-before-end{prefix}VALUE-END\n"
        f"{prefix}CASE 001 END\n"
        f"{prefix}SUMMARY: RUN=1 FAILURES=1\n"
    )
    res = parse_stdout(stdout, token=tok)
    assert len(res.results) == 1
    reason = res.results[0].failure_reasons[0]
    assert "__LUCILLE__ VALUE-END" in reason
    assert "part2-before-end" in reason


def test_tier2_f15_overlong_non_splittable_vs_splittable_600_char_literal() -> None:
    """[F15] Non-splittable >512B MOVE is refused, while splittable 600-char string literal is allowed."""
    lit600 = "X" * 600
    splittable = parse_cut(
        'TESTSUITE "SplitOk"\n'
        'TESTCASE "c1"\n'
        f'    MOVE "{lit600}" TO WS-BIG\n'
        "    PERFORM 0000-MAIN\n"
        '    EXPECT WS-BIG TO BE "A"\n'
    )
    assert check_mock_body_line_length(splittable) == []

    bad_ident = "WS-" + ("Z" * 520)
    non_splittable = parse_cut(
        'TESTSUITE "NoSplit"\n'
        'TESTCASE "c1"\n'
        f"    MOVE 1 TO {bad_ident}\n"
        "    PERFORM 0000-MAIN\n"
        "    EXPECT WS-X TO BE 1\n"
    )
    assert any(
        r.code == "MOCK_LINE_TOO_LONG"
        for r in check_mock_body_line_length(non_splittable)
    )


def test_tier2_f20_web_stalled_post_timeout_and_cache_isolation_across_roots(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """[F20] Slow stalled POST times out cleanly; /api/reports cache isolates distinct roots."""
    root_a = tmp_path / "rootA"
    root_b = tmp_path / "rootB"
    root_a.mkdir()
    root_b.mkdir()
    (root_a / "alpha.report.html").write_text("<html>a</html>", encoding="utf-8")
    (root_b / "beta.report.html").write_text("<html>b</html>", encoding="utf-8")

    # DashboardHandler must define a positive default socket timeout before we shrink it for test speed.
    default_timeout = getattr(web_server.DashboardHandler, "timeout", None)
    assert default_timeout is not None and float(default_timeout) > 0, (
        f"DashboardHandler.timeout must be positive by default, got {default_timeout!r}"
    )
    monkeypatch.setattr(web_server.DashboardHandler, "timeout", 0.5)

    with local_http_server(web_server.DashboardHandler, reports_root=root_a) as (
        httpd_a,
        port_a,
    ):
        # 1. Stalled POST sending partial body must terminate cleanly via socket timeout.
        sock = socket.create_connection(("127.0.0.1", port_a), timeout=5)
        try:
            req = (
                f"POST /api/plugin/install HTTP/1.1\r\n"
                f"Host: 127.0.0.1:{port_a}\r\n"
                f"Origin: http://127.0.0.1:{port_a}\r\n"
                "Content-Type: application/json\r\n"
                "Content-Length: 500\r\n"
                "Connection: close\r\n\r\n"
                '{"par'
            ).encode("ascii")
            sock.sendall(req)
            sock.settimeout(3.0)
            t0 = time.monotonic()
            # Server should close/respond within bounded timeout instead of hanging.
            data = sock.recv(4096)
            elapsed = time.monotonic() - t0
            assert elapsed < 3.0
            assert data == b"" or b"HTTP/1." in data
        finally:
            sock.close()

        # 2. Fetch rootA reports.
        c_a = http.client.HTTPConnection("127.0.0.1", port_a, timeout=5)
        c_a.request("GET", "/api/reports", headers={"Connection": "close"})
        body_a = c_a.getresponse().read()
        c_a.close()
        assert b"alpha.report.html" in body_a
        assert b"beta.report.html" not in body_a

        # 3. Switch reports_root to rootB: cache must NOT serve stale rootA entries!
        httpd_a.reports_root = root_b  # type: ignore[attr-defined]
        c_b = http.client.HTTPConnection("127.0.0.1", port_a, timeout=5)
        c_b.request("GET", "/api/reports", headers={"Connection": "close"})
        body_b = c_b.getresponse().read()
        c_b.close()
        assert b"beta.report.html" in body_b
        assert b"alpha.report.html" not in body_b
        assert web_reports.resolve_report(root_b, "beta\x00.report.html") is None


def test_tier2_f23_agent_dash_injection_across_flags_and_sensitive_env_patterns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """[F23] MockyTools rejects '-' injection across cases/tags/name/jobs/since and scrubs all secret patterns."""
    (tmp_path / "P.cbl").write_text(
        "       IDENTIFICATION DIVISION.\n       PROGRAM-ID. P.\n",
        encoding="utf-8",
    )
    (tmp_path / "app.toml").write_text("[app]\n", encoding="utf-8")
    tools = MockyTools(tmp_path)
    for call in (
        lambda: tools.run_tests("P.cbl", cases=["-v"]),
        lambda: tools.run_tests("P.cbl", tags=["-t"]),
        lambda: tools.init_tests("P.cbl", name="--evil"),
        lambda: tools.app_run(jobs=["-j"]),
        lambda: tools.affected_tests(since="--all"),
    ):
        with pytest.raises(MockyToolError) as exc_info:
            call()
        assert "not found under the root" not in str(exc_info.value)

    secret_vars = {
        "AWS_SECRET_ACCESS_KEY": "sec1",
        "LEGACYLENS_API_KEY": "sec2",
        "SSH_PRIVATE_KEY": "sec3",
        "MY_CREDENTIAL": "sec4",
        "RUNNER_SECRET": "sec5",
    }
    for k, v in secret_vars.items():
        monkeypatch.setenv(k, v)

    seen_env: dict[str, str] = {}
    orig_popen = subprocess.Popen

    def spy_popen(cmd: list[str], **kwargs: object) -> subprocess.Popen[str]:
        if isinstance(kwargs.get("env"), dict):
            seen_env.update(kwargs["env"])  # type: ignore[arg-type]
        return orig_popen(
            [sys.executable, "-c", "print('ok')"],
            **{k: v for k, v in kwargs.items() if k != "args"},
        )

    monkeypatch.setattr("lucille.mock.agent.subprocess.Popen", spy_popen)
    tools._run("suites", [])
    for k in secret_vars:
        assert k not in seen_env, f"Secret env var {k} leaked to child process"


def test_tier2_f18_f35_parse_cut_all_errors_empty_valid_and_screen_bom_formfeed_quotes() -> (
    None
):
    """[F18/F35] parse_cut_all_errors handles valid/empty/3+ error suites; screen_script handles BOM, \\x0c, and ''."""
    from lucille.mock.dsl.parser import parse_cut_all_errors

    valid = (
        'TESTSUITE "Ok"\n'
        'TESTCASE "c1"\n'
        "    PERFORM 0000-MAIN\n"
        "    EXPECT WS-X TO BE 1\n"
    )
    res_ok = parse_cut_all_errors(valid)
    errs_ok = res_ok[1] if isinstance(res_ok, tuple) else res_ok
    assert errs_ok == []

    many_bad = (
        'TESTSUITE "Many"\n'
        'TESTCASE "c1"\n'
        "    UNKNOWN_1\n"
        "    UNKNOWN_2\n"
        "    UNKNOWN_3\n"
        "    UNKNOWN_4\n"
    )
    res_bad = parse_cut_all_errors(many_bad)
    errs_bad = res_bad[1] if isinstance(res_bad, tuple) else res_bad
    assert len(errs_bad) >= 4

    # BOM + form-feed + doubled quotes in one screen script.
    scr = parse_screens(
        '\ufeffSCREENS "combo"\n'
        "START S1\n"
        'TURN "t1"\n'
        '    TYPE "line\x0c""quoted""" INTO FLD\n'
        "    PRESS ENTER\n"
        "    EXPECT NO ABEND\n"
    )
    assert scr.name == "combo"
    assert '"quoted"' in next(iter(scr.turns[0].inputs.values()))


def test_tier2_f40_program_memo_multithread_and_gc() -> None:
    """[F40] Weakref reachability memo handles concurrent programs, GC, and SimpleNamespace."""
    calls: list[int] = []

    @_per_program
    def _memo_fn(prog: object) -> int:
        calls.append(id(prog))
        return id(prog)

    base = (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. P{i}.\n"
        "       PROCEDURE DIVISION.\n"
        "       0000-MAIN.\n"
        "           STOP RUN.\n"
    )
    asts = [parse_cobol(normalize_fixed_format(base.format(i=i))).ast for i in range(4)]
    refs = [weakref.ref(a) for a in asts]

    barrier = threading.Barrier(4)

    def run_reach(ast_obj: object) -> None:
        for _ in range(15):
            barrier.wait(timeout=5)
            _memo_fn(ast_obj)
            _flow_targets(ast_obj)

    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(run_reach, asts))

    # Each of the 4 ASTs should stay cached rather than thrashing across threads.
    assert len(calls) <= 8

    asts.clear()
    gc.collect()
    assert all(r() is None for r in refs)

    ns = types.SimpleNamespace(divisions=[], procedure_division=None)
    assert _memo_fn(ns) == id(ns)


def test_tier2_f29_gdg_five_generations_and_cross_job_carry(tmp_path: Path) -> None:
    """[F29] GDG (-2), (-1), (0), (+1), (+2) stay isolated and shift cleanly across carry jobs."""
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    (data_dir / "HIST.GDG(0)").write_bytes(b"G_ZERO  ")
    (data_dir / "HIST.GDG(-1)").write_bytes(b"G_MIN1  ")
    (data_dir / "HIST.GDG(-2)").write_bytes(b"G_MIN2  ")
    (data_dir / "NEW1.dat").write_bytes(b"G_PLS1  ")
    (data_dir / "NEW2.dat").write_bytes(b"G_PLS2  ")

    jcl1 = tmp_path / "JOB1.jcl"
    jcl1.write_text(
        "//JOB1    JOB CLASS=A\n"
        "//S1      EXEC PGM=IEBGENER\n"
        "//SYSUT1  DD DSN=NEW1.dat,DISP=SHR,DCB=(LRECL=8,RECFM=FB)\n"
        "//SYSUT2  DD DSN=HIST.GDG(+1),DISP=(NEW,CATLG),DCB=(LRECL=8,RECFM=FB)\n"
        "//SYSIN   DD DUMMY\n"
        "//S2      EXEC PGM=IEBGENER\n"
        "//SYSUT1  DD DSN=NEW2.dat,DISP=SHR,DCB=(LRECL=8,RECFM=FB)\n"
        "//SYSUT2  DD DSN=HIST.GDG(+2),DISP=(NEW,CATLG),DCB=(LRECL=8,RECFM=FB)\n"
        "//SYSIN   DD DUMMY\n"
        "//S3      EXEC PGM=IEBGENER\n"
        "//SYSUT1  DD DSN=HIST.GDG(-2),DISP=SHR,DCB=(LRECL=8,RECFM=FB)\n"
        "//SYSUT2  DD DSN=CHECK.M2,DISP=(NEW,CATLG),DCB=(LRECL=8,RECFM=FB)\n"
        "//SYSIN   DD DUMMY\n",
        encoding="utf-8",
    )
    out1 = tmp_path / "exp1"
    work1 = tmp_path / "w1"
    r1 = run_job_stream(
        JobOptions(
            jcl=jcl1,
            sources=[tmp_path],
            data=data_dir,
            expected=out1,
            record=True,
            carry=data_dir,
            work_dir=work1,
        )
    )
    assert r1["verdict"] in ("passed", "recorded"), r1
    assert (out1 / "CHECK.M2").read_bytes() == b"G_MIN2  "

    # Job 2 reads shifted generations carried into data_dir: (0) is G_PLS2, (-1) is G_PLS1.
    jcl2 = tmp_path / "JOB2.jcl"
    jcl2.write_text(
        "//JOB2    JOB CLASS=A\n"
        "//S1      EXEC PGM=IEBGENER\n"
        "//SYSUT1  DD DSN=HIST.GDG(0),DISP=SHR,DCB=(LRECL=8,RECFM=FB)\n"
        "//SYSUT2  DD DSN=NEXT.Z0,DISP=(NEW,CATLG),DCB=(LRECL=8,RECFM=FB)\n"
        "//SYSIN   DD DUMMY\n"
        "//S2      EXEC PGM=IEBGENER\n"
        "//SYSUT1  DD DSN=HIST.GDG(-1),DISP=SHR,DCB=(LRECL=8,RECFM=FB)\n"
        "//SYSUT2  DD DSN=NEXT.M1,DISP=(NEW,CATLG),DCB=(LRECL=8,RECFM=FB)\n"
        "//SYSIN   DD DUMMY\n",
        encoding="utf-8",
    )
    out2 = tmp_path / "exp2"
    work2 = tmp_path / "w2"
    r2 = run_job_stream(
        JobOptions(
            jcl=jcl2,
            sources=[tmp_path],
            data=data_dir,
            expected=out2,
            record=True,
            carry=data_dir,
            work_dir=work2,
        )
    )
    assert r2["verdict"] in ("passed", "recorded"), r2
    assert (out2 / "NEXT.Z0").read_bytes() == b"G_PLS2  "
    assert (out2 / "NEXT.M1").read_bytes() == b"G_PLS1  "


def test_tier2_f30_dfsort_negative_fl_uff_currency_empty_input_and_sum_stability() -> (
    None
):
    """[F30] DFSORT handles negative FL, UFF currency symbols, empty input, and SUM FIELDS=NONE stability."""
    # Empty input returns empty bytes cleanly.
    assert (
        sort_data(b"", control_statements([" SORT FIELDS=(1,4,PD,A)"]), record_length=4)
        == b""
    )

    # UFF with currency/commas: "$99" < "$1,000" < "$2,500".
    uff_rows = b"".join([b"$1,000A", b"   $99B", b"$2,500C"])
    out_uff = sort_data(
        uff_rows, control_statements([" SORT FIELDS=(1,6,UFF,A)"]), record_length=7
    )
    assert [out_uff[i + 6 : i + 7] for i in range(0, len(out_uff), 7)] == [
        b"B",
        b"A",
        b"C",
    ]

    # FL (8-byte floating point) ordering including negative numbers.
    fl_rows = b"".join(
        [
            struct.pack(">d", 12.5) + b"P",
            struct.pack(">d", -3.25) + b"N",
            struct.pack(">d", 0.0) + b"Z",
        ]
    )
    out_fl = sort_data(
        fl_rows, control_statements([" SORT FIELDS=(1,8,FL,A)"]), record_length=9
    )
    assert [out_fl[i + 8 : i + 9] for i in range(0, len(out_fl), 9)] == [
        b"N",
        b"Z",
        b"P",
    ]

    # SUM FIELDS=NONE keeps first occurrence per duplicate key.
    dup_rows = b"".join([b"K1FIRST ", b"K1SECOND", b"K2ALPHA ", b"K2BETA  "])
    out_sum = sort_data(
        dup_rows,
        control_statements([" SORT FIELDS=(1,2,CH,A)", " SUM FIELDS=NONE"]),
        record_length=8,
    )
    assert out_sum == b"K1FIRST K2ALPHA "


def test_tier2_f32_l4_oracle_fixed_width_133_asa_cp037_spool_and_divergence(
    tmp_path: Path,
) -> None:
    """[F32] L4 oracle decodes ASA-prefixed CP037 spools and flags divergences."""
    lines = [
        "1__LUCILLE__ TESTSUITE: Demo",
        " __LUCILLE__ CASE 001 START: match_ok",
        " __LUCILLE__ CASE 001 END",
        "0__LUCILLE__ CASE 002 START: diverge_case",
        ' __LUCILLE__ CASE 002 FAIL: EXPECT WS-X TO BE "OK", GOT: "BAD"',
        " __LUCILLE__ CASE 002 END",
        " __LUCILLE__ SUMMARY: RUN=2 FAILURES=1",
    ]
    raw_spool = ("\n".join(lines) + "\n").encode("cp037")
    spool_dir = tmp_path / "zos"
    spool_dir.mkdir()
    (spool_dir / "JESYSMSG.bin").write_bytes(raw_spool)

    local_cases = [
        {"id": 1, "name": "match_ok", "status": "passed"},
        {"id": 2, "name": "diverge_case", "status": "passed"},
    ]
    res = compare_mainframe_artifacts(spool_dir, local_cases)
    assert len(res.spool_files) == 1
    assert "match_ok" in res.confirmed_cases or 1 in res.confirmed_cases
    assert len(res.divergences) >= 1


def test_tier2_f52_job_negative_timeout_rows_and_malformed_config_on_journal(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """[F52] job rejects negative --timeout/--rows; malformed lucille.toml fails on journal/suites/clean unless --no-config."""
    jcl = tmp_path / "J.jcl"
    jcl.write_text("//J1 JOB\n//S1 EXEC PGM=IEFBR14\n", encoding="utf-8")
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    for argv, expected_flag in (
        (
            [
                "job",
                str(jcl),
                "--data",
                str(data_dir),
                "--timeout",
                "-5",
                "--no-config",
            ],
            "timeout",
        ),
        (
            ["job", str(jcl), "--data", str(data_dir), "--rows", "-1", "--no-config"],
            "rows",
        ),
    ):
        rc = mock_main(argv)
        captured = capsys.readouterr()
        assert rc != 0
        assert "--data" not in captured.err
        assert expected_flag in captured.err.lower()

    bad_dir = tmp_path / "broken"
    bad_dir.mkdir()
    (bad_dir / "lucille.toml").write_text("[mock\nbad = ???\n", encoding="utf-8")
    cut = bad_dir / "A.cut"
    cut.write_text('TESTSUITE "A"\n', encoding="utf-8")
    monkeypatch.chdir(bad_dir)
    assert (
        mock_main(["journal", "--cut", str(cut), "--step", "init", "--summary", "test"])
        == 1
    )
    assert (
        mock_main(
            [
                "journal",
                "--no-config",
                "--cut",
                str(cut),
                "--step",
                "init",
                "--summary",
                "test",
            ]
        )
        == 0
    )
