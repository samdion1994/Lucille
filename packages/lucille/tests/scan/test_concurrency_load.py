"""Concurrency, SQLite locking/snapshot isolation, and scale/load tests for lucille.scan.

Covers:
- Multi-threaded concurrent read queries against a scan SQLite database.
- Readers running concurrently alongside incremental rescans (and ``store_results``),
  verifying snapshot consistency, absence of locking errors/corruption, and zero
  leftover temporary files.
- Multiple threads invoking ``scan_repository`` concurrently on the same database
  (verifying ``lucille.scan.lock`` serialization without deadlocks) and on separate
  databases (verifying zero cross-contamination).
- Multi-language scale/stress test (72 interconnected COBOL, JCL, PROC, PL/I, HLASM,
  and definition files — exceeding ``PARALLEL_MIN`` so isolated worker processes run)
  checking completeness, determinism across repeated parallel runs, bounded memory,
  and clean connection/FD teardown.
"""

from __future__ import annotations

import gc
import os
import sqlite3
import threading
import tracemalloc
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from lucille.scan import api

BARRIER_TIMEOUT = 10.0
FUTURE_TIMEOUT = 25.0


# ---------------------------------------------------------------------------
# Helpers & synthetic multi-language repository generators
# ---------------------------------------------------------------------------


def _write(root: Path, rel: str, text: str) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")
    return path


def _open_fd_count() -> int | None:
    proc_fd = Path("/proc/self/fd")
    if not proc_fd.is_dir():
        return None
    return len(os.listdir(proc_fd))


def _run_with_barrier(
    n_threads: int,
    worker: Callable[[int], Any],
    *,
    timeout: float = FUTURE_TIMEOUT,
) -> list[Any]:
    barrier = threading.Barrier(n_threads, timeout=BARRIER_TIMEOUT)

    def _guarded(tid: int) -> Any:
        barrier.wait(timeout=BARRIER_TIMEOUT)
        return worker(tid)

    with ThreadPoolExecutor(max_workers=n_threads) as executor:
        futures = [executor.submit(_guarded, tid) for tid in range(n_threads)]
        return [fut.result(timeout=timeout) for fut in futures]


def _check_sqlite_integrity(db_path: Path) -> None:
    con = sqlite3.connect(db_path)
    try:
        rows = con.execute("PRAGMA integrity_check").fetchall()
        assert rows == [("ok",)], f"SQLite integrity_check failed: {rows}"
    finally:
        con.close()


def _leftover_tmp_files(db_path: Path) -> list[Path]:
    return sorted(db_path.parent.glob(f"{db_path.name}.*.tmp*"))


def _db_snapshot(db_path: Path) -> dict[str, Any]:
    """Deterministic snapshot of scan DB tables (excluding auto-ids and timestamps)."""
    con = sqlite3.connect(db_path)
    try:
        files = sorted(
            tuple(row)
            for row in con.execute(
                "SELECT path, language, kind, name, sha256, parse_status,"
                " error, names_json, defines_json, traits_json FROM files"
            )
        )
        connections = sorted(
            tuple(row)
            for row in con.execute(
                "SELECT s.path, c.source_name, c.source_kind, c.type, c.target_name,"
                " c.target_kind, t.path, c.resolution, c.confidence, c.line,"
                " c.detail_json, c.derived FROM connections c"
                " JOIN files s ON s.id = c.source_file_id"
                " LEFT JOIN files t ON t.id = c.target_file_id"
            )
        )
        entry_points = sorted(
            tuple(row)
            for row in con.execute("SELECT kind, name, detail_json FROM entry_points")
        )
        relations = sorted(
            tuple(row)
            for row in con.execute(
                "SELECT source_kind, source_name, target_kind, target_name,"
                " program, job, via FROM data_relations"
            )
        )
    finally:
        con.close()
    return {
        "files": files,
        "connections": connections,
        "entry_points": entry_points,
        "relations": relations,
    }


