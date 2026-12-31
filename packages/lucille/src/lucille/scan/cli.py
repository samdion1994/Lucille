"""``lu scan <repo> [--db FILE] [--incremental] [--jobs N] [--suffix-only]
[--no-progress] [-v|-vv|-vvv|--debug|--trace] [--heartbeat SECONDS] [--log-file FILE]``: the scanner's command
line."""

from __future__ import annotations

import argparse
import contextlib
import errno
import logging
import os
import sqlite3
import stat
import sys
import tempfile
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from typing import TextIO

from lucille.core import workdir
from lucille.core.db import (
    DB_URL_ENV,
    DatabaseError,
    is_postgres_url,
    redact_db_url,
    resolve_db,
)
from lucille.scan import timing
from lucille.scan.entry_points import KINDS as ENTRY_KINDS
from lucille.scan.model import RESOLUTIONS, ScanSummary
from lucille.scan.nearest import TIE
from lucille.scan.progress import ProgressLine
from lucille.scan.runner import configured_extensions, scan_repository

#: The default database, relative to the current directory: its ``.lucille/``.
DEFAULT_DB = workdir.DEFAULT_DB


def default_db() -> Path:
    """The default database (``./.lucille/lucille-connections.db``), an older
    version's ``./lucille-connections.db`` moved there first."""
    return workdir.default_db(".")


def _parser(prog: str) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=prog,
        description=(
            "Scan a repository's COBOL, copybooks, JCL, PL/I, assembler, REXX "
            "and definition members (CSD, BMS, DDL, DBD, PSB) and write the "
            "connections between them (calls, includes, executes, datasets, "
            "tables, files, IMS segments) to a SQLite or PostgreSQL database, "
            "rebuilt from scratch unless --incremental."
        ),
    )
    parser.add_argument(
        "repo",
        nargs="?",
        default=".",
        help="the repository (a directory) to scan (default: the current directory)",
    )
    parser.add_argument(
        "--db",
        default=None,
        metavar="FILE|URL",
        help=(
            f"the SQLite file or PostgreSQL URL (postgresql://...) to write "
            f"(default: ${DB_URL_ENV}, [scan].db in lucille.toml, or "
            f"./{DEFAULT_DB}); replaced if it exists"
        ),
    )
    parser.add_argument(
        "--incremental",
        action="store_true",
        help=(
            "reuse the existing database's extraction of unchanged files and "
            "re-extract only changed and new ones (a full rebuild when there "
            "is no database or it has another schema version)"
        ),
    )
    parser.add_argument(
        "--no-results",
        action="store_true",
        help=(
            "do not store each COBOL program's analysis results (data items, "
            "field flows, its part of the call graph): the scan is faster, and "
            "the first question about the whole checkout parses every program"
        ),
    )
    parser.add_argument(
        "--suffix-only",
        action="store_true",
        help=(
            "scan only files with a known suffix (.cbl, .cpy, .jcl, ...); by "
            "default a file without an extension is scanned when its content "
            "is COBOL, a copybook, JCL, PL/I, assembler or REXX"
        ),
    )
    parser.add_argument(
        "--no-progress",
        action="store_true",
        help=(
            "do not show the percent-complete line on stderr (shown by "
            "default: in place on a terminal, every 10%% elsewhere)"
        ),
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
        "--import-stats",
        type=Path,
        default=None,
        metavar="PATH",
        help=(
            "Import production runtime execution stats "
            "(CSV or JSON: SMF, CICS, JCL, DB2)"
        ),
    )
    _add_logging(parser)
    return parser


