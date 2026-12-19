"""Regression tests for the 2026-12-17 scan fixes: fill timeout kills the
child's process tree, many copybook folders go to a child by config file,
the PostgreSQL target guard checks views too, the fill's stderr tail reads on
Windows, and a reader refuses a directory named as ``--db``."""

from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from lucille.cobol.api import load_project_config
from lucille.core import tracing
from lucille.scan import map_cli, results, runner

_COMMAND = [
    sys.executable,
    "-P",
    "-m",
    "lucille",
    "cobol",
    "analyze",
    "reach",
    "--all-paths",
    results.FILL_FIELD,
    ".",
]


def test_fill_timeout_kills_the_command_tree_and_records_the_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    killed: list[Any] = []
    seen: dict[str, Any] = {}

    class Process:
        pid = 4242

        def __init__(self, command: list[str], **kwargs: Any) -> None:
            self.stderr = kwargs["stderr"]
            self.stderr.write(f"{tracing.PREFIX}1ms INFO a: timeout tail\n".encode())
            self.stderr.flush()
            seen["process"] = self

        def wait(self, timeout: float | None = None) -> int:
            if not killed:
                raise subprocess.TimeoutExpired(_COMMAND, timeout or 0)
            return -9

        def kill(self) -> None:
            pytest.fail("timeout must kill the whole tree, not just the command")

    monkeypatch.setattr(results.subprocess, "Popen", Process)
    monkeypatch.setattr(results, "_kill_group", lambda process: killed.append(process))
    run = results._Fill(tmp_path)
    run.deadline = time.monotonic() - 1
    started = run.start([_COMMAND])
    assert len(started) == 1
    command, process, err_file = started[0]
    run.wait(command, process, err_file)
    assert killed == [seen["process"]]
    assert err_file.closed
    assert run.error is not None
    assert "still running after" in run.error
    assert "timeout tail" in run.error


def _copybook_db(db: Path, folders: list[str]) -> None:
    con = sqlite3.connect(db)
    try:
        con.execute("CREATE TABLE files (path TEXT, kind TEXT, language TEXT)")
        con.executemany(
            "INSERT INTO files VALUES (?, 'copybook', 'cobol')",
            [(f"{folder}/REC.cpy",) for folder in folders],
        )
        con.commit()
    finally:
        con.close()


def test_many_copybook_folders_are_passed_in_one_config_file(
    tmp_path: Path,
) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    folders = [f"cpy/c{index:04d}" for index in range(1000)]
    db = tmp_path / "scan.db"
    _copybook_db(db, folders)
    args = results._copybook_args(db, root)
    assert len(args) == 1
    assert args[0].startswith("--config=")
    config_path = Path(args[0].split("=", 1)[1])
    try:
        assert config_path.is_file()
        config = load_project_config(path=config_path)
        assert config.copybook_path == tuple(
            str((root / folder).resolve()) for folder in sorted(folders)
        )
        first, then = results._commands(db, args)
        for command in (*first, *then):
            assert args[0] in command
            assert not any(part.startswith("--copybook-path=") for part in command)
            assert sum(len(part) + 1 for part in command) < 32767
    finally:
        results._remove_copybook_config(args)
    assert not config_path.exists()


def test_configured_copybook_folders_lead_the_temporary_config(
    tmp_path: Path,
) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    configured = root / "first"
    configured.mkdir()
    (root / "lucille.toml").write_text(
        '[cobol]\nversion = 1\n[cobol.project]\ncopybook_path = ["first"]\n',
        encoding="utf-8",
    )
    folders = ["first", *(f"cpy/c{index:04d}" for index in range(1000))]
    db = tmp_path / "scan.db"
    _copybook_db(db, folders)
    args = results._copybook_args(db, root)
    assert len(args) == 1 and args[0].startswith("--config=")
    try:
        config = load_project_config(path=Path(args[0].split("=", 1)[1]))
        assert config.copybook_path[0] == str(configured.resolve())
        assert len(config.copybook_path) == 1001
    finally:
        results._remove_copybook_config(args)


