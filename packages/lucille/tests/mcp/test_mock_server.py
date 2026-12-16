"""The ``lu mcp`` server over a lucille.mock root, over an in-memory MCP
session: the runners alone and beside the COBOL tools. The tools as plain
methods are tested in ``tests/mock/unit/test_mcp_server.py``. The #244 tests
at the end run real child processes (no MCP session for two of them) to check
that a cancel or a timeout kills the whole tree. No Docker: the runs used here
never compile."""

from __future__ import annotations

import asyncio
import shutil
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from lucille.mock import agent
from lucille.mock.agent import MockyToolError, MockyTools

EXAMPLES = Path(__file__).resolve().parents[2] / "examples/mock"


@pytest.fixture
def custprog(tmp_path: Path) -> Path:
    shutil.copytree(EXAMPLES / "custprog", tmp_path / "custprog")
    return tmp_path / "custprog"


def _session(
    root: Path, calls: list[tuple[str, dict[str, Any]]], cobol_tools: str
) -> tuple[Any, list[Any], Any]:
    pytest.importorskip("mcp")
    from mcp.shared.memory import create_connected_server_and_client_session

    from lucille.mcp.mock import build_server

    server = build_server(root, cobol_tools, warm_up=False)

    async def run() -> tuple[list[Any], list[Any]]:
        async with create_connected_server_and_client_session(
            server._mcp_server
        ) as client:
            listed = (await client.list_tools()).tools
            return listed, [await client.call_tool(n, a) for n, a in calls]

    listed, results = asyncio.run(run())
    return server, listed, results


class TestServer:
    def test_mockymock_tools_alone(self, custprog: Path) -> None:
        pytest.importorskip("mcp")
        from lucille.mcp.mock import MOCKY_TOOLS

        server, listed, results = _session(
            custprog,
            [
                ("affected_tests", {"files": ["CUSTPROG.cbl"], "list_only": True}),
                ("run_tests", {"program": "../escape.cbl"}),
            ],
            "none",
        )
        assert [t.name for t in listed] == list(MOCKY_TOOLS)
        by_name = {t.name: t for t in listed}
        assert by_name["init_tests"].inputSchema["required"] == ["program"]
        assert by_name["generate_datasets"].inputSchema["required"] == ["targets"]
        read_only = {t.name for t in listed if t.annotations.readOnlyHint}
        assert read_only == {
            "lint_tests",
            "test_dependencies",
            "list_suites",
            "explain_code",
            "check_setup",
        }
        assert by_name["run_tests"].inputSchema["properties"]["signs"]["anyOf"][0][
            "enum"
        ] == ["native", "mainframe"]
        assert by_name["run_tests"].annotations.idempotentHint is True
        ok, refused = results
        assert ok.structuredContent["exit_code"] == 0
        assert refused.isError and "outside the root" in refused.content[0].text
        assert "affected_tests" in (server.instructions or "")

    def test_cobol_parser_tools_on_the_same_server(self, custprog: Path) -> None:
        pytest.importorskip("lucille.mcp.cobol")
        server, listed, results = _session(
            custprog, [("change_scope", {"field": "CUST-ID"})], "core,edit"
        )
        names = {t.name for t in listed}
        assert {"value_reach", "change_scope", "check_changes", "ask"} <= names
        assert {"app_run", "app_init", "generate_datasets"} <= names
        assert results[0].isError is False
        assert "value_reach" in server.instructions
        assert "affected_tests" in server.instructions

    def test_cobol_tools_none_serves_the_runners_only(self, custprog: Path) -> None:
        # The COBOL server used to be optional (a separate lu cobol[mcp]
        # install); in lucille it always ships, and `--cobol-tools none` is the
        # one way to leave it out.
        server, listed, _ = _session(custprog, [], "none")
        assert len(listed) == 18
        assert "value_reach" not in (server.instructions or "")


# #244: a cancelled or timed-out lu mock tool call stops its child
# ``lu mock`` run and everything that run started.

#: A child that starts a grandchild, writes the grandchild's pid and
#: creation time, then sleeps; nobody stopping it would keep both alive for
#: half a minute.
PARENT = """
import os, subprocess, sys, time
from pathlib import Path
import psutil
child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
out = Path(sys.argv[1])
tmp = out.with_suffix(".tmp")
tmp.write_text(f"{child.pid} {psutil.Process(child.pid).create_time()!r}")
os.replace(tmp, out)
time.sleep(30)
"""

#: A process as ``(pid, creation time)``: the pid alone may name an
#: unrelated process once the OS has reused it (#491).
Identity = tuple[int, float]


