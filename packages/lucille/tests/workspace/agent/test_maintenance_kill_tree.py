"""``_kill_tree`` of the edit-time MCP tools starts taskkill from System32 by
its absolute path (#482): a bare ``taskkill`` is also looked up in the
current folder and in empty or relative PATH entries."""

from __future__ import annotations

import os
import subprocess

from lucille.workspace.agent.tools import maintenance


class _FakeProc:
    pid = 4242

    def __init__(self) -> None:
        self.killed = False

    def kill(self) -> None:
        self.killed = True

    def communicate(self) -> tuple[str, str]:
        return "", ""


def test_taskkill_is_started_from_system32(monkeypatch):
    calls: list[list[str]] = []

    def fake_run(cmd, **_kwargs):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(maintenance.sys, "platform", "win32")
    monkeypatch.setenv("SystemRoot", os.path.join(os.sep, "Windows"))
    monkeypatch.setattr(maintenance.subprocess, "run", fake_run)
    proc = _FakeProc()
    maintenance._kill_tree(proc)  # type: ignore[arg-type]
    expected = os.path.join(os.sep, "Windows", "System32", "taskkill.exe")
    assert calls == [[expected, "/F", "/T", "/PID", "4242"]]
    assert proc.killed
