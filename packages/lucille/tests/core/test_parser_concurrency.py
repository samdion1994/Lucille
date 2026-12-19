"""Thread-safety, determinism, and memory/FD stability tests across Lucille parsers.

Exercises the public parsing entry points of ``lucille.cobol``, ``lucille.jcl``,
``lucille.pl1``, ``lucille.asm``, and ``lucille.defs`` under barrier-synchronized
multi-threaded contention, verifying identical outputs against single-threaded
goldens and bounded memory / file-descriptor usage across repeated parse loops.
"""

from __future__ import annotations

import gc
import json
import os
import threading
import tracemalloc
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest

from lucille.asm import (
    DictMacroLibrary,
    DirectoryMacroLibrary,
    parse_hlasm,
)
from lucille.asm import ErrorRecoveryMode as AsmErrorRecoveryMode
from lucille.cobol import ErrorRecoveryMode as CobolErrorRecoveryMode
from lucille.cobol import (
    clear_file_cache,
    expand_copybooks,
    get_file_cache_stats,
    parse_cobol,
    parse_cobol_with_expansion,
    set_file_cache_size,
)
from lucille.defs import detect_definition_kind, parse_definitions
from lucille.jcl import (
    compute_metrics,
    explode_job,
    job_to_dict,
    lint_job,
    parse_jcl,
)
from lucille.pl1 import ErrorRecoveryMode as Pl1ErrorRecoveryMode
from lucille.pl1 import parse_pl1

PKG_ROOT = Path(__file__).resolve().parents[2]
EXAMPLES_DIR = PKG_ROOT / "examples"

BARRIER_TIMEOUT = 10.0
FUTURE_TIMEOUT = 15.0
NUM_THREADS = 8

_DEFAULT_FILE_CACHE_MAX = 2048


# ---------------------------------------------------------------------------
# Helpers & corpus loaders
# ---------------------------------------------------------------------------


def _open_fd_count() -> int | None:
    """Count currently open file descriptors on platforms exposing /proc/self/fd."""
    proc_fd = Path("/proc/self/fd")
    if not proc_fd.is_dir():
        return None
    return len(os.listdir(proc_fd))


def _run_with_barrier(
    n_threads: int,
    worker: Callable[[int], Any],
) -> list[Any]:
    """Run *worker(tid)* across *n_threads* synchronized on a barrier with timeouts."""
    barrier = threading.Barrier(n_threads, timeout=BARRIER_TIMEOUT)

    def _guarded(tid: int) -> Any:
        barrier.wait(timeout=BARRIER_TIMEOUT)
        return worker(tid)

    with ThreadPoolExecutor(max_workers=n_threads) as executor:
        futures = [executor.submit(_guarded, tid) for tid in range(n_threads)]
        return [fut.result(timeout=FUTURE_TIMEOUT) for fut in futures]


