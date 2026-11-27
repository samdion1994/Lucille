#!/usr/bin/env python
"""Fail on functions over the complexity limit that are not in the baseline.

ruff's McCabe check (``C901``) enforces one limit, ``max-complexity`` in
``[tool.ruff.lint.mccabe]`` of ``pyproject.toml`` (12). Hundreds of functions
in ``src/lucille`` were written before the gate covered every language, so this
ratchet runs the check over ``src`` (and the build scripts ``hatch_build.py``
and ``packaging/``) on its own and compares the result with
``complexity-baseline.txt``, one ``path::qualname complexity`` line per
function over the limit:

* a function over the limit that is not in the baseline fails the run;
* a baselined function whose complexity rose fails the run;
* functions that got simpler, or dropped under the limit, are reported so the
  baseline can be tightened with ``--update``, but they never fail the run.

``--update`` only shrinks the baseline: it refuses to add a function or raise
a complexity unless ``--allow-grow`` is given (for a function that moved to
another file, say), and then lists what it added. A moved directory keeps its
entries with ``--rename OLD NEW``, which rewrites path prefixes in the
baseline file, so commit it.

The check runs ``ruff --isolated`` (no config file, so no per-file ignores)
with ``--ignore-noqa``: a ``# noqa: C901`` marker does not hide a function.

Usage::

    python tools/complexity_ratchet.py            # check (CI, pre-commit)
    python tools/complexity_ratchet.py --update   # shrink the baseline after a split
    python tools/complexity_ratchet.py --rename src/lucille/old src/lucille/new

Exit codes: 0 nothing new or worse, 1 new or worse functions, 2 ruff could
not run.
"""

from __future__ import annotations

import argparse
import ast
import json
import re
import subprocess
import sys
import tomllib
from collections import defaultdict
from collections.abc import Iterable
from pathlib import Path

PACKAGE_ROOT = Path(__file__).resolve().parent.parent
BASELINE = PACKAGE_ROOT / "complexity-baseline.txt"
PYPROJECT = PACKAGE_ROOT / "pyproject.toml"
# Checked when present under the root (tests use a root holding only src).
TARGETS = ("src", "hatch_build.py", "packaging")
DEFAULT_LIMIT = 12

# "`name` is too complex (13 > 12)"
_MESSAGE_RE = re.compile(r"^`(?P<name>[^`]+)` is too complex \((?P<cc>\d+) > \d+\)$")
# "path::qualname 13"
_LINE_RE = re.compile(r"^(?P<key>\S+::\S+) (?P<cc>\d+)$")

Entry = tuple[str, int]  # ("path::qualname", complexity)


def max_complexity(pyproject: Path = PYPROJECT) -> int:
    """Return ``[tool.ruff.lint.mccabe] max-complexity`` (12 when absent)."""
    try:
        data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return DEFAULT_LIMIT
    mccabe = data.get("tool", {}).get("ruff", {}).get("lint", {}).get("mccabe", {})
    return int(mccabe.get("max-complexity", DEFAULT_LIMIT))


def _qualnames(source: str) -> dict[int, str]:
    """Map each ``def`` line of ``source`` to the function's qualified name."""
    names: dict[int, str] = {}

    def walk(node: ast.AST, prefix: str) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef):
                qualname = f"{prefix}{child.name}"
                names[child.lineno] = qualname
                walk(child, f"{qualname}.<locals>.")
            elif isinstance(child, ast.ClassDef):
                walk(child, f"{prefix}{child.name}.")
            else:
                walk(child, prefix)

    walk(ast.parse(source), "")
    return names


