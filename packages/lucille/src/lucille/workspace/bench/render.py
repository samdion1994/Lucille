"""Text, Markdown, and JSON formatters for ``lucille bench`` reports."""

from __future__ import annotations

import json
from typing import Any

from lucille.workspace.bench.model import BenchReport, QueryProbe


def _fmt_bytes(num_bytes: int) -> str:
    value = float(num_bytes)
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024.0 or unit == "GB":
            return f"{int(value)} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024.0
    return f"{num_bytes} B"  # pragma: no cover


def _fmt_seconds(seconds: float) -> str:
    if seconds < 1.0:
        return f"{seconds * 1000.0:.1f} ms"
    return f"{seconds:.2f} s"


def _fmt_query_detail(probe: QueryProbe) -> str:
    detail = probe.detail
    if "error" in detail:
        return f"error: {detail['error']}"
    if probe.name == "entry_points":
        return f"{detail.get('count', 0)} entry point(s)"
    if probe.name == "call_tree":
        return (
            f"{detail.get('entry_point', '')} ({detail.get('entry_kind', '')}): "
            f"{detail.get('nodes', 0)} node(s)"
        )
    if probe.name == "program_brief":
        return f"{detail.get('file', '')} ({detail.get('caveats', 0)} caveat(s))"
    if probe.name == "impact_of_change":
        return (
            f"{detail.get('copybook', '')}: "
            f"{detail.get('direct_programs', 0)} direct, "
            f"{detail.get('transitive_programs', 0)} transitive"
        )
    if probe.name == "floorplan_build":
        size = _fmt_bytes(int(detail.get("html_bytes", 0)))
        return (
            f"{detail.get('nodes', 0)} node(s), {detail.get('links', 0)} link(s), "
            f"{size} HTML"
        )
    return ", ".join(f"{k}={v}" for k, v in sorted(detail.items()))


def _text_header(report: BenchReport) -> list[str]:
    env = report.environment
    mode = "quick" if report.quick else "full"
    redacted = " (redacted)" if report.redacted else ""
    return [
        f"lucille bench -- {report.repo}{redacted}",
        f"Generated: {report.generated_at} | Mode: {mode} | "
        f"lucille {env.lucille_version} | Python {env.python_version} | "
        f"{env.platform} ({env.cpu_count} CPU, jobs={env.jobs_used})",
    ]


def _text_cold_scan(report: BenchReport) -> list[str]:
    cs = report.cold_scan
    ph = cs.phases
    rss = f"{cs.peak_rss_mb:.1f} MB ({cs.rss_scope})" if cs.peak_rss_mb else "n/a"
    return [
        "",
        "Cold scan:",
        f"  wall={_fmt_seconds(cs.seconds)}, files={cs.files:,} "
        f"({cs.files_per_sec:.1f} files/s), lines={cs.lines:,} "
        f"({cs.lines_per_sec:,.0f} lines/s), size={_fmt_bytes(cs.bytes)}",
        f"  phases: discover={_fmt_seconds(ph.discover)}, read={_fmt_seconds(ph.read)}, "
        f"extract={_fmt_seconds(ph.extract)}, resolve={_fmt_seconds(ph.resolve)}, "
        f"write={_fmt_seconds(ph.write)}",
        f"  db={_fmt_bytes(cs.db_bytes)}, peak_rss={rss}",
    ]


def _text_probes(report: BenchReport) -> list[str]:
    lines = ["", "Incremental probes:"]
    for probe in report.incremental:
        target = f" [{probe.target}]" if probe.target else ""
        lines.append(
            f"  {probe.kind:<14} {_fmt_seconds(probe.seconds):>9}  "
            f"reused={probe.reused}, extracted={probe.extracted}, "
            f"deleted={probe.deleted}{target}"
        )
    if report.queries:
        lines.extend(["", "Query & map probes:"])
        for query in report.queries:
            lines.append(
                f"  {query.name:<16} {_fmt_seconds(query.seconds):>9}  "
                f"{_fmt_query_detail(query)}"
            )
    return lines