def _load_cobol_samples() -> list[tuple[str, str]]:
    """Load concise real COBOL examples plus an error-recovery sample."""
    paths = [
        EXAMPLES_DIR / "mock" / "ordmod" / "ORDMAIN.cbl",
        EXAMPLES_DIR / "mock" / "ordmod" / "ORDVAL.cbl",
        EXAMPLES_DIR / "mock" / "ordmod" / "ORDLOG.cbl",
        EXAMPLES_DIR / "mock" / "ordmod" / "ORDPUB.cbl",
        EXAMPLES_DIR / "mock" / "custprog" / "CUSTPROG.cbl",
        EXAMPLES_DIR / "mock" / "custinq" / "CUSTINQ.cbl",
    ]
    samples = [
        (p.name, p.read_text(encoding="utf-8", errors="replace"))
        for p in paths
        if p.is_file()
    ]
    assert len(samples) >= 4, "expected real COBOL example files under examples/"
    # Synthetic program with nested IF/EVALUATE/PERFORM/CALL/EXEC SQL
    samples.append(
        (
            "SYNTH_COMPLEX.cbl",
            (
                "       IDENTIFICATION DIVISION.\n"
                "       PROGRAM-ID. SYNTHCMP.\n"
                "       DATA DIVISION.\n"
                "       WORKING-STORAGE SECTION.\n"
                "       01  WS-STATUS   PIC X(2) VALUE 'OK'.\n"
                "       01  WS-TOTAL    PIC 9(7)V99 COMP-3 VALUE 0.\n"
                "       PROCEDURE DIVISION.\n"
                "       MAIN-PARA.\n"
                "           EVALUATE WS-STATUS\n"
                "               WHEN 'OK'\n"
                "                   ADD 10 TO WS-TOTAL\n"
                "                   CALL 'SUBCALC' USING WS-TOTAL\n"
                "               WHEN OTHER\n"
                "                   MOVE 0 TO WS-TOTAL\n"
                "           END-EVALUATE\n"
                "           EXEC SQL\n"
                "               SELECT COUNT(*) INTO :WS-TOTAL\n"
                "               FROM APP.ORDERS\n"
                "           END-EXEC\n"
                "           STOP RUN.\n"
            ),
        )
    )
    # Malformed snippet to exercise COLLECT_ALL error recovery concurrently
    samples.append(
        (
            "MALFORMED.cbl",
            (
                "       IDENTIFICATION DIVISION.\n"
                "       PROGRAM-ID. BADPGM.\n"
                "       PROCEDURE DIVISION.\n"
                "           MOVE TO .\n"
                "           PERFORM ??? UNTIL .\n"
                "           STOP RUN.\n"
            ),
        )
    )
    return samples


def _load_jcl_samples() -> list[tuple[str, str]]:
    """Load real JCL examples plus a PROC/symbol/DCB/SPACE synthetic job."""
    paths = sorted(EXAMPLES_DIR.glob("jcl/**/*.jcl"))
    samples = [(p.name, p.read_text(encoding="utf-8", errors="replace")) for p in paths]
    assert len(samples) >= 3, "expected real JCL example files under examples/jcl/"
    samples.append(
        (
            "SYNTH_PROC.jcl",
            (
                "//SYNTHJOB JOB (ACCT01),'CONCURRENCY TEST',CLASS=A,MSGCLASS=X\n"
                "//         SET ENV=PROD,HLQ=APP.FIN\n"
                "//MYPROC   PROC PGM=ORDMAIN,UNIT=SYSDA\n"
                "//RUN      EXEC PGM=&PGM,PARM='MODE=&ENV'\n"
                "//INFILE   DD DSN=&HLQ..INPUT,DISP=SHR\n"
                "//OUTFILE  DD DSN=&HLQ..OUTPUT,DISP=(NEW,CATLG,DELETE),\n"
                "//            UNIT=&UNIT,SPACE=(CYL,(10,5),RLSE),\n"
                "//            DCB=(RECFM=FB,LRECL=80,BLKSIZE=8000)\n"
                "//SYSPRINT DD SYSOUT=*\n"
                "//         PEND\n"
                "//STEP01   EXEC MYPROC,PGM=CUSTPROG\n"
                "//STEP02   EXEC PGM=IDCAMS,COND=(4,LT,STEP01.RUN)\n"
                "//SYSPRINT DD SYSOUT=*\n"
                "//SYSIN    DD *\n"
                "  REPRO INFILE(IN1) OUTFILE(OUT1)\n"
                "/*\n"
            ),
        )
    )
    return samples


def _load_pl1_samples() -> list[tuple[str, str]]:
    """Load all real PL/I examples."""
    paths = sorted((EXAMPLES_DIR / "pl1").glob("*.pl1"))
    samples = [(p.name, p.read_text(encoding="utf-8", errors="replace")) for p in paths]
    assert len(samples) >= 4, "expected real PL/I example files under examples/pl1/"
    return samples