def _query_all(db_path: Path, *, timeout: float = 15.0) -> dict[str, Any]:
    """Run Lucille's public read/query APIs over *db_path* and return a comparable dict."""
    con = api.connect_database(db_path, readonly=True, timeout=timeout)
    try:
        graph = api.load_graph(con)
        entry_points = api.find_entry_points(graph)
        trees = {
            (ep.kind, ep.name): api.build_tree(graph, ep).root.to_dict()
            for ep in entry_points
        }
        relations = [
            (
                r.source_kind,
                r.source_name,
                r.target_kind,
                r.target_name,
                r.program,
                r.job,
                r.via,
            )
            for r in api.load_relations(con)
        ]
        stores = sorted(api.list_stores(con))
        lineages: dict[tuple[str, str], tuple[int, int, int, int]] = {}
        for kind, name in stores[:5]:
            lin = api.query_lineage(con, name, store_kind=kind)
            lineages[(kind, name)] = (
                len(lin.predecessors),
                len(lin.successors),
                len(lin.upstream_edges),
                len(lin.downstream_edges),
            )
        reaching = {
            fid: sorted(eps) for fid, eps in api.entry_points_reaching(con).items()
        }
        root_dir, stale = api.stale_files(con)
        return {
            "file_count": len(graph.files),
            "row_count": len(graph.rows),
            "entry_points": sorted((ep.kind, ep.name) for ep in entry_points),
            "trees": trees,
            "relations": sorted(relations),
            "stores": stores,
            "lineages": lineages,
            "reaching_count": len(reaching),
            "root_dir": root_dir,
            "stale_count": len(stale),
        }
    finally:
        con.close()


