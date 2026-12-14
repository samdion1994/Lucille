"""A PostgreSQL scan database named by URL in the workspace tools: its
password stays out of what is shown, logged or written, and a database
scanned from another folder is read as it is (PR 166 review)."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import pytest

from lucille.workspace.agent import CobolTools, Workspace
from lucille.workspace.agent.envelope import Response
from lucille.workspace.agent.scope_store import ScopeDatabase
from lucille.workspace.cli import ask
from lucille.workspace.floorplan.agents import CopilotAgent
from lucille.workspace.floorplan.scan_data import map_scan_db
from lucille.workspace.floorplan.scan_facts import ScanFacts

URL = "postgresql://scan:s3cr3t@db.example:5432/lucille"


def test_shown_commands_mask_the_database_password() -> None:
    line = ask.shown([ask.LU, "metrics", "--top", "5", "--db", URL])
    assert "s3cr3t" not in line
    assert "scan:***@db.example" in line


def test_ask_pins_a_postgres_database_scanned_elsewhere(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("LUCILLE_READ_ONLY", raising=False)
    monkeypatch.setenv("LUCILLE_DB_URL", URL)
    monkeypatch.setattr(ask, "_scan_db_root", lambda _db: tmp_path.parent / "other")
    assert ask._scan_db_pin(str(tmp_path)) == (URL, ["--db", URL])
    monkeypatch.setattr(ask, "_scan_db_root", lambda _db: tmp_path.resolve())
    assert ask._scan_db_pin(str(tmp_path)) == (URL, [])


class _Con:
    def __init__(self, row: Any) -> None:
        self.row = row

    def execute(self, *_a: Any) -> Any:
        return self

    def fetchone(self) -> Any:
        return self.row

    def close(self) -> None:
        pass


def test_agent_tools_pin_a_postgres_database_scanned_elsewhere(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import lucille.scan.api as scan_api

    monkeypatch.setenv("LUCILLE_DB_URL", URL)
    tools = CobolTools(Workspace(tmp_path))
    monkeypatch.setattr(
        scan_api, "connect_database", lambda *_a, **_k: _Con(("/elsewhere",))
    )
    response = Response()
    assert tools._foreign_default_db(response) == ["--db", URL]
    assert all("s3cr3t" not in c.detail for c in response.caveats)
    here = str(tmp_path.resolve())
    monkeypatch.setattr(scan_api, "connect_database", lambda *_a, **_k: _Con((here,)))
    assert tools._foreign_default_db(Response()) == []


def test_map_agents_get_the_password_by_environment_only(tmp_path: Path) -> None:
    agent = CopilotAgent(["copilot"], tmp_path, tmp_path / "map", db=URL)
    assert "s3cr3t" not in agent.query()
    assert agent.env()["PGPASSWORD"] == "s3cr3t"
    agent.prepare()
    assert "s3cr3t" not in agent.wrapper().read_text("utf-8")
    assert "scan@db.example" in agent.wrapper().read_text("utf-8")


def test_map_readers_follow_the_configured_postgres_database(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LUCILLE_DB_URL", URL)
    assert map_scan_db(tmp_path / ".lucille" / "floorplan") == URL


def test_scope_store_logs_never_carry_the_password(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    from lucille.core.db import DatabaseError
    from lucille.workspace.agent import scope_store

    def refuse(*_a: Any, **_k: Any) -> Any:
        raise DatabaseError("down")

    monkeypatch.setattr(scope_store, "_open_db", refuse)
    caplog.set_level(logging.DEBUG, logger=scope_store.__name__)
    assert ScopeDatabase(URL, "k").core_facts() == {}
    assert "scan:***@db.example" in caplog.text
    assert "s3cr3t" not in caplog.text


def test_aliases_name_one_parameter_per_placeholder() -> None:
    seen: list[tuple[str, tuple[Any, ...]]] = []

    class _Rec:
        def execute(self, sql: str, params: tuple[Any, ...]) -> Any:
            seen.append((sql, params))
            return self

        def fetchall(self) -> list[Any]:
            return []

    facts = ScanFacts.__new__(ScanFacts)
    facts.con = _Rec()  # type: ignore[assignment]
    facts.aliases("ACCTDAT")
    [(sql, params)] = seen
    assert sql.count("?") == len(params)
