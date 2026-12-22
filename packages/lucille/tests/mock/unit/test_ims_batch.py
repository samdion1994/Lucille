"""Unit tests for IMS batch DL/I execution (`ImsBatchTask`), deterministic
segment unload/diff helpers (`dli_store`), and `real_ims` batch splicing
(`engine/real_cics.py`, `engine/ims_chain.py`)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from lucille.defs.api import parse_dbd, parse_psb
from lucille.mock.engine.checks import run_static_checks
from lucille.mock.engine.ims_chain import ims_entry_using
from lucille.mock.engine.real_cics import expand_real_cics
from lucille.mock.runtime.broker import BrokerRequest
from lucille.mock.runtime.dli_store import (
    DliDatabase,
    diff_databases,
    diff_segment_dumps,
    diff_segments,
    dump_segments_bytes,
)
from lucille.mock.runtime.ims_session import ROLL_ABEND
from lucille.mock.runtime.ims_wire import ENDED, ImsBatchTask

EXAMPLE = Path(__file__).parents[3] / "examples" / "mock" / "ims-screens"

_DBD_TEXT = (EXAMPLE / "dbd" / "ACCTDB.dbd").read_text(encoding="utf-8")
_SEED_LINES = (EXAMPLE / "data" / "acctdb.txt").read_bytes().split(b"\n")

_PSB_CMPAT_NO = """\
         PCB   TYPE=DB,DBDNAME=ACCTDB,PROCOPT=A,KEYLEN=10
         SENSEG NAME=ACCOUNT,PARENT=0
         SENSEG NAME=TRANS,PARENT=ACCOUNT
         PSBGEN LANG=COBOL,PSBNAME=BATCHPGM,CMPAT=NO
         END
"""

_PSB_CMPAT_YES = """\
         PCB   TYPE=DB,DBDNAME=ACCTDB,PROCOPT=A,KEYLEN=10
         SENSEG NAME=ACCOUNT,PARENT=0
         SENSEG NAME=TRANS,PARENT=ACCOUNT
         PSBGEN LANG=COBOL,PSBNAME=BATCHPGM,CMPAT=YES
         END
"""

_PSB_TWO_DB = """\
         PCB   TYPE=DB,DBDNAME=ACCTDB,PROCOPT=G,KEYLEN=10
         SENSEG NAME=ACCOUNT,PARENT=0
         PCB   TYPE=DB,DBDNAME=ACCTDB,PROCOPT=A,KEYLEN=10
         SENSEG NAME=ACCOUNT,PARENT=0
         SENSEG NAME=TRANS,PARENT=ACCOUNT
         PSBGEN LANG=COBOL,PSBNAME=TWOPCB,CMPAT=NO
         END
"""

_PSB_WITH_TP = """\
         PCB   TYPE=TP,MODIFY=YES
         PCB   TYPE=DB,DBDNAME=ACCTDB,PROCOPT=A,KEYLEN=10
         SENSEG NAME=ACCOUNT,PARENT=0
         SENSEG NAME=TRANS,PARENT=ACCOUNT
         PSBGEN LANG=COBOL,PSBNAME=TPPSB,CMPAT=YES
         END
