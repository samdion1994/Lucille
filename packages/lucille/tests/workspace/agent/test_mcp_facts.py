"""Per-file facts behind the root-wide indexes: one parse per file, kept on
disk, recomputed only for what changed, built in parallel and warmed up."""

from __future__ import annotations

import argparse
import os
import pickle
import shutil
import sqlite3
import time
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from lucille.cobol.api import ProjectConfig
from lucille.mcp.api import build_parser
from lucille.workspace.agent import CobolTools, ToolError, Workspace
from lucille.workspace.agent import facts as facts_module
from lucille.workspace.agent import languages as languages_module
from lucille.workspace.agent import workspace as workspace_module
from lucille.workspace.agent.facts import (
    HEAVY_FIELDS,
    FactsStore,
    default_cache_dir,
    store_for,
)
from lucille.workspace.api import cobol_commands

ENTERPRISE = Path(__file__).resolve().parents[2] / "cobol" / "samples" / "enterprise"


@pytest.fixture
def root(tmp_path: Path) -> Path:
    target = tmp_path / "src"
    shutil.copytree(ENTERPRISE, target)
    return target


def make_tools(root: Path, **store: Any) -> CobolTools:
    workspace = Workspace(root, ProjectConfig(copybook_path=(str(root / "copybooks"),)))
    workspace.facts_store = FactsStore(workspace, **store)
    return CobolTools(workspace)


def timeless(value: Any) -> Any:
    """*value* without the build timings, which differ run to run."""
    if isinstance(value, dict):
        return {k: timeless(v) for k, v in value.items() if "seconds" not in k}
    if isinstance(value, list):
        return [timeless(v) for v in value]
    return value


def answers(tools: CobolTools) -> list[Any]:
    return [
        timeless(tools.codebase_overview()["answer"]),
        timeless(tools.callers_of(None, "SUBPROG")["answer"]),
        timeless(tools.find_statements(verb="CALL")["answer"]),
    ]


class TestOneParse:
    def test_every_index_shares_one_parse_per_file(self, root: Path) -> None:
        tools = make_tools(root, workers=1)
        workspace = tools.workspace
        files = len(workspace.program_files())
        with patch.object(
            Workspace,
            "cached_or_parse",
            autospec=True,
            side_effect=Workspace.cached_or_parse,
        ) as parse:
            answers(tools)
        assert parse.call_count == files

    def test_store_is_made_on_first_use(self, root: Path) -> None:
        workspace = Workspace(root, ProjectConfig())
        assert workspace.facts_store is None
        store = store_for(workspace)
        assert store_for(workspace) is store
        assert store.cache_dir is None


class TestIncremental:
    def test_only_a_changed_file_is_parsed_again(self, root: Path) -> None:
        tools = make_tools(root, workers=1)
        tools.codebase_overview()
        store = tools.workspace.facts_store
        assert store.last_compute[1] == len(tools.workspace.program_files())
        target = sorted(root.glob("*.cbl"))[0]
        target.write_text(target.read_text() + "\n")
        tools.codebase_overview()
        assert store.last_compute[1] == 1

    def test_removed_file_is_dropped(self, root: Path) -> None:
        tools = make_tools(root, workers=1)
        before = tools.codebase_overview()["answer"]
        victim = sorted(root.glob("*.cbl"))[0]
        victim.unlink()
        after = tools.codebase_overview()["answer"]
        assert len(tools.workspace.facts_store._facts) == len(
            tools.workspace.program_files()
        )
        assert after != before


class TestDiskCache:
    def test_restart_answers_without_a_parse(self, root: Path, tmp_path: Path) -> None:
        cache = tmp_path / "cache"
        first = answers(make_tools(root, workers=1, cache_dir=cache))
        assert list(cache.glob("facts-*.sqlite"))
        again = make_tools(root, workers=1, cache_dir=cache)
        with patch.object(Workspace, "cached_or_parse", side_effect=AssertionError):
            assert answers(again) == first
        assert again.workspace.facts_store.last_compute == (0.0, 0)

    def test_config_change_starts_afresh(self, root: Path, tmp_path: Path) -> None:
        cache = tmp_path / "cache"
        answers(make_tools(root, workers=1, cache_dir=cache))
        workspace = Workspace(root, ProjectConfig())  # no copybook path now
        workspace.facts_store = FactsStore(workspace, workers=1, cache_dir=cache)
        CobolTools(workspace).codebase_overview()
        assert workspace.facts_store.last_compute[1] == len(workspace.program_files())

    def test_a_bad_cache_file_is_no_cache(self, root: Path, tmp_path: Path) -> None:
        cache = tmp_path / "cache"
        tools = make_tools(root, workers=1, cache_dir=cache)
        (path,) = [tools.workspace.facts_store._cache_file()]
        assert path is not None
        path.parent.mkdir(parents=True)
        path.write_bytes(b"not a database")
        expected = answers(make_tools(root, workers=1))
        assert answers(tools) == expected

    def test_default_cache_dir_is_never_under_the_root(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        # #66: the per-user state layout's cache/facts.
        import sys

        monkeypatch.delenv("LUCILLE_STATE_DIR", raising=False)
        monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdg"))
        monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
        monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path / "home"))
        base = {
            "win32": tmp_path / "local",
            "darwin": tmp_path / "home" / "Library" / "Caches",
        }.get(sys.platform, tmp_path / "xdg")
        assert default_cache_dir() == base / "lucille" / "cache" / "facts"
        monkeypatch.setenv("LUCILLE_STATE_DIR", str(tmp_path / "state"))
        assert default_cache_dir() == tmp_path / "state" / "cache" / "facts"


