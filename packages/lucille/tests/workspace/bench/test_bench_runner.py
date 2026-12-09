"""End-to-end runner tests for ``lu bench``."""

from __future__ import annotations

import hashlib
import sqlite3
from pathlib import Path

from lucille.workspace.bench import SCHEMA_VERSION, BenchOptions, run_benchmark


def _cobol_program(
    program_id: str,
    *,
    copies: tuple[str, ...],
    extra_body: str = "",
) -> str:
    copy_lines = "\n".join(f"       COPY {name}." for name in copies)
    return (
        "       IDENTIFICATION DIVISION.\n"
        f"       PROGRAM-ID. {program_id}.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        f"{copy_lines}\n"
        "       01 WS-FLAG PIC 9 VALUE 0.\n"
        "       01 WS-AMT  PIC 9(5) VALUE 10.\n"
        "       01 WS-MSG  PIC X(30) VALUE SPACES.\n"
        "       PROCEDURE DIVISION.\n"
        "       MAIN-PARA.\n"
        "           IF WS-FLAG = 1\n"
        "               COMPUTE WS-AMT = WS-AMT + 100\n"
        "           ELSE\n"
        "               MOVE 'INVALID INPUT VALUE' TO WS-MSG\n"
        "           END-IF\n"
        f"{extra_body}"
        "           GOBACK.\n"
    )


def _snapshot_tree(root: Path) -> dict[str, tuple[str, int, int]]:
    snap: dict[str, tuple[str, int, int]] = {}
    for path in sorted(root.rglob("*")):
        if path.is_file():
            st = path.stat()
            sha = hashlib.sha256(path.read_bytes()).hexdigest()
            snap[path.relative_to(root).as_posix()] = (sha, st.st_mtime_ns, st.st_size)
    return snap


def _build_mixed_estate(repo: Path) -> None:
    (repo / "copy").mkdir(parents=True)
    (repo / "src").mkdir()
    (repo / "jcl").mkdir()
    (repo / "pl1").mkdir()
    (repo / "asm").mkdir()
    (repo / "defs").mkdir()
    (repo / "pds").mkdir()

    (repo / "copy" / "CUSTCOPY.cpy").write_text(
        "       01 CUST-REC.\n          05 CUST-ID PIC 9(6).\n",
        encoding="utf-8",
    )
    (repo / "copy" / "NESTCOPY.cpy").write_text(
        "       COPY CUSTCOPY.\n       01 NEST-FLAG PIC X.\n",
        encoding="utf-8",
    )
    (repo / "src" / "PROG1.cbl").write_text(
        _cobol_program(
            "PROG1",
            copies=("CUSTCOPY",),
            extra_body="           CALL 'PAYDRV'.\n",
        ),
        encoding="utf-8",
    )
    (repo / "src" / "PROG2.cbl").write_text(
        _cobol_program("PROG2", copies=("CUSTCOPY",)),
        encoding="utf-8",
    )
    (repo / "src" / "PROG3.cbl").write_text(
        _cobol_program("PROG3", copies=("CUSTCOPY",)),
        encoding="utf-8",
    )
    (repo / "src" / "PROG4.cbl").write_text(
        _cobol_program("PROG4", copies=("NESTCOPY",)),
        encoding="utf-8",
    )
    (repo / "src" / "PROG5.cbl").write_text(
        _cobol_program("PROG5", copies=("CUSTCOPY", "MISSINGCPY")),
        encoding="utf-8",
    )
    # Unseparated 80-column EBCDIC binary member.
    ebcdic_src = _cobol_program("EBCDICPG", copies=("CUSTCOPY",))
    cards = "".join(line.ljust(80)[:80] for line in ebcdic_src.splitlines())
    (repo / "src" / "EBCDICPG.cbl").write_bytes(cards.encode("cp037"))

    # Extensionless PDS member.
    (repo / "pds" / "EXTLESS").write_text(
        _cobol_program("EXTLESS", copies=("CUSTCOPY",)),
        encoding="utf-8",
    )

    (repo / "jcl" / "MAINJOB.jcl").write_text(
        "//MAINJOB  JOB (ACCT),'BENCH'\n"
        "//STEP1    EXEC PGM=PROG1\n"
        "//IN       DD  DSN=PROD.CUST.MASTER,DISP=SHR\n"
        "//STEP2    EXEC MISSINGPROC\n",
        encoding="utf-8",
    )
    (repo / "pl1" / "PAYDRV.pli").write_text(
        "PAYDRV: PROC OPTIONS(MAIN);\n  CALL DATERTN;\nEND PAYDRV;\n",
        encoding="utf-8",
    )
    (repo / "asm" / "DATERTN.asm").write_text(
        "DATERTN  CSECT\n         BR    14\n         END\n",
        encoding="utf-8",
    )
    (repo / "defs" / "BANK.csd").write_text(
        "DEFINE TRANSACTION(ACCT) GROUP(BANKGRP) PROGRAM(PROG1)\n",
        encoding="utf-8",
    )


