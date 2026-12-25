from __future__ import annotations

import logging
from collections.abc import Iterator
from pathlib import Path

import pytest

from lucille.core import preprocessors
from lucille.core.isolated import WORKER_EXITED
from lucille.workspace.floorplan import layout_workers


@pytest.fixture
def layout_jobs(tmp_path: Path) -> list[layout_workers.Job]:
    root = tmp_path / "source"
    copybooks = root / "copybooks"
    programs = root / "programs"
    copybooks.mkdir(parents=True)
    programs.mkdir()
    (copybooks / "RECORD.cpy").write_text(
        "       01  CUSTOMER-RECORD.\n           05  CUSTOMER-ID PIC 9(6).\n"
    )
    source = (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. CUSTOMER.\n"
        "       DATA DIVISION.\n"
        "       FILE SECTION.\n"
        "       FD CUSTOMER-FILE.\n"
        "       COPY RECORD.\n"
        "       WORKING-STORAGE SECTION.\n"
        "       PROCEDURE DIVISION.\n"
        "           GOBACK.\n"
    )
    (programs / "FIRST.cbl").write_text(source)
    (programs / "SECOND.cbl").write_text(source.replace("CUSTOMER", "SECOND"))
    dirs = [str(copybooks)]
    return [
        ("programs/SECOND.cbl", str(root), dirs),
        ("programs/FIRST.cbl", str(root), dirs),
    ]


def test_parse_jobs_streams_ordered_record_trees(
    layout_jobs: list[layout_workers.Job],
) -> None:
    stream = layout_workers.parse_jobs(layout_jobs)

    first = next(stream)
    assert first[0] == "programs/SECOND.cbl"
    results = [first, *stream]
    assert [result[0] for result in results] == [
        "programs/SECOND.cbl",
        "programs/FIRST.cbl",
    ]
    for _, records, notes, hook_failed in results:
        assert records is not None and not notes and not hook_failed
        assert records[0].children[0].name == "CUSTOMER-ID"


def test_parse_jobs_reports_individual_errors_and_continues(
    layout_jobs: list[layout_workers.Job],
) -> None:
    missing = ("programs/MISSING.cbl", layout_jobs[0][1], layout_jobs[0][2])

    results = list(layout_workers.parse_jobs([layout_jobs[0], missing]))

    assert results[0][1] is not None
    assert results[1][1] is None
    assert results[1][3] is True
    assert any("programs/MISSING.cbl" in note for note in results[1][2])


def _configure_hook(root: Path, body: str) -> None:
    (root / "lucille.toml").write_text('[preprocess]\nmodules = ["hook.py"]\n')
    (root / "hook.py").write_text(body)


_RENAME_HOOK = (
    "def preprocess(text, path):\n    return text.replace('CUSTOMER-ID', 'HOOKED-ID')\n"
)


def test_spawned_workers_run_the_configured_hook(
    layout_jobs: list[layout_workers.Job],
) -> None:
    root = Path(layout_jobs[0][1])
    _configure_hook(root, _RENAME_HOOK)
    preprocessors.clear_caches()

    results = list(layout_workers.parse_jobs(layout_jobs))

    for _, records, notes, hook_failed in results:
        assert records is not None and not notes and not hook_failed
        assert records[0].children[0].name == "HOOKED-ID"


def test_spawned_workers_report_a_failing_hook(
    layout_jobs: list[layout_workers.Job],
) -> None:
    _configure_hook(
        Path(layout_jobs[0][1]), "def preprocess(text, path):\n    raise ValueError\n"
    )
    preprocessors.clear_caches()

    results = list(layout_workers.parse_jobs(layout_jobs))

    assert all(records is not None and failed for _, records, _, failed in results)


def test_spawned_workers_honour_suppressed_hooks(
    layout_jobs: list[layout_workers.Job],
) -> None:
    _configure_hook(Path(layout_jobs[0][1]), _RENAME_HOOK)
    preprocessors.clear_caches()

    with preprocessors.suppressed():
        results = list(layout_workers.parse_jobs(layout_jobs))

    assert all(
        r[1] is not None and r[1][0].children[0].name == "CUSTOMER-ID" for r in results
    )


