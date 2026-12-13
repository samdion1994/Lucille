"""A file replaced under its own name (an editor's or ``sed -i``'s atomic
save) moves its folder's mtime. Programs whose parse stamped that folder as
a copybook folder must not all be read again: a folder is stamped by the
names in it, so only the replaced file's own facts go stale. A member
added, removed, renamed or re-pointed still makes every one stale."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from lucille.cobol.api import ProjectConfig, facts_stamp
from lucille.workspace.agent import FactsStore, Workspace
from lucille.workspace.agent.workspace import _stamp


def _program(name: str) -> str:
    return (
        "       IDENTIFICATION DIVISION.\n"
        f"       PROGRAM-ID. {name}.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        "       COPY PAYREC.\n"
        "       PROCEDURE DIVISION.\n"
        "       MAIN-PARA.\n"
        "           MOVE 1 TO PAY-AMT\n"
        "           GOBACK.\n"
    )


PAYREC = "       01  PAY-REC.\n           05  PAY-AMT  PIC 9(5).\n"


def _replace(path: Path, text: str) -> None:
    """Write *text* to *path* as an atomic save does: a new file renamed
    over the old one (a new inode; the folder's mtime moves)."""
    temporary = path.with_name("sedTMP01")
    temporary.write_text(text)
    os.replace(temporary, path)


def _bump_mtime(folder: Path) -> None:
    """Move *folder*'s mtime on even where the file system ticks coarsely."""
    info = folder.stat()
    os.utime(folder, ns=(info.st_atime_ns, info.st_mtime_ns + 5_000_000_000))


@pytest.fixture
def shop(tmp_path: Path) -> Path:
    # Programs beside their copybook: the folder is a copybook folder, so
    # every program's parse stamps it.
    src = tmp_path / "shop" / "src"
    src.mkdir(parents=True)
    for name in ("PAYA", "PAYB", "PAYC"):
        (src / f"{name}.cbl").write_text(_program(name))
    (src / "PAYREC.cpy").write_text(PAYREC)
    return tmp_path / "shop"


def _store(shop: Path, cache: Path) -> tuple[Workspace, FactsStore]:
    workspace = Workspace(shop, ProjectConfig(copybook_path=(str(shop / "src"),)))
    store = FactsStore(workspace, workers=1, cache_dir=cache)
    workspace.facts_store = store
    return workspace, store


def _parses(workspace: Workspace, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    seen: list[str] = []
    real = workspace._parse

    def recording(path: Path) -> object:
        seen.append(Path(path).name)
        return real(path)

    monkeypatch.setattr(workspace, "_parse", recording)
    return seen


def test_folder_stamp_holds_when_a_file_is_replaced(shop: Path) -> None:
    src = shop / "src"
    before = _stamp(str(src))
    _replace(src / "PAYA.cbl", _program("PAYA") + "      * edited\n")
    _bump_mtime(src)
    assert _stamp(str(src)) == before


@pytest.mark.parametrize("change", ["add", "remove", "rename", "hidden program"])
def test_folder_stamp_moves_when_its_names_change(shop: Path, change: str) -> None:
    src = shop / "src"
    before = _stamp(str(src))
    if change == "add":
        (src / "NEWREC.cpy").write_text(PAYREC)
    elif change == "remove":
        (src / "PAYC.cbl").unlink()
    elif change == "rename":
        (src / "PAYC.cbl").rename(src / "PAYD.cbl")
    else:
        # a hidden .cbl is a program to the workspace
        (src / ".PAYH.cbl").write_text(_program("PAYH"))
    _bump_mtime(src)
    assert _stamp(str(src)) != before


def test_folder_stamp_ignores_the_scan_database_and_cache_temporaries(
    shop: Path,
) -> None:
    src = shop / "src"
    before = _stamp(str(src))
    (src / "lucille-connections.db").write_text("x")
    (src / "lucille-connections.db-wal").write_text("x")
    (src / ".lucille-1234.tmp").write_text("x")
    _bump_mtime(src)
    assert _stamp(str(src)) == before


@pytest.mark.skipif(sys.platform == "win32", reason="symlinks need privileges")
def test_folder_stamp_moves_when_a_link_is_re_pointed(shop: Path) -> None:
    src = shop / "src"
    (shop / "one.cpy").write_text(PAYREC)
    (shop / "two.cpy").write_text(PAYREC + "           05  PAY-ID   PIC X.\n")
    (src / "LINKREC.cpy").symlink_to(shop / "one.cpy")
    before = _stamp(str(src))
    (src / "LINKREC.cpy").unlink()
    (src / "LINKREC.cpy").symlink_to(shop / "two.cpy")
    _bump_mtime(src)
    assert _stamp(str(src)) != before


def test_copy_member_stamp_still_leaves_hidden_entries_out(shop: Path) -> None:
    # The COBOL facts cache stamps a copybook folder by its COPY members:
    # a hidden entry is none (an editor's swap file must not count).
    src = shop / "src"
    before = facts_stamp(str(src))
    (src / ".PAYA.cbl.swp").write_text("x")
    _bump_mtime(src)
    assert facts_stamp(str(src)) == before
    assert facts_stamp(str(src), hidden=True) != facts_stamp(str(src))


def test_replaced_program_alone_is_read_again(
    shop: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace, store = _store(shop, tmp_path / "facts")
    assert len(store.facts()) == 3
    parses = _parses(workspace, monkeypatch)
    _replace(shop / "src" / "PAYA.cbl", _program("PAYA") + "      * edited\n")
    _bump_mtime(shop / "src")
    assert len(store.facts()) == 3
    assert parses == ["PAYA.cbl"]


def test_new_copybook_in_the_folder_still_reads_every_program_again(
    shop: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace, store = _store(shop, tmp_path / "facts")
    store.facts()
    parses = _parses(workspace, monkeypatch)
    # A member that could now shadow or satisfy a COPY: every program's
    # parse read the folder, so each is read again.
    (shop / "src" / "OTHER.cpy").write_text(PAYREC)
    _bump_mtime(shop / "src")
    store.facts()
    assert sorted(parses) == ["PAYA.cbl", "PAYB.cbl", "PAYC.cbl"]


def test_a_new_store_reads_only_the_replaced_program(
    shop: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # What ``lu scan --incremental`` does: a new process, the stored facts.
    _workspace, store = _store(shop, tmp_path / "facts")
    store.facts()
    _replace(shop / "src" / "PAYB.cbl", _program("PAYB") + "      * edited\n")
    _bump_mtime(shop / "src")
    workspace, store = _store(shop, tmp_path / "facts")
    parses = _parses(workspace, monkeypatch)
    store.facts()
    assert parses == ["PAYB.cbl"]