def test_many_copybook_folders_work_through_a_real_fill(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "repo"
    (root / "src").mkdir(parents=True)
    (root / "cpy").mkdir()
    (root / "src" / "PROGA.cbl").write_text(
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. PROGA.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        "       COPY CUSTREC.\n"
        "       01  WS-TOTAL            PIC 9(7).\n"
        "       PROCEDURE DIVISION.\n"
        "       MAIN-PARA.\n"
        "           MOVE CUST-BALANCE TO WS-TOTAL.\n"
        "           GOBACK.\n",
        encoding="utf-8",
    )
    (root / "cpy" / "CUSTREC.cpy").write_text(
        "       01  CUST-RECORD.\n           05  CUST-BALANCE    PIC 9(7).\n",
        encoding="utf-8",
    )
    db = tmp_path / "scan.db"
    monkeypatch.setattr(results, "_COPYBOOK_ARGV_LIMIT", 1)
    written: list[Path | None] = []
    real = results._write_copybook_config

    def track(root: Path, folders: list[str]) -> Path | None:
        path = real(root, folders)
        written.append(path)
        return path

    monkeypatch.setattr(results, "_write_copybook_config", track)
    summary = runner.scan_repository(root, db, jobs=1, store_results=True)
    assert summary.results["error"] is None
    assert written and written[0] is not None
    assert not written[0].exists()
    con = sqlite3.connect(db)
    try:
        names = {row[0] for row in con.execute("SELECT name FROM data_items")}
    finally:
        con.close()
    assert "CUST-BALANCE" in names


def test_last_logged_reads_a_fill_handle_without_moving_its_offset(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Process:
        pid = 5151

        def __init__(self, command: list[str], **kwargs: Any) -> None:
            self.stderr = kwargs["stderr"]
            self.stderr.write(
                f"{tracing.PREFIX}1ms INFO a: first\n"
                f"{tracing.PREFIX}2ms INFO a: fill line\n".encode()
            )
            self.stderr.flush()

        def wait(self, timeout: float | None = None) -> int:
            return 0

    monkeypatch.setattr(results.subprocess, "Popen", Process)
    run = results._Fill(tmp_path)
    started = run.start([_COMMAND])
    assert len(started) == 1
    command, process, err_file = started[0]
    offset = os.lseek(err_file.fileno(), 0, os.SEEK_CUR)
    assert results._last_logged(err_file) == "2ms INFO a: fill line"
    assert os.lseek(err_file.fileno(), 0, os.SEEK_CUR) == offset
    assert err_file.tell() == offset
    run.wait(command, process, err_file)
    assert err_file.closed


def test_last_logged_without_pread_uses_independent_handle_and_unlinks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delattr(results.os, "pread", raising=False)

    class Process:
        pid = 5152

        def __init__(self, command: list[str], **kwargs: Any) -> None:
            self.stderr = kwargs["stderr"]
            self.stderr.write(
                f"{tracing.PREFIX}1ms INFO a: first\n"
                f"{tracing.PREFIX}2ms INFO a: win line\n".encode()
            )
            self.stderr.flush()

        def wait(self, timeout: float | None = None) -> int:
            return 0

    monkeypatch.setattr(results.subprocess, "Popen", Process)
    run = results._Fill(tmp_path)
    started = run.start([_COMMAND])
    assert len(started) == 1
    command, process, err_file = started[0]
    err_path = Path(err_file.name)
    assert err_path.is_file()
    offset = os.lseek(err_file.fileno(), 0, os.SEEK_CUR)
    # _last_logged must never seek the child's fd on the non-pread path
    monkeypatch.setattr(
        results.os,
        "lseek",
        lambda *a, **k: pytest.fail("must not seek the shared stderr fd"),
    )
    assert results._last_logged(err_file) == "2ms INFO a: win line"
    monkeypatch.undo()
    assert os.lseek(err_file.fileno(), 0, os.SEEK_CUR) == offset
    run.wait(command, process, err_file)
    assert err_file.closed
    assert not err_path.exists()


def test_reader_rejects_an_existing_directory_as_db_before_scanning(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    target = tmp_path / "dbdir"
    target.mkdir()
    monkeypatch.setattr(
        runner, "scan_repository", lambda *a, **k: pytest.fail("must not scan")
    )
    assert (
        map_cli.entry_points_main(["--db", str(target), "--repo", str(tmp_path)]) == 2
    )
    err = capsys.readouterr().err
    assert "is a directory" in err
    assert "scanning" not in err
    assert target.is_dir()
    assert not (tmp_path / "dbdir.lock").exists()
