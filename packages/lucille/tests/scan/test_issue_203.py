"""#203: a scan that seems to hang says where it is, and a project's
preprocessor runs once per file read, not once per program that reads it."""

from __future__ import annotations

import io
import logging
import os
import tempfile
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from lucille.core import preprocessors, tracing
from lucille.scan import results, timing
from lucille.scan.cli import main

COUNTING = (
    "import os\n"
    "def preprocess(text, path):\n"
    "    with open(os.environ['PP_CALLS'], 'a') as f:\n"
    "        f.write(path + '\\n')\n"
    "    return text.replace('@hlq@', 'PROD')\n"
)

COPYBOOK = "       01 REC.\n          05 F1 PIC X(10).\n"


def _program(name: str) -> str:
    return (
        "       IDENTIFICATION DIVISION.\n"
        f"       PROGRAM-ID. {name}.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        "           COPY REC.\n"
        "       PROCEDURE DIVISION.\n"
        "           MOVE SPACES TO F1\n"
        "           GOBACK.\n"
    )


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    root = tmp_path / "repo"
    files = {
        "lucille.toml": '[preprocess]\nmodules = ["tools/pp.py"]\n',
        "tools/pp.py": COUNTING,
        "cpy/REC.cpy": COPYBOOK,
        "jcl/J1.jcl": "//J1 JOB 1\n//S1 EXEC PGM=P1\n//IN DD DSN=@hlq@.IN,DISP=SHR\n",
    }
    for n in range(1, 7):
        files[f"cbl/P{n}.cbl"] = _program(f"P{n}")
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")
    monkeypatch.setenv("PP_CALLS", str(tmp_path / "calls.txt"))
    monkeypatch.delenv(preprocessors.DISABLE_ENV, raising=False)
    preprocessors.clear_caches()
    yield root
    preprocessors.clear_caches()


@pytest.fixture(autouse=True)
def _levels() -> Iterator[None]:
    names = ("lucille", "lucille.scan")
    before = {n: logging.getLogger(n).level for n in names}
    yield
    for name, level in before.items():
        logging.getLogger(name).setLevel(level)


def _calls(tmp_path: Path) -> list[str]:
    log = tmp_path / "calls.txt"
    return log.read_text().splitlines() if log.exists() else []


