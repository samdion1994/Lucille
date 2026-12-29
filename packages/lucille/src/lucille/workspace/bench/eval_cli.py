"""Command-line entry point for ``lu bench eval``."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path

from lucille.core.atomic_write import write_text
from lucille.workspace.bench.eval_corpus import (
    EVAL_CATEGORIES,
    generate_eval_dataset,
    load_eval_dataset,
    load_eval_predictions,
    score_eval_predictions,
)

__all__ = ["main"]


def _positive(value: str) -> int:
    try:
        number = int(value)
    except ValueError:
        number = 0
    if number < 1:
        raise argparse.ArgumentTypeError(f"expected a positive integer, got {value!r}")
    return number


def _build_parser(prog: str) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=prog,
        description=(
            "Generate offline ground-truth COBOL reading eval datasets from "
            "Lucille's static analyzers and score predicted answers locally."
        ),
    )
    sub = parser.add_subparsers(dest="action", metavar="ACTION")

    gen = sub.add_parser(
        "generate",
        help="generate a deterministic ground-truth eval dataset for a repository",
        description=(
            "Walk COBOL sources in REPO and emit deterministic ground-truth "
            "comprehension Q&A items across Lucille's static analyzers."
        ),
    )
    gen.add_argument("repo", help="repository directory containing COBOL sources")
    gen.add_argument(
        "-o",
        "--out",
        metavar="FILE",
        help="write dataset to FILE instead of stdout",
    )
    gen.add_argument(
        "--format",
        choices=("json", "jsonl"),
        default="json",
        help="output format (default: json)",
    )
    gen.add_argument(
        "--limit",
        type=_positive,
        default=None,
        metavar="N",
        help="maximum number of eval items to emit (balanced across categories)",
    )
    gen.add_argument(
        "--category",
        action="append",
        default=None,
        metavar="NAME",
        help=(
            "repeatable category filter (or comma-separated): "
            + ", ".join(EVAL_CATEGORIES)
        ),
    )
    gen.add_argument(
        "--copybook-path",
        action="append",
        default=[],
        metavar="DIR",
        help="repeatable directory searched for COPY members",
    )

    score = sub.add_parser(
        "score",
        help="score predicted answers against a generated eval dataset",
        description=(
            "Compare PREDICTIONS (JSON or JSONL) against DATASET and compute "
            "exact match, set precision/recall/F1, macro averages, and item diffs."
        ),
    )
    score.add_argument("dataset", help="path to generated dataset (JSON or JSONL)")
    score.add_argument(
        "predictions", help="path to model/tool predictions (JSON or JSONL)"
    )
    score.add_argument(
        "--format",
        choices=("text", "markdown", "json"),
        default="text",
        help="output format (default: text)",
    )
    score.add_argument(
        "-o",
        "--out",
        metavar="FILE",
        help="write scorecard to FILE instead of stdout",
    )
    return parser


def _write_output(text: str, out_file: str | None) -> None:
    if out_file is None:
        sys.stdout.write(text)
        return
    target = Path(out_file)
    target.parent.mkdir(parents=True, exist_ok=True)
    write_text(target, text, encoding="utf-8", newline="\n")


def _validate_out_path(out_file: str | None, prog: str) -> bool:
    if out_file is not None and Path(out_file).is_dir():
        print(f"{prog}: error: {out_file} is a directory", file=sys.stderr)
        return False
    return True


def _run_generate(args: argparse.Namespace, prog: str) -> int:
    repo = Path(args.repo)
    if not repo.is_dir():
        print(f"{prog}: error: {repo} is not a directory", file=sys.stderr)
        return 2
    if not _validate_out_path(args.out, prog):
        return 2

    try:
        dataset = generate_eval_dataset(
            repo,
            categories=args.category,
            limit=args.limit,
            copybook_paths=args.copybook_path,
        )
        rendered = dataset.to_jsonl() if args.format == "jsonl" else dataset.to_json()
        _write_output(rendered, args.out)
    except (OSError, ValueError) as exc:
        print(f"{prog}: error: {exc}", file=sys.stderr)
        return 2
    return 0


def _run_score(args: argparse.Namespace, prog: str) -> int:
    dataset_path = Path(args.dataset)
    predictions_path = Path(args.predictions)
    if not dataset_path.is_file():
        print(f"{prog}: error: {dataset_path} is not a file", file=sys.stderr)
        return 2
    if not predictions_path.is_file():
        print(f"{prog}: error: {predictions_path} is not a file", file=sys.stderr)
        return 2
    if not _validate_out_path(args.out, prog):
        return 2

    try:
        dataset = load_eval_dataset(dataset_path)
        predictions = load_eval_predictions(predictions_path)
        report = score_eval_predictions(dataset, predictions)
        if args.format == "json":
            rendered = report.to_json()
        elif args.format == "markdown":
            rendered = report.to_markdown()
        else:
            rendered = report.to_text()
        _write_output(rendered, args.out)
    except (
        OSError,
        ValueError,
        TypeError,
        KeyError,
        json.JSONDecodeError,
        UnicodeDecodeError,
    ) as exc:
        print(f"{prog}: error: {exc}", file=sys.stderr)
        return 2
    return 0


def main(argv: Sequence[str] | None = None, prog: str = "lu bench eval") -> int:
    """Run ``lu bench eval``; 0 when complete, 2 on usage or I/O errors."""
    parser = _build_parser(prog)
    try:
        args = parser.parse_args(list(argv) if argv is not None else None)
    except SystemExit as exc:
        return exc.code if isinstance(exc.code, int) else 2

    if args.action == "generate":
        return _run_generate(args, prog)
    if args.action == "score":
        return _run_score(args, prog)

    parser.print_help(sys.stderr)
    return 2