def _asm_samples() -> list[tuple[str, str]]:
    """Diverse HLASM programs exercising instructions, macros, COPY, and SQL."""
    return [
        (
            "ASMMAIN.asm",
            (
                "ASMMAIN  CSECT\n"
                "         STM   14,12,12(13)\n"
                "         BALR  12,0\n"
                "         USING *,12\n"
                "         CALL  SUBCALC,(ARG1,ARG2)\n"
                "         LINK  EP=LOGPGM\n"
                "         LM    14,12,12(13)\n"
                "         BR    14\n"
                "ARG1     DC    F'10'\n"
                "ARG2     DC    CL8'ACTIVE  '\n"
                "         END   ASMMAIN\n"
            ),
        ),
        (
            "ASMMAC.asm",
            (
                "         MACRO\n"
                "&LBL     INVOKE &TARGET\n"
                "&LBL     CALL  &TARGET\n"
                "         MEND\n"
                "ASMMAC   CSECT\n"
                "         USING *,12\n"
                "STEP1    INVOKE PAYSUB\n"
                "STEP2    INVOKE TAXSUB\n"
                "         XCTL  EP=FINPGM\n"
                "         END   ASMMAC\n"
            ),
        ),
        (
            "ASMCOPY.asm",
            (
                "ASMCOPY  RSECT\n"
                "         USING *,12\n"
                "         COPY  COMDEF\n"
                "         MYWRAP AUDITPGM\n"
                "         EXEC SQL INCLUDE SQLCA\n"
                "         BR    14\n"
                "         END   ASMCOPY\n"
            ),
        ),
    ]


def _defs_samples() -> list[tuple[str, str]]:
    """All 7 supported definition kinds plus non-definition controls."""
    return [
        (
            "APP.csd",
            (
                "DEFINE TRANSACTION(ORD1) GROUP(ORDGRP) PROGRAM(ORDMAIN)\n"
                "DEFINE PROGRAM(ORDMAIN) GROUP(ORDGRP) LANGUAGE(COBOL)\n"
                "DEFINE FILE(ORDFILE) GROUP(ORDGRP) DSNAME(APP.ORDERS.VSAM)\n"
            ),
        ),
        (
            "APP.bms",
            (
                "ORDMSET  DFHMSD TYPE=MAP,MODE=INOUT,LANG=COBOL\n"
                "ORDMAP   DFHMDI SIZE=(24,80)\n"
                "         DFHMDF POS=(1,1),LENGTH=12,INITIAL='ORDER ENTRY '\n"
                "CUSTID   DFHMDF POS=(3,15),LENGTH=8,ATTRB=(UNPROT,NUM)\n"
                "         DFHMSD TYPE=FINAL\n"
                "         END\n"
            ),
        ),
        (
            "APP.ddl",
            (
                "CREATE TABLE APP.CUSTOMERS (\n"
                "    CUST_ID INTEGER NOT NULL,\n"
                "    CUST_NAME VARCHAR(60) NOT NULL,\n"
                "    BALANCE DECIMAL(11, 2) DEFAULT 0,\n"
                "    PRIMARY KEY (CUST_ID)\n"
                ");\n"
                "CREATE INDEX APP.IX_CUST_NAME ON APP.CUSTOMERS (CUST_NAME);\n"
                "CREATE VIEW APP.ACTIVE_CUST AS SELECT CUST_ID FROM APP.CUSTOMERS;\n"
            ),
        ),
        (
            "APP.dbd",
            (
                "         DBD   NAME=CUSTDBD,ACCESS=HDAM\n"
                "         DATASET DD1=CUSTDD,DEVICE=3390\n"
                "         SEGM  NAME=CUSTSEG,BYTES=120\n"
                "         FIELD NAME=(CUSTKEY,SEQ),BYTES=10,START=1\n"
                "         SEGM  NAME=ORDSEG,PARENT=CUSTSEG,BYTES=80\n"
                "         DBDGEN\n"
                "         FINISH\n"
                "         END\n"
            ),
        ),
        (
            "APP.psb",
            (
                "         PCB   TYPE=DB,DBDNAME=CUSTDBD,PROCOPT=AP,KEYLEN=10\n"
                "         SENSEG NAME=CUSTSEG,PARENT=0\n"
                "         SENSEG NAME=ORDSEG,PARENT=CUSTSEG\n"
                "         PSBGEN LANG=COBOL,PSBNAME=CUSTPSB\n"
                "         END\n"
            ),
        ),
        (
            "APP.acb",
            ("  BUILD PSB=(CUSTPSB,ORDPSB)\n  BUILD DBD=(CUSTDBD)\n"),
        ),
        (
            "APP.mfs",
            (
                "ORDMSG   MSG   TYPE=INPUT,SOR=(ORDFMT,IGNORE)\n"
                "         SEG\n"
                "         MFLD  CUSTFLD,LTH=8\n"
                "         MSGEND\n"
                "ORDFMT   FMT\n"
                "         DEV   TYPE=(3270,2),FEAT=IGNORE\n"
                "         DIV   TYPE=INOUT\n"
                "         DPAGE\n"
                "CUSTFLD  DFLD  POS=(3,15),LTH=8\n"
                "         FMTEND\n"
            ),
        ),
        (
            "NOT_A_DEF.jcl",
            (
                "//JOB1    JOB (ACCT),'TEST'\n"
                "//STEP1   EXEC PGM=IKJEFT01\n"
                "//SYSIN   DD *\n"
                "  CREATE TABLE IGNORED (ID INT);\n"
                "/*\n"
            ),
        ),
    ]


