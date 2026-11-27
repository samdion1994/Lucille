"""Run the benchmark from the command line.

    python tools/aibench/aibench.py CORPUS [--arm raw|lucille|both]
        [--engine scripted|openai] [--max-turns N] [--root DIR]
        [--out report.json] [--format markdown|json]

Exit codes: 0 when the run completes (wrong answers are metrics, not
failures); 2 for usage and corpus errors. Needs the workspace venv: with the
scripted engine the lucille arm executes its tool calls for real.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

if __package__ in (None, ""):  # run as a script: make the package importable
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from aibench.engines import (  # noqa: E402
    DEFAULT_MAX_TURNS,
    ScriptedEngine,
    openai_engine_from_env,
)
from aibench.model import CorpusError, load_corpus  # noqa: E402
from aibench.report import to_markdown, write_json  # noqa: E402
from aibench.runner import ARMS, run_benchmark  # noqa: E402

PROG = "aibench"


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog=PROG,
        description=(
            "Benchmark an AI agent on a legacy codebase with and without the "
            "lucille tools: same tasks, two toolsets, tokens and findings "
            "compared. See design/workspace/2026-11-27-ai-benchmark.md."
        ),
        allow_abbrev=False,
    )
    p.add_argument("corpus", help="A corpus directory (tasks.json + root/)")
    p.add_argument(
        "--arm",
        choices=("raw", "lucille", "both"),
        default="both",
        help="Which toolset(s) to run (default: both)",
    )
    p.add_argument(
        "--engine",
        choices=("scripted", "openai"),
        default="scripted",
        help="scripted: canned tool decisions, real executions, offline; "
        "openai: a live OpenAI-compatible server (AIBENCH_MODEL "
        "and friends)",
    )
    p.add_argument(
        "--max-turns",
        type=int,
        default=DEFAULT_MAX_TURNS,
        metavar="N",
        help="Tool turns one task may spend (default: 12)",
    )
    p.add_argument(
        "--root",
        default=None,
        metavar="DIR",
        help="Work over this checkout instead of the corpus's own root",
    )
    p.add_argument(
        "--out",
        default=None,
        metavar="FILE",
        help="Also write the full document as JSON to FILE",
    )
    p.add_argument(
        "--format",
        choices=("markdown", "json"),
        default="markdown",
        help="stdout report format (default: markdown)",
    )
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(sys.argv[1:] if argv is None else list(argv))
    corpus_dir = Path(args.corpus)
    if not corpus_dir.is_dir():
        print(f"error: corpus is not a directory: {corpus_dir}", file=sys.stderr)
        return 2
    try:
        corpus = load_corpus(corpus_dir)
    except CorpusError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    arms = ARMS if args.arm == "both" else (args.arm,)
    if args.engine == "openai":
        engine = openai_engine_from_env()
        model = engine.model
    else:
        engine = ScriptedEngine(corpus_dir / "scripts")
        model = None
    document = run_benchmark(
        corpus,
        engine,
        arms=arms,
        max_turns=max(1, args.max_turns),
        engine_name=args.engine,
        model_name=model,
        root_override=Path(args.root) if args.root else None,
    )
    if args.out:
        write_json(document, Path(args.out))
    if args.format == "json":
        import json

        print(json.dumps(document, indent=2, default=str))
    else:
        print(to_markdown(document))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