"""


def _fresh_db(*, seed: bool = True) -> DliDatabase:
    dbd = parse_dbd(_DBD_TEXT).databases[0]
    db = DliDatabase.from_dbd(dbd)
    if seed:
        assert db.load_segments(_SEED_LINES) == []
    return db


def _psb(source: str) -> Any:
    return parse_psb(source).psbs[0]


def _acct_ssa(number: str) -> bytes:
    return b"ACCOUNT (ACCTNO  = " + number.encode("ascii") + b")"


def _area(size: int) -> bytes:
    return b" " * size


class BatchProgram:
    """Drives `ImsBatchTask` over the exact `splicer.dli_wire` broker protocol."""

    def __init__(self, task: ImsBatchTask) -> None:
        self.task = task
        self.seq = 0
        assert self._send("TASK").status == "0"

    def _send(self, key: str, **fields: str) -> Any:
        self.seq += 1
        return self.task.handle(BrokerRequest(self.seq, "CICS", key, fields))

    def call(
        self,
        *args: tuple[str, bytes | int],
        interface: str = "CBLTDLI",
        line: int = 10,
    ) -> tuple[int, dict[str, bytes]]:
        fields = {"LINE": str(line), "IFACE": interface, "ARGS": str(len(args))}
        for index, (name, data) in enumerate(args, 1):
            if isinstance(data, int):
                self._send("PUT", N=f"A{index}", V=str(data))
                continue
            self._send("PUT", N=f"A{index}", X=data.hex())
            fields[f"A{index}@"] = name
        response = self._send("DLI", **fields)
        back: dict[str, bytes] = {}
        for index, (name, data) in enumerate(args, 1):
            if isinstance(data, int):
                continue
            answer = self._send("GET", N=f"A{index}", O="0", M=str(len(data)))
            if answer.status == "0":
                back[name] = bytes.fromhex(answer.fields["X"])[
                    : int(answer.fields["T"])
                ]
        return int(response.status), back

    @staticmethod
    def status(back: dict[str, bytes], pcb: str) -> str:
        return back[pcb][10:12].decode("latin-1")


# -- CMPAT=NO vs CMPAT=YES vs BMP PCB binding --------------------------------


def test_dli_compat_no_binds_arg1_directly_to_first_db_pcb() -> None:
    db = _fresh_db()
    task = ImsBatchTask(
        "BATCHPGM",
        _psb(_PSB_CMPAT_NO),
        {"ACCTDB": db},
        region_type="DLI",
        using=("ACCT-PCB",),
    )
    assert task.has_io_pcb is False
    prog = BatchProgram(task)

    resp, back = prog.call(
        ("F", b"GU  "),
        ("ACCT-PCB", _area(46)),
        ("IO", _area(57)),
        ("SSA", _acct_ssa("100001")),
    )
    assert resp == 0
    assert prog.status(back, "ACCT-PCB") == "  "
    assert back["IO"][:18] == b"100001ALICE MARTIN"
    assert task.databases_read == {"ACCTDB"}
    assert task.databases_written == set()
    task.commit()
    assert not task.failed


def test_dbb_compat_no_with_two_db_pcbs_and_extra_using_arg_reports_no_io_pcb() -> None:
    db = _fresh_db()
    task = ImsBatchTask(
        "TWOPCB",
        _psb(_PSB_TWO_DB),
        {"ACCTDB": db},
        region_type="DBB",
        using=("READ-PCB", "UPD-PCB", "EXTRA-PCB"),
    )
    assert task.has_io_pcb is False
    prog = BatchProgram(task)

    # First PCB has PROCOPT=G (non-fatal AM on ISRT, does not fail task).
    new_root = b"100099" + b"ZARA".ljust(30) + b"000000500" + b" " * 12
    _, back = prog.call(
        ("F", b"ISRT"),
        ("READ-PCB", _area(46)),
        ("IO", new_root),
        ("SSA", b"ACCOUNT "),
    )
    assert prog.status(back, "READ-PCB") == "AM"
    task.ended()
    assert not task.failed

    # Second PCB has PROCOPT=A and succeeds.
    _, back = prog.call(
        ("F", b"ISRT"),
        ("UPD-PCB", _area(46)),
        ("IO", new_root),
        ("SSA", b"ACCOUNT "),
    )
    assert prog.status(back, "UPD-PCB") == "  "
    assert task.databases_written == {"ACCTDB"}

    # Accessing 3rd USING item exceeds 2 DB PCBs (no I/O PCB).
    prog.call(("F", b"GU  "), ("EXTRA-PCB", _area(46)), ("IO", _area(57)))
    task.ended()
    assert task.failed
    assert any("no I/O PCB; CMPAT=NO" in p for p in task.problems)


def test_dli_compat_yes_prepends_batch_io_pcb_at_position_0() -> None:
    db = _fresh_db()
    task = ImsBatchTask(
        "BATCHPGM",
        _psb(_PSB_CMPAT_YES),
        {"ACCTDB": db},
        region_type="DLI",
        using=("IO-PCB", "ACCT-PCB"),
    )
    assert task.has_io_pcb is True
    prog = BatchProgram(task)

    # XRST on I/O PCB (symbolic 4-arg form) succeeds and clears 8-byte ckptid.
    _, back = prog.call(
        ("F", b"XRST"),
        ("IO-PCB", _area(48)),
        ("LEN", (12).to_bytes(4, "big")),
        ("AREA", b"DIRTY123TAIL"),
    )
    assert prog.status(back, "IO-PCB") == "  "
    assert back["IO-PCB"][:8] == b"        "  # batch LTERM is spaces
    assert back["AREA"] == b"        TAIL"

    # DB PCB is arg 2 and reads the database cleanly.
    _, back = prog.call(
        ("F", b"GU  "),
        ("ACCT-PCB", _area(46)),
        ("IO", _area(57)),
        ("SSA", _acct_ssa("100002")),
    )
    assert prog.status(back, "ACCT-PCB") == "  "
    assert back["IO"][:18] == b"100002BOB KOWALSKI"

    # Message-queue GU on I/O PCB is rejected in DLI/DBB batch.
    _, back = prog.call(("F", b"GU  "), ("IO-PCB", _area(48)), ("MSG", _area(40)))
    assert prog.status(back, "IO-PCB") == "AD"
    task.ended()
    assert task.failed


def test_bmp_always_prepends_io_pcb_even_when_compat_no() -> None:
    db = _fresh_db()
    task = ImsBatchTask(
        "BATCHPGM",
        _psb(_PSB_CMPAT_NO),
        {"ACCTDB": db},
        region_type="BMP",
    )
    task.set_using(("IO-PCB", "ACCT-PCB"))
    assert task.has_io_pcb is True
    prog = BatchProgram(task)

    # BMP GU on I/O PCB returns QC (empty message queue) without failing.
    _, back = prog.call(("F", b"GU  "), ("IO-PCB", _area(48)), ("MSG", _area(40)))
    assert prog.status(back, "IO-PCB") == "QC"
    _, back = prog.call(("F", b"GN  "), ("IO-PCB", _area(48)), ("MSG", _area(40)))
    assert prog.status(back, "IO-PCB") == "QD"

    # DB PCB is at index 1.
    _, back = prog.call(
        ("F", b"GU  "),
        ("ACCT-PCB", _area(46)),
        ("IO", _area(57)),
        ("SSA", _acct_ssa("100003")),
    )
    assert prog.status(back, "ACCT-PCB") == "  "
    assert back["IO"][:18] == b"100003CAROL NGUYEN"
    task.commit()
    assert not task.failed


def test_parmcount_form_and_alt_pcb_alignment_in_batch() -> None:
    db = _fresh_db()
    task = ImsBatchTask(
        "TPPSB",
        _psb(_PSB_WITH_TP),
        {"ACCTDB": db},
        region_type="BMP",
        using=("IO-PCB", "ALT-PCB", "ACCT-PCB"),
    )
    prog = BatchProgram(task)

    # Parmcount form on DB PCB at index 2 (after IO-PCB and ALT-PCB).
    _, back = prog.call(
        ("CNT", 4),
        ("F", b"GU  "),
        ("ACCT-PCB", _area(46)),
        ("IO", _area(57)),
        ("SSA", _acct_ssa("100001")),
    )
    assert prog.status(back, "ACCT-PCB") == "  "
    assert back["IO"][:6] == b"100001"

    # Alternate TP PCB call is refused cleanly with AD + problem.
    _, back = prog.call(("F", b"ISRT"), ("ALT-PCB", _area(12)), ("M", _area(20)))
    assert prog.status(back, "ALT-PCB") == "AD"
    task.ended()
    assert task.failed


# -- CHKP, SYNC, ROLB, ROLL, CEE3ABD, ILBOABN0 -------------------------------


def test_chkp_commits_snapshot_resets_holds_and_rolb_reverts_only_uncommitted() -> None:
    db = _fresh_db()
    task = ImsBatchTask(
        "BATCHPGM",
        _psb(_PSB_CMPAT_YES),
        {"ACCTDB": db},
        region_type="DLI",
        using=("IO-PCB", "ACCT-PCB"),
    )
    prog = BatchProgram(task)

    # 1. Insert account 200001 and hold it, then CHKP (basic 3-arg form).
    acct_a = b"200001" + b"COMMITTED ONE".ljust(30) + b"000001000" + b" " * 12
    _, back = prog.call(
        ("F", b"ISRT"),
        ("ACCT-PCB", _area(46)),
        ("IO", acct_a),
        ("SSA", b"ACCOUNT "),
    )
    assert prog.status(back, "ACCT-PCB") == "  "
    prog.call(
        ("F", b"GHU "),
        ("ACCT-PCB", _area(46)),
        ("IO", _area(57)),
        ("SSA", _acct_ssa("200001")),
    )
    _, back = prog.call(
        ("F", b"CHKP"),
        ("IO-PCB", _area(48)),
        ("CKPT", b"CHK00001"),
    )
    assert prog.status(back, "IO-PCB") == "  "
    assert task.checkpoints == ["CHK00001"]

    # Hold was cleared by CHKP: REPL without a new GHU gets DJ.
    _, back = prog.call(("F", b"REPL"), ("ACCT-PCB", _area(46)), ("IO", acct_a))
    assert prog.status(back, "ACCT-PCB") == "DJ"

    # 2. Insert account 200002 (uncommitted), then ROLB -> reverts 200002, keeps 200001.
    acct_b = b"200002" + b"ROLLED BACK".ljust(30) + b"000002000" + b" " * 12
    _, back = prog.call(
        ("F", b"ISRT"),
        ("ACCT-PCB", _area(46)),
        ("IO", acct_b),
        ("SSA", b"ACCOUNT "),
    )
    assert prog.status(back, "ACCT-PCB") == "  "
    _, back = prog.call(("F", b"ROLB"), ("IO-PCB", _area(48)))
    assert prog.status(back, "IO-PCB") == "  "

    # Verify 200001 stayed and 200002 is gone.
    dumped = dump_segments_bytes(db)
    assert b"200001COMMITTED ONE" in dumped
    assert b"200002ROLLED BACK" not in dumped
    assert task.databases_written == {"ACCTDB"}

    # Symbolic CHKP (4-arg form) + SYNC also commit cleanly.
    acct_c = b"200003" + b"SYM CHKP".ljust(30) + b"000003000" + b" " * 12
    prog.call(
        ("F", b"ISRT"),
        ("ACCT-PCB", _area(46)),
        ("IO", acct_c),
        ("SSA", b"ACCOUNT "),
    )
    _, back = prog.call(
        ("F", b"CHKP"),
        ("IO-PCB", _area(48)),
        ("LEN", (8).to_bytes(4, "big")),
        ("AREA", b"SYM00002"),
    )
    assert prog.status(back, "IO-PCB") == "  "
    assert task.checkpoints == ["CHK00001", "SYM00002"]
    _, back = prog.call(("F", b"SYNC"), ("IO-PCB", _area(48)))
    assert prog.status(back, "IO-PCB") == "  "
    task.commit()
    assert b"200003SYM CHKP" in dump_segments_bytes(db)


def test_roll_backs_out_uncommitted_sets_u0778_and_returns_ended() -> None:
    db = _fresh_db()
    before = dump_segments_bytes(db)
    task = ImsBatchTask(
        "BATCHPGM",
        _psb(_PSB_CMPAT_NO),
        {"ACCTDB": db},
        region_type="DLI",
        using=("ACCT-PCB",),
    )
    prog = BatchProgram(task)

    acct = b"300001" + b"SHOULD ROLL".ljust(30) + b"000000100" + b" " * 12
    prog.call(
        ("F", b"ISRT"),
        ("ACCT-PCB", _area(46)),
        ("IO", acct),
        ("SSA", b"ACCOUNT "),
    )
    assert b"300001SHOULD ROLL" in dump_segments_bytes(db)

    # 1-arg ROLL (no PCB needed, even with CMPAT=NO).
    resp, _ = prog.call(("F", b"ROLL"))
    assert resp == ENDED
    assert task.abend_code == ROLL_ABEND
    assert dump_segments_bytes(db) == before
    assert task.databases_written == set()

    # Calling commit() after abend never commits.
    task.commit()
    assert dump_segments_bytes(db) == before


def test_cee3abd_and_ilboabn0_back_out_uncommitted_preserving_prior_chkp() -> None:
    db = _fresh_db()
    task = ImsBatchTask(
        "BATCHPGM",
        _psb(_PSB_CMPAT_YES),
        {"ACCTDB": db},
        region_type="DLI",
        using=("IO-PCB", "ACCT-PCB"),
    )
    prog = BatchProgram(task)

    # Commit one insert via CHKP.
    kept = b"400001" + b"KEPT BY CHKP".ljust(30) + b"000000100" + b" " * 12
    prog.call(
        ("F", b"ISRT"),
        ("ACCT-PCB", _area(46)),
        ("IO", kept),
        ("SSA", b"ACCOUNT "),
    )
    prog.call(("F", b"CHKP"), ("IO-PCB", _area(48)), ("CKPT", b"C1      "))

    # Insert a second segment then abend via CEE3ABD(100).
    dropped = b"400002" + b"DROPPED BY ABEND".ljust(30) + b"000000200" + b" " * 12
    prog.call(
        ("F", b"ISRT"),
        ("ACCT-PCB", _area(46)),
        ("IO", dropped),
        ("SSA", b"ACCOUNT "),
    )
    resp, _ = prog.call(("CODE", 100), ("TIMING", 0), interface="CEE3ABD")
    assert resp == ENDED
    assert task.abend_code == "U0100"
    assert "CEE3ABD" in task.abend_detail
    dumped = dump_segments_bytes(db)
    assert b"400001KEPT BY CHKP" in dumped
    assert b"400002DROPPED BY ABEND" not in dumped

    # ILBOABN0 in a fresh step with binary COMP abend code 16.
    task2 = ImsBatchTask(
        "BATCHPGM",
        _psb(_PSB_CMPAT_NO),
        {"ACCTDB": db},
        region_type="DLI",
        using=("ACCT-PCB",),
    )
    prog2 = BatchProgram(task2)
    prog2.call(
        ("F", b"ISRT"),
        ("ACCT-PCB", _area(46)),
        ("IO", dropped),
        ("SSA", b"ACCOUNT "),
    )
    resp2, _ = prog2.call(("CODE", (16).to_bytes(4, "big")), interface="ILBOABN0")
    assert resp2 == ENDED
    assert task2.abend_code == "U0016"
    assert b"400002DROPPED BY ABEND" not in dump_segments_bytes(db)


def test_emulation_gap_or_missing_psb_prevents_commit() -> None:
    db = _fresh_db()
    before = dump_segments_bytes(db)
    task = ImsBatchTask(
        "BATCHPGM",
        _psb(_PSB_CMPAT_NO),
        {"ACCTDB": db},
        region_type="DLI",
        using=("ACCT-PCB",),
    )
    prog = BatchProgram(task)

    acct = b"500001" + b"UNCOMMITTED".ljust(30) + b"000000100" + b" " * 12
    prog.call(
        ("F", b"ISRT"),
        ("ACCT-PCB", _area(46)),
        ("IO", acct),
        ("SSA", b"ACCOUNT "),
    )
    # Unemulated call INQY sets a fatal problem.
    _, back = prog.call(("F", b"INQY"), ("ACCT-PCB", _area(46)), ("IO", _area(20)))
    assert prog.status(back, "ACCT-PCB") == "AD"
    task.commit()
    assert task.failed
    assert dump_segments_bytes(db) == before

    # Missing PSB is immediately fatal.
    no_psb = ImsBatchTask("NOPSB", None, {"ACCTDB": db}, using=("ACCT-PCB",))
    no_psb.ended()
    assert no_psb.failed
    assert any("no PSB supplied" in p for p in no_psb.problems)


# -- Multi-step shared persistence & rollback on step crash ------------------


def test_multi_step_shared_databases_persist_on_commit_and_revert_on_crash() -> None:
    shared: dict[str, DliDatabase] = {"ACCTDB": _fresh_db()}
    psb = _psb(_PSB_CMPAT_NO)

    # Step 1 inserts a new root + child and commits.
    step1 = ImsBatchTask("STEP1", psb, shared, region_type="DLI", using=("ACCT-PCB",))
    p1 = BatchProgram(step1)
    root = b"600001" + b"STEP ONE USER".ljust(30) + b"000005000" + b" " * 12
    child = b"0001" + b"2026-12-21" + b"000005000" + b"INITIAL".ljust(20)
    assert (
        p1.status(
            p1.call(
                ("F", b"ISRT"),
                ("ACCT-PCB", _area(46)),
                ("IO", root),
                ("SSA", b"ACCOUNT "),
            )[1],
            "ACCT-PCB",
        )
        == "  "
    )
    assert (
        p1.status(
            p1.call(
                ("F", b"ISRT"),
                ("ACCT-PCB", _area(46)),
                ("IO", child),
                ("SSA", b"TRANS   "),
            )[1],
            "ACCT-PCB",
        )
        == "  "
    )
    step1.close()  # close() must not discard uncommitted state before commit()
    step1.commit()
    after_step1 = dump_segments_bytes(shared["ACCTDB"])

    # Step 2 reads Step 1's root and updates it, then commits.
    step2 = ImsBatchTask("STEP2", psb, shared, region_type="DLI", using=("ACCT-PCB",))
    p2 = BatchProgram(step2)
    _, back = p2.call(
        ("F", b"GHU "),
        ("ACCT-PCB", _area(46)),
        ("IO", _area(57)),
        ("SSA", _acct_ssa("600001")),
    )
    assert p2.status(back, "ACCT-PCB") == "  "
    updated = back["IO"].replace(b"000005000", b"000009999")
    _, back = p2.call(("F", b"REPL"), ("ACCT-PCB", _area(46)), ("IO", updated))
    assert p2.status(back, "ACCT-PCB") == "  "
    step2.commit()
    after_step2 = dump_segments_bytes(shared["ACCTDB"])
    assert after_step2 != after_step1
    assert b"000009999" in after_step2

    # Step 3 deletes account 600001 then crashes (caller calls rollback()).
    step3 = ImsBatchTask("STEP3", psb, shared, region_type="DLI", using=("ACCT-PCB",))
    p3 = BatchProgram(step3)
    p3.call(
        ("F", b"GHU "),
        ("ACCT-PCB", _area(46)),
        ("IO", _area(57)),
        ("SSA", _acct_ssa("600001")),
    )
    p3.call(("F", b"DLET"), ("ACCT-PCB", _area(46)), ("IO", _area(57)))
    assert b"600001" not in dump_segments_bytes(shared["ACCTDB"])
    step3.rollback()
    assert dump_segments_bytes(shared["ACCTDB"]) == after_step2
    assert step3.databases_written == set()


# -- DliDatabase unload / snapshot / diff helpers ----------------------------


def test_dli_dump_bytes_roundtrip_and_empty_db() -> None:
    empty = _fresh_db(seed=False)
    assert empty.dump_bytes() == b""
    assert dump_segments_bytes(empty) == b""

    seeded = _fresh_db(seed=True)
    blob = dump_segments_bytes(seeded)
    assert blob.endswith(b"\n")
    assert blob == seeded.dump_bytes()

    reloaded = _fresh_db(seed=False)
    assert reloaded.load_segments(blob.split(b"\n")) == []
    assert diff_databases(reloaded, seeded) is None
    assert diff_segment_dumps(reloaded.dump_bytes(), blob, dbd_name="ACCTDB") is None


def test_diff_segments_and_diff_databases_report_changes_and_counts() -> None:
    db_expected = _fresh_db()
    db_actual = _fresh_db()

    # Identical even with CRLF / trailing spaces.
    crlf = db_expected.dump_bytes().replace(b"\n", b"   \r\n")
    assert diff_segment_dumps(crlf, db_expected.dump_bytes(), dbd_name="ACCTDB") is None

    # Mutate one segment -> structured diff + concise message.
    db_actual.roots[0].data[6:11] = b"ALYX "
    structured = diff_segments(db_actual.dump(), db_expected.dump())
    assert not structured.same
    assert len(structured.changes) == 1
    assert structured.changes[0].index == 1
    assert structured.changes[0].segment_type == "ACCOUNT"
    msg = diff_databases(db_actual, db_expected)
    assert msg is not None
    assert "ACCTDB: segment 1 differs:" in msg
    assert "ALYX" in msg

    # Extra segment -> count diff when prefix matches.
    db_more = _fresh_db()
    db_more.load_segments([b"ACCOUNT 999999EXTRA USER"])
    msg_count = diff_databases(db_more, db_expected)
    assert msg_count is not None
    assert "ACCTDB: expected 6 segment(s), got 7" == msg_count


# -- engine/real_cics.py & engine/ims_chain.py batch wiring ------------------


_BATCH_IMS_SQL_COBOL = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. BMPPGM.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-FUNC          PIC X(4) VALUE 'GU  '.
       01  WS-IO            PIC X(57) VALUE SPACES.
       01  WS-SSA           PIC X(27) VALUE 'ACCOUNT (ACCTNO  = 100001)'.
       01  WS-NAME          PIC X(30) VALUE SPACES.
           EXEC SQL INCLUDE SQLCA END-EXEC.
       LINKAGE SECTION.
       01  IO-PCB           PIC X(48).
       01  ACCT-PCB         PIC X(46).
       PROCEDURE DIVISION.
           ENTRY 'DLITCBL' USING IO-PCB ACCT-PCB.
       MAIN-PARA.
           CALL 'CBLTDLI' USING WS-FUNC ACCT-PCB WS-IO WS-SSA.
           EXEC SQL
               SELECT NAME INTO :WS-NAME FROM ACCTS WHERE ID = 1
           END-EXEC.
           GOBACK.
"""