def _cobol_signature(source: str) -> tuple[bool, str | None, list[str], list[str]]:
    res = parse_cobol(source, error_recovery=CobolErrorRecoveryMode.COLLECT_ALL)
    ast_json = res.ast.to_json() if res.ast is not None else None
    err_msgs = [str(e) for e in res.errors]
    return (res.success, ast_json, err_msgs, list(res.warnings))


def _jcl_signature(source: str) -> tuple[str, str, int, list[str]]:
    job = parse_jcl(source)
    exploded = explode_job(job)
    metrics = compute_metrics(exploded)
    findings = [f"{f.error_code}:{f.line_number}:{f.message}" for f in lint_job(job)]
    return (
        json.dumps(job_to_dict(job), sort_keys=True),
        json.dumps(job_to_dict(exploded), sort_keys=True),
        metrics.step_count,
        findings,
    )


def _pl1_signature(name: str, source: str) -> tuple[bool, str | None, list[str]]:
    res = parse_pl1(
        source,
        filename=name,
        error_recovery=Pl1ErrorRecoveryMode.COLLECT_ALL,
    )
    ast_json = res.ast.to_json() if res.ast is not None else None
    return (res.success, ast_json, [str(e) for e in res.errors])


def _asm_signature(
    name: str,
    source: str,
    macro_library: DictMacroLibrary | DirectoryMacroLibrary | None = None,
) -> tuple[bool, str | None, int, list[str]]:
    res = parse_hlasm(
        source,
        filename=name,
        recovery_mode=AsmErrorRecoveryMode.COLLECT_ALL,
        macro_library=macro_library,
    )
    ast_json = res.ast.to_json() if res.ast is not None else None
    return (
        res.success,
        ast_json,
        res.statistics.macros_expanded,
        [str(e) for e in res.errors],
    )


def _defs_signature(source: str) -> tuple[str | None, str | None]:
    kind = detect_definition_kind(source)
    parsed = parse_definitions(source)
    payload = (
        json.dumps(parsed.to_dict(), sort_keys=True) if parsed is not None else None
    )
    return (kind, payload)


# ---------------------------------------------------------------------------
# Concurrent parser determinism & thread-safety tests
# ---------------------------------------------------------------------------


def test_cobol_concurrent_parse_matches_golden() -> None:
    """Parallel COBOL parses match single-threaded goldens identically."""
    samples = _load_cobol_samples()
    goldens = {name: _cobol_signature(src) for name, src in samples}

    def worker(tid: int) -> None:
        for round_idx in range(3):
            offset = (tid + round_idx) % len(samples)
            ordered = samples[offset:] + samples[:offset]
            for name, src in ordered:
                assert _cobol_signature(src) == goldens[name], (
                    f"COBOL mismatch for {name} on thread {tid} round {round_idx}"
                )

    _run_with_barrier(NUM_THREADS, worker)


