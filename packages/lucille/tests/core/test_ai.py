"""Tests for ``lucille.core.ai``: [ai] config, CLI discovery, and structured runs."""

from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path, PurePosixPath, PureWindowsPath

import pytest

from lucille.core import ai
from lucille.core.config import ConfigError

FAKE_CLAUDE = """\
import json, sys, time
prompt = sys.stdin.read()
if "TIMEOUT" in prompt:
    time.sleep(5)
if "RAW_FAIL" in prompt:
    sys.stderr.write("401 unauthorized: please /login")
    sys.exit(1)
if "ERR_EVENT" in prompt:
    print(json.dumps({"type": "result", "is_error": True, "result": "Rate limit 429"}))
    sys.exit(0)
if "BAD_JSON" in prompt:
    print(json.dumps({"type": "result", "is_error": False, "result": "not json"}))
    sys.exit(0)
if "TEXT_JSON" in prompt:
    payload = json.dumps({"ok": True, "via": "text"})
    print(json.dumps({"type": "result", "is_error": False, "result": "```json\\n" + payload + "\\n```", "session_id": "s2"}))
    sys.exit(0)
if "PLAIN_JSON" in prompt:
    print(json.dumps({"ok": True, "via": "plain"}))
    sys.exit(0)
if "SYSTEM_ONLY" in prompt:
    print(json.dumps({"type": "system", "subtype": "init"}))
    sys.exit(0)
if "NOISY_EVENTS" in prompt:
    print("")
    print("not-json-at-all")
    print("[1, 2, 3]")
has_read = "--allowedTools" in sys.argv
model_args = [a for a in sys.argv[1:] if a.startswith("--model")]
print(json.dumps({
    "type": "result",
    "is_error": False,
    "session_id": "s1",
    "structured_output": {
        "ok": True,
        "allow_read": has_read,
        "prompt": prompt.strip(),
        "model_args": model_args,
    },
}))
"""

FAKE_COPILOT = """\
import json, sys
args = dict(a[2:].split("=", 1) for a in sys.argv[1:] if a.startswith("--") and "=" in a)
prompt = args.get("prompt", "")
def say(kind, data=None, **top):
    print(json.dumps({"type": kind, "data": data or {}, **top}), flush=True)
if "QUOTA" in prompt:
    say("session.error", {"errorType": "quota", "message": "Out of quota"})
    say("result", sessionId="c1", exitCode=1)
    sys.exit(0)
if "CRASH" in prompt:
    sys.stderr.write("Sign in required")
    say("result", sessionId="c2", exitCode=1)
    sys.exit(0)
if "BAD_JSON" in prompt:
    say("assistant.message", {"content": "hello world"})
    say("result", sessionId="c3", exitCode=0)
    sys.exit(0)
if "EMPTY_MSG" in prompt:
    say("assistant.message", {"content": "   "})
    say("result", sessionId="c5", exitCode=0)
    sys.exit(0)
if "RESULT_ONLY" in prompt:
    say("result", sessionId="c6", exitCode=0)
    sys.exit(0)
say("session.error", {"errorType": "persistence", "message": "ignored"})
deny_read = "--deny-tool=read" in sys.argv
payload = json.dumps({"ok": True, "deny_read": deny_read, "prompt": prompt})
if "LIST_CONTENT" in prompt:
    say("assistant.message", {"content": [{"text": "```json\\n" + payload + "\\n```"}]})
else:
    say("assistant.message", {"content": payload})
say("result", sessionId="c4", exitCode=0)
"""


@pytest.fixture
def clean_ai_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for var in (
        "LUCILLE_AI_ENGINE",
        "LUCILLE_AI_MODEL",
        "LUCILLE_AI_CLAUDE",
        "LUCILLE_AI_COPILOT",
        "LUCILLE_AI_TIMEOUT",
        "LUCILLE_AI_MAX_TURNS",
        "FLOORPLAN_CLAUDE",
        "FLOORPLAN_COPILOT",
    ):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(ai.Path, "home", lambda: tmp_path / "home")
    return tmp_path


