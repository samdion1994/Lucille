"""``lucille.core.workdir``: the checkout's ``.lucille/`` folder."""

from __future__ import annotations

from pathlib import Path

import pytest

from lucille.core import workdir


def test_default_db_is_under_dot_lucille(tmp_path: Path) -> None:
    assert (
        workdir.default_db(tmp_path) == tmp_path / ".lucille" / "lucille-connections.db"
    )
    assert not (tmp_path / ".lucille").exists()  # looking creates nothing


def test_an_old_root_database_is_moved_in(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "lucille-connections.db").write_bytes(b"db")
    (tmp_path / "lucille-connections.db-wal").write_bytes(b"wal")
    assert workdir.default_db(tmp_path, migrate=False) == (
        tmp_path / "lucille-connections.db"
    )
    new = workdir.default_db(tmp_path)
    assert new == tmp_path / ".lucille" / "lucille-connections.db"
    assert new.read_bytes() == b"db"
    assert Path(f"{new}-wal").read_bytes() == b"wal"
    assert not (tmp_path / "lucille-connections.db").exists()
    assert "moved" in capsys.readouterr().err
    assert (
        "lucille-connections.db" in (tmp_path / ".lucille" / ".gitignore").read_text()
    )


def test_a_new_database_wins_over_an_old_one(tmp_path: Path) -> None:
    (tmp_path / "lucille-connections.db").write_bytes(b"old")
    (tmp_path / ".lucille").mkdir()
    (tmp_path / ".lucille" / "lucille-connections.db").write_bytes(b"new")
    assert workdir.default_db(tmp_path).read_bytes() == b"new"
    assert (tmp_path / "lucille-connections.db").read_bytes() == b"old"


def test_an_old_database_link_is_not_moved(tmp_path: Path) -> None:
    target = tmp_path / "elsewhere.db"
    target.write_bytes(b"db")
    (tmp_path / "lucille-connections.db").symlink_to(target)
    assert (
        workdir.default_db(tmp_path) == tmp_path / ".lucille" / "lucille-connections.db"
    )
    assert (tmp_path / "lucille-connections.db").is_symlink()


def test_a_read_only_tool_moves_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LUCILLE_READ_ONLY", "1")
    (tmp_path / "lucille-connections.db").write_bytes(b"db")
    assert workdir.default_db(tmp_path) == tmp_path / "lucille-connections.db"
    assert not (tmp_path / ".lucille").exists()


def test_ensure_dir_never_writes_through_a_dangling_gitignore_link(
    tmp_path: Path,
) -> None:
    (tmp_path / ".lucille").mkdir()
    target = tmp_path / "outside-ignore"
    (tmp_path / ".lucille" / ".gitignore").symlink_to(target)
    workdir.ensure_dir(tmp_path)
    assert not target.exists()


def test_nothing_moves_into_a_linked_dot_lucille(tmp_path: Path) -> None:
    root, elsewhere = tmp_path / "repo", tmp_path / "elsewhere"
    root.mkdir()
    elsewhere.mkdir()
    (root / ".lucille").symlink_to(elsewhere, target_is_directory=True)
    (root / "lucille-connections.db").write_bytes(b"db")
    old_map = root / "floorplan"
    old_map.mkdir()
    (old_map / ".gitignore").write_text(f"{workdir.FLOORPLAN_MARK}\n*\n", "utf-8")
    assert workdir.default_db(root) == root / "lucille-connections.db"
    assert workdir.floorplan_dir(root) == old_map
    assert list(elsewhere.iterdir()) == []


def test_a_failed_move_reads_the_old_database(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "lucille-connections.db").write_bytes(b"db")

    def refuse(*_: object) -> None:
        raise OSError("read-only")

    monkeypatch.setattr(workdir.os, "replace", refuse)
    assert workdir.default_db(tmp_path) == tmp_path / "lucille-connections.db"
    assert "could not move" in capsys.readouterr().err


def test_a_failed_move_puts_the_moved_journal_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "lucille-connections.db").write_bytes(b"db")
    (tmp_path / "lucille-connections.db-wal").write_bytes(b"wal")
    real = workdir.os.replace

    def refuse_the_database(source: object, target: object) -> None:
        if str(source).endswith(".db"):
            raise OSError("busy")
        real(source, target)  # type: ignore[arg-type]

    monkeypatch.setattr(workdir.os, "replace", refuse_the_database)
    assert workdir.default_db(tmp_path) == tmp_path / "lucille-connections.db"
    assert (tmp_path / "lucille-connections.db-wal").read_bytes() == b"wal"
    assert not (tmp_path / ".lucille" / "lucille-connections.db-wal").exists()


def test_a_journal_that_cannot_be_put_back_stops_the_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "lucille-connections.db").write_bytes(b"db")
    (tmp_path / "lucille-connections.db-wal").write_bytes(b"wal")
    real = workdir.os.replace

    def only_forward(source: object, target: object) -> None:
        if str(source).endswith(".db") or ".lucille" in str(source):
            raise OSError("busy")  # the database, and every move back
        real(source, target)  # type: ignore[arg-type]

    monkeypatch.setattr(workdir.os, "replace", only_forward)
    with pytest.raises(OSError, match="move them back by hand"):
        workdir.default_db(tmp_path)


def test_a_stranded_journal_keeps_stopping_the_read(tmp_path: Path) -> None:
    (tmp_path / "lucille-connections.db").write_bytes(b"db")
    (tmp_path / ".lucille").mkdir()
    (tmp_path / ".lucille" / "lucille-connections.db-wal").write_bytes(b"wal")
    with pytest.raises(OSError, match="move them back by hand"):
        workdir.default_db(tmp_path, migrate=False)


def test_an_old_floorplan_map_is_moved_in(tmp_path: Path) -> None:
    old = tmp_path / "floorplan"
    old.mkdir()
    (old / ".gitignore").write_text(f"{workdir.FLOORPLAN_MARK}\n*\n", "utf-8")
    (old / "graph.json").write_text("{}", "utf-8")
    assert workdir.floorplan_dir(tmp_path, migrate=False) == old
    new = workdir.floorplan_dir(tmp_path)
    assert new == tmp_path / ".lucille" / "floorplan"
    assert (new / "graph.json").is_file() and not old.exists()


def test_a_floorplan_folder_of_the_checkouts_own_stays(tmp_path: Path) -> None:
    (tmp_path / "floorplan").mkdir()
    (tmp_path / "floorplan" / "plan.md").write_text("ours", "utf-8")
    assert workdir.floorplan_dir(tmp_path) == tmp_path / ".lucille" / "floorplan"
    assert (tmp_path / "floorplan" / "plan.md").is_file()


def test_ensure_dir_keeps_an_existing_gitignore(tmp_path: Path) -> None:
    (tmp_path / ".lucille").mkdir()
    (tmp_path / ".lucille" / ".gitignore").write_text("mine\n", "utf-8")
    assert workdir.ensure_dir(tmp_path) == tmp_path / ".lucille"
    assert (tmp_path / ".lucille" / ".gitignore").read_text() == "mine\n"


def test_note_old_output(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    old, new = tmp_path / "lucille-docs", tmp_path / ".lucille" / "docs"
    workdir.note_old_output(old, new, "lu docs")
    assert capsys.readouterr().err == ""
    old.mkdir()
    workdir.note_old_output(old, new, "lu docs")
    assert "left as it is" in capsys.readouterr().err
    workdir.note_old_output(old, new, "lu testdata", "; and more")
    assert capsys.readouterr().err.rstrip().endswith("; and more")
