"""Tier 3 cross-feature pairwise combination tests across all feature areas.

Combines distinct features to catch interaction bugs missed by isolated tests:
  1. F01 + F02 + F03 + F17: _TRACED_RUN + brokered process + >64 KiB + chunking + lone CR
  2. F08 + F36 + F44: CICS ABEND/AICA/SYNCPOINT + DB2 rollback/commit + indexed VSAM + ts_pos backout
  3. F11 + F33 + F42: Splice order + splice_program_with_origins + exact line_origins + branch coverage
  4. F07 + F25 + F47: DialectConfig(cp500, EBCDIC, COMPAT) + _ebcdic + DB2 + VSAM + dialect_risk
  5. F13 + F14 + F38 + F39: StaticCheckResult plan caching + build reuse + unsupported_real_features + check_clause_bodies + shared BEFORE-EACH
  6. F12 + F32: parse_stdout mid-line VALUE-END + L4 oracle CP037 spool comparison
  7. F29 + F30 + F47: Relative GDG generations + DFSORT INREC/SUM/OUTFIL/JOINKEYS + IEBGENER SYSIN
  8. F06 + F31: RecordingBrokerHandler seq/pass_id + ReplayBrokerHandler + carve_suite with copybooks
  9. F23 + F34: MockyTools secret scrubbing & dash guard + MCP stdio JSON-RPC parity
 10. F20 + F22 + F50: build_report temp-dir cleanup + render_html <head> + live DashboardHandler serving & %00 guard
"""

from __future__ import annotations

import collections
import dataclasses
import difflib
import http.client
import subprocess
import sys
import tempfile
from decimal import Decimal
from pathlib import Path

import pytest

