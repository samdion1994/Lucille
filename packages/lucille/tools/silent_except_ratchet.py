#!/usr/bin/env python
"""Fail on catch-all handlers that swallow the error and are not in the baseline.

ruff's ``BLE001`` (blind except) finds every ``except Exception`` or
``except BaseException`` that neither re-raises nor logs with
``logging.exception``. Many of those are fine: they log at debug, warn, keep
the error in a caveat or a report, or hand it back to the caller. This
ratchet runs ``BLE001`` over ``src`` (and the build scripts ``hatch_build.py``
and ``packaging/``) on its own, keeps the handlers that do none of that (the
*silent* ones), and compares the count per function with
``silent-except-baseline.txt``, one ``path::qualname count`` line per
function (``<module>`` for a handler outside any function):

* a function with more silent handlers than its baseline line fails the run;
* functions with fewer, or none left, are reported so the baseline can be
  tightened with ``--update``, but they never fail the run.

A handler is *not* silent when its body raises, reads the bound exception
(``except Exception as exc: caveats.append(str(exc))``), calls a logging
method (``debug``, ``info``, ``warning``, ``error``, ``exception``,
``critical``, ``log``) on something named like a logger (``logger``,
``self._log``, ``logging``), calls ``warnings.warn`` or ``warn``, or calls
``print``. Code in a function or lambda defined inside the handler does not
count. A handler directly in a class body belongs to the class. The cheapest fix for a best-effort fallback is one line::

    except Exception:  # an odd operand is not an error
        logger.debug("cannot resolve %s", name, exc_info=True)
        return None

ruff runs with ``--isolated --ignore-noqa``, so a ``# noqa: BLE001`` marker
hides nothing; the text after it is only the reason. ``--update`` only
shrinks the baseline unless ``--allow-grow`` is given (for a function that
moved). ``--rename OLD NEW`` rewrites path prefixes in the baseline.

Usage::

    python tools/silent_except_ratchet.py            # check (CI, pre-commit)
    python tools/silent_except_ratchet.py --update   # shrink the baseline
    python tools/silent_except_ratchet.py --rename src/lucille/old src/lucille/new

Exit codes: 0 nothing new, 1 new silent handlers, 2 ruff could not run.
"""

from __future__ import annotations

import argparse
import ast
import json
import subprocess
import sys
from collections import Counter
from collections.abc import Iterator
from pathlib import Path

if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from complexity_ratchet import (  # noqa: E402
    Entry,
    compare,
    format_entries,
    read_baseline,
    rename,
    update,
)

PACKAGE_ROOT = Path(__file__).resolve().parent.parent
BASELINE = PACKAGE_ROOT / "silent-except-baseline.txt"
# Checked when present under the root (tests use a root holding only src).
TARGETS = ("src", "hatch_build.py", "packaging")
MODULE = "<module>"

# Calls that make a handler visible: logger methods, warnings.warn, print.
_LOG_METHODS = frozenset(
    {"debug", "info", "warning", "error", "exception", "critical", "log", "warn"}
)
_VISIBLE_NAMES = frozenset({"print", "warn"})
_SCOPES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)


def _same_scope(stmts: list[ast.stmt]) -> Iterator[ast.AST]:
    """Every node under ``stmts`` outside nested functions, lambdas and classes."""
    stack: list[ast.AST] = [s for s in stmts if not isinstance(s, _SCOPES)]
    while stack:
        node = stack.pop()
        yield node
        stack.extend(
            c for c in ast.iter_child_nodes(node) if not isinstance(c, _SCOPES)
        )


def _is_logger(node: ast.expr) -> bool:
    """True for ``logger``, ``log``, ``LOGGER``, ``self._logger``, ``logging``…"""
    if isinstance(node, ast.Name):
        name = node.id
    elif isinstance(node, ast.Attribute):
        name = node.attr
    else:
        return False
    name = name.lower()
    return "log" in name or name == "warnings"


def _is_visible_call(call: ast.Call) -> bool:
    func = call.func
    if isinstance(func, ast.Attribute):
        return func.attr in _LOG_METHODS and _is_logger(func.value)
    return isinstance(func, ast.Name) and func.id in _VISIBLE_NAMES


def is_silent(handler: ast.ExceptHandler) -> bool:
    """True when ``handler`` swallows the error without a trace.

    Visible handlers raise, read the bound exception, call a logging method on
    a logger (``logger.debug``, ``self._log.warning``, ``logging.info``), or
    call ``warnings.warn``, ``warn`` or ``print``. Code in a function, lambda
    or class defined inside the handler does not count: it may never run.
    """
    for node in _same_scope(handler.body):
        if isinstance(node, ast.Raise):
            return False
        if (
            handler.name
            and isinstance(node, ast.Name)
            and isinstance(node.ctx, ast.Load)
            and node.id == handler.name
        ):
            return False
        if isinstance(node, ast.Call) and _is_visible_call(node):
            return False
    return True