def test_jcl_concurrent_parse_and_explode_matches_golden() -> None:
    """Parallel JCL parse, PROC explosion, metrics, and lint match goldens."""
    samples = _load_jcl_samples()
    goldens = {name: _jcl_signature(src) for name, src in samples}

    def worker(tid: int) -> None:
        for round_idx in range(4):
            offset = (tid + round_idx) % len(samples)
            ordered = samples[offset:] + samples[:offset]
            for name, src in ordered:
                assert _jcl_signature(src) == goldens[name], (
                    f"JCL mismatch for {name} on thread {tid} round {round_idx}"
                )

    _run_with_barrier(NUM_THREADS, worker)


def test_pl1_concurrent_parse_matches_golden() -> None:
    """Parallel PL/I parses across real enterprise examples match goldens."""
    samples = _load_pl1_samples()
    goldens = {name: _pl1_signature(name, src) for name, src in samples}

    def worker(tid: int) -> None:
        for round_idx in range(3):
            offset = (tid + round_idx) % len(samples)
            ordered = samples[offset:] + samples[:offset]
            for name, src in ordered:
                assert _pl1_signature(name, src) == goldens[name], (
                    f"PL/I mismatch for {name} on thread {tid} round {round_idx}"
                )

    _run_with_barrier(NUM_THREADS, worker)


def test_asm_concurrent_parse_and_macros_matches_golden(tmp_path: Path) -> None:
    """Parallel HLASM parses (with shared Dict and Directory macro libraries) match goldens."""
    samples = _asm_samples()
    dict_members = {
        "COMDEF": "COMDATA  DS    CL16\n",
        "MYWRAP": (
            "         MACRO\n"
            "         MYWRAP &EP\n"
            "         LINK  EP=&EP\n"
            "         MEND\n"
        ),
    }
    macro_dir = tmp_path / "maclib"
    macro_dir.mkdir()
    (macro_dir / "COMDEF.cpy").write_text(dict_members["COMDEF"], encoding="utf-8")
    (macro_dir / "MYWRAP.mac").write_text(dict_members["MYWRAP"], encoding="utf-8")

    dict_lib = DictMacroLibrary(dict_members)
    dir_lib = DirectoryMacroLibrary([macro_dir])

    goldens_dict = {name: _asm_signature(name, src, dict_lib) for name, src in samples}
    goldens_dir = {
        name: _asm_signature(name, src, DirectoryMacroLibrary([macro_dir]))
        for name, src in samples
    }

    def worker(tid: int) -> None:
        lib: DictMacroLibrary | DirectoryMacroLibrary = (
            dict_lib if tid % 2 == 0 else dir_lib
        )
        expected = goldens_dict if tid % 2 == 0 else goldens_dir
        for round_idx in range(4):
            offset = (tid + round_idx) % len(samples)
            ordered = samples[offset:] + samples[:offset]
            for name, src in ordered:
                assert _asm_signature(name, src, lib) == expected[name], (
                    f"HLASM mismatch for {name} on thread {tid} round {round_idx}"
                )

    _run_with_barrier(NUM_THREADS, worker)


def test_defs_concurrent_detect_and_parse_matches_golden() -> None:
    """Parallel definition detection and parsing across all 7 kinds match goldens."""
    samples = _defs_samples()
    goldens = {name: _defs_signature(src) for name, src in samples}
    assert goldens["NOT_A_DEF.jcl"] == (None, None)
    assert {goldens[n][0] for n, _ in samples if n != "NOT_A_DEF.jcl"} == {
        "CSD",
        "BMS",
        "DDL",
        "DBD",
        "PSB",
        "ACB",
        "MFS",
    }

    def worker(tid: int) -> None:
        for round_idx in range(5):
            offset = (tid + round_idx) % len(samples)
            ordered = samples[offset:] + samples[:offset]
            for name, src in ordered:
                assert _defs_signature(src) == goldens[name], (
                    f"Defs mismatch for {name} on thread {tid} round {round_idx}"
                )

    _run_with_barrier(NUM_THREADS, worker)