def _build_small_repo(root: Path, prefix: str = "APP") -> Path:
    """Create a compact ~12-file interconnected multi-language repository."""
    _write(
        root,
        f"copy/{prefix}REC.cpy",
        (
            f"       01  WS-{prefix}-REC.\n"
            f"           05  WS-{prefix}-ID   PIC 9(6).\n"
            f"           05  WS-{prefix}-AMT  PIC 9(7)V99.\n"
        ),
    )
    _write(
        root,
        f"cobol/{prefix}MAIN.cbl",
        (
            "       IDENTIFICATION DIVISION.\n"
            f"       PROGRAM-ID. {prefix}MAIN.\n"
            "       ENVIRONMENT DIVISION.\n"
            "       INPUT-OUTPUT SECTION.\n"
            "       FILE-CONTROL.\n"
            "           SELECT INFILE ASSIGN TO UT-S-INDD.\n"
            "           SELECT OUTFILE ASSIGN TO UT-S-OUTDD.\n"
            "       DATA DIVISION.\n"
            "       FILE SECTION.\n"
            "       FD  INFILE.\n"
            "       01  IN-REC PIC X(80).\n"
            "       FD  OUTFILE.\n"
            "       01  OUT-REC PIC X(80).\n"
            "       WORKING-STORAGE SECTION.\n"
            f"       COPY {prefix}REC.\n"
            "       PROCEDURE DIVISION.\n"
            "       MAIN-PARA.\n"
            "           OPEN INPUT INFILE OUTPUT OUTFILE.\n"
            "           READ INFILE.\n"
            f"           CALL '{prefix}SUB' USING WS-{prefix}-REC.\n"
            f"           CALL '{prefix}PLI' USING WS-{prefix}-REC.\n"
            f"           CALL '{prefix}ASM' USING WS-{prefix}-REC.\n"
            "           EXEC SQL\n"
            f"               SELECT CUST_ID INTO :WS-{prefix}-ID\n"
            f"               FROM {prefix}.CUSTOMERS\n"
            "           END-EXEC.\n"
            "           WRITE OUT-REC FROM IN-REC.\n"
            "           CLOSE INFILE OUTFILE.\n"
            "           STOP RUN.\n"
        ),
    )
    _write(
        root,
        f"cobol/{prefix}SUB.cbl",
        (
            "       IDENTIFICATION DIVISION.\n"
            f"       PROGRAM-ID. {prefix}SUB.\n"
            "       DATA DIVISION.\n"
            "       WORKING-STORAGE SECTION.\n"
            f"       COPY {prefix}REC.\n"
            "       PROCEDURE DIVISION.\n"
            "           GOBACK.\n"
        ),
    )
    _write(
        root,
        f"pl1/{prefix}PLI.pl1",
        (
            f"{prefix}PLI: PROCEDURE OPTIONS(MAIN);\n"
            "  DCL X FIXED BIN(31);\n"
            f"  CALL {prefix}SUB;\n"
            f"END {prefix}PLI;\n"
        ),
    )
    _write(
        root,
        f"asm/{prefix}ASM.asm",
        (
            f"{prefix}ASM  CSECT\n"
            "         STM   14,12,12(13)\n"
            f"         CALL  {prefix}SUB\n"
            "         LM    14,12,12(13)\n"
            "         BR    14\n"
            f"         END   {prefix}ASM\n"
        ),
    )
    _write(
        root,
        f"proc/{prefix}PRC.proc",
        (
            f"//{prefix}PRC PROC PGM={prefix}MAIN\n"
            "//STEP1    EXEC PGM=&PGM\n"
            f"//INDD     DD DSN={prefix}.DATA.INPUT,DISP=SHR\n"
            f"//OUTDD    DD DSN={prefix}.DATA.OUTPUT,DISP=(NEW,CATLG,DELETE)\n"
            "//SYSPRINT DD SYSOUT=*\n"
            "//         PEND\n"
        ),
    )
    _write(
        root,
        f"jcl/{prefix}JOB.jcl",
        (
            f"//{prefix}JOB JOB (ACCT),'BATCH',CLASS=A\n"
            f"//RUN      EXEC {prefix}PRC,PGM={prefix}MAIN\n"
        ),
    )
    _write(
        root,
        f"defs/{prefix}.ddl",
        (
            f"CREATE TABLE {prefix}.CUSTOMERS (\n"
            "    CUST_ID INTEGER NOT NULL,\n"
            "    NAME VARCHAR(40)\n"
            ");\n"
        ),
    )
    _write(
        root,
        f"defs/{prefix}.csd",
        (
            f"DEFINE TRANSACTION({prefix[:3]}1) GROUP({prefix}GRP) PROGRAM({prefix}MAIN)\n"
            f"DEFINE PROGRAM({prefix}MAIN) GROUP({prefix}GRP) LANGUAGE(COBOL)\n"
        ),
    )
    return root


