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


def test_mock_ui_round3_concurrency_bookdirs_errors_escaping_and_contrast() -> None:
    """Verify Round 3 mock UI fixes: v.busy concurrency guard, bookDirs copybook
    filter, non-2xx JSON { error } parsing, hk() data attributes, and .mk-why contrast."""
    import shutil
    import subprocess

    from lucille.workspace.floorplan import page

    node = shutil.which("node")
    if node is None:
        return
    source = (Path(page.__file__).parent / "ui" / "90-mock.js").read_text("utf-8")
    script = (
        """
const assert = require('assert');
const esc = (s) => String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
const injectedStyles = [];
let panelFn = null;
const fetchCalls = [];
let nextFetch = null;
const progPath = 'cbl/O"R<D>.cbl';

const graph = {
  files: [
    { p: progPath, l: 'COBOL', kind: 'program' },
    { p: 'cpy/ORDREC.cpy', l: 'COBOL', kind: 'copybook' },
    { p: 'procs/MYPROC.prc', l: 'JCL', kind: 'proc' },
    { p: 'maps/ORDMAP.bms', l: 'BMS', kind: 'bms' },
  ],
  links: [
    { a: 'f:' + progPath, b: 'f:cpy/ORDREC.cpy', k: 'import' },
    { a: 'f:' + progPath, b: 'f:procs/MYPROC.prc', k: 'import' },
    { a: 'f:' + progPath, b: 'f:maps/ORDMAP.bms', k: 'import' },
    { a: 'f:' + progPath, b: 'f:inc/UNLISTED.cpy', k: 'import' },
  ],
};

function makeControl(tag, attrs = {}, parentRow = null) {
  const listeners = {};
  const el = {
    tagName: tag.toUpperCase(),
    id: attrs.id || '',
    attrs,
    value: attrs.value || 'happy',
    disabled: 'disabled' in attrs,
    hasAttribute(k) { return Object.prototype.hasOwnProperty.call(attrs, k); },
    closest(sel) { return sel === '[data-mk-id]' ? parentRow : null; },
    addEventListener(ev, fn) { (listeners[ev] ||= []).push(fn); },
    fire(ev, e = {}) {
      const evObj = { preventDefault() {}, stopPropagation() {}, target: el, ...e };
      (listeners[ev] || []).forEach((fn) => fn(evObj));
    },
  };
  return el;
}

function makePanel(htmlInit) {
  let bodyHtml = htmlInit;
  let controls = [];
  const parseBody = () => {
    controls = [];
    const rowRe = /<div class="mk-row[^"]*" data-mk-id="([^"]*)">([\\s\\S]*?)<\\/div>\\s*(?=<div class="mk-row|<\\/div>)/g;
    let rm;
    while ((rm = rowRe.exec(bodyHtml)) !== null) {
      const row = { dataset: { mkId: rm[1].replace(/&quot;/g, '"').replace(/&gt;/g, '>').replace(/&lt;/g, '<').replace(/&amp;/g, '&') } };
      const btnRe = /<button\\b([^>]*)>/g;
      let bm;
      while ((bm = btnRe.exec(rm[2])) !== null) {
        const attrs = {};
        for (const m of bm[1].matchAll(/([\\w-]+)(?:="([^"]*)")?/g)) attrs[m[1]] = m[2] ?? '';
        controls.push(makeControl('button', attrs, row));
      }
    }
    const topBtnRe = /<button\\b([^>]*)>/g;
    let tm;
    while ((tm = topBtnRe.exec(bodyHtml)) !== null) {
      if (tm[1].includes('data-mk-real') || tm[1].includes('data-mk-mock')) continue;
      const attrs = {};
      for (const m of tm[1].matchAll(/([\\w-]+)(?:="([^"]*)")?/g)) attrs[m[1]] = m[2] ?? '';
      controls.push(makeControl('button', attrs, null));
    }
    const selMatch = bodyHtml.match(/<select\\b([^>]*)>/);
    if (selMatch) {
      const attrs = {};
      for (const m of selMatch[1].matchAll(/([\\w-]+)(?:="([^"]*)")?/g)) attrs[m[1]] = m[2] ?? '';
      controls.push(makeControl('select', attrs, null));
    }
  };
  parseBody();
  const bodyEl = {
    get innerHTML() { return bodyHtml; },
    set innerHTML(v) { bodyHtml = String(v); parseBody(); },
  };
  return {
    isConnected: true,
    dataset: { mk: progPath },
    querySelector(sel) {
      if (sel === '[data-mk-body]') return bodyEl;
      if (sel === '#mk-sc') return controls.find((c) => c.id === 'mk-sc') || null;
      if (sel === '[data-mk-result]') return { scrollIntoView() {} };
      return null;
    },
    querySelectorAll(sel) {
      const parts = sel.split(',').map((s) => s.trim());
      return controls.filter((c) => parts.some((p) => p.startsWith('[') && c.hasAttribute(p.slice(1, -1))));
    },
  };
}

globalThis.document = {
  head: { appendChild(el) { if (el.textContent) injectedStyles.push(el.textContent); } },
  createElement: () => ({ textContent: '' }),
  querySelectorAll: () => [],
};
globalThis.fetch = async (path, opts) => {
  fetchCalls.push({ path, body: JSON.parse(opts.body) });
  return nextFetch(path, opts);
};
globalThis.window = {
  FLOORPLAN_SERVER: { token: 'tok' },
  Floorplan: {
    graph, h: esc, hk: esc, exported: false,
    addPanelSection: (w, fn) => { if (w === 'item') panelFn = fn; },
  },
};
"""
        + source
        + """
(async () => {
  // 1. .mk-why uses var(--text-3) for readable contrast.
  const css = injectedStyles.join('\\n');
  assert(/\\.mk-why\\s*\\{[^}]*color:\\s*var\\(--text-3\\)/.test(css), '.mk-why must use var(--text-3)');

  // 2. hk() escapes data-mk attribute on the panel root.
  const sec = panelFn('f:' + progPath);
  assert(sec && sec.html.includes('data-mk="cbl/O&quot;R&lt;D&gt;.cbl"'), 'data-mk escaped via hk()');
  const bodyMatch = sec.html.match(/<div data-mk-body>([\\s\\S]*)<\\/div><\\/div>$/);
  const panelEl = makePanel(bodyMatch[1]);
  sec.bind(panelEl);

  // 3. Non-2xx JSON { error } parsing & plain-text fallback.
  nextFetch = async () => ({ ok: false, status: 400, text: async () => JSON.stringify({ error: 'Custom mock failure' }) });
  panelEl.querySelectorAll('[data-mk-load]')[0].fire('click');
  await new Promise((r) => setImmediate(r));
  assert(panelEl.querySelector('[data-mk-body]').innerHTML.includes('Custom mock failure'));

  nextFetch = async () => ({ ok: false, status: 500, text: async () => '<html>bad gateway</html>' });
  panelEl.querySelectorAll('[data-mk-load]')[0].fire('click');
  await new Promise((r) => setImmediate(r));
  assert(panelEl.querySelector('[data-mk-body]').innerHTML.includes('The map server answered 500.'));

  // 4. v.busy concurrency guard during load(), bookDirs copybook-only filter, and hk() on data-mk-id.
  let resolveLoad;
  nextFetch = () => new Promise((r) => { resolveLoad = r; });
  const beforeLoad = fetchCalls.length;
  panelEl.querySelectorAll('[data-mk-load]')[0].fire('click');
  assert.strictEqual(panelEl.querySelectorAll('[data-mk-load]')[0].disabled, true);
  panelEl.querySelectorAll('[data-mk-load]')[0].fire('click');
  assert.strictEqual(fetchCalls.length, beforeLoad + 1, 'duplicate load blocked while busy');

  const depId = 'call:SUB"A<1>';
  resolveLoad({
    ok: true,
    status: 200,
    text: async () => JSON.stringify({
      dependencies: [{ id: depId, kind: 'call', name: 'SUB', lines: [10], real: { source: 'SUB.cbl' } }],
      problems: [],
      unsupported: [],
    }),
  });
  await new Promise((r) => setImmediate(r));
  const loadedHtml = panelEl.querySelector('[data-mk-body]').innerHTML;
  assert(loadedHtml.includes('data-mk-id="call:SUB&quot;A&lt;1&gt;"'), 'data-mk-id escaped via hk()');
  assert(loadedHtml.includes('--extra-copybook-path cpy'), 'copybook dir kept');
  assert(loadedHtml.includes('--extra-copybook-path inc'), 'unlisted import defaults to copybook');
  assert(!loadedHtml.includes('--extra-copybook-path procs'), 'proc dir excluded');
  assert(!loadedHtml.includes('--extra-copybook-path maps'), 'bms dir excluded');

  // 5. v.busy concurrency guard during generate() blocks gen, real/mock toggles, all/none, and scenario select.
  let resolveGen;
  nextFetch = () => new Promise((r) => { resolveGen = r; });
  const beforeGen = fetchCalls.length;
  panelEl.querySelectorAll('[data-mk-gen]')[0].fire('click');
  const v = window.FloorplanMocks.views.get(progPath);
  assert.strictEqual(v.busy, true);
  assert.strictEqual(panelEl.querySelectorAll('[data-mk-gen]')[0].disabled, true);
  assert.strictEqual(panelEl.querySelector('#mk-sc').disabled, true);
  panelEl.querySelectorAll('[data-mk-gen]')[0].fire('click');
  panelEl.querySelectorAll('[data-mk-all]')[0].fire('click');
  panelEl.querySelectorAll('[data-mk-real]')[0].fire('click');
  panelEl.querySelector('#mk-sc').value = 'all';
  panelEl.querySelector('#mk-sc').fire('change');
  assert.strictEqual(fetchCalls.length, beforeGen + 1, 'duplicate generate blocked while busy');
  assert.strictEqual(v.real.size, 0, 'real set unchanged while busy');
  assert.strictEqual(v.scenarios, 'happy', 'scenarios unchanged while busy');

  resolveGen({ ok: true, status: 200, text: async () => JSON.stringify({ ok: true, testCases: 1, cutFile: 'a.cut' }) });
  await new Promise((r) => setImmediate(r));
  assert.strictEqual(v.busy, false);
})().catch((e) => { console.error(e); process.exit(1); });
"""
    )
    subprocess.run([node, "-e", script], capture_output=True, text=True, check=True)
