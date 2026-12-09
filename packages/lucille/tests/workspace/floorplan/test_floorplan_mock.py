"""The map's "Unit test with mocks" panel: a COBOL program's dependencies and
a `.cut` suite generated with the picked ones kept real
(design/mock/2026-11-26-floorplan-mock-picker-design.md)."""

from __future__ import annotations

import http.client
import json
import sys
import threading
import urllib.error
import urllib.request
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from lucille.workspace.floorplan import mocks, serve
from lucille.workspace.floorplan.cli import main
from lucille.workspace.floorplan.page import render_page
from lucille.workspace.floorplan.query import load_graph


@pytest.fixture(autouse=True)
def _lucille_under_test(monkeypatch: pytest.MonkeyPatch) -> None:
    # Not whichever `lucille` is first on PATH (an older release, the binary).
    monkeypatch.setattr(
        mocks,
        "lucille_command",
        lambda repo=None: [sys.executable, "-P", "-m", "lucille"],
    )


@pytest.fixture
def built(repo: Path) -> Path:
    assert main(["build", str(repo), "--no-progress"]) == 0
    return repo


@pytest.fixture
def graph(built: Path) -> dict[str, Any]:
    return load_graph(built / ".lucille" / "floorplan" / "graph.json")


@pytest.fixture
def server(built: Path) -> Iterator[serve.MapServer]:
    state = serve.MapServer(built, built / ".lucille" / "floorplan", None)
    http = serve.start(state, 0)
    threading.Thread(target=http.serve_forever, daemon=True).start()
    try:
        yield state
    finally:
        http.stopping.set()
        http.shutdown()
        http.server_close()


def _post(
    state: serve.MapServer, path: str, body: dict[str, Any], token: bool = True
) -> Any:
    headers = {"content-type": "application/json"}
    if token:
        headers["x-floorplan-token"] = state.token
    request = urllib.request.Request(
        f"http://127.0.0.1:{state.port}{path}",
        data=json.dumps(body).encode(),
        headers=headers,
    )
    with urllib.request.urlopen(request, timeout=300) as reply:
        return json.loads(reply.read())


def test_programs_are_what_the_scan_calls_cobol_programs(
    graph: dict[str, Any],
) -> None:
    kinds = {f["p"]: f["kind"] for f in graph["files"]}
    assert kinds["cbl/ORDMAIN.cbl"] == "program"
    assert kinds["cpy/ORDREC.cpy"] == "copybook"
    assert mocks.programs(graph) == {"cbl/ORDMAIN.cbl", "cbl/ORDCALC.cbl"}
    assert mocks.copybook_dirs(graph, "cbl/ORDMAIN.cbl") == ["cpy"]
    assert mocks.copybook_dirs(graph, "cbl/ORDCALC.cbl") == []


def test_dependencies_over_http(server: serve.MapServer) -> None:
    doc = _post(server, "/api/mock/dependencies", {"program": "cbl/ORDMAIN.cbl"})
    deps = {d["id"]: d for d in doc["dependencies"]}
    assert deps["call:ORDCALC"]["real"] == {"source": "ORDCALC.cbl"}
    assert "no NOWHERE.cbl" in deps["call:NOWHERE"]["real"]["reason"]
    assert doc["realable"] == ["call:ORDCALC"]
    # The copybook folder came from the map, and the command carries it.
    assert doc["problems"] == []
    assert doc["command"] == [
        "mock",
        "generate",
        "cbl/ORDMAIN.cbl",
        "--extra-copybook-path",
        "cpy",
        "--real",
        "cbl/ORDCALC.cbl",
    ]


def test_generate_keeps_the_picked_ones_real(
    server: serve.MapServer, built: Path
) -> None:
    body = {"program": "cbl/ORDMAIN.cbl", "real": ["call:ORDCALC"]}
    done = _post(server, "/api/mock/generate", body)
    assert done["ok"], done
    assert done["command"] == (
        "lu mock generate cbl/ORDMAIN.cbl --extra-copybook-path cpy "
        "--real cbl/ORDCALC.cbl"
    )
    cut = built / done["cutFile"]
    text = cut.read_text()
    assert 'USE REAL CALL "ORDCALC"' in text
    assert 'MOCK CALL "NOWHERE"' in text
    assert done["testCases"] >= 1
    assert done["lint"].startswith("lu mock lint cbl/ORDMAIN.cbl --cut ")
    # Again: the suite is there, and Overwrite (force) replaces it.
    again = _post(server, "/api/mock/generate", body)
    assert again["exists"] is True and not again["ok"]
    forced = _post(server, "/api/mock/generate", {**body, "force": True})
    assert forced["ok"]
    assert forced["command"].endswith("--force")