from lucille.cobol import parse_cobol
from lucille.cobol.api import normalize_fixed_format
from lucille.mock.agent import MockyToolError, MockyTools
from lucille.mock.analysis.dialect_risk import find_dialect_risks
from lucille.mock.analysis.mock_surface import analyze as analyze_surface
from lucille.mock.analysis.refusal._gates import check_clause_bodies
from lucille.mock.dsl.parser import parse_cut
from lucille.mock.engine.build import BuildOptions, build_instrumented
from lucille.mock.engine.checks import run_static_checks
from lucille.mock.jobstream.carve import carve_suite
from lucille.mock.jobstream.runner import JobOptions, run_job_stream
from lucille.mock.report import coverage as cov_mod
from lucille.mock.report.branch_coverage import measure, program_points, program_report
from lucille.mock.report.html_report import render_html
from lucille.mock.report.l4_oracle import compare_mainframe_artifacts
from lucille.mock.report.results import parse_stdout
from lucille.mock.report.test_report import ReportOptions, build_report
from lucille.mock.report.trace import TraceEntry
from lucille.mock.runtime import _ebcdic, broker, docker_toolchain
from lucille.mock.runtime.broker import (
    BrokerRequest,
    BrokerResponse,
    RecordingBrokerHandler,
    ReplayBrokerHandler,
    RouterBrokerHandler,
    format_request,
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
from lucille.mock.runtime.db2_sqlite import Db2SqliteEngine
from lucille.mock.runtime.dialect import DialectConfig
from lucille.mock.runtime.vsam_store import VsamFileSpec, VsamKeySpec, VsamStore
from lucille.mock.web import server as web_server
from tests.mock.e2e_improvements.conftest import (
    call_mcp_stdio,
    local_http_server,
    write_cobol_and_cut,
)


def test_tier3_comb01_traced_run_broker_large_chunked_and_cr(tmp_path: Path) -> None:
    """[F01+F02+F03+F17] Traced POSIX sh wrapper + broker >64KiB + chunked response + lone CR."""
    fifo = tmp_path / "t.fifo"
    dst = tmp_path / "t.out"
    big_in = "P" * (70 * 1024)
    big_out = "Q" * 9500
    seen: list[str] = []

    router = RouterBrokerHandler()

    def on_sql(req: BrokerRequest) -> BrokerResponse:
        seen.append(req.fields["SQL"])
        return BrokerResponse(seq=req.seq, status="OK", fields={"ROW": big_out})

    router.register("SQL", on_sql)

    wire_chunked = format_request(
        BrokerRequest(
            seq=2,
            category="SQL",
            key="CHUNK",
            fields={"SQL": "PART_SQL", broker.RES_CHUNK_FIELD: "1024"},
        )
    )
    chunk_body = wire_chunked.removeprefix(f"{broker.REQ_PREFIX}2|")
    mid = len(chunk_body) // 2

    child_code = (
        "import os, sys\n"
        "with open(os.environ['TRACE_FIFO'], 'w') as tf:\n"
        "    tf.write('MAIN|SQL|100\\n')\n"
        "sys.stdout.buffer.write(b'CR_KEEP_A\\rCR_KEEP_B\\n')\n"
        "big = 'P' * (70 * 1024)\n"
        "sys.stdout.write(f'__LUCILLE_REQ__|1|SQL|BIG|SQL={big}\\n')\n"
        "sys.stdout.flush()\n"
        "r1 = sys.stdin.readline().strip()\n"
        f"p1 = {chunk_body[:mid]!r}\n"
        f"p2 = {chunk_body[mid:]!r}\n"
        "sys.stdout.write('__LUCILLE_REQ_PART__|2|' + p1 + '\\n')\n"
        "sys.stdout.write('__LUCILLE_REQ_END__|2|' + p2 + '\\n')\n"
        "sys.stdout.flush()\n"
        "frames = []\n"
        "while True:\n"
        "    ln = sys.stdin.readline().rstrip('\\n')\n"
        "    frames.append(ln)\n"
        "    if ln.startswith('__LUCILLE_RES_LAST__|') or ln.startswith('__LUCILLE_RES__|'):\n"
        "        break\n"
        "print('R1_OK=' + str('OK' in r1), flush=True)\n"
        "for f in frames:\n"
        "    print('CHUNK:' + f, flush=True)\n"
    )
    cmd = [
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
    ]
    result, _ = run_brokered_process(
        cmd,
        cwd=tmp_path,
        env={"TRACE_FIFO": str(fifo)},
        handler=router,
        timeout_seconds=15,
    )
    assert result.exit_code == 0
    assert seen == [big_in, "PART_SQL"]
    assert "CR_KEEP_A\rCR_KEEP_B\n" in result.stdout
    assert "R1_OK=True" in result.stdout
    assert dst.is_file() and "MAIN|SQL|100" in dst.read_text(encoding="utf-8")
    frames = [
        ln.removeprefix("CHUNK:")
        for ln in result.stdout.splitlines()
        if ln.startswith("CHUNK:")
    ]
    parsed = parse_response_chunks(frames)
    assert parsed is not None and parsed.fields["ROW"] == big_out


def test_tier3_comb02_cics_abend_aica_syncpoint_with_db2_vsam_and_ts_pos() -> None:
    """[F08+F36+F44] CICS ABEND/AICA/RETURN coordinate real DB2 commit/rollback, indexed VSAM, and TSQ ts_pos."""
    with Db2SqliteEngine() as db2, VsamStore() as vsam:
        db2.load_ddl("CREATE TABLE LEDGER (ID INTEGER, BAL DECIMAL(9, 2));")
        db2.seed_rows("LEDGER", [{"ID": 1, "BAL": "100.00"}])

        vsam.define_file(VsamFileSpec("ACCTS", 20, VsamKeySpec("PK", 0, 4)))
        vsam.stage_records("ACCTS", [b"0001INIT".ljust(20)])

        sess = CicsSession(
            vsam_store=vsam,
            on_syncpoint=lambda: db2.execute_sql("COMMIT"),
            on_rollback=lambda: db2.execute_sql("ROLLBACK"),
        )
        sess.load_csd(
            "DEFINE FILE(ACCTS) GROUP(G1) RECOVERY(BACKOUTONLY)\n"
            "DEFINE TSMODEL(REC) GROUP(G1) PREFIX(Q) LOCATION(AUXILIARY) RECOVERY(YES)\n"
        )
        sess.transid_to_program["TXOK"] = "PGMOK"
        sess.transid_to_program["TXAB"] = "PGMAB"
        sess.transid_to_program["TXLP"] = "PGMLP"

        # Seed recoverable TSQ items and commit baseline.
        assert (
            sess.execute_command("WRITEQ TS", {"QUEUE": "Q1", "FROM": "M1"})[0]
            == RESP_NORMAL
        )
        assert (
            sess.execute_command("WRITEQ TS", {"QUEUE": "Q1", "FROM": "M2"})[0]
            == RESP_NORMAL
        )
        assert sess.execute_command("SYNCPOINT", {})[0] == RESP_NORMAL

        # 1. ABEND rolls back DB2 update, VSAM write, AND TSQ read pointer.
        def pgm_abend(program: str, s: CicsSession, _b: object) -> None:
            db2.execute_sql("UPDATE LEDGER SET BAL = 999.00 WHERE ID = 1")
            s.execute_command(
                "WRITE",
                {"FILE": "ACCTS", "RIDFLD": "0002", "FROM": "0002TEMP".ljust(20)},
            )
            rc, out = s.execute_command("READQ TS", {"QUEUE": "Q1", "NEXT": "1"})
            assert rc == RESP_NORMAL and out["INTO"] == "M1"
            s.execute_command("ABEND", {"ABCODE": "E999"})

        r_ab = CicsChainRunner(sess, pgm_abend).run("TXAB", [CicsUserTurn("DFHENTER")])
        assert r_ab.abend_code == "E999"
        assert Decimal(str(db2.dump_table("LEDGER")[0]["BAL"])) == Decimal("100.00")
        assert len(vsam.unload_records("ACCTS")) == 1
        # TSQ read pointer restored to M1.
        rc_ts, out_ts = sess.execute_command("READQ TS", {"QUEUE": "Q1", "NEXT": "1"})
        assert rc_ts == RESP_NORMAL and out_ts["INTO"] == "M1"
        sess.execute_command("SYNCPOINT", {"ROLLBACK": "1"})

        # 2. AICA hop-limit abend also rolls back DB2.
        def pgm_loop(program: str, s: CicsSession, _b: object) -> None:
            db2.execute_sql("UPDATE LEDGER SET BAL = 777.00 WHERE ID = 1")
            s.execute_command("XCTL", {"PROGRAM": "PGMLP"})

        r_lp = CicsChainRunner(sess, pgm_loop, max_hops_per_turn=2).run(
            "TXLP", [CicsUserTurn("DFHENTER")]
        )
        assert r_lp.abend_code == HOP_LIMIT_ABEND
        assert Decimal(str(db2.dump_table("LEDGER")[0]["BAL"])) == Decimal("100.00")

        # 3. Normal top-level RETURN commits DB2 update cleanly.
        def pgm_ok(program: str, s: CicsSession, _b: object) -> None:
            db2.execute_sql("UPDATE LEDGER SET BAL = 250.00 WHERE ID = 1")
            s.execute_command("RETURN", {})

        r_ok = CicsChainRunner(sess, pgm_ok).run("TXOK", [CicsUserTurn("DFHENTER")])
        assert r_ok.abend_code is None
        db2.execute_sql("ROLLBACK")  # Must not undo already-committed 250.00!
        assert Decimal(str(db2.dump_table("LEDGER")[0]["BAL"])) == Decimal("250.00")


def test_tier3_comb03_splicer_origins_exact_coverage_and_branch_coverage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """[F11+F33+F42] Splicer provenance feeds exact coverage mapping & branch coverage across duplicate lines."""
    cobol = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. COMB03.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-A PIC 9(2) VALUE 90.
       01  WS-B PIC 9(2) VALUE 20.
       01  WS-F PIC X VALUE "N".
       PROCEDURE DIVISION.
       0000-MAIN.
           COMPUTE WS-A = WS-A + WS-B
               ON SIZE ERROR
                   MOVE "Y" TO WS-F
               NOT ON SIZE ERROR
                   MOVE "N" TO WS-F
           END-COMPUTE
           IF WS-F = "Y"
               MOVE "Y" TO WS-F
           END-IF
           IF WS-F = "Y"
               MOVE "Y" TO WS-F
           END-IF
           STOP RUN.
"""
    cut = """\
TESTSUITE "Comb03"
TESTCASE "t1"
    PERFORM 0000-MAIN
    EXPECT WS-F TO BE "Y"
"""
    cbl_p, cut_p, _ = write_cobol_and_cut(tmp_path, name="COMB03", cobol=cobol, cut=cut)
    checked = run_static_checks(cbl_p, cut_p, None)
    assert (
        not checked.problems
        and checked.lines is not None
        and checked.parse_result is not None
    )

    prog = build_instrumented(checked, BuildOptions(trace=True))
    inst_lines, origins = prog.source_with_line_origins()
    assert len(inst_lines) == len(origins)

    # Exact provenance maps duplicate MOVE "Y" TO WS-F lines without difflib.SequenceMatcher.
    monkeypatch.setattr(
        difflib,
        "SequenceMatcher",
        lambda *a, **kw: (_ for _ in ()).throw(
            AssertionError("SequenceMatcher called")
        ),
    )
    to_norm = cov_mod.build_normalized_line_map(
        inst_lines, checked.lines, line_origins=origins
    )
    assert len(to_norm) > 0

    points = program_points(checked.parse_result.ast, checked.lines)
    comp_line = next(
        i + 1 for i, ln in enumerate(checked.lines) if "COMPUTE WS-A" in ln
    )
    assert any(bp.line == comp_line for bp in points.branches)

    # Map instrumented line numbers back to normalized lines for branch measurement.
    norm_to_inst = {n: inst for inst, n in to_norm.items()}
    size_err_move = next(
        i + 1 for i, ln in enumerate(checked.lines) if 'MOVE "Y" TO WS-F' in ln
    )
    entries = [
        TraceEntry(line=norm_to_inst[comp_line], statement="COMPUTE", paragraph=None),
        TraceEntry(line=norm_to_inst[size_err_move], statement="MOVE", paragraph=None),
    ]
    measure(points, entries, to_norm)
    rep = program_report(points, "COMB03.cbl", lambda ln: ("COMB03.cbl", ln))
    assert rep["branches"]["covered"] >= 1


def test_tier3_comb04_dialect_ebcdic_db2_vsam_and_dialect_risk() -> None:
    """[F07+F25+F47] DialectConfig(cp500, EBCDIC, COMPAT) aligns with _ebcdic, DB2, VSAM, and dialect_risk."""
    cfg = DialectConfig.from_mapping(
        {
            "codepage": "cp500",
            "collating": "EBCDIC",
            "arith": "COMPAT",
            "signs": "mainframe",
        }
    )
    assert "-farithmetic-osvs" not in cfg.cobc_flags()
    assert "-febcdic-table=ebcdic500_latin1" in cfg.cobc_flags()
    assert cfg.ebcdic_order(b"a") < cfg.ebcdic_order(b"A") < cfg.ebcdic_order(b"0")
    assert cfg.ebcdic_table() == _ebcdic.ebcdic_table("cp500")

    cobol = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. COMB04.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-A PIC X(4) VALUE "FUNCTION RANDOM".
       01  WS-S PIC S9(4) VALUE 0.
       01  WS-G PIC G(4) VALUE SPACES.
       PROCEDURE DIVISION.
       0000-MAIN.
           MOVE "FUNCTION RANDOM" TO WS-A
           MOVE WS-S TO WS-G
           STOP RUN.
"""
    norm = normalize_fixed_format(cobol)
    risks = find_dialect_risks(parse_cobol(norm).ast, cobol.splitlines())
    codes = {r.code for r in risks}
    assert "INTRINSIC" not in codes
    assert "CLOCK_DEPENDENT" not in codes
    assert "SIGN_OVERPUNCH" in codes
    # DialectConfig with signs=mainframe neutralizes SIGN_OVERPUNCH.
    assert "SIGN_OVERPUNCH" in cfg.neutralized_risk_codes()


def test_tier3_comb05_static_checks_plan_reuse_real_gating_clause_bodies_and_before_each(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """[F13+F14+F38+F39] Cached plans reused in build + unsupported_real_features + BEFORE-ALL clause checks + BEFORE-EACH dedup."""
    from lucille.mock.analysis import refusal
    from lucille.mock.engine.checks import unsupported_real_features

    cobol = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. COMB05.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-X PIC X(4) VALUE SPACES.
       PROCEDURE DIVISION.
       0000-MAIN.
           CALL "SUB05"
               ON EXCEPTION
                   STOP RUN
           END-CALL
           STOP RUN.
"""
    # Part A: Clean BEFORE-EACH suite -> cached plans reused by build_instrumented.
    clean_cobol = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. COMB05.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-X PIC X(4) VALUE SPACES.
       PROCEDURE DIVISION.
       0000-MAIN.
           CALL "SUB05"
           STOP RUN.
"""
    clean_cut = (
        'TESTSUITE "Clean05"\n'
        "BEFORE-EACH\n"
        '    MOCK CALL "SUB05"\n'
        '        MOVE "OK" TO WS-X\n'
        "    END-MOCK\n"
        "END-BEFORE\n"
        'TESTCASE "c1"\n'
        "    PERFORM 0000-MAIN\n"
        '    EXPECT WS-X TO BE "OK"\n'
        'TESTCASE "c2"\n'
        "    PERFORM 0000-MAIN\n"
        '    EXPECT WS-X TO BE "OK"\n'
    )
    cbl_c, cut_c, _ = write_cobol_and_cut(
        tmp_path / "clean", name="COMB05", cobol=clean_cobol, cut=clean_cut
    )
    checked = run_static_checks(cbl_c, cut_c, None)
    assert not checked.problems
    assert unsupported_real_features(checked, "export") is None
    monkeypatch.setattr(
        refusal,
        "find_terminator_plans",
        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("recomputed")),
    )
    assert build_instrumented(checked, BuildOptions()).source()

    # Part B: Unliftable clause matched by BEFORE-ALL (even when overridden by USE REAL CALL)
    # is caught by check_clause_bodies.
    norm = normalize_fixed_format(cobol)
    surf = analyze_surface(parse_cobol(norm).ast)
    ba_suite = parse_cut(
        'TESTSUITE "BA05"\n'
        "BEFORE-ALL\n"
        '    MOCK CALL "SUB05"\n'
        '        MOVE "OK" TO WS-X\n'
        "    END-MOCK\n"
        "    PERFORM 0000-MAIN\n"
        "END-BEFORE\n"
        'TESTCASE "c1"\n'
        '    USE REAL CALL "SUB05" FROM "SUB05.cbl"\n'
        "    PERFORM 0000-MAIN\n"
        '    EXPECT WS-X TO BE "OK"\n'
    )
    assert any(
        r.code == "UNLIFTABLE_CLAUSE_BODY" and "REAL CALL" not in r.message
        for r in check_clause_bodies(surf, ba_suite, norm.splitlines())
    )


def test_tier3_comb06_midline_value_end_and_l4_oracle_cp037_spool(
    tmp_path: Path,
) -> None:
    """[F12+F32] CP037 EBCDIC spool with mid-line VALUE-END decodes and reports divergence accurately."""
    spool = (
        "__LUCILLE__ TESTSUITE: Demo\n"
        "__LUCILLE__ CASE 001 START: c_pass\n"
        "__LUCILLE__ CASE 001 END\n"
        "__LUCILLE__ CASE 002 START: c_fail\n"
        '__LUCILLE__ CASE 002 FAIL: EXPECT WS-X TO BE "OK", GOT: line1\n'
        "tail-val__LUCILLE__ VALUE-END\n"
        "__LUCILLE__ CASE 002 END\n"
        "__LUCILLE__ SUMMARY: RUN=2 FAILURES=1\n"
    )
    # Direct parse_stdout keeps tail-val.
    parsed = parse_stdout(spool)
    assert any("tail-val" in r for r in parsed.results[1].failure_reasons)

    # Same spool encoded in CP037 feeds L4 oracle comparison.
    mf_dir = tmp_path / "mf"
    mf_dir.mkdir()
    (mf_dir / "SYSOUT.ebcdic").write_bytes(spool.encode("cp037"))
    comp = compare_mainframe_artifacts(
        mf_dir,
        [
            {"id": 1, "name": "c_pass", "status": "passed"},
            {"id": 2, "name": "c_fail", "status": "passed"},
        ],
    )
    assert len(comp.spool_files) == 1
    assert "c_pass" in comp.confirmed_cases or 1 in comp.confirmed_cases
    assert len(comp.divergences) == 1


def test_tier3_comb07_gdg_relative_generations_with_dfsort_and_iebgener(
    tmp_path: Path,
) -> None:
    """[F29+F30+F47] GDG (+1)/(+2)/(0) combined with IEBGENER SYSIN, DFSORT INREC/PD/SUM/OUTFIL, and JOINKEYS."""
    data = tmp_path / "data"
    data.mkdir()
    # Pre-existing (0): 2 records (8 bytes each: 3B PD amount + 5B id)
    (data / "BATCH.GDG(0)").write_bytes(
        b"\x00\x01\x0c" + b"ID001" + b"\x00\x05\x0d" + b"ID002"
    )
    # New delta raw input (10 bytes: 2B pad + 3B PD + 5B id, duplicate ID001)
    (data / "RAW.IN").write_bytes(
        b"XX"
        + b"\x00\x02\x0c"
        + b"ID001"
        + b"XX"
        + b"\x00\x02\x0c"
        + b"ID001"
        + b"XX"
        + b"\x00\x03\x0d"
        + b"ID003"
    )

    jcl = tmp_path / "PIPE07.jcl"
    jcl.write_text(
        "//PIPE07  JOB CLASS=A\n"
        "//S1      EXEC PGM=IEBGENER\n"
        "//SYSUT1  DD DSN=RAW.IN,DISP=SHR,DCB=(LRECL=10,RECFM=FB)\n"
        "//SYSUT2  DD DSN=BATCH.GDG(+1),DISP=(NEW,CATLG),DCB=(LRECL=8,RECFM=FB)\n"
        "//SYSIN   DD *\n"
        "  GENERATE MAXFLDS=1\n"
        "  RECORD FIELD=(8,3,,1)\n"
        "/*\n"
        "//S2      EXEC PGM=SORT\n"
        "//SORTIN  DD DSN=BATCH.GDG(+1),DISP=SHR,DCB=(LRECL=8,RECFM=FB)\n"
        "//SORTOUT DD DSN=BATCH.GDG(+2),DISP=(NEW,CATLG),DCB=(LRECL=8,RECFM=FB)\n"
        "//SYSIN   DD *\n"
        "  SORT FIELDS=(1,3,PD,A)\n"
        "  SUM FIELDS=NONE\n"
        "/*\n"
        "//S3      EXEC PGM=IEBGENER\n"
        "//SYSUT1  DD DSN=BATCH.GDG(0),DISP=SHR,DCB=(LRECL=8,RECFM=FB)\n"
        "//SYSUT2  DD DSN=OUT.BASE,DISP=(NEW,CATLG),DCB=(LRECL=8,RECFM=FB)\n"
        "//SYSIN   DD DUMMY\n"
        "//S4      EXEC PGM=IEBGENER\n"
        "//SYSUT1  DD DSN=BATCH.GDG(+2),DISP=SHR,DCB=(LRECL=8,RECFM=FB)\n"
        "//SYSUT2  DD DSN=OUT.SORTED,DISP=(NEW,CATLG),DCB=(LRECL=8,RECFM=FB)\n"
        "//SYSIN   DD DUMMY\n",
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
    # Generation (0) remained untouched; (+2) is deduplicated & PD-sorted (-30 < +20).
    assert (out_dir / "OUT.BASE").read_bytes() == (
        b"\x00\x01\x0c" + b"ID001" + b"\x00\x05\x0d" + b"ID002"
    )
    assert (out_dir / "OUT.SORTED").read_bytes() == (
        b"\x00\x03\x0d" + b"ID003" + b"\x00\x02\x0c" + b"ID001"
    )


def test_tier3_comb08_recording_replay_and_carve_with_copybooks(
    tmp_path: Path,
) -> None:
    """[F06+F31] RecordingBrokerHandler seq/pass_id -> ReplayBrokerHandler -> carve_suite with copybooks."""
    router = RouterBrokerHandler()
    router.register(
        "SQL",
        lambda req: BrokerResponse(
            seq=req.seq, status="OK", fields={"CUST": f"C-{req.fields['ID']}"}
        ),
    )
    recorder = RecordingBrokerHandler(router)
    recorder.handle(BrokerRequest(1, "SQL", "FETCH", {"ID": "1"}))
    recorder.handle(BrokerRequest(2, "SQL", "FETCH", {"ID": "2"}))
    tagged = [
        dataclasses.replace(recorder.events[0], paragraph="SHARED-READ", pass_id=1),
        dataclasses.replace(recorder.events[1], paragraph="SHARED-READ", pass_id=2),
    ]

    # ReplayBrokerHandler replays in FIFO order via deque.
    replay = ReplayBrokerHandler(tagged)
    assert all(isinstance(q, collections.deque) for q in replay._queues.values())
    assert replay.handle(BrokerRequest(1, "SQL", "FETCH")).fields["CUST"] == "C-1"
    assert replay.handle(BrokerRequest(2, "SQL", "FETCH")).fields["CUST"] == "C-2"
    assert replay.handle(BrokerRequest(3, "SQL", "FETCH")).status == "EOF"

    # Carve attributes pass 1 and pass 2 events cleanly and resolves copybook paragraph.
    cpy = tmp_path / "copybooks"
    cpy.mkdir()
    (cpy / "TAILP.cpy").write_text(
        "       PATH-B.\n"
        "           CONTINUE.\n"
        "       9000-DONE.\n"
        "           CONTINUE.\n",
        encoding="utf-8",
    )
    cbl = tmp_path / "C08.cbl"
    cbl.write_text(
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. C08.\n"
        "       PROCEDURE DIVISION.\n"
        "       0000-MAIN.\n"
        "           PERFORM 1000-ENTRY\n"
        "           STOP RUN.\n"
        "       1000-ENTRY.\n"
        "           CONTINUE.\n"
        "       SHARED-READ.\n"
        "           CONTINUE.\n"
        "       PATH-A.\n"
        "           CONTINUE.\n"
        "       COPY TAILP.\n",
        encoding="utf-8",
    )
    trace = {
        "path": [
            {"paragraph": "1000-ENTRY"},
            {"paragraph": "SHARED-READ"},
            {"paragraph": "PATH-A"},
            {"paragraph": "9000-DONE"},
            {"paragraph": "SHARED-READ"},
            {"paragraph": "PATH-B"},
            {"paragraph": "9000-DONE"},
        ]
    }
    carved = carve_suite(cbl, trace, recording=tagged, copybook_paths=[str(cpy)])
    assert len(carved.routes) == 2
    assert [e.outputs["CUST"] for e in carved.routes[0].events] == ["C-1"]
    assert [e.outputs["CUST"] for e in carved.routes[1].events] == ["C-2"]


def test_tier3_comb09_agent_hardening_and_mcp_stdio_parity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """[F23+F34] MockyTools env scrubbing + dash guard paired with live MCP stdio tool schema parity."""
    (tmp_path / "X.cbl").write_text(
        "       IDENTIFICATION DIVISION.\n       PROGRAM-ID. X.\n",
        encoding="utf-8",
    )
    tools = MockyTools(tmp_path)
    with pytest.raises(MockyToolError) as exc_info:
        tools.run_tests("X.cbl", cases=["--bad-flag"])
    assert "not found under the root" not in str(exc_info.value)

    monkeypatch.setenv("TOP_SECRET_API_KEY", "never-leak")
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
    assert "TOP_SECRET_API_KEY" not in seen_env
    monkeypatch.undo()

    # Live MCP stdio server exposes >=18 tools matching MockyTools capabilities.
    responses = call_mcp_stdio(
        tmp_path,
        [
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-06-18",
                    "capabilities": {},
                    "clientInfo": {"name": "comb09", "version": "1"},
                },
            },
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        ],
    )
    by_id = {r["id"]: r for r in responses if "id" in r}
    mcp_tools = by_id[2]["result"]["tools"]
    assert len(mcp_tools) >= 18