def _build_scale_repo(root: Path) -> tuple[Path, int]:
    """Generate a 72-file interconnected multi-language repository (>= PARALLEL_MIN=64).

    Breakdown:
    - 8 copybooks (copy/CPY00.cpy .. copy/CPY07.cpy)
    - 24 COBOL programs (cobol/PGM00.cbl .. cobol/PGM23.cbl)
    - 12 JCL jobs (jcl/JOB00.jcl .. jcl/JOB11.jcl)
    - 4 JCL PROCs (proc/RUNP0.proc .. proc/RUNP3.proc)
    - 8 PL/I programs (pl1/PLIP0.pl1 .. pl1/PLIP7.pl1)
    - 8 HLASM programs (asm/ASMP0.asm .. asm/ASMP7.asm)
    - 8 definition files (defs/*.ddl, *.csd, *.bms, *.dbd, *.psb)
    Total = 72 files.
    """
    count = 0

    # 8 copybooks (with nested COPY from CPY01..CPY07 -> CPY00)
    _write(
        root,
        "copy/CPY00.cpy",
        (
            "       01  WS-COMMON-HDR.\n"
            "           05  WS-COMMON-KEY  PIC X(8).\n"
            "           05  WS-COMMON-RC   PIC 9(4).\n"
        ),
    )
    count += 1
    for i in range(1, 8):
        _write(
            root,
            f"copy/CPY{i:02d}.cpy",
            (
                f"       01  WS-REC-{i:02d}.\n"
                f"           05  WS-FLD-{i:02d}  PIC X({10 + i}).\n"
                "       COPY CPY00.\n"
            ),
        )
        count += 1

    # 24 COBOL programs with copybooks, cross-language calls, SQL, and FD I/O
    for i in range(24):
        cpy_idx = i % 8
        next_cobol = f"PGM{(i + 1) % 24:02d}" if i % 2 == 0 else ""
        pli_callee = f"PLIP{i % 8}" if i % 3 == 0 else ""
        asm_callee = f"ASMP{i % 8}" if i % 4 == 0 else ""
        table_idx = i % 4
        calls: list[str] = []
        if next_cobol:
            calls.append(f"           CALL '{next_cobol}' USING WS-COMMON-HDR.")
        if pli_callee:
            calls.append(f"           CALL '{pli_callee}' USING WS-COMMON-HDR.")
        if asm_callee:
            calls.append(f"           CALL '{asm_callee}' USING WS-COMMON-HDR.")
        call_block = "\n".join(calls) if calls else "           CONTINUE."
        _write(
            root,
            f"cobol/PGM{i:02d}.cbl",
            (
                "       IDENTIFICATION DIVISION.\n"
                f"       PROGRAM-ID. PGM{i:02d}.\n"
                "       ENVIRONMENT DIVISION.\n"
                "       INPUT-OUTPUT SECTION.\n"
                "       FILE-CONTROL.\n"
                "           SELECT INFILE ASSIGN TO UT-S-INDD.\n"
                "           SELECT OUTFILE ASSIGN TO UT-S-OUTDD.\n"
                "       DATA DIVISION.\n"
                "       FILE SECTION.\n"
                "       FD  INFILE.\n"
                "       01  IN-REC PIC X(80).\n"
                "       FD  OUTFILE.\n"
                "       01  OUT-REC PIC X(80).\n"
                "       WORKING-STORAGE SECTION.\n"
                f"       COPY CPY{cpy_idx:02d}.\n"
                "       PROCEDURE DIVISION.\n"
                "       MAIN-PARA.\n"
                "           OPEN INPUT INFILE OUTPUT OUTFILE.\n"
                "           READ INFILE.\n"
                f"{call_block}\n"
                "           EXEC SQL\n"
                "               SELECT KEY_COL INTO :WS-COMMON-KEY\n"
                f"               FROM APP.TBL{table_idx:02d}\n"
                "           END-EXEC.\n"
                "           WRITE OUT-REC FROM IN-REC.\n"
                "           CLOSE INFILE OUTFILE.\n"
                "           STOP RUN.\n"
            ),
        )
        count += 1

    # 4 JCL PROCs
    for i in range(4):
        _write(
            root,
            f"proc/RUNP{i}.proc",
            (
                f"//RUNP{i}    PROC PGM=PGM{i:02d},DS=APP.DATA.D{i:02d}\n"
                "//STEP1    EXEC PGM=&PGM\n"
                "//INDD     DD DSN=&DS..IN,DISP=SHR\n"
                "//OUTDD    DD DSN=&DS..OUT,DISP=(NEW,CATLG,DELETE)\n"
                "//SYSPRINT DD SYSOUT=*\n"
                "//         PEND\n"
            ),
        )
        count += 1

    # 12 JCL jobs (chaining datasets across jobs and invoking PROCs + direct programs)
    for i in range(12):
        proc_idx = i % 4
        pgm_idx = (i * 2) % 24
        _write(
            root,
            f"jcl/JOB{i:02d}.jcl",
            (
                f"//JOB{i:02d}    JOB (ACCT),'LOAD TEST {i:02d}',CLASS=A\n"
                f"//S1       EXEC RUNP{proc_idx},PGM=PGM{pgm_idx:02d},"
                f"DS=APP.DATA.D{i:02d}\n"
                f"//S2       EXEC PGM=PGM{(pgm_idx + 1) % 24:02d}\n"
                f"//INDD     DD DSN=APP.DATA.D{i:02d}.OUT,DISP=SHR\n"
                f"//OUTDD    DD DSN=APP.DATA.D{(i + 1) % 12:02d}.IN,"
                "DISP=(NEW,CATLG,DELETE)\n"
                "//SYSPRINT DD SYSOUT=*\n"
            ),
        )
        count += 1

    # 8 PL/I programs
    for i in range(8):
        _write(
            root,
            f"pl1/PLIP{i}.pl1",
            (
                f"PLIP{i}: PROCEDURE OPTIONS(MAIN);\n"
                "  DCL COUNT FIXED BIN(31);\n"
                f"  CALL PGM{(i * 3) % 24:02d};\n"
                f"  CALL ASMP{i};\n"
                f"END PLIP{i};\n"
            ),
        )
        count += 1

    # 8 HLASM programs
    for i in range(8):
        _write(
            root,
            f"asm/ASMP{i}.asm",
            (
                f"ASMP{i}    CSECT\n"
                "         STM   14,12,12(13)\n"
                f"         CALL  PGM{(i * 2 + 1) % 24:02d}\n"
                "         LM    14,12,12(13)\n"
                "         BR    14\n"
                f"         END   ASMP{i}\n"
            ),
        )
        count += 1

    # 8 definition files (4 DDL, 2 CSD, 1 BMS, 1 DBD + PSB pair -> 8 files total)
    for i in range(4):
        _write(
            root,
            f"defs/TBL{i:02d}.ddl",
            (
                f"CREATE TABLE APP.TBL{i:02d} (\n"
                "    KEY_COL CHAR(8) NOT NULL,\n"
                "    VAL_COL VARCHAR(64)\n"
                ");\n"
            ),
        )
        count += 1

    _write(
        root,
        "defs/CICS01.csd",
        (
            "DEFINE TRANSACTION(TR01) GROUP(GRP1) PROGRAM(PGM00)\n"
            "DEFINE TRANSACTION(TR02) GROUP(GRP1) PROGRAM(PGM04)\n"
            "DEFINE PROGRAM(PGM00) GROUP(GRP1) LANGUAGE(COBOL)\n"
            "DEFINE PROGRAM(PGM04) GROUP(GRP1) LANGUAGE(COBOL)\n"
        ),
    )
    count += 1

    _write(
        root,
        "defs/SCREEN01.bms",
        (
            "SCRMSET  DFHMSD TYPE=MAP,MODE=INOUT,LANG=COBOL\n"
            "SCRMAP1  DFHMDI SIZE=(24,80)\n"
            "         DFHMDF POS=(1,1),LENGTH=10,INITIAL='LOAD TEST '\n"
            "         DFHMSD TYPE=FINAL\n"
            "         END\n"
        ),
    )
    count += 1

    _write(
        root,
        "defs/CUST.dbd",
        (
            "         DBD   NAME=CUSTDBD,ACCESS=HDAM\n"
            "         SEGM  NAME=CUSTSEG,BYTES=100\n"
            "         FIELD NAME=(CUSTKEY,SEQ),BYTES=8,START=1\n"
            "         DBDGEN\n"
            "         FINISH\n"
            "         END\n"
        ),
    )
    count += 1

    _write(
        root,
        "defs/CUST.psb",
        (
            "         PCB   TYPE=DB,DBDNAME=CUSTDBD,PROCOPT=G\n"
            "         SENSEG NAME=CUSTSEG\n"
            "         PSBGEN LANG=COBOL,PSBNAME=CUSTPSB\n"
            "         END\n"
        ),
    )
    count += 1

    assert count == 72
    return root, count


