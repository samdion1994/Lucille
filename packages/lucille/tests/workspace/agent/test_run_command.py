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
        assert "mock improve" in COMMANDS and "mock improve" not in READ_COMMANDS
        assert {"cobol chunks", "cobol format", "cobol rename"} <= READ_COMMANDS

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
            (["cache", "clear", "--all"], "not offered"),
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
            (["mock", "improve", "A.cut"], "run_write_command"),
            # outside the workspace root: refused by both tools
            (["cache", "clear"], "not offered"),
            (["cache", "clear", "--all"], "not offered"),
            (["cobol", "lint", "A.cbl", "--output", "x.json"], "writes a file"),
            (["cobol", "lint", "A.cbl", "--out=x.json"], "writes a file"),
            (["cobol", "lint", "A.cbl", "--write-baseline", "b"], "writes a file"),
            (["cobol", "lint", "A.cbl", "--fix"], "writes a file"),
            (["cobol", "format", "A.cbl", "--in-place"], "writes a file"),
            (["cobol", "format", "A.cbl", "-i"], "writes a file"),
            (
                ["cobol", "rename", "A.cbl", "WS-A", "WS-B", "--in-place"],
                "writes a file",
            ),
            (["cobol", "rename", "A.cbl", "WS-A", "WS-B", "-i"], "writes a file"),
            (["jcl", "lint", "J.jcl", "-ox.json"], "writes a file"),
            (["jcl", "lint", "J.jcl", "-o", "x.json"], "writes a file"),
            # argparse abbreviations, however short.
            (["cobol", "lint", "A.cbl", "--o=report.txt"], "writes a file"),
            (["cobol", "lint", "A.cbl", "--summary-file", "s.md"], "writes a file"),
            (["cobol", "lint", "A.cbl", "--summ", "s.md"], "writes a file"),
            # Platform commands: read-only by default, mutating/output flags refused.
            (["field-impact", "CUST-ID", "--out", "f.json"], "writes a file"),
            (["field-impact", "CUST-ID", "-o", "f.json"], "writes a file"),
            (["pr-impact", "--out", "pr.md"], "writes a file"),
            (["pr-impact", "--run-mocks"], "writes a file"),
            (["slice", "--out", "s.json"], "writes a file"),
            (["slice", "--scaffold-mocks"], "writes a file"),
            (["spec", "BATCHSEQ", "--out", "spec.md"], "writes a file"),
            # A `--help` after `--` is an operand, not a help request.
            (["scan", "--db", "x.db", "--", "--help"], "run_write_command"),
        ],
    )
    def test_the_read_tool_refuses_writes(self, args: list[str], message: str) -> None:
        with pytest.raises(ToolError, match=message):
            _tools().run_command(args)

    def test_an_exact_read_option_is_not_taken_for_a_write_one(self) -> None:
        # --json is cache info's own option, not an abbreviation of
        # --json-report.
        answer = _tools().run_command(["cache", "info", "--json"])["answer"]
        assert answer["exit_code"] == 0
        assert "json" in answer

    def test_a_short_option_value_is_not_read_as_more_options(self) -> None:
        # -cbook.cpy is -c with the value "book.cpy", not -c -b -o -o -k.
        answer = _tools().run_command(
            ["cobol", "generate", "decode", "-cmissing-book.cpy", "--list-views"]
        )["answer"]
        assert "exit_code" in answer

    def test_a_link_out_of_the_root_is_refused(self, tmp_path: Path) -> None:
        root = tmp_path / "root"
        root.mkdir()
        (tmp_path / "secret.cbl").write_text(HELLO, encoding="utf-8")
        (root / "inside.cbl").symlink_to(tmp_path / "secret.cbl")
        with pytest.raises(ToolError, match="outside the workspace root"):
            _tools(root).run_command(["cobol", "parse", "inside.cbl"])

    def test_a_new_file_under_a_folder_linked_out_is_refused(
        self, tmp_path: Path
    ) -> None:
        # the log does not exist yet; its folder leads outside the root, and
        # is not under the folder scanned (whose links are checked anyway)
        root = tmp_path / "root"
        (root / "src").mkdir(parents=True)
        away = tmp_path / "away"
        away.mkdir()
        (root / "out").symlink_to(away, target_is_directory=True)
        with pytest.raises(ToolError, match="outside the workspace root"):
            _tools(root).run_write_command(
                ["scan", "src", "--db", "x.db", "--log-file", "out/scan.log"]
            )
        assert list(away.iterdir()) == []

    def test_a_path_holding_a_newline_is_still_checked(self, tmp_path: Path) -> None:
        root = tmp_path / "root"
        (root / "src").mkdir(parents=True)
        away = tmp_path / "away"
        away.mkdir()
        with pytest.raises(ToolError, match="outside the workspace root"):
            _tools(root).run_write_command(
                ["scan", "src", "--db", "x.db", f"--log-file={away}/a\nb.log"]
            )
        assert list(away.iterdir()) == []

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
        assert (tmp_path / ".lucille" / "lucille-connections.db").is_file()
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

    def test_metrics_unreachable_and_minimum(self, tools: CobolTools) -> None:
        # bug hunt 1212: --unreachable and --min were not reachable over MCP
        unreached = tools.metrics(unreachable=True)["answer"]
        assert "count" in unreached and "programs" in unreached
        ranked = tools.metrics(by="complexity", minimum=10**6)["answer"]
        assert ranked["programs"] == []

    def test_a_db_outside_the_root_is_refused(self, tools: CobolTools) -> None:
        with pytest.raises(ToolError, match="outside the workspace root"):
            tools.metrics(db="/tmp/elsewhere.db")

    @pytest.mark.parametrize("names", [["--repo", "/"], ["HELLO", "-x"]])
    def test_a_name_that_reads_as_an_option_is_refused(
        self, tools: CobolTools, names: list[str]
    ) -> None:
        with pytest.raises(ToolError, match="cannot start with '-'"):
            tools.call_tree(names)
        with pytest.raises(ToolError, match="cannot start with '-'"):
            tools.metrics(names)

    def test_a_missing_named_db_is_not_created(
        self, tools: CobolTools, tmp_path: Path
    ) -> None:
        with pytest.raises(ToolError, match="no scan database"):
            tools.entry_points(db="other.db")
        assert not (tmp_path / "other.db").exists()

    def test_a_default_db_linked_out_of_the_root_is_refused(
        self, tools: CobolTools, tmp_path: Path
    ) -> None:
        outside = tmp_path.parent / f"{tmp_path.name}-elsewhere.db"
        outside.write_bytes(b"")
        (tmp_path / ".lucille").mkdir(exist_ok=True)
        (tmp_path / ".lucille" / "lucille-connections.db").symlink_to(outside)
        with pytest.raises(ToolError, match="leads outside the workspace root"):
            tools.entry_points()
        assert outside.read_bytes() == b""

    def test_a_dot_lucille_linked_out_of_the_root_is_refused(
        self, tools: CobolTools, tmp_path: Path
    ) -> None:
        # no database yet: the CLI would create it through the link
        outside = tmp_path.parent / f"{tmp_path.name}-elsewhere"
        outside.mkdir()
        (tmp_path / ".lucille").symlink_to(outside, target_is_directory=True)
        with pytest.raises(ToolError, match="leads outside the workspace root"):
            tools.entry_points()
        assert list(outside.iterdir()) == []

    def test_any_command_is_refused_while_dot_lucille_leads_out(
        self, tools: CobolTools, tmp_path: Path
    ) -> None:
        outside = tmp_path.parent / f"{tmp_path.name}-away"
        outside.mkdir()
        (tmp_path / ".lucille").symlink_to(outside, target_is_directory=True)
        with pytest.raises(ToolError, match="leads outside the workspace root"):
            tools.run_write_command(["scan", "."])
        assert list(outside.iterdir()) == []

    def test_any_command_is_refused_while_the_default_db_leads_out(
        self, tools: CobolTools, tmp_path: Path
    ) -> None:
        # a real .lucille, the database in it a link: a scan would replace
        # the file outside
        outside = tmp_path.parent / f"{tmp_path.name}-target.db"
        outside.write_bytes(b"keep")
        (tmp_path / ".lucille").mkdir(exist_ok=True)
        (tmp_path / ".lucille" / "lucille-connections.db").symlink_to(outside)
        with pytest.raises(ToolError, match="leads outside the workspace root"):
            tools.run_write_command(["scan", "."])
        assert outside.read_bytes() == b"keep"

    def test_any_command_is_refused_while_the_map_folder_leads_out(
        self, tools: CobolTools, tmp_path: Path
    ) -> None:
        # a real .lucille with no database yet, the map folder a link
        outside = tmp_path.parent / f"{tmp_path.name}-map"
        outside.mkdir()
        (tmp_path / ".lucille").mkdir(exist_ok=True)
        (tmp_path / ".lucille" / "floorplan").symlink_to(
            outside, target_is_directory=True
        )
        with pytest.raises(ToolError, match="leads outside the workspace root"):
            tools.run_write_command(["floorplan", "build", "."])
        assert list(outside.iterdir()) == []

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


