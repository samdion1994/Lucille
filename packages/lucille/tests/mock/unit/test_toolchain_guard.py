"""tests/mock/integration/_require.py: a missing toolchain skips, unless
LUCILLE_REQUIRE_TOOLCHAIN asks for it to fail."""

from __future__ import annotations

import pytest

from tests.mock.integration import _require as _docker


@pytest.mark.parametrize(
    ("value", "required"),
    [
        ("", False),
        ("0", False),
        ("false", False),
        ("No", False),
        ("1", True),
        ("yes", True),
        ("docker", True),
    ],
)
def test_toolchain_required_reads_the_switch(
    monkeypatch: pytest.MonkeyPatch, value: str, required: bool
) -> None:
    monkeypatch.setenv(_docker.REQUIRE_ENV, value)
    assert _docker.toolchain_required() is required


def test_guard_skips_without_the_switch(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(_docker.REQUIRE_ENV, raising=False)
    mark = _docker._guard(False, "no toolchain", "missing_toolchain").mark
    assert mark.name == "skipif" and mark.args == (True,)
    assert mark.kwargs["reason"] == "no toolchain"


def test_guard_fails_with_the_switch(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(_docker.REQUIRE_ENV, "1")
    mark = _docker._guard(False, "no toolchain", "missing_toolchain").mark
    assert mark.name == "usefixtures" and mark.args == ("missing_toolchain",)


def test_guard_runs_when_the_toolchain_is_there(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(_docker.REQUIRE_ENV, "1")
    mark = _docker._guard(True, "no toolchain", "missing_toolchain").mark
    assert mark.name == "skipif" and mark.args == (False,)
