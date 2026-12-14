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


RECORD_AS_CBL = "       01  X-REC.\n           05  X-A  PIC X(4).\n"


def test_folder_stamp_moves_when_a_file_becomes_a_folder(shop: Path) -> None:
    # Same names, other kind: a new folder may hold programs (tree_stamps).
    src = shop / "src"
    (src / "lib").write_text("x")
    before = _stamp(str(src))
    (src / "lib").unlink()
    (src / "lib").mkdir()
    (src / "lib" / "NEW.cbl").write_text(_program("NEW"))
    _bump_mtime(src)
    assert _stamp(str(src)) != before


@pytest.mark.parametrize("name", ["MEMBER", "X.cbl"])
def test_folder_stamp_moves_when_a_member_becomes_a_program(
    shop: Path, name: str
) -> None:
    # A suffix-less member or a .cbl copybook is a program only once it
    # names a PROGRAM-ID: discovery and COPY resolution read its content.
    src = shop / "src"
    (src / name).write_text(RECORD_AS_CBL)
    before = _stamp(str(src))
    before_copy = facts_stamp(str(src))
    _replace(src / name, _program("MEMBER"))
    _bump_mtime(src)
    assert _stamp(str(src)) != before
    assert facts_stamp(str(src)) != before_copy


def test_folder_stamp_holds_when_a_program_stays_a_program(shop: Path) -> None:
    src = shop / "src"
    (src / "MEMBER").write_text(_program("MEMBER"))
    before = _stamp(str(src))
    _replace(src / "MEMBER", _program("MEMBER") + "      * edited\n")
    _bump_mtime(src)
    assert _stamp(str(src)) == before


@pytest.mark.skipif(sys.platform != "linux", reason="any bytes in a name: Linux")
def test_folder_stamp_takes_names_and_links_that_are_not_utf8(shop: Path) -> None:
    src = os.fsencode(str(shop / "src"))
    open(os.path.join(src, b"BAD\xff.cpy"), "w").close()
    os.symlink(b"target\xff", os.path.join(src, b"LINK.cpy"))
    stamp = _stamp(str(shop / "src"))
    assert stamp is not None
    assert facts_stamp(str(shop / "src")) is not None


def test_tree_stamps_move_when_a_rejected_member_becomes_a_program(
    shop: Path,
) -> None:
    src = shop / "src"
    (src / "MEMBER").write_text(RECORD_AS_CBL)
    workspace, _store_ = _store(shop, shop.parent / "facts")
    assert src / "MEMBER" not in workspace.program_files()
    held = workspace.tree_stamps()
    _replace(src / "MEMBER", _program("MEMBER"))
    _bump_mtime(src)
    assert any(_stamp(path) != stamp for path, stamp in held.items())
    assert (src / "MEMBER").resolve() in workspace.program_files()


def test_parse_goes_stale_when_a_skipped_cbl_namesake_becomes_a_copybook(
    tmp_path: Path,
) -> None:
    # COPY XREC skips first/XREC.cbl while it is a program and takes
    # second/XREC.cpy; once first/XREC.cbl is a record it may win.
    shop = tmp_path / "shop"
    for folder in ("src", "first", "second"):
        (shop / folder).mkdir(parents=True)
    (shop / "src" / "MAIN.cbl").write_text(_program("MAIN").replace("PAYREC", "XREC"))
    (shop / "first" / "XREC.cbl").write_text(_program("XREC"))
    (shop / "second" / "XREC.cpy").write_text(PAYREC)
    workspace = Workspace(
        shop,
        ProjectConfig(copybook_path=(str(shop / "first"), str(shop / "second"))),
    )
    parsed = workspace.cached_or_parse(shop / "src" / "MAIN.cbl")
    assert all(_stamp(name) == held for name, held in parsed.stamps.items())
    _replace(shop / "first" / "XREC.cbl", PAYREC)
    _bump_mtime(shop / "first")
    assert any(_stamp(name) != held for name, held in parsed.stamps.items())


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs FIFOs")
def test_folder_stamp_moves_when_a_fifo_becomes_a_copybook(shop: Path) -> None:
    # A FIFO is skipped by COPY resolution; a regular copybook in its place
    # may now win over a namesake in a later folder.
    src = shop / "src"
    os.mkfifo(src / "XREC.cpy")
    before = _stamp(str(src))
    before_copy = facts_stamp(str(src))
    (src / "XREC.cpy").unlink()
    (src / "XREC.cpy").write_text(PAYREC)
    _bump_mtime(src)
    assert _stamp(str(src)) != before
    assert facts_stamp(str(src)) != before_copy


def test_folder_stamp_moves_when_a_custom_suffix_member_becomes_a_program(
    shop: Path,
) -> None:
    # extensions = ["pco"]: the workspace sniffs X.pco in a copybook folder.
    src = shop / "src"
    (src / "X.pco").write_text(RECORD_AS_CBL)
    before = _stamp(str(src))
    _replace(src / "X.pco", _program("X"))
    _bump_mtime(src)
    assert _stamp(str(src)) != before


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs FIFOs")
def test_folder_stamp_never_opens_a_fifo(shop: Path) -> None:
    # A FIFO with no writer would block an open without O_NONBLOCK.
    src = shop / "src"
    os.mkfifo(src / "PIPE.cbl")
    assert _stamp(str(src)) is not None


def test_folder_stamp_moves_when_a_division_header_member_becomes_a_record(
    shop: Path,
) -> None:
    # The resolver's other program test: an IDENTIFICATION DIVISION header
    # with no PROGRAM-ID in the first 4 KiB.
    src = shop / "src"
    (src / "XREC.cbl").write_text("       IDENTIFICATION DIVISION.\n")
    before = _stamp(str(src))
    _replace(src / "XREC.cbl", RECORD_AS_CBL)
    _bump_mtime(src)
    assert _stamp(str(src)) != before


@pytest.mark.skipif(sys.platform == "win32", reason="symlinks need privileges")
def test_folder_stamp_moves_when_a_link_target_is_replaced(shop: Path) -> None:
    # The link text stays; the target, replaced under its name, may turn a
    # skipped program into a COPY member. Its metadata is read, never it.
    src = shop / "src"
    (src / "payload.cpy").write_text(_program("XREC"))
    (src / "XREC.cbl").symlink_to("payload.cpy")
    before = _stamp(str(src))
    _replace(src / "payload.cpy", PAYREC)
    _bump_mtime(src)
    assert _stamp(str(src)) != before


def test_tree_stamps_move_when_a_cpy_program_extension_member_becomes_a_program(
    tmp_path: Path,
) -> None:
    # extensions = ["cpy"]: a .cpy member in a copybook folder is a program
    # once it names a PROGRAM-ID, so the programs index must see the swap.
    shop = tmp_path / "shop"
    src = shop / "src"
    src.mkdir(parents=True)
    (src / "X.cpy").write_text(RECORD_AS_CBL)
    workspace = Workspace(
        shop, ProjectConfig(copybook_path=(str(src),), extensions=("cpy",))
    )
    assert (src / "X.cpy").resolve() not in workspace.program_files()
    held = workspace.tree_stamps()
    _replace(src / "X.cpy", _program("X"))
    _bump_mtime(src)
    assert any(_stamp(path) != stamp for path, stamp in held.items())
    assert (src / "X.cpy").resolve() in workspace.program_files()
