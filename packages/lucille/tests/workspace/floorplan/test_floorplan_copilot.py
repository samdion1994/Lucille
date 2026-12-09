"""The served map's Ask bar on GitHub Copilot (``--engine copilot``)."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from lucille.workspace.floorplan import agents, serve
from lucille.workspace.floorplan.cli import main

#: A stand-in for the ``copilot`` CLI: what it prints depends on the question.
FAKE_COPILOT = """\
import json, sys
if "--version" in sys.argv:
    print("GitHub Copilot CLI 1.0.115")
    sys.exit(0)
args = dict(a[2:].split("=", 1) for a in sys.argv[1:] if a.startswith("--") and "=" in a)
question = args["prompt"].rsplit("Question: ", 1)[1]
def say(kind, data=None, **top):
    print(json.dumps({"type": kind, "data": data or {}, **top}), flush=True)
def end(code):
    say("result", sessionId="c1", exitCode=code)
    sys.exit(0)
if question == "fail":
    sys.stderr.write("Error: No authentication information found.")
    sys.stderr.flush()
    end(1)
if question == "quota":
    say("session.error", {"errorType": "quota", "message": "Out of premium requests"})
    end(1)
if question == "lost":
    say("session.error", {"errorType": "authentication", "message": "Sign in first"})
    sys.exit(1)
if question == "crash":
    sys.stderr.write("boom")
    sys.exit(3)
allowed = [a for a in sys.argv if a.startswith("--allow-tool=")][0]
wrapper = allowed[len("--allow-tool=shell("):-3]
say("assistant.turn_start", {"turnId": "0"})
say("session.error", {"errorType": "persistence", "message": "history not saved"})
say("tool.execution_start", {"toolCallId": "t1", "toolName": "bash",
    "arguments": {"command": wrapper + " find orders"}})
say("tool.execution_start", {"toolCallId": "t2", "toolName": "view",
    "arguments": {"path": "cbl/ORDMAIN.cbl"}})
say("assistant.message", {"messageId": "m1", "content": "", "toolRequests": []})
if question == "plain":
    say("assistant.message", {"messageId": "m2", "content": [{"text": "Just text."}]})
else:
    reply = json.dumps({"title": "T", "answer": question, "items": []})
    say("assistant.message", {"messageId": "m2", "content": "```json\\n" + reply + "\\n```"})