def test_real_ims_coexists_with_real_sql_and_respects_explicit_overrides(
    tmp_path: Path,
) -> None:
    src = tmp_path / "BMPPGM.cbl"
    src.write_text(_BATCH_IMS_SQL_COBOL, encoding="utf-8")

    # 1. Hybrid real_ims + USE REAL SQL (bare, external DB2 engine).
    cut = tmp_path / "BMPPGM.cut"
    cut.write_text(
        'TESTSUITE "BMP"\nTESTCASE "hybrid"\n    USE REAL SQL\n    PERFORM MAIN-PARA\n',
        encoding="utf-8",
    )
    checked = run_static_checks(src, cut, [], real_cics=True, real_ims=True)
    assert checked.problems == []
    assert checked.uses_broker is True
    assert checked.uses_cics_session is True
    assert checked.parse_result is not None
    assert ims_entry_using(checked.parse_result.ast) == ("IO-PCB", "ACCT-PCB")
    case = checked.suite.test_cases[0]
    assert any(d.real_sql for d in case.mocks)
    assert any(d.real_cics and d.key == "CBLTDLI" for d in case.mocks)

    # 2. Suite-level BEFORE-ALL MOCK CALL "CBLTDLI" overrides real IMS.
    cut_override = tmp_path / "BMPPGM_OVR.cut"
    cut_override.write_text(
        'TESTSUITE "BMP"\n'
        "BEFORE-ALL\n"
        '    MOCK CALL "CBLTDLI"\n'
        '        MOVE "OVERRIDE" TO WS-IO\n'
        "    END-MOCK\n"
        "END-BEFORE\n"
        'TESTCASE "override"\n'
        "    USE REAL SQL\n"
        "    PERFORM MAIN-PARA\n",
        encoding="utf-8",
    )
    checked_ovr = run_static_checks(
        src, cut_override, [], real_cics=True, real_ims=True
    )
    assert checked_ovr.problems == []
    ovr_case = checked_ovr.suite.test_cases[0]
    assert not any(d.real_cics and d.key == "CBLTDLI" for d in ovr_case.mocks)
    assert any(d.real_sql for d in ovr_case.mocks)

    # 3. Case-level MOCK CALL "CBLTDLI" also overrides real IMS.
    cut_case_ovr = tmp_path / "BMPPGM_CASE_OVR.cut"
    cut_case_ovr.write_text(
        'TESTSUITE "BMP"\n'
        'TESTCASE "case-override"\n'
        '    MOCK CALL "CBLTDLI"\n'
        '        MOVE "OVERRIDE" TO WS-IO\n'
        "    END-MOCK\n"
        "    USE REAL SQL\n"
        "    PERFORM MAIN-PARA\n",
        encoding="utf-8",
    )
    checked_case = run_static_checks(
        src, cut_case_ovr, [], real_cics=True, real_ims=True
    )
    assert checked_case.problems == []
    case_ovr = checked_case.suite.test_cases[0]
    assert not any(d.real_cics and d.key == "CBLTDLI" for d in case_ovr.mocks)
    assert any(d.real_sql for d in case_ovr.mocks)


