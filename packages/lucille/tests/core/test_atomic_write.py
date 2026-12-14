"""``lucille.core.atomic_write``: a file is replaced whole or left as it was."""

from __future__ import annotations

import os
import stat
import sys
from pathlib import Path

import pytest

from lucille.core import atomic_write


def test_replaces_the_content_and_leaves_no_temporary(tmp_path: Path) -> None:
    target = tmp_path / "CLAUDE.md"
    target.write_text("old\n", encoding="utf-8")
    atomic_write.write_text(target, "new\n", newline="")
    assert target.read_bytes() == b"new\n"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["CLAUDE.md"]


def test_newline_matches_path_write_text(tmp_path: Path) -> None:
    ours, theirs = tmp_path / "a.txt", tmp_path / "b.txt"
    atomic_write.write_text(ours, "x\ny\n")
    theirs.write_text("x\ny\n", encoding="utf-8")
    assert ours.read_bytes() == theirs.read_bytes()
    atomic_write.write_text(ours, "x\r\ny\n", newline="")
    assert ours.read_bytes() == b"x\r\ny\n"
    atomic_write.write_text(ours, "x\n", newline="\n")
    assert ours.read_bytes() == b"x\n"


def test_a_failed_rename_keeps_the_old_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "lucille.toml"
    target.write_text("[mock]\n", encoding="utf-8")

    def refuse(_src: object, _dst: object) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(os, "replace", refuse)
    with pytest.raises(KeyboardInterrupt):
        atomic_write.write_text(target, "something else")
    assert target.read_text(encoding="utf-8") == "[mock]\n"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["lucille.toml"]


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX permission bits")
def test_keeps_the_mode_and_a_new_file_follows_the_umask(tmp_path: Path) -> None:
    target = tmp_path / "run.sh"
    target.write_text("old", encoding="utf-8")
    target.chmod(0o750)
    atomic_write.write_bytes(target, b"new")
    assert stat.S_IMODE(target.stat().st_mode) == 0o750
    fresh = tmp_path / "fresh.txt"
    plain = tmp_path / "plain.txt"
    atomic_write.write_bytes(fresh, b"x")
    plain.write_bytes(b"x")
    assert stat.S_IMODE(fresh.stat().st_mode) == stat.S_IMODE(plain.stat().st_mode)


def test_a_symbolic_link_is_followed(tmp_path: Path) -> None:
    real = tmp_path / "real.md"
    real.write_text("old", encoding="utf-8")
    link = tmp_path / "link.md"
    try:
        link.symlink_to(real)
    except OSError:
        pytest.skip("no symbolic links here")
    atomic_write.write_text(link, "new", newline="")
    assert link.is_symlink()
    assert real.read_text(encoding="utf-8") == "new"


def test_a_name_at_the_file_system_limit_can_be_replaced(tmp_path: Path) -> None:
    """The temporary's name does not grow with the target's."""
    limit = os.pathconf(tmp_path, "PC_NAME_MAX") if hasattr(os, "pathconf") else 255
    target = tmp_path / ("x" * min(limit, 255))
    try:
        target.write_text("old", encoding="utf-8")
    except OSError:
        pytest.skip("no name that long here")
    atomic_write.write_text(target, "new", newline="")
    assert target.read_text(encoding="utf-8") == "new"


@pytest.mark.skipif(not hasattr(os, "setxattr"), reason="no extended attributes")
def test_extended_attributes_are_kept(tmp_path: Path) -> None:
    """What ``shutil.copystat`` carries (a POSIX ACL is an extended attribute)."""
    target = tmp_path / "CLAUDE.md"
    target.write_text("old", encoding="utf-8")
    try:
        os.setxattr(target, "user.lucille", b"kept")
    except OSError:
        pytest.skip("this file system takes no user extended attributes")
    atomic_write.write_text(target, "new", newline="")
    assert os.getxattr(target, "user.lucille") == b"kept"


@pytest.mark.skipif(sys.platform == "win32", reason="no folder fsync on Windows")
def test_a_folder_sync_failure_is_reported_but_one_not_supported_is_not(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import errno

    target = tmp_path / "a.txt"
    real_fsync = os.fsync

    def failing(code: int) -> object:
        def fsync(fd: int) -> None:
            if stat.S_ISDIR(os.fstat(fd).st_mode):
                raise OSError(code, os.strerror(code))
            real_fsync(fd)

        return fsync

    monkeypatch.setattr(os, "fsync", failing(errno.EINVAL))
    atomic_write.write_text(target, "one", newline="")
    monkeypatch.setattr(os, "fsync", failing(errno.EIO))
    with pytest.raises(OSError, match=os.strerror(errno.EIO)):
        atomic_write.write_text(target, "two", newline="")
    assert target.read_text(encoding="utf-8") == "two"  # in place, not durable


@pytest.mark.skipif(
    sys.platform == "win32" or os.geteuid() == 0,
    reason="needs POSIX modes and a writer the modes apply to",
)
def test_a_file_the_writer_may_not_write_is_refused(tmp_path: Path) -> None:
    target = tmp_path / "lucille.toml"
    target.write_text("old", encoding="utf-8")
    target.chmod(0o444)
    with pytest.raises(PermissionError):
        atomic_write.write_text(target, "new")
    assert target.read_text(encoding="utf-8") == "old"
    assert [p.name for p in tmp_path.iterdir()] == ["lucille.toml"]
