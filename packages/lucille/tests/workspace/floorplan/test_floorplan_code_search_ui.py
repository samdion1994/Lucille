"""Tests for the workspace-wide Floorplan code search modal (ui/99-code-search.js)."""

from __future__ import annotations

import base64
import hashlib
import json
import re
import shutil
import subprocess
from html.parser import HTMLParser
from pathlib import Path

import pytest

from lucille.workspace.floorplan.graph import build_graph
from lucille.workspace.floorplan.page import LUCILLE_UI, render_page
from lucille.workspace.floorplan.scan_data import load_scan

CODE_SEARCH_JS = LUCILLE_UI / "99-code-search.js"

_CSP_RE = re.compile(
    r'<meta\s+http-equiv="Content-Security-Policy"[^>]+content="([^"]+)"'
)


class _ScriptExtractor(HTMLParser):
    """Collect raw inline ``<script>`` bodies without regex HTML filtering."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self._in_script = False
        self._chunks: list[str] = []
        self.scripts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() == "script":
            self._in_script = True
            self._chunks = []

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() == "script" and self._in_script:
            self.scripts.append("".join(self._chunks))
            self._chunks = []
            self._in_script = False

    def handle_data(self, data: str) -> None:
        if self._in_script:
            self._chunks.append(data)


def _extract_scripts(html: str) -> list[str]:
    parser = _ScriptExtractor()
    parser.feed(html)
    parser.close()
    return parser.scripts


def _assert_all_scripts_csp_hashed(html: str) -> None:
    csp_match = _CSP_RE.search(html)
    assert csp_match is not None
    csp = csp_match.group(1)
    assert "connect-src 'self'" in csp

    script_bodies = _extract_scripts(html)
    assert any("/* ui/99-code-search.js */" in body for body in script_bodies)
    for body in script_bodies:
        norm = body.replace("\r\n", "\n").replace("\r", "\n")
        digest = base64.b64encode(
            hashlib.sha256(norm.encode("utf-8")).digest()
        ).decode()
        assert f"'sha256-{digest}'" in csp


def _node_run(script: str) -> dict[str, object]:
    """Execute *script* under Node.js and return the JSON payload printed to stdout."""
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    proc = subprocess.run(
        [node, "-"],
        input=script,
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=20,
    )
    assert proc.returncode == 0, (
        f"node failed ({proc.returncode}):\n"
        f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    )
    return json.loads(proc.stdout)


def test_code_search_bundled_and_csp_hashed(db: Path, repo: Path) -> None:
    """99-code-search.js is bundled when code_viewer=True with valid CSP hashes."""
    graph = build_graph(load_scan(db), repo)
    html = render_page(
        graph,
        server={
            "token": "test-token",
            "source": True,
            "sourceGrep": True,
            "graphSha": "sha-5678",
        },
        code_viewer=True,
    )

    assert 'window.FLOORPLAN_FEATURES={"codeViewer":true};' in html
    assert "/* ui/99-code-search.js */" in html
    assert "window.ZL_OPEN_CODE_SEARCH" in html
    assert "window.ZL_CODE_SEARCH" in html
    _assert_all_scripts_csp_hashed(html)


def test_code_search_always_bundled_by_default_with_csp_hashes(
    db: Path, repo: Path
) -> None:
    """Default render_page(graph) (code_viewer=False) STILL bundles 99-code-search.js with valid CSP hashes."""
    graph = build_graph(load_scan(db), repo)
    html = render_page(graph)

    assert 'window.FLOORPLAN_FEATURES={"codeViewer":false};' in html
    assert "/* ui/98-code-viewer.js */" not in html
    assert "/* ui/99b-sequence-view.js */" not in html
    assert "/* ui/99b-sequence-view.css */" not in html
    assert "/* ui/99-code-search.js */" in html
    assert "window.ZL_OPEN_CODE_SEARCH" in html
    assert "window.ZL_CODE_SEARCH" in html
    _assert_all_scripts_csp_hashed(html)


def test_code_search_static_csp_and_no_forbidden_patterns() -> None:
    """99-code-search.js obeys strict CSP (no inline handlers, eval, external URLs)."""
    src = CODE_SEARCH_JS.read_text("utf-8")
    assert not re.search(
        r"\bon(?:click|change|input|keydown|keyup|mouseover|error)\s*=",
        src,
        re.IGNORECASE,
    )
    assert "javascript:" not in src
    assert "eval(" not in src
    assert "new Function" not in src
    assert not re.search(r"https?://", src)
    assert "</script" not in src.lower()


def test_code_search_js_syntax_valid() -> None:
    """99-code-search.js parses cleanly with `node --check`."""
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    proc = subprocess.run(
        [node, "--check", str(CODE_SEARCH_JS)],
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=15,
    )
    assert proc.returncode == 0, proc.stderr


_HARNESS_PRELUDE = r"""
const fs = require('fs');
const vm = require('vm');

function makeEl(tag) {
  const attrs = new Map();
  const classes = new Set();
  const listeners = new Map();
  const children = [];
  const el = {
    tagName: String(tag || 'DIV').toUpperCase(),
    id: '',
    hidden: false,
    disabled: false,
    tabIndex: 0,
    value: '',
    textContent: '',
    _innerHTML: '',
    dataset: {},
    isConnected: true,
    offsetParent: {},
    children,
    parentNode: null,
    classList: {
      add(...cs) { cs.forEach((c) => classes.add(c)); },
      remove(...cs) { cs.forEach((c) => classes.delete(c)); },
      toggle(c, force) {
        if (force === undefined) {
          if (classes.has(c)) { classes.delete(c); return false; }
          classes.add(c); return true;
        }
        if (force) classes.add(c); else classes.delete(c);
        return Boolean(force);
      },
      contains(c) { return classes.has(c); },
    },
    setAttribute(k, v) {
      attrs.set(k, String(v));
      if (k === 'id') { el.id = String(v); byId.set(el.id, el); }
    },
    getAttribute(k) { return attrs.has(k) ? attrs.get(k) : null; },
    removeAttribute(k) { attrs.delete(k); },
    appendChild(c) {
      children.push(c);
      c.parentNode = el;
      if (c.id) byId.set(c.id, c);
      return c;
    },
    removeChild(c) {
      const idx = children.indexOf(c);
      if (idx >= 0) children.splice(idx, 1);
      c.parentNode = null;
      return c;
    },
    _listeners: listeners,
    addEventListener(ev, fn) {
      if (!listeners.has(ev)) listeners.set(ev, []);
      listeners.get(ev).push(fn);
    },
    dispatch(evName, evObj) {
      const ev = Object.assign(
        { target: el, preventDefault() {}, stopPropagation() {}, stopImmediatePropagation() {} },
        evObj || {},
      );
      for (const fn of (listeners.get(evName) || [])) fn(ev);
      return ev;
    },
    click(extra) {
      return el.dispatch('click', extra);
    },
    focus() { document.activeElement = el; el._focused = (el._focused || 0) + 1; },
    select() { el._selected = (el._selected || 0) + 1; },
    scrollIntoView() { el._scrolled = (el._scrolled || 0) + 1; },
    contains(other) {
      return other === el || children.some((c) => c === other || (c.contains && c.contains(other)));
    },
    closest(sel) {
      let cur = el;
      while (cur) {
        if (sel === '[hidden]' && cur.hidden) return cur;
        if (sel.startsWith('.') && cur.classList && cur.classList.contains(sel.slice(1))) return cur;
        if (sel.startsWith('[data-') && sel.endsWith(']')) {
          const key = sel.slice(6, -1).replace(/-([a-z])/g, (_, ch) => ch.toUpperCase());
          if (cur.dataset && cur.dataset[key] !== undefined) return cur;
        }
        cur = cur.parentNode;
      }
      return null;
    },
    querySelector(sel) {
      const mRole = sel.match(/^\[data-role="([^"]+)"\]$/);
      if (mRole) {
        if (!el._roles) el._roles = new Map();
        if (!el._roles.has(mRole[1])) {
          const name = mRole[1];
          const tagGuess = name === 'input' ? 'input' : name === 'domain-select' ? 'select' : 'div';
          const child = makeEl(tagGuess);
          child.dataset.role = name;
          if (name === 'dialog') {
            child.setAttribute('role', 'dialog');
            child.setAttribute('aria-modal', 'true');
            child.setAttribute('aria-label', 'Search workspace code');
          }
          el.appendChild(child);
          el._roles.set(name, child);
        }
        return el._roles.get(mRole[1]);
      }
      const mAct = sel.match(/^\[data-act="([^"]+)"\]$/);
      if (mAct) {
        if (!el._acts) el._acts = new Map();
        if (!el._acts.has(mAct[1])) {
          const child = makeEl('button');
          child.dataset.act = mAct[1];
          if (mAct[1] === 'clear') child.hidden = true;
          el.appendChild(child);
          el._acts.set(mAct[1], child);
        }
        return el._acts.get(mAct[1]);
      }
      return null;
    },
    querySelectorAll(sel) {
      if (sel.includes('input:not') && el.dataset && el.dataset.role === 'dialog') {
        const out = [];
        const modalRoot = el.parentNode || el;
        const inp = modalRoot._roles && modalRoot._roles.get('input');
        const caseBtn = modalRoot._acts && modalRoot._acts.get('toggle-case');
        const wordBtn = modalRoot._acts && modalRoot._acts.get('toggle-word');
        const regexBtn = modalRoot._acts && modalRoot._acts.get('toggle-regex');
        const closeBtn = modalRoot._acts && modalRoot._acts.get('close');
        const domSel = modalRoot._roles && modalRoot._roles.get('domain-select');
        for (const c of [inp, caseBtn, wordBtn, regexBtn, closeBtn, domSel]) {
          if (c && !c.hidden && !c.disabled) out.push(c);
        }
        return out;
      }
      if (sel === '.zl-cs-row' && el._renderedRows) {
        return el._renderedRows;
      }
      return [];
    },
    get innerHTML() { return el._innerHTML; },
    set innerHTML(v) {
      el._innerHTML = String(v);
      // Parse rendered .zl-cs-row items so syncActiveRowDom() can update real mock rows
      if (el.dataset && el.dataset.role === 'results') {
        const rows = [];
        const rowRe = /class="zl-cs-row([^"]*)"[^>]*id="([^"]+)"[^>]*data-flat-idx="(\d+)"[^>]*data-path="([^"]*)"[^>]*data-line="(\d+)"/g;
        let m;
        while ((m = rowRe.exec(el._innerHTML)) !== null) {
          const r = makeEl('div');
          r.id = m[2];
          r.classList.add('zl-cs-row');
          if (m[1].includes('is-active')) r.classList.add('is-active');
          r.dataset.flatIdx = m[3];
          r.dataset.path = m[4];
          r.dataset.line = m[5];
          r.parentNode = el;
          rows.push(r);
        }
        el._renderedRows = rows;
      }
    },
  };
  return el;
}