# ---------------------------------------------------------------------------
# Concurrent SQLite query & scan tests
# ---------------------------------------------------------------------------


def test_concurrent_readonly_queries_on_scan_db(tmp_path: Path) -> None:
    """Multiple threads querying the same SQLite scan DB concurrently match golden."""
    repo = _build_small_repo(tmp_path / "repo")
    db = tmp_path / "scan.db"
    summary = api.scan_repository(repo, db, jobs=1)
    assert summary.failed == []

    golden = _query_all(db)
    assert golden["file_count"] == 9
    assert len(golden["entry_points"]) >= 2

    fd_before = _open_fd_count()

    def reader(_tid: int) -> None:
        for _ in range(5):
            assert _query_all(db) == golden

    _run_with_barrier(8, reader)

    fd_after = _open_fd_count()
    if fd_before is not None and fd_after is not None:
        assert fd_after <= fd_before, f"FD leak after reads: {fd_before} -> {fd_after}"
    _check_sqlite_integrity(db)


def test_concurrent_readers_during_incremental_rescans(tmp_path: Path) -> None:
    """Readers see consistent snapshots while incremental rescans atomically replace DB."""
    repo = _build_small_repo(tmp_path / "repo")
    db = tmp_path / "scan.db"
    summary = api.scan_repository(repo, db, jobs=1)
    assert summary.failed == []

    # Long-lived read connection opened before any rescan: on POSIX atomic os.replace,
    # it must continue seeing the consistent initial snapshot without errors.
    pinned_con = api.connect_database(db, readonly=True, timeout=15.0)
    initial_graph = api.load_graph(pinned_con)
    initial_file_count = len(initial_graph.files)
    valid_file_counts = {initial_file_count, initial_file_count + 1}

    stop = threading.Event()
    read_counts = [0, 0, 0, 0]

    def reader(tid: int) -> int:
        count = 0
        while not stop.is_set():
            con = api.connect_database(db, readonly=True, timeout=15.0)
            try:
                graph = api.load_graph(con)
                # Every connection's source_file_id must reference an existing file row
                # (never a half-populated or torn database).
                assert len(graph.files) in valid_file_counts
                for row in graph.rows:
                    assert row.source_file_id in graph.files
                eps = api.find_entry_points(graph)
                assert len(eps) >= 2
                for ep in eps:
                    tree = api.build_tree(graph, ep)
                    assert tree.root.name == ep.name
                api.load_relations(con)
            finally:
                con.close()
            count += 1
        read_counts[tid] = count
        return count

    extra_pgm = repo / "cobol" / "APPEXTRA.cbl"
    try:
        with ThreadPoolExecutor(max_workers=4) as executor:
            reader_futures = [executor.submit(reader, tid) for tid in range(4)]
            try:
                for step in range(4):
                    if step % 2 == 0:
                        _write(
                            repo,
                            "cobol/APPEXTRA.cbl",
                            (
                                "       IDENTIFICATION DIVISION.\n"
                                "       PROGRAM-ID. APPEXTRA.\n"
                                "       PROCEDURE DIVISION.\n"
                                f"           DISPLAY 'STEP {step}'.\n"
                                "           STOP RUN.\n"
                            ),
                        )
                    else:
                        extra_pgm.unlink(missing_ok=True)
                    res = api.scan_repository(repo, db, incremental=True, jobs=1)
                    assert res.failed == []
                    # Pinned connection still reads its original snapshot cleanly.
                    assert len(api.load_graph(pinned_con).files) == initial_file_count
            finally:
                stop.set()
            total_reads = sum(
                fut.result(timeout=FUTURE_TIMEOUT) for fut in reader_futures
            )
    finally:
        pinned_con.close()

    assert total_reads >= 4, (
        f"Expected concurrent reads during rescans, got {total_reads}"
    )
    assert _leftover_tmp_files(db) == []
    _check_sqlite_integrity(db)

    # Final DB after incremental rescans matches a clean full rebuild.
    fresh_db = tmp_path / "fresh.db"
    api.scan_repository(repo, fresh_db, jobs=1)
    assert _db_snapshot(db) == _db_snapshot(fresh_db)