def _handlers(tree: ast.AST) -> Iterator[tuple[ast.ExceptHandler, str]]:
    """Each ``except`` handler of ``tree`` with its enclosing qualname.

    The owner is the innermost function, else the class whose body holds the
    handler, else ``<module>``.
    """

    def walk(
        node: ast.AST, prefix: str, owner: str
    ) -> Iterator[tuple[ast.ExceptHandler, str]]:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef):
                qualname = f"{prefix}{child.name}"
                yield from walk(child, f"{qualname}.<locals>.", qualname)
            elif isinstance(child, ast.ClassDef):
                qualname = f"{prefix}{child.name}"
                yield from walk(child, f"{qualname}.", qualname)
            else:
                if isinstance(child, ast.ExceptHandler):
                    yield child, owner
                yield from walk(child, prefix, owner)

    yield from walk(tree, "", MODULE)


def silent_handlers(path: Path, rows: set[int]) -> list[tuple[str, int]]:
    """``(qualname, line)`` of each silent handler whose type ruff flagged.

    Args:
        path: The Python file.
        rows: Lines on which ruff reported ``BLE001``.
    """
    found = []
    for handler, owner in _handlers(ast.parse(path.read_text(encoding="utf-8"))):
        if handler.type is None:
            continue  # bare except: E722 in the main ruff run
        span = range(handler.type.lineno, (handler.type.end_lineno or 0) + 1)
        if rows.intersection(span) and is_silent(handler):
            found.append((owner, handler.lineno))
    return found


def parse_ruff(output: str, root: Path = PACKAGE_ROOT) -> list[tuple[str, int]]:
    """Turn ruff's ``BLE001`` diagnostics into ``(path::qualname, line)`` pairs.

    Raises:
        RuntimeError: When ruff reported something other than ``BLE001``
            (a syntax error, for instance).
    """
    rows: dict[Path, set[int]] = {}
    for diag in json.loads(output or "[]"):
        if diag.get("code") != "BLE001":
            raise RuntimeError(f"{diag.get('filename')}: {diag.get('message')}")
        rows.setdefault(Path(diag["filename"]), set()).add(diag["location"]["row"])
    found = []
    for filename, lines in rows.items():
        try:
            rel = filename.resolve().relative_to(root.resolve()).as_posix()
        except ValueError:
            raise RuntimeError(f"{filename} is outside {root}") from None
        found += [(f"{rel}::{q}", n) for q, n in silent_handlers(filename, lines)]
    return sorted(found)


def run_ruff(root: Path = PACKAGE_ROOT) -> list[tuple[str, int]]:
    """Run ruff's ``BLE001`` over ``src``; return each silent handler.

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
            "BLE001",
            "--isolated",
            "--ignore-noqa",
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


def count(handlers: list[tuple[str, int]]) -> list[Entry]:
    """One ``(path::qualname, n)`` entry per function holding silent handlers."""
    return sorted(Counter(key for key, _ in handlers).items())


def report(
    handlers: list[tuple[str, int]],
    new: list[Entry],
    worse: list[tuple[str, int, int]],
    fixed: list[Entry],
    baseline_name: str,
) -> int:
    """Print the outcome of a check and return the exit code."""
    if fixed:
        print(
            f"{len(fixed)} baselined function(s) swallow fewer errors. Tighten the "
            "ratchet with `python tools/silent_except_ratchet.py --update` and "
            f"commit {baseline_name}."
        )
    if not new and not worse:
        return 0
    by_key: dict[str, list[int]] = {}
    for key, line in handlers:
        by_key.setdefault(key, []).append(line)
    if new:
        print(f"Catch-all handlers that swallow the error, not in {baseline_name}:")
        for key, _ in new:
            path, _, qualname = key.partition("::")
            for line in by_key.get(key, []):
                print(f"  {path}:{line} in {qualname}")
    if worse:
        print("Baselined functions that swallow more errors (find the new one):")
        for key, was, now in worse:
            path, _, qualname = key.partition("::")
            lines = ", ".join(str(n) for n in by_key.get(key, []))
            print(f"  {path} in {qualname}: {was} -> {now} (lines {lines})")
    print(
        "\nLog it (logger.debug(..., exc_info=True)), keep it in the report's "
        "caveats, re-raise, or catch the exceptions you expect instead of "
        "Exception. If a function only moved or was renamed, use --rename, or "
        "--update --allow-grow."
    )
    return 1


def main(argv: list[str] | None = None) -> int:
    """CLI entry point."""
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--update", action="store_true", help="rewrite the baseline")
    parser.add_argument(
        "--allow-grow",
        action="store_true",
        help="let --update add functions or raise counts",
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

    try:
        handlers = run_ruff()
    except RuntimeError as exc:
        print(f"error: ruff did not run: {exc}", file=sys.stderr)
        return 2

    current = count(handlers)
    new, worse, fixed = compare(current, baseline)
    if args.update:
        return update(args.baseline, current, new, worse, args.allow_grow)

    code = report(handlers, new, worse, fixed, args.baseline.name)
    if code == 0:
        print(
            f"silent-except ratchet OK: {len(handlers)} silent catch-all "
            f"handler(s) in {len(current)} function(s), none new "
            f"(baseline {args.baseline.name})."
        )
    return code


if __name__ == "__main__":
    raise SystemExit(main())