def parse_ruff(output: str, root: Path = PACKAGE_ROOT) -> list[Entry]:
    """Turn ruff's JSON diagnostics into sorted ``(path::qualname, cc)`` entries.

    Args:
        output: ``ruff check --output-format json`` stdout.
        root: Directory the paths are made relative to.

    Returns:
        One entry per function over the limit (duplicates kept).

    Raises:
        RuntimeError: When ruff reported something other than ``C901``
            (a syntax error, for instance).
    """
    entries: list[Entry] = []
    qualnames: dict[str, dict[int, str]] = {}
    for diag in json.loads(output or "[]"):
        match = _MESSAGE_RE.match(diag.get("message", ""))
        if diag.get("code") != "C901" or not match:
            raise RuntimeError(f"{diag.get('filename')}: {diag.get('message')}")
        filename = Path(diag["filename"])
        try:
            path = filename.resolve().relative_to(root.resolve()).as_posix()
        except ValueError:
            raise RuntimeError(f"{filename} is outside {root}") from None
        if path not in qualnames:
            qualnames[path] = _qualnames(filename.read_text(encoding="utf-8"))
        row = diag["location"]["row"]
        qualname = qualnames[path].get(row, match.group("name"))
        entries.append((f"{path}::{qualname}", int(match.group("cc"))))
    return sorted(entries)


def run_ruff(limit: int, root: Path = PACKAGE_ROOT) -> list[Entry]:
    """Run ruff's C901 check over ``src`` and return the functions over ``limit``.

    Raises:
        RuntimeError: When ruff crashed or could not check a file.
    """
    targets = [t for t in TARGETS if (root / t).exists()]
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "ruff",
            "check",
            *targets,
            "--select",
            "C901",
            "--isolated",
            "--ignore-noqa",
            "--config",
            f"lint.mccabe.max-complexity={limit}",
            "--output-format",
            "json",
            "--exit-zero",
        ],
        cwd=root,
        capture_output=True,
        encoding="utf-8",
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.strip() or proc.stdout.strip() or "ruff failed")
    return parse_ruff(proc.stdout, root)


def format_entries(entries: Iterable[Entry]) -> str:
    """Render entries as baseline file text."""
    return "".join(f"{key} {cc}\n" for key, cc in sorted(entries))


def read_baseline(path: Path) -> list[Entry]:
    """Read the baseline file (missing file = empty baseline).

    Raises:
        ValueError: On a line that is not ``path::qualname complexity``.
    """
    if not path.exists():
        return []
    entries = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        match = _LINE_RE.match(line.strip())
        if not match:
            raise ValueError(f"{path.name}:{number}: not 'path::qualname cc': {line}")
        entries.append((match.group("key"), int(match.group("cc"))))
    return sorted(entries)


def _group(entries: Iterable[Entry]) -> dict[str, list[int]]:
    groups: dict[str, list[int]] = defaultdict(list)
    for key, cc in entries:
        groups[key].append(cc)
    for values in groups.values():
        values.sort(reverse=True)
    return groups


def compare(
    current: list[Entry], baseline: list[Entry]
) -> tuple[list[Entry], list[tuple[str, int, int]], list[Entry]]:
    """Compare this run with the baseline.

    Functions are matched by ``path::qualname``; when a file holds several
    functions of one name (a redefinition), they pair up highest first.

    Returns:
        ``(new, worse, fixed)``: ``new`` functions not in the baseline,
        ``worse`` as ``(key, was, now)`` for baselined functions whose
        complexity rose, ``fixed`` baseline entries that are gone or lower.
    """
    cur, base = _group(current), _group(baseline)
    new: list[Entry] = []
    worse: list[tuple[str, int, int]] = []
    fixed: list[Entry] = []
    for key in sorted(cur.keys() | base.keys()):
        now, was = cur.get(key, []), base.get(key, [])
        for old_cc, new_cc in zip(was, now, strict=False):
            if new_cc > old_cc:
                worse.append((key, old_cc, new_cc))
            elif new_cc < old_cc:
                fixed.append((key, old_cc))
        new.extend((key, cc) for cc in now[len(was) :])
        fixed.extend((key, cc) for cc in was[len(now) :])
    return new, worse, fixed


def _split(key: str) -> tuple[str, str]:
    path, _, qualname = key.partition("::")
    return path, qualname


