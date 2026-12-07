"""``run_command``: every ``lu`` command over MCP.

The list it offers is checked against ``tests/cli/golden_commands.tsv``, so a
new CLI command is either offered or named in ``NOT_SERVED``; then the tool
itself (output, JSON, exit codes, what it refuses). Over a session:
``tests/mcp/test_server_wiring.py``."""

from __future__ import annotations

import json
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
from lucille.workspace.agent.tools.commands import (
    COMMANDS,
    NOT_SERVED,
    PREFER,
    READ_COMMANDS,
)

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

    def test_read_commands_are_offered_commands(self) -> None:
        assert READ_COMMANDS <= set(COMMANDS)
        assert "scan" not in READ_COMMANDS and "jcl lint" in READ_COMMANDS

    def test_each_preferred_tool_exists(self) -> None:
        mock_tools = {n for n in vars(MockyTools) if not n.startswith("_")}
        assert set(PREFER) <= set(COMMANDS)
        assert set(PREFER.values()) <= set(ALL_TOOLS) | mock_tools


class TestRunCommand:
    def test_no_args_lists_the_commands(self) -> None:
        answer = _tools().run_write_command()["answer"]
        assert answer["commands"] == list(COMMANDS)
        assert answer["not_served"] == NOT_SERVED
        assert answer["prefer_tool"]["cobol analyze brief"] == "program_brief"
        read = _tools().run_command()["answer"]
        assert set(read["commands"]) == READ_COMMANDS
        assert set(read["commands"]) | set(read["write_commands"]) == set(COMMANDS)
        assert "mock run" not in read["prefer_tool"]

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
        (tmp_path / "RUNHELLO.jcl").write_text(JOB, encoding="utf-8")
        tools = _tools(tmp_path)
        scanned = tools.run_write_command(
            ["scan", ".", "--db", "lu.db", "--no-progress"]
        )
        assert scanned["answer"]["exit_code"] == 0, scanned
        assert (tmp_path / "lu.db").is_file()
        entry = tools.run_write_command(
            ["entry-points", "--db", "lu.db", "--format", "json"]
        )
        assert entry["answer"]["exit_code"] == 0, entry
        assert tools.entry_points(db="lu.db")["answer"]["count"] >= 1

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
            _tools().run_write_command(args)

    @pytest.mark.parametrize(
        ("args", "message"),
        [
            (["scan", "."], "run_write_command"),
            (["mock", "run", "A.cbl"], "run_write_command"),
            (["cache", "clear"], "run_write_command"),
            (["cobol", "lint", "A.cbl", "--output", "x.json"], "writes a file"),
            (["cobol", "lint", "A.cbl", "--out=x.json"], "writes a file"),
            (["cobol", "lint", "A.cbl", "--write-baseline", "b"], "writes a file"),
            (["jcl", "lint", "J.jcl", "-ox.json"], "writes a file"),
            (["jcl", "lint", "J.jcl", "-o", "x.json"], "writes a file"),
        ],
    )
    def test_the_read_tool_refuses_writes(self, args: list[str], message: str) -> None:
        with pytest.raises(ToolError, match=message):
            _tools().run_command(args)

    def test_help_is_read_only_for_any_command(self) -> None:
        answer = _tools().run_command(["scan", "--help"])["answer"]
        assert answer["exit_code"] == 0
        assert answer["stdout"].startswith("usage: lu scan")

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
        tools.run_command(["jcl", "lint", "J.jcl"], timeout_seconds=99_999)
        assert seen["timeout"] == 3600 and seen["module"] == "lucille"
        tools.run_command(["jcl", "lint", "J.jcl"], timeout_seconds=0)
        assert seen["timeout"] == 1

    def test_long_stderr_keeps_its_end(self, monkeypatch: Any) -> None:
        tools = _tools()
        err = "x" * 5000 + "THE ERROR"
        monkeypatch.setattr(tools, "_run_child", lambda *a, **k: (2, "", err))
        result = tools.run_command(["jcl", "lint", "J.jcl"])
        assert result["answer"]["stderr"].endswith("THE ERROR")
        assert result["truncated"][0]["field"] == "stderr"


