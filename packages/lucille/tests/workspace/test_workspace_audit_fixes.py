"""Regression tests for Security, Workspace & Core audit fixes."""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import pytest

from lucille.workspace.agent import CobolTools, Workspace
from lucille.workspace.agent.claims import check_claims
from lucille.workspace.cli.ask import MARK_END, MARK_START, _merge
from lucille.workspace.floorplan import serve
from lucille.workspace.floorplan.agents import (
    Ask,
    ClaudeAgent,
    CopilotAgent,
    validate_session,
)

# ---------------------------------------------------------------------------
# 1. Floorplan /api/ask session option injection
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "bad_session",
    [
        "--dangerously-skip-permissions",
        "-p",
        "s1 --model=opus",
        "s1\n--model=opus",
        "s1\x00",
        "../evil",
        "a/b",
        123,
        ["s1"],
    ],
)
def test_validate_session_rejects_flags_and_invalid_chars(bad_session: Any) -> None:
    with pytest.raises(ValueError, match="invalid session"):
        validate_session(bad_session)


@pytest.mark.parametrize(
    "good_session",
    ["s0", "s1", "c0", "550e8400-e29b-41d4-a716-446655440000", "sess_1.2-beta"],
)
def test_validate_session_accepts_valid_ids(good_session: str) -> None:
    assert validate_session(good_session) == good_session


def test_claude_and_copilot_agents_use_equals_form_and_validate_session(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    out = repo / ".lucille" / "floorplan"
    out.mkdir(parents=True)

    valid = Ask(question="q", instructions="i", schema={}, session="sess-1")
    claude = ClaudeAgent(["claude"], repo, out)
    copilot = CopilotAgent(["copilot"], repo, out)

    claude_args = claude.args(valid)
    assert "--resume=sess-1" in claude_args
    assert "--resume" not in claude_args
    assert "--resume=sess-1" in copilot.args(valid)

    injected = Ask(
        question="q",
        instructions="i",
        schema={},
        session="--dangerously-skip-permissions",
    )
    with pytest.raises(ValueError, match="invalid session"):
        claude.args(injected)
    with pytest.raises(ValueError, match="invalid session"):
        copilot.args(injected)


def test_floorplan_serve_api_ask_returns_400_on_invalid_session(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    out = repo / ".lucille" / "floorplan"
    out.mkdir(parents=True)
    graph = {
        "project": {"name": "demo"},
        "nodes": [],
        "edges": [],
        "flows": [],
        "files": {},
    }
    (out / "graph.json").write_text(json.dumps(graph), encoding="utf-8")
    (out / "index.html").write_text("<html></html>", encoding="utf-8")

    server = serve.MapServer(repo=repo, out=out, cli=None, engine="claude")
    server.agent = ClaudeAgent(["claude"], repo, out)
    httpd = serve._Server(0, server)
    import threading

    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        req = urllib.request.Request(
            f"http://127.0.0.1:{server.port}/api/ask",
            data=json.dumps(
                {"question": "hi", "session": "--dangerously-skip-permissions"}
            ).encode(),
            headers={
                "Content-Type": "application/json",
                "X-Floorplan-Token": server.token,
            },
            method="POST",
        )
        with pytest.raises(urllib.error.HTTPError) as exc_info:
            urllib.request.urlopen(req)
        assert exc_info.value.code == 400
    finally:
        httpd.shutdown()
        httpd.server_close()


# ---------------------------------------------------------------------------
# 2. check_claims KeyError: 'subject' when file & subject both absent
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("kind", ["reachable", "unreachable"])
def test_check_claims_reachable_without_file_or_subject_is_not_checkable(
    tmp_path: Path, kind: str
) -> None:
    tools = CobolTools(Workspace(tmp_path))
    response = check_claims(tools, [{"kind": kind, "object": "PARA-A"}])
    results = response["answer"]["results"]
    assert len(results) == 1
    assert results[0]["verdict"] == "not_checkable"
    assert "file" in results[0]["why"]


# ---------------------------------------------------------------------------
# 3. MaintenanceTools.check_changes & unused_code `--` option terminator
# ---------------------------------------------------------------------------


def test_maintenance_tools_insert_option_terminator_before_positional_paths(
    tmp_path: Path,
) -> None:
    dash_dir = tmp_path / "-weird"
    dash_dir.mkdir()
    dash_file = tmp_path / "-flag.cbl"
    dash_file.write_text("", encoding="utf-8")

    tools = CobolTools(Workspace(tmp_path))
    recorded: list[list[str]] = []

    def fake_json_of(argv: list[str], ok: tuple[int, ...] = (0,)) -> dict[str, Any]:
        recorded.append(list(argv))
        return {
            "findings": [],
            "unused_copybooks": [],
            "uncalled_programs": [],
            "jcl_entry_points": [],
        }

    tools._json_of = fake_json_of  # type: ignore[method-assign]

    tools.check_changes(files=["-flag.cbl"])
    tools.unused_code(path="-weird")

    assert len(recorded) == 2
    check_argv, unused_argv = recorded
    assert "--" in check_argv
    assert check_argv[check_argv.index("--") + 1 :] == ["-flag.cbl"]
    assert "--" in unused_argv
    assert unused_argv[unused_argv.index("--") + 1 :] == ["-weird"]
    assert unused_argv.index("--format") < unused_argv.index("--")


# ---------------------------------------------------------------------------
# 4. lu init _merge() IndexError on reversed markers
# ---------------------------------------------------------------------------


def test_merge_handles_reversed_markers_without_index_error() -> None:
    existing = f"before\n{MARK_END}\nmiddle\n{MARK_START}\nafter\n"
    block = f"{MARK_START}\nnew content\n{MARK_END}\n"
    merged = _merge(existing, block)
    assert merged.startswith(existing)
    assert merged.endswith(block)


def test_merge_replaces_valid_block_even_with_stray_end_marker_before_start() -> None:
    existing = f"{MARK_END}\nintro\n{MARK_START}\nold\n{MARK_END}\noutro\n"
    block = f"{MARK_START}\nnew\n{MARK_END}\n"
    merged = _merge(existing, block)
    assert "old" not in merged
    assert "new" in merged
    assert "outro" in merged


def test_merge_twice_after_reversed_markers_preserves_user_text() -> None:
    existing = f"{MARK_END}\nfoo\n{MARK_START}\nuser text\n"
    block_v1 = f"{MARK_START}\nV1\n{MARK_END}\n"
    block_v2 = f"{MARK_START}\nV2\n{MARK_END}\n"

    after_first = _merge(existing, block_v1)
    assert after_first == f"{existing}\n{block_v1}"

    after_second = _merge(after_first, block_v2)
    assert after_second == f"{existing}\n{block_v2}"
    assert "user text" in after_second
    assert "V1" not in after_second
    assert after_second.count("V2") == 1
    assert after_second.count(MARK_START) == 2
    assert after_second.count(MARK_END) == 2
