"""Data model for ``lucille bench`` self-benchmark reports."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

#: Bumped whenever the JSON schema of :class:`BenchReport` changes incompatibly.
SCHEMA_VERSION = 1


@dataclass(frozen=True)
class BenchOptions:
    """Configuration for one ``lucille bench`` run."""

    repo: Path
    jobs: int | None = None
    suffix_only: bool = False
    quick: bool = False
    redact: bool = False
    keep_db: Path | None = None
    floorplan_dir: Path | None = None
    no_progress: bool = False


@dataclass(frozen=True)
class EnvironmentInfo:
    """Host and toolchain metadata recorded beside benchmark timings."""

    lucille_version: str
    python_version: str
    platform: str
    cpu_count: int
    jobs_used: int


@dataclass(frozen=True)
class PhaseTimings:
    """Seconds spent in each phase of the cold scan."""

    discover: float
    read: float
    extract: float
    resolve: float
    write: float


@dataclass(frozen=True)
class ColdScanMetrics:
    """Throughput, memory, and database footprint of a cold full scan."""

    seconds: float
    phases: PhaseTimings
    files: int
    lines: int
    bytes: int
    files_per_sec: float
    lines_per_sec: float
    db_bytes: int
    peak_rss_mb: float | None
    rss_scope: str


@dataclass(frozen=True)
class IncrementalProbe:
    """Timing and reuse counts for one ``--incremental`` probe."""

    kind: str
    seconds: float
    reused: int
    extracted: int
    deleted: int
    target: str | None = None
    affected_count: int = 0


@dataclass(frozen=True)
class QueryProbe:
    """Latency and summary metrics for one interactive query or map build."""

    name: str
    seconds: float
    detail: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class LanguageHealth:
    """Per-language volume and parse-status breakdown."""

    language: str
    files: int
    lines: int
    bytes: int
    ok: int
    partial: int
    error: int
    not_parsed: int
    clean_pct: float


@dataclass(frozen=True)
class ErrorBucket:
    """Count and representative sample for one diagnostic category."""

    category: str
    count: int
    sample: str | None = None


@dataclass(frozen=True)
class ResolutionSummary:
    """Cross-file reference resolution counts and ambiguity rates."""

    by_resolution: dict[str, int]
    by_type: dict[str, dict[str, int]]
    ambiguous_count: int
    tie_count: int
    resolved_pct: float


@dataclass(frozen=True)
class MissingTarget:
    """An unresolved dependency target ranked by reference impact."""

    target_kind: str
    target_name: str
    references: int
    files: int


@dataclass(frozen=True)
class EstateSnapshot:
    """High-level architectural highlights discovered during the scan."""

    entry_points: dict[str, int]
    total_entry_points: int
    business_rules_total: int
    unreached_programs: int | None
    top_shared_copybooks: list[dict[str, Any]]
    top_complex_programs: list[dict[str, Any]]


@dataclass(frozen=True)
class InventorySummary:
    """Repository composition across languages, file kinds, and encodings."""

    files: int
    lines: int
    bytes: int
    extensionless_files: int
    encodings: dict[str, int]
    by_kind: dict[str, int]
    by_language: list[LanguageHealth]


@dataclass(frozen=True)
class BenchReport:
    """Complete self-benchmark report for one repository."""

    schema_version: int
    generated_at: str
    repo: str
    redacted: bool
    quick: bool
    environment: EnvironmentInfo
    cold_scan: ColdScanMetrics
    incremental: list[IncrementalProbe]
    queries: list[QueryProbe]
    inventory: InventorySummary
    error_buckets: list[ErrorBucket]
    resolution: ResolutionSummary
    top_missing: list[MissingTarget]
    snapshot: EstateSnapshot
    recommendations: list[str]
    artifacts: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """Serialize the report into JSON-compatible dictionaries."""
        return asdict(self)
