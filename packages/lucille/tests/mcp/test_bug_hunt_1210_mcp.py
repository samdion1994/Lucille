"""Regression tests for 2026-12-10 bug hunt in ``lucille.mcp``."""

from __future__ import annotations

import gc
import io
import json
import sys
from pathlib import Path
from typing import Any

import pytest

from lucille.mcp import api


def test_check_root_still_refuses_disk_root_when_home_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """If ``Path.home()`` fails (e.g. unset HOME in a container), ``_check_root``
    must still refuse the filesystem root rather than returning early."""

    def no_home() -> Path:
        raise RuntimeError("Could not determine home directory")

    monkeypatch.setattr(Path, "home", staticmethod(no_home))
    disk_root = Path(Path.cwd().anchor)
    with pytest.raises(api._UsageError, match="root of the disk"):
        api._check_root(str(disk_root))


def test_is_request_accepts_explicit_null_params() -> None:
    """MCP's JSONRPCRequest accepts ``"params": null`` and answers it;
    ``_is_request`` must count it as owed so stdin EOF waits for its answer."""
    pytest.importorskip("mcp")
    import anyio

    from lucille.mcp.cobol import _AnsweringOutput, _DrainingInput, _OwedAnswers

    req = json.dumps(
        {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": None}
    )

    class _Lines:
        def __aiter__(self) -> Any:
            async def gen() -> Any:
                yield req + "\n"

            return gen()

    class _Out:
        async def write(self, text: str) -> None:
            pass

        async def flush(self) -> None:
            pass

    async def main() -> list[str]:
        owed = _OwedAnswers()
        stdin = _DrainingInput(_Lines(), owed)
        out = _AnsweringOutput(_Out(), owed)
        events: list[str] = []

        async def read_all() -> None:
            async for _ in stdin:
                events.append("read")
            events.append("eof")

        async def answer_late() -> None:
            await anyio.sleep(0.05)
            events.append("answer")
            await out.write(json.dumps({"jsonrpc": "2.0", "id": 1, "result": {}}))

        async with anyio.create_task_group() as tg:
            tg.start_soon(read_all)
            tg.start_soon(answer_late)
        return events

    events = anyio.run(main)
    assert events.index("eof") > events.index("answer")


def test_answering_output_flushes_before_marking_settled() -> None:
    """``_AnsweringOutput.write`` must flush the stream before notifying
    ``_OwedAnswers``, so EOF teardown cannot race ahead of ``flush()``."""
    pytest.importorskip("mcp")
    import anyio

    from lucille.mcp.cobol import _AnsweringOutput, _OwedAnswers

    class _TrackingOut:
        def __init__(self) -> None:
            self.flushed = False

        async def write(self, text: str) -> None:
            self.flushed = False

        async def flush(self) -> None:
            self.flushed = True

    async def main() -> bool:
        owed = _OwedAnswers()
        owed.read(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}))
        raw = _TrackingOut()
        out = _AnsweringOutput(raw, owed)
        flushed_when_settled = False

        async def waiter() -> None:
            nonlocal flushed_when_settled
            await owed.settled()
            flushed_when_settled = raw.flushed

        async with anyio.create_task_group() as tg:
            tg.start_soon(waiter)
            await anyio.sleep(0.01)
            await out.write(json.dumps({"jsonrpc": "2.0", "id": 1, "result": {}}))
        return flushed_when_settled

    assert anyio.run(main) is True


def test_serve_stdio_detaches_wrappers_without_closing_stdio_buffers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``_serve_stdio`` must detach its temporary ``TextIOWrapper``s so
    garbage collection never closes ``sys.stdin.buffer`` / ``sys.stdout.buffer``."""
    pytest.importorskip("mcp")
    import anyio
    from mcp.server.fastmcp import FastMCP

    from lucille.mcp.cobol import _serve_stdio

    in_buf = io.BytesIO(b"")
    out_buf = io.BytesIO()
    fake_stdin = io.TextIOWrapper(in_buf, encoding="utf-8")
    fake_stdout = io.TextIOWrapper(out_buf, encoding="utf-8")
    monkeypatch.setattr(sys, "stdin", fake_stdin)
    monkeypatch.setattr(sys, "stdout", fake_stdout)

    server = FastMCP("lucille", instructions="", log_level="WARNING")
    anyio.run(_serve_stdio, server)
    gc.collect()

    assert not in_buf.closed
    assert not out_buf.closed
    # Clean up without closing our buffers until after assertions.
    fake_stdin.detach()
    fake_stdout.detach()