def test_real_ims_keeps_exec_dli_fail_honest_unless_explicitly_mocked(
    tmp_path: Path,
) -> None:
    src = tmp_path / "EXECDLI.cbl"
    src.write_text(
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. EXECDLI.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        "       01  WS-IO PIC X(20).\n"
        "       PROCEDURE DIVISION.\n"
        "       MAIN-PARA.\n"
        "           EXEC DLI GU SEGMENT(ACCOUNT) INTO(WS-IO) END-EXEC.\n"
        "           GOBACK.\n",
        encoding="utf-8",
    )
    # Without MOCK DLI -> refused fail-honest even under real_ims=True.
    cut_unmocked = tmp_path / "EXECDLI.cut"
    cut_unmocked.write_text(
        'TESTSUITE "E"\nTESTCASE "unmocked"\n    PERFORM MAIN-PARA\n',
        encoding="utf-8",
    )
    refused = run_static_checks(src, cut_unmocked, [], real_cics=True, real_ims=True)
    assert any("UNMOCKED_DLI" in p for p in refused.problems)

    # With explicit MOCK DLI -> accepted cleanly.
    cut_mocked = tmp_path / "EXECDLI_OK.cut"
    cut_mocked.write_text(
        'TESTSUITE "E"\n'
        'TESTCASE "mocked"\n'
        '    MOCK DLI "GU"\n'
        '        MOVE "OK" TO WS-IO\n'
        "    END-MOCK\n"
        "    PERFORM MAIN-PARA\n",
        encoding="utf-8",
    )
    ok = run_static_checks(src, cut_mocked, [], real_cics=True, real_ims=True)
    assert ok.problems == []
    # Also verify expand_real_cics accepts case.real_ims=True directly.
    case = ok.suite.test_cases[0]
    case.real_cics = False
    case.real_ims = True
    expand_real_cics(ok.suite, ok.parse_result.ast, ok.surface, ok)
    assert case.real_cics is True
    assert ok.uses_broker is True
    assert ok.uses_cics_session is True