@pytest.mark.parametrize("layout", ["suite beside the program", "outside src"])
def test_a_relative_suite_path_is_read_against_the_repository(
    built: Path,
    graph: dict[str, Any],
    layout: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Both make generate answer a path relative to its cwd (the repository):
    # an existing cbl/ORDMAIN.cut is the default suite, and a src/ folder
    # leaves cbl/ outside the source root (nothing to mirror under tests/).
    force = layout == "suite beside the program"
    if force:
        (built / "cbl" / "ORDMAIN.cut").write_text('TESTSUITE "OLD"\n')
    else:
        (built / "src").mkdir()
    # The server runs from wherever it was started.
    monkeypatch.chdir(built / "cbl")
    done = mocks.generate(built, graph, {"program": "cbl/ORDMAIN.cbl", "force": force})
    assert done["ok"], done
    assert done["cutFile"] == "cbl/ORDMAIN.cut"
    assert done["lint"].endswith("--cut cbl/ORDMAIN.cut --extra-copybook-path cpy")
    assert "TESTCASE" in (built / "cbl" / "ORDMAIN.cut").read_text()


def test_a_suite_outside_the_repository_stays_absolute(tmp_path: Path) -> None:
    outside = (tmp_path / "elsewhere" / "P.cut").resolve()
    repo = tmp_path / "repo"
    assert mocks._relative(str(outside), repo) == str(outside)
    assert mocks._relative("", repo) is None
    assert mocks._relative(None, repo) is None


def test_everything_mocked_by_default(server: serve.MapServer, built: Path) -> None:
    done = _post(server, "/api/mock/generate", {"program": "cbl/ORDMAIN.cbl"})
    assert done["ok"], done
    text = (built / done["cutFile"]).read_text()
    assert 'MOCK CALL "ORDCALC"' in text and "USE REAL" not in text


@pytest.mark.parametrize(
    ("body", "said"),
    [
        ({"program": "cpy/ORDREC.cpy"}, "is not a COBOL program on this map"),
        ({"program": "../outside.cbl"}, "is not a COBOL program on this map"),
        (
            {"program": "cbl/ORDMAIN.cbl", "real": ["call:NOWHERE"]},
            "cannot keep call:NOWHERE real",
        ),
        ({"program": "cbl/ORDMAIN.cbl", "real": ["file:X"]}, "cannot keep file:X real"),
        ({"program": "cbl/ORDMAIN.cbl", "real": "call:ORDCALC"}, "must be a list"),
        (
            {"program": "cbl/ORDMAIN.cbl", "scenarios": "most"},
            "scenarios must be one of",
        ),
    ],
)
def test_generate_refuses(
    server: serve.MapServer, body: dict[str, Any], said: str
) -> None:
    assert said in _post(server, "/api/mock/generate", body)["error"]


def test_dependencies_refuses_what_is_not_a_program(server: serve.MapServer) -> None:
    doc = _post(server, "/api/mock/dependencies", {"program": "jcl/ORDJOB.jcl"})
    assert "not a COBOL program" in doc["error"]


def test_a_token_is_needed(server: serve.MapServer) -> None:
    with pytest.raises(urllib.error.HTTPError, match="403"):
        _post(
            server,
            "/api/mock/dependencies",
            {"program": "cbl/ORDMAIN.cbl"},
            token=False,
        )


def test_one_mock_command_at_a_time(built: Path, graph: dict[str, Any]) -> None:
    assert mocks._RUNNING.acquire(blocking=False)
    try:
        with pytest.raises(mocks.MockError, match="Another mock command is running"):
            mocks.dependencies(built, graph, {"program": "cbl/ORDMAIN.cbl"})
    finally:
        mocks._RUNNING.release()


def test_a_child_that_does_not_answer_json(
    built: Path, graph: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        mocks, "lucille_command", lambda repo: [sys.executable, "-c", "print('boom')"]
    )
    with pytest.raises(mocks.MockError, match="boom"):
        mocks.dependencies(built, graph, {"program": "cbl/ORDMAIN.cbl"})


def test_a_child_that_cannot_start(
    built: Path, graph: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        mocks, "lucille_command", lambda repo: [str(built / "no-such-lucille")]
    )
    with pytest.raises(mocks.MockError, match="could not be started"):
        mocks.dependencies(built, graph, {"program": "cbl/ORDMAIN.cbl"})


def test_the_page_carries_the_panel(graph: dict[str, Any]) -> None:
    page = render_page(graph, {"token": "t"})
    assert "Unit test with mocks" in page
    assert "/api/mock/generate" in page


@pytest.mark.parametrize(
    ("path", "token", "status"),
    [
        ("/api/mock/dependencies", False, "403"),
        ("/api/nowhere", True, "404"),
        ("/api/mock/dependencies", True, "413"),
    ],
)
def test_a_refused_request_still_gets_its_answer(
    server: serve.MapServer, path: str, token: bool, status: str
) -> None:
    # The body of a refused request is never read. Closed with it unread, the
    # connection is reset and on Windows the client loses the answer
    # (ConnectionAbortedError instead of the status); repeated, as the race is.
    body = {"program": "x" * 900_000}
    for _ in range(20):
        with pytest.raises(urllib.error.HTTPError, match=status):
            _post(server, path, body, token=token)


def test_a_refused_request_says_the_connection_closes(
    server: serve.MapServer,
) -> None:
    conn = http.client.HTTPConnection("127.0.0.1", server.port, timeout=30)
    try:
        conn.request("POST", "/api/mock/dependencies", body=b'{"program": "x"}')
        reply = conn.getresponse()
        assert reply.status == 403
        assert reply.getheader("Connection") == "close"
    finally:
        conn.close()
