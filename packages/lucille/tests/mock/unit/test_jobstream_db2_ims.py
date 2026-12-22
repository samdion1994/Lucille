"""Unit tests for real persistent DB2 (`Db2SqliteEngine`) and IMS/DL/I (`DliDatabase` / `ImsBatchTask`)
wiring in `lu mock job` and `lu mock app` (`jobstream/db_state.py`, `runner.py`, `app.py`, `app_reach.py`, CLI)."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any, TextIO

from lucille.mock.agent import MockyTools
from lucille.mock.cli.parser import build_parser
from lucille.mock.engine.generate_suite import GenerateSuiteRequest, GenerateSuiteResult
from lucille.mock.engine.run_suite import RunSuiteRequest, RunSuiteResult
from lucille.mock.jobstream.app import (
    load_app_toml,
    map_application,
    run_application,
    write_app_toml,
)
from lucille.mock.jobstream.app_diff import differing_datasets, restored_datasets
from lucille.mock.jobstream.app_reach import reached_jobs
from lucille.mock.jobstream.db_state import (
    CARRY_DB2_FILE,
    CARRY_IMS_DIR,
    StepBroker,
    db2_table_access,
    discover_db_definitions,
    ims_step_info,
)
from lucille.mock.jobstream.runner import (
    JobOptions,
    _expanded,
    run_job_stream,
    step_suite,
)
from lucille.mock.report.results import TestResult as CaseResult
from lucille.mock.runtime.broker import BrokerRequest

# -- sample COBOL, DDL, DBD, PSB, and JCL fixtures ----------------------------

_DDL = """\
CREATE TABLE ACCOUNTS (
    ACCT_ID CHAR(4) NOT NULL PRIMARY KEY,
    BAL     INTEGER NOT NULL
);
"""

_DBD = """\
         DBD   NAME=CUSTDB,ACCESS=HDAM
         SEGM  NAME=CUSTSEG,PARENT=0,BYTES=20
         FIELD NAME=(CUSTID,SEQ,U),BYTES=4,START=1,TYPE=C
         FIELD NAME=CUSTNAME,BYTES=16,START=5,TYPE=C
         DBDGEN
         FINISH
         END
"""

_PSB_LOAD = """\
         PCB   TYPE=DB,DBDNAME=CUSTDB,PROCOPT=I,KEYLEN=4
         SENSEG NAME=CUSTSEG,PARENT=0
         PSBGEN LANG=COBOL,PSBNAME=LOADPSB,CMPAT=NO
         END
"""

_PSB_UPD_BMP = """\
         PCB   TYPE=DB,DBDNAME=CUSTDB,PROCOPT=A,KEYLEN=4
         SENSEG NAME=CUSTSEG,PARENT=0
         PSBGEN LANG=COBOL,PSBNAME=UPDPSB,CMPAT=NO
         END
"""

_PSB_READ = """\
         PCB   TYPE=DB,DBDNAME=CUSTDB,PROCOPT=G,KEYLEN=4
         SENSEG NAME=CUSTSEG,PARENT=0
         PSBGEN LANG=COBOL,PSBNAME=READPSB,CMPAT=YES
         END
"""

_DB2_WRITER_CBL = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. DB2WRT.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-ID  PIC X(4) VALUE '0001'.
       01 WS-BAL PIC S9(9) COMP VALUE 100.
       EXEC SQL INCLUDE SQLCA END-EXEC.
       PROCEDURE DIVISION.
       MAIN-PARA.
           EXEC SQL
               INSERT INTO ACCOUNTS (ACCT_ID, BAL)
               VALUES (:WS-ID, :WS-BAL)
           END-EXEC.
           GOBACK.
"""

_DB2_READER_CBL = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. DB2RDR.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-ID  PIC X(4) VALUE '0001'.
       01 WS-BAL PIC S9(9) COMP VALUE 0.
       EXEC SQL INCLUDE SQLCA END-EXEC.
       PROCEDURE DIVISION.
       MAIN-PARA.
           EXEC SQL
               SELECT BAL INTO :WS-BAL FROM ACCOUNTS
               WHERE ACCT_ID = :WS-ID
           END-EXEC.
           EXEC SQL
               UPDATE ACCOUNTS SET BAL = :WS-BAL + 50
               WHERE ACCT_ID = :WS-ID
           END-EXEC.
           GOBACK.
"""

_DB2_SELECT_ONLY_CBL = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. DB2SEL.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-ID  PIC X(4) VALUE '0001'.
       01 WS-BAL PIC S9(9) COMP VALUE 0.
       EXEC SQL INCLUDE SQLCA END-EXEC.
       PROCEDURE DIVISION.
       MAIN-PARA.
           EXEC SQL
               SELECT BAL INTO :WS-BAL FROM ACCOUNTS
               WHERE ACCT_ID = :WS-ID
           END-EXEC.
           GOBACK.
"""

_IMS_LOAD_CBL = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. IMSLOAD.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-SEG PIC X(20) VALUE '0001ALICE           '.
       LINKAGE SECTION.
       01 CUST-PCB PIC X(48).
       PROCEDURE DIVISION.
           ENTRY 'DLITCBL' USING CUST-PCB.
       MAIN-PARA.
           CALL 'CBLTDLI' USING 'ISRT' CUST-PCB WS-SEG.
           GOBACK.
