"""The SDK-facing server and the ``lu mcp`` command."""

from __future__ import annotations

import asyncio
import sys
import time
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from lucille.workspace.agent import MCP_SURFACE_VERSION, ProjectConfig, Workspace

ENTERPRISE = Path(__file__).resolve().parents[1] / "cobol" / "samples" / "enterprise"


def _workspace() -> Workspace:
    return Workspace(
        ENTERPRISE, ProjectConfig(copybook_path=(str(ENTERPRISE / "copybooks"),))
    )


def _session(calls: list[tuple[str, dict[str, Any]]]) -> tuple[list[Any], list[Any]]:
    """List the tools, then make each call, over an in-memory MCP session."""
    pytest.importorskip("mcp")
    from mcp.shared.memory import create_connected_server_and_client_session

    from lucille.mcp.cobol import build_server

    server = build_server(_workspace())

    async def run() -> tuple[list[Any], list[Any]]:
        async with create_connected_server_and_client_session(
            server._mcp_server
        ) as client:
            listed = (await client.list_tools()).tools
            results = [await client.call_tool(name, args) for name, args in calls]
            return listed, results

    return asyncio.run(run())


class TestServer:
    def test_tools_are_listed_read_only_with_schemas(self) -> None:
        listed, _ = _session([])
        by_name = {tool.name: tool for tool in listed}
        assert set(by_name) == {
            "codebase_overview",
            "program_brief",
            "explain_symbol",
            "callers_of",
            "impact_of_change",
            "where_from",
            "value_reach",
            "record_layout",
            "lint",
            "read_source",
            "read_procedure",
            "find_statements",
            "change_scope",
            "slice",
            "check_claims",
            "business_rules",
            "diff_programs",
            "decode_record",
            "gen_fixtures",
            "jcl_job",
            "jobs_running",
            "dataset_users",
            "check_changes",
            "unused_code",
            "ask",
            "floorplan_map",
            "entry_points",
            "call_tree",
            "metrics",
            "run_command",
            "run_write_command",
        }
        for tool in listed:
            assert tool.annotations is not None
            # These write files: lu scan, lu docs, the scan database.
            writes = {"run_write_command", "entry_points", "call_tree", "metrics"}
            assert tool.annotations.readOnlyHint is (tool.name not in writes)
            assert tool.description
            assert tool.outputSchema is not None
        assert by_name["explain_symbol"].inputSchema["required"] == ["file", "name"]
        assert by_name["callers_of"].inputSchema["required"] == ["name"]
        assert by_name["where_from"].inputSchema["required"] == ["field"]
        assert by_name["diff_programs"].inputSchema["required"] == [
            "old_file",
            "new_file",
        ]
        assert by_name["decode_record"].inputSchema["required"] == ["copybook"]
        assert by_name["jcl_job"].inputSchema["required"] == ["file"]
        assert by_name["jobs_running"].inputSchema["required"] == ["program"]
        assert by_name["dataset_users"].inputSchema["required"] == ["dataset"]

    def test_v3_tools_answer_over_the_session(self) -> None:
        _, results = _session(
            [
                ("business_rules", {"file": "DB2BATCH.cbl"}),
                (
                    "diff_programs",
                    {"old_file": "BATCHSEQ.cbl", "new_file": "BATCHSEQ.cbl"},
                ),
                ("decode_record", {"copybook": "copybooks/DCLCUST.cpy"}),
                ("gen_fixtures", {"file": "BATCHSEQ.cbl", "limit": 1}),
                ("business_rules", {"file": "DB2BATCH.cbl", "kind": "bogus"}),
            ]
        )
        rules, diff, layout, fixtures, bad = results
        assert rules.structuredContent["answer"]["rules"]
        assert diff.structuredContent["answer"]["summary"]["total_changes"] == 0
        assert layout.structuredContent["answer"]["fields"]
        assert fixtures.structuredContent["answer"]["scenarios"]
        assert bad.isError is True

    def test_prompts_are_listed_and_rendered(self) -> None:
        pytest.importorskip("mcp")
        from mcp.shared.memory import create_connected_server_and_client_session

        from lucille.mcp.cobol import build_server
        from lucille.workspace.agent import PROMPTS

        server = build_server(_workspace())

        async def run() -> tuple[Any, Any]:
            async with create_connected_server_and_client_session(
                server._mcp_server
            ) as client:
                listed = await client.list_prompts()
                got = await client.get_prompt(
                    "explain_program", {"file": "BATCHSEQ.cbl"}
                )
                return listed, got

        listed, got = asyncio.run(run())
        assert [p.name for p in listed.prompts] == [p.name for p in PROMPTS]
        assert all(p.description for p in listed.prompts)
        text = got.messages[0].content.text
        assert "BATCHSEQ.cbl" in text and "program_brief" in text

    def test_calls_return_the_envelope(self) -> None:
        _, results = _session(
            [
                ("explain_symbol", {"file": "COPYREPL.cbl", "name": "CUST-ID"}),
                ("lint", {"file": "BATCHSEQ.cbl", "limit": 2}),
                ("read_source", {"file": "BATCHSEQ.cbl", "line": 2, "after": 0}),
                ("program_brief", {"file": "VSAMKSDS.cbl"}),
                ("callers_of", {"file": "BATCHSEQ.cbl", "name": "1000-INIT"}),
                ("record_layout", {"file": "COPYREPL.cbl", "record": "WS-COUNTERS"}),
                ("callers_of", {"name": "LOGGER"}),
                ("impact_of_change", {"name": "CUSTREC"}),
                ("where_from", {"field": "WS-EOF-FLAG", "file": "BATCHSEQ.cbl"}),
                ("codebase_overview", {"limit": 2}),
            ]
        )
        for result in results:
            assert result.isError is False
            assert result.structuredContent["surface_version"] == MCP_SURFACE_VERSION
        assert results[3].structuredContent["answer"]["files"]
        assert results[4].structuredContent["answer"]["found"] is True
        assert results[5].structuredContent["answer"]["records"][0]["fields"]
        assert results[6].structuredContent["answer"]["calling_programs"] == [
            "POSTER",
            "VALIDATE",
        ]
        assert results[7].structuredContent["answer"]["kind"] == "copybook"
        assert results[8].structuredContent["answer"]["kind"] == "field"
        assert len(results[9].structuredContent["answer"]["programs"]) == 2
        symbol = results[0].structuredContent["answer"]["symbols"][0]
        assert symbol["declared_at"]["file"] == "copybooks/DCLCUST.cpy"

    def test_a_slow_tool_does_not_block_the_loop(self) -> None:
        # A parse runs on a worker thread: the session keeps answering while
        # it does, and concurrent calls are serialized, not interleaved.
        pytest.importorskip("mcp")
        from mcp.shared.memory import create_connected_server_and_client_session

        from lucille.mcp.cobol import build_server
        from lucille.workspace.agent import CobolTools

        events: list[str] = []
        real_lint = CobolTools.lint

        def slow_lint(self: CobolTools, *args: Any) -> dict[str, Any]:
            events.append("lint-start")
            time.sleep(0.3)
            events.append("lint-end")
            return real_lint(self, *args)

        async def run() -> list[Any]:
            server = build_server(_workspace())
            async with create_connected_server_and_client_session(
                server._mcp_server
            ) as client:

                async def listing() -> Any:
                    await asyncio.sleep(0.05)
                    tools = await client.list_tools()
                    events.append("listed")
                    return tools

                return list(
                    await asyncio.gather(
                        client.call_tool("lint", {"file": "BATCHSEQ.cbl"}),
                        client.call_tool("lint", {"file": "SUBPROG.cbl"}),
                        listing(),
                    )
                )

        with patch.object(CobolTools, "lint", slow_lint):
            first, second, _ = asyncio.run(run())
        assert first.isError is False and second.isError is False
        assert events.index("listed") < events.index("lint-end")
        assert events.count("lint-start") == 2
        # One call at a time: each lint ends before the next starts.
        assert events.index("lint-end") < events.index("lint-start", 1)

    def test_a_refused_path_is_an_error_result(self) -> None:
        _, (result,) = _session([("read_source", {"file": "../../../pyproject.toml"})])
        assert result.isError is True
        assert "outside the workspace" in result.content[0].text

    def test_indexing_reports_progress(self) -> None:
        pytest.importorskip("mcp")
        from mcp.shared.memory import create_connected_server_and_client_session

        from lucille.mcp.cobol import build_server

        workspace = _workspace()
        server = build_server(workspace)
        seen: list[tuple[float, float | None, str | None]] = []

        async def on_progress(
            done: float, total: float | None, message: str | None
        ) -> None:
            seen.append((done, total, message))

        async def run() -> Any:
            async with create_connected_server_and_client_session(
                server._mcp_server
            ) as client:
                return await client.call_tool(
                    "codebase_overview", {}, progress_callback=on_progress
                )

        with patch("lucille.mcp.cobol.PROGRESS_INTERVAL", 0.0):
            result = asyncio.run(run())
        assert result.isError is False
        assert seen
        assert seen[0][1] == 22
        assert str(seen[0][2]).startswith("reading ")
        # The listener belongs to that one call.
        assert workspace.progress is None