def _text_inventory(report: BenchReport) -> list[str]:
    inv = report.inventory
    res = report.resolution
    encs = ", ".join(f"{k}={v}" for k, v in inv.encodings.items()) or "none"
    lines = [
        "",
        f"Inventory & parse health ({inv.files:,} files, {inv.lines:,} lines, "
        f"extensionless={inv.extensionless_files}, encodings: {encs}):",
    ]
    for lang in inv.by_language:
        lines.append(
            f"  {lang.language:<8} files={lang.files:<5} lines={lang.lines:<8} "
            f"ok={lang.ok:<5} partial={lang.partial:<4} error={lang.error:<4} "
            f"clean={lang.clean_pct:.1f}%"
        )
    res_parts = ", ".join(f"{k}={v}" for k, v in res.by_resolution.items()) or "none"
    lines.extend(
        [
            "",
            f"Resolution ({res.resolved_pct:.1f}% resolved vs unresolved; "
            f"ambiguous={res.ambiguous_count}, ties={res.tie_count}):",
            f"  {res_parts}",
        ]
    )
    if report.error_buckets:
        lines.append(
            "  error categories: "
            + ", ".join(f"{b.category}={b.count}" for b in report.error_buckets)
        )
    if report.top_missing:
        lines.append("  top missing targets:")
        for item in report.top_missing[:5]:
            lines.append(
                f"    {item.target_kind:<8} {item.target_name:<20} "
                f"refs={item.references}, files={item.files}"
            )
    return lines


def _text_snapshot(report: BenchReport) -> list[str]:
    snap = report.snapshot
    ep = ", ".join(f"{k}={v}" for k, v in sorted(snap.entry_points.items())) or "none"
    unreached = (
        str(snap.unreached_programs) if snap.unreached_programs is not None else "n/a"
    )
    lines = [
        "",
        f"Estate snapshot: entry_points={snap.total_entry_points} ({ep}), "
        f"business_rules={snap.business_rules_total}, unreached_programs={unreached}",
    ]
    for item in snap.top_shared_copybooks[:3]:
        lines.append(
            f"  shared copybook: {item['name']} ({item['path']}) -> "
            f"{item['used_by']} file(s)"
        )
    for item in snap.top_complex_programs[:3]:
        lines.append(
            f"  complex program: {item['name']} ({item['path']}) "
            f"max_cc={item['max_complexity']} worst={item['worst_paragraph']}"
        )
    if report.recommendations:
        lines.extend(["", "Recommendations:"])
        lines.extend(f"  - {note}" for note in report.recommendations)
    if report.artifacts:
        lines.extend(["", "Artifacts:"])
        lines.extend(f"  {k}: {v}" for k, v in sorted(report.artifacts.items()))
    return lines


def render_text(report: BenchReport) -> str:
    """Render *report* as concise terminal text."""
    lines = [
        *_text_header(report),
        *_text_cold_scan(report),
        *_text_probes(report),
        *_text_inventory(report),
        *_text_snapshot(report),
    ]
    return "\n".join(lines) + "\n"


def _md_table(headers: list[str], rows: list[list[Any]]) -> list[str]:
    lines = [
        "| " + " | ".join(headers) + " |",
        "| " + " | ".join("---" for _ in headers) + " |",
    ]
    for row in rows:
        lines.append("| " + " | ".join(str(cell) for cell in row) + " |")
    return lines


def _md_overview_and_probes(report: BenchReport) -> list[str]:
    env = report.environment
    cs = report.cold_scan
    ph = cs.phases
    rss = f"{cs.peak_rss_mb:.1f} MB ({cs.rss_scope})" if cs.peak_rss_mb else "n/a"
    lines = [
        f"# lucille bench: {report.repo}" + (" (redacted)" if report.redacted else ""),
        "",
        f"- **Generated:** {report.generated_at}",
        f"- **Environment:** lucille {env.lucille_version}, Python {env.python_version}, "
        f"{env.platform}, {env.cpu_count} CPUs (`--jobs {env.jobs_used}`)",
        f"- **Mode:** {'quick' if report.quick else 'full'}",
        "",
        "## Cold scan",
        "",
        *_md_table(
            ["Metric", "Value"],
            [
                ["Wall time", _fmt_seconds(cs.seconds)],
                [
                    "Throughput",
                    f"{cs.files_per_sec:.1f} files/s, {cs.lines_per_sec:,.0f} lines/s",
                ],
                [
                    "Volume",
                    f"{cs.files:,} files, {cs.lines:,} lines, {_fmt_bytes(cs.bytes)}",
                ],
                [
                    "Phase breakdown",
                    f"discover {_fmt_seconds(ph.discover)}, read {_fmt_seconds(ph.read)}, "
                    f"extract {_fmt_seconds(ph.extract)}, resolve {_fmt_seconds(ph.resolve)}, "
                    f"write {_fmt_seconds(ph.write)}",
                ],
                ["SQLite DB size", _fmt_bytes(cs.db_bytes)],
                ["Peak RSS", rss],
            ],
        ),
        "",
        "## Incremental probes",
        "",
        *_md_table(
            ["Probe", "Time", "Reused", "Extracted", "Deleted", "Target"],
            [
                [
                    p.kind,
                    _fmt_seconds(p.seconds),
                    p.reused,
                    p.extracted,
                    p.deleted,
                    p.target or "-",
                ]
                for p in report.incremental
            ],
        ),
    ]
    if report.queries:
        lines.extend(
            [
                "",
                "## Query & map probes",
                "",
                *_md_table(
                    ["Probe", "Time", "Detail"],
                    [
                        [q.name, _fmt_seconds(q.seconds), _fmt_query_detail(q)]
                        for q in report.queries
                    ],
                ),
            ]
        )
    return lines