def rename(baseline: list[Entry], renames: list[tuple[str, str]]) -> list[Entry]:
    """Rewrite baseline paths that start with an OLD prefix to the NEW one."""
    out = []
    for key, cc in baseline:
        path, qualname = _split(key)
        for old, new in renames:
            old, new = old.rstrip("/"), new.rstrip("/")
            if path == old or path.startswith(old + "/"):
                path = new + path[len(old) :]
                break
        out.append((f"{path}::{qualname}", cc))
    return sorted(out)


def report(
    new: list[Entry],
    worse: list[tuple[str, int, int]],
    fixed: list[Entry],
    limit: int,
    baseline_name: str,
) -> int:
    """Print the outcome of a check and return the exit code."""
    if fixed:
        print(
            f"{len(fixed)} baselined function(s) got simpler or are gone. Tighten "
            "the ratchet with `python tools/complexity_ratchet.py --update` and "
            f"commit {baseline_name}."
        )
    if not new and not worse:
        return 0
    if new:
        print(f"{len(new)} function(s) over complexity {limit} not in {baseline_name}:")
        for key, cc in new:
            print(f"  {key} {cc}")
    if worse:
        print(f"{len(worse)} baselined function(s) got more complex:")
        for key, was, now in worse:
            print(f"  {key} {was} -> {now}")
    print(
        f"\nSplit them into helpers until each is at most {limit}. For line "
        "numbers: ruff check src --select C901 --isolated "
        f"--config lint.mccabe.max-complexity={limit}. If a function only "
        "moved or was renamed, use --rename, or --update --allow-grow."
    )
    return 1


def update(
    baseline: Path,
    current: list[Entry],
    new: list[Entry],
    worse: list[tuple[str, int, int]],
    allow_grow: bool,
) -> int:
    """Write ``current`` as the baseline; growing it needs ``allow_grow``."""
    grown = [f"{key} {cc}" for key, cc in new]
    grown += [f"{key} {was} -> {now}" for key, was, now in worse]
    if grown and not allow_grow:
        print(
            f"error: --update would add {len(grown)} function(s) to "
            f"{baseline.name}; split them, or pass --allow-grow if they only moved:",
            file=sys.stderr,
        )
        for line in grown:
            print(f"  {line}", file=sys.stderr)
        return 1
    baseline.write_text(format_entries(current), encoding="utf-8")
    print(f"Baseline written: {len(current)} functions -> {baseline.name}")
    if grown:
        print(f"{len(grown)} function(s) added or raised (--allow-grow):")
        for line in grown:
            print(f"  {line}")
    return 0


def main(argv: list[str] | None = None) -> int:
    """CLI entry point."""
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--update", action="store_true", help="rewrite the baseline")
    parser.add_argument(
        "--allow-grow",
        action="store_true",
        help="let --update add functions or raise complexities",
    )
    parser.add_argument("--baseline", type=Path, default=BASELINE, help="baseline file")
    parser.add_argument(
        "--rename",
        nargs=2,
        action="append",
        default=[],
        metavar=("OLD", "NEW"),
        help="rewrite baseline paths under OLD to NEW and save it (repeatable)",
    )
    args = parser.parse_args(argv)

    try:
        baseline = read_baseline(args.baseline)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    if args.rename:
        baseline = rename(baseline, [(old, new) for old, new in args.rename])
        args.baseline.write_text(format_entries(baseline), encoding="utf-8")
        print(f"Baseline paths renamed in {args.baseline.name}; commit it.")

    limit = max_complexity()
    try:
        current = run_ruff(limit)
    except RuntimeError as exc:
        print(f"error: ruff did not run: {exc}", file=sys.stderr)
        return 2

    new, worse, fixed = compare(current, baseline)
    if args.update:
        return update(args.baseline, current, new, worse, args.allow_grow)

    code = report(new, worse, fixed, limit, args.baseline.name)
    if code == 0:
        print(
            f"complexity ratchet OK: {len(current)} functions over {limit}, "
            f"none new or worse (baseline {args.baseline.name})."
        )
    return code


if __name__ == "__main__":
    raise SystemExit(main())
