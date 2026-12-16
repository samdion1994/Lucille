"""lucille.core.isolated: the fault-isolating worker pool (#58)."""

from __future__ import annotations

import os
import subprocess
import sys

import pytest

from lucille.core.isolated import (
    WORKER_EXITED,
    iter_isolated,
    map_isolated,
)


def _square(n: int) -> int:
    return n * n


def _die_on(n: int, victim: int) -> int:
    if n == victim:
        os._exit(3)
    return n


def _raise_on(n: int, bad: int) -> int:
    if n == bad:
        raise ValueError(f"bad {n}")
    return n


def _exit_at_start() -> None:
    os._exit(4)


def _die_and_mark(n: int, marker: str, deaths: int) -> int:
    """Item 1 kills its worker and leaves *marker*, which makes the next
    *deaths* workers die while starting up (the OOM killer still at work)."""
    if n == 1:
        with open(marker, "w") as handle:
            handle.write(str(deaths))
        os._exit(3)
    return n


def _die_while_marked(marker: str) -> None:
    """Die at start-up while *marker* counts down from its number."""
    try:
        with open(marker) as handle:
            left = int(handle.read())
    except FileNotFoundError:
        return
    if left > 0:
        with open(marker, "w") as handle:
            handle.write(str(left - 1))
        os._exit(5)


def _reason(index: int, reason: str) -> str:
    return f"failed {index}: {reason}"


class TestMapIsolated:
    def test_results_come_back_in_task_order_without_a_timeout(self) -> None:
        tasks = [(n,) for n in range(7)]
        assert map_isolated(_square, tasks, workers=3, failure=_reason) == [
            n * n for n in range(7)
        ]

    def test_a_dead_worker_costs_only_its_item(self) -> None:
        results = map_isolated(
            _die_on, [(n, 2) for n in range(5)], workers=2, failure=_reason
        )
        assert results[:2] == [0, 1] and results[3:] == [3, 4]
        assert results[2].startswith(f"failed 2: {WORKER_EXITED} (exit code 3)")

    def test_an_exception_is_its_items_failure(self) -> None:
        results = map_isolated(
            _raise_on, [(n, 1) for n in range(3)], workers=1, failure=_reason
        )
        assert results == [0, "failed 1: ValueError: bad 1", 2]

    def test_no_tasks_starts_no_worker(self) -> None:
        assert map_isolated(_square, [], workers=4, failure=_reason) == []

    def test_a_worker_dying_at_start_up_is_an_error_not_an_item(self) -> None:
        with pytest.raises(RuntimeError, match="while starting up"):
            map_isolated(
                _square, [(1,)], workers=1, failure=_reason, warmup=_exit_at_start
            )

    def test_a_replacement_dying_at_start_up_costs_no_item(self, tmp_path) -> None:
        # Review of #58: the OOM killer takes a worker mid-item, then its
        # replacements while they start; the run carries on.
        marker = str(tmp_path / "marker")
        results = map_isolated(
            _die_and_mark,
            [(n, marker, 2) for n in range(4)],
            workers=1,
            failure=_reason,
            warmup=_die_while_marked,
            warmup_args=(marker,),
        )
        assert results[0] == 0 and results[2:] == [2, 3]
        assert results[1].startswith(f"failed 1: {WORKER_EXITED}")

    def test_replacements_that_keep_dying_end_the_run(self, tmp_path) -> None:
        marker = str(tmp_path / "marker")
        with pytest.raises(RuntimeError, match="while starting up"):
            map_isolated(
                _die_and_mark,
                [(n, marker, 100) for n in range(4)],
                workers=1,
                failure=_reason,
                warmup=_die_while_marked,
                warmup_args=(marker,),
            )


class TestIterIsolated:
    def test_closing_early_stops_every_worker(self) -> None:
        import multiprocessing

        before = set(multiprocessing.active_children())
        results = iter_isolated(
            _square, [(n,) for n in range(50)], workers=2, failure=_reason
        )
        first = next(results)
        assert first[1] == first[0] ** 2
        results.close()
        assert set(multiprocessing.active_children()) <= before


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX signals")
def test_a_worker_leaves_ctrl_c_to_its_parent() -> None:
    """Ctrl+C reaches the whole process group: a worker ignores it (the
    parent terminates it) instead of printing its own traceback, and gets
    SIGTERM's default back so terminate() ends it at once."""
    code = (
        "import signal\n"
        "from lucille.core import interrupt, isolated\n"
        "interrupt.install()\n"
        "isolated._leave_signals_to_parent()\n"
        "assert signal.getsignal(signal.SIGINT) is signal.SIG_IGN\n"
        "assert signal.getsignal(signal.SIGTERM) is signal.SIG_DFL\n"
    )
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    # a parent's own handler (lu mock's, which kills the worker's binaries)
    kept = (
        "import signal\n"
        "from lucille.core import isolated\n"
        "def own(*_):\n    pass\n"
        "signal.signal(signal.SIGTERM, own)\n"
        "isolated._leave_signals_to_parent()\n"
        "assert signal.getsignal(signal.SIGTERM) is own\n"
    )
    done = subprocess.run([sys.executable, "-c", kept], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr


def test_on_start_names_each_task_as_it_is_handed_out() -> None:
    """``lu scan``'s heartbeat names the files the workers hold (#203)."""
    started: list[int] = []
    got = dict(
        iter_isolated(
            _square,
            [(n,) for n in range(5)],
            workers=2,
            failure=lambda i, reason: -1,
            on_start=started.append,
        )
    )
    assert got == {n: n * n for n in range(5)}
    assert sorted(started) == list(range(5))