def _recorder(served: list[Workspace]) -> Any:
    def record(
        workspace: Workspace,
        tools_spec: str | None = None,
        budget: int | None = None,
        **kwargs: Any,
    ) -> None:
        served.append(workspace)

    return record


class TestToolSelection:
    def test_auto_is_core_edit_scan_cli_plus_jcl_only_with_jcl(
        self, tmp_path: Path
    ) -> None:
        pytest.importorskip("mcp")
        from lucille.mcp.cobol import TOOL_GROUPS, select_tools

        (tmp_path / "A.cbl").write_text("")
        bare = select_tools("auto", Workspace(tmp_path, ProjectConfig()))
        assert bare == (
            set(TOOL_GROUPS["core"])
            | set(TOOL_GROUPS["edit"])
            | set(TOOL_GROUPS["scan"])
            | set(TOOL_GROUPS["cli"])
        )
        (tmp_path / "RUN.jcl").write_text("//RUN JOB\n")
        with_jcl = select_tools(None, Workspace(tmp_path, ProjectConfig()))
        assert with_jcl == bare | set(TOOL_GROUPS["jcl"])

    def test_groups_and_names(self) -> None:
        pytest.importorskip("mcp")
        from lucille.mcp.cobol import ALL_TOOLS, select_tools

        ws = _workspace()
        assert select_tools("all", ws) == set(ALL_TOOLS)
        assert select_tools("data, read_source", ws) == {
            "decode_record",
            "gen_fixtures",
            "diff_programs",
            "read_source",
        }
        with pytest.raises(ValueError, match="unknown tool or group 'nope'"):
            select_tools("nope", ws)

    def test_only_selected_tools_are_listed(self) -> None:
        pytest.importorskip("mcp")
        from mcp.shared.memory import create_connected_server_and_client_session

        from lucille.mcp.cobol import build_server

        server = build_server(_workspace(), "read_source,lint")

        async def run() -> list[Any]:
            async with create_connected_server_and_client_session(
                server._mcp_server
            ) as client:
                return (await client.list_tools()).tools

        listed = asyncio.run(run())
        assert {t.name for t in listed} == {"read_source", "lint"}
        assert "codebase_overview" in (server.instructions or "")
        assert "--tools all" in (server.instructions or "")

    def test_every_tool_spec_matches_its_method(self) -> None:
        """Each row of the tool table names a CobolTools method and lists
        the same argument names (defaults and required-ness are pinned by
        the tools/list golden); every tool is in the table."""
        pytest.importorskip("mcp")
        import inspect

        from lucille.mcp.cobol import TOOLS
        from lucille.workspace.agent import ALL_TOOLS, CobolTools

        assert sorted(spec.name for spec in TOOLS) == sorted(ALL_TOOLS)
        for spec in TOOLS:
            method = inspect.signature(getattr(CobolTools, spec.name))
            assert {a.name for a in spec.args} == set(method.parameters) - {"self"}, (
                spec.name
            )

    def test_schema_is_compacted(self) -> None:
        pytest.importorskip("mcp")
        from lucille.mcp.cobol import compact_schema

        schema = {
            "title": "fArguments",
            "type": "object",
            "properties": {
                "title": {"title": "Title", "type": "string"},
                "file": {
                    "anyOf": [{"type": "string"}, {"type": "null"}],
                    "default": None,
                    "description": "d",
                    "title": "File",
                },
                "rules": {
                    "anyOf": [
                        {"type": "array", "items": {"type": "string"}},
                        {"type": "null"},
                    ],
                    "default": None,
                },
                "seed": {"type": "integer", "default": 0},
            },
            "required": ["title"],
        }
        assert compact_schema(schema) == {
            "type": "object",
            "properties": {
                "title": {"type": "string"},
                "file": {"type": "string", "description": "d"},
                "rules": {"type": "array", "items": {"type": "string"}},
                "seed": {"type": "integer", "default": 0},
            },
            "required": ["title"],
        }

    def test_optional_arguments_still_accept_null(self) -> None:
        _, (result,) = _session(
            [("program_brief", {"file": "BATCHSEQ.cbl", "program": None})]
        )
        assert result.isError is False


