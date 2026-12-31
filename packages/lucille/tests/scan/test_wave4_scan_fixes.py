"""Regression tests for Wave-4 deep scan, incremental, lineage, metrics, and testdata fixes.

Covers all 10 verified Wave-4 bugs:
1. ``cobol._facts_cache.directory_stamps`` per-entry ``OSError`` guard for symlink loops.
2. ``scan.context._files_in`` / ``_subdirs`` per-entry ``OSError`` guard for symlink loops.
3. ``scan.runner._copybook_dirs`` configured ``[cobol.project] copybook_path`` priority
   for COBOL extraction and incremental shadowing.
4. Free-format copybook handling (``source_format = "free"``) across nested ``COPY``
   includes, incremental invalidation, and ``field_metrics``.
5. ``scan.map_cli._up_to_date`` / ``_refresh`` refreshing a ``--no-results`` default DB
   when COBOL programs exist and stored results are required.
6. ``scan.testdata.build.generate`` rejecting 0-length / fieldless records into
   ``not_generated`` instead of writing 0-byte files and ``lrecl=0``.
7. ``scan.metrics._dataset_rows`` keying ``jobs[dataset]`` by ``(file_id, str(job))``
   so multi-job JCL files count distinct jobs accurately.
8. ``scan.call_tree`` walking self-recursive calls as ``seen=True`` with ``path`` and
   excluding the root from ``CallTree.summary()`` while keeping in-stream PROCs as leaves.
9. ``scan.relations._build_transactions`` including IMS sysgen ``ims_transaction`` rows
   for online metadata and transitive callee lineage.
10. ``scan.relations`` clearing ``&&TEMP`` origins when deleted with
    ``DISP=(OLD|SHR|MOD,DELETE)`` (including ``IEFBR14`` and branch-aware ``IF`` steps).
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from lucille.scan import (
    api as scan_api,
)
from lucille.scan import (
    call_tree,
    context,
    map_cli,
    measures,
    runner,
)
from lucille.scan.testdata import build as testdata_build
from lucille.scan.testdata import plan as testdata_plan


def _write(root: Path, rel: str, text: str) -> Path:
    target = root / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")
    return target


def _query(db: Path, sql: str, params: tuple[Any, ...] = ()) -> list[tuple[Any, ...]]:
    con = sqlite3.connect(db)
    try:
        return con.execute(sql, params).fetchall()
    finally:
        con.close()


def test_extract_version_bumped_for_wave4() -> None:
    assert runner.EXTRACT_VERSION >= 36


# -- 1. directory_stamps symlink loop guard -----------------------------------


def test_scan_results_fill_survives_symlink_loop_in_copybook_dir(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    _write(repo, "cpy/REC.cpy", "       01  REC-A PIC X(5).\n")
    _write(repo, "cpy/LIB1/SUB.cpy", "       01  SUB-A PIC X(3).\n")
    (repo / "cpy" / "broken_link").symlink_to(repo / "cpy" / "broken_link")
    _write(
        repo,
        "PROG.cbl",
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. PROG.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        "       COPY REC.\n"
        "       COPY SUB OF LIB1.\n"
        "       PROCEDURE DIVISION.\n"
        "           STOP RUN.\n",
    )
    db = tmp_path / "scan.db"
    summary = scan_api.scan_repository(repo, db, store_results=True, jobs=1)
    assert not (summary.results or {}).get("error")
    assert sorted(_query(db, "SELECT name FROM data_items")) == [
        ("REC-A",),
        ("SUB-A",),
    ]


# -- 2. context._files_in / _subdirs symlink loop guard -----------------------


def test_context_files_in_and_subdirs_keep_valid_entries_beside_symlink_loop(
    tmp_path: Path,
) -> None:
    cpy = tmp_path / "cpy"
    sub = cpy / "LIBA"
    sub.mkdir(parents=True)
    rec = cpy / "REC.cpy"
    rec.write_text("           CALL 'SUB1'.\n", encoding="utf-8")
    loop = cpy / "zz_loop"
    loop.symlink_to(loop)

    assert str(rec) in context._files_in(cpy)
    assert str(sub) in context._subdirs(cpy)


def test_incremental_rescan_tracks_copybook_beside_symlink_loop(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    _write(repo, "cpy/REC.cpy", "           CALL 'SUB1'.\n")
    (repo / "cpy" / "zz_loop").symlink_to(repo / "cpy" / "zz_loop")
    _write(
        repo,
        "PROG.cbl",
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. PROG.\n"
        "       PROCEDURE DIVISION.\n"
        "       COPY REC.\n"
        "           STOP RUN.\n",
    )
    db = tmp_path / "scan.db"
    scan_api.scan_repository(repo, db, store_results=False, jobs=1)
    assert _query(db, "SELECT target_name FROM connections WHERE type='calls'") == [
        ("SUB1",)
    ]

    _write(repo, "cpy/REC.cpy", "           CALL 'SUB2'.\n")
    scan_api.scan_repository(repo, db, incremental=True, store_results=False, jobs=1)
    assert _query(db, "SELECT target_name FROM connections WHERE type='calls'") == [
        ("SUB2",)
    ]


# -- 3. Configured copybook_path priority in extraction & incremental ---------


def test_configured_copybook_path_priority_for_extraction_and_incremental(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    _write(
        repo,
        "lucille.toml",
        '[cobol.project]\ncopybook_path = ["lib_b", "app/lib_a"]\n',
    )
    _write(repo, "app/lib_a/PROC1.cpy", "           CALL 'CALLEE-A'.\n")
    _write(repo, "lib_b/PROC1.cpy", "           CALL 'CALLEE-B1'.\n")
    _write(
        repo,
        "app/PROG.cbl",
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. PROG.\n"
        "       PROCEDURE DIVISION.\n"
        "           COPY PROC1.\n"
        "           STOP RUN.\n",
    )
    db = tmp_path / "scan.db"
    scan_api.scan_repository(repo, db, store_results=False, jobs=1)
    assert _query(
        db,
        "SELECT f.path FROM connections c JOIN files f ON f.id=c.target_file_id"
        " WHERE c.type='includes'",
    ) == [("lib_b/PROC1.cpy",)]
    assert _query(db, "SELECT target_name FROM connections WHERE type='calls'") == [
        ("CALLEE-B1",)
    ]

    _write(repo, "lib_b/PROC1.cpy", "           CALL 'CALLEE-B2'.\n")
    scan_api.scan_repository(repo, db, incremental=True, store_results=False, jobs=1)
    assert _query(db, "SELECT target_name FROM connections WHERE type='calls'") == [
        ("CALLEE-B2",)
    ]


# -- 4. Free-format copybook includes, incremental, and field_metrics ---------


def test_free_format_copybook_fields_and_comments() -> None:
    text = (
        "*> free comment\n"
        "01     CUST-REC.\n"
        "05     CUST-ID PIC 9(5).\n"
        "05     CUST-NAME PIC X(20).\n"
    )
    fields = measures.copybook_fields(text, free_form=True)
    assert [f[0] for f in fields] == ["CUST-REC", "CUST-ID", "CUST-NAME"]


def test_free_format_copybook_nested_includes_fields_and_incremental(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    _write(repo, "lucille.toml", '[cobol.project]\nsource_format = "free"\n')
    _write(repo, "cpy/INNER.cpy", "CALL 'SUB1'.\n")
    _write(repo, "cpy/OUTER.cpy", "COPY INNER.\n")
    _write(repo, "cpy/DATA.cpy", "01     CUST-REC.\n05     CUST-ID PIC 9(5).\n")
    _write(
        repo,
        "PROG.cbl",
        "IDENTIFICATION DIVISION.\n"
        "PROGRAM-ID. PROG.\n"
        "DATA DIVISION.\n"
        "WORKING-STORAGE SECTION.\n"
        "COPY DATA.\n"
        "PROCEDURE DIVISION.\n"
        "COPY OUTER.\n"
        "STOP RUN.\n",
    )
    db = tmp_path / "scan.db"
    scan_api.scan_repository(repo, db, store_results=False, jobs=1)

    includes = set(
        _query(
            db, "SELECT source_name, target_name FROM connections WHERE type='includes'"
        )
    )
    assert ("OUTER", "INNER") in includes
    unused_cpy = [
        r[0] for r in _query(db, "SELECT name FROM unused_code WHERE kind='copybook'")
    ]
    assert "INNER" not in unused_cpy
    data_fields = [
        r[0]
        for r in _query(db, "SELECT field FROM field_metrics WHERE copybook='DATA'")
    ]
    assert "CUST-ID" in data_fields

    _write(repo, "cpy/INNER.cpy", "CALL 'SUB2'.\n")
    scan_api.scan_repository(repo, db, incremental=True, store_results=False, jobs=1)
    assert _query(db, "SELECT target_name FROM connections WHERE type='calls'") == [
        ("SUB2",)
    ]


# -- 5. _up_to_date / _refresh on --no-results DB -----------------------------


def test_refresh_populates_missing_results_after_no_results_scan(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    _write(
        repo,
        "PROG.cbl",
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. PROG.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        "       01  WS-X PIC X(5).\n"
        "       PROCEDURE DIVISION.\n"
        "           STOP RUN.\n",
    )
    db = repo / ".lucille" / "lucille-connections.db"
    scan_api.scan_repository(repo, db, store_results=False, jobs=1)

    assert map_cli._up_to_date(db, repo) is True
    assert map_cli._up_to_date(db, repo, require_results=True) is False
    assert _query(db, "SELECT name FROM data_items") == []

    assert map_cli._refresh(db) is None
    assert map_cli._up_to_date(db, repo, require_results=True) is True
    assert _query(db, "SELECT name FROM data_items") == [("WS-X",)]


def test_up_to_date_require_results_true_for_jcl_only_repo(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _write(repo, "JOB1.jcl", "//JOB1     JOB CLASS=A\n//S1       EXEC PGM=IEFBR14\n")
    db = repo / ".lucille" / "lucille-connections.db"
    scan_api.scan_repository(repo, db, store_results=False, jobs=1)

    # No COBOL programs in the repo -> no results needed even with require_results=True.
    assert map_cli._up_to_date(db, repo, require_results=True) is True


# -- 6. testdata rejects 0-length / fieldless layouts -------------------------


def test_testdata_skips_zero_length_layout_for_missing_copybook(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    _write(
        repo,
        "MISS.cbl",
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. MISS.\n"
        "       ENVIRONMENT DIVISION.\n"
        "       INPUT-OUTPUT SECTION.\n"
        "       FILE-CONTROL.\n"
        "           SELECT F3 ASSIGN TO F3DD.\n"
        "       DATA DIVISION.\n"
        "       FILE SECTION.\n"
        "       FD  F3.\n"
        "       01  F3-REC.\n"
        "           COPY MISSINGCPY.\n"
        "       PROCEDURE DIVISION.\n"
        "           OPEN INPUT F3.\n"
        "           READ F3.\n"
        "           CLOSE F3.\n"
        "           STOP RUN.\n",
    )
    _write(
        repo,
        "JOB1.jcl",
        "//JOB1     JOB CLASS=A\n"
        "//S1       EXEC PGM=MISS\n"
        "//F3DD     DD DSN=PROD.MISS,DISP=SHR\n",
    )
    db = tmp_path / "scan.db"
    scan_api.scan_repository(repo, db, store_results=True, jobs=1)

    con = sqlite3.connect(db)
    try:
        plan = testdata_plan.load(con, repo)
    finally:
        con.close()

    assert [layout.dataset for layout in plan.layouts] == ["PROD.MISS"]
    with pytest.raises(testdata_build.MockDataError, match="no fields"):
        testdata_build.generate(plan.layouts[0], repo, rows=5, seed=1)

    result = testdata_build.build(plan, rows=5, seed=1)
    assert result.tables == []
    assert [ds for ds, _ in plan.skipped] == ["PROD.MISS"]


# -- 7. Multi-job JCL dataset_metrics job count -------------------------------


def test_dataset_metrics_counts_distinct_jobs_in_multijob_jcl(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _write(
        repo,
        "MULTI.jcl",
        "//JOB1     JOB CLASS=A\n"
        "//STEP1    EXEC PGM=IEBGENER\n"
        "//SYSUT1   DD DSN=PROD.SHARED,DISP=SHR\n"
        "//SYSUT2   DD DSN=PROD.OUT1,DISP=(NEW,CATLG)\n"
        "//JOB2     JOB CLASS=A\n"
        "//STEP1    EXEC PGM=IEBGENER\n"
        "//SYSUT1   DD DSN=PROD.SHARED,DISP=SHR\n"
        "//SYSUT2   DD DSN=PROD.OUT2,DISP=(NEW,CATLG)\n",
    )
    db = tmp_path / "scan.db"
    scan_api.scan_repository(repo, db, store_results=False, jobs=1)

    rows = _query(
        db,
        "SELECT jobs, read_steps, write_steps FROM dataset_metrics"
        " WHERE name = 'PROD.SHARED'",
    )
    assert rows == [(2, 2, 0)]


# -- 8. Call tree self-recursion ----------------------------------------------


def test_call_tree_self_recursion_marks_seen_and_excludes_root_from_summary(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    _write(
        repo,
        "SELFREC.cbl",
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. SELFREC RECURSIVE.\n"
        "       PROCEDURE DIVISION.\n"
        "           CALL 'SELFREC'.\n"
        "           STOP RUN.\n",
    )
    db = tmp_path / "scan.db"
    scan_api.scan_repository(repo, db, store_results=False, jobs=1)

    con = sqlite3.connect(db)
    try:
        graph = scan_api.load_graph(con)
    finally:
        con.close()
    [f] = [file for file in graph.files.values() if file.name == "SELFREC"]
    entry = scan_api.EntryPoint("program", "SELFREC", f.id, f.path, ["SELFREC"])
    tree = call_tree.build_tree(graph, entry)

    assert len(tree.root.children) == 1
    child = tree.root.children[0]
    assert child.seen is True
    assert child.path == "SELFREC.cbl"
    assert child.file_id == f.id
    assert "SELFREC" not in tree.summary().get("programs", [])


# -- 9. IMS sysgen transactions in data_relations -----------------------------


def test_relations_includes_ims_sysgen_transactions_for_online_lineage(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    _write(
        repo,
        "SYSGEN.gen",
        "         APPLCTN PSB=IMSPGM,PGMTYPE=TP\n         TRANSACT CODE=TX01\n",
    )
    _write(
        repo,
        "ROUTER.cbl",
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. ROUTER.\n"
        "       PROCEDURE DIVISION.\n"
        "           CALL 'IMSPGM'.\n"
        "           STOP RUN.\n",
    )
    _write(
        repo,
        "IMSPGM.cbl",
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. IMSPGM.\n"
        "       PROCEDURE DIVISION.\n"
        "           EXEC SQL SELECT A INTO :B FROM TBL_IN END-EXEC.\n"
        "           CALL 'IMSSUB'.\n"
        "           STOP RUN.\n",
    )
    _write(
        repo,
        "IMSSUB.cbl",
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. IMSSUB.\n"
        "       PROCEDURE DIVISION.\n"
        "           EXEC SQL INSERT INTO TBL_OUT VALUES (1) END-EXEC.\n"
        "           STOP RUN.\n",
    )
    db = tmp_path / "scan.db"
    scan_api.scan_repository(repo, db, store_results=False, jobs=1)

    rows = _query(
        db,
        "SELECT source_name, target_name, detail_json FROM data_relations"
        " WHERE program = 'IMSPGM'",
    )
    assert len(rows) == 1
    src, dst, raw_detail = rows[0]
    detail = json.loads(raw_detail)
    assert (src, dst) == ("TBL_IN", "TBL_OUT")
    assert detail.get("online") is True
    assert detail.get("transactions") == ["TX01"]


# -- 10. Temporary dataset DELETE clearing in data_relations ------------------


@pytest.mark.parametrize(
    "delete_disp",
    ["(OLD,DELETE)", "(SHR,DELETE)", "(MOD,DELETE)"],
)
def test_relations_temp_dataset_delete_clears_origins_before_later_mod(
    tmp_path: Path, delete_disp: str
) -> None:
    repo = tmp_path / "repo"
    if delete_disp == "(MOD,DELETE)":
        step2 = (
            "//S2       EXEC PGM=IEFBR14\n"
            f"//DELDD    DD DSN=&&TEMP,DISP={delete_disp}\n"
        )
    else:
        step2 = (
            "//S2       EXEC PGM=IEBGENER\n"
            f"//SYSUT1   DD DSN=&&TEMP,DISP={delete_disp}\n"
            "//SYSUT2   DD DSN=PROD.OUT1,DISP=(NEW,CATLG)\n"
        )
    _write(
        repo,
        "JOB1.jcl",
        "//JOB1     JOB CLASS=A\n"
        "//S1       EXEC PGM=IEBGENER\n"
        "//SYSUT1   DD DSN=PROD.A,DISP=SHR\n"
        "//SYSUT2   DD DSN=&&TEMP,DISP=(NEW,PASS)\n"
        + step2
        + "//S3       EXEC PGM=IEBGENER\n"
        "//SYSUT1   DD DSN=PROD.B,DISP=SHR\n"
        "//SYSUT2   DD DSN=&&TEMP,DISP=(MOD,PASS)\n"
        "//S4       EXEC PGM=IEBGENER\n"
        "//SYSUT1   DD DSN=&&TEMP,DISP=(OLD,DELETE)\n"
        "//SYSUT2   DD DSN=PROD.OUT2,DISP=(NEW,CATLG)\n",
    )
    db = tmp_path / "scan.db"
    scan_api.scan_repository(repo, db, store_results=False, jobs=1)

    edges = set(_query(db, "SELECT source_name, target_name, step FROM data_relations"))
    assert ("PROD.B", "PROD.OUT2", "S4") in edges
    assert ("PROD.A", "PROD.OUT2", "S4") not in edges
    if delete_disp != "(MOD,DELETE)":
        assert ("PROD.A", "PROD.OUT1", "S2") in edges


def test_relations_conditional_temp_delete_keeps_unconditional_origin(
    tmp_path: Path,
) -> None:
    """An IF-gated DELETE step may not run, so an unconditional prior origin stays."""
    repo = tmp_path / "repo"
    _write(
        repo,
        "JOBIF.jcl",
        "//JOBIF    JOB CLASS=A\n"
        "//S1       EXEC PGM=IEBGENER\n"
        "//SYSUT1   DD DSN=PROD.A,DISP=SHR\n"
        "//SYSUT2   DD DSN=&&TEMP,DISP=(NEW,PASS)\n"
        "//IF1      IF (S1.RC = 0) THEN\n"
        "//S2       EXEC PGM=IEFBR14\n"
        "//DELDD    DD DSN=&&TEMP,DISP=(OLD,DELETE)\n"
        "//         ENDIF\n"
        "//S3       EXEC PGM=IEBGENER\n"
        "//SYSUT1   DD DSN=PROD.B,DISP=SHR\n"
        "//SYSUT2   DD DSN=&&TEMP,DISP=(MOD,PASS)\n"
        "//S4       EXEC PGM=IEBGENER\n"
        "//SYSUT1   DD DSN=&&TEMP,DISP=(OLD,DELETE)\n"
        "//SYSUT2   DD DSN=PROD.OUT2,DISP=(NEW,CATLG)\n",
    )
    db = tmp_path / "scan.db"
    scan_api.scan_repository(repo, db, store_results=False, jobs=1)

    edges = set(_query(db, "SELECT source_name, target_name, step FROM data_relations"))
    assert ("PROD.A", "PROD.OUT2", "S4") in edges
    assert ("PROD.B", "PROD.OUT2", "S4") in edges