HELLO = (
    "       IDENTIFICATION DIVISION.\n"
    "       PROGRAM-ID. HELLO.\n"
    "       PROCEDURE DIVISION.\n"
    "           CALL 'WORLD'.\n"
    "           GOBACK.\n"
)
WORLD = (
    "       IDENTIFICATION DIVISION.\n"
    "       PROGRAM-ID. WORLD.\n"
    "       PROCEDURE DIVISION.\n"
    "           GOBACK.\n"
)

JOB = "//RUNHELLO JOB (ACCT),'RUN'\n//STEP1    EXEC PGM=HELLO\n"


class TestScanDatabaseTools:
    @pytest.fixture
    def tools(self, tmp_path: Path) -> CobolTools:
        (tmp_path / "HELLO.cbl").write_text(HELLO, encoding="utf-8")
        (tmp_path / "WORLD.cbl").write_text(WORLD, encoding="utf-8")
        (tmp_path / "RUNHELLO.jcl").write_text(JOB, encoding="utf-8")
        return _tools(tmp_path)

    def test_entry_points_scan_the_root_first(
        self, tools: CobolTools, tmp_path: Path
    ) -> None:
        answer = tools.entry_points()["answer"]
        assert (tmp_path / "lucille-connections.db").is_file()
        assert "RUNHELLO" in json.dumps(answer["entry_points"])
        assert answer["count"] == len(answer["entry_points"])
        assert sum(answer["by_kind"].values()) == answer["count"]

    def test_entry_points_limit_is_recorded(self, tools: CobolTools) -> None:
        result = tools.entry_points(limit=1)
        if result["answer"]["count"] > 1:
            assert result["truncated"][0]["field"] == "entry_points"
        assert len(result["answer"]["entry_points"]) == 1

    def test_call_tree_reaches_the_callee(self, tools: CobolTools) -> None:
        trees = tools.call_tree(["HELLO"])["answer"]["trees"]
        assert "WORLD" in json.dumps(trees)
        summary = tools.call_tree(["HELLO"], summary=True)["answer"]["trees"]
        assert "tree" not in summary[0] and "summary" in summary[0]

    def test_call_tree_needs_a_name(self, tools: CobolTools) -> None:
        with pytest.raises(ToolError, match="name at least one"):
            tools.call_tree([])

    def test_metrics_ranked_and_by_name(self, tools: CobolTools) -> None:
        ranked = tools.metrics(by="complexity", top=1)["answer"]
        assert ranked["ranked_by"] == "complexity"
        assert len(ranked["programs"]) == 1
        named = tools.metrics(["HELLO"])["answer"]
        assert named["items"][0]["name"] == "HELLO"

    def test_a_db_outside_the_root_is_refused(self, tools: CobolTools) -> None:
        with pytest.raises(ToolError, match="outside the workspace root"):
            tools.metrics(db="/tmp/elsewhere.db")

    def test_a_failure_is_a_tool_error(self, tools: CobolTools) -> None:
        with pytest.raises(ToolError, match="lu metrics failed"):
            tools.metrics(by="no-such-ranking")


def test_cancel_scope_is_seen_on_its_own_thread_only() -> None:
    import threading

    from lucille.workspace.agent import Cancelled

    workspace = Workspace(ENTERPRISE, ProjectConfig())
    flag = threading.Event()
    flag.set()
    seen: list[bool] = []

    def other() -> None:
        try:
            workspace.check_cancelled()
            seen.append(False)
        except Cancelled:
            seen.append(True)

    with workspace.cancel_scope(flag):
        with pytest.raises(Cancelled):
            workspace.check_cancelled()
        thread = threading.Thread(target=other)
        thread.start()
        thread.join()
    assert seen == [False]
    workspace.check_cancelled()