end(0)
"""


@pytest.fixture
def built(repo: Path) -> Path:
    assert main(["build", str(repo), "--no-progress"]) == 0
    return repo / ".lucille" / "floorplan"


@pytest.fixture
def copilot(built: Path, repo: Path, tmp_path: Path) -> serve.MapServer:
    if sys.platform == "win32":
        pytest.skip("the stand-in CLI is a Python script run by path")
    fake = tmp_path / "copilot.py"
    fake.write_text(FAKE_COPILOT)
    command = agents.find_cli("copilot", str(fake))
    return serve.MapServer(repo, built, command, "gpt-5", "copilot")


def _ask(state: serve.MapServer, body: dict[str, Any]) -> list[tuple[str, Any]]:
    sent: list[tuple[str, Any]] = []
    state.ask(body, lambda e, d: sent.append((e, d)) is None)
    return sent


def test_copilot_answers(copilot: serve.MapServer) -> None:
    assert copilot.version == "GitHub Copilot CLI 1.0.115"
    assert copilot.agent is not None
    assert (copilot.agent.id, copilot.agent.name) == ("copilot", "GitHub Copilot")
    settings = copilot.settings()
    assert settings["engine"] == settings["want"] == "copilot"
    assert '"agent":"copilot"' in copilot.page and "ui/60-copilot.js" in copilot.page
    sent = _ask(copilot, {"question": "what is ORD1?"})
    assert [e for e, _ in sent] == ["start", "progress", "progress", "answer"]
    assert sent[1][1]["text"] == 'Searching the map for "orders"'
    assert sent[2][1]["text"] == "Reading cbl/ORDMAIN.cbl"
    assert sent[3][1] == {
        "title": "T",
        "answer": "what is ORD1?",
        "items": [],
        "session": "c1",
    }
    plain = _ask(copilot, {"question": "plain"})[-1]
    assert plain[0] == "answer" and plain[1]["answer"] == "Just text."


def test_copilot_failures(copilot: serve.MapServer) -> None:
    assert _ask(copilot, {"question": "fail"})[-1] == (
        "failure",
        {
            "code": "not_logged_in",
            "message": "Error: No authentication information found.",
        },
    )
    assert _ask(copilot, {"question": "quota"})[-1] == (
        "failure",
        {"code": "rate_limited", "message": "Out of premium requests"},
    )
    assert _ask(copilot, {"question": "lost"})[-1] == (
        "failure",
        {"code": "not_logged_in", "message": "Sign in first"},
    )
    assert _ask(copilot, {"question": "crash"})[-1] == (
        "failure",
        {"code": "cli_error", "message": "boom"},
    )


def test_copilot_limits(copilot: serve.MapServer, built: Path) -> None:
    args = copilot.ask_args({"question": "q", "session": "c0"})
    out = str(built.resolve())
    for flag in (
        "--output-format=json",
        "--no-ask-user",
        "--no-custom-instructions",
        "--disable-builtin-mcps",
        "--disallow-temp-dir",
        "--deny-tool=write",
        "--deny-tool=url",
        "--deny-tool=memory",
        f"--deny-tool=read({out}/index.html)",
        f"--deny-tool=read({out}/.cache/**)",
        "--resume=c0",
        "--model=gpt-5",
    ):
        assert flag in args
    home = Path.home().as_posix().rstrip("/")
    for path in agents.SECRET_PATHS:
        assert f"--deny-tool=read({home}/{path})" in args
    allowed = [a for a in args if a.startswith("--allow-tool=")]
    assert allowed == [
        "--allow-tool=shell(.lucille/floorplan/.cache/floorplan-query:*)"
    ]
    assert not any("allow-all" in a or "yolo" in a for a in args)
    prompt = next(a for a in args if a.startswith("--prompt="))
    assert ".lucille/floorplan/.cache/floorplan-query overview" in prompt
    assert '"followups"' in prompt and prompt.endswith("Question: q")
    flow = copilot.ask_args({"question": "q", "mode": "flow", "session": "c0"})
    assert not any(a.startswith("--resume") for a in flow)
    assert '"steps"' in next(a for a in flow if a.startswith("--prompt="))


@pytest.mark.skipif(os.name == "nt", reason="the wrapper is a POSIX shell script")
def test_copilot_query_wrapper(copilot: serve.MapServer, built: Path) -> None:
    wrapper = built / ".cache" / agents.WRAPPER
    assert os.access(wrapper, os.X_OK)
    done = subprocess.run(
        [str(wrapper), "find", "ordmain"],
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout)[0]["id"] == "f:cbl/ORDMAIN.cbl"


def test_pick_engine(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    claude, copilot = tmp_path / "claude", tmp_path / "copilot"
    claude.write_text("")
    copilot.write_text("")
    monkeypatch.setattr(shutil, "which", lambda name: None)
    monkeypatch.setattr(agents.Path, "home", lambda: tmp_path / "home")
    for name in ("FLOORPLAN_CLAUDE", "FLOORPLAN_COPILOT"):
        monkeypatch.delenv(name, raising=False)
    assert agents.pick_engine("auto") == ("claude", None)
    assert agents.pick_engine("auto", copilot=str(copilot)) == (
        "copilot",
        [str(copilot)],
    )
    assert agents.pick_engine("auto", str(claude), str(copilot))[0] == "claude"
    monkeypatch.setattr(shutil, "which", lambda name: str(claude))
    assert agents.pick_engine("auto", copilot=str(copilot))[0] == "copilot"
    assert agents.lucille_command() == [str(claude)]
    monkeypatch.setattr(shutil, "which", lambda name: None)
    assert agents.lucille_command() == [sys.executable, "-P", "-m", "lucille"]
    monkeypatch.setenv("FLOORPLAN_COPILOT", str(copilot))
    assert agents.pick_engine("copilot") == ("copilot", [str(copilot)])
    assert agents.pick_engine("claude") == ("claude", None)


def test_describe_copilot(repo: Path) -> None:
    assert agents.describe_copilot("grep", {"pattern": "X"}, repo) == (
        'Searching code for "X"'
    )
    assert agents.describe_copilot("glob", {"pattern": "*.cbl"}, repo) == (
        "Listing *.cbl"
    )
    assert agents.describe_copilot("shell", {"command": "ls"}, repo) == (
        "Running a command"
    )
    assert agents.describe_copilot("task", {}, repo) == "task"
    assert agents.fail_code("You have exceeded your quota") == "rate_limited"


def test_no_copilot(built: Path, repo: Path) -> None:
    state = serve.MapServer(repo, built, None, None, "copilot")
    sent = _ask(state, {"question": "q"})
    assert sent == [
        (
            "failure",
            {"code": "cli_missing", "message": "The GitHub Copilot CLI was not found."},
        )
    ]
    assert state.settings()["engine"] is None
    assert state.settings()["want"] == "copilot"


def test_serve_command_engine(
    built: Path,
    repo: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def fake_serve(state: serve.MapServer, port: int, browse: bool, ready: Any) -> None:
        assert state.engine == "copilot" and not browse
        ready("http://127.0.0.1:1")

    monkeypatch.setattr(serve, "serve", fake_serve)
    monkeypatch.setattr(shutil, "which", lambda name: None)
    monkeypatch.setattr(agents.Path, "home", lambda: tmp_path / "home")
    monkeypatch.delenv("FLOORPLAN_COPILOT", raising=False)
    assert main(["serve", str(repo), "--engine", "copilot", "--no-open"]) == 0
    assert "GitHub Copilot CLI not found" in capsys.readouterr().out
    fake = tmp_path / "copilot.py"
    fake.write_text(FAKE_COPILOT)
    args = ["serve", str(repo), "--engine", "copilot", "--copilot", str(fake)]
    assert main([*args, "--no-open"]) == 0
    assert "asking via the GitHub Copilot CLI" in capsys.readouterr().out


def test_write_batch_falls_back_to_utf8_with_chcp(tmp_path: Path) -> None:
    """Off Windows there is no ``oem`` codec, the same path a name the OEM
    code page cannot spell takes (#412): a UTF-8 file that switches cmd to
    code page 65001 around the command and back, keeping its exit code."""
    target = tmp_path / "q.cmd"
    command = '@lu floorplan query "C:\\Users\\Jos\u00e9\\\u5730\u56f3" %*'
    agents.write_batch(target, command + "\r\n")
    data = target.read_bytes()
    lines = data.decode("utf-8").split("\r\n")
    assert lines[1:] == [
        "@chcp 65001 >nul",
        command,
        "@set ZL_RC=%ERRORLEVEL%",
        "@chcp %ZL_CP% >nul",
        "@exit /b %ZL_RC%",
        "",
    ]
    assert lines[0].startswith("@for /f ") and "ZL_CP" in lines[0]
    assert b"\r\r\n" not in data


def test_secret_paths_in_claude_rule_form(monkeypatch: pytest.MonkeyPatch) -> None:
    """Claude Code reads ``//`` as an absolute path and ``/c/...`` as drive C;
    ``/C:/Users/...`` would be project-relative and protect nothing."""
    from pathlib import PurePosixPath, PureWindowsPath

    monkeypatch.setattr(agents.Path, "home", lambda: PureWindowsPath(r"C:\Users\me"))
    assert agents.secret_paths(claude_rule=True)[0] == "//c/Users/me/.ssh/**"
    assert agents.secret_paths()[0] == "C:/Users/me/.ssh/**"
    monkeypatch.setattr(agents.Path, "home", lambda: PurePosixPath("/home/me"))
    assert agents.secret_paths(claude_rule=True)[0] == "//home/me/.ssh/**"
    assert agents.secret_paths()[0] == "/home/me/.ssh/**"
