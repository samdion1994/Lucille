"""``lu scan -v`` / ``--debug`` / ``--log-file``: where a scan's time goes
(issue 191)."""

from __future__ import annotations

import io
import logging
import os
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from lucille.scan import runner, timing
from lucille.scan.cli import main
from lucille.scan.discover import Source
from lucille.scan.model import ScannedFile
from lucille.scan.progress import EXTRACT, ProgressLine
from tests.scan.test_scan_incremental import REPO
from tests.scan.test_scan_progress import _Tty


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    for rel, text in REPO.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")
    return root


@pytest.fixture(autouse=True)
def _levels() -> Iterator[None]:
    """The lucille loggers' levels as they were, whatever a test leaves."""
    names = ("lucille", "lucille.scan")
    before = {n: logging.getLogger(n).level for n in names}
    yield
    for name, level in before.items():
        logging.getLogger(name).setLevel(level)


def _scan(repo: Path, tmp_path: Path, *flags: str) -> int:
    return main(
        [str(repo), "--db", str(tmp_path / "s.db"), "--no-progress", "--no-results"]
        + list(flags)
    )


def test_level_for_the_flags() -> None:
    assert timing.level_for(0, False) is None
    assert timing.level_for(1, False) == logging.INFO
    assert timing.level_for(2, False) == logging.DEBUG
    assert timing.level_for(0, True) == logging.DEBUG