class TestCli:
    def _main(self, *argv: str) -> None:
        from lucille.mcp.api import main

        assert argv[0] == "mcp"
        code = main(argv[1:])
        if code:
            raise SystemExit(code)

    def test_serves_the_root_with_its_config(self, tmp_path: Path) -> None:
        pytest.importorskip("mcp")
        (tmp_path / "lucille.toml").write_text(
            """\
[cobol]
version = 1

[cobol.project]
dialect = "ibm-enterprise"
"""
        )
        served: list[Workspace] = []
        with patch("lucille.mcp.cobol.run_stdio", _recorder(served)):
            self._main("mcp", "--root", str(tmp_path), "--cache-size", "3")
        (workspace,) = served
        assert workspace.root == tmp_path.resolve()
        assert workspace.cache_size == 3
        assert workspace.config.source == tmp_path / "lucille.toml"

    def test_no_config_wins_over_the_root(self, tmp_path: Path) -> None:
        pytest.importorskip("mcp")
        (tmp_path / "lucille.toml").write_text("[cobol]\nversion = 1\n")
        served: list[Workspace] = []
        with patch("lucille.mcp.cobol.run_stdio", _recorder(served)):
            self._main("mcp", "--no-config", "--root", str(tmp_path))
        assert served[0].config.source is None

    def test_refused_copybook_dir_is_warned_about(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        pytest.importorskip("mcp")
        root = tmp_path / "repo"
        books = tmp_path / "books"
        root.mkdir()
        books.mkdir()
        (root / "lucille.toml").write_text(
            f'[cobol]\nversion = 1\n\n[cobol.project]\ncopybook_path = ["/", "{books.as_posix()}"]\n'
        )
        served: list[Workspace] = []
        with patch("lucille.mcp.cobol.run_stdio", _recorder(served)):
            self._main("mcp", "--root", str(root))
        (workspace,) = served
        assert workspace.config.copybook_path == (str(books),)
        err = capsys.readouterr().err
        assert err.count("is refused") == 1
        assert "the filesystem root" in err

    def test_tools_flag(self, tmp_path: Path) -> None:
        pytest.importorskip("mcp")
        specs: list[str | None] = []

        def record(
            workspace: Workspace,
            tools_spec: str | None = None,
            budget: int | None = None,
            **kwargs: Any,
        ) -> None:
            specs.append(tools_spec)

        with patch("lucille.mcp.cobol.run_stdio", record):
            self._main("mcp", "--root", str(tmp_path))
            self._main("mcp", "--root", str(tmp_path), "--tools", "core,jcl")
        assert specs == ["auto", "core,jcl"]

    def test_facts_flags(self, tmp_path: Path) -> None:
        pytest.importorskip("mcp")
        calls: list[tuple[Workspace, dict[str, Any]]] = []

        def record(workspace: Workspace, *args: Any, **kwargs: Any) -> None:
            calls.append((workspace, kwargs))

        cache = tmp_path / "cache"
        with patch("lucille.mcp.cobol.run_stdio", record):
            self._main("mcp", "--root", str(tmp_path), "--cache-dir", str(cache))
            self._main(
                "mcp",
                "--root",
                str(tmp_path),
                "--workers",
                "1",
                "--no-disk-cache",
                "--no-warm-up",
            )
        (first, first_kwargs), (second, second_kwargs) = calls
        assert first.facts_store.cache_dir == cache
        assert first_kwargs == {"warm_up": True, "mock_timeout": 1800}
        assert second.facts_store.cache_dir is None
        assert second.facts_store.workers == 1
        assert second_kwargs == {"warm_up": False, "mock_timeout": 1800}

    def test_bad_workers_flag(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        pytest.importorskip("mcp")
        with pytest.raises(SystemExit):
            self._main("mcp", "--root", str(tmp_path), "--workers", "0")
        assert "--workers" in capsys.readouterr().err

    def _limits(self, root: Path, *flags: str) -> tuple[Any, Any]:
        calls: list[Workspace] = []

        def record(workspace: Workspace, *args: Any, **kwargs: Any) -> None:
            calls.append(workspace)

        with patch("lucille.mcp.cobol.run_stdio", record):
            self._main("mcp", "--root", str(root), "--no-disk-cache", *flags)
        (workspace,) = calls
        return workspace.max_file_bytes, workspace.facts_store.timeout_seconds

    def test_file_limits_default_on(self, tmp_path: Path) -> None:
        # #42: one huge or pathological program must not stall the server.
        pytest.importorskip("mcp")
        from lucille.workspace.agent import (
            DEFAULT_FILE_TIMEOUT_SECONDS,
            DEFAULT_MAX_FILE_BYTES,
        )

        assert self._limits(tmp_path) == (
            DEFAULT_MAX_FILE_BYTES,
            DEFAULT_FILE_TIMEOUT_SECONDS,
        )

    def test_file_limit_flags(self, tmp_path: Path) -> None:
        pytest.importorskip("mcp")
        assert self._limits(
            tmp_path, "--max-file-bytes", "1000", "--file-timeout", "2.5"
        ) == (1000, 2.5)
        assert self._limits(
            tmp_path, "--max-file-bytes", "0", "--file-timeout", "0"
        ) == (None, None)

    def test_file_limits_from_lucille_toml(self, tmp_path: Path) -> None:
        pytest.importorskip("mcp")
        (tmp_path / "lucille.toml").write_text(
            "[cobol.limits]\ntimeout_seconds = 12\nmax_file_bytes = 3456\n"
        )
        assert self._limits(tmp_path) == (3456, 12)
        # A flag wins over the file.
        assert self._limits(tmp_path, "--file-timeout", "0") == (3456, None)

    @pytest.mark.parametrize(
        ("flag", "value"),
        [
            ("--max-file-bytes", "-1"),
            ("--file-timeout", "-1"),
            ("--file-timeout", "nan"),
            ("--file-timeout", "inf"),
        ],
    )
    def test_bad_file_limit_flags(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str], flag: str, value: str
    ) -> None:
        pytest.importorskip("mcp")
        with pytest.raises(SystemExit) as exc:
            self._main("mcp", "--root", str(tmp_path), flag, value)
        assert exc.value.code == 2
        assert flag in capsys.readouterr().err

    def test_bad_tools_flag(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        pytest.importorskip("mcp")
        with pytest.raises(SystemExit) as exc:
            self._main("mcp", "--root", str(tmp_path), "--tools", "bogus")
        assert exc.value.code == 2
        assert "unknown tool or group" in capsys.readouterr().err

    def test_bad_root(self, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
        pytest.importorskip("mcp")
        with pytest.raises(SystemExit) as exc:
            self._main("mcp", "--root", str(tmp_path / "missing"))
        assert exc.value.code == 2
        assert "not a directory" in capsys.readouterr().err

    def test_without_the_extra(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        monkeypatch.delitem(sys.modules, "lucille.mcp.cobol", raising=False)
        # None in sys.modules makes an import raise ImportError; every name
        # server.py imports is blocked, since a submodule already imported by
        # an earlier test would otherwise be found without its parent.
        for name in ("mcp", "mcp.server", "mcp.server.fastmcp", "mcp.types"):
            monkeypatch.setitem(sys.modules, name, None)
        with pytest.raises(SystemExit) as exc:
            self._main("mcp")
        assert exc.value.code == 2
        assert "lucille's [mcp] extra" in capsys.readouterr().err


class TestCancellation:
    """#59: a cancelled request stops its work and frees the lock."""

    def test_a_cancelled_call_stops_and_releases_the_lock(self) -> None:
        pytest.importorskip("mcp")
        import threading

        import anyio

        from lucille.mcp.cobol import build_server
        from lucille.workspace.agent import Cancelled, CobolTools

        workspace = _workspace()
        started = threading.Event()
        stopped = threading.Event()

        def endless_lint(self: CobolTools, *args: Any) -> dict[str, Any]:
            started.set()
            try:
                for _ in range(500):  # a long whole-codebase call, file by file
                    self.workspace.report_progress(0, None, "reading")
                    time.sleep(0.01)
            except Cancelled:
                stopped.set()
                raise
            return {}

        async def run() -> None:
            server = build_server(workspace)
            with anyio.move_on_after(5):
                async with anyio.create_task_group() as group:
                    group.start_soon(server.call_tool, "lint", {"file": "X.cbl"})
                    await anyio.to_thread.run_sync(started.wait, 5)
                    group.cancel_scope.cancel()

        with patch.object(CobolTools, "lint", endless_lint):
            asyncio.run(run())
        assert stopped.wait(2), "the abandoned call kept running"
        assert workspace.lock.acquire(timeout=2), "the lock was never released"
        workspace.lock.release()
        assert workspace.cancel is None

    def test_a_call_cancelled_while_queued_never_runs(self) -> None:
        pytest.importorskip("mcp")
        import threading

        import anyio

        from lucille.mcp.cobol import build_server
        from lucille.workspace.agent import CobolTools

        workspace = _workspace()
        ran = threading.Event()

        def lint(self: CobolTools, *args: Any) -> dict[str, Any]:
            ran.set()
            return {}

        async def run() -> None:
            server = build_server(workspace)
            async with anyio.create_task_group() as group:
                group.start_soon(server.call_tool, "lint", {"file": "X.cbl"})
                await anyio.sleep(0.2)
                group.cancel_scope.cancel()

        workspace.lock.acquire()  # another call holds the lock
        try:
            with patch.object(CobolTools, "lint", lint):
                asyncio.run(run())
        finally:
            workspace.lock.release()
        time.sleep(0.2)
        assert not ran.is_set()


def test_check_cancelled_follows_the_event() -> None:
    import threading

    from lucille.workspace.agent import Cancelled

    workspace = _workspace()
    workspace.check_cancelled()  # outside a call: never cancelled
    workspace.cancel = threading.Event()
    workspace.report_progress(1, 2, "fine")
    workspace.cancel.set()
    with pytest.raises(Cancelled):
        workspace.report_progress(1, 2, "stop")


class TestStatusAndLogging:
    """#65: a status resource, and a log on stderr for what was swallowed."""

    def test_the_status_resource_reports_facts_and_indexes(self) -> None:
        pytest.importorskip("mcp")
        import json

        from mcp.shared.memory import create_connected_server_and_client_session

        from lucille.mcp.cobol import STATUS_URI, build_server
        from lucille.workspace.agent import FactsStore

        workspace = _workspace()
        workspace.facts_store = FactsStore(workspace, workers=1)
        server = build_server(workspace)

        async def run() -> tuple[Any, Any, Any]:
            async with create_connected_server_and_client_session(
                server._mcp_server
            ) as client:
                listed = (await client.list_resources()).resources
                before = await client.read_resource(STATUS_URI)
                await client.call_tool("codebase_overview", {})
                after = await client.read_resource(STATUS_URI)
                return listed, before, after

        listed, before, after = asyncio.run(run())
        assert [str(r.uri) for r in listed] == [STATUS_URI]
        first = json.loads(before.contents[0].text)
        assert first["facts"]["files_known"] == 0
        assert first["busy"] is False
        status = json.loads(after.contents[0].text)
        assert status["facts"]["files_known"] == 22
        assert status["facts"]["last_compute"]["files"] == 22
        assert status["indexes_built"]
        assert status["root"] == str(workspace.root)

    def test_a_cache_that_cannot_be_written_is_logged(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        from lucille.workspace.agent import CobolTools, FactsStore

        blocker = tmp_path / "not-a-dir"
        blocker.write_text("")
        workspace = _workspace()
        workspace.facts_store = FactsStore(
            workspace, workers=1, cache_dir=blocker / "cache"
        )
        with caplog.at_level("WARNING", logger="lucille"):
            CobolTools(workspace).codebase_overview()
        assert any("not written" in r.getMessage() for r in caplog.records)
        assert workspace.facts_store.status()["cache_save_failures"] >= 1

    def test_configure_logging_writes_to_stderr_or_a_file(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        import logging

        from lucille.mcp.api import configure_logging

        logger = logging.getLogger("lucille")
        try:
            configure_logging("INFO")
            logging.getLogger("lucille.workspace.agent.facts").info("hello")
            captured = capsys.readouterr()
            assert "hello" in captured.err and captured.out == ""
            log_file = tmp_path / "lucille.log"
            configure_logging("WARNING", str(log_file))
            logging.getLogger("lucille.mcp").info("quiet")
            logging.getLogger("lucille.mcp").warning("loud")
            # One handler at a time: reconfiguring replaces the old one.
            assert sum(getattr(h, "_lucille_mcp", False) for h in logger.handlers) == 1
            for handler in logger.handlers:
                handler.flush()
            text = log_file.read_text(encoding="utf-8")
            assert "loud" in text and "quiet" not in text
        finally:
            for handler in [
                h for h in logger.handlers if getattr(h, "_lucille_mcp", 0)
            ]:
                logger.removeHandler(handler)
                handler.close()
            logger.setLevel(logging.NOTSET)

    def test_lucille_mcp_takes_the_log_flags(self) -> None:
        from lucille.mcp.api import build_parser

        args = build_parser("lu mcp").parse_args(
            ["--log-level", "info", "--log-file", "x.log"]
        )
        assert (args.log_level, args.log_file) == ("INFO", "x.log")
        assert build_parser("lu mcp").parse_args([]).log_level == "WARNING"


@pytest.mark.parametrize("kind", ["missing", "file"])
def test_tools_none_with_a_bad_root_is_a_usage_error(
    tmp_path: Path, kind: str, capsys: pytest.CaptureFixture[str]
) -> None:
    # #103: it raised MockyToolError with a traceback (exit 1).
    from lucille.mcp.api import main

    root = tmp_path / "nope"
    if kind == "file":
        root.write_text("")
    assert main(["--root", str(root), "--tools", "none"]) == 2
    assert "error: workspace root is not a directory" in capsys.readouterr().err
