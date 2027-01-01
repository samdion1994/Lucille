"""Expansion results shared between ``cached_copybook_lookups`` blocks.

A scan's workers each kept their own expansion LRU, so a member every
program copies was expanded once per worker. A shared store behind the
local LRU lets the first worker's expansion answer the others; hits are
still checked with ``valid`` (the dependency stamps), and a store that
stops answering degrades to computing locally.
"""

from __future__ import annotations

from typing import Any

from lucille.cobol.preprocess import _fs_memo


def _memo(key: str, calls: list[str], *, valid: bool = True) -> str:
    def compute() -> str:
        calls.append(key)
        return f"expanded:{key}"

    return _fs_memo.memo_expansion(
        key, compute, size=lambda value: len(value), valid=lambda _: valid
    )


def test_a_shared_expansion_answers_a_second_block_without_computing() -> None:
    shared: dict[str, str] = {}
    calls: list[str] = []
    with _fs_memo.cached_copybook_lookups():
        _fs_memo.set_shared_expansions(shared)
        assert _memo("TOP", calls) == "expanded:TOP"
    assert shared == {"TOP": "expanded:TOP"}
    with _fs_memo.cached_copybook_lookups():
        _fs_memo.set_shared_expansions(shared)
        assert _memo("TOP", calls) == "expanded:TOP"
    assert calls == ["TOP"], "the second block took the expansion from the shared store"


def test_a_stale_shared_expansion_is_recomputed_and_dropped() -> None:
    shared: dict[str, str] = {"TOP": "expanded:TOP"}
    calls: list[str] = []
    with _fs_memo.cached_copybook_lookups():
        _fs_memo.set_shared_expansions(shared)
        assert _memo("TOP", calls, valid=False) == "expanded:TOP"
    assert calls == ["TOP"]
    assert shared == {"TOP": "expanded:TOP"}  # recomputed and stored back


def test_without_a_shared_store_each_block_computes() -> None:
    calls: list[str] = []
    with _fs_memo.cached_copybook_lookups():
        assert _memo("TOP", calls) == "expanded:TOP"
    with _fs_memo.cached_copybook_lookups():
        assert _memo("TOP", calls) == "expanded:TOP"
    assert calls == ["TOP", "TOP"]


class _BrokenStore(dict[str, str]):
    def get(self, key: Any, default: Any = None) -> Any:
        raise RuntimeError("manager gone")

    def __setitem__(self, key: Any, value: Any) -> None:
        raise RuntimeError("manager gone")


def test_a_dead_shared_store_falls_back_to_computing() -> None:
    calls: list[str] = []
    with _fs_memo.cached_copybook_lookups():
        _fs_memo.set_shared_expansions(_BrokenStore())
        assert _memo("TOP", calls) == "expanded:TOP"
        # still working locally, without retrying the dead store
        assert _memo("TOP", calls) == "expanded:TOP"
    assert calls == ["TOP"]


def test_the_shared_store_keeps_only_so_many_entries() -> None:
    shared: dict[str, str] = {}
    with _fs_memo.cached_copybook_lookups():
        _fs_memo.set_shared_expansions(shared)
        for i in range(_fs_memo.MAX_SHARED_EXPANSIONS + 1):
            _memo(f"K{i}", [])
    assert len(shared) == _fs_memo.MAX_SHARED_EXPANSIONS
    assert "K0" not in shared and f"K{_fs_memo.MAX_SHARED_EXPANSIONS}" in shared
