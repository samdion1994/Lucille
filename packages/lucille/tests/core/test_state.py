"""lucille.core.state: the per-user state layout, eviction and `lu cache` (#66)."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from lucille.core import state


@pytest.fixture
def root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv(state.STATE_ENV, str(tmp_path / "state"))
    monkeypatch.delenv(state.CACHE_MAX_ENV, raising=False)
    return tmp_path / "state"


def _put(path: Path, size: int, age: float) -> Path:
    """A file of *size* bytes last touched *age* seconds before 1e9."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * size)
    os.utime(path, (1e9 - age, 1e9 - age))
    return path


class TestRoot:
    def test_windows_uses_local_app_data(self, tmp_path: Path) -> None:
        got = state.state_root(
            platform="win32", environ={"LOCALAPPDATA": "C:/L"}, home=tmp_path
        )
        assert got == Path("C:/L") / "lucille"

    def test_windows_without_local_app_data(self, tmp_path: Path) -> None:
        got = state.state_root(platform="win32", environ={}, home=tmp_path)
        assert got == tmp_path / "AppData" / "Local" / "lucille"

    def test_macos_uses_library_caches(self, tmp_path: Path) -> None:
        got = state.state_root(platform="darwin", environ={}, home=tmp_path)
        assert got == tmp_path / "Library" / "Caches" / "lucille"

    def test_linux_follows_xdg(self, tmp_path: Path) -> None:
        env = {"XDG_CACHE_HOME": "/xdg"}
        assert state.state_root(platform="linux", environ=env, home=tmp_path) == (
            Path("/xdg") / "lucille"
        )
        assert state.state_root(platform="linux", environ={}, home=tmp_path) == (
            tmp_path / ".cache" / "lucille"
        )

    def test_the_override_wins_everywhere(self, tmp_path: Path) -> None:
        env = {state.STATE_ENV: "/o", "LOCALAPPDATA": "C:/L"}
        assert state.state_root(platform="win32", environ=env) == Path("/o")

    def test_areas(self, root: Path) -> None:
        assert state.area_dir("facts") == root / "cache" / "facts"
        assert state.area_dir("toolchains") == root / "toolchains"
        with pytest.raises(ValueError, match="unknown state area"):
            state.area_dir("nope")

    @pytest.mark.parametrize(("value", "want"), [("10", 10), ("x", None), ("-1", None)])
    def test_cache_max_bytes(
        self, monkeypatch: pytest.MonkeyPatch, value: str, want: int | None
    ) -> None:
        monkeypatch.setenv(state.CACHE_MAX_ENV, value)
        assert state.cache_max_bytes() == (want or state.DEFAULT_CACHE_MAX_BYTES)


class TestEntries:
    def test_files_sharing_a_stem_are_one_entry(self, root: Path) -> None:
        facts = root / "cache" / "facts"
        _put(facts / "facts-a.sqlite", 10, 50)
        _put(facts / "facts-a.sqlite-journal", 5, 10)
        _put(facts / "facts-b.sqlite", 7, 100)
        (facts / "dir").mkdir()
        _put(facts / "dir" / "inner", 3, 1)
        found = state.entries("facts")
        assert [(e.name, e.bytes) for e in found] == [
            ("facts-b", 7),
            ("facts-a", 15),
            ("dir", 3),
        ]

    def test_a_missing_area_has_none(self, root: Path) -> None:
        assert state.entries("scan") == []

    def test_usage(self, root: Path) -> None:
        _put(root / "toolchains" / "gnucobol" / "bin", 4, 0)
        report = state.usage()
        assert report["toolchains"]["bytes"] == 4
        assert report["toolchains"]["entries"] == 1
        assert report["facts"] == {
            "path": str(root / "cache" / "facts"),
            "bytes": 0,
            "entries": 0,
        }


class TestEvict:
    def test_oldest_cache_entries_go_until_it_fits(self, root: Path) -> None:
        old = _put(root / "cache" / "facts" / "facts-old.sqlite", 100, 300)
        mid = _put(root / "cache" / "scan" / "mid.db", 100, 200)
        new = _put(root / "cache" / "facts" / "facts-new.sqlite", 100, 100)
        tool = _put(root / "toolchains" / "big", 10_000, 999)
        removed = state.evict(max_bytes=150)
        assert [e.name for e in removed] == ["facts-old", "mid"]
        assert not old.exists() and not mid.exists()
        assert new.exists() and tool.exists()  # toolchains are never evicted

    def test_the_cache_in_use_is_kept(self, root: Path) -> None:
        used = _put(root / "cache" / "facts" / "facts-used.sqlite", 100, 300)
        other = _put(root / "cache" / "facts" / "facts-other.sqlite", 100, 100)
        assert [e.name for e in state.evict(max_bytes=0, protect=[used])] == [
            "facts-other"
        ]
        assert used.exists() and not other.exists()

    def test_recent_and_temporary_entries_are_left_to_their_writer(
        self, root: Path
    ) -> None:
        import time

        facts = root / "cache" / "facts"
        live = facts / "facts-live.sqlite"
        live.parent.mkdir(parents=True)
        live.write_bytes(b"x" * 10)  # written just now
        tmp = _put(facts / "tmpab12.tmp", 10, 9_999_999)
        assert time.time() - live.stat().st_mtime < state.EVICT_GRACE_SECONDS
        assert state.evict(max_bytes=0) == []
        assert live.exists() and tmp.exists()

    def test_under_the_cap_nothing_goes(self, root: Path) -> None:
        _put(root / "cache" / "facts" / "facts-a.sqlite", 10, 1)
        assert state.evict() == []


