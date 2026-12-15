"""Unit tests for M2b CICS & runtime wire improvements (F08, F19, F27, F44)."""

from __future__ import annotations

from collections import deque

from lucille.mock.runtime.broker import BrokerRequest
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
from lucille.mock.runtime.cics_wire import CicsJournal, CicsTask
from lucille.mock.runtime.vsam_store import VsamFileSpec, VsamKeySpec, VsamStore
from lucille.mock.runtime.wire_task import MAX_OPERAND, TASK_KEY


def _send(task: CicsTask, key: str, **fields: str):
    return task.handle(BrokerRequest(seq=1, category="CICS", key=key, fields=fields))


# -- F08: Idempotent _on_rollback / _on_syncpoint hooks ----------------------


def test_f08_direct_abend_and_return_invoke_hooks_once() -> None:
    syncpoints = 0
    rollbacks = 0

    def on_sp() -> None:
        nonlocal syncpoints
        syncpoints += 1

    def on_rb() -> None:
        nonlocal rollbacks
        rollbacks += 1

    session = CicsSession(on_syncpoint=on_sp, on_rollback=on_rb)

    # ABEND invokes _on_rollback once.
    session.execute_command("ABEND", {"ABCODE": "U001"})
    assert rollbacks == 1
    assert syncpoints == 0

    # Top-level RETURN invokes _on_syncpoint once.
    session.execute_command("RETURN", {})
    assert syncpoints == 1
    assert rollbacks == 1

    # Nested LINK RETURN (link_depth > 0) does NOT invoke _on_syncpoint.
    session.link_depth = 1
    session.execute_command("RETURN", {})
    assert syncpoints == 1


def test_f08_chain_runner_no_double_fire_and_covers_all_exit_paths() -> None:
    events: list[str] = []
    session = CicsSession(
        on_syncpoint=lambda: events.append("syncpoint"),
        on_rollback=lambda: events.append("rollback"),
    )
    session.transid_to_program["T001"] = "PROG1"

    # 1. EXEC CICS ABEND -> exactly 1 rollback (not 2).
    events.clear()
    runner = CicsChainRunner(
        session,
        lambda prog, sess, broker: sess.execute_command("ABEND", {"ABCODE": "AB01"}),
    )
    tr = runner.run("T001", [CicsUserTurn(aid="DFHENTER")])
    assert tr.turns[0].abend_code == "AB01"
    assert events == ["rollback"]

    # 2. EXEC CICS RETURN -> exactly 1 syncpoint (not 2).
    events.clear()
    runner = CicsChainRunner(
        session,
        lambda prog, sess, broker: sess.execute_command("RETURN", {}),
    )
    runner.run("T001", [CicsUserTurn(aid="DFHENTER")])
    assert events == ["syncpoint"]

    # 3. Program exits without RETURN (GOBACK) -> exactly 1 syncpoint.
    events.clear()
    runner = CicsChainRunner(session, lambda prog, sess, broker: None)
    runner.run("T001", [CicsUserTurn(aid="DFHENTER")])
    assert events == ["syncpoint"]

    # 4. Top-level AICA hop-limit abend -> exactly 1 rollback.
    events.clear()
    runner = CicsChainRunner(
        session,
        lambda prog, sess, broker: sess.execute_command("XCTL", {"PROGRAM": "PROG1"}),
        max_hops_per_turn=2,
    )
    tr = runner.run("T001", [CicsUserTurn(aid="DFHENTER")])
    assert tr.turns[0].abend_code == HOP_LIMIT_ABEND
    assert events == ["rollback"]

    # 5. Mid-task SYNCPOINT followed by RETURN -> 2 syncpoints (2 UOWs).
    events.clear()

    def sp_then_return(prog, sess, broker):
        sess.execute_command("SYNCPOINT", {})
        sess.execute_command("RETURN", {})

    runner = CicsChainRunner(session, sp_then_return)
    runner.run("T001", [CicsUserTurn(aid="DFHENTER")])
    assert events == ["syncpoint", "syncpoint"]

    # 6. LINKed callee hits max_link_hops (AICA) -> exactly 1 rollback.
    events.clear()
    session.max_link_hops = 2

    def link_aica(prog, sess, broker):
        if prog == "PROG1":
            sess.execute_command("LINK", {"PROGRAM": "SUB1"})
        else:
            sess.execute_command("XCTL", {"PROGRAM": "SUB1"})

    runner = CicsChainRunner(session, link_aica)
    tr = runner.run("T001", [CicsUserTurn(aid="DFHENTER")])
    assert tr.turns[0].abend_code == HOP_LIMIT_ABEND
    assert events == ["rollback"]


# -- F19: WireTask._get, WireTask._put, CicsTask._container ------------------


def test_f19_wire_get_clamps_negative_offset() -> None:
    session = CicsSession()
    session.commarea = "ABCDEFGH"
    journal = CicsJournal()
    task = CicsTask(session, "PROG1", journal)
    _send(task, TASK_KEY)

    res = _send(task, "GET", N="COMMAREA", O="-3", M="8")
    assert res.status == "0"
    returned = bytes.fromhex(res.fields["X"])[: int(res.fields["T"])]
    assert returned == b"ABCDEFGH"