def _add_logging(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "-v",
        "--verbose",
        action="count",
        default=0,
        help=(
            "log on stderr where the time goes: each phase and database step "
            "with its seconds, and the slowest files to extract; -vv logs "
            "every file's time and every debug message too (as --debug); "
            "-vvv also logs each step as it starts (as --trace); "
            "add --jobs 1 to see the parsers' own messages on every system"
        ),
    )
    parser.add_argument(
        "--debug",
        action="store_true",
        help="log everything, as -vv",
    )
    parser.add_argument(
        "--trace",
        action="store_true",
        help=(
            "log below debug, as -vvv: every file as it is read or handed to "
            "a worker, every preprocessor call, and the scanning process's "
            "stacks with each heartbeat"
        ),
    )
    parser.add_argument(
        "--heartbeat",
        type=_seconds,
        default=timing.HEARTBEAT_SECONDS,
        metavar="SECONDS",
        help=(
            "with -v, --debug, --trace or --log-file: every SECONDS, log the "
            "step running and what it is on (the files the workers hold, the "
            "results commands still running and their last log line); "
            "default %(default)g, 0 for none"
        ),
    )
    parser.add_argument(
        "--log-file",
        type=Path,
        default=None,
        metavar="FILE",
        help=(
            "write the -v/--debug log to FILE instead of stderr (warnings "
            "still go to stderr); alone, it logs as -v. FILE must end in .log"
        ),
    )


def _seconds(value: str) -> float:
    try:
        number = float(value)
    except ValueError:
        number = -1.0
    if not number >= 0 or number == float("inf"):
        raise argparse.ArgumentTypeError(f"expected seconds (0 or more), got {value!r}")
    return number


def _positive(value: str) -> int:
    try:
        number = int(value)
    except ValueError:
        number = 0
    if number < 1:
        raise argparse.ArgumentTypeError(f"expected a positive integer, got {value!r}")
    return number


def _counts(counter: Counter[str], order: tuple[str, ...] = ()) -> str:
    keys = [k for k in order if counter[k]] + sorted(
        k for k in counter if k not in order
    )
    return ", ".join(f"{k} {counter[k]}" for k in keys)


def _mode(summary: ScanSummary) -> str:
    detail = summary.detail
    if summary.mode != "incremental":
        fallback = detail.get("fallback")
        return f"rebuild ({fallback})" if fallback else "rebuild"
    return (
        f"incremental ({detail.get('reused', 0)} reused, "
        f"{detail.get('extracted', 0)} extracted, {detail.get('deleted', 0)} deleted)"
    )


def _results_line(stored: dict[str, object]) -> str:
    line = (
        f"results: {stored.get('data_items', 0)} data items, "
        f"{stored.get('field_flows', 0)} field flows"
    )
    if stored.get("error"):
        line += f" (incomplete: {stored['error']})"
    return line


def format_summary(summary: ScanSummary) -> str:
    """The short report printed when a scan ends."""
    connections = summary.connections
    by_resolution = _counts(summary.by_resolution, RESOLUTIONS)
    lines = [
        f"scanned {len(summary.files)} files in {summary.repo_root} "
        f"({summary.seconds:.1f}s): {_counts(summary.files_by_kind)}",
        f"mode: {_mode(summary)}",
        f"connections: {len(connections)} ({by_resolution})",
        f"  by type: {_counts(summary.by_type)}",
    ]
    stored = summary.entry_points
    if summary.flows_error:
        lines.append(f"entry points: not stored ({summary.flows_error})")
    else:
        lines.append(
            f"entry points: {sum(stored.values())}"
            + (f" ({_counts(Counter(stored), ENTRY_KINDS)})" if stored else "")
        )
    if summary.metrics_error:
        lines.append(f"metrics: not stored ({summary.metrics_error})")
    else:
        lines.append(
            f"metrics: {summary.metrics.get('risk', 0)} programs scored, "
            f"{summary.metrics.get('summaries', 0)} summaries (`lu metrics`)"
        )
    if summary.results:
        lines.append(_results_line(summary.results))
    if summary.detail.get("runtime_stats"):
        lines.append(f"runtime stats: {summary.detail['runtime_stats']} records")
    if summary.detail.get("wrappers"):
        names = ", ".join(summary.detail["wrappers"])
        lines.append(f"wrappers: {names} (declared in lucille.toml)")
    if summary.detail.get("wrappers_error"):
        lines.append(f"wrappers: not read ({summary.detail['wrappers_error']})")
    if summary.detail.get("config_error"):
        lines.append(
            f"config: NOT READ ({summary.detail['config_error']}); its COBOL "
            "settings were ignored and the COBOL results are incomplete"
        )
    ambiguous = summary.ambiguous
    if ambiguous:
        ties = sum(1 for c in ambiguous if c.detail.get("candidate_choice") == TIE)
        lines.append(
            f"ambiguous names: {len(ambiguous)} connections chose among several "
            f"files, nearest first ({ties} equally near: first by path); "
            "see detail.candidates"
        )
    failed = summary.failed
    if failed:
        lines.append(f"failed files: {len(failed)}")
        lines.extend(f"  {f.path}: {f.error}" for f in failed[:10])
        if len(failed) > 10:
            lines.append(f"  ... and {len(failed) - 10} more (files.parse_status)")
    lines.append(f"database: {redact_db_url(summary.db_path)}")
    return "\n".join(lines)


