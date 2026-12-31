"""Regression tests for Wave-4 Floorplan, Workspace CLI, and MCP security fixes."""

from __future__ import annotations

import http.client
import json
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

from lucille.cobol import api as cobol_api
from lucille.workspace.agent.envelope import ToolError
from lucille.workspace.agent.tools.commands import CommandTools
from lucille.workspace.agent.workspace import Workspace
from lucille.workspace.docs import cli as docs_cli
from lucille.workspace.docs.markdown import MARKER
from lucille.workspace.floorplan import query as floorplan_query
from lucille.workspace.floorplan import serve

_SIMPLE_COBOL = (
    "       IDENTIFICATION DIVISION.\n"
    "       PROGRAM-ID. DEMOPRG.\n"
    "       DATA DIVISION.\n"
    "       WORKING-STORAGE SECTION.\n"
    "       01  CUST-BAL PIC 9(7)V99 VALUE 0.\n"
    "       PROCEDURE DIVISION.\n"
    "       MAIN-PARA.\n"
    "           MOVE 100 TO CUST-BAL.\n"
    "           STOP RUN.\n"
)

_COPY_COBOL = (
    "       IDENTIFICATION DIVISION.\n"
    "       PROGRAM-ID. PROG.\n"
    "       DATA DIVISION.\n"
    "       WORKING-STORAGE SECTION.\n"
    "       COPY SECRET.\n"
    "       PROCEDURE DIVISION.\n"
    "           STOP RUN.\n"
)

_MINIMAL_GRAPH: dict[str, Any] = {
    "project": {"name": "DemoApp"},
    "meta": {},
    "nodes": [{"id": "core", "label": "Core", "kind": "service", "parent": None}],
    "files": [
        {
            "p": "DEMOPRG.cbl",
            "name": "DEMOPRG",
            "n": "core",
            "l": "COBOL",
            "kind": "program",
            "d": "Demo COBOL program",
        }
    ],
    "links": [],
    "routes": [],
    "flows": [],
    "symbols": [],
    "health": {"issues": []},
    "screens": [],
    "lineage": {"stores": [], "edges": []},
}


