"""Unit tests for ``PhaseTimer``, ``peak_rss_mb``, ``classify_error``, and renderers."""

from __future__ import annotations

import types
from pathlib import Path

import pytest

from lucille.workspace.bench import metrics
from lucille.workspace.bench.diagnose import classify_error
from lucille.workspace.bench.model import (
    SCHEMA_VERSION,
    BenchReport,
    ColdScanMetrics,
    EnvironmentInfo,
    ErrorBucket,
    EstateSnapshot,
    IncrementalProbe,
    InventorySummary,
    MissingTarget,
    PhaseTimings,
    QueryProbe,
    ResolutionSummary,
)
from lucille.workspace.bench.render import render_report


def test_phase_timer_accumulates_transitions() -> None:
    ticks = iter([0.0, 0.5, 1.0, 2.5, 3.0, 3.25, 3.5])
    seen: list[tuple[str, int, int]] = []
    timer = metrics.PhaseTimer(
        inner=lambda p, d, t: seen.append((p, d, t)), clock=lambda: next(ticks)
    )
    timer("discover", 0, 1)
    timer("read", 1, 2)
    timer("read", 2, 2)
    timer("extract", 1, 2)
    timer("resolve", 0, 1)
    timer("write", 1, 1)
    phases = timer.finish()
    assert phases == PhaseTimings(
        discover=0.5, read=2.0, extract=0.5, resolve=0.25, write=0.25
    )
    assert len(seen) == 6


def test_peak_rss_mb_native_and_fallbacks(monkeypatch: pytest.MonkeyPatch) -> None:
    rss, scope = metrics.peak_rss_mb()
    if rss is not None:
        assert rss > 0
        assert scope in ("process", "process+children")

    monkeypatch.setattr(metrics, "_on_windows", lambda: False)
    fake_resource = types.SimpleNamespace(
        RUSAGE_SELF=0,
        RUSAGE_CHILDREN=1,
        getrusage=lambda who: types.SimpleNamespace(
            ru_maxrss=2048 if who == 0 else 1024
        ),
    )
    monkeypatch.setattr(metrics.importlib, "import_module", lambda name: fake_resource)
    monkeypatch.setattr(metrics, "_on_macos", lambda: False)
    assert metrics.peak_rss_mb() == (3.0, "process+children")

    monkeypatch.setattr(metrics, "_on_macos", lambda: True)
    fake_darwin = types.SimpleNamespace(
        RUSAGE_SELF=0,
        RUSAGE_CHILDREN=1,
        getrusage=lambda who: types.SimpleNamespace(
            ru_maxrss=1024 * 1024 if who == 0 else 0
        ),
    )
    monkeypatch.setattr(metrics.importlib, "import_module", lambda name: fake_darwin)
    assert metrics.peak_rss_mb() == (1.0, "process+children")

    def _fail_import(_name: str) -> object:
        raise ImportError("no resource")

    monkeypatch.setattr(metrics.importlib, "import_module", _fail_import)
    assert metrics.peak_rss_mb() == (None, "unavailable")


def test_classify_error_buckets() -> None:
    assert classify_error(None) == "parse-error"
    assert classify_error("COPY FOOBAR was not expanded") == "missing-copybook"
    assert classify_error("PROC MYPROC not found") == "missing-proc"
    assert classify_error("worker process exited unexpectedly") == "worker-crash"
    assert classify_error("Lossy decode replaced U+FFFD") == "decode-error"
    assert (
        classify_error("JCL syntax error recovery commented out line")
        == "jcl-syntax-recovery"
    )
    assert classify_error("Unexpected token XYZ") == "parse-error"


def test_measure_files_handles_missing_file(tmp_path: Path) -> None:
    from lucille.scan.api import ScannedFile

    record = ScannedFile(
        path="missing/GONE",
        language="cobol",
        kind="program",
        name="GONE",
        sha256="",
        mtime=0.0,
    )
    stats = metrics.measure_files(tmp_path, [record])
    assert stats.extensionless_files == 1
    assert stats.per_file["missing/GONE"] == (0, 0)


def test_render_report_variants_and_invalid_format() -> None:
    report = BenchReport(
        schema_version=SCHEMA_VERSION,
        generated_at="2026-11-26T00:00:00+00:00",
        repo="/tmp/demo",
        redacted=False,
        quick=False,
        environment=EnvironmentInfo("1.0.0", "3.14.0", "Linux x86_64", 8, 8),
        cold_scan=ColdScanMetrics(
            seconds=2.5,
            phases=PhaseTimings(0.1, 0.2, 1.8, 0.2, 0.2),
            files=10,
            lines=1000,
            bytes=40960,
            files_per_sec=4.0,
            lines_per_sec=400.0,
            db_bytes=131072,
            peak_rss_mb=None,
            rss_scope="unavailable",
        ),
        incremental=[IncrementalProbe("noop", 0.05, 10, 0, 0)],
        queries=[
            QueryProbe("program_brief", 0.02, {"file": "A.cbl", "error": "boom"}),
            QueryProbe("custom_probe", 0.01, {"k": "v"}),
        ],
        inventory=InventorySummary(10, 1000, 40960, 0, {}, {"program": 10}, []),
        error_buckets=[ErrorBucket("parse-error", 1, "bad token")],
        resolution=ResolutionSummary({"resolved": 5}, {}, 1, 1, 100.0),
        top_missing=[MissingTarget("copybook", "FOO", 3, 2)],
        snapshot=EstateSnapshot({}, 0, 0, None, [], []),
        recommendations=["Check copybooks."],
        artifacts={"db": "/tmp/bench.db"},
    )
    text = render_report(report, "text")
    assert "error: boom" in text
    assert "k=v" in text
    assert "peak_rss=n/a" in text
    md = render_report(report, "markdown")
    assert "## Recommendations" in md
    assert "| copybook | FOO | 3 | 2 |" in md

    with pytest.raises(ValueError, match="unsupported bench format"):
        render_report(report, "xml")
