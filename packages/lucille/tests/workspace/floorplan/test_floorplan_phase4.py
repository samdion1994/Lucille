"""Phase 4: map queries, what is kept between builds, the served map and
the MCP tool."""

from __future__ import annotations

import json
import os
import sys
import threading
import urllib.error
import urllib.request
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from lucille.workspace.agent import CobolTools, ProjectConfig, Workspace, select_tools
from lucille.workspace.agent.envelope import ToolError
from lucille.workspace.floorplan import agents, saved, serve
from lucille.workspace.floorplan.cli import main
from lucille.workspace.floorplan.query import GraphQuery, QueryError, load_graph

FAKE_CLAUDE = """\
import json, sys
if "--version" in sys.argv:
    print("9.9.9 (Claude Code)")
    sys.exit(0)
question = sys.stdin.read()
if question == "fail":
    print(json.dumps({"type": "result", "is_error": True, "result": "Not logged in"}))
    sys.exit(1)
if question == "noisy":
    sys.stderr.write("x" * 300000)
    sys.stderr.flush()
if question == "crash":
    sys.stderr.write("boom")
    sys.exit(3)
allowed = sys.argv[sys.argv.index("--allowedTools") + 1]
tool = {"type": "tool_use", "name": "Bash", "input": {"command": allowed[5:-3] + " find orders"}}
print(json.dumps({"type": "assistant", "message": {"content": [tool]}}))
print(json.dumps({"type": "result", "session_id": "s1", "result": "```json\\n"
    + json.dumps({"title": "T", "answer": question, "items": []}) + "\\n```"}))
"""


@pytest.fixture
def built(repo: Path) -> Path:
    assert main(["build", str(repo), "--no-progress"]) == 0
    return repo / ".lucille" / "floorplan"


def test_queries(built: Path) -> None:
    q = GraphQuery(load_graph(built))
    assert [b["id"] for b in q.find("ordmain")][0] == "f:cbl/ORDMAIN.cbl"
    assert q.find("") == []
    assert [b["id"] for b in q.find("ordmain", kind="endpoint")] == ["r:0"]
    assert q.find("zzzz") == []
    assert q.norm_id("TRAN ORD1") == "r:0"
    assert q.norm_id("./cbl/ORDMAIN.cbl") == "f:cbl/ORDMAIN.cbl"
    assert q.norm_id("programs") == "n:programs"
    shown = q.show("cbl/ORDMAIN.cbl")
    assert shown["module"]["id"] == "n:programs"
    assert shown["endpoints"][0]["path"] == "ORD1"
    assert any(d["id"] == "f:cbl/ORDCALC.cbl" for d in shown["dependsOn"])
    part = q.show("programs")
    assert part["size"]["files"] == 2 and part["endpoints"] == 1
    assert q.show("TRAN ORD1")["file"]["id"] == "f:cbl/ORDMAIN.cbl"
    trail = q.path("TRAN ORD1", "cbl/ORDCALC.cbl")
    assert trail["found"] and trail["hops"][0]["via"] == "call"
    assert not q.path("cbl/ORDCALC.cbl", "TRAN ORD1")["found"]
    overview = q.overview()
    assert overview["counts"] == {"files": 6, "endpoints": 1}
    with pytest.raises(QueryError):
        q.show("nope")
    with pytest.raises(QueryError):
        q.run("sideways", [])


def test_query_command(built: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["query", str(built), "show", "TRAN ORD1"]) == 0
    assert json.loads(capsys.readouterr().out)["routePath"] == "ORD1"
    assert main(["query", str(built), "show", "nope"]) == 1
    assert "Unknown id" in json.loads(capsys.readouterr().out)["error"]
    assert main(["query", str(built / "missing"), "overview"]) == 1


