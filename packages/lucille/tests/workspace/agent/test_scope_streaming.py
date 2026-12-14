"""The facts store tells the scope writer of each fact it computes."""

from __future__ import annotations

import threading
from typing import Any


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
