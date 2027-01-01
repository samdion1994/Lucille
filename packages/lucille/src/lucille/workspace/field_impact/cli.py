"""Command-line interface and report renderers for ``lu field-impact``."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from lucille.workspace.field_impact.analyzer import analyze_field_impact


def _build_parser(prog: str) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=prog,
        description=(
            "Analyze cross-program COBOL field and record-layout impact: byte "
            "lengths, sibling offset shifts, REDEFINES collisions, MOVE/LINKAGE "
            "truncations, JCL LRECL mismatches, DB2 DDL width mismatches, and "
            "CICS BMS screen truncations."
        ),
    )
    parser.add_argument("field", help="COBOL field name to analyze (e.g. CUST-ID)")
    parser.add_argument(
        "repo",
        nargs="?",
        default=".",
        help="repository directory to scan (default: current directory)",
    )
    parser.add_argument(
        "--new-pic",
        dest="new_pic",
        default=None,
        help="proposed new COBOL PICTURE/USAGE (e.g. 'X(16)' or 'S9(11)V99 COMP-3')",
    )
    parser.add_argument(
        "--copybook",
        default=None,
        help="restrict definitions to a specific copybook name or relative path",
    )
    parser.add_argument(
        "--format",
        choices=("text", "json", "markdown"),
        default="text",
        help="output format (default: text)",
    )
    parser.add_argument(
        "-o",
        "--out",
        metavar="FILE",
        default=None,
        help="write report to FILE instead of stdout",
    )
    return parser


def _format_table(headers: list[str], rows: list[list[str]]) -> list[str]:
    widths = [len(h) for h in headers]
    for row in rows:
        for idx, cell in enumerate(row):
            widths[idx] = max(widths[idx], len(cell))
    sep = "  ".join("-" * w for w in widths)
    lines = ["  ".join(h.ljust(widths[i]) for i, h in enumerate(headers)), sep]
    for row in rows:
        lines.append("  ".join(c.ljust(widths[i]) for i, c in enumerate(row)))
    return lines


def _format_md_table(headers: list[str], rows: list[list[str]]) -> list[str]:
    def _esc(val: str) -> str:
        return val.replace("|", "\\|")

    lines = [
        "| " + " | ".join(_esc(h) for h in headers) + " |",
        "| " + " | ".join("---" for _ in headers) + " |",
    ]
    for row in rows:
        lines.append("| " + " | ".join(_esc(c) for c in row) + " |")
    return lines


def _size_line(report: dict[str, Any]) -> str:
    old_b = report["oldBytes"]
    new_b = report["newBytes"]
    delta = int(report["deltaBytes"])
    old_str = f"{old_b}B" if old_b is not None else "unknown"
    new_str = f"{new_b}B" if new_b is not None else "unknown"
    sign = f"+{delta}B" if delta > 0 else f"{delta}B"
    if report["newPic"]:
        return f"{old_str} -> {new_str} ({sign}, new PIC {report['newPic']})"
    return f"{old_str}"


def _section_rows(
    report: dict[str, Any],
) -> list[tuple[str, list[str], list[list[str]]]]:
    sections: list[tuple[str, list[str], list[list[str]]]] = []
    if report["definitions"]:
        sections.append(
            (
                "Definitions",
                ["Path", "Line", "Level", "Record", "PIC", "Usage", "Offset", "Bytes"],
                [
                    [
                        str(d["path"]),
                        str(d["line"]),
                        str(d["level"]),
                        str(d["record"]),
                        str(d["pic"] or "(group)"),
                        str(d["usage"]),
                        str(d["offset"]),
                        f"{d['bytes']} -> {d['newBytes']}"
                        if d["deltaBytes"]
                        else str(d["bytes"]),
                    ]
                    for d in report["definitions"]
                ],
            )
        )
    if report["offsetShifts"]:
        sections.append(
            (
                "Record Offset Shifts",
                ["Path", "Record", "Field", "Old Offset", "New Offset", "Delta"],
                [
                    [
                        str(s["path"]),
                        str(s["record"]),
                        str(s["field"]),
                        str(s["oldOffset"]),
                        str(s["newOffset"]),
                        f"{s['deltaBytes']:+d}B",
                    ]
                    for s in report["offsetShifts"]
                ],
            )
        )
    _append_risk_sections(report, sections)
    if report["programs"]:
        sections.append(
            (
                "Affected Programs",
                ["Program", "Path", "Reasons", "Writes", "Reads", "Conds", "Passes"],
                [
                    [
                        str(p["program"]),
                        str(p["path"]),
                        ", ".join(p["reasons"]),
                        str(p["counts"]["writes"]),
                        str(p["counts"]["reads"]),
                        str(p["counts"]["conds"]),
                        str(p["counts"]["passes"]),
                    ]
                    for p in report["programs"]
                ],
            )
        )
    return sections


def _append_risk_sections(
    report: dict[str, Any],
    sections: list[tuple[str, list[str], list[list[str]]]],
) -> None:
    if report["redefinesRisks"]:
        sections.append(
            (
                "REDEFINES Collisions",
                ["Severity", "Path", "Line", "Redefining", "Target", "Detail"],
                [
                    [
                        str(r["severity"]),
                        str(r["path"]),
                        str(r["line"]),
                        str(r["redefiningField"]),
                        str(r["targetField"]),
                        str(r["message"]),
                    ]
                    for r in report["redefinesRisks"]
                ],
            )
        )
    if report["truncationRisks"]:
        sections.append(
            (
                "Truncation & Linkage Risks",
                ["Severity", "Kind", "Program", "Line", "Target", "Detail"],
                [
                    [
                        str(r["severity"]),
                        str(r["kind"]),
                        str(r["program"]),
                        str(r["line"]),
                        str(r["targetField"]),
                        str(r["message"]),
                    ]
                    for r in report["truncationRisks"]
                ],
            )
        )
    if report["jclRisks"]:
        sections.append(
            (
                "JCL LRECL Risks",
                ["Severity", "Path", "Line", "DD", "LRECL", "New Rec"],
                [
                    [
                        str(r["severity"]),
                        str(r["path"]),
                        str(r["line"]),
                        str(r["ddName"]),
                        str(r["lrecl"]),
                        f"{r['newRecordBytes']}B",
                    ]
                    for r in report["jclRisks"]
                ],
            )
        )
    if report["ddlRisks"]:
        sections.append(
            (
                "DB2 DDL Width Risks",
                ["Severity", "Path", "Table", "Column", "Type", "Detail"],
                [
                    [
                        str(r["severity"]),
                        str(r["path"]),
                        str(r["table"]),
                        str(r["column"]),
                        str(r["columnType"]),
                        str(r["message"]),
                    ]
                    for r in report["ddlRisks"]
                ],
            )
        )
    if report["bmsRisks"]:
        sections.append(
            (
                "BMS Screen Field Risks",
                ["Severity", "Path", "Map", "Field", "Length", "Required"],
                [
                    [
                        str(r["severity"]),
                        str(r["path"]),
                        str(r["map"]),
                        str(r["bmsField"]),
                        str(r["bmsLength"]),
                        str(r["requiredLength"]),
                    ]
                    for r in report["bmsRisks"]
                ],
            )
        )


def _render_text(report: dict[str, Any]) -> str:
    summary = report["summary"]
    lines = [
        f"Field Impact Report: {report['field']}",
        f"Size: {_size_line(report)}",
        (
            f"Summary: severity={summary['severity']}  "
            f"programs={summary['programsAffected']}  "
            f"copybooks={summary['copybooksAffected']}  "
            f"risks={summary['totalRisks']}"
        ),
    ]
    for title, headers, rows in _section_rows(report):
        lines.append("")
        lines.append(title)
        lines.extend(_format_table(headers, rows))
    return "\n".join(lines) + "\n"


def _render_markdown(report: dict[str, Any]) -> str:
    summary = report["summary"]
    lines = [
        f"# Field Impact Report: `{report['field']}`",
        "",
        "| Metric | Value |",
        "| --- | --- |",
        f"| Size | {_size_line(report)} |",
        f"| Severity | `{summary['severity']}` |",
        f"| Programs Affected | {summary['programsAffected']} |",
        f"| Copybooks Affected | {summary['copybooksAffected']} |",
        f"| Total Risks | {summary['totalRisks']} |",
    ]
    for title, headers, rows in _section_rows(report):
        lines.append("")
        lines.append(f"## {title}")
        lines.append("")
        lines.extend(_format_md_table(headers, rows))
    return "\n".join(lines) + "\n"


def render_report(report: dict[str, Any], fmt: str = "text") -> str:
    """Render a :func:`analyze_field_impact` report as text, markdown, or JSON."""
    if fmt == "json":
        return json.dumps(report, indent=2) + "\n"
    if fmt == "markdown":
        return _render_markdown(report)
    return _render_text(report)


def _write_output(rendered: str, out_file: str | None) -> None:
    if out_file is None:
        sys.stdout.write(rendered)
        return
    target = Path(out_file)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(rendered, encoding="utf-8")


def main(argv: list[str] | None = None, prog: str = "lu field-impact") -> int:
    """Run ``lu field-impact``; return 0 on success, 2 on invalid input or I/O error."""
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    try:
        args = _build_parser(prog).parse_args(raw_argv)
    except SystemExit as exc:
        return exc.code if isinstance(exc.code, int) else 2

    repo = Path(args.repo)
    if not repo.is_dir():
        print(f"{prog}: error: {repo} is not a directory", file=sys.stderr)
        return 2
    if args.out is not None and Path(args.out).is_dir():
        print(f"{prog}: error: {args.out} is a directory", file=sys.stderr)
        return 2

    try:
        report = analyze_field_impact(
            repo,
            args.field,
            new_pic=args.new_pic,
            copybook=args.copybook,
        )
        rendered = render_report(report, args.format)
        _write_output(rendered, args.out)
    except (ValueError, OSError) as exc:
        print(f"{prog}: error: {exc}", file=sys.stderr)
        return 2
    return 0
