"""``lu spec`` CLI: generate living functional specs and decision tables."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from lucille.workspace.spec.generator import (
    SpecError,
    format_json,
    format_markdown,
    format_text,
    generate_spec,
)

FORMATS = ("markdown", "json", "text")


def _parser(prog: str) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=prog,
        description=(
            "Generate a living functional specification and automated decision "
            "tables for a COBOL program, CICS transaction, or JCL batch job, "
            "complete with inputs/outputs, business rules, error codes, side "
            "effects, dynamic caveats, and .cut verification coverage."
        ),
    )
    parser.add_argument(
        "target",
        help="program name or relative path, CICS transaction id, or JCL batch job",
    )
    parser.add_argument(
        "repo",
        nargs="?",
        default=".",
        help="repository directory to inspect (default: current directory)",
    )
    parser.add_argument(
        "--format",
        choices=FORMATS,
        default="markdown",
        help="output format: markdown (default), json, or text",
    )
    parser.add_argument(
        "--out",
        metavar="FILE",
        default=None,
        help="write the generated specification to FILE instead of stdout",
    )
    return parser


def _render(spec: dict[str, object], fmt: str) -> str:
    if fmt == "json":
        return format_json(spec)
    if fmt == "text":
        return format_text(spec)
    return format_markdown(spec)


def main(argv: list[str] | None = None, prog: str = "lu spec") -> int:
    """Entry point for ``lu spec``; returns 0 on success or 2 on bad target/repo."""
    parser = _parser(prog)
    args = parser.parse_args(argv)
    repo = Path(args.repo)
    if not repo.is_dir():
        print(f"{prog}: repository directory not found: {repo}", file=sys.stderr)
        return 2
    try:
        spec = generate_spec(repo, args.target)
    except SpecError as exc:
        print(f"{prog}: {exc}", file=sys.stderr)
        return 2
    rendered = _render(spec, args.format)
    if args.out:
        out_path = Path(args.out)
        try:
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text(rendered, encoding="utf-8")
        except OSError as exc:
            print(f"{prog}: failed to write {out_path}: {exc}", file=sys.stderr)
            return 2
        return 0
    sys.stdout.write(rendered)
    return 0