"""

_IMS_UPD_CBL = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. IMSUPD.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-SEG PIC X(20) VALUE SPACES.
       LINKAGE SECTION.
       01 IO-PCB   PIC X(48).
       01 CUST-PCB PIC X(48).
       PROCEDURE DIVISION.
           ENTRY 'DLITCBL' USING IO-PCB CUST-PCB.
       MAIN-PARA.
           CALL 'CBLTDLI' USING 'GHU ' CUST-PCB WS-SEG.
           CALL 'CBLTDLI' USING 'REPL' CUST-PCB WS-SEG.
           GOBACK.
"""


def _mock_checked_for(program_path: Path, using: tuple[str, ...] = ()) -> Any:
    """Minimal StaticCheckResult stand-in for fake SuiteEngine unit tests."""
    entries = (
        [SimpleNamespace(entry_name="DLITCBL", using_parameters=list(using))]
        if using
        else []
    )
    ast = SimpleNamespace(
        get_entry_statements=lambda: entries,
        get_division=lambda _name: None,
    )
    return SimpleNamespace(
        lines=program_path.read_text(encoding="utf-8").splitlines(),
        parse_result=SimpleNamespace(ast=ast),
    )


@dataclass
class _BrokerFakeEngine:
    """In-process fake SuiteEngine that executes user-provided broker actions."""

    actions: dict[str, Any]
    using_by_prog: dict[str, tuple[str, ...]]
    seen_requests: list[tuple[str, str, RunSuiteRequest]]

    def generate(
        self, request: GenerateSuiteRequest, out: TextIO | None = None
    ) -> GenerateSuiteResult:
        prog = Path(request.program).stem.upper()
        src = Path(request.program).read_text(encoding="utf-8")
        mocks: list[str] = []
        if "EXEC SQL" in src:
            mocks += [
                '    MOCK SQL "INSERT"',
                "        MOVE 0 TO SQLCODE",
                "    END-MOCK",
            ]
        if "CBLTDLI" in src:
            mocks += ['    MOCK CALL "CBLTDLI"', "        CONTINUE", "    END-MOCK"]
        cut_lines = [
            f'TESTSUITE "{prog}"',
            'TESTCASE "happy"',
            *mocks,
            "    PERFORM MAIN-PARA",
        ]
        Path(request.output or "").write_text(
            "\n".join(cut_lines) + "\n", encoding="utf-8"
        )
        return GenerateSuiteResult(exit_code=0, cut_path=Path(request.output or ""))

    def run(
        self, request: RunSuiteRequest, out: TextIO | None = None
    ) -> RunSuiteResult:
        prog = Path(request.program or "").stem.upper()
        cut_text = Path(request.cut or "").read_text(encoding="utf-8")
        self.seen_requests.append((prog, cut_text, request))
        broker = None
        if request.prepare_broker is not None:
            checked = _mock_checked_for(
                Path(request.program or ""),
                using=self.using_by_prog.get(prog, ()),
            )
            broker = request.prepare_broker(checked)
        action = self.actions.get(prog)
        status = "passed"
        rc = "0"
        crash_detail = None
        if action is not None:
            outcome = action(broker, cut_text, request)
            if isinstance(outcome, dict):
                status = outcome.get("status", "passed")
                rc = str(outcome.get("rc", "0"))
                crash_detail = outcome.get("crashDetail")
                if outcome.get("refused"):
                    if out is not None:
                        out.write(outcome["refused"] + "\n")
                    return RunSuiteResult(exit_code=1, report=None, cases=())
        case_doc: dict[str, Any] = {"name": "step", "status": status}
        if crash_detail:
            case_doc["crashDetail"] = crash_detail
        return RunSuiteResult(
            exit_code=0 if status == "passed" else 1,
            report={"cases": [case_doc]},
            cases=(CaseResult(case_id="001", case_name="step", return_code=rc),),
        )


def _send_dli(
    broker: StepBroker,
    iface: str,
    args: list[tuple[str, bytes, str]],
    *,
    line: int = 10,
) -> tuple[str, dict[str, bytes]]:
    """Speak the WireTask PUT -> DLI -> GET protocol against *broker*."""
    fields: dict[str, str] = {"LINE": str(line), "IFACE": iface, "ARGS": str(len(args))}
    seq = 1
    for idx, (_arg_name, data, data_name) in enumerate(args, 1):
        wire_name = f"A{idx}"
        if data_name:
            fields[f"{wire_name}@"] = data_name
        broker.handle(
            BrokerRequest(
                seq=seq,
                category="CICS",
                key="PUT",
                fields={"N": wire_name, "X": data.hex()},
            )
        )
        seq += 1
    resp = broker.handle(
        BrokerRequest(seq=seq, category="CICS", key="DLI", fields=fields)
    )
    seq += 1
    returned: dict[str, bytes] = {}
    for idx, (arg_name, data, _data_name) in enumerate(args, 1):
        if idx == 1:
            continue
        wire_name = f"A{idx}"
        got = broker.handle(
            BrokerRequest(
                seq=seq,
                category="CICS",
                key="GET",
                fields={"N": wire_name, "O": "0", "M": str(len(data))},
            )
        )
        seq += 1
        if got.status == "0":
            total = int(got.fields.get("T", "0"))
            raw = bytes.fromhex(got.fields.get("X", ""))[:total]
            returned[arg_name] = raw
    return resp.status, returned


# -- 1. DB2 persistent state, rollback, hybrid overrides, carry ---------------


