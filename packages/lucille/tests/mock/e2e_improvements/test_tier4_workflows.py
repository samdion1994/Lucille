"""Tier 4 real-world, multi-feature end-to-end application workflow tests.

Exercises 9 realistic application scenarios combining runtime, emulators,
splicer/analysis/DSL, report/web/CLI, jobstream/utilities/carve, agent/MCP,
remote runner, and repository quality gates without requiring local ``cobc``
or Docker.
"""

from __future__ import annotations

import copy
import dataclasses
import datetime
import difflib
import http.client
import inspect
import io
import re
import struct
import subprocess
import sys
import tempfile
import tomllib
import zipfile
from decimal import Decimal
from http.server import BaseHTTPRequestHandler
from pathlib import Path

import pytest

from lucille.mock.agent import MockyToolError, MockyTools
from lucille.mock.cli.main import main as mock_main
from lucille.mock.engine.build import BuildOptions, build_instrumented
from lucille.mock.engine.checks import run_static_checks
from lucille.mock.jobstream.carve import carve_suite
from lucille.mock.jobstream.runner import JobOptions, run_job_stream
from lucille.mock.report import coverage as cov_mod
from lucille.mock.report.branch_coverage import program_points
from lucille.mock.report.html_report import render_html
from lucille.mock.report.l4_oracle import compare_mainframe_artifacts
from lucille.mock.report.test_report import ReportOptions, build_report
from lucille.mock.runner.client import RunnerClient, RunnerClientError
from lucille.mock.runner.jobs import MAX_LOG_CHARS, _run_step_timed, extract_pack
from lucille.mock.runtime import broker, docker_toolchain
from lucille.mock.runtime.broker import (
    BrokerRequest,
    BrokerResponse,
    RecordingBrokerHandler,
    ReplayBrokerHandler,
    RouterBrokerHandler,
    format_request,
    load_recording,
    parse_response_chunks,
    run_brokered_process,
)
from lucille.mock.runtime.cics_session import (
    HOP_LIMIT_ABEND,
    RESP_NORMAL,
    CicsChainRunner,
    CicsSession,
    CicsUserTurn,
)
from lucille.mock.runtime.db2_sqlite import SQLCODE_OK, Db2SqliteEngine
from lucille.mock.runtime.dli_store import OK as DLI_OK
from lucille.mock.runtime.ims_session import ImsRun, ImsSession, ImsTransaction
from lucille.mock.runtime.vsam_store import VsamFileSpec, VsamKeySpec, VsamStore
from lucille.mock.web import server as web_server
from tests.mock.e2e_improvements.conftest import (
    EXAMPLES_DIR,
    PACKAGE_ROOT,
    REAL_WORLD_DIR,
    ImsWireDriver,
    call_mcp_stdio,
    local_http_server,
    write_cobol_and_cut,
)