def test_full_benchmark_is_read_only_and_covers_all_stages(tmp_path: Path) -> None:
    repo = tmp_path / "estate"
    _build_mixed_estate(repo)
    before = _snapshot_tree(repo)

    keep_db = tmp_path / "out" / "kept.db"
    fp_dir = tmp_path / "out" / "fp"
    report = run_benchmark(
        BenchOptions(
            repo=repo,
            jobs=1,
            keep_db=keep_db,
            floorplan_dir=fp_dir,
            no_progress=True,
        )
    )

    # Strictly read-only on <repo>.
    assert _snapshot_tree(repo) == before
    assert not (repo / ".lucille" / "floorplan").exists()

    assert report.schema_version == SCHEMA_VERSION
    assert report.redacted is False
    assert report.quick is False
    assert report.cold_scan.files >= 11
    assert report.cold_scan.lines > 0
    assert report.cold_scan.bytes > 0
    assert report.cold_scan.db_bytes > 0
    assert report.cold_scan.files_per_sec > 0
    assert report.cold_scan.phases.extract >= 0.0

    inc = {p.kind: p for p in report.incremental}
    assert inc["noop"].extracted == 0
    assert inc["noop"].reused == report.cold_scan.files
    assert inc["single_program"].extracted == 1
    assert inc["hot_copybook"].extracted >= 4

    queries = {q.name: q for q in report.queries}
    assert {
        "entry_points",
        "call_tree",
        "program_brief",
        "impact_of_change",
        "floorplan_build",
    } <= set(queries)
    assert queries["entry_points"].detail["count"] >= 2
    assert queries["call_tree"].detail["nodes"] >= 1
    assert queries["floorplan_build"].detail["html_bytes"] > 0

    langs = {lh.language: lh for lh in report.inventory.by_language}
    assert {"cobol", "jcl", "pl1", "asm", "defs"} <= set(langs)
    assert report.inventory.extensionless_files >= 1
    assert "cp037" in report.inventory.encodings

    missing = {(m.target_kind, m.target_name) for m in report.top_missing}
    assert ("copybook", "MISSINGCPY") in missing
    assert ("proc", "MISSINGPROC") in missing

    assert report.snapshot.total_entry_points >= 2
    assert report.snapshot.business_rules_total >= 1
    assert report.snapshot.top_shared_copybooks[0]["name"] == "CUSTCOPY"
    assert report.snapshot.top_complex_programs

    assert (fp_dir / "index.html").is_file()
    assert (fp_dir / "graph.json").is_file()
    assert keep_db.is_file()
    assert report.artifacts["db"] == str(keep_db)
    assert report.artifacts["floorplan"] == str(fp_dir / "index.html")

    # Verify the copied DB has no leftover bench-invalidated markers.
    con = sqlite3.connect(keep_db)
    try:
        stale = con.execute(
            "SELECT COUNT(*) FROM files "
            "WHERE sha256 = 'bench-invalidated' OR context = 'bench-invalidated'"
        ).fetchone()[0]
        assert stale == 0
    finally:
        con.close()


def test_quick_mode_skips_heavy_probes(tmp_path: Path) -> None:
    repo = tmp_path / "estate"
    _build_mixed_estate(repo)
    report = run_benchmark(
        BenchOptions(repo=repo, jobs=1, quick=True, no_progress=True)
    )
    assert report.quick is True
    names = {q.name for q in report.queries}
    assert "entry_points" in names
    assert "call_tree" in names
    assert "program_brief" not in names
    assert "impact_of_change" not in names
    assert "floorplan_build" not in names