def test_job_db2_persists_across_steps_and_snapshots_diff(tmp_path: Path) -> None:
    src = tmp_path / "src"
    src.mkdir()
    (src / "DB2WRT.cbl").write_text(_DB2_WRITER_CBL, encoding="utf-8")
    (src / "DB2RDR.cbl").write_text(_DB2_READER_CBL, encoding="utf-8")
    ddl = tmp_path / "schema.sql"
    ddl.write_text(_DDL, encoding="utf-8")
    seed = tmp_path / "seed.json"
    seed.write_text(
        json.dumps({"ACCOUNTS": [{"ACCT_ID": "0000", "BAL": 10}]}),
        encoding="utf-8",
    )
    jcl = tmp_path / "DB2JOB.jcl"
    jcl.write_text(
        """\
//DB2JOB JOB (1),'DB2'
//STEP1 EXEC PGM=IKJEFT01
//SYSTSIN DD *
  DSN SYSTEM(DB2P)
  RUN PROGRAM(DB2WRT) PLAN(P1)
  END
/*
//STEP2 EXEC PGM=IKJEFT01
//SYSTSIN DD *
  DSN SYSTEM(DB2P)
  RUN PROGRAM(DB2RDR) PLAN(P1)
  END
/*
""",
        encoding="utf-8",
    )
    data = tmp_path / "data"
    data.mkdir()
    expected = tmp_path / "expected"

    def step1_action(broker: StepBroker, cut_text: str, _req: RunSuiteRequest) -> None:
        assert "USE REAL SQL" in cut_text
        assert 'MOCK SQL "INSERT"' not in cut_text
        res = broker.handle(
            BrokerRequest(
                seq=1,
                category="SQL",
                key="INSERT INTO ACCOUNTS (ACCT_ID, BAL) VALUES (:WS-ID, :WS-BAL)",
                fields={"WS-ID": "0001", "WS-BAL#N": "100"},
            )
        )
        assert res.fields["SQLCODE"] == "0"

    def step2_action(broker: StepBroker, _cut_text: str, _req: RunSuiteRequest) -> None:
        res1 = broker.handle(
            BrokerRequest(
                seq=1,
                category="SQL",
                key="SELECT BAL INTO :WS-BAL FROM ACCOUNTS WHERE ACCT_ID = :WS-ID",
                fields={"WS-ID": "0001"},
            )
        )
        assert res1.fields["SQLCODE"] == "0"
        assert res1.fields["WS-BAL"] == "100"
        res2 = broker.handle(
            BrokerRequest(
                seq=2,
                category="SQL",
                key="UPDATE ACCOUNTS SET BAL = :WS-BAL WHERE ACCT_ID = :WS-ID",
                fields={"WS-ID": "0001", "WS-BAL#N": "150"},
            )
        )
        assert res2.fields["SQLCODE"] == "0"

    engine = _BrokerFakeEngine(
        actions={"DB2WRT": step1_action, "DB2RDR": step2_action},
        using_by_prog={},
        seen_requests=[],
    )
    # Record run
    rec = run_job_stream(
        JobOptions(
            jcl=jcl,
            sources=[src],
            data=data,
            expected=expected,
            record=True,
            engine=engine,
            ddl=[ddl],
            db_seed=[seed],
        )
    )
    assert rec["verdict"] == "recorded", rec
    assert "DB2.ACCOUNTS" in rec["steps"][0]["writes"]
    assert "DB2.ACCOUNTS" in rec["steps"][1]["reads"]
    assert "DB2.ACCOUNTS" in rec["steps"][1]["writes"]
    snap_file = expected / "DB2.ACCOUNTS.json"
    assert snap_file.is_file()
    rows = json.loads(snap_file.read_text(encoding="utf-8"))
    assert rows == [
        {"ACCT_ID": "0000", "BAL": 10},
        {"ACCT_ID": "0001", "BAL": 150},
    ]

    # Compare run -> matches
    cmp_ok = run_job_stream(
        JobOptions(
            jcl=jcl,
            sources=[src],
            data=data,
            expected=expected,
            record=False,
            engine=engine,
            ddl=[ddl],
            db_seed=[seed],
        )
    )
    assert cmp_ok["verdict"] == "passed", cmp_ok
    assert any(
        d["name"] == "DB2.ACCOUNTS.json" and d["status"] == "same"
        for d in cmp_ok["datasets"]
    )

    # Mutate expected golden -> compare detects diff
    snap_file.write_text(
        json.dumps([{"ACCT_ID": "0000", "BAL": 10}, {"ACCT_ID": "0001", "BAL": 999}]),
        encoding="utf-8",
    )
    cmp_diff = run_job_stream(
        JobOptions(
            jcl=jcl,
            sources=[src],
            data=data,
            expected=expected,
            record=False,
            engine=engine,
            ddl=[ddl],
            db_seed=[seed],
        )
    )
    assert cmp_diff["verdict"] == "failed", cmp_diff
    ds = next(d for d in cmp_diff["datasets"] if d["name"] == "DB2.ACCOUNTS.json")
    assert ds["status"] == "differs"
    assert ds["detail"]


