"""Unit tests for M2b IMS/DL/I improvements (F09, F19, F27, F41)."""

from __future__ import annotations

import copy
import datetime
import struct
from unittest.mock import patch

import pytest

from lucille.mock.runtime.broker import BrokerRequest
from lucille.mock.runtime.cics_wire import CicsJournal
from lucille.mock.runtime.dli_store import (
    AC,
    AJ,
    AM,
    GB,
    GE,
    GP,
    OK,
    DliDatabase,
    DliPcb,
    DliSegmentType,
)
from lucille.mock.runtime.ims_session import ImsRun, ImsSession, ImsTransaction
from lucille.mock.runtime.ims_wire import ImsTask


def _tree_db() -> DliDatabase:
    types = [
        DliSegmentType("ROOT", None, 12, 1, (0, 4, True), {"KEY": (0, 4, "C")}),
        DliSegmentType("CHILD", "ROOT", 12, 2, (0, 4, True), {"KEY": (0, 4, "C")}),
    ]
    db = DliDatabase("TESTDB", types)
    db.load_segments(
        [
            b"ROOT    R001ROOT1   ",
            b"CHILD   C001CHILD1  ",
            b"CHILD   C002CHILD2  ",
            b"CHILD   C003CHILD3  ",
            b"ROOT    R002ROOT2   ",
            b"CHILD   C101CHILD101",
            b"CHILD   C102CHILD102",
        ]
    )
    return db


def _three_level_db() -> DliDatabase:
    types = [
        DliSegmentType("ROOT", None, 12, 1, (0, 4, True), {"KEY": (0, 4, "C")}),
        DliSegmentType("CHILD", "ROOT", 12, 2, (0, 4, True), {"KEY": (0, 4, "C")}),
        DliSegmentType("GRAND", "CHILD", 12, 3, (0, 4, True), {"KEY": (0, 4, "C")}),
    ]
    db = DliDatabase("DEEPDB", types)
    db.load_segments(
        [
            b"ROOT    R001ROOT1   ",
            b"CHILD   C001CHILD1  ",
            b"GRAND   G001GRAND1  ",
            b"GRAND   G002GRAND2  ",
            b"CHILD   C002CHILD2  ",
            b"GRAND   G003GRAND3  ",
        ]
    )
    return db


# -- F09: DL/I *F command code -----------------------------------------------


def test_f09_gn_gnp_ghn_ghnp_with_star_f_and_parentage() -> None:
    db = _tree_db()
    pcb = DliPcb(db, procopt="A")

    # GNP *F with no parentage -> GP.
    assert pcb.call("GNP", b"", [b"CHILD   *F "]).status == GP

    # Position on R001, step to C002 via GN, rewind to C001 via GN *F,
    # then GNP -> C002 and GHNP *F -> C001 (leaf-segment parentage preserved).
    assert pcb.call("GU", b"", [b"ROOT    (KEY     = R001)"]).status == OK
    assert pcb.call("GN", b"", [b"CHILD   "]).io_area[:4] == b"C001"
    assert pcb.call("GN", b"", [b"CHILD   "]).io_area[:4] == b"C002"
    rewound = pcb.call("GN", b"", [b"CHILD   *F "])
    assert rewound.status == OK and rewound.io_area[:4] == b"C001"

    nxt = pcb.call("GNP", b"", [b"CHILD   "])
    assert nxt.status == OK and nxt.io_area[:4] == b"C002"

    ghnp = pcb.call("GHNP", b"", [b"CHILD   *F "])
    assert ghnp.status == OK and ghnp.io_area[:4] == b"C001"

    # Qualified GNP *F and miss.
    q = pcb.call("GNP", b"", [b"CHILD   *F(KEY     >=C002)"])
    assert q.status == OK and q.io_area[:4] == b"C002"
    assert pcb.call("GNP", b"", [b"CHILD   *F(KEY     = ZZZZ)"]).status in (GE, GB)

    # GHN *F + DLET removes C001, then GNP *F finds C002.
    held = pcb.call("GHN", b"", [b"CHILD   *F "])
    assert held.status == OK and held.io_area[:4] == b"C001"
    assert pcb.call("DLET", b"", []).status == OK
    after_dlet = pcb.call("GNP", b"", [b"CHILD   *F "])
    assert after_dlet.status == OK and after_dlet.io_area[:4] == b"C002"


