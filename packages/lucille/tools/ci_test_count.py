#!/usr/bin/env python3
"""Check that the sharded CI test jobs together ran every collected test.

Usage: ``python tools/ci_test_count.py junit-*.xml`` from ``packages/lucille``.
Collects the whole suite (``pytest --collect-only``) and compares its node ids
with the test cases in the JUnit reports the test jobs wrote. Exit 1 when a
collected test is in no report, or in more than one.
"""

from __future__ import annotations

import argparse
import collections
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

PACKAGE_ROOT = Path(__file__).resolve().parent.parent


def collected() -> list[str]:
    """Node ids of the whole suite, as ``pytest --collect-only -q`` lists them."""
    out = subprocess.run(
        [sys.executable, "-m", "pytest", "--collect-only", "-q", "--no-cov"],
        cwd=PACKAGE_ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    # The node ids come first; a blank line separates them from the summary
    # and the warnings, which can repeat node ids.
    ids = out.split("\n\n", 1)[0]
    return [line for line in ids.splitlines() if "::" in line]


def reported(reports: list[Path]) -> collections.Counter[str]:
    """How many times each test case appears across the JUnit *reports*.

    A module skipped at import time is reported as a case with no class
    name; it has no collected test, so it is not counted.
    """
    seen: collections.Counter[str] = collections.Counter()
    for report in reports:
        for case in ET.parse(report).iter("testcase"):
            classname = case.get("classname") or ""
            if classname:
                seen[classname + "::" + (case.get("name") or "")] += 1
    return seen


def junit_key(nodeid: str) -> str:
    """The ``classname::name`` pytest's JUnit writer gives *nodeid*."""
    head, bracket, params = nodeid.partition("[")
    path, _, rest = head.partition("::")
    *classes, name = rest.split("::")
    module = path.removesuffix(".py").replace("/", ".")
    return ".".join([module, *classes]) + "::" + name + bracket + params


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("reports", nargs="+", type=Path)
    args = parser.parse_args(argv)

    expected = collections.Counter(junit_key(n) for n in collected())
    seen = reported(args.reports)
    missing = sorted(expected - seen)
    extra = sorted(seen - expected)
    print(f"collected {sum(expected.values())}, reported {sum(seen.values())}")
    for key in missing[:50]:
        print(f"MISSING {key}")
    for key in extra[:50]:
        print(f"EXTRA {key}")
    return 1 if missing or extra else 0


if __name__ == "__main__":
    raise SystemExit(main())
