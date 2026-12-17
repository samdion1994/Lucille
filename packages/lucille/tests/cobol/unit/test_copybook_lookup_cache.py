"""Copybook lookups kept while the folders stay put (``lu scan``).

Every program's expansion builds its own resolver, so a member no folder
holds was probed in every folder with every extension, and every folder
listed again for a suggestion, once per program: with hundreds of copybook
folders that was most of a scan's extraction. Inside
``cached_copybook_lookups`` each probe, listing and folder index is worked
out once; outside it every lookup reads the disk, as before.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from lucille.cobol.api import cached_copybook_lookups
from lucille.cobol.preprocess import CopybookNotFoundError, _fs_memo
from lucille.cobol.preprocess.models import CopybookSearchPath
from lucille.cobol.preprocess.path_resolver import PathResolver


def _folders(tmp_path: Path, count: int) -> list[str]:
    dirs = []
    for i in range(count):
        folder = tmp_path / f"lib{i}"
        folder.mkdir()
        (folder / f"REC{i}.cpy").write_text(f"       01  REC{i} PIC X.\n")
        dirs.append(str(folder))
    return dirs


def _miss(dirs: list[str], program: str) -> CopybookNotFoundError:
    resolver = PathResolver(CopybookSearchPath(directories=dirs))
    with pytest.raises(CopybookNotFoundError) as caught:
        resolver.resolve("RECX", exclude=[program])
    return caught.value


class _Counting:
    """Counts the disk probes a lookup makes."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.calls = 0
        for name in ("isfile", "isdir"):
            real = getattr(os.path, name)
            monkeypatch.setattr(os.path, name, self._wrap(real))
        monkeypatch.setattr(os, "scandir", self._wrap(os.scandir))

    def _wrap(self, real):  # type: ignore[no-untyped-def]
        def counting(*args, **kwargs):  # type: ignore[no-untyped-def]
            self.calls += 1
            return real(*args, **kwargs)

        return counting


def test_a_miss_reads_the_disk_once_per_block(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dirs = _folders(tmp_path, 20)
    program = str(tmp_path / "PROG.cbl")
    expected = _miss(dirs, program)
    probes = _Counting(monkeypatch)
    with cached_copybook_lookups():
        first = _miss(dirs, program)
        after_first = probes.calls
        for _ in range(5):  # five more programs missing the same member
            again = _miss(dirs, program)
    assert after_first > 0
    assert probes.calls == after_first, "later programs read the disk again"
    # the same answer, suggestions included, as without the cache
    assert str(first) == str(again) == str(expected)


def test_nothing_is_kept_outside_a_block(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dirs = _folders(tmp_path, 3)
    program = str(tmp_path / "PROG.cbl")
    with cached_copybook_lookups():
        _miss(dirs, program)
    assert _fs_memo._active.get() is None
    # a member added after the block is found by the next lookup
    (Path(dirs[2]) / "RECX.cpy").write_text("       01  RECX PIC X.\n")
    resolver = PathResolver(CopybookSearchPath(directories=dirs))
    assert resolver.resolve("RECX") == os.path.abspath(Path(dirs[2]) / "RECX.cpy")


def test_blocks_nest_and_share(tmp_path: Path) -> None:
    dirs = _folders(tmp_path, 2)
    with cached_copybook_lookups():
        outer = _fs_memo._active.get()
        with cached_copybook_lookups():
            assert _fs_memo._active.get() is outer
            _fs_memo.isfile(str(Path(dirs[0]) / "REC0.cpy"))
        assert _fs_memo._active.get() is outer  # the inner block left it in place
        assert outer is not None and outer.isfile
    assert _fs_memo._active.get() is None


def test_hits_are_the_same_inside_a_block(tmp_path: Path) -> None:
    dirs = _folders(tmp_path, 4)
    program = str(tmp_path / "PROG.cbl")

    def hits() -> list[str]:
        resolver = PathResolver(CopybookSearchPath(directories=dirs))
        return [resolver.resolve(f"REC{i}", exclude=[program]) for i in range(4)]

    plain = hits()
    with cached_copybook_lookups():
        assert hits() == plain
        assert hits() == plain  # a second resolver reuses the folder index


def test_another_thread_reads_the_disk(tmp_path: Path) -> None:
    """A block holds for its own thread: a server answering another request
    meanwhile sees a member added during the block."""
    import threading

    dirs = _folders(tmp_path, 2)
    seen: list[object] = []
    with cached_copybook_lookups():
        _fs_memo.file_names(dirs[1])
        (Path(dirs[1]) / "RECX.cpy").write_text("       01  RECX PIC X.\n")
        thread = threading.Thread(
            target=lambda: seen.extend(
                [_fs_memo._active.get(), _fs_memo.file_names(dirs[1])]
            )
        )
        thread.start()
        thread.join()
    assert seen[0] is None
    assert "RECX.cpy" in (seen[1] or ())


def test_the_scan_progress_callback_runs_outside_the_block(tmp_path: Path) -> None:
    from lucille.scan import api

    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "P.cbl").write_text(
        "       IDENTIFICATION DIVISION.\n       PROGRAM-ID. P.\n"
        "       PROCEDURE DIVISION.\n           GOBACK.\n"
    )
    during: list[object] = []

    def progress(phase: str, done: int, total: int) -> None:
        if phase == "extract":  # lucille.scan.progress.EXTRACT
            during.append(_fs_memo._active.get())

    api.scan_repository(repo, tmp_path / "scan.db", jobs=1, progress=progress)
    assert during and all(facts is None for facts in during)


def test_a_parser_worker_lists_the_copybook_folders_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A worker keeps its copybook lookups for its life: a program missing
    a member no longer lists every copybook again (the did-you-mean list),
    which made each program cost more the more copybooks the checkout has."""
    import contextvars

    from lucille.cobol.api import keep_copybook_lookups
    from lucille.cobol.preprocess import path_resolver
    from lucille.cobol.preprocess.models import CopybookSearchPath

    (tmp_path / "A.cpy").write_text("       01 A PIC X.\n", encoding="utf-8")
    listed: list[int] = []
    real = path_resolver._available_copybooks

    def counting(config: CopybookSearchPath) -> tuple[str, ...]:
        listed.append(1)
        return real(config)

    monkeypatch.setattr(path_resolver, "_available_copybooks", counting)
    config = CopybookSearchPath(directories=[str(tmp_path)])

    def misses() -> None:
        for _ in range(5):
            path_resolver.suggest_similar_copybooks("MISSING", config)

    misses()  # outside a worker: listed each time
    assert len(listed) == 5
    listed.clear()

    def in_worker() -> None:
        keep_copybook_lookups()
        keep_copybook_lookups()  # again: nothing more
        misses()

    # a context of its own: the test thread's lookups stay uncached
    contextvars.copy_context().run(in_worker)
    assert len(listed) == 1
