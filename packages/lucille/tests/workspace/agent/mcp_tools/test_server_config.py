"""MCP tools: the server's config, cancellation and dynamic CALL candidates."""

from __future__ import annotations

import subprocess
import sys
import threading
import time
import tomllib
from pathlib import Path

import pytest

from lucille.cobol.api import (
    DynamicCallAnalyzer,
    ProjectConfig,
)
from lucille.workspace.agent import (
    Cancelled,
    CobolTools,
    ToolError,
    Workspace,
)
from lucille.workspace.agent.tools import maintenance
from tests.cobol._builders import FAIL_FAST, parse


def test_check_changes_does_not_search_a_refused_directory_issue_102(
    tree: Path,
) -> None:
    workspace = Workspace(tree)
    assert workspace.refused_copybook_dirs  # the guard refused .hidden
    report = CobolTools(workspace).check_changes(files=["P.cbl"], report_all=True)
    text = str(report["answer"]["findings"])
    # Before the fix the child read lucille.toml, expanded SECRET from the
    # refused directory and found nothing to report.
    assert "SECRET" in text, report


def test_check_changes_follows_the_servers_no_config_issue_102(tree: Path) -> None:
    # `lu mcp --no-config`: an empty fixed config, never the root's file.
    # Outside the root, so the child's fallback (folders under --root that
    # hold copybooks) cannot find it either.
    allowed = tree.parent / "shared"
    allowed.mkdir()
    (tree / "lucille.toml").write_text(
        f'[cobol.project]\ncopybook_path = ["{allowed.as_posix()}"]\n'
    )
    (tree.parent / ".hidden" / "SECRET.cpy").rename(allowed / "SECRET.cpy")
    with_file = CobolTools(Workspace(tree)).check_changes(
        files=["P.cbl"], report_all=True
    )
    without = CobolTools(Workspace(tree, ProjectConfig())).check_changes(
        files=["P.cbl"], report_all=True
    )
    assert "SECRET" not in str(with_file["answer"]["findings"])
    assert "SECRET" in str(without["answer"]["findings"])


def test_unused_code_runs_with_the_servers_config_issue_102(tree: Path) -> None:
    calls: list[list[str]] = []
    tools = CobolTools(Workspace(tree))
    real = tools._run_child

    def spy(argv: list[str], flags: list[str], **kw: bool) -> tuple[int, str, str]:
        config = Path(flags[1]).read_text()
        calls.append([*flags, *argv, config])
        return real(argv, flags, **kw)

    tools._run_child = spy  # type: ignore[method-assign]
    tools.unused_code()
    tools.ask("What does widening S-FIELD touch?")
    assert len(calls) == 2
    for call in calls:
        assert call[0] == "--config"
        assert ".hidden" not in call[-1]  # the refused directory is gone
        assert not call[1].startswith(str(tree))  # never a file in the root


def test_callee_and_proc_dirs_outside_the_root_are_dropped_issue_102(
    tree: Path, tmp_path: Path
) -> None:
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    (tree / "sub").mkdir()
    config = ProjectConfig(
        callee_path=(str(outside), str(tree / "sub")),
        proc_path=(str(outside),),
    )
    text = CobolTools(Workspace(tree, config))._effective_config()
    # Read back as TOML: on Windows the file spells each backslash of a path
    # as `\\`, so a search of the raw text could not find the path at all.
    project = tomllib.loads(text)["cobol"]["project"]
    assert project["callee_path"] == [str(tree / "sub")]
    assert "proc_path" not in project


def test_dropped_dirs_are_named_in_a_caveat_issue_102(
    tree: Path, tmp_path: Path
) -> None:
    outside = tmp_path / "proclib"
    outside.mkdir()
    workspace = Workspace(tree, ProjectConfig(proc_path=(str(outside),)))
    report = CobolTools(workspace).unused_code()
    # Each detail, not str() of the list: its repr doubles a backslash.
    assert any(str(outside) in c["detail"] for c in report["caveats"]), report


def test_an_unwritable_config_value_is_a_tool_error_issue_102(tree: Path) -> None:
    import datetime

    from lucille.workspace.agent import ToolError

    config = ProjectConfig(tools={"analyzer": {"since": datetime.date(2024, 1, 1)}})
    with pytest.raises(ToolError, match="cannot be passed on"):
        CobolTools(Workspace(tree, config))._effective_config()


