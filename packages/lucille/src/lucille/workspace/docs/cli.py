"""``lu docs [--out DIR] [--db FILE] [--repo DIR] [--format text|json]``.

Writes the pages of :mod:`lucille.workspace.docs.pages` under ``--out``
(default ``./.lucille/docs``). The database is found as ``lu metrics`` finds
it: the default one is scanned when missing and brought up to date
otherwise, a named one is read as it is.

Only files this command wrote are touched: each page opens with
``pages.MARKER``. A file in the way that lacks it stops the run (exit 2,
nothing written); a marked page under ``programs/`` or ``jobs/`` that no
longer has a member (a program deleted or renamed) is removed, as is a
marked ``data.md`` or ``copybooks.md`` with nothing left to list. A page whose
text did not change is not rewritten.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from lucille.core import workdir
from lucille.scan import api as scan_api
from lucille.workspace.docs import book as book_module
from lucille.workspace.docs import pages as pages_module

DEFAULT_OUT = f"{workdir.DIR}/docs"
#: Where an older version wrote by default: left as it is, with a note.
OLD_OUT = "lucille-docs"


def _parser(prog: str) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=prog,
        description=(
            "Write documentation for a checkout as Markdown: one page per "
            "program and per job (what it is for, what starts it, what it "
            "calls, the data it reads and writes, its business rules, its "
            "measures) and an index. Everything comes from the `lu scan` "
            "database, so running it again brings the pages up to date."
        ),
    )
    parser.add_argument(
        "folder",
        nargs="?",
        default=None,
        metavar="FOLDER",
        help="the checkout to document, as `lu scan FOLDER` takes it: its "
        "database and pages go under FOLDER/.lucille (default: --repo)",
    )
    parser.add_argument(
        "--out",
        default=None,
        metavar="DIR",
        help=f"the folder to write (default: FOLDER/{DEFAULT_OUT}, else ./{DEFAULT_OUT})",
    )
    parser.add_argument(
        "--db",
        default=None,
        metavar="FILE",
        help=f"the database `lu scan` wrote, read as it is (default: "
        f"./{scan_api.DEFAULT_DB}, scanned from --repo when missing and "
        "brought up to date otherwise)",
    )
    parser.add_argument(
        "--repo",
        default=".",
        metavar="DIR",
        help="the repository to scan when the default database does not exist",
    )
    parser.add_argument(
        "--format", choices=("text", "json"), default="text", help="output format"
    )
    return parser


def _is_ours(path: Path) -> bool:
    try:
        with path.open("r", encoding="utf-8", errors="replace") as f:
            return f.readline().rstrip("\r\n") == pages_module.MARKER
    except OSError:
        return False


def in_the_way(out: Path, pages: dict[str, str]) -> list[str]:
    """The page paths where a file `lu docs` did not write already sits."""
    return [
        name
        for name in sorted(pages)
        if (out / name).exists() and not _is_ours(out / name)
    ]


def leading_out(out: Path, pages: dict[str, str]) -> list[str]:
    """The paths `lu docs` would write or clean up under *out* that a link
    leads out of *out* (a linked page, or a linked ``programs`` folder)."""
    names = sorted({*pages, *pages_module.ROOT_PAGES, "programs", "jobs"})
    base = out.resolve()
    return [name for name in names if not (out / name).resolve().is_relative_to(base)]


def write(out: Path, pages: dict[str, str]) -> dict[str, int]:
    """Write *pages* under *out* (module doc); how many pages were
    ``written``, left ``unchanged`` and ``removed``."""
    counts = {"written": 0, "unchanged": 0, "removed": 0}
    for name, text in pages.items():
        path = out / name
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.is_file() and path.read_text(encoding="utf-8") == text:
            counts["unchanged"] += 1
            continue
        path.write_text(text, encoding="utf-8", newline="\n")
        counts["written"] += 1
    gone = [out / name for name in pages_module.ROOT_PAGES if name not in pages]
    for folder in ("programs", "jobs"):
        gone += [
            path
            for path in sorted((out / folder).glob("*.md"))
            if f"{folder}/{path.name}" not in pages
        ]
    for path in gone:
        if path.is_file() and _is_ours(path):
            path.unlink()
            counts["removed"] += 1
    return counts


def _report(
    out: Path, book: book_module.Book, counts: dict[str, int]
) -> dict[str, Any]:
    return {
        "out": str(out),
        "index": str(out / "index.md"),
        "programs": len(book.paged("programs")),
        "jobs": len(book.paged("jobs")),
        "pages": counts["written"] + counts["unchanged"],
        **counts,
        "not_read_whole": sum(m.status != "ok" for m in book.members.values()),
        "changed_since_scan": len(book.stale),
    }


def _text(report: dict[str, Any]) -> str:
    lines = [
        f"wrote {report['programs']} program pages and {report['jobs']} job pages "
        f"to {report['out']} ({report['pages']} pages: {report['written']} written, "
        f"{report['unchanged']} unchanged, {report['removed']} removed)",
        f"start at {report['index']}",
    ]
    if report["not_read_whole"]:
        lines.append(f"{report['not_read_whole']} files were not read whole")
    if report["changed_since_scan"]:
        lines.append(
            f"{report['changed_since_scan']} files changed since the scan: "
            "run `lu scan` again"
        )
    return "\n".join(lines)


def _run(con: scan_api.DbConnection, args: argparse.Namespace, prog: str) -> int:
    book = book_module.load(con)
    pages = pages_module.build(book)
    out = Path(args.out)
    if args.out == DEFAULT_OUT:
        workdir.note_old_output(OLD_OUT, out, prog)
    if getattr(args, "default_out", False):
        # the default output is in the folder: a link inside it must not
        # send a page elsewhere (an explicit --out is the user's choice)
        leaving = leading_out(out, pages)
        if leaving:
            print(
                f"{prog}: {', '.join(leaving[:5])} under {out} leads out of it: "
                "pass --out",
                file=sys.stderr,
            )
            return 2
    blocked = in_the_way(out, pages)
    if blocked:
        shown = ", ".join(blocked[:5]) + (" ..." if len(blocked) > 5 else "")
        print(
            f"{prog}: {out} holds files `lu docs` did not write ({shown}): "
            "pass another --out",
            file=sys.stderr,
        )
        return 2
    report = _report(out, book, write(out, pages))
    print(json.dumps(report, indent=2) if args.format == "json" else _text(report))
    return 0


def _stays_in(path: Path, base: Path) -> bool:
    """Whether *path*, links followed, is inside *base*."""
    return path.resolve().is_relative_to(base.resolve())


def main(argv: Sequence[str], prog: str = "lu docs") -> int:
    """Run ``lu docs``."""
    try:
        args = _parser(prog).parse_args(list(argv))
    except SystemExit as exc:
        return exc.code if isinstance(exc.code, int) else 2
    default_db = None
    if args.folder is not None:
        args.repo = args.folder
    if args.folder is not None and args.db is None:
        # the folder's database as `lu docs` run there finds it (an old
        # lucille-connections.db at its top is moved in and reused); an
        # explicit --db leaves the folder's own databases alone
        default_db = workdir.default_db(args.folder)
        if not _stays_in(default_db, Path(args.folder)):
            # a database linked from elsewhere is another checkout's: it
            # would be scanned into and its facts published as this one's
            print(
                f"{prog}: {default_db} leads out of {Path(args.folder).resolve()}: "
                "pass --db",
                file=sys.stderr,
            )
            return 2
    if args.out is None:
        base = Path(args.folder) if args.folder is not None else Path()
        args.out = str(base / DEFAULT_OUT)
        args.default_out = True
        if not _stays_in(Path(args.out), base):
            # a .lucille folder linked elsewhere would put the pages there
            print(
                f"{prog}: {args.out} leads out of {base.resolve()}: pass --out",
                file=sys.stderr,
            )
            return 2
    con = scan_api.open_metrics_database(args.db, args.repo, default_db)
    if isinstance(con, str):
        print(f"{prog}: {con}", file=sys.stderr)
        return 2
    try:
        # one snapshot: on PostgreSQL each SELECT would see the latest scan
        with scan_api.read_snapshot(con):
            return _run(con, args, prog)
    except scan_api.DB_ERRORS as exc:
        print(f"{prog}: cannot read the database: {exc}", file=sys.stderr)
        return 2
    except OSError as exc:
        print(f"{prog}: cannot write {args.out}: {exc}", file=sys.stderr)
        return 2
    finally:
        con.close()
