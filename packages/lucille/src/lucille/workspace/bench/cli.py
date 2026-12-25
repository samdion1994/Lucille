"""Command-line entry point for ``lu bench``."""

from __future__ import annotations

import argparse
import sqlite3
import sys
from pathlib import Path

from lucille.workspace.bench.model import BenchOptions
from lucille.workspace.bench.render import render_report
from lucille.workspace.bench.runner import run_benchmark


def _positive(value: str) -> int:
    try:
        number = int(value)
    except ValueError:
        number = 0
    if number < 1:
        raise argparse.ArgumentTypeError(f"expected a positive integer, got {value!r}")
    return number


_EVAL_SUBCOMMANDS: frozenset[str] = frozenset({"generate", "score", "-h", "--help"})


def _parser(prog: str) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=prog,
        description=(
            "Run a read-only, offline self-benchmark on a mainframe repository: "
            "measure cold and incremental scan speed, memory footprint, query "
            "latency, parse health by language, and reference resolution."
        ),
        epilog=(
            f"Subcommands: '{prog} eval {{generate,score}}' generates or scores "
            f"an offline COBOL comprehension eval corpus (run '{prog} eval --help' "
            "for details). Pass './eval' to benchmark a local directory named 'eval'."
        ),
    )
    parser.add_argument("repo", help="the repository (a directory) to benchmark")
    parser.add_argument(
        "--format",
        choices=("text", "markdown", "json"),
        default="text",
        help="output format (default: text)",
    )
    parser.add_argument(
        "-o",
        "--out",
        metavar="FILE",
        help="write the report to FILE instead of stdout",
    )
    parser.add_argument(
        "--redact",
        action="store_true",
        help="strip paths, member names, and error snippets for safe sharing",
    )
    parser.add_argument(
        "--quick",
        action="store_true",
        help="skip deep workspace tool probes and floorplan build",
    )
    parser.add_argument(
        "--floorplan",
        metavar="DIR",
        help="also write an interactive floorplan map (index.html, graph.json) to DIR",
    )
    parser.add_argument(
        "--keep-db",
        metavar="FILE",
        help="copy the completed scan SQLite database to FILE",
    )
    parser.add_argument(
        "--jobs",
        type=_positive,
        default=None,
        metavar="N",
        help=(
            "worker processes extracting files (default: one per CPU, at most "
            "16; 1 extracts in the scanning process)"
        ),
    )
    parser.add_argument(
        "--suffix-only",
        action="store_true",
        help="scan only files with a known suffix (skip extensionless content sniffing)",
    )
    parser.add_argument(
        "--no-progress",
        action="store_true",
        help="do not show the percent-complete line on stderr",
    )
    return parser


def _is_eval_invocation(raw_argv: list[str]) -> bool:
    if raw_argv[:1] != ["eval"]:
        return False
    if len(raw_argv) > 1 and raw_argv[1] in _EVAL_SUBCOMMANDS:
        return True
    return not Path("eval").is_dir()


def _write_output(text: str, out_file: str | None) -> None:
    if out_file is None:
        sys.stdout.write(text)
        return
    target = Path(out_file)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")


def main(argv: list[str] | None = None, prog: str = "lu bench") -> int:
    """Run ``lu bench``; 0 when complete, 2 on usage or I/O errors."""
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    if _is_eval_invocation(raw_argv):
        from lucille.workspace.bench.eval_cli import main as eval_main

        return eval_main(raw_argv[1:], prog=f"{prog} eval")
    try:
        args = _parser(prog).parse_args(raw_argv)
    except SystemExit as exc:
        return exc.code if isinstance(exc.code, int) else 2

    repo = Path(args.repo)
    if not repo.is_dir():
        print(f"{prog}: error: {repo} is not a directory", file=sys.stderr)
        return 2

    if args.out is not None and Path(args.out).is_dir():
        print(f"{prog}: error: {args.out} is a directory", file=sys.stderr)
        return 2

    options = BenchOptions(
        repo=repo,
        jobs=args.jobs,
        suffix_only=args.suffix_only,
        quick=args.quick,
        redact=args.redact,
        keep_db=Path(args.keep_db) if args.keep_db else None,
        floorplan_dir=Path(args.floorplan) if args.floorplan else None,
        no_progress=args.no_progress,
    )
    try:
        report = run_benchmark(options)
        rendered = render_report(report, args.format)
        _write_output(rendered, args.out)
    except (OSError, sqlite3.Error) as exc:
        print(f"{prog}: error: {exc}", file=sys.stderr)
        return 2
    return 0
