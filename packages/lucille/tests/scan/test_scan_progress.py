"""The percent-complete line ``lucille scan`` shows while it runs."""

from __future__ import annotations

import io
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from lucille.scan import api, runner
from lucille.scan.cli import main
from lucille.scan.progress import EXTRACT, READ, WRITE, ProgressLine, percent
from tests.scan.test_scan_incremental import REPO


def _write(root: Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    for rel, text in REPO.items():
        _write(root, rel, text)
    return root


class _Tty(io.StringIO):
    def isatty(self) -> bool:
        return True


def test_percent_spans_the_phases() -> None:
    assert percent(READ, 0, 10) == 2
    assert percent(EXTRACT, 0, 10) == 8
    assert percent(EXTRACT, 5, 10) == 50
    assert percent(EXTRACT, 10, 10) == 92
    assert percent(WRITE, 1, 1) == 100
    assert percent(EXTRACT, 0, 0) == 8  # nothing to extract
    assert percent(EXTRACT, 12, 10) == 92  # clamped


def test_a_log_gets_one_line_per_ten_percent() -> None:
    stream = io.StringIO()
    line = ProgressLine(stream)
    for done in range(101):
        line(EXTRACT, done, 100)
    line(WRITE, 1, 1)
    lines = stream.getvalue().splitlines()
    assert lines[0] == "lucille scan:   8% extracting (0/100 files)"
    assert lines[-1] == "lucille scan: 100% writing the database"
    assert len(lines) == 11
    line.close()  # nothing to clear off a log
    assert stream.getvalue().count("\n") == 11


def test_a_terminal_line_is_rewritten_in_place_and_cleared() -> None:
    now = [0.0]
    stream = _Tty()
    line = ProgressLine(stream, interval=1.0, clock=lambda: now[0])
    line(EXTRACT, 1, 4)
    line(EXTRACT, 2, 4)  # within the interval: not drawn
    now[0] = 2.0
    line(EXTRACT, 3, 4)
    line(EXTRACT, 4, 4)  # finished: always drawn
    out = stream.getvalue()
    assert "\n" not in out
    assert out.count("\r") == 3
    assert "(2/4 files)" not in out
    assert out.endswith("lucille scan:  92% extracting (4/4 files)")
    longer = "lucille scan:  92% extracting (4/4 files)"
    shorter = "lucille scan: 100% writing the database"
    line(WRITE, 1, 1)  # shorter than the last: padded over it
    pad = " " * (len(longer) - len(shorter))
    assert stream.getvalue().endswith("\r" + shorter + pad)
    line.close()
    assert stream.getvalue().endswith("\r" + " " * len(shorter) + "\r")


def test_a_scan_reports_every_phase_in_order(repo: Path, tmp_path: Path) -> None:
    calls: list[tuple[str, int, int]] = []
    api.scan_repository(repo, tmp_path / "s.db", progress=lambda *c: calls.append(c))
    percents = [percent(*c) for c in calls]
    assert percents == sorted(percents)
    assert calls[0] == ("discover", 0, 1)
    assert calls[-1] == ("write", 1, 1)
    total = len(REPO)
    extract = [c for c in calls if c[0] == EXTRACT]
    assert extract[0] == (EXTRACT, 0, total)
    assert extract[-1] == (EXTRACT, total, total)
    assert len(extract) == total + 1


def test_reused_files_count_as_done(repo: Path, tmp_path: Path) -> None:
    db = tmp_path / "s.db"
    api.scan_repository(repo, db)
    calls: list[tuple[str, int, int]] = []
    api.scan_repository(repo, db, incremental=True, progress=lambda *c: calls.append(c))
    extract = [c for c in calls if c[0] == EXTRACT]
    assert extract == [(EXTRACT, len(REPO), len(REPO))]


def test_worker_processes_tick_as_files_finish(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(runner, "PARALLEL_MIN", 1)
    calls: list[tuple[str, int, int]] = []
    api.scan_repository(
        repo, tmp_path / "s.db", jobs=2, progress=lambda *c: calls.append(c)
    )
    done = [c[1] for c in calls if c[0] == EXTRACT]
    assert done == list(range(len(REPO) + 1))


def test_the_command_line_shows_progress_on_stderr(
    repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main([str(repo), "--db", str(tmp_path / "a.db")]) == 0
    out, err = capsys.readouterr()
    assert "lucille scan: 100% writing the database" in err
    assert "%" not in out.splitlines()[0]
    assert main([str(repo), "--db", str(tmp_path / "b.db"), "--no-progress"]) == 0
    assert capsys.readouterr().err == ""


def test_a_broken_stream_never_stops_the_scan() -> None:
    class Broken(_Tty):
        def write(self, text: str) -> int:
            raise BrokenPipeError

    line = ProgressLine(Broken())
    line(EXTRACT, 1, 2)
    assert line.broken
    line(EXTRACT, 2, 2)  # no further attempt
    line._width, line.broken = 5, False
    line.close()  # a failure while clearing is swallowed too
    assert line.broken


def test_workers_that_stop_starting_do_not_count_past_the_total(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = runner.iter_isolated

    def gives_up_after_one(*args: Any, **kwargs: Any) -> Iterator[Any]:
        results = real(*args, **kwargs)
        yield next(results)
        results.close()
        raise RuntimeError("a worker process exited while starting up")

    monkeypatch.setattr(runner, "PARALLEL_MIN", 1)
    monkeypatch.setattr(runner, "iter_isolated", gives_up_after_one)
    calls: list[tuple[str, int, int]] = []
    api.scan_repository(
        repo, tmp_path / "s.db", jobs=2, progress=lambda *c: calls.append(c)
    )
    done = [c[1] for c in calls if c[0] == EXTRACT]
    assert done == list(range(len(REPO) + 1))


def test_a_progress_callback_that_raises_stops_the_scan(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A caller cancelling from its callback is not mistaken for a pool that
    cannot start: the error propagates, nothing is extracted again."""
    calls: list[int] = []

    def cancel(phase: str, done: int, total: int) -> None:
        if phase == EXTRACT and done:
            calls.append(done)
            raise RuntimeError("cancelled")

    monkeypatch.setattr(runner, "PARALLEL_MIN", 1)
    with pytest.raises(RuntimeError, match="cancelled"):
        api.scan_repository(repo, tmp_path / "s.db", jobs=2, progress=cancel)
    assert calls == [1]