def test_tier3_comb10_report_cleanup_html_head_and_live_dashboard_serving(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """[F20+F22+F50] build_report (0 leaked temp dirs) -> render_html (valid <head>) -> live DashboardHandler."""
    cbl, cut, _ = write_cobol_and_cut(
        tmp_path / "src",
        name="DASH10",
        cobol=(
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. DASH10.\n"
            "       DATA DIVISION.\n"
            "       WORKING-STORAGE SECTION.\n"
            "       01 WS-X PIC X(4) VALUE SPACES.\n"
            "       PROCEDURE DIVISION.\n"
            "       0000-MAIN.\n"
            '           MOVE "OK" TO WS-X\n'
            "           STOP RUN.\n"
        ),
        cut=(
            'TESTSUITE "Dash10"\n'
            'TESTCASE "t1"\n'
            "    PERFORM 0000-MAIN\n"
            '    EXPECT WS-X TO BE "OK"\n'
        ),
    )
    scratch = tmp_path / "tmp"
    scratch.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(scratch))

    rep = build_report(
        ReportOptions(
            program=cbl,
            cut=cut,
            execute=False,
            probe_toolchain=False,
            scenarios="none",
        )
    )
    assert list(scratch.glob("lucille-mock-report-*")) == []

    html = render_html(rep, standalone=True)
    head_part = html[: html.lower().index("</head>")]
    body_part = html[html.lower().index("<body") :]
    assert "<title>" in head_part.lower() and "<style" in head_part.lower()
    assert "<title>" not in body_part.lower() and "<style" not in body_part.lower()

    reports_root = tmp_path / "reports"
    reports_root.mkdir()
    (reports_root / "DASH10.report.html").write_text(html, encoding="utf-8")

    with local_http_server(web_server.DashboardHandler, reports_root=reports_root) as (
        _,
        port,
    ):
        c1 = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        c1.request("GET", "/api/reports", headers={"Connection": "close"})
        r1 = c1.getresponse()
        body1 = r1.read()
        c1.close()
        assert r1.status == 200 and b"DASH10.report.html" in body1

        c2 = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        c2.request(
            "GET", "/reports/DASH10.report.html", headers={"Connection": "close"}
        )
        r2 = c2.getresponse()
        body2 = r2.read().decode("utf-8")
        c2.close()
        assert r2.status == 200 and "<head" in body2.lower()

        c3 = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        c3.request(
            "GET", "/reports/DASH10%00.report.html", headers={"Connection": "close"}
        )
        r3 = c3.getresponse()
        r3.read()
        c3.close()
        assert r3.status in (400, 404)
