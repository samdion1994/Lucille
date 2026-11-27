"""Coverage, resolution, snapshot, and recommendation builders for ``lucille bench``."""

from __future__ import annotations

import re
import sqlite3
from collections import Counter
from collections.abc import Sequence
from typing import Any

from lucille.core.source_io import is_ebcdic_codec
from lucille.scan.api import CONNECTION_TYPES, RESOLUTIONS, ScannedFile, ScanSummary
from lucille.workspace.bench.metrics import FileStats
from lucille.workspace.bench.model import (
    ErrorBucket,
    EstateSnapshot,
    InventorySummary,
    LanguageHealth,
    MissingTarget,
    ResolutionSummary,
)

_SAMPLE_CHARS = 160
_STATUS_KEYS = ("ok", "partial", "error", "not_parsed")


def classify_error(error: str | None) -> str:
    """Group a scan diagnostic string into a coarse enterprise category."""
    if not error:
        return "parse-error"
    lowered = error.lower()
    if (
        "worker" in lowered
        or "timed out" in lowered
        or "exited unexpectedly" in lowered
    ):
        return "worker-crash"
    if "copybook" in lowered or "copy " in lowered or "not expanded" in lowered:
        return "missing-copybook"
    if re.search(r"\b(?:proc|procedure)\b", lowered):
        return "missing-proc"
    if "encoding" in lowered or "decode" in lowered or "u+fffd" in lowered:
        return "decode-error"
    if "jcl" in lowered or "commented out" in lowered or "recovery" in lowered:
        return "jcl-syntax-recovery"
    return "parse-error"


def build_inventory(files: Sequence[ScannedFile], stats: FileStats) -> InventorySummary:
    """Aggregate per-language volume and parse health from scan results."""
    by_lang: dict[str, dict[str, int]] = {}
    kind_counts: Counter[str] = Counter()
    for record in files:
        kind_counts[record.kind] += 1
        bucket = by_lang.setdefault(
            record.language,
            {"files": 0, "lines": 0, "bytes": 0, **dict.fromkeys(_STATUS_KEYS, 0)},
        )
        lines, size = stats.per_file.get(record.path, (0, 0))
        bucket["files"] += 1
        bucket["lines"] += lines
        bucket["bytes"] += size
        status = record.parse_status if record.parse_status in _STATUS_KEYS else "error"
        bucket[status] += 1

    languages: list[LanguageHealth] = []
    for language, counts in sorted(
        by_lang.items(), key=lambda item: (-item[1]["files"], item[0])
    ):
        total = counts["files"]
        clean_pct = round((counts["ok"] / total) * 100.0, 2) if total else 100.0
        languages.append(
            LanguageHealth(
                language=language,
                files=total,
                lines=counts["lines"],
                bytes=counts["bytes"],
                ok=counts["ok"],
                partial=counts["partial"],
                error=counts["error"],
                not_parsed=counts["not_parsed"],
                clean_pct=clean_pct,
            )
        )
    return InventorySummary(
        files=len(files),
        lines=stats.lines,
        bytes=stats.bytes,
        extensionless_files=stats.extensionless_files,
        encodings=dict(stats.encodings),
        by_kind=dict(sorted(kind_counts.items())),
        by_language=languages,
    )


def build_error_buckets(files: Sequence[ScannedFile]) -> list[ErrorBucket]:
    """Count ``partial`` and ``error`` files by diagnostic category."""
    counts: Counter[str] = Counter()
    samples: dict[str, str] = {}
    for record in files:
        if record.parse_status not in ("partial", "error"):
            continue
        category = classify_error(record.error)
        counts[category] += 1
        if category not in samples and record.error:
            samples[category] = " ".join(record.error.split())[:_SAMPLE_CHARS]
    return [
        ErrorBucket(category=category, count=count, sample=samples.get(category))
        for category, count in counts.most_common()
    ]


def build_resolution(
    con: sqlite3.Connection, summary: ScanSummary
) -> ResolutionSummary:
    """Summarize connection resolution rates and ambiguity counts."""
    res_counts: dict[str, int] = dict.fromkeys(RESOLUTIONS, 0)
    for resolution, count in con.execute(
        "SELECT resolution, COUNT(*) FROM connections GROUP BY resolution"
    ):
        res_counts[str(resolution)] = int(count)

    by_type: dict[str, dict[str, int]] = {}
    for conn_type, resolution, count in con.execute(
        "SELECT type, resolution, COUNT(*) FROM connections GROUP BY type, resolution"
    ):
        entry = by_type.setdefault(str(conn_type), {})
        entry[str(resolution)] = int(count)
    ordered_types = {t: by_type[t] for t in CONNECTION_TYPES if t in by_type} | {
        t: by_type[t] for t in sorted(by_type) if t not in CONNECTION_TYPES
    }

    ambiguous = summary.ambiguous
    tie_count = sum(
        1 for conn in ambiguous if conn.detail.get("candidate_choice") == "tie"
    )
    resolved = res_counts.get("resolved", 0)
    unresolved = res_counts.get("unresolved", 0)
    denom = resolved + unresolved
    resolved_pct = round((resolved / denom) * 100.0, 2) if denom else 100.0
    return ResolutionSummary(
        by_resolution={k: v for k, v in res_counts.items() if v > 0},
        by_type=ordered_types,
        ambiguous_count=len(ambiguous),
        tie_count=tie_count,
        resolved_pct=resolved_pct,
    )