def test_job_db2_rollback_on_step_abend(tmp_path: Path) -> None:
    src = tmp_path / "src"
    src.mkdir()
    (src / "DB2WRT.cbl").write_text(_DB2_WRITER_CBL, encoding="utf-8")
    (src / "DB2RDR.cbl").write_text(_DB2_READER_CBL, encoding="utf-8")
    ddl = tmp_path / "schema.sql"
    ddl.write_text(_DDL, encoding="utf-8")
    jcl = tmp_path / "DB2ABND.jcl"
    jcl.write_text(
        """\
//DB2ABND JOB (1),'ABEND'
//S1 EXEC PGM=IKJEFT01
//SYSTSIN DD *
  RUN PROGRAM(DB2WRT)
/*
//S2 EXEC PGM=IKJEFT01
//SYSTSIN DD *
  RUN PROGRAM(DB2RDR)
/*
""",
        encoding="utf-8",
    )
    data = tmp_path / "data"
    data.mkdir()
    expected = tmp_path / "expected"

    def ok_insert(broker: StepBroker, _cut: str, _req: RunSuiteRequest) -> None:
        broker.handle(
            BrokerRequest(
                seq=1,
                category="SQL",
                key="INSERT INTO ACCOUNTS (ACCT_ID, BAL) VALUES ('0001', 100)",
                fields={},
            )
        )

    def abending_update(
        broker: StepBroker, _cut: str, _req: RunSuiteRequest
    ) -> dict[str, Any]:
        broker.handle(
            BrokerRequest(
                seq=1,
                category="SQL",
                key="UPDATE ACCOUNTS SET BAL = 999 WHERE ACCT_ID = '0001'",
                fields={},
            )
        )
        return {"status": "crashed", "crashDetail": "S0C7 data exception"}

    engine = _BrokerFakeEngine(
        actions={"DB2WRT": ok_insert, "DB2RDR": abending_update},
        using_by_prog={},
        seen_requests=[],
    )
    report = run_job_stream(
        JobOptions(
            jcl=jcl,
            sources=[src],
            data=data,
            expected=expected,
            record=True,
            engine=engine,
            ddl=[ddl],
        )
    )
    assert report["steps"][0]["status"] == "ran"
    assert report["steps"][1]["status"] == "abended"
    rows = json.loads((expected / "DB2.ACCOUNTS.json").read_text(encoding="utf-8"))
    # Step 2's uncommitted update to 999 was rolled back; Step 1's 100 remains!
    assert rows == [{"ACCT_ID": "0001", "BAL": 100}]


def test_job_db2_hybrid_mock_override_and_refusal_detail(tmp_path: Path) -> None:
    src = tmp_path / "src"
    src.mkdir()
    (src / "DB2WRT.cbl").write_text(_DB2_WRITER_CBL, encoding="utf-8")
    ddl = tmp_path / "schema.sql"
    ddl.write_text(_DDL, encoding="utf-8")
    jcl = tmp_path / "DB2HYB.jcl"
    jcl.write_text(
        """\
//DB2HYB JOB (1),'HYB'
//S1 EXEC PGM=IKJEFT01
//SYSTSIN DD *
  RUN PROGRAM(DB2WRT)
/*
""",
        encoding="utf-8",
    )
    data = tmp_path / "data"
    data.mkdir()

    seen: list[tuple[str, str, RunSuiteRequest]] = []
    engine = _BrokerFakeEngine(actions={}, using_by_prog={}, seen_requests=seen)
    run_job_stream(
        JobOptions(
            jcl=jcl,
            sources=[src],
            data=data,
            engine=engine,
            ddl=[ddl],
            mocks={"DB2WRT": {'SQL "MERGE INTO"': ["MOVE 0 TO SQLCODE"]}},
        )
    )
    assert len(seen) == 1
    _prog, cut_text, _req = seen[0]
    assert "USE REAL SQL" in cut_text
    assert 'MOCK SQL "MERGE INTO"' in cut_text
    assert 'MOCK SQL "INSERT"' not in cut_text

    # Untranslatable SQL refusal surfaces directly in step detail
    refused_engine = _BrokerFakeEngine(
        actions={
            "DB2WRT": lambda _b, _c, _r: {
                "refused": "lu mock run: refused (UNTRANSLATABLE_SQL): line 10: MERGE INTO"
            }
        },
        using_by_prog={},
        seen_requests=[],
    )
    gapped = run_job_stream(
        JobOptions(
            jcl=jcl,
            sources=[src],
            data=data,
            engine=refused_engine,
            ddl=[ddl],
        )
    )
    assert gapped["verdict"] == "incomplete"
    assert "UNTRANSLATABLE_SQL" in gapped["steps"][0]["detail"]


def test_job_db2_fail_honest_missing_ddl_or_seed_without_ddl(tmp_path: Path) -> None:
    jcl = tmp_path / "J.jcl"
    jcl.write_text("//J JOB 1\n//S1 EXEC PGM=IEFBR14\n", encoding="utf-8")
    data = tmp_path / "data"
    data.mkdir()
    seed = tmp_path / "seed.json"
    seed.write_text("{}", encoding="utf-8")

    # Seed without DDL -> incomplete gap
    r1 = run_job_stream(JobOptions(jcl=jcl, sources=[], data=data, db_seed=[seed]))
    assert r1["verdict"] == "incomplete"
    assert any("--ddl" in g for g in r1["gaps"])

    # Missing DDL file -> incomplete gap
    r2 = run_job_stream(
        JobOptions(jcl=jcl, sources=[], data=data, ddl=[tmp_path / "nope.sql"])
    )
    assert r2["verdict"] == "incomplete"
    assert any("nope.sql" in g for g in r2["gaps"])


# -- 2. IMS persistent state, CMPAT/BMP, ROLL backout, fail-honest gaps -------


def test_ims_step_info_extracts_region_and_psb() -> None:
    dli_step = SimpleNamespace(program="DFSRRC00", parm="DLI,IMSLOAD,LOADPSB")
    info = ims_step_info(dli_step)
    assert info is not None
    assert (info.program, info.region_type, info.psb_name) == (
        "IMSLOAD",
        "DLI",
        "LOADPSB",
    )
    default_psb = SimpleNamespace(program="DFSRRC00", parm="BMP,IMSUPD")
    info2 = ims_step_info(default_psb)
    assert info2 is not None
    assert (info2.program, info2.region_type, info2.psb_name) == (
        "IMSUPD",
        "BMP",
        "IMSUPD",
    )
    assert ims_step_info(SimpleNamespace(program="IKJEFT01", parm="")) is None


