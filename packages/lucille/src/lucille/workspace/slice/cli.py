"""CLI entry point for ``lu slice`` (Strangler-Fig Extraction Planner)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from lucille.core.exit_codes import OK, USAGE
from lucille.workspace.slice.planner import (
    GROUP_BY_MODES,
    SliceError,
    plan_slices,
    scaffold_mocks,
)

FORMATS: tuple[str, ...] = ("text", "json", "markdown", "openapi")


def _build_parser(prog: str) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=prog,
        description=(
            "Strangler-Fig Extraction Planner: rank vertical slices by "
            "extraction readiness, generate an OpenAPI 3.1 interface contract, "
            "and synthesize a characterization test plan."
        ),
    )
    parser.add_argument(
        "repo",
        nargs="?",
        default=".",
        help="Repository directory to analyze (default: current directory)",
    )
    parser.add_argument(
        "--by",
        choices=GROUP_BY_MODES,
        default="domain",
        help="How to group vertical slices (default: domain)",
    )
    parser.add_argument(
        "--target",
        default=None,
        help="Focus on a specific slice id, domain, transaction, job, or program",
    )
    parser.add_argument(
        "--format",
        choices=FORMATS,
        default="text",
        help="Output format: text, json, markdown, or openapi (default: text)",
    )
    parser.add_argument(
        "--openapi",
        action="store_true",
        help="Emit OpenAPI 3.1 JSON for --target or the top-ranked slice",
    )
    parser.add_argument(
        "--db",
        default=None,
        metavar="FILE",
        help="Existing `lu scan` database path or PostgreSQL URL",
    )
    parser.add_argument(
        "--scaffold-mocks",
        action="store_true",
        help="Run `lu mock init` via subprocess for uncovered COBOL programs in the selected slice",
    )
    parser.add_argument(
        "--out",
        default=None,
        metavar="FILE",
        help="Write rendered output to FILE instead of stdout",
    )
    return parser


def _render_text_table(slices: list[dict[str, Any]]) -> list[str]:
    lines = [
        f"{'#':>2}  {'SLICE':<24} {'TIER':<9} {'SCORE':>5}  {'PROGS':>5}  "
        f"{'CALLS(I/O)':<10} {'STORES':>6} {'DYN':>3} {'MAXCC':>5} {'MOCK%':>6}",
        "-" * 90,
    ]
    for idx, sl in enumerate(slices, 1):
        m = sl["metrics"]
        calls = f"{m['externalCallersCount']}/{m['externalCalleesCount']}"
        lines.append(
            f"{idx:>2}  {str(sl['id'])[:24]:<24} {sl['tier']:<9} "
            f"{sl['readinessScore']:>5}  {m['programCount']:>5}  "
            f"{calls:<10} {m['sharedMutableStoreCount']:>6} "
            f"{m['dynamicBoundaryCount']:>3} {m['maxComplexity']:>5} "
            f"{m['mockCoveragePct']:>5.1f}%"
        )
    return lines


def _render_text_detail(report: dict[str, Any]) -> list[str]:
    selected = report.get("selected")
    if not selected:
        return []
    lines = [
        "",
        f"Selected slice: {selected['label']} ({selected['id']}) — "
        f"{selected['readinessScore']}/100 [{selected['tier']}]",
    ]
    if selected.get("deductions"):
        lines.append("Deductions:")
        for ded in selected["deductions"]:
            lines.append(
                f"  -{ded['points']:>2}  {ded['factor']}: {ded['reason']} "
                f"(count={ded['count']})"
            )
    if selected.get("sharedMutableStores"):
        lines.append("Shared mutable stores (strangler blockers):")
        for st in selected["sharedMutableStores"]:
            lines.append(
                f"  - {st['kind']} {st['name']} "
                f"(written inside: {len(st['writersInside'])}, "
                f"outside writers: {len(st['writersOutside'])}, "
                f"outside readers: {len(st['readersOutside'])})"
            )
    if selected.get("dynamicBoundaries"):
        lines.append("Dynamic boundaries:")
        for dyn in selected["dynamicBoundaries"]:
            lines.append(
                f"  - {dyn['path']}:{dyn['line']} [{dyn['kind']}] {dyn['target']}"
            )
    mock_plan = report.get("mockPlan")
    if mock_plan and mock_plan.get("programs"):
        lines.append("Characterization test plan:")
        for item in mock_plan["programs"]:
            status = "covered" if item["hasMockSuite"] else "needs suite"
            lines.append(f"  - {item['path']} ({status})")
            lines.append(f"      {item['commands']['dependencies']}")
            lines.append(f"      {item['commands']['init']}")
    return lines


def render_text(report: dict[str, Any]) -> str:
    """Format *report* for terminal display."""
    summary = report["summary"]
    header = [
        f"Strangler-Fig Extraction Plan ({report['groupBy']}) — {report['repo']}",
        f"Slices: {summary['totalSlices']} "
        f"(ready: {summary['ready']}, moderate: {summary['moderate']}, "
        f"coupled: {summary['coupled']})",
        "",
    ]
    slices = report.get("slices") or []
    if not slices:
        return "\n".join([*header, "No candidate slices found."]) + "\n"
    body = _render_text_table(slices) + _render_text_detail(report)
    return "\n".join([*header, *body]) + "\n"


def render_markdown(report: dict[str, Any]) -> str:
    """Format *report* as a Markdown engineering report."""
    summary = report["summary"]
    lines = [
        f"# Strangler-Fig Extraction Plan (`{report['groupBy']}`)",
        "",
        f"- **Repository:** `{report['repo']}`",
        f"- **Slices:** {summary['totalSlices']} "
        f"(ready: {summary['ready']}, moderate: {summary['moderate']}, "
        f"coupled: {summary['coupled']})",
        "",
    ]
    slices = report.get("slices") or []
    if not slices:
        lines.append("_No candidate slices found._")
        return "\n".join(lines) + "\n"
    lines.extend(
        [
            "| # | Slice | Tier | Score | Programs | Ext Callers/Callees | Shared Stores | Dynamic | Max CC | Mock % |",
            "|---:|---|---|---:|---:|---|---:|---:|---:|---:|",
        ]
    )
    for idx, sl in enumerate(slices, 1):
        m = sl["metrics"]
        lines.append(
            f"| {idx} | `{sl['id']}` ({sl['label']}) | `{sl['tier']}` | "
            f"{sl['readinessScore']} | {m['programCount']} | "
            f"{m['externalCallersCount']}/{m['externalCalleesCount']} | "
            f"{m['sharedMutableStoreCount']} | {m['dynamicBoundaryCount']} | "
            f"{m['maxComplexity']} | {m['mockCoveragePct']:.1f}% |"
        )
    selected = report.get("selected")
    if selected:
        lines.extend(
            [
                "",
                f"## Selected Slice: `{selected['id']}` ({selected['readinessScore']}/100, `{selected['tier']}`)",
                "",
            ]
        )
        if selected.get("sharedMutableStores"):
            lines.append("### Shared Mutable Stores")
            for st in selected["sharedMutableStores"]:
                lines.append(
                    f"- **{st['kind']} `{st['name']}`** — inside writers: "
                    f"`{', '.join(st['writersInside'])}`; outside readers/writers: "
                    f"`{', '.join(st['readersOutside'] + st['writersOutside'])}`"
                )
            lines.append("")
        openapi = report.get("openapi")
        if openapi:
            lines.append("### OpenAPI 3.1 Interface Contract")
            lines.append(
                f"- Paths: {len(openapi.get('paths') or {})}, "
                f"Schemas: {len((openapi.get('components') or {}).get('schemas') or {})}"
            )
            lines.append("")
        mock_plan = report.get("mockPlan")
        if mock_plan and mock_plan.get("programs"):
            lines.append("### Characterization Test Plan")
            for item in mock_plan["programs"]:
                mark = "x" if item["hasMockSuite"] else " "
                lines.append(
                    f"- [{mark}] `{item['path']}` — "
                    f"`{item['commands']['dependencies']}` / `{item['commands']['init']}`"
                )
            lines.append("")
    return "\n".join(lines) + "\n"


def _write_output(text: str, out_path: str | None) -> None:
    if out_path is None:
        sys.stdout.write(text)
        return
    dest = Path(out_path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(text, encoding="utf-8")


def main(argv: list[str] | None = None, prog: str = "lu slice") -> int:
    """Run ``lu slice`` and return a Lucille exit code (0 or 2)."""
    parser = _build_parser(prog)
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return exc.code if isinstance(exc.code, int) else USAGE
    out_format = "openapi" if args.openapi else str(args.format)
    want_openapi = out_format == "openapi" or args.target is not None
    try:
        report = plan_slices(
            args.repo,
            group_by=str(args.by),
            target=args.target,
            db=args.db,
            include_openapi=want_openapi,
        )
    except SliceError as exc:
        print(f"{prog}: {exc}", file=sys.stderr)
        return USAGE
    if args.scaffold_mocks and report.get("mockPlan"):
        report["scaffoldResults"] = scaffold_mocks(Path(args.repo), report["mockPlan"])
    if out_format == "openapi":
        spec = report.get("openapi")
        if spec is None:
            print(
                f"{prog}: no candidate slice available for OpenAPI output",
                file=sys.stderr,
            )
            return USAGE
        rendered = json.dumps(spec, indent=2) + "\n"
    elif out_format == "json":
        rendered = json.dumps(report, indent=2) + "\n"
    elif out_format == "markdown":
        rendered = render_markdown(report)
    else:
        rendered = render_text(report)
    try:
        _write_output(rendered, args.out)
    except OSError as exc:
        print(f"{prog}: could not write {args.out}: {exc}", file=sys.stderr)
        return USAGE
    return OK