def test_tier4_wf01_batch_jobstream_gdg_iebgener_dfsort_joinkeys(
    tmp_path: Path,
) -> None:
    """[WF01: F29+F30+F47] End-to-end batch jobstream with GDG (0)/(-1)/(+1)/(+2), IEBGENER SYSIN, DFSORT PD/FI/SFF/INREC/SUM/OUTFIL, and JOINKEYS."""
    data = tmp_path / "data"
    data.mkdir()

    # Pre-existing historical GDG generations (10-byte FB records).
    (data / "LEDGER.GDG(0)").write_bytes(b"GEN0_CUR  ")
    (data / "LEDGER.GDG(-1)").write_bytes(b"GEN_M1_OLD")

    # Raw staging file: 2B prefix + 3B acct + 3B PD amount + 2B FI priority + 4B SFF delta = 14 bytes.
    raw_records = b"".join(
        [
            b"##" + b"002" + b"\x00\x50\x0c" + struct.pack(">h", 2) + b"+010",
            b"##" + b"001" + b"\x00\x20\x0d" + struct.pack(">h", -1) + b"-005",
            b"##" + b"001" + b"\x00\x20\x0d" + struct.pack(">h", -1) + b"-005",  # dup
            b"##" + b"003" + b"\x00\x10\x0c" + struct.pack(">h", 1) + b"+025",
        ]
    )
    (data / "DAILY.RAW").write_bytes(raw_records)

    # Master customer lookup file for JOINKEYS: 3B acct + 5B name = 8 bytes.
    (data / "CUST.MAST").write_bytes(b"001ALICE002BOB  003CAROL")

    jcl = tmp_path / "EOD_BATCH.jcl"
    jcl.write_text(
        "//EODBATCH JOB CLASS=A\n"
        "//S1REFORM EXEC PGM=IEBGENER\n"
        "//SYSUT1   DD DSN=DAILY.RAW,DISP=SHR,DCB=(LRECL=14,RECFM=FB)\n"
        "//SYSUT2   DD DSN=LEDGER.GDG(+1),DISP=(NEW,CATLG),DCB=(LRECL=12,RECFM=FB)\n"
        "//SYSIN    DD *\n"
        "  GENERATE MAXFLDS=1\n"
        "  RECORD FIELD=(12,3,,1)\n"
        "/*\n"
        "//S2SORT   EXEC PGM=SORT\n"
        "//SORTIN   DD DSN=LEDGER.GDG(+1),DISP=SHR,DCB=(LRECL=12,RECFM=FB)\n"
        "//SORTOUT  DD DSN=LEDGER.GDG(+2),DISP=(NEW,CATLG),DCB=(LRECL=12,RECFM=FB)\n"
        "//OUTNEG   DD DSN=RPT.NEG,DISP=(NEW,CATLG),DCB=(LRECL=12,RECFM=FB)\n"
        "//OUTPOS   DD DSN=RPT.POS,DISP=(NEW,CATLG),DCB=(LRECL=12,RECFM=FB)\n"
        "//SYSIN    DD *\n"
        "  INREC FIELDS=(1,12)\n"
        "  SORT FIELDS=(4,3,PD,A,7,2,FI,A,9,4,SFF,A)\n"
        "  SUM FIELDS=NONE\n"
        "  OUTFIL FNAMES=OUTNEG,INCLUDE=(7,2,FI,LT,+0)\n"
        "  OUTFIL FNAMES=OUTPOS,SAVE\n"
        "/*\n"
        "//S3JOIN   EXEC PGM=SORT\n"
        "//SORTJNF1 DD DSN=LEDGER.GDG(+2),DISP=SHR,DCB=(LRECL=12,RECFM=FB)\n"
        "//SORTJNF2 DD DSN=CUST.MAST,DISP=SHR,DCB=(LRECL=8,RECFM=FB)\n"
        "//SORTOUT  DD DSN=ENRICHED.OUT,DISP=(NEW,CATLG),DCB=(LRECL=17,RECFM=FB)\n"
        "//SYSIN    DD *\n"
        "  JOINKEYS FILE=F1,FIELDS=(1,3,A)\n"
        "  JOINKEYS FILE=F2,FIELDS=(1,3,A)\n"
        "  REFORMAT FIELDS=(F1:1,12,F2:4,5)\n"
        "  SORT FIELDS=COPY\n"
        "/*\n"
        "//S4HIST0  EXEC PGM=IEBGENER\n"
        "//SYSUT1   DD DSN=LEDGER.GDG(0),DISP=SHR,DCB=(LRECL=10,RECFM=FB)\n"
        "//SYSUT2   DD DSN=VERIFY.G0,DISP=(NEW,CATLG),DCB=(LRECL=10,RECFM=FB)\n"
        "//SYSIN    DD DUMMY\n"
        "//S5HISTM1 EXEC PGM=IEBGENER\n"
        "//SYSUT1   DD DSN=LEDGER.GDG(-1),DISP=SHR,DCB=(LRECL=10,RECFM=FB)\n"
        "//SYSUT2   DD DSN=VERIFY.GM1,DISP=(NEW,CATLG),DCB=(LRECL=10,RECFM=FB)\n"
        "//SYSIN    DD DUMMY\n",
        encoding="utf-8",
    )

    out_dir = tmp_path / "expected"
    work = tmp_path / "work"
    res = run_job_stream(
        JobOptions(
            jcl=jcl,
            sources=[tmp_path],
            data=data,
            expected=out_dir,
            record=True,
            work_dir=work,
        )
    )
    assert res["verdict"] in ("passed", "recorded"), res
    # Historical generations untouched.
    assert (out_dir / "VERIFY.G0").read_bytes() == b"GEN0_CUR  "
    assert (out_dir / "VERIFY.GM1").read_bytes() == b"GEN_M1_OLD"
    # Deduplicated sorted (+2) has 3 records (001, 003, 002 in PD order: -200 < +100 < +500).
    sorted_g2 = (
        (out_dir / "LEDGER.GDG(+2)").read_bytes()
        if (out_dir / "LEDGER.GDG(+2)").exists()
        else None
    )
    neg_bytes = (out_dir / "RPT.NEG").read_bytes()
    pos_bytes = (out_dir / "RPT.POS").read_bytes()
    assert len(neg_bytes) == 12 and neg_bytes[:3] == b"001"
    assert (
        len(pos_bytes) == 24 and pos_bytes[:3] == b"003" and pos_bytes[12:15] == b"002"
    )
    enriched = (out_dir / "ENRICHED.OUT").read_bytes()
    assert len(enriched) == 51
    assert b"ALICE" in enriched and b"BOB  " in enriched and b"CAROL" in enriched
    if sorted_g2 is not None:
        assert len(sorted_g2) == 36