def test_job_ims_persists_across_steps_and_rolls_back_on_roll(tmp_path: Path) -> None:
    src = tmp_path / "src"
    src.mkdir()
    (src / "IMSLOAD.cbl").write_text(_IMS_LOAD_CBL, encoding="utf-8")
    (src / "IMSUPD.cbl").write_text(_IMS_UPD_CBL, encoding="utf-8")
    dbd_dir = tmp_path / "dbd"
    psb_dir = tmp_path / "psb"
    dbd_dir.mkdir()
    psb_dir.mkdir()
    (dbd_dir / "CUSTDB.dbd").write_text(_DBD, encoding="utf-8")
    (psb_dir / "LOADPSB.psb").write_text(_PSB_LOAD, encoding="utf-8")
    (psb_dir / "UPDPSB.psb").write_text(_PSB_UPD_BMP, encoding="utf-8")

    jcl = tmp_path / "IMSJOB.jcl"
    jcl.write_text(
        """\
//IMSJOB JOB (1),'IMS'
//S1 EXEC PGM=DFSRRC00,PARM='DLI,IMSLOAD,LOADPSB'
//S2 EXEC PGM=DFSRRC00,PARM='BMP,IMSUPD,UPDPSB'
""",
        encoding="utf-8",
    )
    data = tmp_path / "data"
    data.mkdir()
    expected = tmp_path / "expected"

    def load_action(broker: StepBroker, cut_text: str, req: RunSuiteRequest) -> None:
        assert req.real_ims is True
        assert 'MOCK CALL "CBLTDLI"' not in cut_text
        # DLI + CMPAT=NO -> CUST-PCB is directly arg 1 (no I/O PCB)
        _resp, ret = _send_dli(
            broker,
            "CBLTDLI",
            [
                ("FN", b"ISRT", ""),
                ("PCB", b" " * 48, "CUST-PCB"),
                ("IO", b"0001ALICE           ", "WS-SEG"),
                ("SSA", b"CUSTSEG ", "WS-SSA"),
            ],
        )
        assert ret["PCB"][10:12] == b"  "

    def upd_action(broker: StepBroker, _cut: str, req: RunSuiteRequest) -> None:
        assert req.real_ims is True
        # BMP -> IO-PCB at arg 1, CUST-PCB at arg 2
        _r1, ret1 = _send_dli(
            broker,
            "CBLTDLI",
            [
                ("FN", b"GHU ", ""),
                ("PCB", b" " * 48, "CUST-PCB"),
                ("IO", b" " * 20, "WS-SEG"),
                ("SSA", b"CUSTSEG (CUSTID  = 0001)", "WS-SSA"),
            ],
        )
        assert ret1["PCB"][10:12] == b"  "
        assert ret1["IO"].startswith(b"0001ALICE")
        _r2, ret2 = _send_dli(
            broker,
            "CBLTDLI",
            [
                ("FN", b"REPL", ""),
                ("PCB", b" " * 48, "CUST-PCB"),
                ("IO", b"0001ALICE UPDATED   ", "WS-SEG"),
            ],
        )
        assert ret2["PCB"][10:12] == b"  "

    engine = _BrokerFakeEngine(
        actions={"IMSLOAD": load_action, "IMSUPD": upd_action},
        using_by_prog={
            "IMSLOAD": ("CUST-PCB",),
            "IMSUPD": ("IO-PCB", "CUST-PCB"),
        },
        seen_requests=[],
    )
    rec = run_job_stream(
        JobOptions(
            jcl=jcl,
            sources=[src],
            data=data,
            expected=expected,
            record=True,
            engine=engine,
            dbd=[dbd_dir],
            psb=[psb_dir],
        )
    )
    assert rec["verdict"] == "recorded", rec
    seg_file = expected / "IMS.CUSTDB.seg"
    assert seg_file.is_file()
    assert b"CUSTSEG 0001ALICE UPDATED" in seg_file.read_bytes()

    # Now verify ROLL abend in S2 rolls back S2's REPL while preserving S1's ISRT!
    def roll_action(broker: StepBroker, _cut: str, _req: RunSuiteRequest) -> None:
        _send_dli(
            broker,
            "CBLTDLI",
            [
                ("FN", b"GHU ", ""),
                ("PCB", b" " * 48, "CUST-PCB"),
                ("IO", b" " * 20, "WS-SEG"),
                ("SSA", b"CUSTSEG (CUSTID  = 0001)", "WS-SSA"),
            ],
        )
        _send_dli(
            broker,
            "CBLTDLI",
            [
                ("FN", b"REPL", ""),
                ("PCB", b" " * 48, "CUST-PCB"),
                ("IO", b"0001ROLLED BACK     ", "WS-SEG"),
            ],
        )
        status, _ = _send_dli(broker, "CBLTDLI", [("FN", b"ROLL", "")])
        assert status == "99"

    roll_expected = tmp_path / "expected_roll"
    roll_engine = _BrokerFakeEngine(
        actions={"IMSLOAD": load_action, "IMSUPD": roll_action},
        using_by_prog={
            "IMSLOAD": ("CUST-PCB",),
            "IMSUPD": ("IO-PCB", "CUST-PCB"),
        },
        seen_requests=[],
    )
    rolled = run_job_stream(
        JobOptions(
            jcl=jcl,
            sources=[src],
            data=data,
            expected=roll_expected,
            record=True,
            engine=roll_engine,
            dbd=[dbd_dir],
            psb=[psb_dir],
        )
    )
    assert rolled["steps"][0]["status"] == "ran"
    assert rolled["steps"][1]["status"] == "abended"
    assert "U0778" in (rolled["steps"][1]["detail"] or "")
    content = (roll_expected / "IMS.CUSTDB.seg").read_bytes()
    assert b"0001ALICE" in content
    assert b"ROLLED BACK" not in content