def test_diff_segments_missing_segment_and_multiple_differences() -> None:
    expected = [b"ACCOUNT 100001ALICE", b"TRANS   0001", b"ACCOUNT 100002BOB"]
    # Missing trailing segment (actual shorter than expected).
    shorter = diff_segments(expected[:2], expected)
    assert not shorter.same
    assert shorter.changes[0].actual is None
    assert shorter.changes[0].segment_type == "ACCOUNT"
    assert shorter.format("ACCTDB") == "ACCTDB: expected 3 segment(s), got 2"

    # Two segments differ -> reports count of differences.
    modified = [b"ACCOUNT 100001ALYX", b"TRANS   9999", b"ACCOUNT 100002BOB"]
    multi = diff_segments(modified, expected)
    assert len(multi.changes) == 2
    formatted = multi.format()
    assert formatted is not None
    assert "segment 1 differs:" in formatted
    assert "(2 differences total)" in formatted


def test_ims_batch_error_paths_and_failed_syncpoints() -> None:
    db = _fresh_db()
    before = dump_segments_bytes(db)

    # 1. CHKP on DB PCB (CMPAT=NO), empty call, missing PCB, unknown PCB name.
    task_no = ImsBatchTask(
        "ERRPGM",
        _psb(_PSB_CMPAT_NO),
        {"ACCTDB": db},
        region_type="DLI",
        using=("ACCT-PCB",),
    )
    p = BatchProgram(task_no)
    _, back = p.call(("F", b"CHKP"), ("ACCT-PCB", _area(46)), ("CK", b"C1      "))
    assert p.status(back, "ACCT-PCB") == "AD"
    p.call()  # no function
    p.call(("F", b"GU  "))  # no PCB
    p.call(("F", b"GU  "), ("UNKNOWN-PCB", _area(46)))  # PCB not in USING
    task_no.ended()
    assert task_no.failed
    assert any("CALL with no function" in msg for msg in task_no.problems)
    assert any("with no PCB" in msg for msg in task_no.problems)
    assert any("UNKNOWN-PCB" in msg for msg in task_no.problems)

    # 2. CHKP with no I/O area, then CHKP / BMP GU after fatal failure roll back.
    task_bmp = ImsBatchTask(
        "BMPERR",
        _psb(_PSB_CMPAT_YES),
        {"ACCTDB": db},
        region_type="BMP",
        using=("IO-PCB", "ACCT-PCB"),
    )
    pb = BatchProgram(task_bmp)
    _, back = pb.call(("F", b"CHKP"), ("IO-PCB", _area(48)))
    assert pb.status(back, "IO-PCB") == "  "
    assert task_bmp.checkpoints == [""]

    acct = b"700001" + b"SHOULD BACKOUT".ljust(30) + b"000000100" + b" " * 12
    pb.call(("F", b"ISRT"), ("ACCT-PCB", _area(46)), ("IO", acct), ("SSA", b"ACCOUNT "))
    pb.call(("F", b"INQY"), ("ACCT-PCB", _area(46)), ("IO", _area(10)))
    _, back = pb.call(("F", b"CHKP"), ("IO-PCB", _area(48)), ("CK", b"C2      "))
    assert pb.status(back, "IO-PCB") == "AD"
    assert dump_segments_bytes(db) == before

    pb.call(("F", b"ISRT"), ("ACCT-PCB", _area(46)), ("IO", acct), ("SSA", b"ACCOUNT "))
    _, back = pb.call(("F", b"GU  "), ("IO-PCB", _area(48)), ("MSG", _area(20)))
    assert pb.status(back, "IO-PCB") == "QC"
    assert dump_segments_bytes(db) == before