def test_parse_options_groups_aliases() -> None:
    from lucille.workspace.agent.tools.commands import _parse_options, _writes

    groups = _parse_options(
        "options:\n"
        "  -h, --help            show this help message and exit\n"
        "  --output, -o FILE     Write output to FILE\n"
        "  --json                JSON out\n"
        "  --json-report FILE    a report file\n"
        "  -q, --quiet           say less\n"
    )
    assert frozenset({"--output", "-o"}) in groups
    assert _writes(["--json"], groups) is None
    assert _writes(["--json-r", "x"], groups) == "--json-r"
    assert _writes(["-qo", "x"], groups) == "-qo"
    assert _writes(["-q"], groups) is None
    assert _writes(["--", "--output"], groups) is None


def test_a_short_cluster_stops_at_an_option_taking_a_value() -> None:
    from lucille.workspace.agent.tools.commands import (
        _parse_options,
        _parse_valued,
        _writes,
    )

    text = (
        "options:\n"
        "  -h, --help            show this help message and exit\n"
        "  --copybook, -c FILE   the layout\n"
        "  --format {csv,json}   how\n"
        "  -q, --quiet           say less\n"
        "  --output, -o FILE     Write output to FILE\n"
    )
    groups, valued = _parse_options(text), _parse_valued(text)
    assert valued == {"--copybook", "-c", "--format", "--output", "-o"}
    assert _writes(["-cbook.cpy"], groups, valued) is None
    assert _writes(["-qcout.cpy"], groups, valued) is None
    assert _writes(["-oreport.json"], groups, valued) == "-oreport.json"
    assert _writes(["-qo", "x"], groups, valued) == "-qo"
    # Without the help: only a leading -o or -i counts.
    assert _writes(["-cbook.cpy"], [], frozenset()) is None
    assert _writes(["-oreport.json"], [], frozenset()) == "-oreport.json"
    assert _writes(["-i"], [], frozenset()) == "-i"


