"""Privacy redaction tests for ``lucille bench --redact``."""

from __future__ import annotations

from pathlib import Path

from lucille.workspace.bench import BenchOptions, run_benchmark
from lucille.workspace.bench.render import render_report


def test_redact_strips_all_canary_identifiers_across_formats(tmp_path: Path) -> None:
    repo = tmp_path / "SECRETCORP_REPO"
    (repo / "copy").mkdir(parents=True)
    (repo / "src").mkdir()
    (repo / "defs").mkdir()
    (repo / "jcl").mkdir()

    (repo / "copy" / "SECRETREC.cpy").write_text(
        "       01 SECRET-REC.\n          05 SECRET-AMT PIC 9(5).\n",
        encoding="utf-8",
    )
    (repo / "src" / "SECRETPAY99.cbl").write_text(
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. SECRETPAY99.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        "       COPY SECRETREC.\n"
        "       01 WS-X PIC 9 VALUE 0.\n"
        "       PROCEDURE DIVISION.\n"
        "       9999-SECRET-TAX-CALC.\n"
        "           IF WS-X = 1\n"
        "               DISPLAY 'A'\n"
        "           END-IF\n"
        "           IF WS-X = 2\n"
        "               DISPLAY 'B'\n"
        "           END-IF\n"
        "           STOP RUN.\n",
        encoding="utf-8",
    )
    (repo / "src" / "SECRETERR.cbl").write_text(
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. SECRETERR.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        "       COPY SECRETMISSCPY.\n"
        "       PROCEDURE DIVISION.\n"
        "       ERR-PARA.\n"
        "           STOP RUN.\n",
        encoding="utf-8",
    )
    (repo / "jcl" / "SECRETJOB.jcl").write_text(
        "//SECRETJOB JOB (ACCT),'TEST'\n"
        "//S1        EXEC PGM=SECRETPAY99\n"
        "//S2        EXEC SECRETMISSPROC\n",
        encoding="utf-8",
    )
    (repo / "defs" / "SECRETCST.csd").write_text(
        "DEFINE TRANSACTION(SECR) GROUP(SECGRP) PROGRAM(SECRETPAY99)\n",
        encoding="utf-8",
    )

    keep_db = tmp_path / "secret-kept.db"
    fp_dir = tmp_path / "secret-fp"
    report = run_benchmark(
        BenchOptions(
            repo=repo,
            jobs=1,
            redact=True,
            keep_db=keep_db,
            floorplan_dir=fp_dir,
            no_progress=True,
        )
    )

    assert report.redacted is True
    assert report.repo == "[REDACTED]"
    assert report.artifacts == {"db": "[REDACTED]", "floorplan": "[REDACTED]"}
    assert all(bucket.sample is None for bucket in report.error_buckets)
    assert report.snapshot.top_shared_copybooks
    assert report.snapshot.top_complex_programs

    canaries = (
        "secretcorp_repo",
        "secretpay99",
        "secretrec",
        "secretmisscpy",
        "secretmissproc",
        "9999-secret-tax-calc",
        "secretcst",
        "secreterr",
        "secretjob",
        "secret-kept",
        "secret-fp",
    )
    for fmt in ("text", "markdown", "json"):
        rendered = render_report(report, fmt).lower()
        for canary in canaries:
            assert canary not in rendered, f"canary {canary!r} leaked in {fmt}"