def test_f19_wire_put_invalid_hex_and_overflow_record_error() -> None:
    session = CicsSession()
    journal = CicsJournal()
    task = CicsTask(session, "PROG1", journal)
    _send(task, TASK_KEY)

    ok = _send(task, "PUT", N="FROM", X=b"ABCD".hex())
    assert ok.status == "0"

    bad_hex = _send(task, "PUT", N="FROM", X="ZZZZ")
    assert bad_hex.status == "1"
    assert any("invalid hexadecimal" in p for p in journal.problems)
    assert bytes(task._pending_bytes["FROM"]) == b"ABCD"

    # Overflow past MAX_OPERAND returns status "1", records problem, keeps prior bytes.
    journal.problems.clear()
    task._pending_bytes["OVER"] = bytearray(b"X" * (MAX_OPERAND - 2))
    over = _send(task, "PUT", N="OVER", X=b"1234".hex())
    assert over.status == "1"
    assert any("more than" in p for p in journal.problems)
    assert len(task._pending_bytes["OVER"]) == MAX_OPERAND - 2


def test_f19_cics_container_clamps_negative_intolen() -> None:
    session = CicsSession()
    session.execute_command(
        "PUT CONTAINER",
        {"CONTAINER": "C1", "CHANNEL": "CH1", "FROM": "HELLO_WORLD"},
    )
    journal = CicsJournal()
    task = CicsTask(session, "PROG1", journal)
    _send(task, TASK_KEY)

    res = _send(
        task,
        "GET",
        LINE="10",
        HANDLED="1",
        CONTAINER="C1",
        CHANNEL="CH1",
        INTOLEN="-3",
    )
    assert int(res.status) == RESP_LENGERR
    got = _send(task, "GET", N="INTO", O="0", M="11")
    assert got.status == "0"
    assert int(got.fields["T"]) == 0
    assert task._numbers["FLENGTH"] == len("HELLO_WORLD")


# -- F27: Non-integer REQID, configurable EIBTRMID, monotonic EIBTASKN -------


def test_f27_non_integer_reqid_returns_invreq() -> None:
    with VsamStore() as store:
        store.define_file(VsamFileSpec("F1", 10, VsamKeySpec("PK", 0, 4)))
        store.stage_records("F1", [b"0001DATA  "])
        session = CicsSession(vsam_store=store)
        session.file_to_dsname["F1"] = "F1"

        for bad in ("ABC", "1.5", "12X"):
            resp, out = session.execute_command(
                "STARTBR", {"FILE": "F1", "RIDFLD": "0001", "REQID": bad}
            )
            assert resp == RESP_INVREQ
            assert out == {}

        # Blank and "0" / "00" work as default REQID.
        resp, _ = session.execute_command(
            "STARTBR", {"FILE": "F1", "RIDFLD": "0001", "REQID": "00"}
        )
        assert resp == RESP_NORMAL


def test_f27_configurable_eibtrmid_and_monotonic_eibtaskn() -> None:
    session = CicsSession(termid="T999")
    journal = CicsJournal()

    # ASSIGN FACILITY reflects configured termid.
    resp, assigned = session.execute_command("ASSIGN", {})
    assert resp == RESP_NORMAL
    assert assigned["FACILITY"] == "T999"

    # Task 1 with 0 commands gets EIBTASKN=1 and EIBTRMID=b"T999".
    t1 = CicsTask(session, "P1", journal)
    _send(t1, TASK_KEY)
    trmid_res = _send(t1, "GET", N="EIBTRMID", O="0", M="4")
    assert bytes.fromhex(trmid_res.fields["X"])[:4] == b"T999"
    taskn1 = int(_send(t1, "GETN", N="EIBTASKN").fields["V"])
    assert taskn1 == 1

    # Task 2 with 0 commands gets EIBTASKN=2 (monotonic, not command count).
    t2 = CicsTask(session, "P2", journal)
    _send(t2, TASK_KEY)
    taskn2 = int(_send(t2, "GETN", N="EIBTASKN").fields["V"])
    assert taskn2 == 2

    # LINKed task (link_depth > 0) keeps caller's EIBTASKN.
    session.link_depth = 1
    t_linked = CicsTask(session, "SUB", journal)
    _send(t_linked, TASK_KEY)
    taskn_linked = int(_send(t_linked, "GETN", N="EIBTASKN").fields["V"])
    assert taskn_linked == 2


# -- F44: UnitOfWork.backout owns ts_positions restoration -------------------


def test_f44_unit_of_work_backout_restores_ts_positions() -> None:
    uow = UnitOfWork()
    ts_queues: dict[str, list[str]] = {"Q1": ["a", "b"]}
    td_queues: dict[str, deque[str]] = {}
    ts_pos: dict[str, int] = {"Q1": 1}

    uow.before_ts(ts_queues, "Q1", ts_pos)
    ts_queues["Q1"].append("c")
    ts_pos["Q1"] = 2

    uow.before_ts(ts_queues, "QNEW", ts_pos)
    ts_queues["QNEW"] = ["x"]
    ts_pos["QNEW"] = 1

    restored = uow.backout(None, ts_queues, td_queues, ts_pos)
    assert restored == ["TS queue Q1", "TS queue QNEW"]
    assert ts_queues == {"Q1": ["a", "b"]}
    assert ts_pos == {"Q1": 1}
    assert "QNEW" not in ts_pos

    # Backward compatibility: omitting ts_positions still works.
    uow.before_ts(ts_queues, "Q1", ts_pos)
    ts_queues["Q1"].append("z")
    assert uow.backout(None, ts_queues, td_queues) == ["TS queue Q1"]
    assert ts_queues == {"Q1": ["a", "b"]}