def test_each_file_runs_the_preprocessor_once_in_the_scanning_process(
    repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Before: the copybook ran the hook once per program COPYing it, plus
    the JCL once to sort it and again to extract it."""
    db = tmp_path / "s.db"
    flags = ["--no-progress", "--no-results", "--jobs", "1", "-v"]
    assert main([str(repo), "--db", str(db), *flags]) == 0
    calls = _calls(tmp_path)
    assert sorted(calls) == sorted(set(calls))  # no file twice
    assert str(repo / "cpy" / "REC.cpy") in calls
    err = capsys.readouterr().err
    assert f"preprocessor {repo / 'tools' / 'pp.py'}: " in err
    assert "reads reused" in err


def test_trace_logs_each_file_and_each_call(
    repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = tmp_path / "s.db"
    flags = ["--no-progress", "--no-results", "--jobs", "1", "--trace"]
    assert main([str(repo), "--db", str(db), *flags]) == 0
    err = capsys.readouterr().err
    assert "TRACE lucille.scan.runner: reading jcl/J1.jcl" in err
    assert "TRACE lucille.scan.runner: extracting cbl/P1.cbl (cobol)" in err
    assert "TRACE lucille.core.preprocessors: preprocessor call: " in err


def test_level_for_trace() -> None:
    assert timing.level_for(3, False) == tracing.TRACE
    assert timing.level_for(0, False, trace=True) == tracing.TRACE
    assert timing.level_for(1, True, trace=False) == logging.DEBUG


@pytest.mark.parametrize("value", ["-1", "nan", "inf", "soon"])
def test_heartbeat_takes_seconds(
    value: str, repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = tmp_path / "s.db"
    assert main([str(repo), "--db", str(db), "--heartbeat", value]) == 2
    assert "expected seconds" in capsys.readouterr().err


def test_a_heartbeat_names_the_step_and_what_it_is_on(
    caplog: pytest.LogCaptureFixture,
) -> None:
    beat = timing.Heartbeat(3600)
    try:
        with (
            caplog.at_level(logging.INFO, logger="lucille.scan"),
            timing.timed(logging.getLogger("lucille.scan.t"), "storing results"),
            timing.working("results: reach (pid 1)", lambda: "parsing P7.cbl"),
            timing.working("extracting P8.cbl"),
        ):
            beat.beat()
    finally:
        beat.stop()
    said = [r.getMessage() for r in caplog.records if r.name == "lucille.scan"]
    assert said[0].startswith("still working: storing results (")
    assert any("results: reach (pid 1): parsing P7.cbl" in s for s in said)
    assert any(s.endswith(": extracting P8.cbl") for s in said)
    # once no heartbeat watches, nothing is recorded
    with timing.working("unseen"):
        assert timing.snapshot() == []


def test_a_heartbeat_says_how_many_more(caplog: pytest.LogCaptureFixture) -> None:
    beat = timing.Heartbeat(3600)
    try:
        for n in range(timing.HEARTBEAT_ITEMS + 2):
            timing.begin(f"item {n}")
        lines = timing.snapshot()
    finally:
        beat.stop()
    assert lines[0] == "still working: between steps"
    assert lines[-1] == "  ... and 2 more in progress"
    assert timing.snapshot() == []


def test_a_detail_that_fails_says_nothing() -> None:
    def broken() -> str:
        raise RuntimeError("gone")

    beat = timing.Heartbeat(3600)
    try:
        with timing.working("item", broken):
            assert timing.snapshot()[1].endswith(": item")
    finally:
        beat.stop()


def test_trace_adds_the_stacks(caplog: pytest.LogCaptureFixture) -> None:
    beat = timing.Heartbeat(3600)
    try:
        with caplog.at_level(tracing.TRACE, logger="lucille.scan"):
            # as the heartbeat thread does: every stack but its own
            other = threading.Thread(target=beat.beat)
            other.start()
            other.join()
    finally:
        beat.stop()
    said = [r.getMessage() for r in caplog.records]
    assert any(s.startswith("stack of thread MainThread") for s in said)
    assert any("test_trace_adds_the_stacks" in s for s in said)


def test_the_heartbeat_thread_runs_on_its_own(
    caplog: pytest.LogCaptureFixture,
) -> None:
    out = io.StringIO()
    remove = timing.configure(logging.INFO, stream=out, heartbeat=0.05)
    try:
        with timing.working("slow file"):
            deadline = time.monotonic() + 10
            while "slow file" not in out.getvalue() and time.monotonic() < deadline:
                time.sleep(0.02)
    finally:
        remove()
    assert "in progress" in out.getvalue()
    assert "slow file" in out.getvalue()


def test_the_last_logged_line_leaves_the_write_offset(tmp_path: Path) -> None:
    with tempfile.TemporaryFile() as handle:
        assert results._last_logged(handle) == ""
        handle.write(f"{tracing.PREFIX}1ms INFO a: one\nnot a log line\n".encode())
        handle.write(f"{tracing.PREFIX}2ms INFO a: two\n".encode())
        handle.flush()
        offset = handle.tell()
        assert results._last_logged(handle) == "2ms INFO a: two"
        assert handle.tell() == offset


def test_the_children_log_only_under_verbose() -> None:
    env: dict[str, str] = {}
    log = logging.getLogger("lucille.scan.results")
    before = log.level
    try:
        log.setLevel(logging.WARNING)
        results._child_log_env(env)
        assert tracing.ENV not in env
        log.setLevel(logging.INFO)
        results._child_log_env(env)
        assert env[tracing.ENV] == "INFO"
        log.setLevel(1)
        results._child_log_env(env)
        assert env[tracing.ENV] == "TRACE"
    finally:
        log.setLevel(before)


def test_children_log_into_the_scan_log_and_still_succeed(
    repo: Path, tmp_path: Path
) -> None:
    """The results commands' log lines on stderr are not taken for an error
    (change-scope's exit 1 is expected only with nothing on stderr)."""
    db = tmp_path / "s.db"
    log_file = tmp_path / "scan.log"
    flags = ["--no-progress", "--jobs", "1", "-vv", "--log-file", str(log_file)]
    env_before = os.environ.get(tracing.ENV)
    assert main([str(repo), "--db", str(db), *flags]) == 0
    assert os.environ.get(tracing.ENV) == env_before
    text = log_file.read_text()
    assert "results: cobol analyze reach | " in text
    assert "results: started cobol analyze reach" in text
    assert "results: cobol analyze reach: done within " in text
    assert "results_error" not in text


def test_hanging_jcl_preprocessor_times_out_and_scan_recovers(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """#203: a JCL deparam preprocessor that hangs during ``_prepare`` /
    extraction times out cleanly via ``[preprocess] timeout_seconds`` instead
    of hanging ``lu scan`` forever, and retries on the next incremental scan."""
    flag = tmp_path / "hang"
    flag.write_text("", encoding="utf-8")
    root = tmp_path / "repo"
    (root / "jcl").mkdir(parents=True)
    (root / "tools").mkdir(parents=True)
    (root / "lucille.toml").write_text(
        '[preprocess]\nmodules = ["tools/deparam.py"]\ntimeout_seconds = 0.2\n',
        encoding="utf-8",
    )
    (root / "tools" / "deparam.py").write_text(
        "import os, time\n"
        "def preprocess(text, path):\n"
        f"    if path.endswith('BAD.jcl') and os.path.exists({str(flag)!r}):\n"
        "        for _ in range(1500):\n"
        "            time.sleep(0.02)\n"
        "    return text.replace('@hlq@', 'PROD')\n",
        encoding="utf-8",
    )
    (root / "jcl" / "BAD.jcl").write_text(
        "//BADJOB JOB 1\n//S1 EXEC PGM=P1\n//IN DD DSN=@hlq@.BAD,DISP=SHR\n",
        encoding="utf-8",
    )
    (root / "jcl" / "GOOD.jcl").write_text(
        "//GOODJOB JOB 1\n//S1 EXEC PGM=P2\n//IN DD DSN=@hlq@.GOOD,DISP=SHR\n",
        encoding="utf-8",
    )
    db = tmp_path / "s.db"
    started = time.monotonic()
    rc = main(
        [
            str(root),
            "--db",
            str(db),
            "--no-progress",
            "--no-results",
            "--jobs",
            "1",
            "-v",
        ]
    )
    elapsed = time.monotonic() - started
    err = capsys.readouterr().err
    assert rc == 0
    assert elapsed < 15.0
    assert "timed out" in err

    # Once the preprocessor stops hanging, --incremental re-extracts BAD.jcl.
    flag.unlink()
    rc2 = main(
        [
            str(root),
            "--db",
            str(db),
            "--incremental",
            "--no-progress",
            "--no-results",
            "--jobs",
            "1",
        ]
    )
    assert rc2 == 0
    import sqlite3

    with sqlite3.connect(db) as con:
        dsns = {
            row[0]
            for row in con.execute(
                "SELECT target_name FROM connections WHERE target_kind = 'dataset'"
            )
        }
    assert "PROD.GOOD" in dsns
    assert "PROD.BAD" in dsns


def test_trace_logs_active_preprocessors_and_per_file_stages(
    repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = tmp_path / "s.db"
    flags = ["--no-progress", "--no-results", "--jobs", "1", "--trace"]
    assert main([str(repo), "--db", str(db), *flags]) == 0
    err = capsys.readouterr().err
    assert "active preprocessors (1, timeout 60s):" in err
    assert "TRACE lucille.scan.runner: reading jcl/J1.jcl" in err
    assert "TRACE lucille.scan.runner: read jcl/J1.jcl: kind=job" in err
    assert "TRACE lucille.scan.runner: preprocessing jcl/J1.jcl (jcl)" in err
    assert "TRACE lucille.scan.runner: parsing jcl/J1.jcl (jcl, read+preprocess" in err
    assert "TRACE lucille.scan.runner: extracted jcl/J1.jcl (jcl, ok, extract" in err


def test_proc_name_fast_path_and_include_fallback() -> None:
    from lucille.scan import jcl as scan_jcl

    assert (
        scan_jcl.proc_name("//* comment\n//MYPROC  PROC HLQ=PROD\n", "STEM") == "MYPROC"
    )
    assert (
        scan_jcl.proc_name(
            "/*ROUTE PRINT LOCAL\n//MYPROC PROC\n//S1 EXEC PGM=IEFBR14\n", "STEM"
        )
        == "MYPROC"
    )
    assert scan_jcl.proc_name("//  PROC HLQ=PROD\n//S1 EXEC PGM=A\n", "STEM") == "STEM"
    assert scan_jcl.proc_name("//S1 EXEC PGM=A\n", "STEM") == "STEM"
    assert (
        scan_jcl.proc_name("// INCLUDE MEMBER=HDR\n//S1 EXEC PGM=A\n", "STEM") == "STEM"
    )
