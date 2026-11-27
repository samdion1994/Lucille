"""End of input waits for the answers still owed (CMD-C8, parser-harness).

The MCP SDK ends a stdio session as soon as stdin closes, dropping a request
still in flight: a client that wrote ``initialize`` and ``tools/list`` and
closed stdin got no answer to ``tools/list`` in 2 runs of 5.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("mcp")

import anyio  # noqa: E402

from lucille.mcp.cobol import (  # noqa: E402
    _AnsweringOutput,
    _DrainingInput,
    _OwedAnswers,
)


class _Lines:
    def __init__(self, lines: list[str]) -> None:
        self._lines = lines

    def __aiter__(self) -> Any:
        async def gen() -> Any:
            for line in self._lines:
                yield line

        return gen()


class _Out:
    def __init__(self) -> None:
        self.text: list[str] = []

    async def write(self, text: str) -> None:
        self.text.append(text)

    async def flush(self) -> None:
        pass


def _req(rid: object, method: str = "tools/list") -> str:
    return json.dumps({"jsonrpc": "2.0", "id": rid, "method": method}) + "\n"


def test_end_of_input_waits_for_the_last_answer() -> None:
    async def main() -> list[str]:
        owed = _OwedAnswers()
        stdin = _DrainingInput(_Lines([_req(1), _req("b")]), owed)
        out = _AnsweringOutput(_Out(), owed)
        events: list[str] = []

        async def read_all() -> None:
            async for line in stdin:
                events.append("read " + json.loads(line)["method"])
            events.append("eof")

        async def answer_late() -> None:
            await anyio.sleep(0.05)
            events.append("answer 1")
            await out.write(json.dumps({"jsonrpc": "2.0", "id": 1, "result": {}}))
            await anyio.sleep(0.05)
            events.append("answer b")
            await out.write(json.dumps({"jsonrpc": "2.0", "id": "b", "error": {}}))

        async with anyio.create_task_group() as tg:
            tg.start_soon(read_all)
            tg.start_soon(answer_late)
        return events

    events = anyio.run(main)
    assert events.index("eof") > events.index("answer b")


def test_notifications_and_cancelled_requests_are_not_owed() -> None:
    async def main() -> bool:
        owed = _OwedAnswers()
        notify = json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"})
        cancel = json.dumps(
            {
                "jsonrpc": "2.0",
                "method": "notifications/cancelled",
                "params": {"requestId": 7},
            }
        )
        stdin = _DrainingInput(_Lines([notify, _req(7), cancel, "not json"]), owed)
        with anyio.fail_after(2):
            async for _ in stdin:
                pass
        return True

    assert anyio.run(main)


def test_server_answers_every_request_before_exiting(tmp_path: Path) -> None:
    (tmp_path / "A.cbl").write_text(
        "       IDENTIFICATION DIVISION.\n       PROGRAM-ID. A.\n"
        "       PROCEDURE DIVISION.\n           GOBACK.\n"
    )
    init = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2024-11-05",
            "capabilities": {},
            "clientInfo": {"name": "t", "version": "1"},
        },
    }
    lines = [
        json.dumps(init),
        json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
        json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}),
    ]
    for _ in range(3):
        proc = subprocess.run(
            [sys.executable, "-m", "lucille.mcp", "--root", str(tmp_path)]
            + ["--no-disk-cache", "--no-warm-up"],
            input="\n".join(lines) + "\n",
            capture_output=True,
            text=True,
            timeout=120,
        )
        assert proc.returncode == 0, proc.stderr
        ids = [json.loads(x).get("id") for x in proc.stdout.splitlines() if x]
        assert ids == [1, 2]


@pytest.mark.parametrize(
    "line",
    [
        {"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": "bad"},
        {"id": 8, "method": "tools/list"},
        {"jsonrpc": "1.0", "id": 9, "method": "tools/list"},
        {"jsonrpc": "2.0", "id": 1.5, "method": "tools/list"},
        {"jsonrpc": "2.0", "id": None, "method": "tools/list"},
        {"jsonrpc": "2.0", "id": 3, "method": 7},
    ],
)
def test_requests_the_sdk_drops_unanswered_are_not_owed(line: dict[str, Any]) -> None:
    """#335: the SDK answers a request that fails its validation with a log
    notification only, never a response carrying its id."""

    async def main() -> bool:
        owed = _OwedAnswers()
        stdin = _DrainingInput(_Lines([json.dumps(line) + "\n"]), owed)
        with anyio.fail_after(2):
            async for _ in stdin:
                pass
        return True

    assert anyio.run(main)


def test_end_of_input_gives_up_after_the_drain_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#335: an answer that never comes cannot keep the server alive."""
    from lucille.mcp import cobol

    monkeypatch.setattr(cobol, "DRAIN_LIMIT_SECONDS", 0.2)

    async def main() -> bool:
        owed = _OwedAnswers()
        stdin = _DrainingInput(_Lines([_req(1)]), owed)
        with anyio.fail_after(5):
            async for _ in stdin:
                pass
        return True

    assert anyio.run(main)


def test_server_exits_after_a_malformed_request(tmp_path: Path) -> None:
    """#335: the issue's repro, through the real server."""
    init = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2024-11-05",
            "capabilities": {},
            "clientInfo": {"name": "t", "version": "1"},
        },
    }
    lines = [
        json.dumps(init),
        json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
        json.dumps({"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": "x"}),
        json.dumps({"id": 8, "method": "tools/list"}),
        json.dumps({"jsonrpc": "2.0", "id": 6, "method": "tools/list"}),
    ]
    proc = subprocess.run(
        [sys.executable, "-m", "lucille.mcp", "--root", str(tmp_path)]
        + ["--no-disk-cache", "--no-warm-up"],
        input="\n".join(lines) + "\n",
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert proc.returncode == 0, proc.stderr
    ids = [json.loads(x).get("id") for x in proc.stdout.splitlines() if x]
    assert 1 in ids and 6 in ids