def _md_health_and_snapshot(report: BenchReport) -> list[str]:
    inv = report.inventory
    res = report.resolution
    snap = report.snapshot
    lines = [
        "",
        "## Language & parse coverage",
        "",
        f"Total: {inv.files:,} files, {inv.lines:,} lines, "
        f"extensionless PDS members: {inv.extensionless_files}, "
        f"encodings: {', '.join(f'{k}={v}' for k, v in inv.encodings.items()) or 'none'}.",
        "",
    ]
    if inv.by_language:
        lines.extend(
            _md_table(
                [
                    "Language",
                    "Files",
                    "Lines",
                    "OK",
                    "Partial",
                    "Error",
                    "Not parsed",
                    "Clean %",
                ],
                [
                    [
                        lang.language,
                        lang.files,
                        f"{lang.lines:,}",
                        lang.ok,
                        lang.partial,
                        lang.error,
                        lang.not_parsed,
                        f"{lang.clean_pct:.1f}%",
                    ]
                    for lang in inv.by_language
                ],
            )
        )
    lines.extend(
        [
            "",
            "## Reference resolution",
            "",
            f"Resolved vs unresolved: **{res.resolved_pct:.1f}%** "
            f"(ambiguous={res.ambiguous_count}, ties={res.tie_count}).",
        ]
    )
    if report.top_missing:
        lines.extend(
            [
                "",
                "### Top missing targets",
                "",
                *_md_table(
                    ["Kind", "Target", "References", "Files"],
                    [
                        [m.target_kind, m.target_name, m.references, m.files]
                        for m in report.top_missing
                    ],
                ),
            ]
        )
    lines.extend(
        [
            "",
            "## Estate snapshot",
            "",
            f"- **Entry points:** {snap.total_entry_points} "
            f"({', '.join(f'{k}={v}' for k, v in sorted(snap.entry_points.items())) or 'none'})",
            f"- **Business rules extracted:** {snap.business_rules_total}",
            f"- **Programs not reached from entry points:** "
            f"{snap.unreached_programs if snap.unreached_programs is not None else 'n/a'}",
        ]
    )
    if report.recommendations:
        lines.extend(["", "## Recommendations", ""])
        lines.extend(f"- {note}" for note in report.recommendations)
    if report.artifacts:
        lines.extend(["", "## Artifacts", ""])
        lines.extend(f"- **{k}:** `{v}`" for k, v in sorted(report.artifacts.items()))
    return lines


def render_markdown(report: BenchReport) -> str:
    """Render *report* as GitHub-flavored Markdown."""
    lines = [*_md_overview_and_probes(report), *_md_health_and_snapshot(report)]
    return "\n".join(lines) + "\n"


def render_json(report: BenchReport) -> str:
    """Render *report* as pretty-printed JSON."""
    return json.dumps(report.to_dict(), indent=2) + "\n"


def render_report(report: BenchReport, fmt: str) -> str:
    """Dispatch report rendering by output format (``text``, ``markdown``, ``json``)."""
    if fmt == "json":
        return render_json(report)
    if fmt == "markdown":
        return render_markdown(report)
    if fmt == "text":
        return render_text(report)
    raise ValueError(f"unsupported bench format: {fmt!r}")
