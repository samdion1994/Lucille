"""CodeRabbit's review of PR 182 (PostgreSQL scan database): metrics read
one snapshot, a best-effort relation outcome cannot abort the write, the
fill passes no password on a command line, and an incomplete fill is
retried on PostgreSQL."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from lucille.core.db import DB_URL_ENV, DatabaseError
from lucille.scan import db as scan_db
from lucille.scan import map_cli, metrics_cli, relations, results, runner

from .test_postgres import _FakePgServer, _write_sample_repo

_DSN = "postgresql://lucille:s3cret@localhost:5432/testdb"


def _scanned(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Any, Path]:
    server = _FakePgServer(tmp_path, deny_create_schema=False)
    monkeypatch.setitem(sys.modules, "psycopg", server)
    monkeypatch.delenv(DB_URL_ENV, raising=False)
    repo = _write_sample_repo(tmp_path)
    runner.scan_repository(repo, _DSN, store_results=False)
    return server, repo


def test_metrics_reads_one_snapshot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    server, repo = _scanned(tmp_path, monkeypatch)
    before = len(server.connections)
    args = ["--repo", str(repo), "--db", _DSN, "--format", "json"]
    assert metrics_cli.main([*args, "PAYMAIN"]) == 0
    assert "PAYMAIN" in capsys.readouterr().out
    reader = server.connections[before:]
    assert any(c.snapshots[:1] == ["BEGIN"] for c in reader)


class _Recording:
    """A connection whose ``scans`` update fails, recording statements."""

    def __init__(self) -> None:
        self.sql: list[str] = []

    def execute(self, sql: str, params: Any = ()) -> Any:
        self.sql.append(sql)
        if sql.startswith("SELECT id, detail_json FROM scans"):
            raise DatabaseError("current transaction is aborted")
        return self


def test_relation_outcome_failure_is_rolled_back_to_its_savepoint() -> None:
    con = _Recording()
    relations._record_outcome(con, "boom")  # type: ignore[arg-type]
    assert con.sql[0] == "SAVEPOINT relation_outcome"
    assert "ROLLBACK TO SAVEPOINT relation_outcome" in con.sql
    assert con.sql[-1] == "RELEASE SAVEPOINT relation_outcome"


def test_fill_commands_carry_no_password(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first, then = results._commands(_DSN)
    assert not any("s3cret" in part for cmd in [*first, *then] for part in cmd)
    seen: dict[str, Any] = {}

    class _NoRun:
        def __init__(self, root: Path, env: dict[str, str] | None = None) -> None:
            seen["env"] = env
            self.running: list[Any] = []
            self.error = None

        def start(self, commands: list[list[str]]) -> list[Any]:
            seen.setdefault("commands", []).extend(commands)
            return []

    monkeypatch.setattr(results, "_Fill", _NoRun)
    monkeypatch.setattr(results, "_has_cobol_programs", lambda db: True)
    monkeypatch.setattr(results, "_copybook_args", lambda db, root: [])
    monkeypatch.setattr(results, "write_tables", lambda *a, **k: {})
    results.fill(tmp_path, _DSN)
    assert seen["env"]["PGPASSWORD"] == "s3cret"
    assert not any("s3cret" in part for cmd in seen["commands"] for part in cmd)


def test_incomplete_fill_is_marked_and_scanned_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, repo = _scanned(tmp_path, monkeypatch)
    results._mark_incomplete(_DSN, None, "copybook-impact: cannot start")
    con = scan_db.connect(_DSN, readonly=True)
    try:
        detail = con.execute(
            "SELECT detail_json FROM scans ORDER BY id DESC LIMIT 1"
        ).fetchone()[0]
    finally:
        con.close()
    assert results.results_failed(detail)
    assert json.loads(detail)[results.RESULTS_ERROR].startswith("copybook-impact")
    assert map_cli._incomplete(_DSN)
    assert not map_cli._up_to_date(_DSN, repo)

    # run from another folder: the stored repository is scanned again, never
    # the current one into another repository's database
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    scanned: list[tuple[Path, str]] = []

    def scan(root: Path, db: str, **_kw: Any) -> Any:
        scanned.append((root, db))
        return SimpleNamespace(results=None)

    monkeypatch.setattr(runner, "scan_repository", scan)
    map_cli._open(_DSN, str(elsewhere))
    assert scanned == [(repo, _DSN)]


def test_incomplete_scan_of_a_missing_repository_is_not_replaced(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, repo = _scanned(tmp_path, monkeypatch)
    results._mark_incomplete(_DSN, None, "copybook-impact: cannot start")
    moved = tmp_path / "moved"
    repo.rename(moved)
    other = tmp_path / "other"
    other.mkdir()
    monkeypatch.setattr(
        runner, "scan_repository", lambda *a, **k: pytest.fail("scanned")
    )
    problem = map_cli._open(_DSN, str(other))
    assert isinstance(problem, str)
    assert "incomplete" in problem
    assert "s3cret" not in problem


def _last_detail() -> dict[str, Any]:
    con = scan_db.connect(_DSN, readonly=True)
    try:
        row = con.execute(
            "SELECT detail_json FROM scans ORDER BY id DESC LIMIT 1"
        ).fetchone()
    finally:
        con.close()
    detail: dict[str, Any] = json.loads(row[0])
    return detail


@pytest.mark.parametrize("where", ["commands", "tables"])
def test_a_stopped_fill_leaves_the_scan_marked_incomplete(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, where: str
) -> None:
    """Ctrl+C while the fill runs (its commands, or the table write): the
    scan row already committed is marked, so a later command scans again
    instead of reading results that were never stored."""
    _, repo = _scanned(tmp_path, monkeypatch)
    assert not results.results_failed(json.dumps(_last_detail()))

    class _Stopped:
        def __init__(self, root: Path, env: dict[str, str] | None = None) -> None:
            self.running: list[Any] = []
            self.error = None

        def start(self, commands: list[list[str]]) -> list[Any]:
            if where == "commands":
                raise KeyboardInterrupt
            return []

    def stopped_tables(*_a: Any, **_k: Any) -> dict[str, Any]:
        raise KeyboardInterrupt

    monkeypatch.setattr(results, "_Fill", _Stopped)
    monkeypatch.setattr(results, "_has_cobol_programs", lambda db: True)
    monkeypatch.setattr(results, "_copybook_args", lambda db, root: [])
    monkeypatch.setattr(results, "write_tables", stopped_tables)
    with pytest.raises(KeyboardInterrupt):
        results.fill(repo, _DSN)
    assert results.results_failed(json.dumps(_last_detail()))
    assert map_cli._incomplete(_DSN)