def test_saved_flows_dismissals_and_recent_work(
    repo: Path, built: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    saved.write_json(
        built / saved.CUSTOM_FLOWS,
        {
            "flows": [
                {
                    "id": "mine",
                    "title": "Mine",
                    "steps": [
                        {"ref": "route:TRAN ORD1"},
                        {"ref": "f:cbl/ORDMAIN.cbl"},
                        {"ref": "f:gone.cbl"},
                    ],
                },
                {"id": "short", "steps": [{"ref": "n:programs"}]},
            ]
        },
    )
    graph = json.loads((built / "graph.json").read_text())
    issue = next(
        i for i in graph["health"]["issues"] if i["id"] == "scan:missing-program"
    )
    saved.write_json(
        built / saved.DISMISSED,
        {"dismissed": [{"id": issue["id"], "locations": ["cbl/ORDMAIN.cbl:9"]}]},
    )
    saved.write_json(
        built / saved.RECENT,
        {
            "updatedAt": "2026-11-24T00:00:00Z",
            "tasks": [
                {
                    "title": "Add ORDCALC",
                    "items": [
                        {"ref": "cbl/ORDCALC.cbl", "change": "new", "note": "n"},
                        {"ref": "nowhere"},
                    ],
                }
            ],
        },
    )
    (repo / "cbl" / "ORDCALC.cbl").write_text(
        (repo / "cbl" / "ORDCALC.cbl").read_text() + "      * edited\n"
    )
    capsys.readouterr()
    assert main(["build", str(repo), "--no-progress"]) == 0
    report = capsys.readouterr().out
    assert "1 step(s) in custom-flows.json" in report
    assert "recent-work.json: 1 ref(s)" in report
    graph = json.loads((built / "graph.json").read_text())
    mine = next(f for f in graph["flows"] if f["id"] == "mine")
    assert mine["custom"] and [s["ref"] for s in mine["steps"]] == [
        "r:0",
        "f:cbl/ORDMAIN.cbl",
    ]
    assert not any(f["id"] == "short" for f in graph["flows"])
    assert graph["health"]["summary"]["low"] == 0
    assert graph["health"]["dismissed"][0]["id"] == issue["id"]
    recent = graph["recent"]
    assert [t["title"] for t in recent["tasks"]] == [
        "Add ORDCALC",
        "Changed since the last map",
    ]
    assert {(i["id"], i["task"]) for i in recent["items"]} == {
        ("f:cbl/ORDCALC.cbl", 0),
        ("f:cbl/ORDCALC.cbl", 1),
    }


def test_bad_saved_files_are_warnings(built: Path) -> None:
    (built / saved.CUSTOM_FLOWS).write_text("not json")
    warnings: list[str] = []
    graph = load_graph(built)
    saved.add_custom_flows(built, graph, warnings)
    assert warnings == ['custom-flows.json needs a "flows" list; it was ignored']
    assert saved.dismissal_for({"id": "x", "severity": "low"}, []) is False
    dismissed = [{"id": "x", "severity": "high"}]
    assert saved.dismissal_for({"id": "x", "severity": "low"}, dismissed) is False


def test_stale_descriptions(repo: Path, built: Path) -> None:
    saved.write_json(
        built / "descriptions" / "mine.json",
        {"files": {"cbl/ORDCALC.cbl": {"name": "Calc", "d": "Works out totals."}}},
    )
    assert main(["build", str(repo), "--no-progress"]) == 0  # records it
    # changed, still a program (a member with no PROGRAM-ID is a copybook)
    calc = repo / "cbl" / "ORDCALC.cbl"
    calc.write_text(calc.read_text() + "      * changed\n")
    warnings: list[str] = []
    out = built
    found = {"cbl/ORDCALC.cbl": {"name": "Calc", "d": "Works out totals."}}
    from lucille.workspace.floorplan.scan_data import load_scan

    assert main(["build", str(repo), "--no-progress"]) == 0
    now = saved.snapshot(load_scan(out / ".cache" / "scan.db"))
    assert saved.stale_descriptions(out, found, now) == ["cbl/ORDCALC.cbl"]
    assert main(["describe", str(repo), "--no-progress"]) == 0
    sheet = (out / ".cache" / "worksheets" / "programs.md").read_text()
    assert "Described as: Works out totals." in sheet
    assert saved.stale_descriptions(out, found, now) == []
    found["cbl/ORDCALC.cbl"]["d"] = "Something else."
    assert saved.stale_descriptions(out, found, now) == warnings


# ---- the served map ----


@pytest.fixture
def server(built: Path, repo: Path, tmp_path: Path) -> Iterator[serve.MapServer]:
    if sys.platform == "win32":
        pytest.skip("the stand-in CLI is a Python script run by path")
    fake = tmp_path / "claude.py"
    fake.write_text(FAKE_CLAUDE)
    state = serve.MapServer(repo, built, agents.find_claude(str(fake)), "m1")
    http = serve.start(state, 0)
    threading.Thread(target=http.serve_forever, daemon=True).start()
    yield state
    http.stopping.set()
    http.shutdown()
    http.server_close()


def _call(
    state: serve.MapServer,
    path: str,
    body: Any = None,
    method: str | None = None,
    token: str | None = None,
    host: str | None = None,
    origin: str | None = None,
) -> tuple[int, str]:
    headers = {"content-type": "application/json"}
    if origin:
        headers["Origin"] = origin
    if token is not False:
        headers["x-floorplan-token"] = token or state.token
    if host:
        headers["Host"] = host
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        f"http://127.0.0.1:{state.port}{path}",
        data=data,
        method=method,
        headers=headers,
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as res:
            return res.status, res.read().decode()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode()


def _events(text: str) -> list[tuple[str, Any]]:
    out = []
    for block in text.strip().split("\n\n"):
        lines = dict(line.split(": ", 1) for line in block.splitlines() if ": " in line)
        out.append((lines.get("event", ""), json.loads(lines.get("data", "null"))))
    return out


def test_served_page_and_guards(server: serve.MapServer) -> None:
    status, page = _call(server, "/", token=False)
    assert status == 200 and "window.FLOORPLAN_SERVER" in page
    assert server.token in page and '"exported"' not in page
    assert "ui/50-cloud.js" not in page
    assert _call(server, "/api/health", token="wrong")[0] == 403
    assert _call(server, "/", host="evil.example:80")[0] == 403
    assert _call(server, "/api/health", host="evil.example:80")[0] == 403
    assert _call(server, "/nothing", token=False)[0] == 404
    assert _call(server, "/api/nothing")[0] == 404
    status, body = _call(server, "/api/health")
    assert json.loads(body)["version"] == "9.9.9 (Claude Code)"
    assert json.loads(_call(server, "/api/status")[1])["tabs"] == 0


def test_served_flows_dismissals_and_export(server: serve.MapServer) -> None:
    flow = {"id": "f1", "title": "F", "steps": [{"ref": "n:programs"}]}
    assert json.loads(_call(server, "/api/flows", {"flow": flow}, "POST")[1])["flows"]
    assert json.loads(_call(server, "/api/flows")[1])["flows"][0]["id"] == "f1"
    _call(server, "/api/flows", {"id": "f1"}, "DELETE")
    assert json.loads(_call(server, "/api/flows")[1])["flows"] == []
    assert _call(server, "/api/health/dismissed", {}, "POST")[0] == 400
    record = {"id": "scan:x", "locations": ["a:1"], "severity": "low", "reason": "r"}
    listed = json.loads(_call(server, "/api/health/dismissed", record, "POST")[1])
    assert listed["dismissed"][0]["reason"] == "r"
    assert json.loads(_call(server, "/api/health/dismissed")[1])["dismissed"]
    extra = [{"id": "x", "steps": [{"ref": "n:a"}, {"ref": "n:b"}]}]
    status, page = _call(
        server, "/api/export", {"include": ["health"], "flows": extra}, "POST"
    )
    assert (
        status == 200
        and '"exported"' in page
        and "window.FLOORPLAN_SERVER=" not in page
    )
    status, page = _call(
        server, "/api/export", {"include": ["flows"], "flows": extra}, "POST"
    )
    assert '"id":"x"' in page


def test_served_asks(server: serve.MapServer) -> None:
    args = server.ask_args({"question": "q", "session": "s0"})
    assert "--resume=s0" in args and args[args.index("--model") + 1] == "m1"
    assert any(
        a.startswith("Bash(") and "floorplan query .lucille/floorplan" in a
        for a in args
    )
    # credentials under the home folder stay unreadable whatever the repo says
    denied = args[
        args.index("--disallowedTools") + 1 : args.index("--strict-mcp-config")
    ]
    home = Path.home().as_posix().rstrip("/")
    assert f"Read(/{home}/.ssh/**)" in denied
    assert f"Read(/{home}/.aws/**)" in denied
    assert len(denied) == 2 + len(agents.SECRET_PATHS)
    events = _events(
        _call(server, "/api/ask", {"question": "what is ORD1?"}, "POST")[1]
    )
    kinds = [e for e, _ in events]
    assert kinds == ["start", "progress", "answer"]
    assert events[1][1]["text"] == 'Searching the map for "orders"'
    assert events[2][1]["answer"] == "what is ORD1?"
    assert events[2][1]["session"] == "s1"
    failed = _events(_call(server, "/api/ask", {"question": "fail"}, "POST")[1])
    assert failed[-1] == (
        "failure",
        {"code": "not_logged_in", "message": "Not logged in"},
    )
    crashed = _events(_call(server, "/api/ask", {"question": "crash"}, "POST")[1])
    assert crashed[-1][1]["message"] == "boom"
    changed = _events(_call(server, "/api/ask", {"mode": "change"}, "POST")[1])
    assert changed[-1][0] == "failure"
    assert _call(server, "/api/cancel", {}, "POST")[0] == 204


def test_api_needs_token_and_same_origin(server: serve.MapServer) -> None:
    """The guards a web page on another site would hit: no token, a token
    from another origin (a page cannot read ours, but say it guessed one),
    a wrong token in the events stream's query string."""
    here = f"http://127.0.0.1:{server.port}"
    assert _call(server, "/api/health", token=False)[0] == 403
    assert _call(server, "/api/health", origin="https://evil.example")[0] == 403
    assert _call(server, "/api/health", origin="null")[0] == 403
    assert _call(server, "/api/health", origin=here)[0] == 200
    assert _call(server, "/api/events?token=wrong", token=False)[0] == 403
    # the query-string token is for the events stream only
    assert _call(server, f"/api/health?token={server.token}", token=False)[0] == 403


def test_reload_and_stop(server: serve.MapServer, built: Path) -> None:
    sent: list[str] = []
    server.tabs.append(lambda m: sent.append(m) is None)
    server.tabs.append(lambda m: False)
    assert not server.reload_if_changed()
    graph = load_graph(built)
    graph["project"]["name"] = "renamed"
    (built / "graph.json").write_text(json.dumps(graph))
    os.utime(built / "graph.json", (1, 1))
    assert server.reload_if_changed()
    assert sent == ["event: reload\ndata: {}\n\n"] and len(server.tabs) == 1
    assert "renamed map" in server.page
    saved.write_json(built / serve.STATE, {"pid": 2**30, "url": "u"})
    assert serve.stop(built) == "the map server was not running"
    assert not (built / serve.STATE).exists()


def test_no_cli_and_helpers(built: Path, repo: Path) -> None:
    state = serve.MapServer(repo, built, None)
    sent: list[tuple[str, Any]] = []
    state.ask({"question": "q"}, lambda e, d: sent.append((e, d)) is None)
    assert sent[0][1]["code"] == "cli_missing"
    assert state.settings()["cli"] is False
    assert agents.find_claude(str(built / "missing")) in (
        None,
        agents.find_claude(None),
    )
    assert agents.parse_answer({"result": "plain"})["answer"] == "plain"
    assert agents.parse_answer({"structured_output": {"title": "x"}}) == {"title": "x"}
    assert agents.fail_code("HTTP 429") == "rate_limited"
    assert (
        agents.describe_tool("Grep", {"pattern": "X"}, repo) == 'Searching code for "X"'
    )
    assert agents.describe_tool("Glob", {"pattern": "*"}, repo) == "Listing *"
    assert (
        agents.describe_tool("Read", {"file_path": str(repo.resolve() / "a")}, repo)
        == "Reading a"
    )
    assert agents.describe_tool("Bash", {"command": "ls"}, repo) == "Running a command"
    assert agents.describe_tool("Other", {}, repo) == "Other"


def test_serve_command_needs_a_map(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["serve", str(tmp_path)]) == 2
    assert "build it first" in capsys.readouterr().err


# ---- the MCP tool ----


def test_mcp_floorplan_map_refuses_a_linked_map(tmp_path: Path) -> None:
    from lucille.workspace.agent.envelope import ToolError

    root, away = tmp_path / "root", tmp_path / "away"
    (root / ".lucille").mkdir(parents=True)
    away.mkdir()
    (away / "graph.json").write_text("{}", encoding="utf-8")
    (root / ".lucille" / "floorplan").symlink_to(away, target_is_directory=True)
    tools = CobolTools(Workspace(root, ProjectConfig()))
    with pytest.raises(ToolError, match="leads outside the root"):
        tools.floorplan_map("overview")


def test_mcp_floorplan_map(repo: Path, built: Path) -> None:
    workspace = Workspace(repo, ProjectConfig())
    tools = CobolTools(workspace)
    found = tools.floorplan_map("find", query="ordmain")
    assert found["answer"]["items"][0]["id"] == "f:cbl/ORDMAIN.cbl"
    assert found["answer"]["map_scanned_at"]
    assert tools.floorplan_map("show", id="TRAN ORD1")["answer"]["routePath"] == "ORD1"
    trail = tools.floorplan_map("path", id="TRAN ORD1", to="cbl/ORDCALC.cbl")
    assert trail["answer"]["found"]
    reach = tools.floorplan_map("impact", id="cbl/ORDCALC.cbl")["answer"]
    assert reach["target"]["ref"] == "f:cbl/ORDCALC.cbl"
    assert tools.floorplan_map("crud", id="PROD.ORDERS")["answer"]
    with pytest.raises(ToolError):
        tools.floorplan_map("show", id="nope")
    with pytest.raises(ToolError):
        tools.floorplan_map("impact", id="nope")
    for command in ("impact", "crud"):
        with pytest.raises(ToolError, match="name a member or store"):
            tools.floorplan_map(command, id="  ")
    assert "floorplan_map" in select_tools("auto", workspace)
    (built / "graph.json").unlink()
    assert "floorplan_map" not in select_tools("auto", workspace)
    with pytest.raises(ToolError, match="lu floorplan build"):
        tools.floorplan_map("overview")


def test_mcp_floorplan_map_crud_takes_limit(tmp_path: Path) -> None:
    (tmp_path / ".lucille" / "floorplan").mkdir(parents=True)
    stores = [{"name": f"T{i}", "kind": "table", "ref": ""} for i in range(3)]
    graph = {
        "nodes": [],
        "files": {},
        "crud": {
            "members": [{"name": "PGM", "ref": "f:PGM.cbl", "kind": "program"}],
            "stores": stores,
            "cells": [[0, i, "R", []] for i in range(3)],
        },
    }
    (tmp_path / ".lucille" / "floorplan" / "graph.json").write_text(
        json.dumps(graph), "utf-8"
    )
    tools = CobolTools(Workspace(tmp_path, ProjectConfig()))
    found = tools.floorplan_map("crud", id="PGM", limit=2)
    assert [s["name"] for s in found["answer"]["stores"]] == ["T0", "T1"]
    assert found["truncated"] == [{"field": "stores", "shown": 2, "total": 3}]
    assert len(tools.floorplan_map("crud", id="PGM")["answer"]["stores"]) == 3


def test_mcp_floorplan_map_kind_is_checked(repo: Path, built: Path) -> None:
    # #392: an unknown kind, or the "function" type find's own items carry,
    # gave an empty answer with no error.
    tools = CobolTools(Workspace(repo, ProjectConfig()))

    def ids(kind: str | None) -> list[str]:
        found = tools.floorplan_map("find", query="ord", kind=kind)
        return [item["id"] for item in found["answer"]["items"]]

    symbols = ids("symbol")
    assert symbols
    assert ids("function") == symbols
    assert ids("FILE") == ids("file") != []
    assert ids("") == ids(None) == ids("  ")
    with pytest.raises(ToolError, match="module, file, endpoint, symbol, function"):
        tools.floorplan_map("find", query="ord", kind="files")
    # a kind is find's filter: the other commands never read it
    assert tools.floorplan_map("show", id="TRAN ORD1", kind="program")["answer"]


def test_find_external_kind_is_only_outside_parts(built: Path) -> None:
    q = GraphQuery(load_graph(built))
    modules = q.find("ord", kind="module")
    outside = q.find("ord", kind="External")
    assert outside and {b["type"] for b in outside} == {"external"}
    assert modules and {b["type"] for b in modules} == {"module"}
    assert {b["id"] for b in outside}.isdisjoint({b["id"] for b in modules})


def test_query_command_kind(built: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["query", str(built), "find", "ord", "--kind", "FUNCTION"]) == 0
    items = json.loads(capsys.readouterr().out)
    assert items and {i["type"] for i in items} == {"function"}
    assert main(["query", str(built), "find", "ord", "--kind", "files"]) != 0


def test_events_stream_reloads(server: serve.MapServer) -> None:
    import http.client
    import time

    con = http.client.HTTPConnection("127.0.0.1", server.port, timeout=10)
    con.request("GET", f"/api/events?token={server.token}")
    res = con.getresponse()
    assert res.status == 200
    assert res.readline() == b"retry: 1000\n"
    for _ in range(50):
        if server.tabs:
            break
        time.sleep(0.05)
    server.broadcast("reload", {})
    # a new tab also gets the current graph's sha and the refresh status
    # (three lines each), in either order with the reload
    lines = [res.readline() for _ in range(10)]
    assert b"event: graph\n" in lines
    assert b"event: refresh\n" in lines
    assert b"event: reload\n" in lines
    con.close()


def test_review_fixes(server: serve.MapServer, built: Path) -> None:
    # a body over the limit, or a bad length, is refused rather than emptied
    big = {"flow": {"id": "f", "steps": [{"ref": "x" * 60_000}]}}
    assert _call(server, "/api/flows", big, "POST")[0] == 413
    import http.client

    con = http.client.HTTPConnection("127.0.0.1", server.port, timeout=10)
    con.putrequest("POST", "/api/flows")
    con.putheader("x-floorplan-token", server.token)
    con.putheader("Content-Length", "-1")
    con.endheaders()
    assert con.getresponse().status == 400
    con.close()
    # a CLI that writes a lot to stderr still answers
    events = _events(_call(server, "/api/ask", {"question": "noisy"}, "POST")[1])
    assert events[-1][0] == "answer"
    # cancel stops only the questions whose tab went away
    killed: list[str] = []

    class Child:
        def __init__(self, name: str) -> None:
            self.name = name

        def kill(self) -> None:
            killed.append(self.name)

    server.running = {
        1: (Child("gone"), lambda: True),
        2: (Child("kept"), lambda: False),
    }  # type: ignore[dict-item]
    server.cancel()
    assert killed == ["gone"]
    server.cancel(everything=True)
    assert killed == ["gone", "gone", "kept"]
    server.running = {}
    # --stop signals only a server that answers as the one recorded
    record = {"pid": os.getpid(), "port": server.port, "token": server.token}
    assert serve._serving(record)
    assert not serve._serving({**record, "pid": os.getpid() + 1})
    saved.write_json(built / serve.STATE, {**record, "pid": os.getpid() + 1})
    assert serve.stop(built) == "the map server was not running"


def test_saved_symbol_steps_and_unique_flow_ids(repo: Path, built: Path) -> None:
    graph = load_graph(built)
    job = next(f for f in graph["files"] if f["p"] == "jcl/ORDJOB.jcl")
    name = job["s"][0][0]
    saved.write_json(
        built / saved.CUSTOM_FLOWS,
        {
            "flows": [
                {
                    "id": "steps",
                    "steps": [
                        {"ref": f"sym:jcl/ORDJOB.jcl#{name}"},
                        {"ref": "f:cbl/ORDMAIN.cbl"},
                    ],
                }
            ]
        },
    )
    (repo / "prod").mkdir()
    (repo / "prod" / "ORDJOB.jcl").write_text((repo / "jcl" / "ORDJOB.jcl").read_text())
    assert main(["build", str(repo), "--no-progress"]) == 0
    graph = load_graph(built)
    flow = next(f for f in graph["flows"] if f["id"] == "steps")
    assert flow["steps"][0]["ref"] == "s:jcl/ORDJOB.jcl#0"
    ids = [f["id"] for f in graph["flows"]]
    assert len(ids) == len(set(ids)) and "job.ORDJOB-2" in ids
    q = GraphQuery(graph)
    assert len(q.find("ord", limit=0)) == 1
    assert len(q.find("ord", limit=-5)) == 1


def test_find_module_excludes_external_nodes() -> None:
    graph = {
        "project": {"name": "demo"},
        "nodes": [
            {"id": "billing", "label": "Billing Core", "kind": "module"},
            {"id": "ext-billing", "label": "Billing External", "kind": "external"},
        ],
        "files": [],
    }
    q = GraphQuery(graph)
    modules = q.find("billing", kind="module")
    assert [m["id"] for m in modules] == ["n:billing"]
    assert all(m["type"] == "module" for m in modules)
    externals = q.find("billing", kind="external")
    assert [m["id"] for m in externals] == ["n:ext-billing"]
    assert all(m["type"] == "external" for m in externals)
    both = q.find("billing")
    assert {m["id"] for m in both} == {"n:billing", "n:ext-billing"}
