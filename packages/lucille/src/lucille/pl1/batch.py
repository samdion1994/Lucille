"""Batch PL/1 parsing in isolated worker processes (``lucille.core.isolated``).

Provides parse_files() for parsing multiple PL/1 files in parallel.
File I/O happens inside workers to avoid pickling large strings.
All worker functions are module-level for Windows spawn compatibility.
"""

from __future__ import annotations

import os
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from lucille.core.frontend import BatchResult as _FrontEndBatchResult
from lucille.core.isolated import map_isolated
from lucille.core.source_io import read_source
from lucille.pl1.parser import ParseResult, add_source_warnings, parse_pl1
from lucille.pl1.plugins.options import ErrorRecoveryMode


@dataclass
class BatchResult(_FrontEndBatchResult[ParseResult]):
    """Result for a single file in a batch parse run (the shared
    :class:`lucille.core.frontend.BatchResult`)."""

    path: Path
    result: ParseResult | None
    read_error: str | None


def _parse_one(
    path_str: str,
    encoding: str | None,
    errors: str,
    error_recovery: ErrorRecoveryMode,
    keep_raw: bool,
) -> BatchResult:
    """Read one file and parse it.

    Module-level (not a closure) for pickling on Windows spawn.
    """
    path = Path(path_str)
    source_warnings: list[str] = []
    try:
        source = read_source(
            path, encoding=encoding, errors=errors, warnings=source_warnings
        )
    except (OSError, ValueError) as exc:
        return BatchResult(path=path, result=None, read_error=str(exc))

    try:
        result = parse_pl1(
            source,
            filename=path_str,
            error_recovery=error_recovery,
            keep_raw=keep_raw,
        )
    except Exception as exc:  # noqa: BLE001 -- one file's failure, not the batch's
        # The same with one worker or several (#58): the isolated pool
        # would report it as this file's failure anyway. A misread file is
        # the likeliest cause, so what reading it warned stays with it.
        reason = f"parse error: {type(exc).__name__}: {exc}"
        if source_warnings:
            reason += "; reading the file warned: " + "; ".join(source_warnings)
        return BatchResult(path=path, result=None, read_error=reason)
    add_source_warnings(result, source_warnings)
    return BatchResult(path=path, result=result, read_error=None)


def parse_files(
    paths: Iterable[str | Path],
    workers: int | None = None,
    error_recovery: ErrorRecoveryMode = ErrorRecoveryMode.COLLECT_ALL,
    keep_raw: bool = True,
    encoding: str | None = None,
    errors: str = "replace",
) -> list[BatchResult]:
    """Parse multiple PL/1 files in parallel.

    Args:
        paths: File paths to parse.
        workers: Worker processes. None -> os.cpu_count() (or 1). Must be >= 1.
        error_recovery: Passed to parse_pl1 for each file.
        keep_raw: Whether to keep raw statement text.
        encoding: File encoding; None (the default) detects it as every
            other reader does (:func:`lucille.core.source_io.read_source`).
            Name one to force a code page (``cp500``, ``cp1047``...).
        errors: How undecodable bytes are handled: ``"replace"`` (U+FFFD),
            ``"strict"`` (the file's ``read_error``) or any other
            registered codec error handler (``"ignore"``...).
            What reading a file warned (a lossy decode, EBCDIC records with
            no separators) comes first in its ``result.warnings``, or, when
            the parse raised, ends its ``read_error`` after
            ``; reading the file warned: ``.

    Returns:
        list[BatchResult] in input order.
    """
    if workers is not None and workers <= 0:
        raise ValueError("workers must be >= 1 or None")

    path_list = [str(p) for p in paths]

    if not path_list:
        return []

    resolved_workers = workers if workers is not None else (os.cpu_count() or 1)
    args = [(p, encoding, errors, error_recovery, keep_raw) for p in path_list]

    if resolved_workers == 1:
        return [_parse_one(*a) for a in args]

    # Isolated worker processes (#58): a worker that dies costs its file,
    # recorded as that file's read_error, never the run.
    return map_isolated(
        _parse_one,
        args,
        workers=resolved_workers,
        failure=lambda index, reason: BatchResult(
            path=Path(path_list[index]), result=None, read_error=reason
        ),
    )
