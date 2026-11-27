"""Privacy-safe redaction for sharing ``lucille bench`` scorecards."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from lucille.workspace.bench.diagnose import build_recommendations
from lucille.workspace.bench.model import (
    BenchReport,
    ErrorBucket,
    EstateSnapshot,
    MissingTarget,
    QueryProbe,
)

_KIND_PREFIX = {
    "copybook": "COPYBOOK",
    "program": "PROGRAM",
    "proc": "PROC",
    "exec": "EXEC",
    "job": "JOB",
    "include": "INCLUDE",
    "entry_point": "ENTRY",
    "paragraph": "PARA",
    "file": "FILE",
}

_IDENTIFIER_KEYS = frozenset(
    {"entry_point", "program", "copybook", "target", "path", "file"}
)


class _Anonymizer:
    """Deterministic per-kind token allocator (``PROGRAM_001``, ...)."""

    def __init__(self) -> None:
        self._maps: dict[str, dict[str, str]] = {}

    def alias(self, kind: str, value: str) -> str:
        prefix = _KIND_PREFIX.get(kind, "TARGET")
        table = self._maps.setdefault(prefix, {})
        token = table.get(value)
        if token is None:
            token = f"{prefix}_{len(table) + 1:03d}"
            table[value] = token
        return token


def _redact_query_detail(detail: dict[str, Any], anon: _Anonymizer) -> dict[str, Any]:
    cleaned: dict[str, Any] = {}
    for key, value in detail.items():
        if key == "error":
            cleaned[key] = "<redacted>"
        elif key in _IDENTIFIER_KEYS and isinstance(value, str):
            kind = "file" if key in ("path", "file") else key
            cleaned[key] = anon.alias(kind, value)
        else:
            cleaned[key] = value
    return cleaned


def redact_report(report: BenchReport) -> BenchReport:
    """Return a copy of *report* with all paths, symbols, and samples anonymized."""
    anon = _Anonymizer()

    incremental = [
        replace(
            probe,
            target=(None if probe.target is None else anon.alias("file", probe.target)),
        )
        for probe in report.incremental
    ]

    queries = [
        QueryProbe(
            name=probe.name,
            seconds=probe.seconds,
            detail=_redact_query_detail(probe.detail, anon),
        )
        for probe in report.queries
    ]

    top_missing = [
        MissingTarget(
            target_kind=item.target_kind,
            target_name=anon.alias(item.target_kind, item.target_name),
            references=item.references,
            files=item.files,
        )
        for item in report.top_missing
    ]

    error_buckets = [
        ErrorBucket(category=bucket.category, count=bucket.count, sample=None)
        for bucket in report.error_buckets
    ]

    shared_copybooks = [
        {
            "name": anon.alias("copybook", str(item["name"])),
            "path": anon.alias("file", str(item["path"])),
            "used_by": item["used_by"],
        }
        for item in report.snapshot.top_shared_copybooks
    ]

    complex_programs = [
        {
            "name": anon.alias("program", str(item["name"])),
            "path": anon.alias("file", str(item["path"])),
            "max_complexity": item["max_complexity"],
            "total_complexity": item["total_complexity"],
            "paragraphs": item["paragraphs"],
            "worst_paragraph": (
                anon.alias("paragraph", str(item["worst_paragraph"]))
                if item.get("worst_paragraph")
                else ""
            ),
        }
        for item in report.snapshot.top_complex_programs
    ]

    snapshot = EstateSnapshot(
        entry_points=dict(report.snapshot.entry_points),
        total_entry_points=report.snapshot.total_entry_points,
        business_rules_total=report.snapshot.business_rules_total,
        unreached_programs=report.snapshot.unreached_programs,
        top_shared_copybooks=shared_copybooks,
        top_complex_programs=complex_programs,
    )

    recommendations = build_recommendations(
        report.inventory,
        report.resolution,
        top_missing,
        error_buckets,
        redacted=True,
    )

    return replace(
        report,
        repo="[REDACTED]",
        redacted=True,
        incremental=incremental,
        queries=queries,
        error_buckets=error_buckets,
        top_missing=top_missing,
        snapshot=snapshot,
        recommendations=recommendations,
        artifacts=dict.fromkeys(report.artifacts, "[REDACTED]"),
    )