def test_f09_root_level_and_three_level_star_f() -> None:
    db = _tree_db()
    pcb = DliPcb(db, procopt="A")
    assert pcb.call("GU", b"", [b"ROOT    (KEY     = R002)"]).status == OK
    back_root = pcb.call("GN", b"", [b"ROOT    *F "])
    assert back_root.status == OK and back_root.io_area[:4] == b"R001"

    deep = _three_level_db()
    dpcb = DliPcb(deep, procopt="A")
    assert dpcb.call("GU", b"", [b"ROOT    (KEY     = R001)"]).status == OK
    assert dpcb.call("GNP", b"", [b"GRAND   "]).io_area[:4] == b"G001"
    assert dpcb.call("GNP", b"", [b"GRAND   "]).io_area[:4] == b"G002"
    # Rewinds to first GRAND under current CHILD (C001), staying inside R001.
    rew = dpcb.call("GNP", b"", [b"GRAND   *F "])
    assert rew.status == OK and rew.io_area[:4] == b"G001"


def _parent_child_db() -> DliDatabase:
    types = [
        DliSegmentType("ROOT", None, 10, 1, (0, 4, True), {"RKEY": (0, 4, "C")}),
        DliSegmentType("PARENT", "ROOT", 10, 2, (0, 4, True), {"PKEY": (0, 4, "C")}),
        DliSegmentType("CHILD", "PARENT", 10, 3, (0, 4, True), {"CKEY": (0, 4, "C")}),
    ]
    db = DliDatabase("PCDB", types)
    db.load_segments(
        [
            b"ROOT    R001DATA1 ",
            b"PARENT  P001DATA1 ",
            b"CHILD   C001DATA1 ",
            b"CHILD   C002DATA2 ",
            b"CHILD   C003DATA3 ",
            b"PARENT  P002DATA2 ",
            b"CHILD   C004DATA4 ",
        ]
    )
    return db


def test_f09_dlet_last_child_with_sibling_parent_gn_and_gnp() -> None:
    # 1. GN CHILD*F after DLET of last child C003 under P001 returns C001 (not C004).
    db = _parent_child_db()
    pcb = DliPcb(db, procopt="A")
    assert (
        pcb.call(
            "GU", b"", [b"ROOT    (RKEY    = R001)", b"PARENT  (PKEY    = P001)"]
        ).status
        == OK
    )
    assert pcb.call("GN", b"", [b"CHILD   "]).io_area[:4] == b"C001"
    assert pcb.call("GN", b"", [b"CHILD   "]).io_area[:4] == b"C002"
    assert pcb.call("GHN", b"", [b"CHILD   "]).io_area[:4] == b"C003"
    assert pcb.call("DLET", b"", []).status == OK

    gn_f = pcb.call("GN", b"", [b"CHILD   *F "])
    assert gn_f.status == OK and gn_f.io_area[:4] == b"C001"

    # 2. GNP CHILD*F under ROOT parentage after DLET of last child C003 returns C001.
    db2 = _parent_child_db()
    pcb2 = DliPcb(db2, procopt="A")
    assert pcb2.call("GU", b"", [b"ROOT    (RKEY    = R001)"]).status == OK
    assert pcb2.call("GNP", b"", [b"CHILD   "]).io_area[:4] == b"C001"
    assert pcb2.call("GNP", b"", [b"CHILD   "]).io_area[:4] == b"C002"
    assert pcb2.call("GHNP", b"", [b"CHILD   "]).io_area[:4] == b"C003"
    assert pcb2.call("DLET", b"", []).status == OK

    gnp_f = pcb2.call("GNP", b"", [b"CHILD   *F "])
    assert gnp_f.status == OK and gnp_f.io_area[:4] == b"C001"

    # 3. DLET of P002 under R001 -> GN PARENT*F rewinds to P001 under R001.
    assert (
        pcb2.call(
            "GHU", b"", [b"ROOT    (RKEY    = R001)", b"PARENT  (PKEY    = P002)"]
        ).status
        == OK
    )
    assert pcb2.call("DLET", b"", []).status == OK
    parent_f = pcb2.call("GN", b"", [b"PARENT  *F "])
    assert parent_f.status == OK and parent_f.io_area[:4] == b"P001"