def test_concurrent_scans_same_database_serialize_cleanly(tmp_path: Path) -> None:
    """Concurrent scan_repository calls on the same DB serialize via lock without error."""
    repo = _build_small_repo(tmp_path / "repo")
    reference_db = tmp_path / "reference.db"
    api.scan_repository(repo, reference_db, jobs=1)
    expected = _db_snapshot(reference_db)

    # Cold-start: 4 threads simultaneously racing to create and scan the same DB.
    target_db = tmp_path / "shared" / "scan.db"

    def scan_worker(tid: int) -> str:
        summary = api.scan_repository(
            repo, target_db, incremental=(tid % 2 == 1), jobs=1
        )
        assert summary.failed == []
        return summary.mode

    modes = _run_with_barrier(4, scan_worker, timeout=30.0)
    assert len(modes) == 4
    assert _leftover_tmp_files(target_db) == []
    _check_sqlite_integrity(target_db)
    assert _db_snapshot(target_db) == expected

    # Warm-start: 4 more concurrent incremental rescans on the now-existing DB.
    def inc_worker(_tid: int) -> str:
        summary = api.scan_repository(repo, target_db, incremental=True, jobs=1)
        assert summary.failed == []
        return summary.mode

    inc_modes = _run_with_barrier(4, inc_worker, timeout=30.0)
    assert inc_modes == ["incremental"] * 4
    assert _leftover_tmp_files(target_db) == []
    _check_sqlite_integrity(target_db)
    assert _db_snapshot(target_db) == expected


