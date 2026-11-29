"""The time budget of a hook that runs before the agent's turn."""

from __future__ import annotations

import os

import pytest

from lucille.core import hook_budget
from lucille.core.hook_budget import BUDGET_ENV, HookBudget, budget_seconds


def test_budget_seconds_reads_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(BUDGET_ENV, raising=False)
    assert budget_seconds(60) == 60
    monkeypatch.setenv(BUDGET_ENV, "5")
    assert budget_seconds(60) == 5
    for off in ("0", "off", "none"):
        monkeypatch.setenv(BUDGET_ENV, off)
        assert budget_seconds(60) is None
    monkeypatch.setenv(BUDGET_ENV, "soon")  # not a number: the default
    assert budget_seconds(60) == 60


def test_left_counts_down_and_never_goes_under_zero() -> None:
    budget = HookBudget(1000)
    left = budget.left()
    assert left is not None and 999 < left <= 1000 and not budget.exhausted()
    spent = HookBudget(0.0)
    assert spent.left() == 0 and spent.exhausted()
    endless = HookBudget(None)
    assert endless.left() is None and not endless.exhausted()
    endless.start(lambda: None)  # no budget: no clock
    endless.finish()


def test_a_finished_hook_is_not_interrupted(monkeypatch: pytest.MonkeyPatch) -> None:
    said: list[str] = []
    budget = HookBudget(1000)
    budget.start(lambda: said.append("late"))
    budget.finish()
    monkeypatch.setattr(os, "_exit", lambda code: said.append(f"exit {code}"))
    budget._expire(lambda: said.append("late"))
    assert said == []


def test_an_exhausted_budget_says_so_cleans_up_and_ends_the_process(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    done: list[str] = []
    monkeypatch.setattr(
        hook_budget.os, "_exit", lambda code: done.append(f"exit {code}")
    )
    budget = HookBudget(1000)

    def broken() -> None:
        raise OSError("busy")

    budget.add_cleanup(broken)
    budget.add_cleanup(lambda: done.append("cleaned"))
    budget._expire(lambda: done.append("said"))
    # The message first, every cleanup (one failing does not stop the next),
    # then status 0: a hook never fails the prompt.
    assert done == ["said", "cleaned", "exit 0"]
    assert "cleanup failed: busy" in capsys.readouterr().err


def test_the_clock_fires_on_its_own(monkeypatch: pytest.MonkeyPatch) -> None:
    import threading

    fired = threading.Event()
    monkeypatch.setattr(hook_budget.os, "_exit", lambda code: fired.set())
    budget = HookBudget(0.01)
    budget.start(lambda: None)
    assert fired.wait(5)
