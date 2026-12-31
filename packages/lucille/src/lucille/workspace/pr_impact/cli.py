"""Command-line interface for ``lu pr-impact``."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

from lucille.core.cli_flags import comma_list
from lucille.core.exit_codes import FINDINGS, OK, USAGE
from lucille.workspace.pr_impact.analyzer import (
    PrImpactError,
    analyze_pr_impact,
    format_json,
    format_markdown,
    format_text,
    risk_rank,
)

_FAIL_ON_RISK_CHOICES: tuple[str, ...] = ("none", "medium", "high", "critical")


def _build_parser(prog: str) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=prog,
        description=(
            "Analyze pull-request change risk, mainframe blast radius, COBOL "
            "business-rule diffs, and affected .cut mock test coverage."
        ),
    )
    parser.add_argument(
        "repo",
        nargs="?",
        default=".",
        help="repository directory to analyze (default: current directory)",
    )
    parser.add_argument(
        "--base",
        default="HEAD",
        metavar="REF",
        help="git base ref to diff against (default: HEAD)",
    )
    parser.add_argument(
        "--head",
        default=None,
        metavar="REF",
        help="git head ref to diff (default: working tree against --base)",
    )
    parser.add_argument(
        "--files",
        action="extend",
        type=comma_list,
        default=None,
        metavar="PATH[,PATH...]",
        help="explicit changed file paths (repeatable or comma-separated; skips git diff)",
    )
    parser.add_argument(
        "--format",
        choices=("text", "markdown", "json"),
        default="text",
        help="output format (default: text)",
    )
    parser.add_argument(
        "--out",
        default=None,
        metavar="FILE",
        help="write formatted report to FILE instead of stdout",
    )
    parser.add_argument(
        "--run-mocks",
        action="store_true",
        help="run affected .cut mock suites via `lu mock run`",
    )
    parser.add_argument(
        "--fail-on-risk",
        type=str.lower,
        choices=_FAIL_ON_RISK_CHOICES,
        default="none",
        help="exit 1 when risk level reaches this threshold (default: none)",
    )
    parser.add_argument(
        "--fail-on-uncovered",
        action="store_true",
        help="exit 1 when any affected program lacks a .cut mock test suite",
    )
    return parser


def _render_report(report: dict[str, Any], fmt: str) -> str:
    if fmt == "json":
        return format_json(report)
    if fmt == "markdown":
        return format_markdown(report)
    return format_text(report)


def _write_output(rendered: str, out_path: str | None) -> None:
    if out_path is None:
        sys.stdout.write(rendered)
        return
    target = Path(out_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(rendered, encoding="utf-8")


def _gate_triggered(report: dict[str, Any], args: argparse.Namespace) -> bool:
    if args.fail_on_risk != "none":
        if risk_rank(report["riskLevel"]) >= risk_rank(args.fail_on_risk):
            return True
    if args.fail_on_uncovered and report["mockCoverage"]["uncoveredPrograms"]:
        return True
    run_info = report["mockCoverage"].get("run")
    if isinstance(run_info, dict) and int(run_info.get("suitesFailed") or 0) > 0:
        return True
    return False


def main(argv: list[str] | None = None, prog: str = "lu pr-impact") -> int:
    """Run ``lu pr-impact``; returns 0 (pass), 1 (gate triggered), or 2 (usage/input error)."""
    parser = _build_parser(prog)
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return exc.code if isinstance(exc.code, int) else USAGE

    try:
        report = analyze_pr_impact(
            args.repo,
            base=args.base,
            head=args.head,
            files=args.files,
            run_mocks=bool(args.run_mocks),
        )
        rendered = _render_report(report, args.format)
        _write_output(rendered, args.out)
    except (PrImpactError, OSError) as exc:
        print(f"{prog}: error: {exc}", file=sys.stderr)
        return USAGE

    return FINDINGS if _gate_triggered(report, args) else OK