def test_f09_dlet_only_child_with_sibling_parent() -> None:
    types = [
        DliSegmentType("ROOT", None, 10, 1, (0, 4, True), {"RKEY": (0, 4, "C")}),
        DliSegmentType("PARENT", "ROOT", 10, 2, (0, 4, True), {"PKEY": (0, 4, "C")}),
        DliSegmentType("CHILD", "PARENT", 10, 3, (0, 4, True), {"CKEY": (0, 4, "C")}),
    ]
    db = DliDatabase("ONLYDB", types)
    db.load_segments(
        [
            b"ROOT    R001DATA1 ",
            b"PARENT  P001DATA1 ",
            b"CHILD   C001DATA1 ",
            b"PARENT  P002DATA2 ",
            b"CHILD   C004DATA4 ",
        ]
    )
    pcb = DliPcb(db, procopt="A")
    assert (
        pcb.call(
            "GU", b"", [b"ROOT    (RKEY    = R001)", b"PARENT  (PKEY    = P001)"]
        ).status
        == OK
    )
    assert pcb.call("GHN", b"", [b"CHILD   "]).io_area[:4] == b"C001"
    assert pcb.call("DLET", b"", []).status == OK

    # GNP CHILD*F stays within P001 parentage -> GE (no children left under P001).
    assert pcb.call("GNP", b"", [b"CHILD   *F "]).status == GE

    # GN CHILD*F advances to C004 under P002 without looping.
    gn_next = pcb.call("GN", b"", [b"CHILD   *F "])
    assert gn_next.status == OK and gn_next.io_area[:4] == b"C004"


# -- F19: DliCall.problem / emulation_gap & ABEND_INTERFACES -----------------


def _dli_call(
    task: ImsTask,
    iface: str,
    args: list[tuple[str, bytes | int]],
) -> int:
    fields: dict[str, str] = {"LINE": "10", "IFACE": iface, "ARGS": str(len(args))}
    for idx, (data_name, value) in enumerate(args, start=1):
        slot = f"A{idx}"
        if isinstance(value, int):
            task.handle(
                BrokerRequest(
                    seq=1,
                    category="IMS",
                    key="PUT",
                    fields={"N": slot, "V": str(value)},
                )
            )
        else:
            task.handle(
                BrokerRequest(
                    seq=1,
                    category="IMS",
                    key="PUT",
                    fields={"N": slot, "X": value.hex()},
                )
            )
            if data_name:
                fields[f"{slot}@"] = data_name
    resp = task.handle(BrokerRequest(seq=1, category="IMS", key="DLI", fields=fields))
    return int(resp.status)


def test_f19_dli_problem_propagation_without_false_run_failed() -> None:
    session = ImsSession()
    db = _tree_db()
    session.databases["TESTDB"] = db
    run = ImsRun(ImsTransaction("TR1", "PROG1"), session)
    journal = CicsJournal()
    task = ImsTask(run, "PROG1", journal, using=["IO-PCB"])
    task.using.append("DB-PCB")
    task.pcbs.append(DliPcb(db, procopt="G"))

    # 1. Runtime status diagnostics (AM and AC) ARE recorded in journal.problems...
    _dli_call(
        task,
        "CBLTDLI",
        [
            ("", b"ISRT"),
            ("DB-PCB", b" " * 40),
            ("IO-AREA", b"R009NEW     "),
            ("", b"ROOT     "),
        ],
    )
    assert task.pcbs[1].status == AM
    assert any("PROCOPT=G" in p for p in journal.problems)

    _dli_call(
        task,
        "CBLTDLI",
        [
            ("", b"GU  "),
            ("DB-PCB", b" " * 40),
            ("IO-AREA", b" " * 12),
            ("", b"NOSEG    "),
        ],
    )
    assert task.pcbs[1].status == AC
    assert any("NOSEG" in p for p in journal.problems)

    # ...and task.ended() does NOT mark run.failed for handled runtime statuses!
    task.ended()
    assert run.failed is False

    # 2. A true emulation gap (*D path call) DOES mark run.failed = True.
    _dli_call(
        task,
        "CBLTDLI",
        [
            ("", b"GU  "),
            ("DB-PCB", b" " * 40),
            ("IO-AREA", b" " * 12),
            ("", b"ROOT    *D "),
        ],
    )
    assert task.pcbs[1].status == AJ
    task.ended()
    assert run.failed is True