def test_ims_entry_using_prefers_matching_expected_count() -> None:
    """CardDemo PAUDBLOD pattern: PROCEDURE DIVISION USING lists IO-PCB + DB-PCB
    while a legacy ENTRY 'DLITCBL' USING omits IO-PCB."""
    from lucille.cobol import parse_cobol
    from lucille.mock.engine.ims_chain import ims_entry_using

    source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. PAUDBLOD.
       DATA DIVISION.
       LINKAGE SECTION.
       01 IO-PCB-MASK PIC X(48).
       01 PAUTBPCB    PIC X(48).
       PROCEDURE DIVISION USING IO-PCB-MASK PAUTBPCB.
       MAIN-PARA.
           ENTRY 'DLITCBL' USING PAUTBPCB.
           GOBACK.
"""
    ast = parse_cobol(source, filename="PAUDBLOD.cbl").ast
    assert ast is not None
    assert ims_entry_using(ast) == ("PAUTBPCB",)
    assert ims_entry_using(ast, expected_count=1) == ("PAUTBPCB",)
    assert ims_entry_using(ast, expected_count=2) == ("IO-PCB-MASK", "PAUTBPCB")


def test_diff_segment_dumps_centers_window_past_byte_80() -> None:
    prefix = b"PAUTDTL1" + b"0" * 100
    expected = prefix + b"COFFEE SHOP           END\n"
    actual = prefix + b"TEA HOUSE             END\n"
    msg = diff_segment_dumps(actual, expected, dbd_name="DBPAUTP0")
    assert msg is not None
    assert "at byte 109" in msg
    assert "COFFEE SHOP" in msg
    assert "TEA HOUSE" in msg
