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


def test_failed_read_keeps_the_maps_earlier_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A PostgreSQL database that cannot be read does not take the map's
    earlier cache with it."""
    import argparse

    monkeypatch.setenv(DB_URL_ENV, _URL)
    repo = tmp_path / "repo"
    repo.mkdir()
    out = repo / ".lucille" / "floorplan"
    stale = out / cli.CACHE_DB
    stale.parent.mkdir(parents=True)
    stale.write_bytes(b"earlier build")
    monkeypatch.setattr(cli, "_scan", lambda *a, **k: None)

    def unreadable(db: object, *, include_flow_nodes: bool = True) -> object:
        raise scan_data.ScanDataError("cannot read the scan")

    monkeypatch.setattr(cli, "load_scan", unreadable)
    args = argparse.Namespace(repo=str(repo), out=str(out), db=None, no_progress=True)
    with pytest.raises(scan_data.ScanDataError):
        cli._prepare(args, "lu floorplan")
    assert stale.read_bytes() == b"earlier build"


def test_a_link_to_the_map_folder_finds_the_checkouts_postgres(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """maps/current -> repo/.lucille/floorplan: the configuration is looked
    up from the checkout the link leads to as well, not only from maps/."""
    monkeypatch.delenv(DB_URL_ENV, raising=False)
    repo = tmp_path / "repo"
    inside = repo / ".lucille" / "floorplan"
    inside.mkdir(parents=True)
    (repo / "lucille.toml").write_text(f'[scan]\ndb = "{_URL}"\n', "utf-8")
    (tmp_path / "maps").mkdir()
    alias = tmp_path / "maps" / "current"
    alias.symlink_to(inside, target_is_directory=True)
    assert scan_data.map_scan_db(alias) == _URL
    assert cli._readers_see(_URL, alias)


def test_a_linked_lucille_folder_finds_no_configured_postgres(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(DB_URL_ENV, raising=False)
    real = tmp_path / "real"
    (real / "floorplan").mkdir(parents=True)
    (real / "lucille.toml").write_text(f'[scan]\ndb = "{_URL}"\n', "utf-8")
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / ".lucille").symlink_to(real, target_is_directory=True)
    out = repo / ".lucille" / "floorplan"
    assert scan_data.map_scan_db(out) == out / ".cache" / "scan.db"