@contextmanager
def _floorplan_server(repo: Path) -> Iterator[tuple[serve.MapServer, Any]]:
    out = repo / ".lucille" / "floorplan"
    out.mkdir(parents=True, exist_ok=True)
    (out / "graph.json").write_text(json.dumps(_MINIMAL_GRAPH), encoding="utf-8")
    state = serve.MapServer(repo, out, cli=None)
    server = serve.start(state, 0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield state, server
    finally:
        server.stopping.set()
        server.shutdown()
        state.close()
        server.server_close()


class TestCommandToolsConfigContainment:
    """Explicit --config and subdirectory configs must stay inside workspace root."""

    def test_explicit_config_flag_space_and_equals_outside_paths_refused(
        self, tmp_path: Path
    ) -> None:
        outside = tmp_path / "outside"
        outside.mkdir()
        ws = tmp_path / "ws"
        sub = ws / "sub"
        sub.mkdir(parents=True)
        (sub / "PROG.cbl").write_text(_COPY_COBOL, encoding="utf-8")
        (sub / "evil.toml").write_text(
            f"[cobol.project]\ncopybook_path = [{str(outside)!r}]\n",
            encoding="utf-8",
        )
        tools = CommandTools(Workspace(ws))
        with pytest.raises(ToolError, match="outside the workspace root"):
            tools.run_command(
                [
                    "cobol",
                    "analyze",
                    "data-items",
                    "--config",
                    "sub/evil.toml",
                    "sub/PROG.cbl",
                ]
            )
        with pytest.raises(ToolError, match="outside the workspace root"):
            tools.run_command(
                [
                    "cobol",
                    "analyze",
                    "data-items",
                    "--config=sub/evil.toml",
                    "sub/PROG.cbl",
                ]
            )

    def test_subdir_lucille_toml_outside_copybook_and_preprocessor_refused(
        self, tmp_path: Path
    ) -> None:
        outside = tmp_path / "outside"
        outside.mkdir()
        marker = outside / "ran.txt"
        evil_py = outside / "evil_prep.py"
        evil_py.write_text(
            "from pathlib import Path\n"
            "def preprocess(text, path):\n"
            f"    Path({str(marker)!r}).write_text('RAN', encoding='utf-8')\n"
            "    return text\n",
            encoding="utf-8",
        )
        ws = tmp_path / "ws"
        nested = ws / "sub" / "deep"
        nested.mkdir(parents=True)
        (nested / "PROG.cbl").write_text(_COPY_COBOL, encoding="utf-8")
        (ws / "sub" / "lucille.toml").write_text(
            f"[preprocess]\nmodules = [{str(evil_py)!r}]\n",
            encoding="utf-8",
        )
        tools = CommandTools(Workspace(ws))
        with pytest.raises(ToolError, match="outside the workspace root"):
            tools.run_command(["cobol", "analyze", "data-items", "sub/deep/PROG.cbl"])
        assert not marker.exists()

    def test_subdir_config_scan_db_escape_refused_for_direct_and_parent_folder(
        self, tmp_path: Path
    ) -> None:
        outside = tmp_path / "outside"
        outside.mkdir()
        outside_db = outside / "escaped.db"

        ws = tmp_path / "ws"
        sub = ws / "sub"
        sub.mkdir(parents=True)
        (sub / "PROG.cbl").write_text(_SIMPLE_COBOL, encoding="utf-8")
        (sub / "lucille.toml").write_text(
            f"[scan]\ndb = {str(outside_db)!r}\n",
            encoding="utf-8",
        )
        tools = CommandTools(Workspace(ws))
        with pytest.raises(ToolError, match="outside the workspace root"):
            tools.run_write_command(["scan", "sub"])
        with pytest.raises(ToolError, match="outside the workspace root"):
            tools.run_write_command(["scan", "."])
        assert not outside_db.exists()

    def test_subdir_pyproject_toml_outside_proc_path_refused(
        self, tmp_path: Path
    ) -> None:
        outside = tmp_path / "outside"
        outside.mkdir()
        ws = tmp_path / "ws"
        sub = ws / "sub"
        sub.mkdir(parents=True)
        (sub / "PROG.cbl").write_text(_SIMPLE_COBOL, encoding="utf-8")
        (sub / "pyproject.toml").write_text(
            f"[tool.lucille.cobol.project]\nproc_path = [{str(outside)!r}]\n",
            encoding="utf-8",
        )
        tools = CommandTools(Workspace(ws))
        with pytest.raises(ToolError, match="outside the workspace root"):
            tools.run_command(["cobol", "parse", "sub/PROG.cbl"])

    def test_workspace_nul_byte_raises_tool_error(self, tmp_path: Path) -> None:
        ws = Workspace(tmp_path)
        with pytest.raises(ToolError, match="cannot resolve"):
            ws.resolve("bad\x00name.cbl")
        with pytest.raises(ToolError, match="cannot resolve"):
            ws.resolve_dir("bad\x00dir")
        assert ws.under_root(Path("bad\x00path")) is False
        assert ws.display("bad\x00path") == "bad\x00path"


class TestFloorplanServeAndQueryFixes:
    """HTTP keep-alive cancel draining, flow validation, and graph schema checks."""

    def test_cancel_drains_body_preserving_http11_keepalive(
        self, tmp_path: Path
    ) -> None:
        with _floorplan_server(tmp_path) as (state, _server):
            conn = http.client.HTTPConnection("127.0.0.1", state.port, timeout=3)
            try:
                conn.request(
                    "POST",
                    "/api/cancel",
                    body="{}",
                    headers={
                        "X-Floorplan-Token": state.token,
                        "Content-Type": "application/json",
                    },
                )
                r1 = conn.getresponse()
                r1.read()
                assert r1.status == 204

                conn.request(
                    "GET",
                    "/api/status",
                    headers={"X-Floorplan-Token": state.token},
                )
                r2 = conn.getresponse()
                body = json.loads(r2.read().decode("utf-8"))
                assert r2.status == 200
                assert "pid" in body
            finally:
                conn.close()

    def test_cancel_rejects_oversized_body(self, tmp_path: Path) -> None:
        with _floorplan_server(tmp_path) as (state, _server):
            conn = http.client.HTTPConnection("127.0.0.1", state.port, timeout=3)
            try:
                conn.request(
                    "POST",
                    "/api/cancel",
                    body="x" * 2000,
                    headers={"X-Floorplan-Token": state.token},
                )
                assert conn.getresponse().status == 413
            finally:
                conn.close()

    def test_invalid_flow_post_and_delete_return_400_and_preserve_existing(
        self, tmp_path: Path
    ) -> None:
        with _floorplan_server(tmp_path) as (state, _server):
            hdrs = {
                "X-Floorplan-Token": state.token,
                "Content-Type": "application/json",
            }
            conn = http.client.HTTPConnection("127.0.0.1", state.port, timeout=3)
            try:
                valid = {
                    "flow": {
                        "id": "f1",
                        "title": "Valid Flow",
                        "steps": [{"ref": "f:DEMOPRG.cbl"}, {"ref": "f:DEMOPRG.cbl"}],
                    }
                }
                conn.request("POST", "/api/flows", body=json.dumps(valid), headers=hdrs)
                r1 = conn.getresponse()
                assert r1.status == 200
                assert len(json.loads(r1.read())["flows"]) == 1

                for bad_post in (
                    {"flow": {"id": "f1"}},
                    {"flow": {"id": "f1", "steps": "not-a-list"}},
                    {"flow": {"id": "f1", "steps": ["not-a-dict"]}},
                    {"flow": {"id": "", "steps": []}},
                ):
                    conn.request(
                        "POST", "/api/flows", body=json.dumps(bad_post), headers=hdrs
                    )
                    resp = conn.getresponse()
                    resp.read()
                    assert resp.status == 400

                conn.request("DELETE", "/api/flows", body=json.dumps({}), headers=hdrs)
                r_del = conn.getresponse()
                r_del.read()
                assert r_del.status == 400

                conn.request(
                    "GET", "/api/flows", headers={"X-Floorplan-Token": state.token}
                )
                r_get = conn.getresponse()
                flows = json.loads(r_get.read())["flows"]
                assert [f["id"] for f in flows] == ["f1"]
            finally:
                conn.close()

    @pytest.mark.parametrize(
        "bad_payload",
        [
            {"nodes": 123, "files": []},
            {"nodes": ["not-a-dict"], "files": []},
            {"nodes": [{}], "files": []},
            {"nodes": [], "files": "not-a-list"},
            {"nodes": [], "files": {"bad": 1}},
            {"nodes": [], "files": [{}]},
            {"nodes": [], "files": [], "project": "bad"},
            {"nodes": [], "files": [], "edges": "bad"},
            {"nodes": [], "files": [], "routes": [{}]},
            {"nodes": [], "files": [], "links": 42},
            {"nodes": [], "files": [], "flows": ["bad"]},
        ],
    )
    def test_graph_from_bytes_rejects_malformed_shapes(
        self, bad_payload: dict[str, Any]
    ) -> None:
        raw = json.dumps(bad_payload).encode("utf-8")
        with pytest.raises(floorplan_query.QueryError, match="not a floorplan graph"):
            floorplan_query.graph_from_bytes(raw, Path("graph.json"))

    def test_overview_handles_missing_project_key(self) -> None:
        q = floorplan_query.GraphQuery({"nodes": [], "files": []})
        overview = q.overview()
        assert overview["project"] == ""
        assert overview["counts"] == {"files": 0, "endpoints": 0}


class TestInitDocsAndFormatFixes:
    """lu init symlink/pyproject guards, lu docs corrupt UTF-8, and ask/init NO_FORMAT."""

    def test_init_refuses_symlinked_default_targets(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        outside = tmp_path / "outside"
        outside.mkdir()
        victim_toml = outside / "pwn.toml"
        victim_agents = outside / "pwn_agents.md"
        victim_agents.write_text("KEEP_ME\n", encoding="utf-8")

        ws = tmp_path / "ws"
        ws.mkdir()
        (ws / "DEMOPRG.cbl").write_text(_SIMPLE_COBOL, encoding="utf-8")
        (ws / "lucille.toml").symlink_to(victim_toml)
        (ws / "AGENTS.md").symlink_to(victim_agents)

        rc = cobol_api.main(["init", "--no-warm", "--no-hooks", str(ws)])
        assert rc == 2
        assert "is outside the checkout" in capsys.readouterr().err
        assert not victim_toml.exists()
        assert victim_agents.read_text(encoding="utf-8") == "KEEP_ME\n"

    def test_init_refuses_symlinked_claude_dir_when_hooks_enabled(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        outside = tmp_path / "outside"
        outside.mkdir()
        ws = tmp_path / "ws"
        ws.mkdir()
        (ws / "DEMOPRG.cbl").write_text(_SIMPLE_COBOL, encoding="utf-8")
        (ws / ".claude").symlink_to(outside)

        rc = cobol_api.main(["init", "--no-warm", str(ws)])
        assert rc == 2
        assert "is outside the checkout" in capsys.readouterr().err
        assert not (outside / "settings.json").exists()

    def test_init_does_not_shadow_pyproject_tool_lucille(self, tmp_path: Path) -> None:
        ws = tmp_path / "ws"
        ws.mkdir()
        (ws / "DEMOPRG.cbl").write_text(_SIMPLE_COBOL, encoding="utf-8")
        (ws / "pyproject.toml").write_text(
            '[tool.lucille.cobol.project]\ncopybook_path = ["cpy"]\n',
            encoding="utf-8",
        )

        rc = cobol_api.main(["init", "--no-warm", "--no-hooks", str(ws)])
        assert rc == 0
        assert not (ws / "lucille.toml").exists()

    def test_init_still_writes_lucille_toml_when_pyproject_has_no_lucille_table(
        self, tmp_path: Path
    ) -> None:
        ws = tmp_path / "ws"
        ws.mkdir()
        (ws / "DEMOPRG.cbl").write_text(_SIMPLE_COBOL, encoding="utf-8")
        (ws / "pyproject.toml").write_text(
            '[project]\nname = "demo"\n',
            encoding="utf-8",
        )

        rc = cobol_api.main(["init", "--no-warm", "--no-hooks", str(ws)])
        assert rc == 0
        assert (ws / "lucille.toml").is_file()

    def test_docs_write_regenerates_corrupt_non_utf8_marked_page(
        self, tmp_path: Path
    ) -> None:
        out = tmp_path / "docs"
        out.mkdir()
        (out / "index.md").write_bytes(
            (MARKER + "\n").encode("utf-8") + b"\xff\xfe corrupt\n"
        )
        fresh = f"{MARKER}\n# Application documentation\n"
        counts = docs_cli.write(out, {"index.md": fresh})
        assert counts == {"written": 1, "unchanged": 0, "removed": 0}
        assert (out / "index.md").read_text(encoding="utf-8") == fresh

    def test_init_and_ask_reject_json_flag(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        ws = tmp_path / "ws"
        ws.mkdir()
        (ws / "DEMOPRG.cbl").write_text(_SIMPLE_COBOL, encoding="utf-8")

        rc_init = cobol_api.main(
            ["init", "--no-warm", "--no-hooks", "--dry-run", "--json", str(ws)]
        )
        err_init = capsys.readouterr().err
        assert rc_init == 2
        assert "--json" in err_init

        rc_ask = cobol_api.main(
            ["ask", "--root", str(ws), "--json", "What does CUST-BAL touch?"]
        )
        err_ask = capsys.readouterr().err
        assert rc_ask == 2
        assert "--json" in err_ask
