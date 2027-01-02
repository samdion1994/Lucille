"""lu scan --jobs: extraction in worker processes writes the same database
as extraction in the scanning process, full and incremental; a worker that
dies costs only its file; without usable worker processes the scan extracts
in its own process."""

from __future__ import annotations

import json
import os
import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from lucille.core.isolated import WORKER_EXITED
from lucille.scan import api, runner
from lucille.scan.cli import main
from lucille.scan.discover import Source
from lucille.scan.model import ScannedFile
from tests.scan.test_scan_incremental import REPO, _edit, _write, dump


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    for rel, text in REPO.items():
        _write(root, rel, text)
    return root


@pytest.fixture
def small_pool(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(runner, "PARALLEL_MIN", 1)


@pytest.mark.usefixtures("small_pool")
def test_workers_write_the_same_database(repo: Path, tmp_path: Path) -> None:
    serial, parallel = tmp_path / "serial.db", tmp_path / "parallel.db"
    api.scan_repository(repo, serial, jobs=1)
    summary = api.scan_repository(repo, parallel, jobs=3)
    assert summary.failed == []
    assert dump(parallel) == dump(serial)

    _edit(repo)
    api.scan_repository(repo, parallel, incremental=True, jobs=3)
    api.scan_repository(repo, serial, jobs=1)
    assert dump(parallel) == dump(serial)


@pytest.mark.usefixtures("small_pool")
def test_a_worker_computes_the_context_it_stores(repo: Path, tmp_path: Path) -> None:
    """The extraction context is worked out where the file is extracted, so
    the scanning process does not fingerprint every file again afterwards."""
    seen: list[str] = []
    real = runner.context_of

    def counting(source: Source, ctx: Any, reads: tuple[str, ...] = ()) -> str:
        seen.append(source.rel)
        return real(source, ctx, reads)

    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(runner, "context_of", counting)
    try:
        api.scan_repository(repo, tmp_path / "parallel.db", jobs=3)
    finally:
        monkeypatch.undo()
    # the parent only fingerprints what no worker extracted
    assert seen == []


@pytest.mark.usefixtures("small_pool")
def test_a_worker_returns_the_copybook_members_it_read(
    repo: Path, tmp_path: Path
) -> None:
    """The member lists a worker read reach ``copy_members``, so the next
    incremental scan parses no copybook again."""
    db = tmp_path / "parallel.db"
    api.scan_repository(repo, db, jobs=3)
    con = sqlite3.connect(db)
    try:
        rows = con.execute("SELECT members_json FROM copy_members").fetchall()
    finally:
        con.close()
    assert sorted(json.loads(r[0]) for r in rows) == [[], ["NESTED"]]


#: The file whose worker dies in ``_die_on_victim``.
_VICTIM = "cobol/SUBPGM.cbl"


def _die_on_victim(source: Source) -> ScannedFile:
    """``runner._scan_in_worker``, except that the worker extracting
    ``_VICTIM`` dies outright. Module-level, so it pickles under spawn."""
    if source.rel == _VICTIM:
        os._exit(3)
    assert runner._worker_inputs is not None
    return runner.scan_file(source, runner._worker_inputs)


@pytest.mark.usefixtures("small_pool")
def test_a_dead_worker_costs_only_its_file(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    api.scan_repository(repo, tmp_path / "serial.db", jobs=1)
    monkeypatch.setattr(runner, "_scan_in_worker", _die_on_victim)
    summary = api.scan_repository(repo, tmp_path / "parallel.db", jobs=2)
    assert [f.path for f in summary.failed] == [_VICTIM]
    assert summary.failed[0].error.startswith(WORKER_EXITED)
    serial = {row[0]: row for row in dump(tmp_path / "serial.db")["files"]}
    parallel = {row[0]: row for row in dump(tmp_path / "parallel.db")["files"]}
    assert parallel.keys() == serial.keys()
    assert {p: r for p, r in parallel.items() if p != _VICTIM} == {
        p: r for p, r in serial.items() if p != _VICTIM
    }


@pytest.mark.usefixtures("small_pool")
def test_a_dead_worker_is_extracted_again_next_time(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A death leaves no hash behind, so the incremental scan that follows
    extracts the file again instead of reusing its failure."""
    db = tmp_path / "s.db"
    with monkeypatch.context() as patch:
        patch.setattr(runner, "_scan_in_worker", _die_on_victim)
        api.scan_repository(repo, db, jobs=2)
    summary = api.scan_repository(repo, db, incremental=True, jobs=2)
    assert summary.failed == []
    api.scan_repository(repo, tmp_path / "serial.db", jobs=1)
    assert dump(db) == dump(tmp_path / "serial.db")


@pytest.mark.usefixtures("small_pool")
def test_a_pool_that_cannot_start_falls_back(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_pool(*args: object, **kwargs: object) -> Iterator[Any]:
        # A generator, like iter_isolated: the workers start on first next().
        raise OSError("no processes here")
        yield  # pragma: no cover

    api.scan_repository(repo, tmp_path / "serial.db", jobs=1)
    monkeypatch.setattr(runner, "iter_isolated", no_pool)
    api.scan_repository(repo, tmp_path / "fallback.db", jobs=4)
    assert dump(tmp_path / "fallback.db") == dump(tmp_path / "serial.db")


@pytest.mark.usefixtures("small_pool")
def test_workers_that_stop_starting_leave_the_rest_to_the_scan(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Files the workers finished are kept; only the others are extracted
    here, each once."""
    real = runner.iter_isolated

    def gives_up_after_two(*args: Any, **kwargs: Any) -> Iterator[Any]:
        results = real(*args, **kwargs)
        yield next(results)
        yield next(results)
        results.close()
        raise RuntimeError("a worker process exited while starting up")

    api.scan_repository(repo, tmp_path / "serial.db", jobs=1)
    monkeypatch.setattr(runner, "iter_isolated", gives_up_after_two)
    api.scan_repository(repo, tmp_path / "mixed.db", jobs=2)
    assert dump(tmp_path / "mixed.db") == dump(tmp_path / "serial.db")


def test_default_jobs_is_bounded() -> None:
    assert 1 <= runner.default_jobs() <= 16


def test_jobs_must_be_positive(
    repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main([str(repo), "--db", str(tmp_path / "s.db"), "--jobs", "0"]) == 2
    assert "positive integer" in capsys.readouterr().err
    assert main([str(repo), "--db", str(tmp_path / "s.db"), "--jobs", "2"]) == 0


@pytest.mark.usefixtures("small_pool")
def test_extract_iter_yields_each_source_once_and_matches_extract(
    repo: Path,
) -> None:
    """The streaming generator yields every source exactly once, keyed by
    its position in *sources*, with the record ``_extract`` returns there."""
    from lucille.scan.discover import discover

    sources = discover(repo)
    ctx = runner._prepare(sources)
    streamed: dict[int, ScannedFile] = dict(runner._extract_iter(sources, ctx, 2))
    assert sorted(streamed) == list(range(len(sources)))
    assert [streamed[i].path for i in range(len(sources))] == [s.rel for s in sources]
    collected = runner._extract(sources, ctx, 2)
    assert [r.path for r in collected] == [s.rel for s in sources]
    assert all(
        streamed[i].path == r.path
        and streamed[i].parse_status == r.parse_status
        and streamed[i].sha256 == r.sha256
        for i, r in enumerate(collected)
    )
