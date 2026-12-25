"""Process-isolated COBOL record-layout parsing for the floorplan datasets.

Workers are always spawned (the same on Linux, macOS and Windows): a fresh
interpreter inherits no lock or copybook cache from the parent. Each finds the
``[preprocess]`` hooks of a source from its ``lucille.toml`` as the parent
would, and receives the parent's :data:`preprocessors.DISABLE_ENV` value so a
``--no-config`` run stays hook-free in every worker.

Workers come from :func:`lucille.core.isolated.iter_isolated`: each warms
up once (the preprocessor switch and its copybook lookup cache), a worker
that dies costs only its own job, and no job has a deadline. When the
workers fail as a whole, a job a worker already finished keeps its result;
only the others are parsed again, here, so a hook runs once per member
wherever it can. The failure is logged as a warning, never added to a
result's notes (which a cached layout keeps).
"""

from __future__ import annotations

import contextvars
import logging
import multiprocessing
import os
from collections.abc import Iterable, Iterator
from contextlib import ExitStack
from functools import partial
from typing import Any

from lucille.cobol import api as cobol_api
from lucille.core import preprocessors
from lucille.core.isolated import iter_isolated
from lucille.core.source_io import read_source

#: ``(relative_path, root, copybook_dirs)``
Job = tuple[str, str, list[str]]
#: ``(relative_path, records_or_none, notes, hook_failed)``
Result = tuple[str, list[Any] | None, list[str], bool]

logger = logging.getLogger(__name__)
WORKERS = 2
_worker_lookups = ExitStack()


def _initialize_worker(disable_preprocess: str | None) -> None:
    """Warm-up: match the parent's preprocessor switch and keep one copybook
    lookup cache for the worker's lifetime."""
    if disable_preprocess is None:
        os.environ.pop(preprocessors.DISABLE_ENV, None)
    else:
        os.environ[preprocessors.DISABLE_ENV] = disable_preprocess
    _worker_lookups.enter_context(cobol_api.cached_copybook_lookups())


def _parse_job(job: Job) -> Result:
    path, root, dirs = job
    notes: list[str] = []
    failures = preprocessors.failures()
    try:
        source = read_source(os.path.join(root, path))
        records = list(
            cobol_api.parse_copybook_records(
                source,
                filename=os.path.basename(path),
                copybook_paths=dirs,
                warnings=notes,
            )
        )
    except (OSError, cobol_api.CopybookLayoutError) as exc:
        message = f"{path}: could not read record layouts ({type(exc).__name__}: {exc})"
        logger.warning("%s", message)
        return path, None, [*notes, message], True
    except Exception as exc:
        message = (
            f"{path}: unexpected layout parsing failure ({type(exc).__name__}: {exc})"
        )
        logger.exception("%s", message)
        return path, None, [*notes, message], True
    return path, records, notes, preprocessors.failures() != failures


class _LocalParser:
    """Parses jobs in this process with one copybook lookup cache, held in a
    private context so the caller's code run between jobs (a progress
    callback) still reads the disk."""

    def __init__(self) -> None:
        self._context = contextvars.copy_context()
        self._stack = ExitStack()
        self._context.run(
            self._stack.enter_context, cobol_api.cached_copybook_lookups()
        )

    def parse(self, job: Job) -> Result:
        return self._context.run(_parse_job, job)

    def close(self) -> None:
        self._context.run(self._stack.close)


def parse_sequential(jobs: Iterable[Job]) -> Iterator[Result]:
    """Parse *jobs* in this process, in order, sharing one copybook lookup
    cache."""
    parser = _LocalParser()
    try:
        for job in jobs:
            yield parser.parse(job)
    finally:
        parser.close()


def _worker_failure(jobs: list[Job], index: int, reason: str) -> Result:
    """The result of job *index* whose worker gave none (it died, say)."""
    path = jobs[index][0]
    message = f"{path}: could not read record layouts ({reason})"
    logger.warning("%s", message)
    return path, None, [message], True


def _recover(
    jobs: list[Job], first: int, kept: dict[int, Result], failure: Exception | None
) -> Iterator[Result]:
    """Jobs *first* onward, in order, after the workers failed as a whole: a
    result a worker delivered as it is, the others parsed here."""
    missing = [i for i in range(first, len(jobs)) if i not in kept]
    logger.warning(
        "parallel dataset layout parsing failed; parsing %d of the %d "
        "remaining members sequentially (%s)",
        len(missing),
        len(jobs) - first,
        "the workers stopped early"
        if failure is None
        else f"{type(failure).__name__}: {failure}",
        exc_info=failure,
    )
    parser = _LocalParser()
    try:
        for index in range(first, len(jobs)):
            found = kept.pop(index, None)
            yield found if found is not None else parser.parse(jobs[index])
    finally:
        parser.close()


def parse_jobs(jobs: Iterable[Job]) -> Iterator[Result]:
    """Parse *jobs* in two spawned workers (:func:`lucille.core.isolated.
    iter_isolated`), yielding each result in job order as soon as it and
    those before it are done.

    A job that fails, or whose worker dies, comes back with ``None``
    records, its error among its notes and ``hook_failed`` set. When the
    workers fail as a whole (one dies starting up), the failure is logged
    as a warning; of the jobs not yet yielded, those a worker finished keep
    their result and the rest are parsed here (none twice), in order.
    Fewer than two jobs are parsed here, with no workers.
    """
    ordered = list(jobs)
    if len(ordered) < 2:
        yield from parse_sequential(ordered)
        return
    finished: dict[int, Result] = {}
    first = 0
    failure: Exception | None = None
    stream = iter_isolated(
        _parse_job,
        [(job,) for job in ordered],
        workers=WORKERS,
        failure=partial(_worker_failure, ordered),
        warmup=_initialize_worker,
        warmup_args=(os.environ.get(preprocessors.DISABLE_ENV),),
        mp_context=multiprocessing.get_context("spawn"),
    )
    try:
        while first < len(ordered):
            try:
                index, result = next(stream)
            except StopIteration:
                break
            except Exception as exc:
                failure = exc
                break
            finished[index] = result
            while first in finished:
                yield finished.pop(first)
                first += 1
    finally:
        stream.close()
    if first < len(ordered):
        yield from _recover(ordered, first, finished, failure)