# #160: a cancelled ``check_changes`` / ``unused_code`` / ``ask`` stops its
# child ``lu cobol`` run and gives the workspace lock back at once.

#: A child that would hold the lock for half a minute if nobody stopped it.
SLEEPER = [sys.executable, "-c", "import time; time.sleep(30)"]


@pytest.fixture
def sleeper(monkeypatch: pytest.MonkeyPatch) -> list[subprocess.Popen[str]]:
    """Every child ``lu cobol`` is the sleeper; their ``Popen`` objects
    are collected. Other processes (``taskkill``) start as they are."""
    procs: list[subprocess.Popen[str]] = []
    real_popen = maintenance.subprocess.Popen

    def popen(cmd: list[str], **kwargs: object) -> object:
        if "lucille.cobol" not in cmd:
            return real_popen(cmd, **kwargs)  # type: ignore[call-overload]
        proc = real_popen(SLEEPER, **kwargs)  # type: ignore[call-overload]
        procs.append(proc)
        return proc

    monkeypatch.setattr(maintenance.subprocess, "Popen", popen)
    return procs


def _stopped(proc: subprocess.Popen[str]) -> bool:
    # Ask the Popen, not psutil about its pid: once the child is reaped the
    # OS may give that pid to an unrelated process (#491), and the Popen's
    # own handle and exit status cannot be fooled by that.
    return proc.poll() is not None


def test_cancel_stops_the_child_and_frees_the_lock_issue_160(
    workspace: Workspace, sleeper: list[subprocess.Popen[str]]
) -> None:
    tools = CobolTools(workspace)
    cancel = threading.Event()
    raised: list[BaseException] = []

    def call() -> None:
        with workspace.lock:  # what the server's off_loop does
            workspace.cancel = cancel
            try:
                tools.unused_code()
            except BaseException as exc:  # noqa: BLE001 -- recorded for the assert
                raised.append(exc)
            finally:
                workspace.cancel = None

    worker = threading.Thread(target=call)
    started = time.monotonic()
    worker.start()
    while not sleeper and time.monotonic() - started < 10:
        time.sleep(0.05)
    assert sleeper, "the child never started"
    cancel.set()
    assert workspace.lock.acquire(timeout=10)
    freed = time.monotonic() - started
    workspace.lock.release()
    worker.join(timeout=10)
    assert freed < 15  # the sleeper alone would hold it for 30 s
    assert len(raised) == 1 and isinstance(raised[0], Cancelled)
    assert len(sleeper) == 1 and _stopped(sleeper[0])


def test_overall_timeout_still_applies_issue_160(
    workspace: Workspace,
    sleeper: list[subprocess.Popen[str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(maintenance, "COMMAND_TIMEOUT", 1)
    started = time.monotonic()
    with pytest.raises(ToolError, match="ran past 1s"):
        CobolTools(workspace).unused_code()
    assert time.monotonic() - started < 15
    assert len(sleeper) == 1 and _stopped(sleeper[0])


# -- #793: hex VALUE literals ------------------------------------------------

HEX = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. HEXCALL.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 HV PIC X(4) VALUE X'C1C2C3C4'.
       01 HEXD.
          05 FILLER PIC X(4) VALUE X'C1C2C3C4'.
       01 HEXT REDEFINES HEXD.
          05 HP PIC X(4).
       01 OK-NAME PIC X(8) VALUE 'PGMOK'.
       PROCEDURE DIVISION.
           CALL HV.
           CALL HP.
           CALL OK-NAME.
           GOBACK.
"""


def _dynamic_calls(source: str) -> dict:
    result = parse(source, recovery=FAIL_FAST)
    assert result.errors == []
    DynamicCallAnalyzer().analyze(result.ast)
    return {
        c.called_program: c
        for c in result.ast.find_all_by_type("CallStatement")
        if c.is_dynamic
    }


def test_hex_value_is_no_candidate_and_incomplete_issue_793():
    calls = _dynamic_calls(HEX)
    for name in ("HV", "HP"):
        call = calls[name]
        assert not (call.get_metadata("possible_values") or [])
        assert call.get_metadata("possible_values_incomplete") is True
    assert calls["OK-NAME"].get_metadata("possible_values_incomplete") is not True