const byId = new Map();
const head = makeEl('head');
const body = makeEl('body');
const document = {
  head,
  body,
  activeElement: body,
  createElement(tag) { return makeEl(tag); },
  getElementById(id) { return byId.get(id) || null; },
  addEventListener() {},
};

const winListeners = new Map();
const openCodeCalls = [];
const revealed = [];

const graph = {
  nodes: [
    { id: 'area.orders', label: 'Orders', parent: '' },
    { id: 'area.billing', label: 'Billing', parent: '' },
    { id: 'dir.cbl', label: 'COBOL', parent: 'area.orders' },
    { id: 'ext.db2', label: 'DB2', parent: '' },
  ],
  files: [
    {
      p: 'cbl/ORDMAIN.cbl',
      name: 'ORDMAIN',
      l: 'COBOL',
      kind: 'program',
      n: 'dir.cbl',
      d: 'Main order intake processor',
      s: [['2000-VALIDATE-ORDER', 'paragraph', 45]],
    },
    {
      p: 'cpy/ORDREC.cpy',
      name: 'ORDREC',
      l: 'COBOL',
      kind: 'copybook',
      n: 'area.orders',
      d: 'Order master record layout',
    },
    {
      p: 'jcl/NIGHTORD.jcl',
      name: 'NIGHTORD',
      l: 'JCL',
      kind: 'job',
      n: 'area.orders',
      d: 'Nightly order batch stream',
    },
    {
      p: 'pl1/BILLCALC.pli',
      name: 'BILLCALC',
      l: 'PL/I',
      kind: 'program',
      n: 'area.billing',
      d: 'Billing invoice calculator',
    },
    {
      p: 'asm/HEXUTIL.asm',
      name: 'HEXUTIL',
      l: 'assembler',
      kind: 'program',
      n: 'area.billing',
      d: 'Hex conversion helper',
    },
    {
      p: 'defs/ORDERS.ddl',
      name: 'ORDERS',
      l: 'definition',
      kind: 'ddl',
      n: 'area.orders',
      d: 'Orders DB2 table DDL',
    },
  ],
  rules: {
    'cbl/ORDMAIN.cbl': {
      rules: [
        ['Reject orders with negative TOTAL-AMT', 'validation', 96, 'high', '2000-VALIDATE-ORDER', ''],
      ],
    },
  },
  code: {
    'cbl/ORDMAIN.cbl': {
      calls: [['ORDCALC', [120], 'cbl/ORDCALC.cbl', 'CALL']],
      copies: [['ORDREC', [18], 'cpy/ORDREC.cpy']],
      data: [['ORDERS_TBL', 'table', 'UPDATE', [140]]],
    },
  },
  datasets: [
    {
      name: 'PROD.ORDERS',
      layouts: [
        {
          name: 'ORDREC',
          source: {
            path: 'cpy/ORDREC.cpy',
            line: 10,
            text: '       01  ORD-REC.\n           05  ORD-CREDIT-LIMIT PIC S9(7)V99 COMP-3.',
          },
        },
      ],
    },
  ],
  devres: [
    {
      name: 'ORDERS_TBL',
      kind: 'ddl',
      file: 'defs/ORDERS.ddl',
      schema: {
        source: 'defs/ORDERS.ddl',
        text: 'CREATE TABLE ORDERS_TBL (\n  ORDER_UUID CHAR(36) NOT NULL\n);',
      },
    },
  ],
};