def test_mixed_all_parsers_concurrent_contention() -> None:
    """All 5 language parsers running simultaneously share no corruptible core state."""
    cobol_samples = _load_cobol_samples()[:4]
    jcl_samples = _load_jcl_samples()
    pl1_samples = _load_pl1_samples()[:4]
    asm_samples = _asm_samples()[:2]
    defs_samples = _defs_samples()

    goldens = {
        "cobol": {n: _cobol_signature(s) for n, s in cobol_samples},
        "jcl": {n: _jcl_signature(s) for n, s in jcl_samples},
        "pl1": {n: _pl1_signature(n, s) for n, s in pl1_samples},
        "asm": {n: _asm_signature(n, s) for n, s in asm_samples},
        "defs": {n: _defs_signature(s) for n, s in defs_samples},
    }

    def worker(tid: int) -> None:
        for round_idx in range(2):
            c_name, c_src = cobol_samples[(tid + round_idx) % len(cobol_samples)]
            assert _cobol_signature(c_src) == goldens["cobol"][c_name]

            j_name, j_src = jcl_samples[(tid + round_idx) % len(jcl_samples)]
            assert _jcl_signature(j_src) == goldens["jcl"][j_name]

            p_name, p_src = pl1_samples[(tid + round_idx) % len(pl1_samples)]
            assert _pl1_signature(p_name, p_src) == goldens["pl1"][p_name]

            a_name, a_src = asm_samples[(tid + round_idx) % len(asm_samples)]
            assert _asm_signature(a_name, a_src) == goldens["asm"][a_name]

            d_name, d_src = defs_samples[(tid + round_idx) % len(defs_samples)]
            assert _defs_signature(d_src) == goldens["defs"][d_name]

    _run_with_barrier(10, worker)


def test_cobol_copybook_expansion_concurrent_stable_dir(tmp_path: Path) -> None:
    """Concurrent copybook expansion on unchanging files matches golden outputs."""
    cpy_dir = tmp_path / "copybooks"
    cpy_dir.mkdir()
    programs: list[tuple[str, str]] = []
    for i in range(6):
        (cpy_dir / f"REC{i}.cpy").write_text(
            f"       01  WS-REC-{i}.\n"
            f"           05  WS-ID-{i}   PIC 9(6).\n"
            f"           05  WS-NAME-{i} PIC X({10 + i}).\n",
            encoding="utf-8",
        )
        programs.append(
            (
                f"PGM{i}.cbl",
                (
                    "       IDENTIFICATION DIVISION.\n"
                    f"       PROGRAM-ID. PGM{i}.\n"
                    "       DATA DIVISION.\n"
                    "       WORKING-STORAGE SECTION.\n"
                    f"       COPY REC{i}.\n"
                    "       PROCEDURE DIVISION.\n"
                    f"           DISPLAY WS-ID-{i}.\n"
                    "           STOP RUN.\n"
                ),
            )
        )

    clear_file_cache()
    try:
        set_file_cache_size(_DEFAULT_FILE_CACHE_MAX)
        goldens: dict[str, tuple[str, str]] = {}
        for name, src in programs:
            exp = expand_copybooks(src, [str(cpy_dir)])
            parsed = parse_cobol_with_expansion(src, name, [str(cpy_dir)])
            assert parsed.success and parsed.ast is not None
            goldens[name] = (exp.expanded_source, parsed.ast.to_json())

        def worker(tid: int) -> None:
            for round_idx in range(4):
                name, src = programs[(tid + round_idx) % len(programs)]
                exp = expand_copybooks(src, [str(cpy_dir)])
                parsed = parse_cobol_with_expansion(src, name, [str(cpy_dir)])
                assert parsed.success and parsed.ast is not None
                assert (exp.expanded_source, parsed.ast.to_json()) == goldens[name]

        _run_with_barrier(NUM_THREADS, worker)
        stats = get_file_cache_stats()
        assert stats["size"] == len(programs)
        assert stats["hits"] > 0
    finally:
        set_file_cache_size(_DEFAULT_FILE_CACHE_MAX)
        clear_file_cache()


