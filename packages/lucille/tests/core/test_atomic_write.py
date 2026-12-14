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
