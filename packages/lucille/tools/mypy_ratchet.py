#!/usr/bin/env python
"""Fail only on mypy errors that are not in the committed baseline.

``mypy`` (strict, over ``src/lucille``) still reports known errors in every
language, so a plain ``mypy`` gate would always be red. This ratchet runs mypy
with the ``[tool.mypy]`` config from ``pyproject.toml``, normalises every error line by
dropping its line/column numbers (so unrelated edits that shift code do not
count as new errors), and compares the result with ``mypy-baseline.txt``:

* an error line that is not in the baseline (or appears more often than the
  baseline records for that file) fails the run;
* errors that disappeared are reported so the baseline can be tightened with
  ``--update``, but they never fail the run;
* an error whose file moved is not new: when a baselined file no longer
  exists, its errors count as known at a new path *with the same file name*
  that reports the same message. ``--rename OLD NEW`` maps a path prefix
  explicitly (a directory move, a renamed file, or a file that still exists
  as a re-export shim) and rewrites the baseline file, so commit it.

mypy runs with ``--platform linux``, so the result does not depend on the
machine: on Windows, strict mypy flags the POSIX-only branches as unreachable.

Usage::

    python tools/mypy_ratchet.py            # check (CI)
    python tools/mypy_ratchet.py --update   # rewrite the baseline after fixing errors
    python tools/mypy_ratchet.py --rename src/lucille/old src/lucille/new  # saves baseline

Exit codes: 0 no new errors, 1 new errors, 2 mypy could not run.

The baseline must be produced with the mypy version pinned in the ``dev``
dependency group of ``pyproject.toml``.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from collections import Counter
from collections.abc import Callable
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
BASELINE = REPO_ROOT / "mypy-baseline.txt"

# path:line[:col]: error: message  [code]
_ERROR_RE = re.compile(r"^(?P<path>[^:\n]+):\d+(?::\d+)?: error: (?P<rest>.*)$")


def normalize(output: str) -> list[str]:
    """Return mypy's error lines without line/column numbers, sorted.

    Args:
        output: Raw mypy stdout.

    Returns:
        One ``path: error: message [code]`` entry per error (duplicates kept).
    """
    errors = []
    for line in output.splitlines():
        match = _ERROR_RE.match(line.strip())
        if match:
            path = match.group("path").replace("\\", "/")
            errors.append(f"{path}: error: {match.group('rest').strip()}")
    return sorted(errors)


def run_mypy(targets: list[str]) -> list[str]:
    """Run mypy on ``targets`` from the repo root and return normalised errors.

    Raises:
        RuntimeError: When mypy crashed or reported a usage/config error.
    """
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "mypy",
            *targets,
            "--platform",
            "linux",
            "--no-error-summary",
            "--no-pretty",
        ],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    # 0 = clean, 1 = type errors found; anything else is a crash or bad config.
    if proc.returncode not in (0, 1):
        raise RuntimeError(proc.stderr.strip() or proc.stdout.strip() or "mypy failed")
    return normalize(proc.stdout)


def read_baseline(path: Path) -> list[str]:
    """Read the baseline file (missing file = empty baseline)."""
    if not path.exists():
        return []
    return [
        line for line in path.read_text(encoding="utf-8").splitlines() if line.strip()
    ]


def _name(path: str) -> str:
    return path.rsplit("/", 1)[-1]


def _split(line: str) -> tuple[str, str]:
    path, _, message = line.partition(": error: ")
    return path, message


def rename(baseline: list[str], renames: list[tuple[str, str]]) -> list[str]:
    """Rewrite baseline paths that start with an OLD prefix to the NEW one."""
    out = []
    for line in baseline:
        path, message = _split(line)
        for old, new in renames:
            old, new = old.rstrip("/"), new.rstrip("/")
            if path == old or path.startswith(old + "/"):
                path = new + path[len(old) :]
                break
        out.append(f"{path}: error: {message}")
    return out


def match_moves(
    new: list[str], fixed: list[str], exists: Callable[[str], bool]
) -> tuple[list[str], list[str]]:
    """Drop new errors that are fixed errors of a file that no longer exists.

    A new error is excused only by a gone error with the same message *and*
    the same file name (``a/x.py`` moved to ``b/x.py``), so deleting one
    module cannot hide unrelated new errors elsewhere.

    Args:
        new: Error lines not in the baseline.
        fixed: Baseline lines no longer reported.
        exists: Whether a baseline path still exists.

    Returns:
        ``(new, fixed)`` without the pairs that only moved.
    """
    gone: Counter[tuple[str, str]] = Counter()
    for line in fixed:
        path, message = _split(line)
        if not exists(path):
            gone[_name(path), message] += 1
    still_new = []
    moved: Counter[tuple[str, str]] = Counter()
    for line in new:
        path, message = _split(line)
        key = (_name(path), message)
        if gone[key] > moved[key]:
            moved[key] += 1
        else:
            still_new.append(line)
    still_fixed = []
    for line in fixed:
        path, message = _split(line)
        key = (_name(path), message)
        if moved[key] and not exists(path):
            moved[key] -= 1
        else:
            still_fixed.append(line)
    return still_new, still_fixed


def compare(current: list[str], baseline: list[str]) -> tuple[list[str], list[str]]:
    """Return (new, fixed) error lines, counting duplicates.

    Args:
        current: Normalised errors from this run.
        baseline: Normalised errors recorded in the baseline.

    Returns:
        ``new`` holds lines seen more often than in the baseline, ``fixed``
        lines seen less often.
    """
    cur, base = Counter(current), Counter(baseline)
    new = sorted((cur - base).elements())
    fixed = sorted((base - cur).elements())
    return new, fixed


def main(argv: list[str] | None = None) -> int:
    """CLI entry point."""
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--update", action="store_true", help="rewrite the baseline")
    parser.add_argument("--baseline", type=Path, default=BASELINE, help="baseline file")
    parser.add_argument(
        "--rename",
        nargs=2,
        action="append",
        default=[],
        metavar=("OLD", "NEW"),
        help="rewrite baseline paths under OLD to NEW and save it (repeatable)",
    )
    parser.add_argument(
        "targets",
        nargs="*",
        default=[],
        help="paths to check (default: [tool.mypy] files)",
    )
    args = parser.parse_args(argv)

    if args.rename:
        renamed = rename(read_baseline(args.baseline), [tuple(r) for r in args.rename])
        args.baseline.write_text(
            "".join(f"{line}\n" for line in sorted(renamed)), encoding="utf-8"
        )
        print(f"Baseline paths renamed in {args.baseline.name}; commit it.")

    try:
        current = run_mypy(args.targets)
    except RuntimeError as exc:
        print(f"error: mypy did not run: {exc}", file=sys.stderr)
        return 2

    if args.update:
        args.baseline.write_text(
            "".join(f"{line}\n" for line in current), encoding="utf-8"
        )
        print(f"Baseline written: {len(current)} errors -> {args.baseline.name}")
        return 0

    baseline = read_baseline(args.baseline)
    new, fixed = compare(current, baseline)
    new, fixed = match_moves(new, fixed, lambda path: (REPO_ROOT / path).exists())
    if fixed:
        print(
            f"{len(fixed)} baseline error(s) no longer reported. Tighten the ratchet with "
            "`python tools/mypy_ratchet.py --update` and commit mypy-baseline.txt."
        )
    if new:
        print(f"{len(new)} new mypy error(s) not in {args.baseline.name}:")
        for line in new:
            print(f"  {line}")
        print(
            "\nFix them (run `mypy` for line numbers). If an error is only a moved or "
            "reworded existing one, regenerate the baseline with --update."
        )
        return 1

    print(
        f"mypy ratchet OK: {len(current)} errors, none new (baseline {args.baseline.name})."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