def test_cobol_copybook_cache_race_on_stale_eviction(tmp_path: Path) -> None:
    """Concurrent stale-entry reload and LRU eviction do not raise KeyError.

    Regression test for ``copybook_expander._cached_read_file`` where
    ``_FILE_CONTENT_CACHE`` (``OrderedDict``) was previously mutated without a
    lock, causing ``del _FILE_CONTENT_CACHE[key]`` to raise ``KeyError`` when
    another thread evicted ``key`` during disk I/O.
    """
    cpy_shared = tmp_path / "SHARED.cpy"
    cpy_other = tmp_path / "OTHER.cpy"
    cpy_other.write_text("       01  WS-OTHER PIC X(10).\n" * 400, encoding="utf-8")

    src_shared = (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. PSHARED.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        "       COPY SHARED.\n"
        "       PROCEDURE DIVISION.\n"
        "           STOP RUN.\n"
    )
    src_other = (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. POTHER.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        "       COPY OTHER.\n"
        "       PROCEDURE DIVISION.\n"
        "           STOP RUN.\n"
    )

    clear_file_cache()
    try:
        set_file_cache_size(1)
        for gen in range(1, 35):
            cpy_shared.write_text(
                f"       01  WS-V{gen} PIC X({10 + gen % 40}).\n" * 400,
                encoding="utf-8",
            )
            # Prime SHARED into the 1-slot cache.
            expand_copybooks(src_shared, [str(tmp_path)])
            # Mutate SHARED on disk so the cached entry becomes stale.
            expected_token = f"WS-V{gen}B"
            cpy_shared.write_text(
                f"       01  {expected_token} PIC X({12 + gen % 40}).\n" * 400,
                encoding="utf-8",
            )

            def worker(tid: int, token: str = expected_token) -> None:
                if tid % 2 == 0:
                    exp = expand_copybooks(src_shared, [str(tmp_path)])
                    assert token in exp.expanded_source
                else:
                    exp = expand_copybooks(src_other, [str(tmp_path)])
                    assert "WS-OTHER" in exp.expanded_source

            _run_with_barrier(6, worker)
            stats = get_file_cache_stats()
            assert stats["size"] <= 1
    finally:
        set_file_cache_size(_DEFAULT_FILE_CACHE_MAX)
        clear_file_cache()


def test_cobol_copybook_cache_concurrent_resize_and_clear(tmp_path: Path) -> None:
    """Concurrent expand_copybooks, set_file_cache_size, clear_file_cache, and stats stay consistent."""
    programs: list[tuple[int, str]] = []
    for i in range(8):
        (tmp_path / f"MEM{i}.cpy").write_text(
            f"       01  WS-MEM-{i} PIC X({10 + i}).\n",
            encoding="utf-8",
        )
        programs.append(
            (
                i,
                (
                    "       IDENTIFICATION DIVISION.\n"
                    f"       PROGRAM-ID. PM{i}.\n"
                    "       DATA DIVISION.\n"
                    "       WORKING-STORAGE SECTION.\n"
                    f"       COPY MEM{i}.\n"
                    "       PROCEDURE DIVISION.\n"
                    "           STOP RUN.\n"
                ),
            )
        )

    clear_file_cache()
    try:
        set_file_cache_size(3)

        def worker(tid: int) -> None:
            for round_idx in range(25):
                if tid == 0 and round_idx % 5 == 0:
                    clear_file_cache()
                elif tid == 1 and round_idx % 4 == 0:
                    set_file_cache_size(1 + (round_idx % 4))
                idx, src = programs[(tid + round_idx) % len(programs)]
                exp = expand_copybooks(src, [str(tmp_path)])
                assert f"WS-MEM-{idx}" in exp.expanded_source
                stats = get_file_cache_stats()
                assert 0 <= stats["size"] <= stats["max_size"]

        _run_with_barrier(8, worker)
    finally:
        set_file_cache_size(_DEFAULT_FILE_CACHE_MAX)
        clear_file_cache()


