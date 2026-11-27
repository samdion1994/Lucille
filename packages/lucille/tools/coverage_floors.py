#!/usr/bin/env python3
"""Per-language coverage floors, checked after a full ``pytest`` run.

``pytest`` enforces one global floor (``--cov-fail-under`` in
``pyproject.toml``). Each language also keeps the floor it had as its own
repository, so a well-covered language cannot hide a drop in another one.
The floors live in ``[tool.lucille.coverage-floors]`` in ``pyproject.toml``.

This reads the ``.coverage`` data file the last ``pytest`` run wrote and
computes, per ``src/lucille/<lang>/`` tree, the same branch-aware percentage
coverage.py reports: (covered lines + covered branches) / (lines + branches).

Usage::

    pytest                            # writes .coverage
    python tools/coverage_floors.py   # exit 1 when a language is under its floor

Exit codes: 0 every floor met, 1 a language is under its floor, 2 no data.
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
import tomllib
from pathlib import Path

PACKAGE_ROOT = Path(__file__).resolve().parent.parent


def read_floors(pyproject: Path = PACKAGE_ROOT / "pyproject.toml") -> dict[str, float]:
    """The ``[tool.lucille.coverage-floors]`` table: language -> percent."""
    with pyproject.open("rb") as fh:
        data = tomllib.load(fh)
    floors = data["tool"]["lucille"]["coverage-floors"]
    return {lang: float(value) for lang, value in floors.items()}


def language_of(path: str) -> str | None:
    """``jcl`` for ``.../src/lucille/jcl/parser.py``; None outside a language."""
    parts = Path(path).as_posix().split("/")
    for i in range(len(parts) - 2):
        if parts[i] == "src" and parts[i + 1] == "lucille":
            return parts[i + 2] if i + 3 < len(parts) else None
    return None


def per_language(report: dict) -> dict[str, float]:  # type: ignore[type-arg]
    """Branch-aware percentages per language from a ``coverage json`` report."""
    totals: dict[str, list[int]] = {}
    for path, entry in report["files"].items():
        lang = language_of(path)
        if lang is None:
            continue
        s = entry["summary"]
        t = totals.setdefault(lang, [0, 0])
        t[0] += s["covered_lines"] + s.get("covered_branches", 0)
        t[1] += s["num_statements"] + s.get("num_branches", 0)
    return {lang: 100.0 * hit / n if n else 100.0 for lang, (hit, n) in totals.items()}


def load_report(data_file: Path) -> dict:  # type: ignore[type-arg]
    """Turn a ``.coverage`` data file into coverage.py's JSON report."""
    import coverage

    cov = coverage.Coverage(
        data_file=str(data_file), config_file=str(PACKAGE_ROOT / "pyproject.toml")
    )
    cov.load()
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "coverage.json"
        cov.json_report(outfile=str(out))
        return json.loads(out.read_text(encoding="utf-8"))  # type: ignore[no-any-return]


def check(percentages: dict[str, float], floors: dict[str, float]) -> list[str]:
    """One message per language under its floor (or missing from the data)."""
    problems = []
    for lang, floor in sorted(floors.items()):
        got = percentages.get(lang)
        if got is None:
            problems.append(f"{lang}: no coverage data (floor {floor:.2f}%)")
        elif got < floor:
            problems.append(f"{lang}: {got:.2f}% is under its floor of {floor:.2f}%")
    return problems


def main(argv: list[str] | None = None) -> int:
    """CLI entry point."""
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "--data-file", type=Path, default=PACKAGE_ROOT / ".coverage", help=".coverage"
    )
    parser.add_argument(
        "--json", type=Path, help="read a `coverage json` report instead"
    )
    args = parser.parse_args(argv)

    if args.json:
        report = json.loads(args.json.read_text(encoding="utf-8"))
    elif args.data_file.exists():
        report = load_report(args.data_file)
    else:
        print(f"error: {args.data_file} not found; run pytest first", file=sys.stderr)
        return 2

    percentages = per_language(report)
    floors = read_floors()
    for lang in sorted(percentages):
        floor = floors.get(lang)
        shown = f"floor {floor:.2f}%" if floor is not None else "no floor"
        print(f"  {lang:6} {percentages[lang]:6.2f}%  ({shown})")
    problems = check(percentages, floors)
    for problem in problems:
        print(f"FAIL {problem}")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