def test_job_ims_missing_psb_or_dbd_fails_honestly(tmp_path: Path) -> None:
    src = tmp_path / "src"
    src.mkdir()
    (src / "IMSLOAD.cbl").write_text(_IMS_LOAD_CBL, encoding="utf-8")
    dbd_dir = tmp_path / "dbd"
    dbd_dir.mkdir()
    (dbd_dir / "CUSTDB.dbd").write_text(_DBD, encoding="utf-8")
    jcl = tmp_path / "J.jcl"
    jcl.write_text(
        "//J JOB 1\n//S1 EXEC PGM=DFSRRC00,PARM='DLI,IMSLOAD,MISSINGP'\n",
        encoding="utf-8",
    )
    data = tmp_path / "data"
    data.mkdir()
    engine = _BrokerFakeEngine(actions={}, using_by_prog={}, seen_requests=[])
    report = run_job_stream(
        JobOptions(
            jcl=jcl,
            sources=[src],
            data=data,
            engine=engine,
            dbd=[dbd_dir],
        )
    )
    assert report["verdict"] == "incomplete"
    assert "MISSINGP" in (report["steps"][0]["detail"] or "")


def test_job_backward_compatible_without_ddl_or_dbd(tmp_path: Path) -> None:
    src = tmp_path / "src"
    src.mkdir()
    (src / "DB2WRT.cbl").write_text(_DB2_WRITER_CBL, encoding="utf-8")
    jcl = tmp_path / "J.jcl"
    jcl.write_text(
        "//J JOB 1\n//S1 EXEC PGM=IKJEFT01\n//SYSTSIN DD *\n  RUN PROGRAM(DB2WRT)\n/*\n",
        encoding="utf-8",
    )
    data = tmp_path / "data"
    data.mkdir()
    seen: list[tuple[str, str, RunSuiteRequest]] = []
    engine = _BrokerFakeEngine(actions={}, using_by_prog={}, seen_requests=seen)
    report = run_job_stream(
        JobOptions(jcl=jcl, sources=[src], data=data, engine=engine)
    )
    assert report["verdict"] == "passed"
    assert len(seen) == 1
    _prog, cut_text, req = seen[0]
    assert "USE REAL SQL" not in cut_text
    assert 'MOCK SQL "INSERT"' in cut_text
    assert req.prepare_broker is None
    assert req.real_ims is False


# -- 3. App init lineage ordering, carry across jobs, app.toml & app_reach ----


def test_app_init_discovers_ddl_dbd_psb_orders_by_db_lineage_and_roundtrips(
    tmp_path: Path,
) -> None:
    root = tmp_path / "shop"
    for sub in ("jcl", "src", "ddl", "dbd", "psb"):
        (root / sub).mkdir(parents=True)
    # Non-DDL SQL file must NOT be auto-discovered as DDL
    (root / "ddl" / "query.sql").write_text(
        "SELECT * FROM ACCOUNTS;\n", encoding="utf-8"
    )
    (root / "ddl" / "schema.sql").write_text(_DDL, encoding="utf-8")
    (root / "dbd" / "CUSTDB.dbd").write_text(_DBD, encoding="utf-8")
    (root / "psb" / "LOADPSB.psb").write_text(_PSB_LOAD, encoding="utf-8")
    (root / "psb" / "READPSB.psb").write_text(_PSB_READ, encoding="utf-8")

    (root / "src" / "DB2WRT.cbl").write_text(_DB2_WRITER_CBL, encoding="utf-8")
    (root / "src" / "DB2SEL.cbl").write_text(_DB2_SELECT_ONLY_CBL, encoding="utf-8")
    (root / "src" / "IMSLOAD.cbl").write_text(_IMS_LOAD_CBL, encoding="utf-8")
    (root / "src" / "IMSRDR.cbl").write_text(
        _IMS_UPD_CBL.replace("IMSUPD", "IMSRDR"), encoding="utf-8"
    )

    # Deliberately name reader jobs BEFORE writer jobs alphabetically!
    (root / "jcl" / "A_DB2RDR.jcl").write_text(
        "//ADB2RDR JOB 1\n//S1 EXEC PGM=IKJEFT01\n//SYSTSIN DD *\n  RUN PROGRAM(DB2SEL)\n/*\n",
        encoding="utf-8",
    )
    (root / "jcl" / "Z_DB2WRT.jcl").write_text(
        "//ZDB2WRT JOB 1\n//S1 EXEC PGM=IKJEFT01\n//SYSTSIN DD *\n  RUN PROGRAM(DB2WRT)\n/*\n",
        encoding="utf-8",
    )
    (root / "jcl" / "A_IMSRDR.jcl").write_text(
        "//AIMSRDR JOB 1\n//S1 EXEC PGM=DFSRRC00,PARM='DLI,IMSRDR,READPSB'\n",
        encoding="utf-8",
    )
    (root / "jcl" / "Z_IMSWRT.jcl").write_text(
        "//ZIMSWRT JOB 1\n//S1 EXEC PGM=DFSRRC00,PARM='DLI,IMSLOAD,LOADPSB'\n",
        encoding="utf-8",
    )

    engine = _BrokerFakeEngine(actions={}, using_by_prog={}, seen_requests=[])
    mapped = map_application(root, engine=engine, scenario_inputs=False, probes=False)
    assert [p.name for p in mapped.ddl] == ["schema.sql"]
    assert mapped.dbd == [root / "dbd"]
    assert mapped.psb == [root / "psb"]

    names = [j.name for j in mapped.jobs]
    assert names.index("ZDB2WRT") < names.index("ADB2RDR")
    assert names.index("ZIMSWRT") < names.index("AIMSRDR")

    # Placeholder SQL and IMS mocks stripped when real DB2/IMS are configured
    by_prog = {p.name: p for p in mapped.programs}
    assert not any(h.startswith("SQL ") for h, _ in by_prog["DB2WRT"].mocks)
    assert not any("CBLTDLI" in h for h, _ in by_prog["IMSLOAD"].mocks)
    assert by_prog["IMSLOAD"].ims_databases == ["CUSTDB"]

    # app.toml round-trip
    toml_path = root / "app.toml"
    write_app_toml(mapped, toml_path)
    loaded = load_app_toml(toml_path)
    assert [p.name for p in loaded.ddl] == ["schema.sql"]
    assert len(loaded.dbd) == 1
    assert len(loaded.psb) == 1
    loaded_by_job = {j.name: j for j in loaded.jobs}
    assert "DB2.ACCOUNTS" in loaded_by_job["ZDB2WRT"].db_writes
    assert "DB2.ACCOUNTS" in loaded_by_job["ADB2RDR"].db_reads
    assert "IMS.CUSTDB" in loaded_by_job["ZIMSWRT"].db_writes
    assert "IMS.CUSTDB" in loaded_by_job["AIMSRDR"].db_reads

    # app_reach follows DB2 and IMS writer -> reader closure!
    reach_db2 = reached_jobs(loaded, [root / "src" / "DB2WRT.cbl"])
    assert reach_db2 is not None
    assert reach_db2.jobs == ["ZDB2WRT", "ADB2RDR"]
    reach_ims = reached_jobs(loaded, [root / "src" / "IMSLOAD.cbl"])
    assert reach_ims is not None
    assert reach_ims.jobs == ["ZIMSWRT", "AIMSRDR"]