def test_concurrent_scans_separate_databases_no_cross_contamination(
    tmp_path: Path,
) -> None:
    """Concurrent scans of distinct repos into separate DBs produce isolated goldens."""
    prefixes = ["ALP", "BET", "GAM", "DEL"]
    repos = [_build_small_repo(tmp_path / f"repo_{p}", prefix=p) for p in prefixes]

    # Single-threaded goldens per repo.
    goldens: dict[str, dict[str, Any]] = {}
    for prefix, repo in zip(prefixes, repos, strict=True):
        ref_db = tmp_path / f"ref_{prefix}.db"
        summary = api.scan_repository(repo, ref_db, jobs=1)
        assert summary.failed == []
        goldens[prefix] = _db_snapshot(ref_db)

    parallel_dbs = [tmp_path / f"par_{p}.db" for p in prefixes]

    def worker(tid: int) -> None:
        summary = api.scan_repository(repos[tid], parallel_dbs[tid], jobs=1)
        assert summary.failed == []

    _run_with_barrier(len(prefixes), worker)

    for prefix, db_path in zip(prefixes, parallel_dbs, strict=True):
        _check_sqlite_integrity(db_path)
        assert _leftover_tmp_files(db_path) == []
        snap = _db_snapshot(db_path)
        assert snap == goldens[prefix]
        # Verify no foreign prefix leaked into file names or entry points.
        other_prefixes = [p for p in prefixes if p != prefix]
        for file_row in snap["files"]:
            path_str = str(file_row[0])
            for foreign in other_prefixes:
                assert foreign not in path_str, (
                    f"Foreign prefix {foreign} leaked into {prefix} DB: {path_str}"
                )


def test_concurrent_readers_during_store_results_scan(tmp_path: Path) -> None:
    """Concurrent readonly queries succeed while scan_repository(store_results=True) runs."""
    repo = _build_small_repo(tmp_path / "repo")
    db = tmp_path / "results.db"
    api.scan_repository(repo, db, jobs=1)

    stop = threading.Event()

    def reader(_tid: int) -> int:
        reads = 0
        while not stop.is_set():
            con = api.connect_database(db, readonly=True, timeout=15.0)
            try:
                graph = api.load_graph(con)
                assert len(graph.files) == 9
                api.find_entry_points(graph)
                api.load_relations(con)
            finally:
                con.close()
            reads += 1
        return reads

    with ThreadPoolExecutor(max_workers=3) as executor:
        futs = [executor.submit(reader, i) for i in range(3)]
        try:
            summary = api.scan_repository(
                repo, db, incremental=True, jobs=1, store_results=True
            )
        finally:
            stop.set()
        total_reads = sum(f.result(timeout=FUTURE_TIMEOUT) for f in futs)

    assert summary.failed == []
    assert total_reads >= 3
    assert _leftover_tmp_files(db) == []
    _check_sqlite_integrity(db)