def _same_file(a: Path, b: Path) -> bool:
    """Whether *a* and *b* are one file: the same path once resolved, or
    one file reached through a link (symbolic or hard)."""
    try:
        if a.resolve() == b.resolve():
            return True
        return a.exists() and b.exists() and os.path.samefile(a, b)
    except (OSError, RuntimeError):
        # RuntimeError: a looping link on Python 3.11, which leads to no file
        return False


def _safe_resolve(path: Path) -> Path:
    """Resolve *path*, falling back to its absolute spelling on a symlink loop
    or OS error (Python 3.11/3.12 raise ``RuntimeError``)."""
    try:
        return path.resolve()
    except (OSError, RuntimeError):
        return Path(os.path.abspath(path))


def _is_symlink_loop(path: Path) -> bool:
    """Whether *path* is a symbolic link loop (consistent across Python 3.11–3.14)."""
    if not path.is_symlink():
        return False
    try:
        path.stat()
    except OSError as exc:
        return exc.errno == errno.ELOOP
    return False


def _log_file_problem(log_file: Path, db: str, repo: Path) -> str | None:
    """Why *log_file* must not be written (opening it empties it before the
    scan starts); None when it may be. It must not be the database or one
    of its side files (by name or through a link), its name (as typed and
    where it leads) must end in ``.log``, it must not be a config name the
    scan reads, and an existing file must be one no symbolic link under
    *repo* leads to (the new log takes its name, :func:`_open_log`, so such
    a link would read the log as a source)."""
    if _is_symlink_loop(log_file):
        return "it is a symbolic link loop"
    if any(_same_file(log_file, other) for other in _db_files(db)):
        return "it is the scan database"
    name_problem = _log_name_problem(log_file, db) or _read_by_scan(log_file, repo)
    if name_problem:
        return name_problem
    if not log_file.exists():
        # a dangling link in the repository would read the new log as a source
        if _linked_from(repo, log_file):
            return "a symbolic link in the repository leads to it"
        return None
    try:
        target = log_file.resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        return f"cannot be checked ({exc})"
    if not target.is_file():
        return "it is not a file"
    if _linked_from(repo, target):
        return "a symbolic link in the repository leads to it"
    return None


def _log_name_problem(log_file: Path, db: str) -> str | None:
    """Why the name of *log_file* (as typed and where it leads) is refused:
    one of the scan's own ``<db>.`` names, or not a ``.log`` name."""
    resolved_log = _safe_resolve(log_file)
    if not is_postgres_url(db):
        # the database as named and as the scan opens it (through a link)
        for base in {Path(db), _safe_resolve(Path(db))}:
            # a scan's temporary files (``<db>.<random>.tmp`` and its
            # journals), which the next scan removes as left by a killed one
            # (``lock.py``): any ``<db>.`` name, as typed or where it leads
            for name in {log_file.name, resolved_log.name}:
                if name.startswith(base.name + "."):
                    return "its name is kept for the scan's own files"
    # a log under any other name could be read back as a source member or
    # as ``lucille.toml`` / ``pyproject.toml`` by the next scan
    for name in {log_file.name, resolved_log.name}:
        if not name.lower().endswith(".log"):
            return "its name must end in .log"
    return None