def test_tier4_wf02_cics_db2_vsam_online_banking_transaction() -> None:
    """[WF02: F08+F24+F36+F41+F44+F47] Full CICS+DB2+VSAM banking transaction covering commit, ABEND rollback, and AICA rollback."""
    with Db2SqliteEngine() as db2, VsamStore() as vsam:
        db2.load_ddl(
            """
            CREATE TABLE BANK_ACCT (
                ACCT_ID CHAR(6),
                BAL DECIMAL(9, 0),
                RATE DECIMAL(5, 0),
                TIER CHAR(2),
                STATUS CHAR(4)
            );
            """
        )
        # Verify <=2 consolidated table triggers (F41).
        trig_count = db2._conn.execute(
            "SELECT COUNT(*) FROM sqlite_master WHERE type='trigger' AND tbl_name='BANK_ACCT'"
        ).fetchone()[0]
        assert trig_count <= 2

        db2.seed_rows(
            "BANK_ACCT",
            [
                {
                    "ACCT_ID": "A00001",
                    "BAL": 500,
                    "RATE": 2,
                    "TIER": "A1",
                    "STATUS": "OPEN",
                },
                {
                    "ACCT_ID": "900001",
                    "BAL": 300,
                    "RATE": 2,
                    "TIER": "91",
                    "STATUS": "OPEN",
                },
            ],
        )

        # Verify DECIMAL(p,0) division + WITH CTE + EBCDIC compare (F24).
        r_calc = db2.execute_sql(
            "WITH ACTIVE AS (SELECT ACCT_ID, BAL, RATE FROM BANK_ACCT WHERE '9' > SUBSTR(TIER, 1, 1)) "
            "SELECT BAL / RATE INTO :HALF FROM ACTIVE WHERE ACCT_ID = 'A00001'"
        )
        assert r_calc.sqlcode == SQLCODE_OK
        assert Decimal(str(r_calc.outputs["HALF"])) == Decimal("250")

        # VSAM indexed store with duplicate AIX and recoverable CICS CSD.
        vsam.define_file(
            VsamFileSpec(
                "CUSTIDX",
                24,
                VsamKeySpec("PK", 0, 6),
                alternate_keys=(VsamKeySpec("BRANCH", 6, 4, duplicates=True),),
            )
        )
        vsam.stage_records(
            "CUSTIDX",
            [
                b"A00001BR01ALICE         ",
                b"AB0001BR01TEMP1         ",
                b"AB0002BR01TEMP2         ",
                b"900001BR02BOB           ",
            ],
        )

        sess = CicsSession(
            vsam_store=vsam,
            on_syncpoint=lambda: db2.execute_sql("COMMIT"),
            on_rollback=lambda: db2.execute_sql("ROLLBACK"),
        )
        sess.load_csd(
            "DEFINE FILE(CUSTIDX) GROUP(BANK) RECOVERY(BACKOUTONLY)\n"
            "DEFINE TSMODEL(AUDIT) GROUP(BANK) PREFIX(AUD) LOCATION(AUXILIARY) RECOVERY(YES)\n"
        )
        sess.transid_to_program["DEP"] = "DEPPGM"
        sess.transid_to_program["FAIL"] = "FAILPGM"
        sess.transid_to_program["LOOP"] = "LOOPPGM"

        # Baseline audit TSQ committed.
        assert (
            sess.execute_command("WRITEQ TS", {"QUEUE": "AUD1", "FROM": "ENTRY-1"})[0]
            == RESP_NORMAL
        )
        assert (
            sess.execute_command("WRITEQ TS", {"QUEUE": "AUD1", "FROM": "ENTRY-2"})[0]
            == RESP_NORMAL
        )
        assert sess.execute_command("SYNCPOINT", {})[0] == RESP_NORMAL

        # (a) Normal deposit + generic delete commits DB2 & VSAM cleanly.
        def deposit_ok(program: str, s: CicsSession, _b: object) -> None:
            db2.execute_sql("UPDATE BANK_ACCT SET BAL = 750 WHERE ACCT_ID = 'A00001'")
            rc_del, out_del = s.execute_command(
                "DELETE",
                {"FILE": "CUSTIDX", "RIDFLD": "AB", "GENERIC": "1", "KEYLENGTH": "2"},
            )
            assert rc_del == RESP_NORMAL and int(out_del.get("NUMREC", "0")) == 2
            s.execute_command("RETURN", {})

        res_ok = CicsChainRunner(sess, deposit_ok).run(
            "DEP", [CicsUserTurn("DFHENTER")]
        )
        assert res_ok.abend_code is None
        leaked = [
            k
            for k in vsam._cursors
            if any(
                isinstance(part, str) and "\x00generic-delete" in part.lower()
                for part in (k if isinstance(k, tuple) else (k,))
            )
        ]
        assert leaked == []
        db2.execute_sql("ROLLBACK")
        assert int(db2.dump_table("BANK_ACCT")[0]["BAL"]) == 750
        assert len(vsam.unload_records("CUSTIDX")) == 2

        # (b) EXEC CICS ABEND rolls back DB2, VSAM write, and TSQ read position.
        def tx_abend(program: str, s: CicsSession, _b: object) -> None:
            db2.execute_sql("UPDATE BANK_ACCT SET BAL = 9999 WHERE ACCT_ID = 'A00001'")
            s.execute_command(
                "WRITE",
                {
                    "FILE": "CUSTIDX",
                    "RIDFLD": "Z00001",
                    "FROM": "Z00001BR09GHOST".ljust(24),
                },
            )
            rc_q, out_q = s.execute_command("READQ TS", {"QUEUE": "AUD1", "NEXT": "1"})
            assert rc_q == RESP_NORMAL and out_q["INTO"] == "ENTRY-1"
            s.execute_command("ABEND", {"ABCODE": "BK01"})

        res_ab = CicsChainRunner(sess, tx_abend).run("FAIL", [CicsUserTurn("DFHENTER")])
        assert res_ab.abend_code == "BK01"
        assert int(db2.dump_table("BANK_ACCT")[0]["BAL"]) == 750
        assert len(vsam.unload_records("CUSTIDX")) == 2
        rc_q2, out_q2 = sess.execute_command("READQ TS", {"QUEUE": "AUD1", "NEXT": "1"})
        assert rc_q2 == RESP_NORMAL and out_q2["INTO"] == "ENTRY-1"
        sess.execute_command("SYNCPOINT", {"ROLLBACK": "1"})

        # (c) AICA hop-limit abend rolls back uncommitted DB2 mutation.
        def tx_loop(program: str, s: CicsSession, _b: object) -> None:
            db2.execute_sql("UPDATE BANK_ACCT SET BAL = 8888 WHERE ACCT_ID = 'A00001'")
            s.execute_command("XCTL", {"PROGRAM": "LOOPPGM"})

        res_lp = CicsChainRunner(sess, tx_loop, max_hops_per_turn=2).run(
            "LOOP", [CicsUserTurn("DFHENTER")]
        )
        assert res_lp.abend_code == HOP_LIMIT_ABEND
        assert int(db2.dump_table("BANK_ACCT")[0]["BAL"]) == 750