class TestParallel:
    def test_pool_answers_like_one_process(
        self, root: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        sequential = answers(make_tools(root, workers=1))
        monkeypatch.setattr(facts_module, "PARALLEL_THRESHOLD", 2)
        pooled = make_tools(root, workers=2)
        with patch.object(Workspace, "cached_or_parse", side_effect=AssertionError):
            # Every parse happens in a worker process, none in this one.
            assert answers(pooled) == sequential

    def test_a_dead_worker_costs_only_its_file(
        self, root: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        victim = str(sorted(root.glob("*.cbl"))[0])
        fake = _FakeIsolated(
            root, lambda path, workers: path == victim, "RuntimeError: bad file"
        )
        monkeypatch.setattr(facts_module, "PARALLEL_THRESHOLD", 2)
        monkeypatch.setattr(facts_module, "iter_isolated", fake)
        tools = make_tools(root, workers=2)
        overview = tools.codebase_overview()["answer"]
        assert overview["index"]["program_files"] == len(
            tools.workspace.program_files()
        )
        held = tools.workspace.facts_store._facts[victim]
        assert held.failed == "RuntimeError: bad file"
        assert (
            sum(1 for f in tools.workspace.facts_store._facts.values() if f.failed) == 1
        )
        # An exception from the file's own analysis is the file's: cached.
        assert not held.transient

    def test_a_cancelled_request_stops_the_pool_early(
        self, root: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # #59: the call gives up at the next file, the pool drops the files
        # not started yet, and nothing partial is saved.
        import threading

        from lucille.workspace.agent import Cancelled

        fake = _FakeIsolated(root)
        monkeypatch.setattr(facts_module, "PARALLEL_THRESHOLD", 2)
        monkeypatch.setattr(facts_module, "iter_isolated", fake)
        tools = make_tools(root, workers=2)
        workspace = tools.workspace
        workspace.cancel = threading.Event()
        workspace.cancel.set()
        with pytest.raises(Cancelled):
            tools.codebase_overview()
        # The consumer closed the pool before it ran every file.
        assert fake.closed_early == [True]
        store = workspace.facts_store
        assert len(store._facts) < len(workspace.program_files())
        workspace.cancel = None
        overview = tools.codebase_overview()["answer"]
        assert overview["index"]["program_files"] == len(workspace.program_files())

    def test_a_cancel_never_leaves_an_unretried_pool_failure_behind(
        self, root: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Review of #59: a transient failure kept before the cancel would
        # stand as the file's facts, never retried, until the file changed.
        import threading

        from lucille.workspace.agent import Cancelled

        files = sorted(str(p) for p in root.glob("*.cbl"))
        victim = files[0]
        tools = make_tools(root, workers=2)
        workspace = tools.workspace

        def dies(path: str, workers: int) -> bool:
            if path != victim:
                return False
            # The client gives up right after the broken file.
            workspace.cancel = threading.Event()
            workspace.cancel.set()
            return True

        monkeypatch.setattr(facts_module, "PARALLEL_THRESHOLD", 2)
        monkeypatch.setattr(facts_module, "iter_isolated", _FakeIsolated(root, dies))
        with pytest.raises(Cancelled):
            tools.codebase_overview()
        assert victim not in workspace.facts_store._facts

    def test_waiting_on_a_warm_up_honours_a_cancel(self, root: Path) -> None:
        import threading

        from lucille.workspace.agent import Cancelled

        tools = make_tools(root, workers=1)
        store = tools.workspace.facts_store
        store._busy.clear()  # a pooled warm-up is running
        tools.workspace.cancel = threading.Event()
        tools.workspace.cancel.set()
        try:
            with pytest.raises(Cancelled):
                store.facts()
        finally:
            store._busy.set()

    def test_a_tool_never_turns_a_cancel_into_a_caveat(self, root: Path) -> None:
        # Cancelled is a BaseException: `_attempt`'s `except Exception`
        # (an analyzer failure becomes a caveat) lets it through.
        import threading

        from lucille.workspace.agent import Cancelled

        tools = make_tools(root, workers=1)
        tools.workspace.cancel = threading.Event()
        tools.workspace.cancel.set()
        with pytest.raises(Cancelled):
            tools.program_brief("BATCHSEQ.cbl", follow_calls=True)

    def test_a_dead_worker_is_retried_once_on_its_own(
        self, root: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # #56, #58: a worker death costs only its file; that file runs once
        # more in a one-worker pool, and when it dies again it stays failed
        # (transient) and is not retried until it changes.
        files = sorted(str(p) for p in root.glob("*.cbl"))
        culprit = files[1]
        fake = _FakeIsolated(root, lambda path, workers: path == culprit)
        monkeypatch.setattr(facts_module, "PARALLEL_THRESHOLD", 2)
        monkeypatch.setattr(facts_module, "iter_isolated", fake)
        store = make_tools(root, workers=2).workspace.facts_store
        store.facts()
        assert [workers for workers, _ in fake.runs] == [2, 1]
        assert sorted(fake.runs[0][1]) == files
        assert fake.runs[1][1] == [culprit]
        assert [p for p, f in store._facts.items() if f.failed] == [culprit]
        assert store._facts[culprit].transient
        assert store._retried == {culprit}

        # Computed again while unchanged: the culprit is not retried.
        fake.runs.clear()
        for path in files[1:]:
            store._facts.pop(path)
        store.facts()
        assert len(fake.runs) == 1 and sorted(fake.runs[0][1]) == files[1:]

        # Once the culprit's file changes, it gets its retry back.
        fake.runs.clear()
        store._facts[culprit].stamps = {culprit: (0, 0)}
        for path in files[2:]:
            store._facts.pop(path)
        store.facts()
        assert [run for _, run in fake.runs][1:] == [[culprit]]

    def test_a_file_that_passes_its_retry_is_kept(
        self, root: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # A worker death in the shared pool (a loaded machine, a neighbour)
        # is not held against the file once it parses alone.
        culprit = str(sorted(root.glob("*.cbl"))[1])
        fake = _FakeIsolated(
            root, lambda path, workers: path == culprit and workers > 1
        )
        monkeypatch.setattr(facts_module, "PARALLEL_THRESHOLD", 2)
        monkeypatch.setattr(facts_module, "iter_isolated", fake)
        store = make_tools(root, workers=2).workspace.facts_store
        store.facts()
        assert store._facts[culprit].failed is None
        assert not store._facts[culprit].transient

    def test_only_pool_failures_are_transient(self) -> None:
        from lucille.core.isolated import WORKER_EXITED

        assert facts_module._transient(f"{WORKER_EXITED} (exit code -9)")
        assert facts_module._transient(
            "result could not be sent back: PicklingError: x"
        )
        assert facts_module._transient("MemoryError: ")
        assert facts_module._transient(
            f"RuntimeError: {facts_module._WORKER_NOT_READY}: ImportError: x"
        )
        assert not facts_module._transient("RuntimeError: bad file")

    def test_a_worker_that_could_not_set_up_fails_each_file_transiently(
        self, root: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(facts_module, "_WORKER", {})

        def broken(root: str, config: Any) -> None:
            raise ImportError("no module")

        monkeypatch.setattr(facts_module, "_set_up_worker", broken)
        facts_module._init_worker(str(root), None)
        with pytest.raises(RuntimeError) as raised:
            facts_module._worker_facts(str(root / "BATCHSEQ.cbl"))
        assert facts_module._transient(f"RuntimeError: {raised.value}")

    def test_workers_that_cannot_start_leave_transient_failures(
        self, root: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Review of #58: workers dying while they start up (iter_isolated's
        # RuntimeError) fail the files left transiently, not the request.
        files = sorted(str(p) for p in root.glob("*.cbl"))
        fake = _FakeIsolated(root)

        def breaks_after_one(*args: Any, **kwargs: Any) -> Any:
            results = fake(*args, **kwargs)
            yield next(results)
            results.close()
            raise RuntimeError("a worker process exited while starting up")

        monkeypatch.setattr(facts_module, "PARALLEL_THRESHOLD", 2)
        monkeypatch.setattr(facts_module, "iter_isolated", breaks_after_one)
        store = make_tools(root, workers=2).workspace.facts_store
        store.facts()
        # The first run gave one file; the retry of the rest gave one more.
        order = fake.runs[0][1]
        assert sorted(order) == files and fake.runs[1][1] == order[1:]
        assert store._facts[order[0]].failed is None
        assert store._facts[order[1]].failed is None
        failed = [f for f in store._facts.values() if f.failed]
        assert {f.path for f in failed} == set(order[2:])
        assert all(f.transient for f in failed)
        # A file that passed its retry earns it back.
        assert store._retried == set(order[2:])

    def test_a_dead_worker_is_never_written_to_the_cache(
        self, root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # #56: the pool's failure, not the file's; a restart computes it again.
        victim = str(sorted(root.glob("*.cbl"))[0])
        cache = tmp_path / "cache"
        tools = make_tools(root, workers=1, cache_dir=cache)
        store = tools.workspace.facts_store
        store.facts()
        held = store._facts[victim]
        store._facts[victim] = facts_module.FileFacts(
            path=victim,
            display=held.display,
            stamps=held.stamps,
            failed="BrokenProcessPool: worker died",
            transient=True,
        )
        store._dirty.add(victim)
        store._save()
        fresh = make_tools(root, workers=1, cache_dir=cache).workspace.facts_store
        with patch.object(
            facts_module, "compute_facts", wraps=facts_module.compute_facts
        ) as computed:
            facts = {f.path: f for f in fresh.facts()}
        assert [call.args[1] for call in computed.call_args_list] == [Path(victim)]
        assert facts[victim].failed is None


class _FakeIsolated:
    """In-process stand-in for :func:`lucille.core.isolated.iter_isolated`.

    ``dies(path, workers)`` says whether that file's worker dies; the file
    then gets ``failure(i, reason)``. Records each run's worker count and
    files, and whether its consumer closed it before the end.
    """

    def __init__(
        self,
        root: Path,
        dies: Any = lambda path, workers: False,
        reason: str | None = None,
    ) -> None:
        from lucille.core.isolated import WORKER_EXITED

        self.root = root
        self.dies = dies
        self.reason = reason or f"{WORKER_EXITED} (exit code -9)"
        self.runs: list[tuple[int, list[str]]] = []
        self.closed_early: list[bool] = []

    def __call__(
        self,
        func: Any,
        tasks: Any,
        *,
        workers: int,
        failure: Any,
        warmup_args: Any = (),
        **kwargs: Any,
    ) -> Any:
        workspace = Workspace(self.root, warmup_args[1])
        paths = [task[0] for task in tasks]
        self.runs.append((workers, paths))
        finished = False
        try:
            for index, path in enumerate(paths):
                if self.dies(path, workers):
                    yield index, failure(index, self.reason)
                else:
                    yield (
                        index,
                        facts_module.compute_facts(
                            workspace, Path(path), _builder(workspace)
                        ),
                    )
            finished = True
        finally:
            if not finished:
                self.closed_early.append(True)


def _builder(workspace: Workspace) -> Any:
    from lucille.cobol.api import CodebaseGraphBuilder

    builder = CodebaseGraphBuilder(copybook_paths=list(workspace.config.copybook_path))
    builder.begin_build()
    return builder


class TestWarmUp:
    def test_warm_up_leaves_nothing_to_parse(self, root: Path) -> None:
        tools = make_tools(root, workers=1)
        thread = tools.workspace.facts_store.warm()
        assert thread is not None
        thread.join(timeout=120)
        with patch.object(Workspace, "cached_or_parse", side_effect=AssertionError):
            tools.codebase_overview()

    def test_pooled_warm_up(self, root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(facts_module, "PARALLEL_THRESHOLD", 2)
        tools = make_tools(root, workers=2)
        thread = tools.workspace.facts_store.warm()
        assert thread is not None
        # A call made meanwhile waits for the warm-up instead of redoing it.
        overview = tools.codebase_overview()["answer"]
        thread.join(timeout=120)
        assert overview["index"]["program_files"] == len(
            tools.workspace.program_files()
        )

    def test_nothing_to_warm(self, root: Path) -> None:
        tools = make_tools(root, workers=1)
        tools.codebase_overview()
        thread = tools.workspace.facts_store.warm()
        assert thread is not None
        thread.join(timeout=60)
        assert tools.workspace.facts_store.last_compute[1] == len(
            tools.workspace.program_files()
        )


def test_edited_wrapper_copybook_is_reparsed(tmp_path: Path) -> None:
    """#763: a member that only COPYs another adds no line to the source map,
    so the parse must stamp it from the members the expander opened."""
    import os

    books = tmp_path / "copybooks"
    books.mkdir()
    (books / "OUTER.cpy").write_text("           COPY INNERA.\n")
    (books / "INNERA.cpy").write_text("       01 FIELD-A PIC X(5).\n")
    (books / "INNERB.cpy").write_text("       01 FIELD-B PIC X(5).\n")
    (tmp_path / "P.cbl").write_text(
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. P.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        "       COPY OUTER.\n"
        "       PROCEDURE DIVISION.\n"
        "           GOBACK.\n"
    )
    workspace = Workspace(tmp_path, ProjectConfig(copybook_path=(str(books),)))

    def names() -> list[str]:
        return [item.name for item in workspace.program("P.cbl").ast.get_data_items()]

    assert names() == ["FIELD-A"]
    outer = books / "OUTER.cpy"
    outer.write_text("           COPY INNERB.\n")
    info = outer.stat()
    os.utime(outer, ns=(info.st_atime_ns, info.st_mtime_ns + 5_000_000_000))
    assert names() == ["FIELD-B"]


# #151: ``--cache-dir`` help names the real default, and the old
# ``~/.cache/lucille/mcp`` location is moved at most once and never deleted, so
# a directory a user later names with ``--cache-dir`` is left alone.


@pytest.fixture
def layout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    """(old location, new facts directory) under *tmp_path*."""
    monkeypatch.setenv("LUCILLE_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdg"))
    return tmp_path / "xdg" / "lucille" / "mcp", tmp_path / "state" / "cache" / "facts"


def _cache_dir_help(parser: argparse.ArgumentParser) -> str:
    action = next(a for a in parser._actions if "--cache-dir" in a.option_strings)
    return str(action.help)


def test_an_old_dir_named_after_the_move_survives_issue_151(
    layout: tuple[Path, Path],
) -> None:
    old, new = layout
    old.mkdir(parents=True)
    (old / "facts-abc.sqlite").write_text("x")
    assert facts_module.default_cache_dir() == new
    assert not old.exists()  # the upgrade move
    old.mkdir(parents=True)  # the user's --cache-dir, after the help text
    (old / "facts-abc.sqlite").write_text("mine")
    for _ in range(2):
        assert facts_module.default_cache_dir() == new
    assert (old / "facts-abc.sqlite").read_text() == "mine"


def test_an_old_dir_appearing_after_the_first_call_is_never_moved_issue_151(
    layout: tuple[Path, Path],
) -> None:
    old, new = layout
    assert facts_module.default_cache_dir() == new  # nothing to move
    old.mkdir(parents=True)
    (old / "facts-abc.sqlite").write_text("mine")
    facts_module.default_cache_dir()
    assert (old / "facts-abc.sqlite").read_text() == "mine"
    assert not (new / "facts-abc.sqlite").exists()


def test_an_old_dir_that_cannot_move_is_left_alone_issue_151(
    layout: tuple[Path, Path],
) -> None:
    old, new = layout
    old.mkdir(parents=True)
    (old / "facts-abc.sqlite").write_text("mine")
    new.mkdir(parents=True)
    assert facts_module.default_cache_dir() == new
    assert (old / "facts-abc.sqlite").read_text() == "mine"


def test_help_names_the_state_layout_default_issue_151() -> None:
    sub = argparse.ArgumentParser().add_subparsers()
    cobol_commands()["questions"](sub)
    helps = [_cache_dir_help(build_parser())]
    helps += [
        _cache_dir_help(p)
        for p in sub.choices.values()
        if any("--cache-dir" in a.option_strings for a in p._actions)
    ]
    assert len(helps) > 1
    for text in helps:
        assert "lucille/mcp" not in text
        assert "lu cache info" in text


# #42: the MCP server's per-file caps. A program over ``max_file_bytes`` is
# never parsed, and a pooled parse that overruns ``timeout_seconds`` has its
# worker stopped; either becomes that file's failure, never the index's.


def make_tools_2(root: Path, max_file_bytes: int | None, **store: Any) -> CobolTools:
    workspace = Workspace(root, ProjectConfig(copybook_path=(str(root / "copybooks"),)))
    workspace.max_file_bytes = max_file_bytes
    workspace.facts_store = FactsStore(workspace, **store)
    return CobolTools(workspace)


def _biggest(root: Path) -> tuple[Path, int]:
    sizes = sorted((p.stat().st_size, p) for p in root.glob("*.cbl"))
    size, path = sizes[-1]
    assert size > sizes[-2][0], "the sample needs one largest program"
    return path, sizes[-2][0]


class TestMaxFileBytesIssue42:
    def test_an_oversize_program_is_skipped_with_its_reason(self, root: Path) -> None:
        big, cap = _biggest(root)
        tools = make_tools_2(root, cap, workers=1)
        overview = tools.codebase_overview()["answer"]
        store = tools.workspace.facts_store
        failed = {Path(p): f.failed for p, f in store._facts.items() if f.failed}
        assert list(failed) == [big]
        assert "over the max_file_bytes limit" in str(failed[big])
        assert not store._facts[str(big)].transient
        # The other programs are still indexed.
        assert overview["index"]["program_files"] == len(
            tools.workspace.program_files()
        )

    def test_a_tool_call_refuses_an_oversize_program(self, root: Path) -> None:
        big, cap = _biggest(root)
        workspace = make_tools_2(root, cap, workers=1).workspace
        with pytest.raises(ToolError, match="max_file_bytes"):
            workspace.program(big.name)

    def test_no_cap_parses_everything(self, root: Path) -> None:
        tools = make_tools_2(root, None, workers=1)
        tools.codebase_overview()
        assert not any(f.failed for f in tools.workspace.facts_store._facts.values())

    def test_a_file_that_shrinks_under_the_cap_is_parsed(self, root: Path) -> None:
        big, cap = _biggest(root)
        tools = make_tools_2(root, cap, workers=1)
        tools.codebase_overview()
        assert tools.workspace.facts_store._facts[str(big)].failed
        shutil.copy(root / "BATCHSEQ.cbl", big)
        tools.codebase_overview()
        assert tools.workspace.facts_store._facts[str(big)].failed is None

    def test_pool_workers_honour_the_cap(
        self, root: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        big, cap = _biggest(root)
        monkeypatch.setattr(facts_module, "PARALLEL_THRESHOLD", 2)
        store = make_tools_2(root, cap, workers=2).workspace.facts_store
        store.facts()
        failed = [Path(p) for p, f in store._facts.items() if f.failed]
        assert failed == [big]
        assert "over the max_file_bytes limit" in str(store._facts[str(big)].failed)


class TestTimeoutIssue42:
    def test_a_pooled_file_that_overruns_is_stopped(
        self, root: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # A real spawn pool: no parse finishes in a millisecond, so every
        # file times out and its worker is replaced, yet the index is built.
        monkeypatch.setattr(facts_module, "PARALLEL_THRESHOLD", 2)
        tools = make_tools_2(root, None, workers=2, timeout_seconds=0.001)
        overview = tools.codebase_overview()["answer"]
        store = tools.workspace.facts_store
        assert overview["index"]["program_files"] == len(
            tools.workspace.program_files()
        )
        reasons = {f.failed for f in store._facts.values()}
        assert reasons and all(r and r.startswith("timed out after") for r in reasons)
        # The file's own fault, not the pool's: not retried, kept on disk.
        assert not any(f.transient for f in store._facts.values())
        assert store._retried == set()

    def test_the_timeout_reaches_the_pool(
        self, root: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        seen: list[Any] = []

        def fake(func: Any, tasks: Any, **kwargs: Any) -> Any:
            seen.append((kwargs.get("timeout_seconds"), kwargs["warmup_args"]))
            yield from ()

        monkeypatch.setattr(facts_module, "PARALLEL_THRESHOLD", 2)
        monkeypatch.setattr(facts_module, "iter_isolated", fake)
        tools = make_tools_2(root, 1234, workers=2, timeout_seconds=7.5)
        list(tools.workspace.facts_store._in_pool(["a.cbl", "b.cbl"]))
        ((timeout, warmup_args),) = seen
        assert timeout == 7.5
        assert warmup_args[2] == 1234

    def test_a_bad_timeout_is_refused(self, root: Path) -> None:
        workspace = Workspace(root, ProjectConfig())
        for bad in (0, -1, float("nan"), float("inf")):
            with pytest.raises(ValueError, match="timeout_seconds"):
                FactsStore(workspace, timeout_seconds=bad)

    def test_defaults_are_no_limit(self, root: Path) -> None:
        workspace = Workspace(root, ProjectConfig())
        assert workspace.max_file_bytes is None
        assert FactsStore(workspace).timeout_seconds is None


class TestCacheKeyIssue42:
    def test_changing_a_limit_starts_afresh(self, root: Path) -> None:
        workspace = Workspace(root, ProjectConfig())
        before = FactsStore(workspace)._config_key()
        assert FactsStore(workspace, timeout_seconds=30)._config_key() != before
        workspace.max_file_bytes = 1000
        assert FactsStore(workspace)._config_key() != before


# #57: the facts cache re-validates cheaply and saves per file.
#
# * each distinct path is stat-ed once per check, however many programs COPY it;
# * an unchanged directory is not resolved again on the next walk;
# * the disk cache is one SQLite row per file: an edit rewrites one row, a
#   file that left the root loses its row, and the old pickle cache goes.


def store(root: Path, cache: Path | None = None) -> FactsStore:
    workspace = Workspace(root, ProjectConfig(copybook_path=(str(root / "copybooks"),)))
    workspace.facts_store = FactsStore(workspace, workers=1, cache_dir=cache)
    return workspace.facts_store


def settle(root: Path) -> None:
    """Date every directory under *root* back, as a tree left alone is."""
    past = time.time() - 60
    for directory, _, _ in os.walk(root):
        os.utime(directory, (past, past))


def rows(cache: Path) -> dict[str, bytes | None]:
    (db_file,) = cache.glob("facts-*.sqlite")
    with sqlite3.connect(db_file) as db:
        return dict(db.execute("SELECT path, core FROM facts"))


class TestStampMemoIssue57:
    def test_each_path_is_stat_ed_once_per_check(self, root: Path) -> None:
        facts_store = store(root)
        facts_store.facts()
        seen: list[str] = []
        real = facts_module._stamp

        def counting(path: str) -> object:
            seen.append(path)
            return real(path)

        with patch.object(facts_module, "_stamp", counting):
            facts_store.facts()
        assert seen
        assert len(seen) == len(set(seen))

    def test_current_takes_a_stamp_function(self, root: Path) -> None:
        facts_store = store(root)
        (facts, *_) = facts_store.facts()
        assert facts.current()
        assert not facts.current(lambda path: None)


class TestWalkCacheIssue57:
    def test_an_unchanged_tree_is_not_resolved_again(self, root: Path) -> None:
        settle(root)
        workspace = Workspace(root)
        first = workspace.program_files()
        real = Path.resolve
        resolved: list[Path] = []

        def spy(self: Path, strict: bool = False) -> Path:
            resolved.append(self)
            return real(self, strict)

        with patch.object(Path, "resolve", spy):
            assert workspace.program_files() == first
        # Directories are still checked against the copybook roots; no
        # program file is resolved again.
        assert not [p for p in resolved if p.suffix.lower() in {".cbl", ".cob"}]

    def test_a_new_file_is_seen(self, root: Path) -> None:
        settle(root)
        workspace = Workspace(root)
        before = workspace.program_files()
        shutil.copy(before[0], root / "ZZNEW.cbl")
        after = workspace.program_files()
        assert (root / "ZZNEW.cbl").resolve() in after
        assert len(after) == len(before) + 1

    def test_a_removed_file_is_dropped(self, root: Path) -> None:
        settle(root)
        workspace = Workspace(root)
        before = workspace.program_files()
        before[0].unlink()
        assert workspace.program_files() == before[1:]

    def test_a_fresh_directory_is_not_kept(self, root: Path) -> None:
        workspace = Workspace(root)
        os.utime(root, None)  # modified just now
        workspace.program_files()
        assert not any(key[0] == str(root) for key in workspace._listing)

    def test_settled_directories_are_kept(self, root: Path) -> None:
        settle(root)
        workspace = Workspace(root)
        workspace.program_files()
        assert any(key[0] == str(root) for key in workspace._listing)
        assert workspace_module._SETTLED_NS > 0


class TestPerFileRowsIssue57:
    def test_an_edit_rewrites_only_its_row(self, root: Path, tmp_path: Path) -> None:
        cache = tmp_path / "cache"
        facts_store = store(root, cache)
        facts_store.facts()
        before = rows(cache)
        target = sorted(root.glob("*.cbl"))[0]
        target.write_text(target.read_text() + "\n")
        facts_store.facts()
        after = rows(cache)
        assert set(after) == set(before)
        changed = [p for p in after if after[p] != before[p]]
        assert changed == [str(target.resolve())]

    def test_a_removed_file_loses_its_row(self, root: Path, tmp_path: Path) -> None:
        cache = tmp_path / "cache"
        facts_store = store(root, cache)
        facts_store.facts()
        victim = sorted(root.glob("*.cbl"))[0]
        victim.unlink()
        facts_store.facts()
        held = rows(cache)
        assert str(victim.resolve()) not in held
        assert len(held) == len(facts_store.workspace.program_files())

    def test_rows_hold_core_facts_only(self, root: Path, tmp_path: Path) -> None:
        cache = tmp_path / "cache"
        facts_store = store(root, cache)
        facts_store.facts(heavy=True)
        for blob in rows(cache).values():
            assert blob is not None
            facts = facts_module._unpack(blob)
            assert not facts.heavy
            assert facts.statements == []

    def test_a_restart_reads_the_rows(self, root: Path, tmp_path: Path) -> None:
        cache = tmp_path / "cache"
        store(root, cache).facts(heavy=True)
        again = store(root, cache)
        with patch.object(Workspace, "cached_or_parse", side_effect=AssertionError):
            again.facts(heavy=True)
        assert again.last_compute == (0.0, 0)

    def test_another_config_replaces_every_row(
        self, root: Path, tmp_path: Path
    ) -> None:
        cache = tmp_path / "cache"
        store(root, cache).facts()
        workspace = Workspace(root, ProjectConfig())
        other = FactsStore(workspace, workers=1, cache_dir=cache)
        workspace.facts_store = other
        other.facts()
        assert len(rows(cache)) == len(workspace.program_files())
        assert other.last_compute[1] == len(workspace.program_files())

    def test_the_old_pickle_cache_is_removed(self, root: Path, tmp_path: Path) -> None:
        cache = tmp_path / "cache"
        facts_store = store(root, cache)
        db_file = facts_store._cache_file()
        assert db_file is not None
        cache.mkdir()
        legacy = db_file.with_suffix(".pickle")
        legacy.write_bytes(b"old")
        shards = db_file.with_suffix(".d")
        shards.mkdir()
        (shards / "x.pickle").write_bytes(b"old")
        facts_store.facts()
        assert not legacy.exists()
        assert not shards.exists()
        assert db_file.is_file()

    def test_an_unwritable_cache_is_counted(self, root: Path, tmp_path: Path) -> None:
        blocker = tmp_path / "file"
        blocker.write_text("")
        facts_store = store(root, blocker / "cache")
        facts_store.facts()
        assert facts_store.save_failures == 1


class TestSharedDatabaseIssue57:
    """Review fixes: another server on the same cache never makes a call
    wait long, loses its rows, or mixes configs."""

    def _locked(self, cache: Path) -> sqlite3.Connection:
        (db_file,) = cache.glob("facts-*.sqlite")
        holder = sqlite3.connect(db_file, isolation_level=None)
        holder.execute("BEGIN EXCLUSIVE")
        return holder

    def test_a_locked_database_is_a_quick_save_failure(
        self, root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(facts_module, "DB_TIMEOUT", 0.05)
        cache = tmp_path / "cache"
        facts_store = store(root, cache)
        facts_store.facts()
        holder = self._locked(cache)
        try:
            target = sorted(root.glob("*.cbl"))[0]
            target.write_text(target.read_text() + "\n")
            started = time.monotonic()
            facts_store.facts()
            assert time.monotonic() - started < 10
            assert facts_store.save_failures == 1
        finally:
            holder.close()
        # The row is written with the next change.
        assert str(target.resolve()) in facts_store._dirty

    def test_a_locked_database_is_not_deleted_on_load(
        self, root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(facts_module, "DB_TIMEOUT", 0.05)
        cache = tmp_path / "cache"
        store(root, cache).facts()
        holder = self._locked(cache)
        try:
            store(root, cache).facts()
        finally:
            holder.close()
        assert rows(cache)

    def test_a_corrupt_database_goes_with_its_journal(
        self, root: Path, tmp_path: Path
    ) -> None:
        cache = tmp_path / "cache"
        facts_store = store(root, cache)
        db_file = facts_store._cache_file()
        assert db_file is not None
        cache.mkdir()
        db_file.write_bytes(b"not a database" * 100)
        journal = Path(f"{db_file}-journal")
        journal.write_bytes(b"stale")
        facts_store.facts()
        assert not journal.exists()
        assert rows(cache)

    def test_the_key_check_and_the_writes_are_one_transaction(
        self, root: Path, tmp_path: Path
    ) -> None:
        cache = tmp_path / "cache"
        facts_store = store(root, cache)
        facts_store.facts()
        statements: list[str] = []
        real_connect = sqlite3.connect

        def tracing(*args: object, **kwargs: object) -> sqlite3.Connection:
            connection = real_connect(*args, **kwargs)  # type: ignore[arg-type]
            connection.set_trace_callback(statements.append)
            return connection

        target = sorted(root.glob("*.cbl"))[0]
        target.write_text(target.read_text() + "\n")
        with patch.object(facts_module.sqlite3, "connect", tracing):
            facts_store.facts()
        begin = statements.index("BEGIN IMMEDIATE")
        key = next(i for i, s in enumerate(statements) if "FROM meta" in s)
        assert begin < key

    def test_heavy_fields_load_in_one_connection(
        self, root: Path, tmp_path: Path
    ) -> None:
        cache = tmp_path / "cache"
        store(root, cache).facts(heavy=True)
        again = store(root, cache)
        again.facts()
        with patch.object(
            facts_module.sqlite3, "connect", wraps=sqlite3.connect
        ) as connect:
            again.facts(heavy=True)
        assert connect.call_count == 1
        assert again.last_compute == (0.0, 0)

    def test_warm_up_after_a_config_change_drops_old_facts(self, root: Path) -> None:
        facts_store = store(root)
        facts_store.facts()
        facts_store._key = "another config"
        with patch.object(
            facts_module, "compute_facts", wraps=facts_module.compute_facts
        ) as computed:
            thread = facts_store.warm()
            assert thread is not None
            thread.join()
        assert computed.call_count == len(facts_store.workspace.program_files())


class TestListingPrunedIssue57:
    def test_a_removed_directory_loses_its_listing(self, root: Path) -> None:
        sub = root / "sub"
        sub.mkdir()
        shutil.copy(sorted(root.glob("*.cbl"))[0], sub / "ZZSUB.cbl")
        settle(root)
        workspace = Workspace(root)
        workspace.program_files()
        assert any(key[0] == str(sub) for key in workspace._listing)
        shutil.rmtree(sub)
        workspace.program_files()
        assert not any(key[0] == str(sub) for key in workspace._listing)


class TestIssue66StateLayout:
    """#66: the facts cache lives in the per-user layout, moves there once
    from ~/.cache/lucille/mcp, and keeps the layout's caches under the cap."""

    def test_default_dir_moves_the_old_one(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("LUCILLE_STATE_DIR", str(tmp_path / "state"))
        monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdg"))
        old = tmp_path / "xdg" / "lucille" / "mcp"
        old.mkdir(parents=True)
        (old / "facts-x.sqlite").write_bytes(b"db")
        new = facts_module.default_cache_dir()
        assert new == tmp_path / "state" / "cache" / "facts"
        assert (new / "facts-x.sqlite").read_bytes() == b"db"
        assert not old.exists()

    def test_an_old_dir_that_cannot_move_is_kept(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("LUCILLE_STATE_DIR", str(tmp_path / "state"))
        monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdg"))
        old = tmp_path / "xdg" / "lucille" / "mcp"
        old.mkdir(parents=True)
        new = tmp_path / "state" / "cache" / "facts"
        new.mkdir(parents=True)
        assert facts_module.default_cache_dir() == new
        assert old.is_dir()  # #151: it may be a --cache-dir someone chose

    def test_opening_a_cache_marks_it_used(
        self, root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        cache = tmp_path / "c"
        store(root, cache).facts()
        [db] = cache.glob("facts-*.sqlite")
        os.utime(db, (1, 1))
        store(root, cache).facts()
        assert db.stat().st_mtime > 1

    def test_a_save_evicts_other_roots_but_never_its_own(
        self, root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from lucille.core import state

        monkeypatch.setenv("LUCILLE_STATE_DIR", str(tmp_path / "state"))
        monkeypatch.setenv("LUCILLE_CACHE_MAX_BYTES", "0")
        cache = state.area_dir("facts")
        cache.mkdir(parents=True)
        stale = cache / "facts-otherroot.sqlite"
        stale.write_bytes(b"x" * 100)
        os.utime(stale, (1, 1))
        held = store(root, cache)
        held.facts()
        mine = held._cache_file()
        assert mine is not None
        # An old extra of this root's (facts-<sha>-languages...) is its own.
        extra = mine.with_name(mine.name.split(".")[0] + "-languages.pickle")
        extra.write_bytes(b"x" * 100)
        os.utime(extra, (1, 1))
        held._evicted = False
        held._evict_once(mine)
        assert extra.exists()
        assert not stale.exists()
        mine = held._cache_file()
        assert mine is not None and mine.exists()

    def test_a_chosen_cache_dir_is_never_evicted(
        self, root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("LUCILLE_STATE_DIR", str(tmp_path / "state"))
        monkeypatch.setenv("LUCILLE_CACHE_MAX_BYTES", "0")
        mine = tmp_path / "mine"
        mine.mkdir()
        kept = mine / "facts-otherroot.sqlite"
        kept.write_bytes(b"x")
        store(root, mine).facts()
        assert kept.exists()


def cobol(program: str, body: str = "", data: str = "") -> str:
    """A small fixed-format COBOL program."""
    lines = [
        "       IDENTIFICATION DIVISION.",
        f"       PROGRAM-ID. {program}.",
        "       DATA DIVISION.",
        "       WORKING-STORAGE SECTION.",
        "       01  WS-PGM               PIC X(8).",
        "       01  WS-AMT               PIC 9(5).",
        *[f"       {line}" for line in data.splitlines() if line],
        "       PROCEDURE DIVISION.",
        "       MAIN-PARA.",
        *[f"           {line}" for line in body.splitlines() if line],
        "           GOBACK.",
    ]
    return "\n".join(lines) + "\n"


def write(root: Path, name: str, text: str) -> None:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


@pytest.fixture
def shop(tmp_path: Path) -> Path:
    """Two applications side by side, as in a root holding several repos."""
    root = tmp_path / "shop"
    # bank: BATCH CALLs DATERTN statically; MENU CALLs through WS-PGM,
    # whose value is read at run time (so not traced), and names DATERTN.
    write(root, "bank/cbl/BATCH.cbl", cobol("BATCH", "CALL 'DATERTN' USING WS-AMT"))
    write(
        root,
        "bank/cbl/MENU.cbl",
        cobol(
            "MENU",
            "ACCEPT WS-PGM\nCALL WS-PGM",
            "01  WS-NOTE              PIC X(8) VALUE 'DATERTN'.",
        ),
    )
    write(root, "bank/cbl/DATERTN.cbl", cobol("DATERTN"))
    # cards: an untraced dynamic CALL that never names DATERTN.
    write(root, "cards/cbl/ROUTER.cbl", cobol("ROUTER", "ACCEPT WS-PGM\nCALL WS-PGM"))
    write(
        root,
        "bank/jcl/NIGHTLY.jcl",
        "//NIGHTLY  JOB (ACCT),'BANK',CLASS=A\n"
        "//STEP1    EXEC PGM=BATCH\n"
        "//IN       DD DSN=BANK.INPUT,DISP=SHR\n",
    )
    # A JCL file with a gap (a procedure not under the root) that never
    # names BATCH.
    write(
        root,
        "cards/jcl/CARDS.jcl",
        "//CARDS    JOB (ACCT),'CARDS',CLASS=A\n//STEP1    EXEC MISSPROC\n",
    )
    return root


def make_tools_3(root: Path, **store: Any) -> CobolTools:
    workspace = Workspace(root)
    if store:
        workspace.facts_store = FactsStore(workspace, **store)
    return CobolTools(workspace)


def _heavy_rows(cache: Path) -> int:
    (db_file,) = cache.glob("facts-*.sqlite")
    with sqlite3.connect(db_file) as db:
        (count,) = db.execute(
            "SELECT count(*) FROM facts WHERE heavy IS NOT NULL"
        ).fetchone()
    return int(count)


class TestRestartFromCache:
    def test_heavy_facts_stay_on_disk_until_needed(
        self, shop: Path, tmp_path: Path
    ) -> None:
        cache = tmp_path / "cache"
        first = make_tools_3(shop, workers=1, cache_dir=cache)
        before = first.where_from("WS-AMT", file="bank/cbl/BATCH.cbl")["answer"]
        first.callers_of(None, "DATERTN")
        assert _heavy_rows(cache) == 4

        again = make_tools_3(shop, workers=1, cache_dir=cache)
        store = again.workspace.facts_store
        again.callers_of(None, "DATERTN")
        # The call graph came from the core facts alone: nothing parsed,
        # and no lineage read back.
        assert store.last_compute == (0.0, 0)
        assert not any(f.heavy for f in store._facts.values())
        after = again.where_from("WS-AMT", file="bank/cbl/BATCH.cbl")["answer"]
        assert store.last_compute == (0.0, 0)
        assert all(f.heavy for f in store._facts.values())
        assert after == before

    def test_a_missing_shard_is_computed_again(
        self, shop: Path, tmp_path: Path
    ) -> None:
        cache = tmp_path / "cache"
        make_tools_3(shop, workers=1, cache_dir=cache).find_statements(verb="CALL")
        (db_file,) = cache.glob("facts-*.sqlite")
        with sqlite3.connect(db_file) as db:
            (victim,) = db.execute("SELECT min(path) FROM facts").fetchone()
            db.execute("UPDATE facts SET heavy = NULL WHERE path = ?", (victim,))
        again = make_tools_3(shop, workers=1, cache_dir=cache)
        found = again.find_statements(verb="CALL")["answer"]
        assert again.workspace.facts_store.last_compute[1] == 1
        assert found["match_count"] == 3

    def test_the_core_cache_holds_no_heavy_fields(
        self, shop: Path, tmp_path: Path
    ) -> None:

        cache = tmp_path / "cache"
        make_tools_3(shop, workers=1, cache_dir=cache).where_from(
            "WS-AMT", file="bank/cbl/BATCH.cbl"
        )
        (db_file,) = cache.glob("facts-*.sqlite")
        with sqlite3.connect(db_file) as db:
            cores = [row[0] for row in db.execute("SELECT core FROM facts")]
        assert cores
        for facts in map(facts_module._unpack, cores):
            assert not facts.heavy
            assert all(getattr(facts, name) == [] for name in HEAVY_FIELDS)


class TestLanguagesCache:
    def test_a_restart_reads_no_source_again(self, shop: Path, tmp_path: Path) -> None:
        write(shop, "bank/assembler/DATEASM.asm", "DATEASM  CSECT\n         END\n")
        cache = tmp_path / "cache"
        make_tools_3(shop, workers=1, cache_dir=cache).codebase_overview()
        with patch.object(
            languages_module, "read_facts", side_effect=AssertionError("read")
        ):
            answer = make_tools_3(shop, workers=1, cache_dir=cache).codebase_overview()
        assert "DATEASM" in {p["program"] for p in answer["answer"]["programs"]}


class TestWarmIndexes:
    def test_the_call_graph_and_jcl_are_built_at_start(self, shop: Path) -> None:
        from lucille.workspace.agent import warm_indexes

        workspace = Workspace(shop)
        warm_indexes(workspace).join(timeout=120)
        assert workspace.built_index("programs") is not None
        assert workspace.built_index("jcl") is not None

    def test_a_failing_index_does_not_stop_the_others(self, shop: Path) -> None:
        from lucille.workspace.agent import warm_indexes

        workspace = Workspace(shop)
        with patch(
            "lucille.workspace.agent.codebase_index.programs_index",
            side_effect=RuntimeError("boom"),
        ):
            warm_indexes(workspace).join(timeout=120)
        assert workspace.built_index("programs") is None
        assert workspace.built_index("jcl") is not None


def test_rows_are_compressed_and_bare_pickles_still_load() -> None:
    """A row is a compressed pickle (a 5,000-program checkout's facts were
    1.7 GiB of the 2 GiB cache limit); one written before that is read as
    it is, so an upgrade does not start from an empty store."""
    value = {"key": "k", "rows": [("WS-AMOUNT", ["src/PAYROLL.cbl", 120])] * 400}
    packed = facts_module._pack(value)
    bare = pickle.dumps(value, protocol=pickle.HIGHEST_PROTOCOL)
    assert len(packed) < len(bare) // 4
    assert facts_module._unpack(packed) == value
    assert facts_module._unpack(bare) == value
