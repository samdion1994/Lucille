"""The facts store tells the scope writer of each fact it computes."""

from __future__ import annotations

import threading
from typing import Any

import pytest


def test_the_facts_store_tells_its_listener_on_its_own_thread_only() -> None:
    from lucille.workspace.agent.facts import FactsStore, FileFacts

    store = FactsStore.__new__(FactsStore)
    told: list[str] = []
    store.on_computed = (threading.get_ident(), lambda f: told.append(f.path))
    store._announce(FileFacts(path="a", display="a"))
    store._announce(FileFacts(path="t", display="t", transient=True))
    elsewhere = threading.Thread(
        target=store._announce, args=(FileFacts(path="b", display="b"),)
    )
    elsewhere.start()
    elsewhere.join()
    assert told == ["a"]


def test_a_failing_listener_never_fails_the_compute() -> None:
    from lucille.workspace.agent.facts import FactsStore, FileFacts

    store = FactsStore.__new__(FactsStore)

    def boom(_facts: Any) -> None:
        raise RuntimeError("listener")

    store.on_computed = (threading.get_ident(), boom)
    store._announce(FileFacts(path="a", display="a"))


def test_a_discarded_writer_drops_what_is_queued() -> None:
    from lucille.workspace.agent import scope_store
    from lucille.workspace.agent.facts import FileFacts

    written: list[str] = []

    class _Database:
        def write(self, entries: list[Any]) -> bool:
            written.extend(facts.path for facts, _rows, _statements in entries)
            return True

    streamed = scope_store._Streamed(None, _Database())  # type: ignore[arg-type]
    streamed._discard.set()  # as close(discard=True) does, before the rows come
    for name in ("a", "b"):
        streamed.computed(FileFacts(path=name, display=name, failed="x"))
    streamed.close(discard=True)
    assert written == [] and not streamed.written


def test_a_closed_writer_writes_what_is_queued(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from lucille.workspace.agent import scope_store
    from lucille.workspace.agent.facts import FileFacts

    written: list[str] = []
    # A kept batch keeps its graph parts; there is no workspace to read here.
    monkeypatch.setattr(scope_store, "_keep_graph_parts", lambda *a, **k: None)

    class _Database:
        def write(self, entries: list[Any]) -> bool:
            written.extend(facts.path for facts, _rows, _statements in entries)
            return True

    streamed = scope_store._Streamed(None, _Database())  # type: ignore[arg-type]
    for name in ("a", "b"):
        streamed.computed(FileFacts(path=name, display=name, failed="x"))
    streamed.close()
    assert sorted(written) == ["a", "b"]


def test_a_failed_write_stops_the_streaming() -> None:
    import sqlite3

    from lucille.workspace.agent import scope_store
    from lucille.workspace.agent.facts import FileFacts

    tries: list[int] = []

    class _Locked:
        def write(self, entries: list[Any]) -> bool:
            tries.append(len(entries))
            raise sqlite3.OperationalError("database is locked")

    streamed = scope_store._Streamed(None, _Locked())  # type: ignore[arg-type]
    streamed.computed(FileFacts(path="a", display="a", failed="x"))
    streamed._thread.join(0.5)  # let the first batch fail
    for name in ("b", "c"):
        streamed.computed(FileFacts(path=name, display=name, failed="x"))
    streamed.close()
    assert len(tries) == 1 and not streamed.written


def test_stored_facts_release_their_heavy_fields_from_memory() -> None:
    from lucille.workspace.agent.facts import FileFacts
    from lucille.workspace.agent.scope_store import _release_heavy

    facts = FileFacts(path="a", display="a", lineage_problems=["x"], statements=[1])
    _release_heavy(facts)
    assert not facts.heavy
    assert facts.lineage_problems == [] and facts.statements == []