def _read_by_scan(log_file: Path, repo: Path) -> str | None:
    """Why the scan of *repo* would read *log_file*: it is the config the
    scan loads (also through a link), or a ``.log`` source member because
    ``[cobol.project] extensions`` names ``.log``; None when it would not."""
    if any(_same_file(log_file, c) for c in _config_names(repo)):
        return "it is (or a config name leads to it) the project config"
    dotted = {
        (ext if ext.startswith(".") else f".{ext}").lower()
        for ext in configured_extensions(repo)
    }
    if ".log" in dotted and _safe_resolve(log_file).is_relative_to(_safe_resolve(repo)):
        return "[cobol.project] extensions makes a .log file in the repository a source"
    return None


def _config_names(repo: Path) -> list[Path]:
    """Every ``lucille.toml`` and ``pyproject.toml`` name the scan of *repo*
    may read its config from (at or above it), whether or not it exists or
    its link leads anywhere yet: a new log must not bring one to life."""
    resolved = _safe_resolve(repo)
    names = []
    for folder in (resolved, *resolved.parents):
        names += [folder / "lucille.toml", folder / "pyproject.toml"]
    return names


def _linked_from(repo: Path, target: Path) -> bool:
    """Whether a symbolic link under *repo* leads to *target* (an existing
    file): the scan would read the file through that link as a source."""
    for folder, dirs, names in os.walk(repo):
        for name in (*dirs, *names):
            path = Path(folder, name)
            if path.is_symlink() and _same_file(path, target):
                return True
    return False


def _db_files(db: str) -> list[Path]:
    """The SQLite database *db* and its side files, as named and as the scan
    opens them (through a link); none for PostgreSQL."""
    if is_postgres_url(db):
        return []
    return [
        base.with_name(base.name + side)
        for base in {Path(db), _safe_resolve(Path(db))}
        for side in ("", "-journal", "-wal", "-shm", ".lock")
    ]


def _open_log(log_file: Path, db: str) -> TextIO:
    """Open a new, empty log and put it in place of *log_file*: an empty
    file made beside it (``mkstemp``, readable by its owner only) is
    renamed over the name (``os.replace``), then opened again and checked
    to be that same file. Only the directory entry *log_file* changes: no
    existing file is ever emptied or written, so neither the target of a
    link nor another name of a hard-linked file, nor a log a second scan is
    writing, loses a byte. Refused before the rename: a directory, the scan
    database or a side file of it, and any SQLite database (by its header),
    as the name stands or where it leads. Raises ``OSError``."""
    _check_replaceable(log_file, db)
    fd, tmp = tempfile.mkstemp(
        prefix=f".{log_file.name}.", suffix=".tmp", dir=log_file.parent or "."
    )
    try:
        made = os.fstat(fd)
        os.close(fd)
        _check_replaceable(log_file, db)
        os.replace(tmp, log_file)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise
    flags = os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
    fd = os.open(log_file, flags)
    try:
        st = os.fstat(fd)
        if (st.st_dev, st.st_ino) != (made.st_dev, made.st_ino):
            raise OSError("the log was replaced while it was being set up")
        return os.fdopen(fd, "w", encoding="utf-8")
    except BaseException:
        os.close(fd)
        raise


def _check_replaceable(log_file: Path, db: str) -> None:
    """Raise ``OSError`` when the name *log_file* must not be replaced: it
    is a directory, or it is (or leads to) the scan database, one of its
    side files, or any SQLite database."""
    try:
        st = log_file.stat()
    except FileNotFoundError:
        return
    if stat.S_ISDIR(st.st_mode):
        raise OSError("it is a directory")
    for other in _db_files(db):
        try:
            o = other.stat()
        except OSError:
            continue
        if (o.st_dev, o.st_ino) == (st.st_dev, st.st_ino):
            raise OSError("it is the scan database")
    if stat.S_ISREG(st.st_mode):
        with open(log_file, "rb") as existing:
            if existing.read(16) == b"SQLite format 3\x00":
                # another scan's database, whatever its name
                raise OSError("it is a SQLite database")