@pytest.fixture
def pids(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """Every child ``lu mock`` run is :data:`PARENT`; the grandchild's
    identity (``pid creation-time``) lands in the returned file, the
    child's in ``<file>.child``."""
    psutil = pytest.importorskip("psutil")
    out = tmp_path / "pids"
    real_popen = agent.subprocess.Popen

    def popen(cmd: list[str], **kwargs: object) -> object:
        if "lucille.mock" not in cmd:
            return real_popen(cmd, **kwargs)  # type: ignore[call-overload]
        proc = real_popen(  # type: ignore[call-overload]
            [sys.executable, "-c", PARENT, str(out)], **kwargs
        )
        created = psutil.Process(proc.pid).create_time()
        out.with_suffix(".child").write_text(f"{proc.pid} {created!r}")
        return proc

    monkeypatch.setattr(agent.subprocess, "Popen", popen)
    return out


def _identity(text: str) -> Identity:
    pid, created = text.split()
    return int(pid), float(created)


#: Seconds two processes' readings of one creation time may differ by. On
#: Linux psutil adds the boot time each process read from /proc/stat, whole
#: seconds that move by one if the clock is stepped in between; Linux hands
#: out pids in sequence, so no other process gets this pid within the slack.
#: Windows and macOS read an absolute time: exact.
_CREATED_SLACK = 1.5 if sys.platform.startswith("linux") else 0.0


def _alive(process: Identity) -> bool:
    import psutil

    pid, created = process
    try:
        found = psutil.Process(pid)
        # A different creation time: the pid now names another process.
        return (
            abs(found.create_time() - created) <= _CREATED_SLACK
            and found.status() != psutil.STATUS_ZOMBIE
        )
    except psutil.NoSuchProcess:
        return False


def _wait_for(path: Path) -> Identity:
    started = time.monotonic()
    while time.monotonic() - started < 20:
        if path.is_file() and path.read_text().strip():
            return _identity(path.read_text())
        time.sleep(0.05)
    raise AssertionError(f"{path.name} never written")


def _gone(process: Identity) -> bool:
    started = time.monotonic()
    while time.monotonic() - started < 10:
        if not _alive(process):
            return True
        time.sleep(0.1)
    return False


def test_cancel_stops_the_run_and_its_tree_issue_244(
    tmp_path: Path, pids: Path
) -> None:
    pytest.importorskip("psutil")
    root = tmp_path / "root"
    root.mkdir()
    tools = MockyTools(root)
    cancel = threading.Event()
    raised: list[BaseException] = []

    def call() -> None:
        with tools.cancel_on(cancel):
            try:
                tools.run_tests()
            except BaseException as exc:  # noqa: BLE001 -- recorded for the assert
                raised.append(exc)

    worker = threading.Thread(target=call)
    started = time.monotonic()
    worker.start()
    grandchild = _wait_for(pids)
    child = _identity(pids.with_suffix(".child").read_text())
    cancel.set()
    worker.join(timeout=15)
    assert not worker.is_alive()
    assert time.monotonic() - started < 25  # the child alone sleeps 30 s
    assert len(raised) == 1 and isinstance(raised[0], MockyToolError)
    assert "cancelled" in str(raised[0])
    assert _gone(child)
    assert _gone(grandchild)


def test_timeout_kills_the_whole_tree_issue_244(tmp_path: Path, pids: Path) -> None:
    pytest.importorskip("psutil")
    root = tmp_path / "root"
    root.mkdir()
    tools = MockyTools(root, timeout=3)
    started = time.monotonic()
    with pytest.raises(MockyToolError, match="ran past 3s"):
        tools.run_tests()
    assert time.monotonic() - started < 20
    assert _gone(_identity(pids.with_suffix(".child").read_text()))
    assert _gone(_wait_for(pids))


def test_a_cancelled_mcp_request_stops_the_run_issue_244(
    tmp_path: Path, pids: Path
) -> None:
    pytest.importorskip("psutil")
    pytest.importorskip("mcp")
    import anyio
    from mcp.server.fastmcp import FastMCP

    from lucille.mcp.mock import add_mock_tools

    root = tmp_path / "root"
    root.mkdir()
    server = add_mock_tools(FastMCP("t"), root)

    async def main() -> None:
        with anyio.move_on_after(20):
            async with anyio.create_task_group() as group:

                async def cancel_once_started() -> None:
                    while not (pids.is_file() and pids.read_text().strip()):
                        await anyio.sleep(0.05)
                    group.cancel_scope.cancel()

                group.start_soon(cancel_once_started)
                await server._tool_manager.call_tool("run_tests", {})

    started = time.monotonic()
    anyio.run(main)
    assert time.monotonic() - started < 25
    assert _gone(_identity(pids.with_suffix(".child").read_text()))
    assert _gone(_identity(pids.read_text()))
