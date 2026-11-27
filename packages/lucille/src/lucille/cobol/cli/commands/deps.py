"""``lucille cobol deps``: JSON on stdout, one object per file (a single file:
the object itself). Exit 0, or 2 on a missing file."""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any

from lucille.core.exit_codes import OK, USAGE


def _parser(prog: str) -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog=prog, description="The CALL and COPY dependencies of COBOL programs"
    )
    p.add_argument("files", nargs="+", metavar="FILE", help="Source files")
    p.add_argument(
        "--indent", type=int, default=2, help="JSON indentation (default: 2)"
    )
    return p


def run_deps(argv: list[str], prog: str) -> int:
    from ...deps import deps

    args = _parser(prog).parse_args(argv)
    try:
        entries = deps(args.files)
    except FileNotFoundError as exc:
        print(f"error: file not found: {exc}", file=sys.stderr)
        return USAGE
    out: Any = entries[0] if len(entries) == 1 else entries
    print(json.dumps(out, indent=args.indent or None))
    return OK