def test_clear(root: Path) -> None:
    _put(root / "cache" / "facts" / "facts-a.sqlite", 10, 1)
    (root / "plugins" / "claude-plugin").mkdir(parents=True)
    assert state.clear() == (1, 10)
    assert (root / "plugins" / "claude-plugin").is_dir()
    _put(root / "toolchains" / "work" / "sb" / "a", 3, 1)
    assert state.clear(state.AREAS) == (2, 3)
    # A directory is emptied in place: a bind mount of it stays valid.
    assert (root / "toolchains" / "work").is_dir()
    assert not any((root / "toolchains" / "work").iterdir())


class TestMigrate:
    def test_moves_once(self, tmp_path: Path) -> None:
        old, new = tmp_path / "old", tmp_path / "a" / "new"
        (old / "x").mkdir(parents=True)
        assert state.migrate_dir(old, new) == new
        assert (new / "x").is_dir() and not old.exists()
        assert state.migrate_dir(old, new) is None

    def test_never_overwrites(self, tmp_path: Path) -> None:
        old, new = tmp_path / "old", tmp_path / "new"
        old.mkdir()
        new.mkdir()
        assert state.migrate_dir(old, new) is None
        assert old.is_dir()

    def test_never_nests_into_a_new_that_appeared(self, tmp_path: Path) -> None:
        old, new = tmp_path / "old", tmp_path / "new"
        (old / "x").mkdir(parents=True)
        (new / "y").mkdir(parents=True)
        assert state.migrate_dir(old, new) is None
        assert not (new / "old").exists() and (old / "x").is_dir()

    def test_a_failure_leaves_both(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        old = tmp_path / "old"
        old.mkdir()

        def refuse(*args: object) -> None:
            raise PermissionError("read-only")

        monkeypatch.setattr(state.os, "rename", refuse)
        assert state.migrate_dir(old, tmp_path / "new") is None
        assert old.is_dir()


class TestCommand:
    def test_info_text(self, root: Path, capsys: pytest.CaptureFixture[str]) -> None:
        _put(root / "cache" / "facts" / "facts-a.sqlite", 2048, 1)
        assert state.command(["info"]) == 0
        out = capsys.readouterr().out
        assert f"lucille state: {root}" in out
        assert "2.0 KiB" in out and "1 entry" in out and "0 entries" in out
        assert "cache limit: 2.0 GiB" in out
        assert "cache in use: " in out and "warning" not in out

    def test_info_warns_when_the_caches_near_their_limit(
        self,
        root: Path,
        capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        facts = state.area_dir("facts")
        facts.mkdir(parents=True, exist_ok=True)
        (facts / "facts-big.sqlite").write_bytes(b"x" * 900)
        monkeypatch.setenv(state.CACHE_MAX_ENV, "1000")
        assert state.cache_bytes() >= 900
        assert state.command(["info"]) == 0
        out = capsys.readouterr().out
        assert "cache in use: " in out and "%" in out
        assert "warning: lucille's stored facts take" in out
        assert state.CACHE_MAX_ENV in out and "lu cache clear" in out
        # Under four fifths of the limit, and with no limit, it says nothing.
        assert state.nearly_full(799, 1000) is None
        assert state.nearly_full(800, 1000) is not None
        assert state.nearly_full(10**12, 0) is None

    def test_info_json(self, root: Path, capsys: pytest.CaptureFixture[str]) -> None:
        assert state.command(["info", "--json"]) == 0
        report = json.loads(capsys.readouterr().out)
        assert report["root"] == str(root)
        assert set(report["areas"]) == set(state.AREAS)

    def test_clear_one_area(
        self, root: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        _put(root / "cache" / "scan" / "s.db", 1, 1)
        _put(root / "cache" / "facts" / "f.sqlite", 1, 1)
        assert state.command(["clear", "--area", "scan"]) == 0
        assert "removed 1 entry (1 B)" in capsys.readouterr().out
        assert (root / "cache" / "facts" / "f.sqlite").exists()

    def test_no_action_and_a_bad_flag_are_usage_errors(
        self, root: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        assert state.command([]) == 2
        assert state.command(["clear", "--area", "nope"]) == 2
        assert state.command(["clear", "--all", "--area", "scan"]) == 2

    def test_sizes(self) -> None:
        assert state._size(5) == "5 B"
        assert state._size(3 * 1024**2) == "3.0 MiB"
        assert state._size(5 * 1024**4) == "5120.0 GiB"