def _start_logging(
    args: argparse.Namespace, prog: str, line: ProgressLine | None, db: str
) -> Callable[[], None]:
    """Set up the ``-v``/``--debug`` log (``lucille.scan.timing``); returns
    what takes it away. Nothing is set up without those flags."""
    level = timing.level_for(args.verbose, args.debug, args.trace)
    if level is None and args.log_file is not None:
        level = logging.INFO
    if level is None:
        return lambda: None
    stream = _open_log(args.log_file, db) if args.log_file is not None else None
    return timing.configure(
        level,
        prog=prog,
        log_file=stream,
        clear=line.clear if line is not None else lambda: None,
        heartbeat=args.heartbeat,
    )


def main(argv: list[str] | None = None, prog: str = "lu scan") -> int:
    """Run ``lu scan``; 0 when the database was written, 1 when it was
    written but ``lucille.toml`` could not be read (its settings ignored,
    or only its ``[wrappers]``) or part of the results could not be stored,
    2 for a usage error or a database that cannot be written."""
    try:
        args = _parser(prog).parse_args(argv)
    except SystemExit as exc:
        return exc.code if isinstance(exc.code, int) else 2
    repo = Path(args.repo)
    if args.db is not None and not str(args.db).strip():
        # an unset variable (--db "$DB"): not the current folder
        print(f"{prog}: error: --db is empty", file=sys.stderr)
        return 2
    if not repo.is_dir():
        print(f"{prog}: error: {repo} is not a directory", file=sys.stderr)
        return 2
    db_arg = str(resolve_db(args.db, repo, default_dir="."))
    line = None if args.no_progress else ProgressLine(prog=prog)
    if args.log_file is not None:
        problem = _log_file_problem(args.log_file, db_arg, repo)
        if problem:
            print(
                f"{prog}: error: --log-file {args.log_file}: {problem}; "
                "name another file",
                file=sys.stderr,
            )
            return 2
    try:
        unlog = _start_logging(args, prog, line, db_arg)
    except OSError as exc:
        print(f"{prog}: error: cannot write {args.log_file}: {exc}", file=sys.stderr)
        return 2
    try:
        summary = scan_repository(
            repo,
            db_arg,
            incremental=args.incremental,
            jobs=args.jobs,
            sniff_extensionless=not args.suffix_only,
            progress=line,
            store_results=not args.no_results,
            import_stats=args.import_stats,
        )
    except ValueError as exc:
        print(f"{prog}: error: {exc}", file=sys.stderr)
        return 2
    except (OSError, sqlite3.Error, DatabaseError) as exc:
        print(
            f"{prog}: error: cannot write {redact_db_url(db_arg)}: {exc}",
            file=sys.stderr,
        )
        return 2
    finally:
        if line is not None:
            line.close()
        unlog()
    print(format_summary(summary))
    return _finish_exit_code(summary, prog)


def _finish_exit_code(summary: ScanSummary, prog: str) -> int:
    if summary.detail.get("config_error"):
        print(
            f"{prog}: error: lucille.toml could not be read: "
            f"{summary.detail['config_error']}",
            file=sys.stderr,
        )
        return 1
    if summary.detail.get("wrappers_error"):
        print(
            f"{prog}: error: [wrappers] in lucille.toml ignored: "
            f"{summary.detail['wrappers_error']}",
            file=sys.stderr,
        )
        return 1
    incomplete = _incomplete(summary)
    if incomplete:
        # the connections were written, but not all of the results: CI must
        # be able to tell (exit 1, as for a lucille.toml that was ignored)
        print(f"{prog}: error: {incomplete}", file=sys.stderr)
        return 1
    return 0


def _incomplete(summary: ScanSummary) -> str | None:
    """Why part of the scan's results could not be stored, or None."""
    results = summary.results or {}
    if results.get("error"):
        return f"the results were not all stored: {results['error']}"
    for name, error in (
        ("entry points", summary.flows_error),
        ("metrics", summary.metrics_error),
        ("data relations", summary.relations_error),
    ):
        if error:
            return f"the {name} were not stored: {error}"
    return None