def test_app_run_carries_db2_and_ims_state_across_jobs(tmp_path: Path) -> None:
    root = tmp_path / "app"
    for sub in ("jcl", "src", "ddl", "dbd", "psb"):
        (root / sub).mkdir(parents=True)
    (root / "ddl" / "schema.sql").write_text(_DDL, encoding="utf-8")
    (root / "dbd" / "CUSTDB.dbd").write_text(_DBD, encoding="utf-8")
    (root / "psb" / "LOADPSB.psb").write_text(_PSB_LOAD, encoding="utf-8")
    (root / "psb" / "UPDPSB.psb").write_text(_PSB_UPD_BMP, encoding="utf-8")
    (root / "src" / "DB2WRT.cbl").write_text(_DB2_WRITER_CBL, encoding="utf-8")
    (root / "src" / "DB2RDR.cbl").write_text(_DB2_READER_CBL, encoding="utf-8")
    (root / "src" / "IMSLOAD.cbl").write_text(_IMS_LOAD_CBL, encoding="utf-8")
    (root / "src" / "IMSUPD.cbl").write_text(_IMS_UPD_CBL, encoding="utf-8")
    (root / "jcl" / "JOB1.jcl").write_text(
        """\
//JOB1 JOB 1
//S1 EXEC PGM=IKJEFT01
//SYSTSIN DD *
  RUN PROGRAM(DB2WRT)
/*
//S2 EXEC PGM=DFSRRC00,PARM='DLI,IMSLOAD,LOADPSB'
""",
        encoding="utf-8",
    )
    (root / "jcl" / "JOB2.jcl").write_text(
        """\
//JOB2 JOB 1
//S1 EXEC PGM=IKJEFT01
//SYSTSIN DD *
  RUN PROGRAM(DB2RDR)
/*
//S2 EXEC PGM=DFSRRC00,PARM='BMP,IMSUPD,UPDPSB'
""",
        encoding="utf-8",
    )

    def db2_wrt(broker: StepBroker, _c: str, _r: RunSuiteRequest) -> None:
        broker.handle(
            BrokerRequest(
                seq=1,
                category="SQL",
                key="INSERT INTO ACCOUNTS (ACCT_ID, BAL) VALUES ('0001', 200)",
                fields={},
            )
        )

    def db2_rdr(broker: StepBroker, _c: str, _r: RunSuiteRequest) -> None:
        res = broker.handle(
            BrokerRequest(
                seq=1,
                category="SQL",
                key="SELECT BAL INTO :WS-BAL FROM ACCOUNTS WHERE ACCT_ID = '0001'",
                fields={},
            )
        )
        assert res.fields["SQLCODE"] == "0"
        assert res.fields["WS-BAL"] == "200"
        broker.handle(
            BrokerRequest(
                seq=2,
                category="SQL",
                key="UPDATE ACCOUNTS SET BAL = 275 WHERE ACCT_ID = '0001'",
                fields={},
            )
        )

    def ims_load(broker: StepBroker, _c: str, _r: RunSuiteRequest) -> None:
        _send_dli(
            broker,
            "CBLTDLI",
            [
                ("FN", b"ISRT", ""),
                ("PCB", b" " * 48, "CUST-PCB"),
                ("IO", b"0001BOB             ", "WS-SEG"),
                ("SSA", b"CUSTSEG ", "WS-SSA"),
            ],
        )

    def ims_upd(broker: StepBroker, _c: str, _r: RunSuiteRequest) -> None:
        _, got = _send_dli(
            broker,
            "CBLTDLI",
            [
                ("FN", b"GHU ", ""),
                ("PCB", b" " * 48, "CUST-PCB"),
                ("IO", b" " * 20, "WS-SEG"),
                ("SSA", b"CUSTSEG (CUSTID  = 0001)", "WS-SSA"),
            ],
        )
        assert got["IO"].startswith(b"0001BOB")
        _send_dli(
            broker,
            "CBLTDLI",
            [
                ("FN", b"REPL", ""),
                ("PCB", b" " * 48, "CUST-PCB"),
                ("IO", b"0001BOB CARRIES     ", "WS-SEG"),
            ],
        )

    engine = _BrokerFakeEngine(
        actions={
            "DB2WRT": db2_wrt,
            "DB2RDR": db2_rdr,
            "IMSLOAD": ims_load,
            "IMSUPD": ims_upd,
        },
        using_by_prog={"IMSLOAD": ("CUST-PCB",), "IMSUPD": ("IO-PCB", "CUST-PCB")},
        seen_requests=[],
    )
    app = map_application(
        root,
        engine=engine,
        order=["JOB1", "JOB2"],
        scenario_inputs=False,
        probes=False,
    )
    rec = run_application(app, record=True, engine=engine)
    assert rec["verdict"] == "recorded", rec
    # Internal carry DB files are never reported as user datasets
    for job_rep in rec["jobs"]:
        assert CARRY_DB2_FILE not in job_rep["new_datasets"]
        assert CARRY_IMS_DIR not in job_rep["new_datasets"]
    # Job 2 saw Job 1's carried DB2 + IMS state and recorded updated snapshots
    j2_db2 = json.loads(
        (root / "app" / "expected" / "JOB2" / "DB2.ACCOUNTS.json").read_text(
            encoding="utf-8"
        )
    )
    assert j2_db2 == [{"ACCT_ID": "0001", "BAL": 275}]
    j2_ims = (root / "app" / "expected" / "JOB2" / "IMS.CUSTDB.seg").read_bytes()
    assert b"0001BOB CARRIES" in j2_ims

    # Compare run passes cleanly
    cmp_ok = run_application(app, record=False, engine=engine)
    assert cmp_ok["verdict"] == "passed", cmp_ok
    assert differing_datasets(cmp_ok) == ([], {})
    assert restored_datasets(cmp_ok) == {}