def test_no_flag_logs_nothing(
    repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _scan(repo, tmp_path) == 0
    assert "lucille.scan" not in capsys.readouterr().err


def test_verbose_logs_each_phase_with_its_seconds(
    repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _scan(repo, tmp_path, "-v", "--jobs", "1") == 0
    err = capsys.readouterr().err
    for step in (
        "finding files: ",
        "reading files (copybooks, PROCs, JCL kinds): ",
        "extracting (rebuild, up to 1 workers): ",
        "extracted ",
        "  slow: ",
        "resolving names: ",
        "  files, connections and rules: ",
        "  entry points and flows: ",
        "  metrics: ",
        "  data relations: ",
        "writing the database: ",
    ):
        assert step in err, step
    assert "INFO  lucille.scan.runner: finding files: " in err
    assert "DEBUG" not in err
    # the parsers' own INFO lines (one per file) stay out of -v
    assert "lucille.cobol" not in err
    # the handler is gone once the scan ends
    assert not any(
        isinstance(h, timing._ClearingHandler)
        for h in logging.getLogger("lucille").handlers
    )


def test_debug_logs_every_file(
    repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _scan(repo, tmp_path, "--debug", "--jobs", "1") == 0
    err = capsys.readouterr().err
    assert "  file: " in err
    assert "finding files: started" in err
    assert "lucille.cobol" in err  # the parsers' records too, at --debug


def test_incremental_reuse_takes_no_extraction_time(
    repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _scan(repo, tmp_path) == 0
    capsys.readouterr()
    assert _scan(repo, tmp_path, "-vv", "--incremental", "--jobs", "1") == 0
    err = capsys.readouterr().err
    assert "extracting (incremental" in err
    assert "extracted 0, reused " in err
    assert "  file: " not in err  # nothing was extracted


def test_log_file_takes_the_log_off_stderr(
    repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    log = tmp_path / "scan.log"
    assert _scan(repo, tmp_path, "--log-file", str(log)) == 0
    assert "lucille.scan" not in capsys.readouterr().err
    text = log.read_text("utf-8")
    assert "writing the database: " in text
    assert "DEBUG" not in text  # alone, it logs as -v


def test_a_log_file_that_cannot_be_written_is_an_error(
    repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    bad = tmp_path / "missing" / "scan.log"
    assert _scan(repo, tmp_path, "-v", "--log-file", str(bad)) == 2
    assert "cannot write" in capsys.readouterr().err


def test_slowest_files_first_and_reused_ones_left_out(
    caplog: pytest.LogCaptureFixture,
) -> None:
    def record(path: str, seconds: float) -> ScannedFile:
        f = ScannedFile(path, "cobol", "program", path, "", 0.0)
        f.seconds = seconds
        return f

    files = [record("A.cbl", 0.1), record("B.cbl", 0.3), record("C.cbl", 0.0)]
    with caplog.at_level(logging.INFO, logger="lucille.scan"):
        timing.log_slowest(files, limit=1)
    lines = [r.getMessage() for r in caplog.records]
    assert lines[0] == "extraction: 2 files, 0.40s of work (summed over workers)"
    assert lines[1].startswith("  slow: 0.300s 75.0% B.cbl")
    assert len(lines) == 2


def test_slowest_says_nothing_with_nothing_timed(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.INFO, logger="lucille.scan"):
        timing.log_slowest([ScannedFile("A.cbl", "cobol", "program", "A", "", 0.0)])
        timing.log_slowest([])
    assert not caplog.records


def test_timed_logs_a_failure_and_reraises(caplog: pytest.LogCaptureFixture) -> None:
    log = logging.getLogger("lucille.scan.test")
    with caplog.at_level(logging.INFO, logger="lucille.scan"):
        with pytest.raises(ValueError), timing.timed(log, "step"):
            raise ValueError("boom")
    assert caplog.records[-1].getMessage().startswith("step: failed after ")


def test_timed_is_silent_below_its_level(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING, logger="lucille.scan"):
        with timing.timed(logging.getLogger("lucille.scan.test"), "step"):
            pass
    assert not caplog.records


def test_a_log_line_clears_the_progress_line_first() -> None:
    stream = _Tty()
    line = ProgressLine(stream)
    line(EXTRACT, 1, 10)
    remove = timing.configure(logging.INFO, clear=line.clear, stream=stream)
    try:
        logging.getLogger("lucille.scan.runner").info("a step: 1.00s")
    finally:
        remove()
    out = stream.getvalue()
    # the percentage, then blanks over it, then the log line from column 0
    assert "\r" + " " * len("lu scan:  16% extracting (1/10 files)") + "\r" in out
    assert out.rstrip().endswith("INFO  lucille.scan.runner: a step: 1.00s")
    line(EXTRACT, 2, 10)  # drawn again at once after a clear
    assert stream.getvalue().endswith("extracting (2/10 files)")


def test_progress_clear_is_harmless_off_a_terminal() -> None:
    stream = io.StringIO()
    line = ProgressLine(stream)
    line(EXTRACT, 1, 10)
    line.clear()
    assert stream.getvalue() == "lu scan:  16% extracting (1/10 files)\n"


def test_a_failed_worker_attempt_is_named_not_timed(
    caplog: pytest.LogCaptureFixture,
) -> None:
    lost = runner._failed(
        Source(Path("/x/LOST.cbl"), "LOST.cbl", "cobol", "program"),
        "still running after 5 s",
    )
    done = ScannedFile("A.cbl", "cobol", "program", "A", "", 0.0)
    done.seconds = 0.2
    with caplog.at_level(logging.INFO, logger="lucille.scan"):
        timing.log_slowest([lost, done])
    lines = [r.getMessage() for r in caplog.records]
    assert lines[0] == "  not timed: LOST.cbl (cobol): still running after 5 s"
    assert lines[1].startswith("extraction: 1 files, 0.20s")


@pytest.mark.parametrize("side", ["", "-journal"])
def test_the_log_file_cannot_be_the_database(
    repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str], side: str
) -> None:
    assert _scan(repo, tmp_path) == 0
    before = (tmp_path / "s.db").read_bytes()
    capsys.readouterr()
    log = tmp_path / f"s.db{side}"
    assert _scan(repo, tmp_path, "--incremental", "--log-file", str(log)) == 2
    assert "it is the scan database" in capsys.readouterr().err
    assert (tmp_path / "s.db").read_bytes() == before


def test_the_log_file_cannot_be_a_link_to_the_database(
    repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _scan(repo, tmp_path) == 0
    link = tmp_path / "alias.log"
    try:
        os.link(tmp_path / "s.db", link)
    except OSError:
        pytest.skip("no hard links here")
    assert _scan(repo, tmp_path, "--log-file", str(link)) == 2
    assert "it is the scan database" in capsys.readouterr().err


@pytest.mark.parametrize("name", ["lucille.toml", "pyproject.toml", "MAIN.pco"])
def test_an_existing_file_that_is_no_log_is_never_emptied(
    repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str], name: str
) -> None:
    target = repo / name
    target.write_text("keep me\n", encoding="utf-8")
    assert _scan(repo, tmp_path, "--log-file", str(target)) == 2
    assert "must end in .log" in capsys.readouterr().err
    assert target.read_text("utf-8") == "keep me\n"


def test_a_source_member_is_refused(
    repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    member = next(p for p in repo.rglob("*") if p.is_file() and p.suffix)
    before = member.read_bytes()
    assert _scan(repo, tmp_path, "--log-file", str(member)) == 2
    assert member.read_bytes() == before


def test_a_log_named_link_to_a_member_never_empties_it(
    repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    member = next(p for p in repo.rglob("*") if p.is_file() and p.suffix)
    before = member.read_bytes()
    soft = tmp_path / "soft.log"
    hard = tmp_path / "hard.log"
    try:
        soft.symlink_to(member)
    except OSError:
        pytest.skip("no symbolic links here")
    assert _scan(repo, tmp_path, "--log-file", str(soft)) == 2
    assert "must end in .log" in capsys.readouterr().err
    try:
        os.link(member, hard)
    except OSError:
        pytest.skip("no hard links here")
    # the new log takes the name ``hard.log``; the member keeps its bytes
    assert _scan(repo, tmp_path, "--log-file", str(hard)) == 0
    assert member.read_bytes() == before
    assert "writing the database" in hard.read_text("utf-8")


def test_a_log_file_in_the_checkout_is_fine(repo: Path, tmp_path: Path) -> None:
    log = repo / "scan.log"
    log.write_text("old run\n", encoding="utf-8")
    assert _scan(repo, tmp_path, "--log-file", str(log)) == 0
    assert "writing the database: " in log.read_text("utf-8")


def test_a_control_character_in_a_name_stays_on_its_line() -> None:
    stream = io.StringIO()
    remove = timing.configure(logging.INFO, stream=stream)
    try:
        logging.getLogger("lucille.scan.runner").info(
            "  slow: %s", "A\nlu scan: B\x1b[2J"
        )
    finally:
        remove()
    out = stream.getvalue()
    assert out.count("\n") == 1
    assert "A\\nlu scan: B\\x1b[2J" in out


def test_the_log_file_cannot_be_a_side_file_of_a_linked_database(
    repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    real = tmp_path / "real.db"
    link = tmp_path / "s.db"
    try:
        link.symlink_to(real)
    except OSError:
        pytest.skip("no symbolic links here")
    assert _scan(repo, tmp_path, "--log-file", str(tmp_path / "real.db-journal")) == 2
    assert "it is the scan database" in capsys.readouterr().err


@pytest.mark.parametrize("name", ["s.db.abc.tmp", "s.db.abc.tmp-wal", "s.db.log"])
def test_the_log_file_cannot_take_a_name_the_scan_keeps(
    repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str], name: str
) -> None:
    assert _scan(repo, tmp_path, "--log-file", str(tmp_path / name)) == 2
    assert "kept for the scan's own files" in capsys.readouterr().err


def test_a_dangling_link_into_the_scan_names_is_refused(
    repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    link = tmp_path / "scan.log"
    try:
        link.symlink_to(tmp_path / "s.db.abc.tmp")
    except OSError:
        pytest.skip("no symbolic links here")
    assert _scan(repo, tmp_path, "--log-file", str(link)) == 2
    assert "kept for the scan's own files" in capsys.readouterr().err


def test_the_open_checks_the_file_it_opened(tmp_path: Path) -> None:
    """What the path names at the open, not at the check, decides: a link
    to the database put there after the check is refused, the database is
    left whole, and a new log is private to its owner."""
    from lucille.scan import cli

    db = tmp_path / "s.db"
    db.write_bytes(b"SQLite format 3\x00rest")
    swapped = tmp_path / "scan.log"
    try:
        os.link(db, swapped)
    except OSError:
        pytest.skip("no hard links here")
    with pytest.raises(OSError):
        cli._open_log(swapped, str(db))
    assert db.read_bytes() == b"SQLite format 3\x00rest"
    swapped.unlink()
    try:
        swapped.symlink_to(db)
    except OSError:
        pytest.skip("no symbolic links here")
    with pytest.raises(OSError):
        cli._open_log(swapped, str(db))
    assert db.read_bytes() == b"SQLite format 3\x00rest"
    swapped.unlink()
    with cli._open_log(swapped, str(db)) as log:
        log.write("x")
    if os.name == "posix":
        assert swapped.stat().st_mode & 0o077 == 0


def test_another_sqlite_database_named_log_is_not_emptied(tmp_path: Path) -> None:
    from lucille.scan import cli

    other = tmp_path / "other.log"
    other.write_bytes(b"SQLite format 3\x00pages")
    with pytest.raises(OSError, match="SQLite"):
        cli._open_log(other, str(tmp_path / "s.db"))
    assert other.read_bytes() == b"SQLite format 3\x00pages"
    plain = tmp_path / "plain.log"
    plain.write_text("an old run, longer than the new one\n", encoding="utf-8")
    with cli._open_log(plain, str(tmp_path / "s.db")) as log:
        log.write("new\n")
    assert plain.read_text("utf-8") == "new\n"


def test_a_log_a_source_link_leads_to_is_refused(
    repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    hidden = repo / ".source.log"
    hidden.write_text("       IDENTIFICATION DIVISION.\n", encoding="utf-8")
    try:
        (repo / "MAIN.cbl").symlink_to(hidden)
    except OSError:
        pytest.skip("no symbolic links here")
    assert _scan(repo, tmp_path, "--log-file", str(hidden)) == 2
    assert "symbolic link in the repository" in capsys.readouterr().err
    assert hidden.read_text("utf-8") == "       IDENTIFICATION DIVISION.\n"


@pytest.mark.parametrize(
    "name", ["lucille.toml", "pyproject.toml", "MAIN.cbl", "scan.txt"]
)
def test_a_new_log_must_be_named_dot_log(
    repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str], name: str
) -> None:
    """A new file under another name could be read back by the next scan as
    a config or a source member."""
    target = repo / name
    assert _scan(repo, tmp_path, "--log-file", str(target)) == 2
    assert "must end in .log" in capsys.readouterr().err
    assert not target.exists()


def test_the_config_reached_through_a_link_is_refused(
    repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A ``lucille.toml`` above the repository that links to a ``.log`` file."""
    settings = tmp_path / "settings.log"
    settings.write_text("[cobol]\n", encoding="utf-8")
    try:
        (tmp_path / "lucille.toml").symlink_to(settings)
    except OSError:
        pytest.skip("no symbolic links here")
    assert _scan(repo, tmp_path, "--log-file", str(settings)) == 2
    assert "project config" in capsys.readouterr().err
    assert settings.read_text(encoding="utf-8") == "[cobol]\n"


@pytest.mark.parametrize("existing", [True, False])
def test_a_log_in_the_repo_is_refused_when_log_is_a_source_suffix(
    repo: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    existing: bool,
) -> None:
    (repo / "lucille.toml").write_text(
        '[cobol.project]\nextensions = ["log"]\n', encoding="utf-8"
    )
    member = repo / "MAIN.log"
    if existing:
        member.write_text("       PROGRAM-ID. MAIN.\n", encoding="utf-8")
    assert _scan(repo, tmp_path, "--log-file", str(member)) == 2
    assert "extensions" in capsys.readouterr().err
    if existing:
        assert member.read_text(encoding="utf-8") == "       PROGRAM-ID. MAIN.\n"


@pytest.mark.skipif(
    sys.platform == "win32",
    reason="Windows cannot rename over a file another handle holds open",
)
def test_a_new_log_never_writes_into_the_file_it_replaces(tmp_path: Path) -> None:
    """The log is a new file renamed over the name: whatever the old name
    led to keeps its bytes, and a writer still holding the old file is not
    mixed into the new log."""
    from lucille.scan import cli

    old = tmp_path / "scan.log"
    old.write_text("an old run\n", encoding="utf-8")
    with open(old, encoding="utf-8") as reader:
        with cli._open_log(old, str(tmp_path / "s.db")) as log:
            log.write("new\n")
        assert reader.read() == "an old run\n"
    assert old.read_text("utf-8") == "new\n"
    assert not [p for p in tmp_path.iterdir() if p.name.endswith(".tmp")]


def test_a_new_log_cannot_bring_a_dangling_config_link_to_life(
    repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    settings = tmp_path / "settings.log"
    try:
        (repo / "lucille.toml").symlink_to(settings)
    except OSError:
        pytest.skip("no symbolic links here")
    assert _scan(repo, tmp_path, "--log-file", str(settings)) == 2
    assert "project config" in capsys.readouterr().err
    assert not settings.exists()


def test_a_directory_is_never_replaced(tmp_path: Path) -> None:
    from lucille.scan import cli

    folder = tmp_path / "logs.log"
    folder.mkdir()
    with pytest.raises(OSError, match="directory"):
        cli._open_log(folder, str(tmp_path / "s.db"))
    assert folder.is_dir()


def test_a_dangling_source_link_to_a_new_log_is_refused(
    repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    log = tmp_path / "new.log"
    try:
        (repo / "GHOST.cbl").symlink_to(log)
    except OSError:
        pytest.skip("no symbolic links here")
    assert _scan(repo, tmp_path, "--log-file", str(log)) == 2
    assert "symbolic link in the repository" in capsys.readouterr().err
    assert not log.exists()


def test_a_looping_config_link_is_no_match(repo: Path, tmp_path: Path) -> None:
    loop = tmp_path / "pyproject.toml"
    try:
        loop.symlink_to(loop)
    except OSError:
        pytest.skip("no symbolic links here")
    log = tmp_path / "scan.log"
    assert _scan(repo, tmp_path, "--log-file", str(log)) == 0
    assert log.exists()


def test_a_log_that_cannot_be_flushed_still_restores_the_levels(
    capsys: pytest.CaptureFixture[str],
) -> None:
    from lucille.scan import timing

    class Broken(io.StringIO):
        failed = False

        def close(self) -> None:
            if not self.failed:
                self.failed = True
                raise OSError("disk full")
            super().close()

    root = logging.getLogger("lucille")
    before = (root.level, logging.getLogger("lucille.scan").level)
    remove = timing.configure(logging.INFO, prog="lu scan", log_file=Broken())
    remove()
    assert (root.level, logging.getLogger("lucille.scan").level) == before
    assert "not fully written: disk full" in capsys.readouterr().err


def test_a_log_write_failure_names_no_record(
    capsys: pytest.CaptureFixture[str],
) -> None:
    from lucille.scan import timing

    class Full(io.StringIO):
        def write(self, text: str) -> int:
            raise OSError("disk full")

    remove = timing.configure(logging.INFO, prog="lu scan", log_file=Full())
    try:
        log = logging.getLogger("lucille.scan.test")
        log.info("member %s", "SECRET.cbl")
        log.info("member %s", "OTHER.cbl")
    finally:
        remove()
    err = capsys.readouterr().err
    assert err.count("not fully written: disk full") == 1
    assert "SECRET" not in err and "OTHER" not in err


def test_the_scan_log_does_not_reach_a_host_handler() -> None:
    from lucille.scan import timing

    seen: list[str] = []

    class Host(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            seen.append(record.getMessage())

    host = Host()
    logging.getLogger().addHandler(host)
    lucille = logging.getLogger("lucille")
    propagate = lucille.propagate
    try:
        remove = timing.configure(logging.INFO, prog="lu scan", log_file=io.StringIO())
        logging.getLogger("lucille.scan.test").info("member SECRET.cbl")
        remove()
    finally:
        logging.getLogger().removeHandler(host)
    assert seen == []
    assert lucille.propagate == propagate


def test_a_handler_already_on_lucille_keeps_its_own_detail() -> None:
    from lucille.scan import timing

    seen: list[str] = []

    class Host(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            seen.append(record.getMessage())

    host = Host()
    lucille = logging.getLogger("lucille")
    level = lucille.level
    lucille.addHandler(host)
    lucille.setLevel(logging.WARNING)
    try:
        remove = timing.configure(logging.DEBUG, prog="lu scan", log_file=io.StringIO())
        logging.getLogger("lucille.scan.test").debug("member SECRET.cbl")
        logging.getLogger("lucille.scan.test").warning("kept")
        remove()
        logging.getLogger("lucille.scan.test").warning("after")
    finally:
        lucille.removeHandler(host)
        lucille.setLevel(level)
    assert seen == ["kept", "after"]
    assert host.filters == []


def test_a_closed_stderr_does_not_stop_the_warning(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from lucille.scan import timing

    closed = io.StringIO()
    closed.close()
    monkeypatch.setattr(sys, "stderr", closed)
    timing._warn("lu scan", OSError("disk full"))


def test_a_broken_stderr_does_not_stop_the_warning(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from lucille.scan import timing

    class Broken(io.StringIO):
        def write(self, text: str) -> int:
            raise OSError("stderr gone")

    monkeypatch.setattr(sys, "stderr", Broken())
    timing._warn("lu scan", OSError("disk full"))