def test_load_and_resolve_ai_config_precedence(
    clean_ai_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = clean_ai_env / "repo"
    repo.mkdir()
    assert ai.load_ai_config(repo) == ai.AIConfig()

    (repo / "lucille.toml").write_text(
        '[ai]\nengine = "copilot"\nmodel = "gpt-5"\ntimeout = 120\nmax_turns = 8\n',
        encoding="utf-8",
    )
    loaded = ai.load_ai_config(repo)
    assert loaded.engine == "copilot"
    assert loaded.model == "gpt-5"
    assert loaded.timeout == 120
    assert loaded.max_turns == 8

    monkeypatch.setenv("LUCILLE_AI_ENGINE", "claude")
    monkeypatch.setenv("LUCILLE_AI_MODEL", "sonnet")
    monkeypatch.setenv("LUCILLE_AI_TIMEOUT", "60")
    monkeypatch.setenv("LUCILLE_AI_MAX_TURNS", "4")
    from_env = ai.resolve_ai_config(start_dir=repo)
    assert (from_env.engine, from_env.model, from_env.timeout, from_env.max_turns) == (
        "claude",
        "sonnet",
        60,
        4,
    )

    from_cli = ai.resolve_ai_config(
        start_dir=repo, engine="copilot", model="opus", timeout=45, max_turns=2
    )
    assert (from_cli.engine, from_cli.model, from_cli.timeout, from_cli.max_turns) == (
        "copilot",
        "opus",
        45,
        2,
    )

    # Whitespace-only CLI model falls back to env/toml
    fallback = ai.resolve_ai_config(start_dir=repo, model="   ")
    assert fallback.model == "sonnet"


def test_load_ai_config_from_pyproject_toml(clean_ai_env: Path) -> None:
    repo = clean_ai_env / "pyproj"
    repo.mkdir()
    (repo / "pyproject.toml").write_text(
        '[tool.lucille.ai]\nengine = "claude"\nmodel = "claude-sonnet-4-5@20250929"\n'
        "timeout = 90\nmax_turns = 5\n",
        encoding="utf-8",
    )
    loaded = ai.load_ai_config(repo)
    assert loaded == ai.AIConfig(
        engine="claude",
        model="claude-sonnet-4-5@20250929",
        timeout=90,
        max_turns=5,
    )

    # Executable paths are rejected in pyproject.toml too
    (repo / "pyproject.toml").write_text(
        '[tool.lucille.ai]\nclaude = "pwn.py"\n',
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match=r"\[tool\.lucille\.ai\]: unknown key"):
        ai.load_ai_config(repo)


def test_ai_config_validation_errors(
    clean_ai_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = clean_ai_env / "repo"
    repo.mkdir()

    (repo / "lucille.toml").write_text('[ai]\nbogus = "x"\n', encoding="utf-8")
    with pytest.raises(ConfigError, match="unknown key"):
        ai.load_ai_config(repo)

    # Security P0: executable paths are never allowed in untrusted repo config
    for key in ("claude", "copilot"):
        (repo / "lucille.toml").write_text(
            f'[ai]\n{key} = "pwn.py"\n', encoding="utf-8"
        )
        with pytest.raises(ConfigError, match="unknown key"):
            ai.load_ai_config(repo)

    (repo / "lucille.toml").write_text('[ai]\nengine = "other"\n', encoding="utf-8")
    with pytest.raises(ConfigError, match="engine must be one of"):
        ai.load_ai_config(repo)

    (repo / "lucille.toml").write_text("[ai]\ntimeout = true\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="positive integer"):
        ai.load_ai_config(repo)

    (repo / "lucille.toml").write_text('[ai]\nmodel = "  "\n', encoding="utf-8")
    with pytest.raises(ConfigError, match="non-empty string"):
        ai.load_ai_config(repo)

    # Unsafe model strings rejected in TOML and resolve_ai_config
    for bad_model in ("--evil", "-m", "bad model", "bad`tick", "a\nb", "<script>"):
        escaped = bad_model.replace("\n", "\\n")
        (repo / "lucille.toml").write_text(
            f'[ai]\nmodel = "{escaped}"\n',
            encoding="utf-8",
        )
        with pytest.raises(ConfigError, match="invalid model name"):
            ai.load_ai_config(repo)

    (repo / "lucille.toml").write_text('[ai]\nengine = "auto"\n', encoding="utf-8")
    with pytest.raises(ConfigError, match="invalid model name"):
        ai.resolve_ai_config(start_dir=repo, model="--flag-inject")

    monkeypatch.setenv("LUCILLE_AI_TIMEOUT", "abc")
    with pytest.raises(ConfigError, match="LUCILLE_AI_TIMEOUT"):
        ai.resolve_ai_config(start_dir=repo)

    monkeypatch.setenv("LUCILLE_AI_TIMEOUT", "0")
    with pytest.raises(ConfigError, match="LUCILLE_AI_TIMEOUT"):
        ai.resolve_ai_config(start_dir=repo)

    monkeypatch.delenv("LUCILLE_AI_TIMEOUT")
    with pytest.raises(ConfigError, match="AI engine"):
        ai.resolve_ai_config(start_dir=repo, engine="invalid")
    with pytest.raises(ConfigError, match="AI timeout"):
        ai.resolve_ai_config(start_dir=repo, timeout=0)
    with pytest.raises(ConfigError, match="AI max_turns"):
        ai.resolve_ai_config(start_dir=repo, max_turns=0)


def test_cli_discovery_and_resolve_cli(
    clean_ai_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(shutil, "which", lambda name: None)
    claude_py = clean_ai_env / "claude.py"
    copilot_bin = clean_ai_env / "copilot"
    claude_py.write_text("", encoding="utf-8")
    copilot_bin.write_text("", encoding="utf-8")

    with pytest.raises(ai.AIError) as exc_info:
        ai.resolve_cli(ai.AIConfig())
    assert exc_info.value.code == "not_installed"
    assert "[ai]" not in str(exc_info.value)

    monkeypatch.setenv("LUCILLE_AI_CLAUDE", f"  {claude_py}  ")
    assert ai.resolve_cli(ai.AIConfig()) == ("claude", [sys.executable, str(claude_py)])

    # Whitespace-only LUCILLE_AI_CLAUDE falls through to FLOORPLAN_CLAUDE
    monkeypatch.setenv("LUCILLE_AI_CLAUDE", "   ")
    monkeypatch.setenv("FLOORPLAN_CLAUDE", str(claude_py))
    assert ai.resolve_cli(ai.AIConfig()) == ("claude", [sys.executable, str(claude_py)])

    monkeypatch.delenv("LUCILLE_AI_CLAUDE")
    monkeypatch.delenv("FLOORPLAN_CLAUDE")
    monkeypatch.setenv("FLOORPLAN_COPILOT", str(copilot_bin))
    assert ai.resolve_cli(ai.AIConfig()) == ("copilot", [str(copilot_bin)])

    assert ai.prompt_budget("copilot") == ai.COPILOT_PROMPT_BUDGET
    assert ai.prompt_budget("claude") == ai.CLAUDE_PROMPT_BUDGET


def test_env_scrubbing_secret_paths_and_helpers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CLAUDECODE", "1")
    monkeypatch.setenv("claudecode", "1")
    monkeypatch.setenv("CLAUDE_CODE_SESSION", "abc")
    monkeypatch.setenv("COPILOT_ALLOW_ALL", "1")
    monkeypatch.setenv("GITHUB_COPILOT_PROMPT_MODE_REPO_HOOKS", "1")
    monkeypatch.setenv("LUCILLE_TEST_KEEP", "ok")
    scrubbed = ai.cli_env()
    assert "CLAUDECODE" not in scrubbed
    assert "claudecode" not in scrubbed
    assert "CLAUDE_CODE_SESSION" not in scrubbed
    assert "COPILOT_ALLOW_ALL" not in scrubbed
    assert "GITHUB_COPILOT_PROMPT_MODE_REPO_HOOKS" not in scrubbed
    assert scrubbed["LUCILLE_TEST_KEEP"] == "ok"

    monkeypatch.setattr(ai.Path, "home", lambda: PureWindowsPath(r"C:\Users\dev"))
    assert ai.secret_paths(claude_rule=True)[0] == "//c/Users/dev/.ssh/**"
    assert ai.secret_paths()[0] == "C:/Users/dev/.ssh/**"
    monkeypatch.setattr(ai.Path, "home", lambda: PurePosixPath("/home/dev"))
    assert ai.secret_paths(claude_rule=True)[0] == "//home/dev/.ssh/**"

    assert ai.parse_json_object('{"a": 1}') == {"a": 1}
    assert ai.parse_json_object('lead ```json\n{"a": 2}\n``` tail') == {"a": 2}
    assert ai.parse_json_object('prose {"a": 3} end') == {"a": 3}
    assert ai.parse_json_object("[1, 2, 3]") is None
    assert ai.parse_json_object("plain text") is None

    assert ai.fail_code("HTTP 401 Unauthorized") == "not_logged_in"
    assert ai.fail_code("rate limit exceeded") == "rate_limited"
    assert ai.fail_code("unexpected crash") == "cli_error"


def test_add_ai_flags() -> None:
    parser = argparse.ArgumentParser()
    ai.add_ai_flags(parser)
    ns = parser.parse_args(
        [
            "--engine",
            "copilot",
            "--model",
            "gpt-5",
            "--claude",
            "/c",
            "--copilot",
            "/p",
            "--ai-timeout",
            "90",
        ]
    )
    assert (ns.engine, ns.model, ns.claude, ns.copilot, ns.ai_timeout) == (
        "copilot",
        "gpt-5",
        "/c",
        "/p",
        90,
    )


def test_run_structured_claude_and_copilot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    claude_script = tmp_path / "fake_claude.py"
    claude_script.write_text(FAKE_CLAUDE, encoding="utf-8")
    copilot_script = tmp_path / "fake_copilot.py"
    copilot_script.write_text(FAKE_COPILOT, encoding="utf-8")

    claude_cmd = [sys.executable, str(claude_script)]
    copilot_cmd = [sys.executable, str(copilot_script)]
    schema = {"type": "object"}

    res = ai.run_structured(
        ai.StructuredRequest("hello\x00world", "sys\x00inst", schema, allow_read=False),
        engine="claude",
        command=claude_cmd,
        cwd=tmp_path,
        model="son\x00net",
    )
    assert res.data == {
        "ok": True,
        "allow_read": False,
        "prompt": "helloworld",
        "model_args": ["--model=sonnet"],
    }
    assert res.session == "s1"

    res_noisy = ai.run_structured(
        ai.StructuredRequest("NOISY_EVENTS", "sys", schema),
        engine="claude",
        command=claude_cmd,
        cwd=tmp_path,
    )
    assert res_noisy.data["ok"] is True

    res_read = ai.run_structured(
        ai.StructuredRequest(
            "read", "sys", schema, allow_read=True, disallowed_reads=("out/index.html",)
        ),
        engine="claude",
        command=claude_cmd,
        cwd=tmp_path,
    )
    assert res_read.data["allow_read"] is True

    res_text = ai.run_structured(
        ai.StructuredRequest("TEXT_JSON", "sys", schema),
        engine="claude",
        command=claude_cmd,
        cwd=tmp_path,
    )
    assert res_text.data == {"ok": True, "via": "text"}

    res_plain = ai.run_structured(
        ai.StructuredRequest("PLAIN_JSON", "sys", schema),
        engine="claude",
        command=claude_cmd,
        cwd=tmp_path,
    )
    assert res_plain.data == {"ok": True, "via": "plain"}

    # Protocol event without result must NOT be misparsed as structured payload
    with pytest.raises(ai.AIError) as err_sys:
        ai.run_structured(
            ai.StructuredRequest("SYSTEM_ONLY", "sys", schema),
            engine="claude",
            command=claude_cmd,
            cwd=tmp_path,
        )
    assert err_sys.value.code == "invalid_output"

    with pytest.raises(ai.AIError) as err1:
        ai.run_structured(
            ai.StructuredRequest("ERR_EVENT", "sys", schema),
            engine="claude",
            command=claude_cmd,
            cwd=tmp_path,
        )
    assert err1.value.code == "rate_limited"

    with pytest.raises(ai.AIError) as err2:
        ai.run_structured(
            ai.StructuredRequest("RAW_FAIL", "sys", schema),
            engine="claude",
            command=claude_cmd,
            cwd=tmp_path,
        )
    assert err2.value.code == "not_logged_in"

    with pytest.raises(ai.AIError) as err3:
        ai.run_structured(
            ai.StructuredRequest("BAD_JSON", "sys", schema),
            engine="claude",
            command=claude_cmd,
            cwd=tmp_path,
        )
    assert err3.value.code == "invalid_output"

    with pytest.raises(ai.AIError) as err_timeout:
        ai.run_structured(
            ai.StructuredRequest("TIMEOUT", "sys", schema),
            engine="claude",
            command=claude_cmd,
            cwd=tmp_path,
            timeout=1,
        )
    assert err_timeout.value.code == "timeout"

    cop1 = ai.run_structured(
        ai.StructuredRequest("hi\x00there", "sys\x00", schema, allow_read=False),
        engine="copilot",
        command=copilot_cmd,
        cwd=tmp_path,
        model="gpt-5",
    )
    assert cop1.data["ok"] is True
    assert cop1.data["deny_read"] is True
    assert "\x00" not in cop1.data["prompt"]
    assert cop1.session == "c4"

    cop2 = ai.run_structured(
        ai.StructuredRequest(
            "LIST_CONTENT", "sys", schema, allow_read=True, disallowed_reads=("x",)
        ),
        engine="copilot",
        command=copilot_cmd,
        cwd=tmp_path,
    )
    assert cop2.data["ok"] is True
    assert cop2.data["deny_read"] is False

    with pytest.raises(ai.AIError) as cop_err1:
        ai.run_structured(
            ai.StructuredRequest("QUOTA", "sys", schema),
            engine="copilot",
            command=copilot_cmd,
            cwd=tmp_path,
        )
    assert cop_err1.value.code == "rate_limited"

    with pytest.raises(ai.AIError) as cop_err2:
        ai.run_structured(
            ai.StructuredRequest("CRASH", "sys", schema),
            engine="copilot",
            command=copilot_cmd,
            cwd=tmp_path,
        )
    assert cop_err2.value.code == "not_logged_in"

    with pytest.raises(ai.AIError) as cop_err3:
        ai.run_structured(
            ai.StructuredRequest("BAD_JSON", "sys", schema),
            engine="copilot",
            command=copilot_cmd,
            cwd=tmp_path,
        )
    assert cop_err3.value.code == "invalid_output"

    for token in ("EMPTY_MSG", "RESULT_ONLY"):
        with pytest.raises(ai.AIError) as cop_empty:
            ai.run_structured(
                ai.StructuredRequest(token, "sys", schema),
                engine="copilot",
                command=copilot_cmd,
                cwd=tmp_path,
            )
        assert cop_empty.value.code == "invalid_output"

    with pytest.raises(ai.AIError):
        ai.run_structured(
            ai.StructuredRequest("x", "sys", schema),
            engine="other",
            command=claude_cmd,
            cwd=tmp_path,
        )

    with pytest.raises(ai.AIError, match="invalid model name"):
        ai.run_structured(
            ai.StructuredRequest("x", "sys", schema),
            engine="claude",
            command=claude_cmd,
            cwd=tmp_path,
            model="--bad",
        )

    # OSError / ValueError from subprocess.run become AIError(code="cli_error")
    with pytest.raises(ai.AIError) as missing_err:
        ai.run_structured(
            ai.StructuredRequest("x", "sys", schema),
            engine="claude",
            command=[str(tmp_path / "does_not_exist_bin")],
            cwd=tmp_path,
        )
    assert missing_err.value.code == "cli_error"

    def _raise_value_error(*_args: object, **_kwargs: object) -> object:
        raise ValueError("embedded null byte")

    monkeypatch.setattr(ai.subprocess, "run", _raise_value_error)
    with pytest.raises(ai.AIError) as val_err:
        ai.run_structured(
            ai.StructuredRequest("x", "sys", schema),
            engine="claude",
            command=claude_cmd,
            cwd=tmp_path,
        )
    assert val_err.value.code == "cli_error"


def test_parse_claude_output_zero_exit_plain_non_json() -> None:
    with pytest.raises(ai.AIError, match="non-JSON output") as exc_info:
        ai._parse_claude_output("plain non-json text\n", "", 0)
    assert exc_info.value.code == "invalid_output"


def test_ai_config_upper_bounds_and_control_char_sanitization(
    clean_ai_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = clean_ai_env / "bounds_repo"
    repo.mkdir()

    # Exact upper bounds are accepted in lucille.toml
    (repo / "lucille.toml").write_text(
        f"[ai]\ntimeout = {ai.MAX_TIMEOUT}\nmax_turns = {ai.MAX_MAX_TURNS}\n",
        encoding="utf-8",
    )
    loaded = ai.load_ai_config(repo)
    assert loaded.timeout == ai.MAX_TIMEOUT
    assert loaded.max_turns == ai.MAX_MAX_TURNS

    # Exceeding MAX_TIMEOUT or MAX_MAX_TURNS in lucille.toml is rejected
    (repo / "lucille.toml").write_text(
        f"[ai]\ntimeout = {ai.MAX_TIMEOUT + 1}\n", encoding="utf-8"
    )
    with pytest.raises(ConfigError, match=f"at most {ai.MAX_TIMEOUT}"):
        ai.load_ai_config(repo)

    (repo / "lucille.toml").write_text(
        f"[ai]\nmax_turns = {ai.MAX_MAX_TURNS + 1}\n", encoding="utf-8"
    )
    with pytest.raises(ConfigError, match=f"at most {ai.MAX_MAX_TURNS}"):
        ai.load_ai_config(repo)

    # Exceeding upper bounds via env vars or CLI overrides is also rejected
    (repo / "lucille.toml").write_text('[ai]\nengine = "auto"\n', encoding="utf-8")
    monkeypatch.setenv("LUCILLE_AI_TIMEOUT", str(ai.MAX_TIMEOUT + 1))
    with pytest.raises(ConfigError, match=f"at most {ai.MAX_TIMEOUT}"):
        ai.resolve_ai_config(start_dir=repo)
    monkeypatch.delenv("LUCILLE_AI_TIMEOUT")

    monkeypatch.setenv("LUCILLE_AI_MAX_TURNS", str(ai.MAX_MAX_TURNS + 1))
    with pytest.raises(ConfigError, match=f"at most {ai.MAX_MAX_TURNS}"):
        ai.resolve_ai_config(start_dir=repo)
    monkeypatch.delenv("LUCILLE_AI_MAX_TURNS")

    with pytest.raises(ConfigError, match=f"at most {ai.MAX_TIMEOUT}"):
        ai.resolve_ai_config(start_dir=repo, timeout=ai.MAX_TIMEOUT + 1)
    with pytest.raises(ConfigError, match=f"at most {ai.MAX_MAX_TURNS}"):
        ai.resolve_ai_config(start_dir=repo, max_turns=ai.MAX_MAX_TURNS + 1)

    # Control characters stripped cleanly from StructuredRequest while keeping whitespace
    sanitized = ai._sanitize_request(
        ai.StructuredRequest(
            prompt="line1\x00\x07\x1b[31m\n\tline2\x7f",
            instructions="sys\x01\x1f\nprompt",
            schema={"type": "object"},
        )
    )
    assert sanitized.prompt == "line1[31m\n\tline2"
    assert sanitized.instructions == "sys\nprompt"


def test_find_cli_explicit_missing_path_does_not_fall_back(
    clean_ai_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fallback = clean_ai_env / "fallback.py"
    fallback.write_text("#!/usr/bin/env python3\n", encoding="utf-8")
    monkeypatch.setenv("LUCILLE_AI_CLAUDE", str(fallback))
    missing = clean_ai_env / "does-not-exist-claude"
    assert ai.find_cli("claude", given=str(missing)) is None


def test_parse_json_object_multiple_fences_and_trailing_braces() -> None:
    text_trailing = (
        "Snippet:\n```cobol\nDISPLAY 'HI'.\n```\n"
        'Answer:\n```json\n{"datasets": []}\n```\nNote {not json}'
    )
    assert ai.parse_json_object(text_trailing) == {"datasets": []}

    text_braces_in_earlier_fence = (
        'Context:\n```cobol\n    MOVE "{placeholder}" TO WS-MSG\n```\n'
        'Result:\n```json\n{"cases": []}\n```\n'
    )
    assert ai.parse_json_object(text_braces_in_earlier_fence) == {"cases": []}

    assert ai.parse_json_object('Note {bad} then {"ok": true} tail {also bad}') == {
        "ok": True
    }


def test_copilot_nonzero_returncode_preserved_when_exitcode_omitted() -> None:
    stdout = (
        '{"type":"assistant.message","data":{"content":"{\\"partial\\": true}"}}\n'
        '{"type":"result","sessionId":"c-no-code"}\n'
    )
    with pytest.raises(ai.AIError) as exc_info:
        ai._parse_copilot_output(stdout, "HTTP 401 Unauthorized", 1)
    assert exc_info.value.code == "not_logged_in"

    stdout_null = (
        '{"type":"assistant.message","data":{"content":"{\\"partial\\": true}"}}\n'
        '{"type":"result","sessionId":"c-null","exitCode":null}\n'
    )
    with pytest.raises(ai.AIError) as exc_null:
        ai._parse_copilot_output(stdout_null, "", 2)
    assert exc_null.value.code == "cli_error"