# -- 4. CLI flags, db2_table_access, step_suite, and agent.py -----------------


def test_cli_flags_and_agent_pass_db2_ims_options(tmp_path: Path) -> None:
    parser = build_parser()
    job_args = parser.parse_args(
        [
            "job",
            "J.jcl",
            "--data",
            "data",
            "--ddl",
            "a.sql",
            "--db-seed",
            "seed.json",
            "--dbd",
            "dbd",
            "--psb",
            "psb",
            "--ims-data",
            "ims",
        ]
    )
    assert job_args.ddl == ["a.sql"]
    assert job_args.db_seed == ["seed.json"]
    assert job_args.dbd == ["dbd"]
    assert job_args.psb == ["psb"]
    assert job_args.ims_data == ["ims"]

    init_args = parser.parse_args(
        [
            "app",
            "init",
            ".",
            "--ddl",
            "schema.sql",
            "--db-seed",
            "seed.json",
            "--dbd",
            "dbd",
            "--psb",
            "psb",
            "--ims-data",
            "ims",
        ]
    )
    assert init_args.ddl == ["schema.sql"]
    assert init_args.db_seed == ["seed.json"]
    assert init_args.dbd == ["dbd"]
    assert init_args.psb == ["psb"]
    assert init_args.ims_data == ["ims"]

    # db2_table_access classifies reads vs writes accurately
    prog = tmp_path / "DB2RDR.cbl"
    prog.write_text(_DB2_READER_CBL, encoding="utf-8")
    reads, writes = db2_table_access(prog, [], _expanded)
    assert reads == ["ACCOUNTS"]
    assert writes == ["ACCOUNTS"]

    # step_suite drops SQL and IMS mocks cleanly when real_sql/real_ims are True
    cut = "\n".join(
        [
            'TESTSUITE "P"',
            'TESTCASE "t"',
            '    MOCK SQL "SELECT"',
            "        MOVE 0 TO SQLCODE",
            "    END-MOCK",
            '    MOCK CALL "CBLTDLI"',
            "        CONTINUE",
            "    END-MOCK",
            '    MOCK CALL "OTHER"',
            "        CONTINUE",
            "    END-MOCK",
            "    PERFORM MAIN",
        ]
    )
    out = step_suite(cut, [], "S1", real_sql=True, real_ims=True)
    assert "USE REAL SQL" in out
    assert 'MOCK SQL "SELECT"' not in out
    assert 'MOCK CALL "CBLTDLI"' not in out
    assert 'MOCK CALL "OTHER"' in out

    # discover_db_definitions respects explicit overrides
    ddl_f = tmp_path / "only.sql"
    ddl_f.write_text(_DDL, encoding="utf-8")
    d_ddl, d_dbd, d_psb = discover_db_definitions(tmp_path, ddl=[ddl_f], dbd=[], psb=[])
    assert d_ddl == [ddl_f]
    assert d_dbd == []
    assert d_psb == []

    # MockyTools exposes new optional DB2/IMS args
    tools = MockyTools(tmp_path)
    assert hasattr(tools, "run_job")
    assert hasattr(tools, "app_init")