def test_a_consumer_error_is_not_taken_for_a_pool_failure(
    layout_jobs: list[layout_workers.Job],
) -> None:
    stream = layout_workers.parse_jobs(layout_jobs)
    next(stream)

    with pytest.raises(ValueError, match="consumer"):
        stream.throw(ValueError("consumer"))


def test_a_worker_dying_costs_only_its_own_job(
    layout_jobs: list[layout_workers.Job],
) -> None:
    _configure_hook(
        Path(layout_jobs[0][1]),
        "import os\n"
        "def preprocess(text, path):\n"
        "    if path.endswith('SECOND.cbl'):\n"
        "        os._exit(9)\n",
    )
    preprocessors.clear_caches()

    dead, alive = layout_workers.parse_jobs(layout_jobs)

    assert dead[0] == "programs/SECOND.cbl" and dead[1] is None and dead[3]
    assert WORKER_EXITED in dead[2][0]
    assert alive[0] == "programs/FIRST.cbl" and alive[1] is not None


def _delivered(path: str) -> layout_workers.Result:
    return path, [], ["from a worker"], False


def test_results_finished_out_of_order_stream_in_job_order(
    layout_jobs: list[layout_workers.Job], monkeypatch: pytest.MonkeyPatch
) -> None:
    second = _delivered("programs/FIRST.cbl")
    first = _delivered("programs/SECOND.cbl")
    seen: list[int] = []

    def out_of_order(*_: object, **__: object) -> Iterator[tuple[int, object]]:
        seen.append(1)
        yield 1, second
        seen.append(0)
        yield 0, first

    monkeypatch.setattr(layout_workers, "iter_isolated", out_of_order)
    stream = layout_workers.parse_jobs(layout_jobs)

    assert next(stream) is first
    assert seen == [1, 0]
    assert next(stream) is second


def test_a_startup_failure_keeps_finished_results(
    layout_jobs: list[layout_workers.Job],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    delivered = _delivered("programs/FIRST.cbl")

    def dies_starting(*_: object, **__: object) -> Iterator[tuple[int, object]]:
        yield 1, delivered
        raise RuntimeError("a worker process exited while starting up")

    monkeypatch.setattr(layout_workers, "iter_isolated", dies_starting)
    with caplog.at_level(logging.WARNING, logger=layout_workers.__name__):
        first, second = layout_workers.parse_jobs(layout_jobs)

    assert first[0] == "programs/SECOND.cbl" and first[1] is not None
    assert not first[2]
    assert second is delivered
    assert "parsing 1 of the 2 remaining members sequentially" in caplog.text
    assert "exited while starting up" in caplog.text


def test_no_worker_starting_parses_everything_sequentially(
    layout_jobs: list[layout_workers.Job],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    def never_starts(*_: object, **__: object) -> Iterator[tuple[int, object]]:
        raise RuntimeError("a worker process exited while starting up")
        yield  # pragma: no cover

    monkeypatch.setattr(layout_workers, "iter_isolated", never_starts)
    with caplog.at_level(logging.WARNING, logger=layout_workers.__name__):
        results = list(layout_workers.parse_jobs(layout_jobs))

    assert [r[0] for r in results] == [job[0] for job in layout_jobs]
    assert all(r[1] is not None and not r[2] for r in results)
    assert "parsing 2 of the 2 remaining members sequentially" in caplog.text


def test_single_job_uses_sequential_path_without_starting_workers(
    layout_jobs: list[layout_workers.Job], monkeypatch: pytest.MonkeyPatch
) -> None:
    def forbidden(*_: object, **__: object) -> object:
        raise AssertionError("single job should not start workers")

    monkeypatch.setattr(layout_workers, "iter_isolated", forbidden)

    (result,) = layout_workers.parse_jobs(layout_jobs[:1])

    assert result[0] == layout_jobs[0][0]
    assert result[1] is not None
