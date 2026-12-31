"""``CopybookFiles`` resolves each path once per lookup, never across them.

A fingerprint checks a program's members several times over (candidates,
hash, nested members); each check used to resolve the path again, a system
call per component, which made an unchanged incremental scan of a large
checkout spend most of its time in ``realpath``. Inside one lookup a path
is resolved once; between lookups nothing is kept, so a file that comes to
resolve outside its directory after the index was built is still refused
(the symlink TOCTOU test in ``test_scan_audit_fixes.py``, which needs
symlink rights; these simulate the swap by patching ``os.path.realpath``,
which is what ``Path.resolve`` calls).
"""

from __future__ import annotations

import os
from collections import Counter
from pathlib import Path
from unittest.mock import patch

from lucille.scan import context


def _library(tmp_path: Path) -> tuple[Path, Path]:
    copy_dir = tmp_path / "copy"
    copy_dir.mkdir()
    (copy_dir / "TOP.cpy").write_text("       COPY MID.\n       01  T PIC X.\n")
    (copy_dir / "MID.cpy").write_text("       COPY LEAF.\n       01  M PIC X.\n")
    (copy_dir / "LEAF.cpy").write_text("       01  L PIC X.\n")
    outside = tmp_path / "outside" / "SECRET.cpy"
    outside.parent.mkdir()
    outside.write_text("       01  S PIC X.\n")
    return copy_dir, outside


def test_a_fingerprint_resolves_each_path_once(tmp_path: Path) -> None:
    copy_dir, _ = _library(tmp_path)
    files = context.CopybookFiles([str(copy_dir)], {})
    calls: Counter[str] = Counter()
    real = os.path.realpath

    def counting(path: object, *, strict: bool = False) -> str:
        calls[str(path)] += 1
        return real(path, strict=strict)

    with patch.object(os.path, "realpath", counting):
        first = files.fingerprint(["TOP", "MID", "LEAF"])
    # once for the lookup; each read of a file (its hash, its members)
    # resolves the file and its directory once more, past the memo
    # (test_a_swap_before_the_read_is_refused)
    copybooks = {k: v for k, v in calls.items() if k.endswith(".cpy")}
    reads = 2 * len(copybooks)
    assert copybooks and max(copybooks.values()) <= 3, calls
    assert max(v for k, v in calls.items() if k not in copybooks) <= 1 + reads
    # the answer is the one an unmemoized lookup gives
    assert first == context.CopybookFiles([str(copy_dir)], {}).fingerprint(
        ["TOP", "MID", "LEAF"]
    )


def test_nothing_is_kept_between_lookups(tmp_path: Path) -> None:
    copy_dir, outside = _library(tmp_path)
    files = context.CopybookFiles([str(copy_dir)], {})
    top = context.file_key(copy_dir / "TOP.cpy")
    assert files._candidates("TOP") == {top}
    assert files.sha(top) != ""
    clean = files.fingerprint(["TOP"])
    real = os.path.realpath

    def swapped(path: object, *, strict: bool = False) -> str:
        # TOP.cpy now resolves outside its directory (a symlink swap)
        if Path(str(path)).name.upper() == "TOP.CPY":
            return real(outside, strict=strict)
        return real(path, strict=strict)

    with patch.object(os.path, "realpath", swapped):
        assert files._candidates("TOP") == set()
        assert files.sha(top) == ""
        assert files.nested(top) == []
        assert files.fingerprint(["TOP"]) != clean


def test_a_swap_before_the_read_is_refused(tmp_path: Path) -> None:
    """Within one lookup a file is checked, then read: one swapped for an
    escaping link in between is refused at the read, as without the memo."""
    copy_dir, outside = _library(tmp_path)
    files = context.CopybookFiles([str(copy_dir)], {})
    seen: Counter[str] = Counter()
    real = os.path.realpath

    def swapped_after_the_check(path: object, *, strict: bool = False) -> str:
        name = Path(str(path)).name
        if name.upper() == "TOP.CPY":
            seen[name] += 1
            if seen[name] > 1:  # the check passed; now it escapes
                return real(outside, strict=strict)
        return real(path, strict=strict)

    with patch.object(os.path, "realpath", swapped_after_the_check):
        files.fingerprint(["TOP"])
    assert files.sha(context.file_key(copy_dir / "TOP.cpy")) == ""


def test_a_progress_callback_keeps_its_own_context(tmp_path: Path) -> None:
    """A callback may set a context variable on the first extraction tick
    and reset it on the last: the in-process scan calls it in the caller's
    context (copybook lookups are only paused around it)."""
    import contextvars

    from lucille.scan import api
    from lucille.scan.progress import EXTRACT

    repo = tmp_path / "repo"
    repo.mkdir()
    for name in ("P1", "P2"):
        (repo / f"{name}.cbl").write_text(
            f"       IDENTIFICATION DIVISION.\n       PROGRAM-ID. {name}.\n"
            "       PROCEDURE DIVISION.\n           GOBACK.\n"
        )
    phase: contextvars.ContextVar[str] = contextvars.ContextVar("phase")
    tokens: list[contextvars.Token[str]] = []

    def progress(stage: str, done: int, total: int) -> None:
        if stage != EXTRACT:
            return
        if done == 0:
            tokens.append(phase.set("extracting"))
        elif done == total and tokens:
            phase.reset(tokens.pop())

    api.scan_repository(repo, tmp_path / "scan.db", jobs=1, progress=progress)
    assert not tokens


def test_a_directory_swapped_before_the_read_is_refused(tmp_path: Path) -> None:
    """The directory is resolved again at the read too: one retargeted since
    the memoized check no longer holds the file."""
    copy_dir, outside = _library(tmp_path)
    files = context.CopybookFiles([str(copy_dir)], {})
    seen: Counter[str] = Counter()
    real = os.path.realpath

    def retargeted_after_the_check(path: object, *, strict: bool = False) -> str:
        if Path(str(path)) == copy_dir:
            seen["dir"] += 1
            if seen["dir"] > 1:  # the check passed; now it is elsewhere
                return real(outside.parent, strict=strict)
        return real(path, strict=strict)

    with patch.object(os.path, "realpath", retargeted_after_the_check):
        files.fingerprint(["TOP"])
    assert files.sha(context.file_key(copy_dir / "TOP.cpy")) == ""