@pytest.mark.parametrize(
    ("iface", "payload", "expected"),
    [
        ("ILBOABN0", b"0100", "U0100"),
        ("CEE3ABD", b" 250 ", "U0250"),
        ("ILBOABN0", struct.pack(">i", 100), "U0100"),
        ("CEE3ABD", struct.pack("<i", 100), "U0100"),
        ("ILBOABN0", b"\x00\x00\x000", "U0048"),
        ("CEE3ABD", 3001, "U3001"),
    ],
)
def test_f19_abend_interfaces_display_and_binary_decode(
    iface: str, payload: bytes | int, expected: str
) -> None:
    session = ImsSession()
    run = ImsRun(ImsTransaction("TR1", "PROG1"), session)
    journal = CicsJournal()
    task = ImsTask(run, "PROG1", journal, using=["IO-PCB"])
    status = _dli_call(task, iface, [("ABCODE", payload)])
    assert status == 99
    assert run.abend_code == expected


# -- F27: ImsSession.clock uses executor.fixed_now ---------------------------


def test_f27_ims_session_clock_honors_env_vars(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("COB_CURRENT_DATE", raising=False)
    monkeypatch.delenv("LUCILLE_MOCK_CURRENT_DATE", raising=False)
    assert ImsSession().clock() == datetime.datetime(2026, 1, 15, 10, 30, 0)

    monkeypatch.setenv("LUCILLE_MOCK_CURRENT_DATE", "2027/06/20 14:45:00.00")
    assert ImsSession().clock() == datetime.datetime(2027, 6, 20, 14, 45, 0)

    monkeypatch.setenv("COB_CURRENT_DATE", "2028/03/10 08:15:00.00")
    assert ImsSession().clock() == datetime.datetime(2028, 3, 10, 8, 15, 0)


# -- F41: Lazy copy-on-write snapshots in ImsRun -----------------------------


def test_f41_ims_lazy_copy_on_write_snapshots() -> None:
    session = ImsSession()
    db1 = _tree_db()
    db2 = _tree_db()
    db2.name = "OTHERDB"
    session.databases["TESTDB"] = db1
    session.databases["OTHERDB"] = db2

    with patch("copy.deepcopy", wraps=copy.deepcopy) as spy:
        run = ImsRun(ImsTransaction("TR1", "PROG1"), session)
        for _ in range(5):
            run.sync_point()
        assert spy.call_count == 0

        journal = CicsJournal()
        task = ImsTask(run, "PROG1", journal, using=["IO-PCB", "DB1-PCB"])
        task.pcbs.append(DliPcb(db1, procopt="A"))

        # Read-only GU -> still 0 snapshots.
        _dli_call(
            task,
            "CBLTDLI",
            [("", b"GU  "), ("DB1-PCB", b" " * 40), ("IO-AREA", b" " * 12)],
        )
        assert spy.call_count == 0

        # First mutating call (ISRT) on TESTDB snapshots TESTDB once (not OTHERDB).
        _dli_call(
            task,
            "CBLTDLI",
            [
                ("", b"ISRT"),
                ("DB1-PCB", b" " * 40),
                ("IO-AREA", b"R009NEW     "),
                ("", b"ROOT     "),
            ],
        )
        calls_after_first = spy.call_count
        assert calls_after_first > 0
        assert set(run.snapshots) == {"TESTDB"}

        # Second mutating call on TESTDB in same UOW does NOT re-snapshot.
        _dli_call(
            task,
            "CBLTDLI",
            [
                ("", b"ISRT"),
                ("DB1-PCB", b" " * 40),
                ("IO-AREA", b"R010NEW     "),
                ("", b"ROOT     "),
            ],
        )
        assert spy.call_count == calls_after_first

        # Backout restores TESTDB and clears snapshots; next mutation snapshots fresh.
        run.backout()
        assert run.snapshots == {}
        assert not any(line.startswith(b"ROOT    R009") for line in db1.dump())

        _dli_call(
            task,
            "CBLTDLI",
            [
                ("", b"ISRT"),
                ("DB1-PCB", b" " * 40),
                ("IO-AREA", b"R011NEW     "),
                ("", b"ROOT     "),
            ],
        )
        assert set(run.snapshots) == {"TESTDB"}
        run.backout()
        assert not any(line.startswith(b"ROOT    R011") for line in db1.dump())
