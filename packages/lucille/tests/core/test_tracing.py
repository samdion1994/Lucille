"""``lucille.core.tracing``: the TRACE level and a child command's log (#203)."""

from __future__ import annotations

import logging
import os
import subprocess
import sys
from collections.abc import Iterator

import pytest

from lucille.core import tracing


@pytest.fixture
def _clean_root() -> Iterator[None]:
    root = logging.getLogger("lucille")
    handlers, level = list(root.handlers), root.level
    yield
    for handler in root.handlers:
        if handler not in handlers:
            root.removeHandler(handler)
    root.setLevel(level)


def test_level_named() -> None:
    assert tracing.level_named("trace") == tracing.TRACE
    assert tracing.level_named(" INFO ") == logging.INFO
    assert tracing.level_named("10") == logging.DEBUG
    assert tracing.level_named("") is None
    assert tracing.level_named("loud") is None


def test_split_keeps_what_the_command_wrote() -> None:
    text = (
        f"{tracing.PREFIX}  12ms INFO  a: one\n"
        "error: real\n"
        f"{tracing.PREFIX}  13ms DEBUG b: two\r\n"
    )
    logged, rest = tracing.split(text)
    assert logged == ["  12ms INFO  a: one", "  13ms DEBUG b: two"]
    assert rest == "error: real\n"


def test_nothing_is_set_up_without_the_variable(
    monkeypatch: pytest.MonkeyPatch, _clean_root: None
) -> None:
    monkeypatch.delenv(tracing.ENV, raising=False)
    before = list(logging.getLogger("lucille").handlers)
    assert tracing.from_env() is False
    assert logging.getLogger("lucille").handlers == before


def test_the_variable_logs_on_stderr_with_the_prefix(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    _clean_root: None,
) -> None:
    monkeypatch.setenv(tracing.ENV, "TRACE")
    logging.getLogger("lucille").setLevel(logging.WARNING)
    assert tracing.from_env() is True
    assert logging.getLogger("lucille").level == tracing.TRACE
    logging.getLogger("lucille.x").log(tracing.TRACE, "deep")
    err = capsys.readouterr().err
    assert err.startswith(tracing.PREFIX)
    assert "TRACE lucille.x: deep" in err


def test_a_lucille_command_logs_when_asked() -> None:
    env = {**os.environ, tracing.ENV: "DEBUG"}
    done = subprocess.run(  # noqa: S603 -- our own interpreter and module
        [sys.executable, "-m", "lucille", "jcl", "--help"],
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert done.returncode == 0
    logged, rest = tracing.split(done.stderr)
    assert not rest.strip()