def test_tier4_wf03_ims_dli_transaction_lifecycle(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """[WF03: F09+F19+F27+F41] Full IMS/DL/I lifecycle with fixed_now clock, lazy CoW, *F rewind, problem surfacing, and DISPLAY abend backout."""
    monkeypatch.setenv("LUCILLE_MOCK_CURRENT_DATE", "2028/03/10 09:15:00.00")

    ims_example = EXAMPLES_DIR / "ims-screens"
    sess = ImsSession()
    assert sess.clock() == datetime.datetime(2028, 3, 10, 9, 15, 0)

    sess.load_mfs(ims_example / "mfs" / "ACCTMFS.mfs")
    sess.load_psb(ims_example / "psb" / "ACCTINQ.psb")
    sess.load_psb(ims_example / "psb" / "ACCTDEP.psb")
    sess.load_dbd(ims_example / "dbd" / "ACCTDB.dbd")
    sess.load_stage1(ims_example / "ims" / "ACCTGEN.gen")
    lines = (ims_example / "data" / "acctdb.txt").read_bytes().split(b"\n")
    assert sess.databases["ACCTDB"].load_segments(lines) == []
    db = sess.databases["ACCTDB"]

    # Read-only syncpoints do not eagerly deepcopy.
    dc_count = 0
    real_dc = copy.deepcopy

    def spy_dc(x: object, memo: object = None) -> object:
        nonlocal dc_count
        dc_count += 1
        return real_dc(x, memo)  # type: ignore[arg-type]

    monkeypatch.setattr(copy, "deepcopy", spy_dc)
    for _ in range(5):
        ImsRun(ImsTransaction("ACCTINQ", "ACCTINQ"), sess).sync_point()
    assert dc_count == 0
    monkeypatch.undo()

    # Non-"not emulated" DliCall.problem surfaced to journal (ACCTINQ has PROCOPT=G).
    run_ro = ImsRun(ImsTransaction("ACCTINQ", "ACCTINQ"), sess)
    drv_ro = ImsWireDriver(
        run_ro, program="ACCTINQ", using=("IO-PCB", "ALT-PCB", "ACCT-PCB")
    )
    drv_ro.call(
        ("FUNC", b"ISRT"),
        ("ACCT-PCB", b" " * 46),
        ("IOAREA", b"100099BAD".ljust(60)),
        ("SSA", b"ACCOUNT "),
    )
    assert len(drv_ro.journal.problems) > 0

    # Mutate ACCTDB via ImsWireDriver (ACCTDEP, PROCOPT=A): GU -> GNP -> GNP -> GHNP *F -> REPL,
    # then trigger DISPLAY numeric ABEND ("0250" -> "U0250") and backout to restore baseline.
    baseline = db.dump()
    run_dep = ImsRun(ImsTransaction("ACCTDEP", "ACCTDEP"), sess)
    drv_dep = ImsWireDriver(run_dep, program="ACCTDEP", using=("IO-PCB", "ACCT-PCB"))
    _, r_gu = drv_dep.call(
        ("FUNC", b"GU  "),
        ("ACCT-PCB", b" " * 46),
        ("IOAREA", b" " * 60),
        ("SSA", b"ACCOUNT (ACCTNO  EQ100001)"),
    )
    assert drv_dep.pcb_status(r_gu, "ACCT-PCB") == DLI_OK
    _, r_t1 = drv_dep.call(
        ("FUNC", b"GNP "),
        ("ACCT-PCB", b" " * 46),
        ("IOAREA", b" " * 40),
        ("SSA", b"TRANS   "),
    )
    assert drv_dep.pcb_status(r_t1, "ACCT-PCB") == DLI_OK
    assert r_t1["IOAREA"].startswith(b"0001")
    _, r_t2 = drv_dep.call(
        ("FUNC", b"GNP "),
        ("ACCT-PCB", b" " * 46),
        ("IOAREA", b" " * 40),
        ("SSA", b"TRANS   "),
    )
    assert drv_dep.pcb_status(r_t2, "ACCT-PCB") == DLI_OK
    assert r_t2["IOAREA"].startswith(b"0002")
    _, r_rewound = drv_dep.call(
        ("FUNC", b"GHNP"),
        ("ACCT-PCB", b" " * 46),
        ("IOAREA", b" " * 40),
        ("SSA", b"TRANS   *F "),
    )
    assert drv_dep.pcb_status(r_rewound, "ACCT-PCB") == DLI_OK
    assert r_rewound["IOAREA"].startswith(b"0001")
    _, r_repl = drv_dep.call(
        ("FUNC", b"REPL"),
        ("ACCT-PCB", b" " * 46),
        ("IOAREA", b"00012026-01-02000999999MUTATED".ljust(40)),
    )
    assert drv_dep.pcb_status(r_repl, "ACCT-PCB") == DLI_OK
    assert db.dump() != baseline

    drv_dep.call(("CODE", b"0250"), interface="ILBOABN0")
    assert run_dep.abend_code == "U0250"
    run_dep.backout()
    assert db.dump() == baseline


def test_tier4_wf04_generate_lint_build_report_dashboard_pipeline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """[WF04: F18+F20+F22+F33+F35+F38+F42+F50] Full generate -> lint -> build(origins) -> report -> HTML -> live dashboard workflow."""
    from lucille.mock.dsl.parser import parse_cut_all_errors

    cpy = {"MYREC.cpy": '       01  WS-FLAG PIC X VALUE "N".\n'}
    cobol = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. PIPE04.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT SEQF ASSIGN TO "SEQ.DAT".
       DATA DIVISION.
       FILE SECTION.
       FD  SEQF.
       01  SEQ-REC PIC X(10).
       WORKING-STORAGE SECTION.
       COPY MYREC.
       01  WS-A PIC 9(2) VALUE 90.
       01  WS-B PIC 9(2) VALUE 20.
       01  WS-I PIC 9(2) VALUE 0.
       PROCEDURE DIVISION.
       0000-MAIN.
           OPEN INPUT SEQF
           READ SEQF
               AT END
                   MOVE "Y" TO WS-FLAG
               NOT AT END
                   MOVE "N" TO WS-FLAG
           END-READ
           COMPUTE WS-A = WS-A + WS-B
               ON SIZE ERROR
                   MOVE "E" TO WS-FLAG
               NOT ON SIZE ERROR
                   CONTINUE
           END-COMPUTE
           PERFORM UNTIL WS-I > 1
               ADD 1 TO WS-I
           END-PERFORM
           CLOSE SEQF
           STOP RUN.
"""
    cut = """\
TESTSUITE "Pipe04"
TESTCASE "happy"
    MOCK OPEN SEQF
        CONTINUE
    END-MOCK
    MOCK READ SEQF
        MOVE "Y" TO WS-FLAG
    END-MOCK
    MOCK CLOSE SEQF
        CONTINUE
    END-MOCK
    PERFORM 0000-MAIN
    EXPECT WS-FLAG TO BE "E"
"""
    cbl_p, cut_p, cpy_dir = write_cobol_and_cut(
        tmp_path / "app", name="PIPE04", cobol=cobol, cut=cut, copybooks=cpy
    )
    assert cpy_dir is not None

    # 1. Multi-error parser returns 0 errors on valid cut and >=2 on broken cut.
    ok_res = parse_cut_all_errors(cut)
    assert (ok_res[1] if isinstance(ok_res, tuple) else ok_res) == []
    bad_res = parse_cut_all_errors('TESTSUITE "B"\nTESTCASE "c"\n    BAD1\n    BAD2\n')
    assert len(bad_res[1] if isinstance(bad_res, tuple) else bad_res) >= 2

    # 2. Static checks cache plans -> build_instrumented produces exact line origins -> coverage maps without difflib.
    checked = run_static_checks(cbl_p, cut_p, [str(cpy_dir)])
    assert (
        not checked.problems
        and checked.lines is not None
        and checked.parse_result is not None
    )
    prog = build_instrumented(checked, BuildOptions(trace=True))
    inst_lines, origins = prog.source_with_line_origins()
    assert len(inst_lines) == len(origins)

    # Branch coverage discovers AT END, ON SIZE ERROR, PERFORM UNTIL.
    points = program_points(checked.parse_result.ast, checked.lines)
    assert len(points.branches) >= 3

    monkeypatch.setattr(
        difflib,
        "SequenceMatcher",
        lambda *a, **kw: (_ for _ in ()).throw(
            AssertionError("SequenceMatcher called")
        ),
    )
    norm_map = cov_mod.build_normalized_line_map(
        inst_lines, checked.lines, line_origins=origins
    )
    assert len(norm_map) > 0
    monkeypatch.undo()

    # 3. build_report leaks zero temp dirs -> render_html has valid <head> -> live DashboardHandler serves it.
    scratch = tmp_path / "tmp-rep"
    scratch.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(scratch))
    report = build_report(
        ReportOptions(
            program=cbl_p,
            cut=cut_p,
            copybook_paths=[str(cpy_dir)],
            execute=False,
            probe_toolchain=False,
            scenarios="none",
        )
    )
    assert list(scratch.glob("lucille-mock-report-*")) == []

    html = render_html(report, standalone=True)
    head_part = html[: html.lower().index("</head>")]
    body_part = html[html.lower().index("<body") :]
    assert "<title>" in head_part.lower() and "<style" in head_part.lower()
    assert "<title>" not in body_part.lower() and "<style" not in body_part.lower()

    rep_root = tmp_path / "dash"
    rep_root.mkdir()
    (rep_root / "PIPE04.report.html").write_text(html, encoding="utf-8")

    with local_http_server(web_server.DashboardHandler, reports_root=rep_root) as (
        _,
        port,
    ):
        c1 = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        c1.request("GET", "/api/reports", headers={"Connection": "close"})
        r1 = c1.getresponse()
        b1 = r1.read()
        c1.close()
        assert r1.status == 200 and b"PIPE04.report.html" in b1

        c2 = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        c2.request(
            "GET", "/reports/PIPE04.report.html", headers={"Connection": "close"}
        )
        r2 = c2.getresponse()
        b2 = r2.read()
        c2.close()
        assert r2.status == 200 and b"PIPE04" in b2

        c3 = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        c3.request(
            "GET", "/reports/PIPE04%00.report.html", headers={"Connection": "close"}
        )
        r3 = c3.getresponse()
        r3.read()
        c3.close()
        assert r3.status in (400, 404)


def test_tier4_wf05_traced_broker_record_replay_and_carve_workflow(
    tmp_path: Path,
) -> None:
    """[WF05: F01+F02+F03+F06+F17+F31] Traced brokered subprocess (>64KiB + chunked + CR) -> record/save/load -> replay -> carve with copybooks."""
    fifo = tmp_path / "wf05.fifo"
    dst = tmp_path / "wf05.trace"

    router = RouterBrokerHandler()
    router.register(
        "SQL",
        lambda req: BrokerResponse(
            seq=req.seq,
            status="OK",
            fields={"CUST": f"CUST-{req.fields.get('TAG', '0')}", "PAD": "Z" * 5000},
        ),
    )
    recorder = RecordingBrokerHandler(router)

    wire_chunked = format_request(
        BrokerRequest(
            seq=2,
            category="SQL",
            key="FETCH",
            fields={"TAG": "PASS2", broker.RES_CHUNK_FIELD: "1024"},
        )
    )
    cbody = wire_chunked.removeprefix(f"{broker.REQ_PREFIX}2|")
    mid = len(cbody) // 2

    child_code = (
        "import os, sys\n"
        "with open(os.environ['TRACE_FIFO'], 'w') as tf:\n"
        "    tf.write('1000-ENTRY|PERFORM|10\\n')\n"
        "sys.stdout.buffer.write(b'OUT_A\\rOUT_B\\n')\n"
        "big = 'X' * (72 * 1024)\n"
        "sys.stdout.write(f'__LUCILLE_REQ__|1|SQL|FETCH|TAG=PASS1|BLOB={big}\\n')\n"
        "sys.stdout.flush()\n"
        "r1 = sys.stdin.readline().strip()\n"
        f"p1 = {cbody[:mid]!r}\n"
        f"p2 = {cbody[mid:]!r}\n"
        "sys.stdout.write('__LUCILLE_REQ_PART__|2|' + p1 + '\\n')\n"
        "sys.stdout.write('__LUCILLE_REQ_END__|2|' + p2 + '\\n')\n"
        "sys.stdout.flush()\n"
        "frames = []\n"
        "while True:\n"
        "    ln = sys.stdin.readline().rstrip('\\n')\n"
        "    frames.append(ln)\n"
        "    if ln.startswith('__LUCILLE_RES_LAST__|') or ln.startswith('__LUCILLE_RES__|'):\n"
        "        break\n"
        "print('R1_LEN=' + str(len(r1)), flush=True)\n"
        "for f in frames:\n"
        "    print('F:' + f, flush=True)\n"
    )
    res, _ = run_brokered_process(
        [
            "/bin/sh",
            "-c",
            docker_toolchain._TRACED_RUN,
            "sh",
            str(fifo),
            str(dst),
            "4096",
            sys.executable,
            "-c",
            child_code,
        ],
        cwd=tmp_path,
        env={"TRACE_FIFO": str(fifo)},
        handler=recorder,
        timeout_seconds=15,
    )
    assert res.exit_code == 0
    assert "OUT_A\rOUT_B\n" in res.stdout
    assert dst.is_file()
    frames = [
        ln.removeprefix("F:") for ln in res.stdout.splitlines() if ln.startswith("F:")
    ]
    parsed_chunked = parse_response_chunks(frames)
    assert parsed_chunked is not None and parsed_chunked.fields["CUST"] == "CUST-PASS2"

    # Persist recording with pass_id tags, reload, replay, and carve with copybook.
    tagged = [
        dataclasses.replace(recorder.events[0], paragraph="FETCH-ROW", pass_id=1),
        dataclasses.replace(recorder.events[1], paragraph="FETCH-ROW", pass_id=2),
    ]
    rec_path = tmp_path / "rec.json"
    recorder.events[:] = tagged
    recorder.write_json(rec_path)
    reloaded = load_recording(rec_path)
    assert [(e.seq, e.pass_id) for e in reloaded] == [(1, 1), (2, 2)]

    replay = ReplayBrokerHandler(reloaded)
    assert (
        replay.handle(BrokerRequest(1, "SQL", "FETCH")).fields["CUST"] == "CUST-PASS1"
    )
    assert (
        replay.handle(BrokerRequest(2, "SQL", "FETCH")).fields["CUST"] == "CUST-PASS2"
    )

    cpy = tmp_path / "copybooks"
    cpy.mkdir()
    (cpy / "ENDP.cpy").write_text(
        "       BRANCH-2.\n"
        "           CONTINUE.\n"
        "       9000-END.\n"
        "           CONTINUE.\n",
        encoding="utf-8",
    )
    cbl = tmp_path / "WF05.cbl"
    cbl.write_text(
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. WF05.\n"
        "       PROCEDURE DIVISION.\n"
        "       0000-MAIN.\n"
        "           PERFORM 1000-ENTRY\n"
        "           STOP RUN.\n"
        "       1000-ENTRY.\n"
        "           CONTINUE.\n"
        "       FETCH-ROW.\n"
        "           CONTINUE.\n"
        "       BRANCH-1.\n"
        "           CONTINUE.\n"
        "       COPY ENDP.\n",
        encoding="utf-8",
    )
    trace = {
        "path": [
            {"paragraph": "1000-ENTRY"},
            {"paragraph": "FETCH-ROW"},
            {"paragraph": "BRANCH-1"},
            {"paragraph": "9000-END"},
            {"paragraph": "FETCH-ROW"},
            {"paragraph": "BRANCH-2"},
            {"paragraph": "9000-END"},
        ]
    }
    carved = carve_suite(cbl, trace, recording=reloaded, copybook_paths=[str(cpy)])
    assert len(carved.routes) == 2
    assert [e.outputs["CUST"] for e in carved.routes[0].events] == ["CUST-PASS1"]
    assert [e.outputs["CUST"] for e in carved.routes[1].events] == ["CUST-PASS2"]


def test_tier4_wf06_mainframe_export_and_l4_oracle_ebcdic_workflow(
    tmp_path: Path,
) -> None:
    """[WF06: F12+F13+F32] Export refuses USE REAL SQL, succeeds on clean mock suite, and L4 oracle verifies 133-byte ASA CP037 spool."""
    real_sql_cbl = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. MF06A.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       EXEC SQL INCLUDE SQLCA END-EXEC.
       01 WS-X PIC 9(4) VALUE 0.
       PROCEDURE DIVISION.
       0000-MAIN.
           EXEC SQL SELECT 1 INTO :WS-X FROM SYSIBM.SYSDUMMY1 END-EXEC
           STOP RUN.
"""
    real_sql_cut = """\
TESTSUITE "RealSql"
TESTCASE "t1"
    USE REAL SQL
    PERFORM 0000-MAIN
    EXPECT WS-X TO BE 1
"""
    cbl_bad, cut_bad, _ = write_cobol_and_cut(
        tmp_path / "bad", name="MF06A", cobol=real_sql_cbl, cut=real_sql_cut
    )
    out_bad = tmp_path / "bad" / "out.cbl"
    assert (
        mock_main(["export", str(cbl_bad), "--cut", str(cut_bad), "-o", str(out_bad)])
        == 1
    )
    assert not out_bad.exists()

    # Clean mock suite exports cleanly.
    clean_cbl = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. MF06B.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-X PIC X(8) VALUE SPACES.
       PROCEDURE DIVISION.
       0000-MAIN.
           MOVE "READY" TO WS-X
           STOP RUN.
"""
    clean_cut = """\
TESTSUITE "CleanExp"
TESTCASE "case_ok"
    PERFORM 0000-MAIN
    EXPECT WS-X TO BE "READY"
TESTCASE "case_diff"
    PERFORM 0000-MAIN
    EXPECT WS-X TO BE "READY"
"""
    cbl_ok, cut_ok, _ = write_cobol_and_cut(
        tmp_path / "good", name="MF06B", cobol=clean_cbl, cut=clean_cut
    )
    out_ok = tmp_path / "good" / "exported.cbl"
    assert (
        mock_main(["export", str(cbl_ok), "--cut", str(cut_ok), "-o", str(out_ok)]) == 0
    )
    assert out_ok.is_file()

    # Simulate z/OS ASA-prefixed CP037 spool with one confirmed pass and one injected divergence (with mid-line VALUE-END).
    asa_lines = [
        "1__LUCILLE__ TESTSUITE: CleanExp",
        " __LUCILLE__ CASE 001 START: case_ok",
        " __LUCILLE__ CASE 001 END",
        "0__LUCILLE__ CASE 002 START: case_diff",
        ' __LUCILLE__ CASE 002 FAIL: EXPECT WS-X TO BE "READY", GOT: line1',
        " diff-tail__LUCILLE__ VALUE-END",
        " __LUCILLE__ CASE 002 END",
        " __LUCILLE__ SUMMARY: RUN=2 FAILURES=1",
    ]
    mf_dir = tmp_path / "zos_out"
    mf_dir.mkdir()
    (mf_dir / "SYSOUT.asa").write_bytes(("\n".join(asa_lines) + "\n").encode("cp037"))
    comp = compare_mainframe_artifacts(
        mf_dir,
        [
            {"id": 1, "name": "case_ok", "status": "passed"},
            {"id": 2, "name": "case_diff", "status": "passed"},
        ],
    )
    assert len(comp.spool_files) == 1
    assert "case_ok" in comp.confirmed_cases or 1 in comp.confirmed_cases
    assert len(comp.divergences) == 1


def test_tier4_wf07_agent_and_mcp_stdio_end_to_end_workflow(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """[WF07: F23+F34] MockyTools hardening + real MCP stdio JSON-RPC listing >=18 tools, schemas, annotations, and real tool call."""
    # Set up a real tiny COBOL workspace in tmp_path.
    write_cobol_and_cut(
        tmp_path,
        name="WF07",
        cobol=(
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. WF07.\n"
            "       DATA DIVISION.\n"
            "       WORKING-STORAGE SECTION.\n"
            "       01 WS-X PIC X(4) VALUE SPACES.\n"
            "       PROCEDURE DIVISION.\n"
            "       0000-MAIN.\n"
            '           MOVE "OK" TO WS-X\n'
            "           STOP RUN.\n"
        ),
        cut=(
            'TESTSUITE "WF07"\n'
            'TESTCASE "happy"\n'
            "    PERFORM 0000-MAIN\n"
            '    EXPECT WS-X TO BE "OK"\n'
        ),
    )

    # 1. MockyTools rejects dash injection and scrubs injected secrets.
    tools = MockyTools(tmp_path)
    with pytest.raises(MockyToolError) as exc_info:
        tools.run_tests("WF07.cbl", cases=["--keep-sandbox"])
    assert "not found under the root" not in str(exc_info.value)

    monkeypatch.setenv("OPENAI_API_KEY", "sk-wf07-secret")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "aws-wf07-secret")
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
    assert "OPENAI_API_KEY" not in seen_env
    assert "AWS_SECRET_ACCESS_KEY" not in seen_env
    monkeypatch.undo()

    # 2. Real MCP stdio JSON-RPC session: initialize -> tools/list -> invoke a real read-only tool!
    list_resps = call_mcp_stdio(
        tmp_path,
        [
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-06-18",
                    "capabilities": {},
                    "clientInfo": {"name": "wf07", "version": "1"},
                },
            },
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        ],
    )
    by_id = {r["id"]: r for r in list_resps if "id" in r}
    mcp_tools = by_id[2]["result"]["tools"]
    by_name = {t["name"]: t for t in mcp_tools}
    assert len(mcp_tools) >= 18

    # Find the suites listing tool (read-only) and invoke it end-to-end over MCP stdio!
    suite_tool_name = next(nm for nm in by_name if "suite" in nm.lower())
    assert (by_name[suite_tool_name].get("annotations") or {}).get(
        "readOnlyHint"
    ) is True

    call_resps = call_mcp_stdio(
        tmp_path,
        [
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-06-18",
                    "capabilities": {},
                    "clientInfo": {"name": "wf07-call", "version": "1"},
                },
            },
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": suite_tool_name, "arguments": {}},
            },
        ],
    )
    call_by_id = {r["id"]: r for r in call_resps if "id" in r}
    assert "result" in call_by_id[3]
    assert not call_by_id[3]["result"].get("isError", False)
    content_text = str(call_by_id[3]["result"].get("content", ""))
    assert "WF07" in content_text


def test_tier4_wf08_real_world_banking_corpus_architecture_and_quality_gates() -> None:
    """[WF08: F43+F44+F49+F53] All 17 real-world banking suites lint clean + zero cycles + engine purity + complexity < 78 + floor > 83 + OKF."""
    from lucille.mock.engine import generate_suite, run_suite

    # 1. All 17 real-world banking suites lint clean.
    dirs = sorted(p for p in REAL_WORLD_DIR.iterdir() if p.is_dir())
    assert len(dirs) == 17
    for d in dirs:
        rc = mock_main(
            [
                "lint",
                str(d / f"{d.name}.cbl"),
                "--cut",
                str(d / f"{d.name}.cut"),
                "--copybook-path",
                str(d / "copybooks"),
                "--no-config",
            ]
        )
        assert rc == 0, f"Real-world suite {d.name} failed lint"

    # 2. Engine service purity + zero import cycles.
    for mod in (run_suite, generate_suite):
        assert "lucille.mock.cli" not in Path(inspect.getfile(mod)).read_text(
            encoding="utf-8"
        )
    layering_src = (
        PACKAGE_ROOT / "tests" / "mock" / "unit" / "test_layering.py"
    ).read_text(encoding="utf-8")
    assert (
        re.search(r"KNOWN_CYCLES(?:\s*:[^=]+)?\s*=\s*\[\s*\]", layering_src) is not None
    )

    # 3. Complexity baseline reduced below 78 mock entries & coverage floor > 83.
    baseline_lines = [
        ln.strip()
        for ln in (PACKAGE_ROOT / "complexity-baseline.txt")
        .read_text(encoding="utf-8")
        .splitlines()
        if ln.strip() and not ln.strip().startswith("#")
    ]
    assert len([ln for ln in baseline_lines if "lucille/mock" in ln]) < 78

    pyproject = tomllib.loads(
        (PACKAGE_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    )
    assert pyproject["tool"]["lucille"]["coverage-floors"]["mock"] > 83

    # 4. OKF check passes.
    okf = subprocess.run(
        [sys.executable, "tools/okf_check.py"],
        cwd=PACKAGE_ROOT,
        capture_output=True,
        text=True,
        timeout=180,
    )
    assert okf.returncode == 0, okf.stdout + okf.stderr


def test_tier4_wf09_remote_runner_pack_streaming_extract_and_bounded_log_execution(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """[WF09: F21] Real HTTP server -> RunnerClient.download_pack (valid/oversized/truncated) -> extract_pack -> _run_step_timed bounded log & env scrub."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("oracle.json", '{"suites": []}')
        zf.writestr(
            "suite/run_noisy.py",
            (
                "import os, sys\n"
                "assert 'RUNNER_TOKEN' not in os.environ\n"
                "for i in range(800):\n"
                "    print(f'NOISE-{i:04d}-' + 'X' * 70)\n"
                "print('RUNNER_WORKFLOW_DONE')\n"
            ),
        )
    valid_zip = buf.getvalue()

    class RunnerServerHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_GET(self) -> None:
            if self.path == "/valid.zip":
                self.send_response(200)
                self.send_header("Content-Length", str(len(valid_zip)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(valid_zip)
            elif self.path == "/oversized.zip":
                self.send_response(200)
                self.send_header("Content-Length", "999999")
                self.send_header("Connection", "close")
                self.end_headers()
            elif self.path == "/truncated.zip":
                self.send_response(200)
                self.send_header("Content-Length", "4096")
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(b"PK\x03\x04partial")
            else:
                self.send_response(404)
                self.send_header("Content-Length", "0")
                self.end_headers()

        def log_message(self, format: str, *args: object) -> None:
            return

    monkeypatch.setenv("RUNNER_TOKEN", "top-secret-runner-token")
    with local_http_server(RunnerServerHandler) as (_, port):
        client = RunnerClient(f"http://127.0.0.1:{port}", token="tok", timeout=10.0)
        with pytest.raises(RunnerClientError):
            client.download_pack(
                {"id": "bad1", "pack_url": "/oversized.zip"}, max_bytes=4096
            )
        with pytest.raises(RunnerClientError):
            client.download_pack(
                {"id": "bad2", "pack_url": "/truncated.zip"}, max_bytes=8192
            )

        pack_bytes = client.download_pack(
            {"id": "ok1", "pack_url": "/valid.zip"}, max_bytes=16_384
        )
        assert pack_bytes == valid_zip

    extracted = extract_pack(pack_bytes, tmp_path / "unpacked")
    script = extracted / "suite" / "run_noisy.py"
    assert script.is_file()

    step = _run_step_timed([sys.executable], [str(script)], cwd=extracted, timeout=15.0)
    assert step.exit_code == 0
    assert not step.timed_out
    assert len(step.log) <= MAX_LOG_CHARS
    assert "RUNNER_WORKFLOW_DONE" in step.log