def test_short_i_only_blocks_in_place_not_unrelated_read_flags() -> None:
    from lucille.workspace.agent.tools.commands import (
        WRITE_FLAGS,
        _parse_options,
        _writes,
    )

    assert "-i" not in WRITE_FLAGS

    read_help = _parse_options(
        "options:\n"
        "  -h, --help            show this help message and exit\n"
        "  -i, --ignore-case     match case-insensitively\n"
    )
    assert _writes(["-i"], read_help) is None
    assert _writes(["--ignore-case"], read_help) is None

    in_place_help = _parse_options(
        "options:\n"
        "  -h, --help            show this help message and exit\n"
        "  -i, --in-place        rewrite file in place\n"
    )
    assert _writes(["-i"], in_place_help) == "-i"
    assert _writes(["--in-place"], in_place_help) == "--in-place"


def test_a_locked_cancel_does_not_stop_an_unlocked_call() -> None:
    import threading

    workspace = Workspace(ENTERPRISE, ProjectConfig())
    locked = threading.Event()
    locked.set()
    workspace.cancel = locked
    with workspace.cancel_scope(threading.Event()):
        workspace.check_cancelled()  # its own flag is clear


class TestScanCaveats:
    @pytest.fixture
    def root(self, tmp_path: Path) -> Path:
        (tmp_path / "HELLO.cbl").write_text(HELLO, encoding="utf-8")
        (tmp_path / "RUNHELLO.jcl").write_text(JOB, encoding="utf-8")
        return tmp_path

    def test_the_first_scan_notice_is_a_caveat(self, root: Path) -> None:
        result = _tools(root).entry_points()
        assert any("scanning" in c["detail"] for c in result["caveats"]), result[
            "caveats"
        ]

    def test_a_database_scanned_elsewhere_is_not_refreshed_from_there(
        self, root: Path, tmp_path_factory: pytest.TempPathFactory
    ) -> None:
        import shutil
        import sqlite3

        _tools(root).entry_points()
        elsewhere = tmp_path_factory.mktemp("elsewhere")
        (root / ".lucille").mkdir(exist_ok=True)
        con = sqlite3.connect(root / ".lucille" / "lucille-connections.db")
        con.execute("UPDATE scans SET repo_root = ?", (str(elsewhere),))
        con.commit()
        con.close()
        shutil.copy(root / "HELLO.cbl", elsewhere / "OTHER.cbl")
        result = _tools(root).entry_points()
        assert any("outside this root" in c["detail"] for c in result["caveats"])
        assert "OTHER" not in json.dumps(result["answer"])

    def test_lucille_toml_outside_search_paths_are_refused(
        self, tmp_path: Path
    ) -> None:
        root = tmp_path / "repo"
        root.mkdir()
        outside = tmp_path / "outside"
        outside.mkdir()
        (outside / "SECRET.cpy").write_text(
            "       01 SECRET-KEY PIC X(12) VALUE 'TOPSECRET123'.\n", encoding="utf-8"
        )
        (root / "HELLO.cbl").write_text(HELLO, encoding="utf-8")
        (root / "lucille.toml").write_text(
            f'[cobol.project]\ncopybook_path = ["{outside.as_posix()}"]\n',
            encoding="utf-8",
        )
        with pytest.raises(ToolError, match="outside the workspace root"):
            _tools(root).run_command(["cobol", "preprocess", "HELLO.cbl", "--expand"])
        with pytest.raises(ToolError, match="outside the workspace root"):
            _tools(root).run_write_command(["scan", ".", "--no-progress"])

    def test_lucille_toml_outside_scan_db_is_refused_by_read_and_write_tools(
        self, tmp_path: Path
    ) -> None:
        root = tmp_path / "repo"
        root.mkdir()
        outside = tmp_path / "outside"
        outside.mkdir()
        outside_db = outside / "escaped.db"
        (root / "HELLO.cbl").write_text(HELLO, encoding="utf-8")
        (root / "lucille.toml").write_text(
            f'[scan]\ndb = "{outside_db.as_posix()}"\n', encoding="utf-8"
        )
        tools = _tools(root)
        with pytest.raises(ToolError, match="outside the workspace root"):
            tools.entry_points()
        with pytest.raises(ToolError, match="outside the workspace root"):
            tools.run_write_command(["scan", ".", "--no-progress"])
        assert not outside_db.exists()