const escHtml = (s) => String(s ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
const escAttr = (s) => escHtml(s).replace(/"/g, '&quot;').replace(/'/g, '&#39;');

const storageMap = new Map();
const fakeLocalStorage = {
  getItem(k) { return storageMap.has(k) ? storageMap.get(k) : null; },
  setItem(k, v) { storageMap.set(k, String(v)); },
  removeItem(k) { storageMap.delete(k); },
};

const window = {
  document,
  localStorage: fakeLocalStorage,
  FLOORPLAN_SERVER: __SERVER_JSON__,
  Floorplan: {
    graph,
    h: escHtml,
    hk: escAttr,
    reveal(id) { revealed.push(id); },
  },
  ZL_OPEN_CODE(path, opts) { openCodeCalls.push({ path, opts }); },
  addEventListener(ev, fn) {
    if (!winListeners.has(ev)) winListeners.set(ev, []);
    winListeners.get(ev).push(fn);
  },
};

const timers = [];
let nextTimerId = 1;
function fakeSetTimeout(fn, ms) {
  const id = nextTimerId++;
  timers.push({ id, fn, ms, cleared: false });
  return id;
}
function fakeClearTimeout(id) {
  for (const t of timers) if (t.id === id) t.cleared = true;
}
function flushTimers() {
  for (const t of timers) {
    if (!t.cleared) {
      t.cleared = true;
      t.fn();
    }
  }
}
const drain = () => new Promise((r) => setImmediate(r));

const abortedSignals = [];
class FakeAbortController {
  constructor() {
    this.signal = { aborted: false, listeners: [] };
  }
  abort() {
    this.signal.aborted = true;
    abortedSignals.push(this.signal);
    for (const fn of this.signal.listeners) fn();
  }
}

const fetchCalls = [];
let fetchHandler = async () => ({
  ok: true,
  status: 200,
  async json() { return { results: [], totalMatches: 0, filesMatched: 0, filesScanned: 0, truncated: false }; },
});

async function fakeFetch(url, opts) {
  fetchCalls.push({ url, opts });
  return fetchHandler(url, opts);
}

const ctx = {
  window,
  document,
  URLSearchParams,
  AbortController: FakeAbortController,
  fetch: fakeFetch,
  setTimeout: fakeSetTimeout,
  clearTimeout: fakeClearTimeout,
  console,
};
vm.createContext(ctx);
vm.runInContext(fs.readFileSync(__JS_PATH__, 'utf8'), ctx);
const modal = document.getElementById('zl-code-search');
const dialogEl = document.getElementById('zl-code-search-modal');
const elInput = modal.querySelector('[data-role="input"]');
const elCaseBtn = modal.querySelector('[data-act="toggle-case"]');
const elWordBtn = modal.querySelector('[data-act="toggle-word"]');
const elRegexBtn = modal.querySelector('[data-act="toggle-regex"]');
const elCloseBtn = modal.querySelector('[data-act="close"]');
const elClearBtn = modal.querySelector('[data-act="clear"]');
const elLangPills = modal.querySelector('[data-role="lang-pills"]');
const elDomainSelect = modal.querySelector('[data-role="domain-select"]');
const elOfflineBanner = modal.querySelector('[data-role="offline-banner"]');
const elErrorBanner = modal.querySelector('[data-role="error-banner"]');
const elSummary = modal.querySelector('[data-role="summary"]');
const elModePill = modal.querySelector('[data-role="mode-pill"]');
const elResults = modal.querySelector('[data-role="results"]');
const elHdr = modal.querySelector('[data-role="hdr"]');
"""


def _build_harness(body: str, *, server: dict[str, object] | None) -> str:
    prelude = _HARNESS_PRELUDE.replace(
        "__JS_PATH__", json.dumps(str(CODE_SEARCH_JS))
    ).replace("__SERVER_JSON__", json.dumps(server))
    return f"{prelude}\n(async () => {{\n{body}\n}})().catch((e) => {{ console.error(e); process.exit(1); }});\n"


def test_live_grep_fetch_filters_navigation_and_open_code() -> None:
    """Live grep sends auth header & params, renders grouped matches, navigates with arrows & Enter."""
    script = _build_harness(
        r"""
        fetchHandler = async (url, opts) => {
          return {
            ok: true,
            status: 200,
            async json() {
              return {
                query: 'ORDCALC',
                caseSensitive: false,
                regex: false,
                lang: '',
                domain: '',
                results: [
                  {
                    path: 'cbl/ORDMAIN.cbl',
                    name: 'ORDMAIN',
                    language: 'COBOL',
                    kind: 'program',
                    totalInFile: 2,
                    matches: [
                      { line: 96, start: 17, end: 24, text: "           CALL 'ORDCALC' USING ORD-REC." },
                      { line: 120, start: 17, end: 24, text: "           CALL 'ORDCALC' USING ALT-REC." },
                    ],
                  },
                  {
                    path: 'jcl/NIGHTORD.jcl',
                    name: 'NIGHTORD',
                    language: 'JCL',
                    kind: 'job',
                    totalInFile: 1,
                    matches: [
                      { line: 12, start: 19, end: 26, text: '//STEP020 EXEC PGM=ORDCALC' },
                    ],
                  },
                ],
                totalMatches: 3,
                filesMatched: 2,
                filesScanned: 6,
                truncated: false,
              };
            },
          };
        };

        const filters = window.ZL_CODE_SEARCH._internal.getFilters();
        const trigger = makeEl('button');
        trigger.focus();

        window.ZL_OPEN_CODE_SEARCH('ORDCALC', { triggerEl: trigger });
        await drain();

        const firstCall = fetchCalls[0];
        const summaryAfterLoad = elSummary.textContent;
        const resultsHtml = elResults.innerHTML;
        const activeAfterLoad = window.ZL_CODE_SEARCH._internal.getState().activeIdx;
        const ariaDesc0 = elInput.getAttribute('aria-activedescendant');

        // ArrowDown twice -> reaches JCL match (index 2)
        const d1 = window.ZL_CODE_SEARCH.handleKeydown({ key: 'ArrowDown', preventDefault() {}, stopImmediatePropagation() {} });
        const d2 = window.ZL_CODE_SEARCH.handleKeydown({ key: 'ArrowDown', preventDefault() {}, stopImmediatePropagation() {} });
        const activeAfterDown = window.ZL_CODE_SEARCH._internal.getState().activeIdx;
        const ariaDesc2 = elInput.getAttribute('aria-activedescendant');

        // ArrowUp once -> back to index 1 (ORDMAIN L120)
        const u1 = window.ZL_CODE_SEARCH.handleKeydown({ key: 'ArrowUp', preventDefault() {}, stopImmediatePropagation() {} });
        const activeAfterUp = window.ZL_CODE_SEARCH._internal.getState().activeIdx;

        // Shift+Enter opens code viewer without closing search modal
        const se = window.ZL_CODE_SEARCH.handleKeydown({ key: 'Enter', shiftKey: true, preventDefault() {}, stopImmediatePropagation() {} });
        const stillOpenAfterShiftEnter = window.ZL_CODE_SEARCH.isOpen();

        // Plain Enter closes modal and calls ZL_OPEN_CODE(path, { line, query, highlight, context })
        const en = window.ZL_CODE_SEARCH.handleKeydown({ key: 'Enter', shiftKey: false, preventDefault() {}, stopImmediatePropagation() {} });
        const openAfterEnter = window.ZL_CODE_SEARCH.isOpen();

        // Toggle Case, Regex, Language pill (COBOL), and Domain select
        window.ZL_OPEN_CODE_SEARCH();
        const preservedQuery = window.ZL_CODE_SEARCH._internal.getState().query;
        const preservedFlatCount = window.ZL_CODE_SEARCH._internal.getState().flatCount;

        elCaseBtn.click();
        await Promise.resolve();
        elRegexBtn.click();
        await Promise.resolve();
        // Simulate clicking COBOL pill via delegation
        const cobolPill = makeEl('button');
        cobolPill.dataset.lang = 'COBOL';
        elLangPills.dispatch('click', { target: cobolPill });
        await Promise.resolve();
        // Simulate changing domain select
        elDomainSelect.value = 'area.orders';
        elDomainSelect.dispatch('change');
        await Promise.resolve();

        const lastUrl = fetchCalls[fetchCalls.length - 1].url;

        console.log(JSON.stringify({
          langLabels: filters.langPills.map((p) => p.label),
          domainIds: filters.domainOptions.map((d) => d.id),
          offlineHidden: elOfflineBanner.hidden,
          modePillHidden: elModePill.hidden,
          firstUrl: firstCall.url,
          authHeader: firstCall.opts.headers['X-Floorplan-Token'],
          summaryAfterLoad,
          resultsHtml,
          activeAfterLoad,
          ariaDesc0,
          d1, d2, u1, se, en,
          activeAfterDown,
          ariaDesc2,
          activeAfterUp,
          stillOpenAfterShiftEnter,
          openAfterEnter,
          openCodeCalls,
          preservedQuery,
          preservedFlatCount,
          lastUrl,
        }));
        """,
        server={"token": "tok-live-99", "source": True, "sourceGrep": True},
    )
    out = _node_run(script)

    assert out["langLabels"] == [
        "All",
        "COBOL",
        "Copybook",
        "JCL",
        "PL/I",
        "HLASM",
        "SQL",
        "Definition",
    ]
    assert out["domainIds"] == ["area.billing", "area.orders"]
    assert out["offlineHidden"] is True
    assert out["modePillHidden"] is True
    assert out["authHeader"] == "tok-live-99"
    assert "/api/source/grep?" in str(out["firstUrl"])
    assert "q=ORDCALC" in str(out["firstUrl"])
    assert "limit=200" in str(out["firstUrl"])
    assert "3 matches in 2 files" in str(out["summaryAfterLoad"])
    html = str(out["resultsHtml"])
    assert "L96" in html
    assert '<mark class="zl-cs-mark">ORDCALC</mark>' in html
    assert "cbl/ORDMAIN.cbl" in html
    assert "jcl/NIGHTORD.jcl" in html
    assert 'data-cs-act="split"' in html
    assert 'data-cs-act="map"' in html
    assert out["activeAfterLoad"] == 0
    assert out["ariaDesc0"] == "zl-cs-opt-0"
    assert out["d1"] is True and out["d2"] is True and out["u1"] is True
    assert out["activeAfterDown"] == 2
    assert out["ariaDesc2"] == "zl-cs-opt-2"
    assert out["activeAfterUp"] == 1
    assert out["se"] is True and out["stillOpenAfterShiftEnter"] is True
    assert out["en"] is True and out["openAfterEnter"] is False

    calls = out["openCodeCalls"]
    assert isinstance(calls, list) and len(calls) == 2
    assert calls[0] == {
        "path": "cbl/ORDMAIN.cbl",
        "opts": {
            "line": 120,
            "query": "ORDCALC",
            "highlight": "ORDCALC",
            "context": "Search · ORDCALC",
        },
    }
    assert calls[1] == {
        "path": "cbl/ORDMAIN.cbl",
        "opts": {
            "line": 120,
            "query": "ORDCALC",
            "highlight": "ORDCALC",
            "context": "Search · ORDCALC",
        },
    }
    assert out["preservedQuery"] == "ORDCALC"
    assert out["preservedFlatCount"] == 3
    last_url = str(out["lastUrl"])
    assert "case=1" in last_url
    assert "regex=1" in last_url
    assert "lang=COBOL" in last_url
    assert "domain=area.orders" in last_url


def test_debounce_abort_and_invalid_regex_error() -> None:
    """Typing debounces 180ms, aborts stale fetches, and renders 400 invalid regex errors."""
    script = _build_harness(
        r"""
        let resolvers = [];
        fetchHandler = (url, opts) => {
          if (url.includes('q=%5Bbad')) {
            return Promise.resolve({
              ok: false,
              status: 400,
              async json() {
                return { error: 'Invalid regular expression: unterminated character set', code: 'bad_request' };
              },
            });
          }
          return new Promise((resolve) => {
            resolvers.push({ url, opts, resolve });
          });
        };

        window.ZL_OPEN_CODE_SEARCH();
        elInput.value = 'ORD';
        elInput.dispatch('input');
        const fetchesBeforeDebounce = fetchCalls.length;
        const debounceMs = timers[timers.length - 1].ms;

        // Flush debounce -> first request in flight
        flushTimers();
        const fetchesAfterFirst = fetchCalls.length;
        const firstSignal = fetchCalls[0].opts.signal;

        // Type again and flush -> must abort first request
        elInput.value = 'ORDMAIN';
        elInput.dispatch('input');
        flushTimers();
        const firstAborted = firstSignal.aborted;

        // Resolve stale first response late -> must be ignored
        resolvers[0].resolve({
          ok: true,
          status: 200,
          async json() {
            return {
              results: [{ path: 'stale.cbl', name: 'STALE', language: 'COBOL', matches: [{ line: 1, start: 0, end: 3, text: 'ORD' }], totalInFile: 1 }],
              totalMatches: 1, filesMatched: 1, filesScanned: 1, truncated: false,
            };
          },
        });
        await drain();
        const afterStaleFlatCount = window.ZL_CODE_SEARCH._internal.getState().flatCount;

        // Trigger invalid regex (400 bad_request)
        elRegexBtn.click();
        elInput.value = '[bad';
        elInput.dispatch('input');
        flushTimers();
        await drain();

        console.log(JSON.stringify({
          fetchesBeforeDebounce,
          debounceMs,
          fetchesAfterFirst,
          firstAborted,
          afterStaleFlatCount,
          errorHidden: elErrorBanner.hidden,
          errorHtml: elErrorBanner.innerHTML,
          ariaInvalid: elInput.getAttribute('aria-invalid'),
          hdrInvalid: elHdr.classList.contains('is-invalid'),
        }));
        """,
        server={"token": "tok-1", "source": True, "sourceGrep": True},
    )
    out = _node_run(script)

    assert out["fetchesBeforeDebounce"] == 0
    assert out["debounceMs"] == 180
    assert out["fetchesAfterFirst"] == 1
    assert out["firstAborted"] is True
    assert out["afterStaleFlatCount"] == 0
    assert out["errorHidden"] is False
    assert "Invalid regular expression" in str(out["errorHtml"])
    assert out["ariaInvalid"] == "true"
    assert out["hdrInvalid"] is True


def test_offline_fallback_searches_files_rules_code_and_excerpts() -> None:
    """Offline fallback shows indexed mode pill & banner and searches files, rules, code, datasets, devres."""
    script = _build_harness(
        r"""
        const api = window.ZL_CODE_SEARCH._internal;
        window.ZL_OPEN_CODE_SEARCH('TOTAL-AMT');
        const bannerHidden = elOfflineBanner.hidden;
        const modePillHidden = elModePill.hidden;
        const bannerHtml = modal.innerHTML;
        const ruleSearch = api.searchOffline('TOTAL-AMT');
        const symSearch = api.searchOffline('2000-VALIDATE-ORDER');
        const codeSearch = api.searchOffline('ORDCALC');
        const dsExcerpt = api.searchOffline('ORD-CREDIT-LIMIT');
        const ddlExcerpt = api.searchOffline('ORDER_UUID');
        const langFiltered = api.searchOffline('ORD', { lang: 'JCL' });
        const sqlFiltered = api.searchOffline('ORDER_UUID', { lang: 'SQL' });
        const copybookFiltered = api.searchOffline('ORD-CREDIT-LIMIT', { lang: 'copybook' });
        const domainFiltered = api.searchOffline('BILLCALC', { domain: 'area.billing' });
        const domainMiss = api.searchOffline('BILLCALC', { domain: 'area.orders' });
        const badRegex = api.searchOffline('[unclosed', { regex: true });
        const caseMiss = api.searchOffline('order_uuid', { caseSensitive: true });
        const caseHit = api.searchOffline('ORDER_UUID', { caseSensitive: true });

        console.log(JSON.stringify({
          fetchCount: fetchCalls.length,
          bannerHidden,
          modePillHidden,
          hasExpectedBannerText: bannerHtml.includes('lu floorplan serve --code-viewer'),
          hasModePillHtml: bannerHtml.includes('Indexed graph search'),
          rulePaths: ruleSearch.results.map((r) => [r.path, r.matches[0].line]),
          symPaths: symSearch.results.map((r) => [r.path, r.matches[0].line]),
          codePaths: codeSearch.results.map((r) => [r.path, r.matches[0].line]),
          dsPaths: dsExcerpt.results.map((r) => [r.path, r.matches[0].line]),
          ddlPaths: ddlExcerpt.results.map((r) => [r.path, r.matches[0].line]),
          langFilteredPaths: langFiltered.results.map((r) => r.path),
          sqlFilteredPaths: sqlFiltered.results.map((r) => r.path),
          copybookPaths: copybookFiltered.results.map((r) => r.path),
          domainHitPaths: domainFiltered.results.map((r) => r.path),
          domainMissPaths: domainMiss.results.map((r) => r.path),
          badRegexCode: badRegex.code,
          caseMissTotal: caseMiss.totalMatches,
          caseHitTotal: caseHit.totalMatches,
        }));
        """,
        server=None,
    )
    out = _node_run(script)

    assert out["fetchCount"] == 0
    assert out["bannerHidden"] is False
    assert out["modePillHidden"] is False
    assert out["hasExpectedBannerText"] is True
    assert out["hasModePillHtml"] is True
    assert out["rulePaths"] == [["cbl/ORDMAIN.cbl", 96]]
    assert out["symPaths"] == [["cbl/ORDMAIN.cbl", 45]]
    assert out["codePaths"] == [["cbl/ORDMAIN.cbl", 120]]
    assert out["dsPaths"] == [["cpy/ORDREC.cpy", 11]]
    assert out["ddlPaths"] == [["defs/ORDERS.ddl", 2]]
    assert out["langFilteredPaths"] == ["jcl/NIGHTORD.jcl"]
    assert out["sqlFilteredPaths"] == ["defs/ORDERS.ddl"]
    assert out["copybookPaths"] == ["cpy/ORDREC.cpy"]
    assert out["domainHitPaths"] == ["pl1/BILLCALC.pli"]
    assert out["domainMissPaths"] == []
    assert out["badRegexCode"] == "bad_request"
    assert out["caseMissTotal"] == 0
    assert out["caseHitTotal"] == 1


def test_keyboard_shortcuts_focus_trap_and_backdrop_close() -> None:
    """Ctrl+Shift+F opens, Tab traps focus, Escape & backdrop close and restore focus."""
    script = _build_harness(
        r"""
        const btn = makeEl('button');
        btn.id = 'origin-btn';
        btn.focus();

        // Unrelated key while closed -> not consumed
        const ignored = window.ZL_CODE_SEARCH.handleKeydown({ key: 'Escape' });

        // Ctrl+Shift+F opens modal
        const opened = window.ZL_CODE_SEARCH.handleKeydown({
          key: 'F',
          ctrlKey: true,
          shiftKey: true,
          preventDefault() {},
          stopImmediatePropagation() {},
        });
        const isOpen1 = window.ZL_CODE_SEARCH.isOpen();
        const inputFocused = document.activeElement === elInput;

        // Tab cycles through focusables and wraps around
        const tab1 = window.ZL_CODE_SEARCH.handleKeydown({ key: 'Tab', shiftKey: false, preventDefault() {}, stopImmediatePropagation() {} });
        const focusedAfterTab1 = document.activeElement.dataset.act || document.activeElement.dataset.role;

        // Shift+Tab wraps back to input
        const tabBack = window.ZL_CODE_SEARCH.handleKeydown({ key: 'Tab', shiftKey: true, preventDefault() {}, stopImmediatePropagation() {} });
        const backToInput = document.activeElement === elInput;

        // Escape closes and restores focus to origin-btn
        const escaped = window.ZL_CODE_SEARCH.handleKeydown({ key: 'Escape', preventDefault() {}, stopImmediatePropagation() {} });
        const isOpen2 = window.ZL_CODE_SEARCH.isOpen();
        const restoredFocusId = document.activeElement.id;

        // Reopen and close via backdrop click
        window.ZL_OPEN_CODE_SEARCH('', { triggerEl: btn });
        modal.dispatch('click', { target: modal });
        const isOpen3 = window.ZL_CODE_SEARCH.isOpen();
        const restoredAfterBackdrop = document.activeElement.id;

        console.log(JSON.stringify({
          ignored,
          opened,
          isOpen1,
          inputFocused,
          tab1,
          focusedAfterTab1,
          tabBack,
          backToInput,
          escaped,
          isOpen2,
          restoredFocusId,
          isOpen3,
          restoredAfterBackdrop,
        }));
        """,
        server=None,
    )
    out = _node_run(script)

    assert out["ignored"] is False
    assert out["opened"] is True
    assert out["isOpen1"] is True
    assert out["inputFocused"] is True
    assert out["tab1"] is True
    assert out["focusedAfterTab1"] == "toggle-case"
    assert out["tabBack"] is True
    assert out["backToInput"] is True
    assert out["escaped"] is True
    assert out["isOpen2"] is False
    assert out["restoredFocusId"] == "origin-btn"
    assert out["isOpen3"] is False
    assert out["restoredAfterBackdrop"] == "origin-btn"


def test_xss_escaping_in_snippets_paths_and_errors() -> None:
    """Malicious HTML/script payloads in paths, snippets, and errors are strictly escaped."""
    script = _build_harness(
        r"""
        fetchHandler = async () => ({
          ok: true,
          status: 200,
          async json() {
            return {
              query: '<script>alert(1)</script>',
              results: [
                {
                  path: 'cbl/<img src=x onerror=alert(1)>.cbl',
                  name: '<b>EVIL</b>',
                  language: 'COBOL',
                  kind: 'program',
                  totalInFile: 1,
                  matches: [
                    {
                      line: 7,
                      start: 11,
                      end: 36,
                      text: "           <script>alert(1)</script> 'STR'",
                    },
                  ],
                },
              ],
              totalMatches: 1,
              filesMatched: 1,
              filesScanned: 1,
              truncated: false,
            };
          },
        });

        window.ZL_OPEN_CODE_SEARCH('<script>alert(1)</script>');
        await drain();
        const html = elResults.innerHTML;

        // Also test direct snippet renderer with angle brackets & attributes
        const directSnip = window.ZL_CODE_SEARCH._internal.renderHighlightedSnippet(
          'MOVE "<img src=x onerror=alert(1)>" TO WS-OUT',
          6,
          34,
          'COBOL',
        );

        // Test XSS in server error message
        fetchHandler = async () => ({
          ok: false,
          status: 400,
          async json() {
            return { error: '<img src=x onerror=alert(2)>', code: 'bad_request' };
          },
        });
        window.ZL_OPEN_CODE_SEARCH('bad<script>');
        await drain();
        const errHtml = elErrorBanner.innerHTML;

        console.log(JSON.stringify({ html, directSnip, errHtml }));
        """,
        server={"token": "tok-xss", "source": True, "sourceGrep": True},
    )
    out = _node_run(script)

    html = str(out["html"])
    assert "<script>" not in html
    assert "<img " not in html
    assert "<b>EVIL</b>" not in html
    assert (
        '<mark class="zl-cs-mark">&lt;script&gt;alert(1)&lt;/script&gt;</mark>' in html
    )
    assert "&lt;b&gt;EVIL&lt;/b&gt;" in html

    direct = str(out["directSnip"])
    assert "<img " not in direct
    assert (
        '<mark class="zl-cs-mark">&lt;img src=x onerror=alert(1)&gt;</mark>' in direct
    )

    err_html = str(out["errHtml"])
    assert "<img " not in err_html
    assert "&lt;img src=x onerror=alert(2)&gt;" in err_html


def test_open_opts_click_activation_clear_and_network_errors() -> None:
    """Label-based opts resolve cleanly, row/header clicks open code, clear resets, and network errors show cleanly."""
    script = _build_harness(
        r"""
        fetchHandler = async (url) => {
          if (url.includes('q=NETFAIL')) {
            throw new Error('offline socket');
          }
          if (url.includes('q=ABORTED')) {
            const err = new Error('aborted');
            err.name = 'AbortError';
            throw err;
          }
          return {
            ok: true,
            status: 200,
            async json() {
              return {
                results: [
                  {
                    path: 'asm/HEXUTIL.asm',
                    name: 'HEXUTIL',
                    language: 'assembler',
                    kind: 'program',
                    totalInFile: 40,
                    matches: [
                      { line: 22, start: 0, end: 7, text: 'HEXUTIL CSECT' },
                    ],
                  },
                ],
                totalMatches: 200,
                filesMatched: 1,
                filesScanned: 6,
                truncated: true,
              };
            },
          };
        };

        window.ZL_OPEN_CODE_SEARCH('HEXUTIL', {
          lang: 'HLASM',
          domain: 'Billing',
          caseSensitive: true,
          regex: false,
        });
        await drain();

        const firstUrl = fetchCalls[0].url;
        const truncSummary = elSummary.textContent;
        const cntInHtml = elResults.innerHTML.includes('1 / 40');

        // Click a result row via event delegation
        const rowBtn = makeEl('div');
        rowBtn.classList.add('zl-cs-row');
        rowBtn.dataset.flatIdx = '0';
        elResults.dispatch('click', { target: rowBtn });

        // Reopen and click file header via event delegation
        window.ZL_OPEN_CODE_SEARCH();
        const hdrBtn = makeEl('button');
        hdrBtn.classList.add('zl-cs-file-hdr');
        hdrBtn.dataset.openPath = 'asm/HEXUTIL.asm';
        hdrBtn.dataset.openLine = '22';
        elResults.dispatch('click', { target: hdrBtn });

        // Reopen and test Clear button
        window.ZL_OPEN_CODE_SEARCH();
        elClearBtn.click();
        const stateAfterClear = window.ZL_CODE_SEARCH._internal.getState();

        // AbortError should NOT set error banner
        window.ZL_OPEN_CODE_SEARCH('ABORTED');
        await drain();
        const abortErrHidden = elErrorBanner.hidden;

        // Real network error SHOULD show error banner
        window.ZL_OPEN_CODE_SEARCH('NETFAIL');
        await drain();
        const netErrHidden = elErrorBanner.hidden;
        const netErrHtml = elErrorBanner.innerHTML;

        console.log(JSON.stringify({
          firstUrl,
          truncSummary,
          cntInHtml,
          openCodeCalls,
          clearedQuery: stateAfterClear.query,
          clearedCount: stateAfterClear.flatCount,
          abortErrHidden,
          netErrHidden,
          netErrHtml,
        }));
        """,
        server={"token": "tok-net", "source": True, "sourceGrep": True},
    )
    out = _node_run(script)

    first_url = str(out["firstUrl"])
    assert "lang=assembler" in first_url
    assert "domain=area.billing" in first_url
    assert "case=1" in first_url
    assert "matches (truncated)" in str(out["truncSummary"])
    assert "truncated to 200" not in str(out["truncSummary"])
    assert out["cntInHtml"] is True
    assert out["openCodeCalls"] == [
        {
            "path": "asm/HEXUTIL.asm",
            "opts": {
                "line": 22,
                "query": "HEXUTIL",
                "highlight": "HEXUTIL",
                "context": "Search · HEXUTIL",
                "caseSensitive": True,
            },
        },
        {
            "path": "asm/HEXUTIL.asm",
            "opts": {
                "line": 22,
                "query": "HEXUTIL",
                "highlight": "HEXUTIL",
                "context": "Search · HEXUTIL",
                "caseSensitive": True,
            },
        },
    ]
    assert out["clearedQuery"] == ""
    assert out["clearedCount"] == 0
    assert out["abortErrHidden"] is True
    assert out["netErrHidden"] is False
    assert "offline socket" in str(out["netErrHtml"])


def test_truncation_label_and_regex_case_open_flags() -> None:
    """Truncation copy stays accurate for per-file caps and match open forwards regex/caseSensitive cleanly."""
    script = _build_harness(
        r"""
        fetchHandler = async () => ({
          ok: true,
          status: 200,
          async json() {
            return {
              results: [
                {
                  path: 'cbl/ORDMAIN.cbl',
                  name: 'ORDMAIN',
                  language: 'COBOL',
                  kind: 'program',
                  totalInFile: 42,
                  matches: [
                    { line: 88, start: 11, end: 22, text: '           PERFORM 2000-CHECK.' },
                  ],
                },
              ],
              totalMatches: 25,
              filesMatched: 1,
              filesScanned: 1,
              truncated: true,
            };
          },
        });

        window.ZL_OPEN_CODE_SEARCH('PERFORM\\s+2000', {
          caseSensitive: true,
          regex: true,
        });
        await drain();

        const summary = elSummary.textContent;
        window.ZL_CODE_SEARCH.handleKeydown({
          key: 'Enter',
          shiftKey: false,
          preventDefault() {},
          stopImmediatePropagation() {},
        });

        console.log(JSON.stringify({
          summary,
          openCodeCalls,
        }));
        """,
        server={"token": "tok-trunc", "source": True, "sourceGrep": True},
    )
    out = _node_run(script)

    summary = str(out["summary"])
    assert "25 matches (truncated)" in summary
    assert "truncated to 200" not in summary
    assert out["openCodeCalls"] == [
        {
            "path": "cbl/ORDMAIN.cbl",
            "opts": {
                "line": 88,
                "query": "PERFORM\\s+2000",
                "highlight": "PERFORM\\s+2000",
                "context": "Search · PERFORM\\s+2000",
                "caseSensitive": True,
                "regex": True,
            },
        }
    ]


def test_top_z_index_stacking_cmd_palette_handoff_and_selection_seed() -> None:
    """Modal stacks at z-index 10050 above drawers/modals, closes open cmd-palette cleanly, and seeds from single-line selections."""
    src = CODE_SEARCH_JS.read_text("utf-8")
    assert "z-index: 10050" in src
    assert "#zl-code-search-modal" in src

    script = _build_harness(
        r"""
        // Simulate underlying open Code Viewer drawer & Command Palette opened from #cv-btn
        const codeDrawer = makeEl('aside');
        codeDrawer.setAttribute('id', 'zl-code-drawer');
        codeDrawer.hidden = false;
        const cvBtn = makeEl('button');
        cvBtn.setAttribute('id', 'cv-btn');
        codeDrawer.appendChild(cvBtn);
        document.body.appendChild(codeDrawer);

        const cmdPal = makeEl('div');
        cmdPal.setAttribute('id', 'zl-cmd-palette');
        cmdPal.hidden = false;
        const cmdInp = makeEl('input');
        cmdInp.setAttribute('id', 'zl-cmd-input');
        cmdPal.appendChild(cmdInp);
        document.body.appendChild(cmdPal);

        let cmdCloseCalls = 0;
        window.ZL_SHELL = {
          closeCmdPalette(restoreFocus) {
            cmdCloseCalls += 1;
            cmdPal.hidden = true;
            if (restoreFocus) cvBtn.focus();
          },
        };

        // Focus is inside open #zl-cmd-palette when ZL_OPEN_CODE_SEARCH is triggered
        cmdInp.focus();
        window.ZL_OPEN_CODE_SEARCH('ORDMAIN');
        const cmdHiddenAfterOpen = cmdPal.hidden;
        const dialogHiddenWhileOpen = dialogEl.hidden;

        // Pressing Escape closes Code Search and restores focus to #cv-btn without closing #zl-code-drawer
        window.ZL_CODE_SEARCH.handleKeydown({
          key: 'Escape',
          preventDefault() {},
          stopImmediatePropagation() {},
        });
        const focusAfterEscape = document.activeElement.id;
        const drawerStillOpen = !codeDrawer.hidden;
        const dialogHiddenAfterClose = dialogEl.hidden;

        // Test Ctrl+Shift+F inside an <input> with selected text (>80 chars trimmed & capped to 80)
        const otherInp = makeEl('textarea');
        otherInp.setAttribute('id', 'notes-area');
        otherInp.value = 'prefix   ' + 'A'.repeat(95) + '   suffix';
        otherInp.selectionStart = 6;
        otherInp.selectionEnd = 6 + 3 + 95 + 3;
        document.body.appendChild(otherInp);
        otherInp.focus();

        window.ZL_CODE_SEARCH.handleKeydown({
          key: 'f',
          metaKey: true,
          shiftKey: true,
          preventDefault() {},
          stopImmediatePropagation() {},
        });
        const seededFromTextarea = window.ZL_CODE_SEARCH._internal.getState().query;
        window.ZL_CODE_SEARCH.close(true);

        // Test Ctrl+Shift+F with window.getSelection() single-line vs multi-line
        let currentSel = '   ORD-CREDIT-LIMIT   \n';
        window.getSelection = () => ({ toString: () => currentSel });
        cvBtn.focus();
        window.ZL_CODE_SEARCH.handleKeydown({
          key: 'F',
          ctrlKey: true,
          shiftKey: true,
          preventDefault() {},
          stopImmediatePropagation() {},
        });
        const seededFromSelection = window.ZL_CODE_SEARCH._internal.getState().query;
        window.ZL_CODE_SEARCH.close(true);

        // Multi-line selection must NOT overwrite previous query
        currentSel = 'LINE ONE\nLINE TWO';
        window.ZL_CODE_SEARCH.handleKeydown({
          key: 'F',
          ctrlKey: true,
          shiftKey: true,
          preventDefault() {},
          stopImmediatePropagation() {},
        });
        const preservedOnMultiline = window.ZL_CODE_SEARCH._internal.getState().query;

        console.log(JSON.stringify({
          cmdCloseCalls,
          cmdHiddenAfterOpen,
          dialogHiddenWhileOpen,
          focusAfterEscape,
          drawerStillOpen,
          dialogHiddenAfterClose,
          seededTextareaLen: seededFromTextarea.length,
          seededTextareaVal: seededFromTextarea,
          seededFromSelection,
          preservedOnMultiline,
        }));
        """,
        server=None,
    )
    out = _node_run(script)

    assert out["cmdCloseCalls"] == 1
    assert out["cmdHiddenAfterOpen"] is True
    assert out["dialogHiddenWhileOpen"] is False
    assert out["focusAfterEscape"] == "cv-btn"
    assert out["drawerStillOpen"] is True
    assert out["dialogHiddenAfterClose"] is True
    assert out["seededTextareaLen"] == 80
    assert out["seededTextareaVal"] == "A" * 80
    assert out["seededFromSelection"] == "ORD-CREDIT-LIMIT"
    assert out["preservedOnMultiline"] == "ORD-CREDIT-LIMIT"


def test_case_sensitive_and_whole_word_toggles_live_and_offline() -> None:
    """Case-match (Aa) and Whole-word (ab) toggles update aria-pressed and filter offline & live grep accurately."""
    script = _build_harness(
        r"""
        const api = window.ZL_CODE_SEARCH._internal;

        // Offline whole-word vs substring matching
        const subOrd = api.searchOffline('ORD', { wholeWord: false });
        const wordOrd = api.searchOffline('ORD', { wholeWord: true });
        const wordOrderInsens = api.searchOffline('order', { wholeWord: true, caseSensitive: false });
        const wordOrderCase = api.searchOffline('ORDER', { wholeWord: true, caseSensitive: true });

        // Live server mode: toggle Aa and ab buttons
        window.FLOORPLAN_SERVER = { token: 'tok-w', source: true, sourceGrep: true };
        window.ZL_OPEN_CODE_SEARCH('ORD');
        await drain();

        const wordPressedBefore = elWordBtn.getAttribute('aria-pressed');
        elWordBtn.click();
        await drain();
        const wordPressedAfter = elWordBtn.getAttribute('aria-pressed');
        const casePressedBefore = elCaseBtn.getAttribute('aria-pressed');
        elCaseBtn.click();
        await drain();
        const casePressedAfter = elCaseBtn.getAttribute('aria-pressed');

        const liveWordUrl = fetchCalls[fetchCalls.length - 1].url;

        console.log(JSON.stringify({
          subOrdTotal: subOrd.totalMatches,
          wordOrdPaths: wordOrd.results.map((r) => [r.path, r.matches.map((m) => m.text)]),
          wordOrderInsensPaths: wordOrderInsens.results.map((r) => r.path),
          wordOrderCasePaths: wordOrderCase.results.map((r) => [r.path, r.matches.map((m) => m.text)]),
          wordPressedBefore,
          wordPressedAfter,
          casePressedBefore,
          casePressedAfter,
          liveWordUrl,
          wholeWordState: api.getState().wholeWord,
          caseState: api.getState().caseSensitive,
        }));
        """,
        server=None,
    )
    out = _node_run(script)

    assert int(out["subOrdTotal"]) >= 5
    # Whole-word 'ORD' matches 'ORD-REC' / 'ORD-CREDIT-LIMIT' in copybook (hyphen separator),
    # NOT 'ORDMAIN', 'ORDCALC', 'ORDERS_TBL', or 'NIGHTORD'!
    word_ord_paths = [row[0] for row in out["wordOrdPaths"]]
    assert "cbl/ORDMAIN.cbl" not in word_ord_paths
    assert "jcl/NIGHTORD.jcl" not in word_ord_paths
    assert "defs/ORDERS.ddl" not in word_ord_paths
    assert word_ord_paths == ["cpy/ORDREC.cpy"]

    # Case-sensitive whole-word 'ORDER' matches ONLY '2000-VALIDATE-ORDER', NOT 'Order' or 'ORDER_UUID' or 'ORDERS_TBL'
    assert out["wordOrderCasePaths"] == [
        [
            "cbl/ORDMAIN.cbl",
            [
                "paragraph 2000-VALIDATE-ORDER",
                "2000-VALIDATE-ORDER: Reject orders with negative TOTAL-AMT",
            ],
        ]
    ]
    assert "defs/ORDERS.ddl" not in out["wordOrderInsensPaths"]

    assert out["wordPressedBefore"] == "false"
    assert out["wordPressedAfter"] == "true"
    assert out["casePressedBefore"] == "false"
    assert out["casePressedAfter"] == "true"
    assert out["wholeWordState"] is True
    assert out["caseState"] is True
    live_url = str(out["liveWordUrl"])
    assert "word=1" in live_url
    assert "regex=1" in live_url
    assert "case=1" in live_url


def test_zero_state_recent_searches_and_dynamic_graph_suggestions() -> None:
    """Empty query renders Recent Searches (with Clear) and graph-tailored Suggested Code Searches chips."""
    script = _build_harness(
        r"""
        graph.routes = [
          { m: 'TRAN', p: 'ORDR', f: 'cbl/ORDMAIN.cbl', name: 'Order Entry', d: 'Online order intake' },
        ];
        window.ZL_CODE_SEARCH._internal.rebuildGraphIndex();

        // Initial zero-state: no recents yet, dynamic suggestions present
        window.ZL_OPEN_CODE_SEARCH();
        const initialZeroHtml = elResults.innerHTML;
        const suggestions = window.ZL_CODE_SEARCH._internal.buildSuggestedSearches();

        // Typing 'ORD' -> 'ORDMAIN' coalesces recent search prefix instead of cluttering with 'ORD'
        elInput.value = 'ORD';
        elInput.dispatch('input');
        flushTimers();
        elInput.value = 'ORDMAIN';
        elInput.dispatch('input');
        flushTimers();

        // Clear input -> zero-state now shows Recent Searches with 'ORDMAIN' + Clear button
        elClearBtn.click();
        const recentsAfterType = window.ZL_CODE_SEARCH._internal.loadRecentSearches();
        const zeroWithRecentHtml = elResults.innerHTML;

        // Click a suggestion chip ('PROD.ORDERS') via event delegation -> runs search in 1 click
        const sugChip = makeEl('button');
        sugChip.dataset.csQuery = 'PROD.ORDERS';
        elResults.dispatch('click', { target: sugChip });
        const stateAfterChip = window.ZL_CODE_SEARCH._internal.getState();

        // Clear input again and click Clear Recent Searches
        elClearBtn.click();
        const recentsBeforeClear = window.ZL_CODE_SEARCH._internal.loadRecentSearches();
        const clearRecentBtn = makeEl('button');
        clearRecentBtn.dataset.csAct = 'clear-recent';
        elResults.dispatch('click', { target: clearRecentBtn });
        const recentsAfterClear = window.ZL_CODE_SEARCH._internal.loadRecentSearches();
        const zeroAfterClearRecentHtml = elResults.innerHTML;

        // Verify storage Resilience when localStorage throws SecurityError
        window.localStorage = {
          getItem() { throw new Error('SecurityError'); },
          setItem() { throw new Error('SecurityError'); },
          removeItem() { throw new Error('SecurityError'); },
        };
        window.ZL_OPEN_CODE_SEARCH('BILLCALC');
        const memRecents = window.ZL_CODE_SEARCH._internal.loadRecentSearches();

        console.log(JSON.stringify({
          initialZeroHtml,
          suggestionQueries: suggestions.map((s) => s.query),
          recentsAfterType,
          zeroWithRecentHtml,
          stateAfterChip,
          recentsBeforeClear,
          recentsAfterClear,
          zeroAfterClearRecentHtml,
          memRecents,
        }));
        """,
        server=None,
    )
    out = _node_run(script)

    init_html = str(out["initialZeroHtml"])
    assert "Suggested Code Searches" in init_html
    assert "Recent Searches" not in init_html

    sug_queries = out["suggestionQueries"]
    assert "ORDMAIN" in sug_queries
    assert "ORDR" in sug_queries
    assert "PROD.ORDERS" in sug_queries
    assert "ORDERS_TBL" in sug_queries
    assert "EXEC SQL" in sug_queries
    assert "EXEC CICS" in sug_queries
    assert "CALL" in sug_queries
    assert "DISP=" in sug_queries

    assert out["recentsAfterType"] == ["ORDMAIN"]
    recent_html = str(out["zeroWithRecentHtml"])
    assert "Recent Searches" in recent_html
    assert 'data-cs-act="clear-recent"' in recent_html
    assert 'data-cs-query="ORDMAIN"' in recent_html

    chip_state = out["stateAfterChip"]
    assert chip_state["query"] == "PROD.ORDERS"
    assert int(chip_state["totalMatches"]) >= 1

    assert out["recentsBeforeClear"] == ["PROD.ORDERS", "ORDMAIN"]
    assert out["recentsAfterClear"] == []
    assert "Recent Searches" not in str(out["zeroAfterClearRecentHtml"])
    assert out["memRecents"] == ["BILLCALC"]


def test_expanded_offline_corpus_datasets_devres_routes_screens_and_flows() -> None:
    """Offline corpus indexes structured datasets/CICS files/PICs, DB2/IMS schemas, routes, BMS/MFS screens, and flows."""
    script = _build_harness(
        r"""
        // Enrich graph with structured datasets, DB2/IMS devres, CICS/IMS routes, BMS/MFS screens, REXX, and flows
        graph.files.push({
          p: 'rexx/DEPLOY.rexx',
          name: 'DEPLOY',
          l: 'REXX',
          kind: 'exec',
          n: 'area.orders',
          d: 'Automated release promotion script',
        });
        graph.code['cbl/ORDMAIN.cbl'].paragraphs = [['3000-COMPUTE-TAX', 180]];
        graph.code['cbl/ORDMAIN.cbl'].entryPoints = [['ORDENTRY', 32]];
        graph.datasets.push({
          name: 'ACCT.MASTER.VSAM',
          kind: 'VSAM KSDS',
          cics_files: ['ACCTFIL'],
          readers: ['cbl/ORDMAIN.cbl'],
          writers: [],
          layouts: [
            {
              program: 'cbl/ORDMAIN.cbl',
              fd: 'ACCT-FILE',
              dd: 'ACCTDD',
              records: [
                {
                  name: 'ACCT-REC',
                  views: [
                    {
                      name: 'ACCT-REC',
                      fields: [
                        { lv: 5, n: 'ACCT-OVERDRAFT-AMT', pic: 'S9(9)V99', use: 'COMP-3' },
                      ],
                    },
                  ],
                },
              ],
            },
          ],
        });
        graph.devres.push(
          {
            name: 'CUST_LEDGER',
            kind: 'db2_table',
            schema: {
              kind: 'db2',
              columns: [
                { pos: 4, n: 'LEDGER_BAL_DEC', type: 'DECIMAL(13,2)', nullable: false, pk: true },
              ],
            },
          },
          {
            name: 'IMSORD01',
            kind: 'ims_segment',
            summary: 'IMS order root segment',
            schema: {
              kind: 'ims',
              database: 'ORDDBD',
              fields: [
                { off: 0, len: 12, n: 'IMS_ORD_SEQKEY', type: 'Character', key: true },
              ],
              psbs: [
                { psb: 'ORDPSB01', dbd: 'ORDDBD', procopt: 'GOT' },
              ],
            },
          },
        );
        graph.routes = [
          { m: 'TRAN', p: 'ORDR', f: 'cbl/ORDMAIN.cbl', l: 1, name: 'Order Entry', d: 'Starts online order capture' },
          { m: 'IMS', p: 'IVTNO', f: '', l: 1, name: 'IMS Phonebook', d: 'IMS operator lookup' },
        ];
        graph.screens = [
          {
            id: 'screen:tran:ORDR',
            url: 'TRAN ORDR',
            name: 'Customer Order Entry Screen',
            file: 'cbl/ORDMAIN.cbl',
            bms_maps: [
              {
                kind: 'bms',
                mapset: 'ORDSET1',
                map: 'ORDMAPA',
                file: 'bms/ORDSET1.bms',
                fields: [
                  { n: 'CUSTNUMF', i: 'ENTER CUSTOMER ID:', r: 6, c: 10 },
                ],
              },
            ],
          },
          {
            id: 'screen:mfs:IVTFMT',
            url: 'IMS IVTNO',
            name: 'IMS Directory Screen',
            tags: ['IMS', 'MFS'],
            bms_maps: [
              {
                kind: 'mfs',
                mapset: 'IVTFMT1',
                map: 'IVTPAGE1',
                file: 'mfs/IVTFMT1.mfs',
                fields: [
                  { n: 'LASTNAME', i: 'LAST NAME:', r: 4, c: 2 },
                ],
              },
            ],
          },
        ];
        graph.flows = [
          {
            id: 'job.NIGHTORD',
            title: 'Nightly Order Settlement Flow',
            description: 'Validates daily orders and posts ledger updates',
            about: 'jcl/NIGHTORD.jcl',
            steps: [
              { ref: 'f:jcl/NIGHTORD.jcl', title: 'STEP010 Intake Sort', note: 'Runs DFSORT on raw intake tape', line: 15 },
            ],
          },
        ];

        const api = window.ZL_CODE_SEARCH._internal;
        api.rebuildGraphIndex();
        const langLabels = api.getFilters().langPills.map((p) => p.label);

        console.log(JSON.stringify({
          langLabels,
          paraHit: api.searchOffline('3000-COMPUTE-TAX').totalMatches,
          entryHit: api.searchOffline('ORDENTRY').totalMatches,
          cicsFileHit: api.searchOffline('ACCTFIL').results.map((r) => [r.path, r.hasSourceFile]),
          picFieldHit: api.searchOffline('ACCT-OVERDRAFT-AMT PIC S9(9)V99 COMP-3').totalMatches,
          db2ColHit: api.searchOffline('LEDGER_BAL_DEC DECIMAL(13,2)').results.map((r) => [r.path, r.hasSourceFile]),
          imsFldHit: api.searchOffline('IMS_ORD_SEQKEY').totalMatches,
          imsPsbHit: api.searchOffline('ORDPSB01').totalMatches,
          routeHit: api.searchOffline('ORDR').totalMatches,
          imsRouteHit: api.searchOffline('IVTNO').totalMatches,
          bmsMapHit: api.searchOffline('ORDSET1').results.map((r) => r.path),
          bmsFieldHit: api.searchOffline('ENTER CUSTOMER ID').results.map((r) => r.path),
          mfsFieldHit: api.searchOffline('LASTNAME').results.map((r) => r.path),
          flowStepHit: api.searchOffline('DFSORT on raw intake tape').results.map((r) => [r.path, r.matches[0].line]),
          rexxHit: api.searchOffline('release promotion', { lang: 'REXX' }).results.map((r) => r.path),
        }));
        """,
        server=None,
    )
    out = _node_run(script)

    labels = out["langLabels"]
    for expected_lang in (
        "All",
        "COBOL",
        "Copybook",
        "JCL",
        "PL/I",
        "HLASM",
        "SQL",
        "BMS",
        "MFS",
        "DBD",
        "CSD",
        "REXX",
        "Definition",
    ):
        assert expected_lang in labels

    assert int(out["paraHit"]) == 1
    assert int(out["entryHit"]) == 1
    assert out["cicsFileHit"] == [["dataset:ACCT.MASTER.VSAM", False]]
    assert int(out["picFieldHit"]) == 1
    assert out["db2ColHit"] == [["resource:db2_table:CUST_LEDGER", False]]
    assert int(out["imsFldHit"]) == 1
    assert int(out["imsPsbHit"]) == 1
    assert int(out["routeHit"]) >= 1
    assert int(out["imsRouteHit"]) >= 1
    assert out["bmsMapHit"] == ["bms/ORDSET1.bms"]
    assert out["bmsFieldHit"] == ["bms/ORDSET1.bms"]
    assert out["mfsFieldHit"] == ["mfs/IVTFMT1.mfs"]
    assert out["flowStepHit"] == [["jcl/NIGHTORD.jcl", 15]]
    assert out["rexxHit"] == ["rexx/DEPLOY.rexx"]


def test_graceful_navigation_without_code_viewer_and_split_map_actions() -> None:
    """When codeViewer is disabled/absent, results navigate via ZL_SHELL (Programs/Resources) or Floorplan.reveal; when enabled, Split and Map actions work."""
    script = _build_harness(
        r"""
        // Add a sourceless dataset so we can test resource detail navigation
        graph.nodes.push({ id: 'ext.datasets.acct', label: 'ACCT.NOFILE.VSAM', dataset: 'ACCT.NOFILE.VSAM', parent: '' });
        graph.datasets.push({
          name: 'ACCT.NOFILE.VSAM',
          kind: 'VSAM',
          cics_files: ['NOFIL1'],
          readers: ['cbl/ORDMAIN.cbl'],
          writers: [],
          layouts: [],
        });
        window.ZL_CODE_SEARCH._internal.rebuildGraphIndex();

        // 1. Test Split & Map mini-actions when codeViewer=true and ZL_CODE_VIEWER.openSplit exists
        const splitCalls = [];
        window.FLOORPLAN_FEATURES = { codeViewer: true };
        window.ZL_CODE_VIEWER = {
          isOpen: () => true,
          openSplit(p, opts) { splitCalls.push({ path: p, opts }); },
        };

        window.ZL_OPEN_CODE_SEARCH('TOTAL-AMT');
        // Shift+Enter when ZL_CODE_VIEWER.isOpen() is true -> opens in split pane & keeps search open
        window.ZL_CODE_SEARCH.handleKeydown({
          key: 'Enter',
          shiftKey: true,
          preventDefault() {},
          stopImmediatePropagation() {},
        });
        const openAfterShiftSplit = window.ZL_CODE_SEARCH.isOpen();

        // Click explicit Split mini-action button
        const splitBtn = makeEl('button');
        splitBtn.dataset.csAct = 'split';
        splitBtn.dataset.flatIdx = '0';
        elResults.dispatch('click', { target: splitBtn });

        // Reopen and click Map mini-action button
        window.ZL_OPEN_CODE_SEARCH('TOTAL-AMT');
        const mapBtn = makeEl('button');
        mapBtn.dataset.csAct = 'map';
        mapBtn.dataset.flatIdx = '0';
        elResults.dispatch('click', { target: mapBtn });

        // 2. Now disable codeViewer (codeViewer: false & delete ZL_OPEN_CODE) and wire ZL_SHELL
        window.FLOORPLAN_FEATURES = { codeViewer: false };
        delete window.ZL_OPEN_CODE;
        delete window.ZL_CODE_VIEWER;

        const shellViews = [];
        const shellProgs = [];
        const shellResources = [];
        window.ZL_SHELL = {
          views: { programs() {}, resources() {} },
          setView(v) { shellViews.push(v); },
          renderProgramDetail(p) { shellProgs.push(p); },
          renderResourceDetail(r) { shellResources.push(r); },
        };

        // Activate a repo file match ('TOTAL-AMT' in cbl/ORDMAIN.cbl) -> ZL_SHELL Programs detail
        window.ZL_OPEN_CODE_SEARCH('TOTAL-AMT');
        const noSplitBtnWhenCvOff = !elResults.innerHTML.includes('data-cs-act="split"');
        window.ZL_CODE_SEARCH.handleKeydown({
          key: 'Enter',
          shiftKey: false,
          preventDefault() {},
          stopImmediatePropagation() {},
        });

        // Activate a sourceless dataset match ('NOFIL1' -> ACCT.NOFILE.VSAM) -> ZL_SHELL Resources detail
        window.ZL_OPEN_CODE_SEARCH('NOFIL1');
        window.ZL_CODE_SEARCH.handleKeydown({
          key: 'Enter',
          shiftKey: false,
          preventDefault() {},
          stopImmediatePropagation() {},
        });

        // 3. Remove ZL_SHELL too -> falls back cleanly to Floorplan.reveal without dead-ending
        delete window.ZL_SHELL;
        window.ZL_OPEN_CODE_SEARCH('TOTAL-AMT');
        window.ZL_CODE_SEARCH.handleKeydown({
          key: 'Enter',
          shiftKey: false,
          preventDefault() {},
          stopImmediatePropagation() {},
        });
        window.ZL_OPEN_CODE_SEARCH('NOFIL1');
        window.ZL_CODE_SEARCH.handleKeydown({
          key: 'Enter',
          shiftKey: false,
          preventDefault() {},
          stopImmediatePropagation() {},
        });

        console.log(JSON.stringify({
          splitCalls,
          openAfterShiftSplit,
          noSplitBtnWhenCvOff,
          shellViews,
          shellProgs,
          shellResources: shellResources.map((r) => ({ name: r.name, type: r.type, badge: r.badge })),
          revealed,
        }));
        """,
        server=None,
    )
    out = _node_run(script)

    assert out["openAfterShiftSplit"] is True
    assert len(out["splitCalls"]) == 2
    assert out["splitCalls"][0]["path"] == "cbl/ORDMAIN.cbl"
    assert out["splitCalls"][0]["opts"]["line"] == 96
    assert out["splitCalls"][1]["path"] == "cbl/ORDMAIN.cbl"

    assert out["noSplitBtnWhenCvOff"] is True
    assert out["shellViews"] == ["programs", "resources"]
    assert len(out["shellProgs"]) == 1
    assert out["shellProgs"][0]["path"] == "cbl/ORDMAIN.cbl"
    assert out["shellProgs"][0]["name"] == "ORDMAIN"
    assert out["shellResources"] == [
        {"name": "ACCT.NOFILE.VSAM", "type": "CICS", "badge": "CICS NOFIL1"}
    ]
    assert out["revealed"] == [
        "f:cbl/ORDMAIN.cbl",
        "f:cbl/ORDMAIN.cbl",
        "n:ext.datasets.acct",
    ]