def test_cobol_copybook_library_lookup_ignores_unrelated_symlink_loop(
    tmp_path: Path,
) -> None:
    """Symlink loops in a copybook dir do not break COPY or COPY OF library lookup."""
    mylib = tmp_path / "mylib"
    mylib.mkdir()
    (tmp_path / "TOP.cpy").write_text("       01  WS-TOP PIC X(4).\n", encoding="utf-8")
    (mylib / "SUB.cpy").write_text("       01  WS-SUB PIC X(4).\n", encoding="utf-8")
    try:
        os.symlink(tmp_path / "aaa_loop.cpy", tmp_path / "aaa_loop.cpy")
        os.symlink(tmp_path / "bbb_dirloop", tmp_path / "bbb_dirloop")
    except OSError as exc:
        pytest.skip(f"symlinks unavailable: {exc}")

    src = (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. LIBTEST.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        "       COPY TOP.\n"
        "       COPY SUB OF MYLIB.\n"
        "       PROCEDURE DIVISION.\n"
        "           STOP RUN.\n"
    )

    def worker(_tid: int) -> None:
        exp = expand_copybooks(src, [str(tmp_path)])
        assert "WS-TOP" in exp.expanded_source
        assert "WS-SUB" in exp.expanded_source

    _run_with_barrier(6, worker)


# ---------------------------------------------------------------------------
# Sustained parse-loop memory and file-descriptor stability
# ---------------------------------------------------------------------------


def test_repeated_parse_loop_memory_and_fd_stability() -> None:
    """Repeated parsing across all 5 languages has bounded memory and zero FD leaks."""
    cobol_base = (EXAMPLES_DIR / "mock" / "ordmod" / "ORDMAIN.cbl").read_text(
        encoding="utf-8"
    )
    jcl_base = (EXAMPLES_DIR / "jcl" / "DIVIDE.jcl").read_text(encoding="utf-8")
    pl1_base = (EXAMPLES_DIR / "pl1" / "sample1.pl1").read_text(encoding="utf-8")
    asm_base = _asm_samples()[0][1]
    defs_base = _defs_samples()[0][1]

    def run_iteration(idx: int) -> None:
        # Include unique identifiers per iteration to catch unbounded intern/cache leaks.
        cbl = cobol_base.replace("ORDMAIN", f"ORDM{idx:03d}")
        res_cbl = parse_cobol(cbl, error_recovery=CobolErrorRecoveryMode.COLLECT_ALL)
        assert res_cbl.ast is not None

        jcl = jcl_base.replace("DIVIDE", f"DIV{idx:03d}")
        job = parse_jcl(jcl)
        assert job.name is not None

        pl1 = pl1_base.replace("SAMPLE1", f"SMP{idx:03d}")
        res_pl1 = parse_pl1(pl1, filename=f"smp_{idx}.pl1")
        assert res_pl1.ast is not None

        asm = asm_base.replace("ASMMAIN", f"ASM{idx:03d}")
        res_asm = parse_hlasm(asm, filename=f"asm_{idx}.asm")
        assert res_asm.ast is not None

        csd = defs_base.replace("ORD1", f"T{idx:03d}")
        parsed_def = parse_definitions(csd)
        assert parsed_def is not None

    # Warm up caches, regexes, and lazy imports before measuring steady-state growth.
    for i in range(5):
        run_iteration(i)
    gc.collect()

    fd_before = _open_fd_count()
    tracemalloc.start()
    try:
        # First window absorbs any one-time Python table resize; second window checks
        # steady-state memory retention across sustained iterations.
        for i in range(5, 25):
            run_iteration(i)
        gc.collect()
        mem_steady_start, _ = tracemalloc.get_traced_memory()

        for i in range(25, 75):
            run_iteration(i)
        gc.collect()
        mem_steady_end, _ = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    retained_growth = mem_steady_end - mem_steady_start
    # 50 full multi-language parse iterations should retain well under 1 MiB.
    assert retained_growth < 1024 * 1024, (
        f"Unexpected retained memory growth over 50 iterations: "
        f"{retained_growth / 1024:.1f} KiB"
    )

    fd_after = _open_fd_count()
    if fd_before is not None and fd_after is not None:
        assert fd_after <= fd_before, (
            f"File descriptor leak detected: {fd_before} -> {fd_after}"
        )