def find_top_missing(con: sqlite3.Connection, limit: int = 10) -> list[MissingTarget]:
    """Return the highest-impact unresolved targets ordered by reference count."""
    rows = con.execute(
        "SELECT target_kind, target_name, COUNT(*) AS refs, "
        "COUNT(DISTINCT source_file_id) AS files "
        "FROM connections WHERE resolution = 'unresolved' "
        "GROUP BY target_kind, target_name "
        "ORDER BY refs DESC, files DESC, target_name ASC LIMIT ?",
        (limit,),
    ).fetchall()
    return [
        MissingTarget(
            target_kind=str(kind),
            target_name=str(name),
            references=int(refs),
            files=int(files),
        )
        for kind, name, refs, files in rows
    ]


def _top_shared_copybooks(con: sqlite3.Connection, limit: int) -> list[dict[str, Any]]:
    rows = con.execute(
        "SELECT f.name, f.path, COUNT(DISTINCT c.source_file_id) AS used_by "
        "FROM connections c "
        "JOIN files f ON f.id = c.target_file_id "
        "WHERE c.type = 'includes' AND c.resolution = 'resolved' "
        "AND f.kind = 'copybook' "
        "GROUP BY f.id "
        "ORDER BY used_by DESC, f.name ASC LIMIT ?",
        (limit,),
    ).fetchall()
    return [
        {"name": str(name), "path": str(path), "used_by": int(used_by)}
        for name, path, used_by in rows
    ]


def _top_complex_programs(con: sqlite3.Connection, limit: int) -> list[dict[str, Any]]:
    rows = con.execute(
        "SELECT f.name, f.path, m.max_complexity, m.total_complexity, "
        "m.paragraphs, m.worst_paragraph "
        "FROM program_metrics m "
        "JOIN files f ON f.id = m.file_id "
        "ORDER BY m.max_complexity DESC, m.total_complexity DESC, f.name ASC "
        "LIMIT ?",
        (limit,),
    ).fetchall()
    return [
        {
            "name": str(name),
            "path": str(path),
            "max_complexity": int(max_cc),
            "total_complexity": int(total_cc),
            "paragraphs": int(paragraphs),
            "worst_paragraph": str(worst),
        }
        for name, path, max_cc, total_cc, paragraphs, worst in rows
    ]


def _unreached_programs_count(
    con: sqlite3.Connection, total_entry_points: int
) -> int | None:
    if total_entry_points == 0:
        return None
    row = con.execute(
        "SELECT COUNT(*) FROM files f "
        "WHERE f.kind = 'program' "
        "AND f.id NOT IN (SELECT file_id FROM entry_points WHERE file_id IS NOT NULL) "
        "AND f.id NOT IN ("
        "    SELECT file_id FROM entry_point_members WHERE file_id IS NOT NULL"
        ")"
    ).fetchone()
    return int(row[0]) if row else 0


def build_snapshot(
    con: sqlite3.Connection, summary: ScanSummary, limit: int = 5
) -> EstateSnapshot:
    """Summarize entry points, business rules, shared copybooks, and hotspots."""
    entry_points = dict(summary.entry_points)
    total_entry_points = sum(entry_points.values())
    rules_row = con.execute("SELECT COUNT(*) FROM business_rules").fetchone()
    business_rules_total = int(rules_row[0]) if rules_row else 0
    return EstateSnapshot(
        entry_points=entry_points,
        total_entry_points=total_entry_points,
        business_rules_total=business_rules_total,
        unreached_programs=_unreached_programs_count(con, total_entry_points),
        top_shared_copybooks=_top_shared_copybooks(con, limit),
        top_complex_programs=_top_complex_programs(con, limit),
    )


def _format_target_note(item: MissingTarget, *, redacted: bool) -> str:
    label = item.target_kind if redacted else f"{item.target_kind} '{item.target_name}'"
    return (
        f"Resolve top missing {label}: referenced {item.references} time(s) "
        f"across {item.files} file(s)."
    )


def build_recommendations(
    inventory: InventorySummary,
    resolution: ResolutionSummary,
    top_missing: Sequence[MissingTarget],
    error_buckets: Sequence[ErrorBucket],
    *,
    redacted: bool = False,
) -> list[str]:
    """Generate prioritized setup and configuration tips from scan findings."""
    notes: list[str] = []
    if inventory.files == 0:
        notes.append(
            "No mainframe source files were discovered under the repository; "
            "check extensions or run without --suffix-only if members lack suffixes."
        )
        return notes

    for kind in ("copybook", "proc", "program"):
        match = next((m for m in top_missing if m.target_kind == kind), None)
        if match is None:
            continue
        hint = (
            " Set JCL_PROCLIB_PATH or include the PROCLIB directory in the checkout."
            if kind == "proc"
            else " Add its library directory under the checkout or in lucille.toml."
            if kind == "copybook"
            else " Include the called library directory in the scanned tree."
        )
        notes.append(_format_target_note(match, redacted=redacted) + hint)

    if inventory.extensionless_files:
        notes.append(
            f"Detected {inventory.extensionless_files} extensionless PDS member(s) "
            "via content sniffing."
        )
    ebcdic_count = sum(
        count for enc, count in inventory.encodings.items() if is_ebcdic_codec(enc)
    )
    if ebcdic_count:
        notes.append(
            f"Decoded {ebcdic_count} native EBCDIC file(s) automatically with no "
            "pre-conversion needed."
        )
    if resolution.tie_count:
        notes.append(
            f"{resolution.tie_count} ambiguous reference(s) tied equally close "
            "between namesake files; check directory layout or lucille.toml if unexpected."
        )
    if any(b.category == "worker-crash" for b in error_buckets):
        notes.append(
            "One or more files triggered worker isolation; retry with --jobs 1 "
            "or inspect failed file entries to isolate oversized/corrupt members."
        )
    return notes