# ---------------------------------------------------------------------------
# Load / scale stress tests & memory/FD teardown checks
# ---------------------------------------------------------------------------


def test_scale_multilanguage_parallel_scan_determinism_and_completeness(
    tmp_path: Path,
) -> None:
    """72-file multi-language repo scanned with parallel workers matches serial identically."""
    repo, expected_files = _build_scale_repo(tmp_path / "scale_repo")
    db_serial = tmp_path / "serial.db"
    db_par_a = tmp_path / "par_a.db"
    db_par_b = tmp_path / "par_b.db"

    fd_before = _open_fd_count()

    s_serial = api.scan_repository(repo, db_serial, jobs=1)
    s_par_a = api.scan_repository(repo, db_par_a, jobs=4)
    s_par_b = api.scan_repository(repo, db_par_b, jobs=4)

    for summary in (s_serial, s_par_a, s_par_b):
        assert summary.failed == []
        assert len(summary.files) == expected_files

    snap_serial = _db_snapshot(db_serial)
    snap_par_a = _db_snapshot(db_par_a)
    snap_par_b = _db_snapshot(db_par_b)

    # Determinism across serial and repeated multi-process parallel runs.
    assert snap_par_a == snap_serial
    assert snap_par_b == snap_serial

    # Completeness across all languages, connections, entry points, and relations.
    languages = {row[1] for row in snap_par_a["files"]}
    assert {"cobol", "jcl", "pl1", "asm", "defs"}.issubset(languages)

    conn_types = {row[3] for row in snap_par_a["connections"]}
    assert {"includes", "calls", "executes"}.issubset(conn_types)

    query_res = _query_all(db_par_a)
    assert query_res["file_count"] == expected_files
    batch_eps = [
        name for kind, name in query_res["entry_points"] if kind == "batch_job"
    ]
    cics_eps = [
        name for kind, name in query_res["entry_points"] if kind == "cics_transaction"
    ]
    assert len(batch_eps) == 12
    assert set(cics_eps) >= {"TR01", "TR02"}
    assert len(query_res["stores"]) > 0
    assert len(query_res["relations"]) > 0

    for db_path in (db_serial, db_par_a, db_par_b):
        _check_sqlite_integrity(db_path)
        assert _leftover_tmp_files(db_path) == []

    gc.collect()
    fd_after = _open_fd_count()
    if fd_before is not None and fd_after is not None:
        assert fd_after <= fd_before, (
            f"Leaked file descriptors after parallel scans: {fd_before} -> {fd_after}"
        )


def test_repeated_scans_memory_and_fd_stability(tmp_path: Path) -> None:
    """Repeated full/incremental scans and queries show bounded memory and zero FD leaks."""
    repo = _build_small_repo(tmp_path / "repo")
    db = tmp_path / "loop.db"

    # Warm up imports, caches, and SQLite.
    api.scan_repository(repo, db, jobs=1)
    _query_all(db)
    gc.collect()

    fd_before = _open_fd_count()
    tracemalloc.start()
    try:
        for i in range(2):
            api.scan_repository(repo, db, incremental=(i % 2 == 1), jobs=1)
            _query_all(db)
        gc.collect()
        mem_steady_start, _ = tracemalloc.get_traced_memory()

        for i in range(6):
            api.scan_repository(repo, db, incremental=(i % 2 == 1), jobs=1)
            _query_all(db)
        gc.collect()
        mem_steady_end, _ = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    retained_growth = mem_steady_end - mem_steady_start
    assert retained_growth < 2 * 1024 * 1024, (
        f"Unexpected retained memory growth across repeated scans: "
        f"{retained_growth / 1024:.1f} KiB"
    )

    fd_after = _open_fd_count()
    if fd_before is not None and fd_after is not None:
        assert fd_after <= fd_before, (
            f"File descriptor leak detected after repeated scans: "
            f"{fd_before} -> {fd_after}"
        )
    assert _leftover_tmp_files(db) == []
    _check_sqlite_integrity(db)
