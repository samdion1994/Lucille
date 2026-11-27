"""Shared fixtures for the lucille.asm tests."""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _no_ambient_maclib(monkeypatch: pytest.MonkeyPatch) -> None:
    """A developer's ``$HLASM_MACLIB_PATH`` must not reach the tests: with a
    library present, every COPY it lacks warns and the CLI exits 1. A test
    that wants the variable sets it itself."""
    monkeypatch.delenv("HLASM_MACLIB_PATH", raising=False)
