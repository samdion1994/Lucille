"""``run_command``: every ``lu`` command over MCP.

The list it offers is checked against ``tests/cli/golden_commands.tsv``, so a
new CLI command is either offered or named in ``NOT_SERVED``; then the tool
itself (output, JSON, exit codes, what it refuses). Over a session:
``tests/mcp/test_server_wiring.py``."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from lucille.cli import RETIRED
from lucille.mock.agent import MockyTools
from lucille.workspace.agent import (
    ALL_TOOLS,
    CobolTools,
    ProjectConfig,
    ToolError,
    Workspace,
)
from lucille.workspace.agent.tools.commands import COMMANDS, NOT_SERVED, PREFER

TESTS = Path(__file__).resolve().parents[2]
GOLDEN = TESTS / "cli" / "golden_commands.tsv"
ENTERPRISE = TESTS / "cobol" / "samples" / "enterprise"


def _golden_paths() -> list[str]:
    return [
        line.split("\t")[0]
        for line in GOLDEN.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.startswith("#")
    ]


def _tools(root: Path = ENTERPRISE) -> CobolTools:
    return CobolTools(Workspace(root, ProjectConfig()))


class TestEveryCommandIsCovered:
    def test_each_golden_command_is_offered_or_named_as_not(self) -> None:
        paths = _golden_paths()
        groups = {p for p in paths if any(q.startswith(p + " ") for q in paths)}
        left_off = [
            p
            for p in paths
            if p not in COMMANDS
            and p not in NOT_SERVED
            and p not in RETIRED
            and p not in groups
        ]
        assert left_off == [], (
            "add these to COMMANDS or NOT_SERVED in "
            "lucille/workspace/agent/tools/commands.py"
        )

    def test_nothing_offered_that_the_cli_does_not_route(self) -> None:
        paths = set(_golden_paths())
        assert set(COMMANDS) - paths == set()
        assert set(NOT_SERVED) - paths == set()
        assert set(COMMANDS) & set(NOT_SERVED) == set()
        assert set(COMMANDS) & set(RETIRED) == set()

    def test_each_preferred_tool_exists(self) -> None:
        mock_tools = {n for n in vars(MockyTools) if not n.startswith("_")}
        assert set(PREFER) <= set(COMMANDS)
        assert set(PREFER.values()) <= set(ALL_TOOLS) | mock_tools


class TestRunCommand:
    def test_no_args_lists_the_commands(self) -> None:
        answer = _tools().run_command()["answer"]
        assert answer["commands"] == list(COMMANDS)
        assert answer["not_served"] == NOT_SERVED
        assert answer["prefer_tool"]["cobol analyze brief"] == "program_brief"

    def test_help_text_comes_back_as_stdout(self) -> None:
        answer = _tools().run_command(["metrics", "--help"])["answer"]
        assert answer["exit_code"] == 0
        assert answer["command"] == "lu metrics --help"
        assert answer["stdout"].startswith("usage: lu metrics")

    def test_json_output_is_parsed(self) -> None:
        result = _tools().run_command(
            ["cobol", "lint", "BATCHSEQ.cbl", "--format", "json"]
        )
        answer = result["answer"]
        assert answer["json"]["program_id"] == "BATCHSEQ"
        assert "stdout" not in answer
        assert answer["prefer_tool"] == "lint"

    def test_a_failing_command_is_a_result(self) -> None:
        answer = _tools().run_command(["cobol", "parse", "NO-SUCH.cbl"])["answer"]
        assert answer["exit_code"] != 0
        assert answer["stderr"]

    def test_a_scan_writes_its_database_under_the_root(self, tmp_path: Path) -> None:
        (tmp_path / "HELLO.cbl").write_text(
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. HELLO.\n"
            "       PROCEDURE DIVISION.\n"
            "           GOBACK.\n",
            encoding="utf-8",
        )
        tools = _tools(tmp_path)
        scanned = tools.run_command(["scan", ".", "--db", "lu.db", "--no-progress"])
        assert scanned["answer"]["exit_code"] == 0, scanned
        assert (tmp_path / "lu.db").is_file()
        entry = tools.run_command(["entry-points", "--db", "lu.db", "--format", "json"])
        assert entry["answer"]["exit_code"] == 0, entry

    @pytest.mark.parametrize(
        ("args", "message"),
        [
            (["mcp"], "is this server"),
            (["floorplan", "serve", "."], "not offered"),
            (["mock", "dashboard"], "not offered"),
            (["rm", "-rf", "."], "unknown command"),
            (["scan", "/"], "outside the workspace root"),
            (["scan", "../.."], "outside the workspace root"),
            (["scan", "~"], "outside the workspace root"),
            (["metrics", "--db=/tmp/x.db"], "outside the workspace root"),
            (["cobol", "generate", "data", "X", "-o/tmp/x"], "outside"),
        ],
    )
    def test_refused(self, args: list[str], message: str) -> None:
        with pytest.raises(ToolError, match=message):
            _tools().run_command(args)

    def test_a_path_inside_the_root_with_dots_is_allowed(self) -> None:
        answer = _tools().run_command(
            ["cobol", "parse", "copybooks/../BATCHSEQ.cbl", "--help"]
        )["answer"]
        assert answer["exit_code"] == 0

    def test_the_timeout_stops_the_child(self, monkeypatch: Any) -> None:
        tools = _tools()
        seen: dict[str, Any] = {}

        def fake(argv: list[str], flags: list[str], **kw: Any) -> tuple[int, str, str]:
            seen.update(kw, argv=argv)
            return 0, "", ""

        monkeypatch.setattr(tools, "_run_child", fake)
        tools.run_command(["metrics"], timeout_seconds=99_999)
        assert seen["timeout"] == 3600 and seen["module"] == "lucille"
        tools.run_command(["metrics"], timeout_seconds=0)
        assert seen["timeout"] == 1

    def test_long_stderr_keeps_its_end(self, monkeypatch: Any) -> None:
        tools = _tools()
        err = "x" * 5000 + "THE ERROR"
        monkeypatch.setattr(tools, "_run_child", lambda *a, **k: (2, "", err))
        result = tools.run_command(["metrics"])
        assert result["answer"]["stderr"].endswith("THE ERROR")
        assert result["truncated"][0]["field"] == "stderr"
