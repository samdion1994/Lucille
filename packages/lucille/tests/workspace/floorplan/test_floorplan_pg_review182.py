"""CodeRabbit on PR 182: ``lu floorplan build REPO --out ELSEWHERE`` scans
into the PostgreSQL database ``REPO/lucille.toml`` names only when the map's
readers (``map_scan_db``) find it again from the map folder."""

from __future__ import annotations

from pathlib import Path

import pytest

from lucille.core.db import DB_URL_ENV
from lucille.workspace.floorplan import cli, scan_data

_URL = "postgresql://lucille@localhost:5432/scan"


def test_readers_see_only_what_the_map_folder_finds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(DB_URL_ENV, raising=False)
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "lucille.toml").write_text(f'[scan]\ndb = "{_URL}"\n', "utf-8")
    inside = repo / ".lucille" / "floorplan"
    elsewhere = tmp_path / "maps" / "current"
    assert cli._readers_see(_URL, inside)
    assert scan_data.map_scan_db(inside) == _URL
    assert not cli._readers_see(_URL, elsewhere)
    assert scan_data.map_scan_db(elsewhere) != _URL
    # the environment variable is seen from anywhere
    monkeypatch.setenv(DB_URL_ENV, _URL)
    assert cli._readers_see(_URL, elsewhere)
