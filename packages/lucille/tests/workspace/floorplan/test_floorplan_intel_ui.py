"""Tests for the COBOL Intelligence UI module
(ui/99c-cobol-intel.js + ui/99c-cobol-intel.css)."""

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

INTEL_JS = LUCILLE_UI / "99c-cobol-intel.js"
INTEL_CSS = LUCILLE_UI / "99c-cobol-intel.css"

_CSP_RE = re.compile(
    r'<meta\s+http-equiv="Content-Security-Policy"[^>]+content="([^"]+)"'
)


class _AssetExtractor(HTMLParser):
    """Collect inline ``<script>`` and ``<style>`` bodies via stdlib HTMLParser."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self._in_tag: str | None = None
        self._chunks: list[str] = []
        self.scripts: list[str] = []
        self.styles: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        low = tag.lower()
        if low in ("script", "style"):
            self._in_tag = low
            self._chunks = []

    def handle_endtag(self, tag: str) -> None:
        low = tag.lower()
        if low == self._in_tag:
            body = "".join(self._chunks)
            if low == "script":
                self.scripts.append(body)
            else:
                self.styles.append(body)
            self._chunks = []
            self._in_tag = None

    def handle_data(self, data: str) -> None:
        if self._in_tag is not None:
            self._chunks.append(data)


def _extract_assets(html: str) -> tuple[list[str], list[str]]:
    parser = _AssetExtractor()
    parser.feed(html)
    parser.close()
    return parser.scripts, parser.styles


def _node_run(script: str) -> dict[str, object]:
    """Execute *script* under Node.js via stdin and parse JSON stdout."""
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


def test_cobol_intel_bundled_css_injected_and_csp_hashed(db: Path, repo: Path) -> None:
    """99c-cobol-intel.js/.css are bundled when code_viewer=True and CSP-hashed."""
    graph = build_graph(load_scan(db), repo)
    html = render_page(
        graph,
        server={
            "token": "intel-token",
            "source": True,
            "sourceSymbols": True,
            "sourceDataflow": True,
            "graphSha": "sha-intel",
        },
        code_viewer=True,
    )

    assert 'window.FLOORPLAN_FEATURES={"codeViewer":true};' in html
    scripts, styles = _extract_assets(html)
    assert any("/* ui/99c-cobol-intel.js */" in body for body in scripts)
    assert any("/* ui/99c-cobol-intel.css */" in body for body in styles)
    assert "window.ZL_COBOL_INTEL" in html
    assert "window.ZL_OPEN_PARA_TREE" in html
    assert "window.ZL_OPEN_DATAFLOW" in html
    assert "#zl-intel-tip" in html
    assert "#zl-para-tree-modal" in html
    assert "#zl-dataflow-modal" in html

    csp_match = _CSP_RE.search(html)
    assert csp_match is not None
    csp = csp_match.group(1)
    assert "connect-src 'self'" in csp

    for body in scripts:
        norm = body.replace("\r\n", "\n").replace("\r", "\n")
        digest = base64.b64encode(
            hashlib.sha256(norm.encode("utf-8")).digest()
        ).decode()
        assert f"'sha256-{digest}'" in csp


def test_cobol_intel_omitted_by_default(db: Path, repo: Path) -> None:
    """Default render_page(graph) omits 99c-cobol-intel.js and 99c-cobol-intel.css."""
    graph = build_graph(load_scan(db), repo)
    html = render_page(graph)

    assert 'window.FLOORPLAN_FEATURES={"codeViewer":false};' in html
    scripts, styles = _extract_assets(html)
    assert not any("/* ui/99c-cobol-intel.js */" in body for body in scripts)
    assert not any("/* ui/99c-cobol-intel.css */" in body for body in styles)


def test_cobol_intel_static_csp_and_no_forbidden_patterns() -> None:
    """99c-cobol-intel.js/.css obey strict CSP and expected z-index layers."""
    src = INTEL_JS.read_text("utf-8")
    css = INTEL_CSS.read_text("utf-8")
    assert not re.search(
        r"\bon(?:click|change|input|keydown|keyup|mouseover|mouseout|mousemove|focus|blur|error)\s*=",
        src,
        re.IGNORECASE,
    )
    assert "javascript:" not in src
    assert "eval(" not in src
    assert "new Function" not in src
    assert "</script" not in src.lower()
    assert "</style" not in css.lower()
    assert "z-index: 1024" in css
    assert "z-index: 1016" in css
    assert '.zl-df-bchip[data-bkind="file"]' in css
    assert ':root[data-theme="light"] .zl-df-bchip[data-bkind="file"]' in css


def test_cobol_intel_js_syntax_valid() -> None:
    """99c-cobol-intel.js parses cleanly with `node --check`."""
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    proc = subprocess.run(
        [node, "--check", str(INTEL_JS)],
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

function parseAttrs(raw) {
  const out = {};
  const re = /([A-Za-z0-9_:-]+)="([^"]*)"/g;
  let m;
  while ((m = re.exec(raw || '')) !== null) {
    out[m[1]] = m[2]
      .replace(/&quot;/g, '"')
      .replace(/&#39;/g, "'")
      .replace(/&lt;/g, '<')
      .replace(/&gt;/g, '>')
      .replace(/&amp;/g, '&');
  }
  return out;
}

function makeEl(tag, initialAttrs) {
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
    style: {},
    isConnected: true,
    offsetHeight: 160,
    children,
    parentNode: null,
    classList: {
      add(...cs) { cs.forEach((c) => { if (c) classes.add(c); }); },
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
      const s = String(v);
      attrs.set(k, s);
      if (k === 'id') { el.id = s; byId.set(el.id, el); }
      if (k === 'class') {
        classes.clear();
        s.split(/\s+/).filter(Boolean).forEach((c) => classes.add(c));
      }
      if (k.startsWith('data-')) {
        const prop = k.slice(5).replace(/-([a-z])/g, (_, ch) => ch.toUpperCase());
        el.dataset[prop] = s;
      }
    },
    getAttribute(k) { return attrs.has(k) ? attrs.get(k) : null; },
    removeAttribute(k) { attrs.delete(k); },
    appendChild(c) {
      children.push(c);
      c.parentNode = el;
      if (c.id) byId.set(c.id, c);
      return c;
    },
    remove() {
      if (el.parentNode) {
        const idx = el.parentNode.children.indexOf(el);
        if (idx >= 0) el.parentNode.children.splice(idx, 1);
      }
    },
    addEventListener(ev, fn) {
      if (!listeners.has(ev)) listeners.set(ev, []);
      listeners.get(ev).push(fn);
    },
    removeEventListener(ev, fn) {
      if (!listeners.has(ev)) return;
      listeners.set(ev, listeners.get(ev).filter((f) => f !== fn));
    },
    dispatch(evName, evObj) {
      const ev = Object.assign(
        {
          type: evName,
          target: el,
          relatedTarget: null,
          preventDefault() { this.defaultPrevented = true; },
          stopPropagation() { this._stopped = true; },
          stopImmediatePropagation() { this._stoppedImmediate = true; },
        },
        evObj || {},
      );
      let cur = el;
      while (cur) {
        const fns = cur._listeners.get(evName) || [];
        for (const fn of fns) fn(ev);
        if (ev._stopped || ev._stoppedImmediate) break;
        cur = cur.parentNode;
      }
      return ev;
    },
    _listeners: listeners,
    click(extra) { return el.dispatch('click', extra); },
    focus() { document.activeElement = el; el._focused = (el._focused || 0) + 1; },
    getBoundingClientRect() { return { left: 100, top: 120, bottom: 140, right: 200 }; },
    contains(other) {
      return other === el || children.some((c) => c === other || (c.contains && c.contains(other)));
    },
    matches(sel) {
      for (const part of String(sel).split(',').map((s) => s.trim())) {
        if (!part) continue;
        if (part.startsWith('#')) { if (el.id === part.slice(1)) return true; continue; }
        if (part.startsWith('.')) { if (classes.has(part.slice(1))) return true; continue; }
        const multiAttr = /^([a-z]+)?((?:\[[a-z0-9-]+(?:="[^"]*")?\])+)$/i.exec(part);
        if (multiAttr) {
          if (multiAttr[1] && el.tagName !== multiAttr[1].toUpperCase()) continue;
          const attrRe = /\[([a-z0-9-]+)(?:="([^"]*)")?\]/gi;
          let am;
          let ok = true;
          while ((am = attrRe.exec(multiAttr[2])) !== null) {
            const av = el.getAttribute(am[1]);
            if (am[2] === undefined ? av === null : av !== am[2]) { ok = false; break; }
          }
          if (ok) return true;
          continue;
        }
        if (part === 'button:not([disabled])') { if (el.tagName === 'BUTTON' && !el.disabled) return true; continue; }
        if (part === 'select:not([disabled])') { if (el.tagName === 'SELECT' && !el.disabled) return true; continue; }
        if (part === 'input:not([disabled])') { if (el.tagName === 'INPUT' && !el.disabled) return true; continue; }
        if (part === 'a[href]') { if (el.tagName === 'A' && el.getAttribute('href')) return true; continue; }
        if (part === '[tabindex]:not([tabindex="-1"])') {
          const ti = el.getAttribute('tabindex');
          if (ti !== null && ti !== '-1') return true;
          continue;
        }
        if (part.toUpperCase() === el.tagName) return true;
      }
      return false;
    },
    closest(sel) {
      let cur = el;
      while (cur) {
        if (cur.matches && cur.matches(sel)) return cur;
        cur = cur.parentNode;
      }
      return null;
    },
    querySelector(sel) { return el.querySelectorAll(sel)[0] || null; },
    querySelectorAll(sel) {
      const out = [];
      const walk = (node) => {
        for (const c of node.children || []) {
          if (c.matches && c.matches(sel)) out.push(c);
          walk(c);
        }
      };
      walk(el);
      return out;
    },
  };

  function hydrateButtons(parent, htmlStr) {
    const stack = [parent];
    const tokenRe = /<ul\b([^>]*)>|<\/ul>|<button\s+([^>]*)>([\s\S]*?)<\/button>/gi;
    let m;
    while ((m = tokenRe.exec(htmlStr)) !== null) {
      if (m[0].toLowerCase().startsWith('<ul')) {
        const parsed = parseAttrs(m[1]);
        const ul = makeEl('ul', parsed);
        if (/\bhidden\b/i.test(m[1])) {
          ul.hidden = true;
          ul.setAttribute('hidden', '');
        }
        stack[stack.length - 1].appendChild(ul);
        stack.push(ul);
      } else if (m[0].toLowerCase() === '</ul>') {
        if (stack.length > 1) stack.pop();
      } else {
        const parsed = parseAttrs(m[2]);
        const b = makeEl('button', parsed);
        b.textContent = m[3].replace(/<[^>]+>/g, '');
        stack[stack.length - 1].appendChild(b);
      }
    }
  }

  Object.defineProperty(el, 'innerHTML', {
    get() { return el._innerHTML; },
    set(val) {
      el._innerHTML = String(val ?? '');
      children.length = 0;
      if (el.id === 'zl-para-tree-modal') {
        const dialog = makeEl('div', { class: 'zl-intel-dialog zl-pt-dialog' });
        const file = makeEl('span', { class: 'zl-intel-file-badge', 'data-role': 'pt-file' });
        const sub = makeEl('div', { class: 'zl-intel-sub', 'data-role': 'pt-sub' });
        const expBtn = makeEl('button', { class: 'zl-intel-btn', 'data-act': 'pt-expand-all' });
        const colBtn = makeEl('button', { class: 'zl-intel-btn', 'data-act': 'pt-collapse-all' });
        const closeBtn = makeEl('button', { class: 'zl-intel-btn zl-intel-close', 'data-act': 'pt-close' });
        const filter = makeEl('input', { class: 'zl-intel-input zl-pt-filter', 'data-role': 'pt-filter' });
        const body = makeEl('div', { class: 'zl-pt-body', 'data-role': 'pt-body' });
        [file, sub, expBtn, colBtn, closeBtn, filter, body].forEach((c) => dialog.appendChild(c));
        el.appendChild(dialog);
      } else if (el.id === 'zl-dataflow-modal') {
        const dialog = makeEl('div', { class: 'zl-intel-dialog zl-df-dialog' });
        const file = makeEl('span', { class: 'zl-intel-file-badge', 'data-role': 'df-file' });
        const sub = makeEl('div', { class: 'zl-intel-sub', 'data-role': 'df-sub' });
        const hlBtn = makeEl('button', { class: 'zl-intel-btn', 'data-act': 'df-toggle-hl', 'aria-pressed': 'true' });
        const closeBtn = makeEl('button', { class: 'zl-intel-btn zl-intel-close', 'data-act': 'df-close' });
        const input = makeEl('input', { class: 'zl-intel-input zl-df-field-input', 'data-role': 'df-field-input' });
        const dl = makeEl('datalist', { id: 'zl-df-symbols' });
        const traceBtn = makeEl('button', { class: 'zl-intel-btn', 'data-act': 'df-trace-submit' });
        const trail = makeEl('div', { class: 'zl-df-trail', 'data-role': 'df-trail' });
        trail.hidden = true;
        const scroll = makeEl('div', { class: 'zl-df-scroll', 'data-role': 'df-scroll' });
        [file, sub, hlBtn, closeBtn, input, dl, traceBtn, trail, scroll].forEach((c) => dialog.appendChild(c));
        el.appendChild(dialog);
      } else {
        hydrateButtons(el, el._innerHTML);
      }
    },
  });

  if (initialAttrs) {
    for (const [k, v] of Object.entries(initialAttrs)) el.setAttribute(k, v);
  }
  return el;
}

const byId = new Map();
const winListeners = new Map();
const openCodeCalls = [];
const openSplitCalls = [];
const openContractCalls = [];
const flowHighlightCalls = [];
const fetchCalls = [];

const document = {
  activeElement: null,
  body: makeEl('body'),
  createElement(tag) { return makeEl(tag); },
  getElementById(id) { return byId.get(id) || null; },
};

// Mount a mock #zl-code-drawer with .zl-cv-viewport and .zl-cv-split-viewport
const codeDrawer = makeEl('div', { id: 'zl-code-drawer' });
const mainViewport = makeEl('div', { class: 'zl-cv-viewport' });
const splitViewport = makeEl('div', { class: 'zl-cv-split-viewport' });
codeDrawer.appendChild(mainViewport);
codeDrawer.appendChild(splitViewport);
document.body.appendChild(codeDrawer);

class CustomEventPolyfill {
  constructor(type, init) {
    this.type = type;
    this.detail = init ? init.detail : null;
  }
}

const window = {
  document,
  innerWidth: 1280,
  innerHeight: 800,
  Floorplan: { graph: GRAPH },
  FLOORPLAN_SERVER: SERVER_CFG,
  ZL_OPEN_CODE(path, opts) { openCodeCalls.push({ path, opts }); },
  ZL_OPEN_CONTRACT(spec) { openContractCalls.push(spec); },
  ZL_CODE_VIEWER: {
    getState() { return VIEWER_STATE; },
    setFlowHighlights(events) { flowHighlightCalls.push(events); },
    openSplit(path, opts) { openSplitCalls.push({ path, opts }); },
  },
  addEventListener(ev, fn) {
    if (!winListeners.has(ev)) winListeners.set(ev, []);
    winListeners.get(ev).push(fn);
  },
  removeEventListener(ev, fn) {
    if (!winListeners.has(ev)) return;
    winListeners.set(ev, winListeners.get(ev).filter((f) => f !== fn));
  },
  dispatchEvent(ev) {
    for (const fn of (winListeners.get(ev.type) || [])) fn(ev);
    return true;
  },
};

const fetchFn = async (url, opts) => {
  fetchCalls.push({ url, opts });
  if (typeof MOCK_FETCH === 'function') return MOCK_FETCH(url, opts);
  return { ok: false, status: 404, json: async () => ({}) };
};

const ctx = vm.createContext({
  window,
  document,
  CustomEvent: CustomEventPolyfill,
  fetch: fetchFn,
  console,
  setTimeout,
  clearTimeout,
  encodeURIComponent,
});

vm.runInContext(fs.readFileSync(INTEL_JS_PATH, 'utf8'), ctx);
"""


def _run_intel_harness(
    body: str,
    *,
    viewer_state: dict[str, object] | None = None,
    server_cfg: dict[str, object] | None = None,
    graph: dict[str, object] | None = None,
    mock_fetch_js: str = "null",
) -> dict[str, object]:
    script = (
        f"const INTEL_JS_PATH = {json.dumps(str(INTEL_JS))};\n"
        f"const GRAPH = {json.dumps(graph or {'files': []})};\n"
        f"const SERVER_CFG = {json.dumps(server_cfg)};\n"
        f"let VIEWER_STATE = {json.dumps(viewer_state or {})};\n"
        f"let MOCK_FETCH = {mock_fetch_js};\n"
        + _HARNESS_PRELUDE
        + "\n(async () => {\n"
        + body
        + "\n})().catch((err) => { console.error(err); process.exit(1); });\n"
    )
    return _node_run(script)


def test_symbol_lookup_88_level_tooltip_hover_and_xss_escaping() -> None:
    """Client symbol extraction, 88-level hover tooltip HTML, XSS escaping, and actions."""
    cobol_lines = [
        "       IDENTIFICATION DIVISION.",
        "       PROGRAM-ID. ORDMAIN.",
        "       DATA DIVISION.",
        "       WORKING-STORAGE SECTION.",
        "       01  CUST-ORDER-RECORD.",
        "           05  CUST-TIER-CODE     PIC X(03) VALUE 'STD'.",
        "               88  CUST-IS-VIP          VALUE 'VIP'.",
        "               88  CUST-IS-STANDARD     VALUE 'STD'.",
        "           05  CUST-TIER-NUM      REDEFINES CUST-TIER-CODE PIC 9(03) COMP-3.",
        "           05  CUST-LINE-ITEMS    OCCURS 10 TIMES PIC X(20).",
        "       PROCEDURE DIVISION.",
        "       0000-MAIN.",
        "           IF CUST-IS-VIP",
        "              MOVE CUST-TIER-CODE TO CUST-TIER-NUM",
        "           END-IF.",
    ]
    res = _run_intel_harness(
        r"""
        const CI = window.ZL_COBOL_INTEL;
        const sym = CI.lookupSymbol('cust-tier-code');
        const sym88 = CI.lookupSymbol('CUST-IS-VIP');
        const symRedef = CI.lookupSymbol('CUST-TIER-NUM');
        const symOcc = CI.lookupSymbol('CUST-LINE-ITEMS');

        // Render tooltip for elementary item with 88-levels & copybook origin
        const cpySym = {
          ...sym,
          path: 'cpy/CUSTREC.cpy',
          line: 10,
          fromCopybook: true,
        };
        const htmlElem = CI._internal.renderTooltipHtml(cpySym, 'cbl/ORDMAIN.cbl');
        const html88 = CI._internal.renderTooltipHtml(sym88, 'cbl/ORDMAIN.cbl');

        // XSS payload escaping
        const xssSym = {
          name: 'WS-<IMG SRC=X ONERROR=ALERT(1)>',
          level: '05',
          pic: 'X(10)"<script>',
          usage: 'COMP-3',
          value: "'<svg/onload=1>'",
          redefines: 'BAD<REDEF>',
          occurs: '5 <TIMES>',
          parent: '01-<PARENT>',
          section: 'WORKING-STORAGE<X>',
          path: 'cpy/<evil>.cpy',
          line: 7,
          fromCopybook: true,
          conditions: [{ name: 'COND-<XSS>', value: "'<bad>'", line: 8 }],
        };
        const xssHtml = CI._internal.renderTooltipHtml(xssSym, 'cbl/ORDMAIN.cbl');

        // Hover dwell (180ms) on .zl-cv-code inside #zl-code-drawer
        const codeSpan = makeEl('span', { class: 'zl-cv-code' });
        const tokSpan = makeEl('span', { class: 'zl-tok-var' });
        tokSpan.textContent = 'CUST-TIER-CODE';
        codeSpan.appendChild(tokSpan);
        mainViewport.appendChild(codeSpan);

        tokSpan.dispatch('mousemove', { clientX: 140, clientY: 160 });
        const openImmediately = CI._internal.getState().tipOpen;
        await new Promise((r) => setTimeout(r, 230));
        const openAfterDwell = CI._internal.getState().tipOpen;
        const tipSymbol = CI._internal.getState().tipSymbol;

        // Alt+Click on 88-level opens tooltip immediately
        CI._internal.hideTooltip();
        tokSpan.textContent = 'CUST-IS-VIP';
        tokSpan.dispatch('click', { altKey: true, clientX: 150, clientY: 170 });
        const openAfterAltClick = CI._internal.getState().tipOpen;
        const altClickSym = CI._internal.getState().tipSymbol;

        // Click 'Go to Def' on copybook tooltip -> calls openSplit
        CI._internal.showTooltipForSymbol(cpySym, 'cbl/ORDMAIN.cbl', { left: 10, top: 10, bottom: 25 });
        const tipEl = document.getElementById('zl-intel-tip');
        const gotoBtn = tipEl.querySelector('button[data-act="tip-goto"]');
        gotoBtn.click();

        // Click 'Trace Flow' on tooltip -> opens Data Flow panel
        CI._internal.showTooltipForSymbol(sym, 'cbl/ORDMAIN.cbl', { left: 10, top: 10, bottom: 25 });
        const traceBtn = tipEl.querySelector('button[data-act="tip-trace"]');
        traceBtn.click();
        await new Promise((r) => setTimeout(r, 20));
        const dfStateAfterTrace = CI._internal.getState();

        // Non-COBOL (JCL) file must NOT show tooltip on hover
        CI.close();
        VIEWER_STATE = { open: true, path: 'jcl/NIGHTLY.jcl', language: 'JCL', lines: ['//STEP1 EXEC PGM=ORDMAIN'], startLine: 1 };
        tokSpan.textContent = 'CUST-TIER-CODE';
        tokSpan.dispatch('mousemove', { clientX: 140, clientY: 160 });
        await new Promise((r) => setTimeout(r, 220));
        const openOnJcl = CI._internal.getState().tipOpen;

        console.log(JSON.stringify({
          sym,
          sym88,
          symRedef,
          symOcc,
          htmlElem,
          html88,
          xssHtml,
          openImmediately,
          openAfterDwell,
          tipSymbol,
          openAfterAltClick,
          altClickSym,
          openSplitCalls,
          dfStateAfterTrace,
          openOnJcl,
        }));
        """,
        viewer_state={
            "open": True,
            "path": "cbl/ORDMAIN.cbl",
            "name": "ORDMAIN.cbl",
            "language": "COBOL",
            "lines": cobol_lines,
            "startLine": 1,
        },
        server_cfg=None,
    )

    assert res["sym"]["pic"] == "X(03)"
    assert res["sym"]["parent"] == "CUST-ORDER-RECORD"
    assert len(res["sym"]["conditions"]) == 2
    assert res["sym88"]["level"] == "88"
    assert res["sym88"]["parent"] == "CUST-TIER-CODE"
    assert res["sym88"]["parentPic"] == "X(03)"
    assert res["symRedef"]["redefines"] == "CUST-TIER-CODE"
    assert res["symRedef"]["usage"] == "COMP-3"
    assert "10 TIMES" in res["symOcc"]["occurs"]

    html_elem = str(res["htmlElem"])
    assert "CUST-TIER-CODE" in html_elem
    assert "PIC X(03)" in html_elem
    assert "WORKING-STORAGE" in html_elem
    assert "CUST-ORDER-RECORD" in html_elem
    assert "cpy/CUSTREC.cpy" in html_elem
    assert "CUST-IS-VIP" in html_elem
    assert "Trace Flow" in html_elem
    assert "Go to Def" in html_elem

    html_88 = str(res["html88"])
    assert "88" in html_88
    assert "CUST-IS-VIP" in html_88
    assert "CUST-TIER-CODE" in html_88
    assert "PIC X(03)" in html_88

    xss_html = str(res["xssHtml"])
    assert "<IMG" not in xss_html
    assert "<script>" not in xss_html
    assert "<svg" not in xss_html
    assert "&lt;IMG" in xss_html
    assert "&lt;evil&gt;" in xss_html

    assert res["openImmediately"] is False
    assert res["openAfterDwell"] is True
    assert res["tipSymbol"] == "CUST-TIER-CODE"
    assert res["openAfterAltClick"] is True
    assert res["altClickSym"] == "CUST-IS-VIP"
    assert res["openSplitCalls"] == [{"path": "cpy/CUSTREC.cpy", "opts": {"line": 10}}]
    assert res["dfStateAfterTrace"]["dfOpen"] is True
    assert res["dfStateAfterTrace"]["dfField"] == "CUST-TIER-CODE"
    assert res["openOnJcl"] is False


def test_paragraph_call_tree_hierarchy_thru_goto_cycles_and_filter() -> None:
    """Paragraph call tree renders roots, THRU, GO TO, cycle detection, filter, and jump."""
    paragraphs = [
        {
            "name": "0000-MAIN",
            "line": 84,
            "complexity": 3,
            "performedBy": [],
            "performs": [
                {"target": "1000-INIT", "thru": None, "line": 86, "kind": "perform"},
                {
                    "target": "2000-PROCESS",
                    "thru": "2000-PROCESS-EXIT",
                    "line": 88,
                    "kind": "perform",
                },
            ],
            "fallthrough": None,
        },
        {
            "name": "1000-INIT",
            "line": 102,
            "complexity": 2,
            "performedBy": [{"name": "0000-MAIN", "line": 86}],
            "performs": [],
            "fallthrough": None,
        },
        {
            "name": "2000-PROCESS",
            "line": 120,
            "complexity": 14,
            "performedBy": [
                {"name": "0000-MAIN", "line": 88},
                {"name": "2100-SUB", "line": 158},
            ],
            "performs": [
                {"target": "2100-SUB", "thru": None, "line": 126, "kind": "perform"},
                {"target": "9999-ABEND", "thru": None, "line": 135, "kind": "goto"},
            ],
            "fallthrough": "2000-PROCESS-EXIT",
        },
        {
            "name": "2100-SUB",
            "line": 150,
            "complexity": 7,
            "performedBy": [{"name": "2000-PROCESS", "line": 126}],
            "performs": [
                {
                    "target": "2000-PROCESS",
                    "thru": None,
                    "line": 158,
                    "kind": "perform",
                },
            ],
            "fallthrough": None,
        },
        {
            "name": "9999-ABEND",
            "line": 210,
            "complexity": 1,
            "performedBy": [{"name": "2000-PROCESS", "line": 135}],
            "performs": [],
            "fallthrough": None,
        },
    ]

    res = _run_intel_harness(
        r"""
        const tree = window.ZL_OPEN_PARA_TREE();
        const modal = document.getElementById('zl-para-tree-modal');
        const sub = modal.querySelector('[data-role="pt-sub"]').textContent;
        const body = modal.querySelector('[data-role="pt-body"]');
        const initialHtml = body.innerHTML;

        // Filter to 'ABEND' -> preserves ancestor chain 0000-MAIN -> 2000-PROCESS -> 9999-ABEND
        const filterInput = modal.querySelector('[data-role="pt-filter"]');
        filterInput.value = 'ABEND';
        filterInput.dispatch('input');
        const filteredHtml = body.innerHTML;

        // Clear filter, collapse all, then expand all
        filterInput.value = '';
        filterInput.dispatch('input');
        modal.querySelector('button[data-act="pt-collapse-all"]').click();
        const collapsedHtml = body.innerHTML;
        modal.querySelector('button[data-act="pt-expand-all"]').click();
        const expandedHtml = body.innerHTML;

        // Click paragraph jump button -> calls ZL_OPEN_CODE and closes modal
        const jumpBtns = body.querySelectorAll('button[data-act="pt-jump"]');
        const procBtn = jumpBtns.find((b) => b.dataset.para === '2000-PROCESS');
        procBtn.click();
        const openAfterJump = window.ZL_COBOL_INTEL.isOpen();

        // All-cyclic graph (zero uncalled roots) falls back to first paragraph
        const cyclicTree = window.ZL_COBOL_INTEL._internal.buildParagraphCallTree([
          { name: 'A-LOOP', line: 10, complexity: 2, performedBy: [{ name: 'B-LOOP', line: 22 }], performs: [{ target: 'B-LOOP', thru: null, line: 12, kind: 'perform' }] },
          { name: 'B-LOOP', line: 20, complexity: 2, performedBy: [{ name: 'A-LOOP', line: 12 }], performs: [{ target: 'A-LOOP', thru: null, line: 22, kind: 'perform' }] },
        ]);

        console.log(JSON.stringify({
          paraCount: tree.paraCount,
          edgeCount: tree.edgeCount,
          maxComplexity: tree.maxComplexity,
          rootNames: tree.roots.map((r) => r.name),
          sub,
          initialHtml,
          filteredHtml,
          collapsedHtml,
          expandedHtml,
          openCodeCalls,
          openAfterJump,
          cyclicRoot: cyclicTree.roots[0]?.name,
          cyclicLeafRecursive: cyclicTree.roots[0]?.children[0]?.children[0]?.recursive,
        }));
        """,
        viewer_state={
            "open": True,
            "path": "cbl/ORDMAIN.cbl",
            "name": "ORDMAIN.cbl",
            "language": "COBOL",
            "lines": [],
            "startLine": 1,
            "analysis": {"paragraphs": paragraphs},
        },
    )

    assert res["paraCount"] == 5
    assert res["edgeCount"] == 5
    assert res["maxComplexity"] == 14
    assert res["rootNames"] == ["0000-MAIN"]
    assert res["sub"] == "5 paragraphs · 5 call edges · max cx 14"

    initial = str(res["initialHtml"])
    assert "0000-MAIN" in initial
    assert "THRU 2000-PROCESS-EXIT" in initial
    assert "GO TO" in initial
    assert "↻ recursive" in initial
    assert "cx 14" in initial
    assert "is-high" in initial
    assert "L84" in initial

    filtered = str(res["filteredHtml"])
    assert "9999-ABEND" in filtered
    assert "0000-MAIN" in filtered
    assert "1000-INIT" not in filtered

    assert " hidden>" in str(res["collapsedHtml"])
    assert " hidden>" not in str(res["expandedHtml"])
    assert res["openCodeCalls"] == [{"path": "cbl/ORDMAIN.cbl", "opts": {"line": 120}}]
    assert res["openAfterJump"] is False
    assert res["cyclicRoot"] == "A-LOOP"
    assert res["cyclicLeafRecursive"] is True


def test_dataflow_live_fetch_role_filter_peer_chaining_boundaries_and_highlights() -> (
    None
):
    """Live /api/source/dataflow fetch, X-Floorplan-Token, role filters, peers, boundaries, highlights."""
    mock_fetch = r"""
    (url, opts) => {
      if (url.includes('/api/source/dataflow') && url.includes('field=WS-NET-TOTAL')) {
        return Promise.resolve({
          ok: true,
          status: 200,
          json: async () => ({
            path: 'cbl/ORDMAIN.cbl',
            field: 'WS-NET-TOTAL',
            definition: {
              name: 'WS-NET-TOTAL',
              level: '05',
              pic: 'S9(07)V99',
              usage: 'COMP-3',
              parent: 'WS-CALC-FIELDS',
              section: 'WORKING-STORAGE',
              path: 'cbl/ORDMAIN.cbl',
              line: 42,
              fromCopybook: false,
              conditions: [{ name: 'WS-NET-ZERO', value: '0', line: 43 }],
            },
            relatedNames: ['WS-NET-TOTAL', 'WS-NET-ZERO'],
            events: [
              { line: 103, paragraph: '2100-CALC', role: 'write', op: 'COMPUTE', text: 'COMPUTE WS-NET-TOTAL = WS-SUBTOTAL + WS-TAX', peers: ['WS-SUBTOTAL', 'WS-TAX'] },
              { line: 112, paragraph: '2100-CALC', role: 'cond', op: 'IF', text: 'IF WS-NET-ZERO', peers: [] },
              { line: 120, paragraph: '2200-SAVE', role: 'pass', op: 'CALL USING', text: "CALL 'TAXCALC' USING WS-NET-TOTAL", peers: [] },
              { line: 128, paragraph: '2200-SAVE', role: 'read', op: 'MOVE', text: 'MOVE WS-NET-TOTAL TO OUT-TOTAL', peers: ['OUT-TOTAL'] },
            ],
            boundaries: [
              { kind: 'call', target: 'TAXCALC', path: 'cbl/TAXCALC.cbl', line: 120, label: "CALL 'TAXCALC' USING" },
              { kind: 'copybook', target: 'CUSTREC', path: 'cpy/CUSTREC.cpy', line: 10, label: 'Copybook CUSTREC.cpy' },
            ],
            counts: { writes: 1, reads: 1, conds: 1, passes: 1 },
            truncated: false,
          }),
        });
      }
      if (url.includes('/api/source/dataflow') && url.includes('field=WS-SUBTOTAL')) {
        return Promise.resolve({
          ok: true,
          status: 200,
          json: async () => ({
            path: 'cbl/ORDMAIN.cbl',
            field: 'WS-SUBTOTAL',
            definition: {
              name: 'WS-SUBTOTAL',
              level: '05',
              pic: 'S9(07)V99',
              section: 'WORKING-STORAGE',
              path: 'cbl/ORDMAIN.cbl',
              line: 40,
              conditions: [],
            },
            relatedNames: ['WS-SUBTOTAL'],
            events: [
              { line: 95, paragraph: '2100-CALC', role: 'write', op: 'MOVE', text: 'MOVE IN-AMT TO WS-SUBTOTAL', peers: ['IN-AMT'] },
            ],
            boundaries: [],
            counts: { writes: 1, reads: 0, conds: 0, passes: 0 },
            truncated: false,
          }),
        });
      }
      return Promise.resolve({ ok: false, status: 404, json: async () => ({}) });
    }
    """

    res = _run_intel_harness(
        r"""
        await window.ZL_OPEN_DATAFLOW('WS-NET-TOTAL');
        const modal = document.getElementById('zl-dataflow-modal');
        const scroll = modal.querySelector('[data-role="df-scroll"]');
        const initialHtml = scroll.innerHTML;
        const hlInitial = flowHighlightCalls[flowHighlightCalls.length - 1];

        // Filter to Writes only -> updates timeline and highlights
        const writePill = scroll.querySelector('button[data-act="df-filter"][data-role-filter="write"]');
        writePill.click();
        const writeOnlyHtml = scroll.innerHTML;
        const hlWriteOnly = flowHighlightCalls[flowHighlightCalls.length - 1];

        // Click peer variable chip WS-SUBTOTAL -> chains immediately + populates trail
        const peerBtn = scroll.querySelector('button[data-act="df-peer"][data-field="WS-SUBTOTAL"]');
        peerBtn.click();
        await new Promise((r) => setTimeout(r, 20));
        const afterPeerState = window.ZL_COBOL_INTEL._internal.getState();
        const trailHtml = modal.querySelector('[data-role="df-trail"]').innerHTML;

        // Click <- Back -> returns to WS-NET-TOTAL
        const backBtn = modal.querySelector('[data-role="df-trail"]').querySelector('button[data-act="df-back"]');
        backBtn.click();
        await new Promise((r) => setTimeout(r, 20));
        const afterBackState = window.ZL_COBOL_INTEL._internal.getState();

        // Click CALL boundary chip -> opens ZL_OPEN_CONTRACT and closes modal
        const callChip = scroll.querySelector('button[data-act="df-boundary"][data-bkind="call"]');
        callChip.click();
        const openAfterBoundary = window.ZL_COBOL_INTEL.isOpen();
        const hlAfterClose = flowHighlightCalls[flowHighlightCalls.length - 1];

        console.log(JSON.stringify({
          fetchCalls,
          initialHtml,
          hlInitial,
          writeOnlyHtml,
          hlWriteOnly,
          afterPeerState,
          trailHtml,
          afterBackState,
          openContractCalls,
          openAfterBoundary,
          hlAfterClose,
        }));
        """,
        viewer_state={
            "open": True,
            "path": "cbl/ORDMAIN.cbl",
            "name": "ORDMAIN.cbl",
            "language": "COBOL",
            "lines": [],
            "startLine": 1,
        },
        server_cfg={
            "token": "tok-intel-99",
            "sourceSymbols": True,
            "sourceDataflow": True,
            "graphSha": "sha-1",
        },
        mock_fetch_js=mock_fetch,
    )

    assert len(res["fetchCalls"]) == 2
    first_req = res["fetchCalls"][0]
    assert (
        "/api/source/dataflow?path=cbl%2FORDMAIN.cbl&field=WS-NET-TOTAL"
        in first_req["url"]
    )
    assert first_req["opts"]["headers"]["X-Floorplan-Token"] == "tok-intel-99"

    initial = str(res["initialHtml"])
    assert "WS-NET-TOTAL" in initial
    assert "PIC S9(07)V99" in initial
    assert "COMP-3" in initial
    assert "Writes (1)" in initial
    assert "Reads (1)" in initial
    assert "Checks (1)" in initial
    assert "Passed (1)" in initial
    assert "CALL 'TAXCALC' USING" in initial
    assert len(res["hlInitial"]) == 4

    write_only = str(res["writeOnlyHtml"])
    assert "COMPUTE" in write_only
    assert "MOVE WS-NET-TOTAL" not in write_only
    assert res["hlWriteOnly"] == [{"line": 103, "role": "write"}]

    assert res["afterPeerState"]["dfField"] == "WS-SUBTOTAL"
    assert res["afterPeerState"]["dfTrail"] == ["WS-NET-TOTAL"]
    assert "← Back" in str(res["trailHtml"])

    assert res["afterBackState"]["dfField"] == "WS-NET-TOTAL"
    assert res["afterBackState"]["dfTrail"] == []

    assert res["openContractCalls"] == [
        {
            "kind": "call",
            "leftPath": "cbl/ORDMAIN.cbl",
            "rightPath": "cbl/TAXCALC.cbl",
            "target": "TAXCALC",
            "leftLine": 120,
        }
    ]
    assert res["openAfterBoundary"] is False
    assert res["hlAfterClose"] == []


def test_dataflow_offline_fallback_scanner() -> None:
    """Offline fallback scans lines for writes/reads/conds/passes, 88-levels, SQL, and boundaries."""
    lines = [
        "       DATA DIVISION.",
        "       WORKING-STORAGE SECTION.",
        "       01  WS-TOTAL        PIC S9(7)V99 COMP-3.",
        "           88  WS-TOTAL-OK VALUE 100.",
        "       01  WS-SUB          PIC S9(7)V99 COMP-3.",
        "       01  WS-KEY          PIC X(08).",
        "       LINKAGE SECTION.",
        "       01  LK-AMT          PIC S9(7)V99.",
        "       PROCEDURE DIVISION.",
        "       1000-CALC.",
        "           MOVE LK-AMT TO WS-SUB.",
        "           COMPUTE WS-TOTAL = WS-SUB + 10.",
        "           IF WS-TOTAL-OK",
        "              CALL 'TAXCALC' USING WS-TOTAL",
        "           END-IF.",
        "           EXEC SQL SELECT AMT INTO :WS-TOTAL FROM ORD WHERE ID = :WS-KEY END-EXEC.",
        "           EXEC SQL INSERT INTO ORDERS (AMT) VALUES (:WS-TOTAL) END-EXEC.",
        "           EXEC SQL FETCH C1 INTO :WS-TOTAL END-EXEC.",
    ]
    res = _run_intel_harness(
        r"""
        const data = await window.ZL_OPEN_DATAFLOW('WS-TOTAL');
        const keyData = await window.ZL_OPEN_DATAFLOW('WS-KEY');
        const lkData = await window.ZL_OPEN_DATAFLOW('LK-AMT');
        console.log(JSON.stringify({ data, keyData, lkData, hlCount: flowHighlightCalls.length }));
        """,
        viewer_state={
            "open": True,
            "path": "cbl/OFFLINE.cbl",
            "name": "OFFLINE.cbl",
            "language": "COBOL",
            "lines": lines,
            "startLine": 1,
        },
        graph={"files": [{"p": "cbl/TAXCALC.cbl", "name": "TAXCALC"}]},
        server_cfg=None,
    )

    data = res["data"]
    assert data["source"] == "client"
    assert data["definition"]["pic"] == "S9(7)V99"
    role_ops = [(ev["role"], ev["op"]) for ev in data["events"]]
    assert role_ops == [
        ("write", "COMPUTE"),
        ("cond", "IF"),
        ("pass", "CALL USING"),
        ("write", "SQL INTO"),
        ("read", "EXEC SQL"),
        ("write", "SQL INTO"),
    ]
    assert data["events"][0]["paragraph"] == "1000-CALC"
    assert "WS-SUB" in data["events"][0]["peers"]
    b_kinds = {b["kind"] for b in data["boundaries"]}
    assert "call" in b_kinds
    assert "sql" in b_kinds

    # WHERE :WS-KEY in SELECT ... INTO :WS-TOTAL FROM ... WHERE ID = :WS-KEY is a read
    key_role_ops = [(ev["role"], ev["op"]) for ev in res["keyData"]["events"]]
    assert key_role_ops == [("read", "EXEC SQL")]

    lk_kinds = {b["kind"] for b in res["lkData"]["boundaries"]}
    assert "linkage" in lk_kinds


def test_refresh_cache_invalidation_and_keyboard_escape_tab_focus_trap() -> None:
    """zl-code-loaded prefetches symbols, zl-refresh invalidates caches, Escape/Tab trap works."""
    mock_fetch = r"""
    (url) => {
      if (url.includes('/api/source/symbols')) {
        return Promise.resolve({
          ok: true,
          status: 200,
          json: async () => ({
            path: 'cbl/ORDMAIN.cbl',
            language: 'COBOL',
            symbols: {
              'WS-X': { name: 'WS-X', level: '05', pic: 'X(4)', section: 'WORKING-STORAGE', path: 'cbl/ORDMAIN.cbl', line: 12, conditions: [] },
            },
            copybooksLoaded: 1,
            count: 1,
          }),
        });
      }
      if (url.includes('/api/source/dataflow')) {
        return Promise.resolve({
          ok: true,
          status: 200,
          json: async () => ({
            path: 'cbl/ORDMAIN.cbl',
            field: 'WS-X',
            definition: { name: 'WS-X', level: '05', pic: 'X(4)', line: 12, conditions: [] },
            relatedNames: ['WS-X'],
            events: [{ line: 50, paragraph: 'MAIN', role: 'write', op: 'MOVE', text: "MOVE 'A' TO WS-X", peers: [] }],
            boundaries: [],
            counts: { writes: 1, reads: 0, conds: 0, passes: 0 },
            truncated: false,
          }),
        });
      }
      return Promise.resolve({ ok: false, status: 404, json: async () => ({}) });
    }
    """

    res = _run_intel_harness(
        r"""
        const CI = window.ZL_COBOL_INTEL;

        // 1. zl-code-loaded triggers gentle live prefetch of /api/source/symbols
        window.dispatchEvent(new CustomEvent('zl-code-loaded', {
          detail: { path: 'cbl/ORDMAIN.cbl', language: 'COBOL' },
        }));
        await new Promise((r) => setTimeout(r, 20));
        const fetchesAfterLoad = fetchCalls.length;
        const cachedSym = CI.lookupSymbol('WS-X');

        // 2. Fetch dataflow (caches it), then fire zl-refresh -> caches cleared & refetched
        await CI.openDataFlow('WS-X');
        const cacheBeforeRefresh = CI._internal.getState();
        window.dispatchEvent(new CustomEvent('zl-refresh', { detail: { state: 'idle' } }));
        await new Promise((r) => setTimeout(r, 25));
        const fetchesAfterRefresh = fetchCalls.length;
        const symCacheAfterRefresh = CI._internal.getState().symbolCacheSize;

        // 3. Escape closes Data Flow modal & restores trigger focus
        CI.close(false);
        const triggerBtn = makeEl('button', { id: 'fake-trigger' });
        document.body.appendChild(triggerBtn);
        triggerBtn.focus();
        await CI.openDataFlow('WS-X', { triggerEl: triggerBtn });

        // Tab focus trap inside Data Flow dialog
        const tabEv = { key: 'Tab', shiftKey: false, preventDefault() { this.pd = true; }, stopImmediatePropagation() { this.sip = true; } };
        const tabHandled = CI.handleKeydown(tabEv);
        const activeAfterTab = document.activeElement?.getAttribute?.('data-act') || document.activeElement?.getAttribute?.('data-role') || document.activeElement?.tagName;

        // Shift+Tab cycles backward
        const shiftTabEv = { key: 'Tab', shiftKey: true, preventDefault() { this.pd = true; }, stopImmediatePropagation() { this.sip = true; } };
        const shiftTabHandled = CI.handleKeydown(shiftTabEv);

        // Escape closes Data Flow modal and restores focus to triggerBtn
        const escDf = { key: 'Escape', preventDefault() { this.pd = true; }, stopImmediatePropagation() { this.sip = true; } };
        const escDfHandled = CI.handleKeydown(escDf);
        const focusAfterDfEsc = document.activeElement?.id;

        // Escape closes Para Tree modal and restores focus
        triggerBtn.focus();
        CI.openParaTree({ triggerEl: triggerBtn, paragraphs: [{ name: 'P1', line: 10, complexity: 1, performedBy: [], performs: [] }] });
        const escPt = { key: 'Escape', preventDefault() { this.pd = true; }, stopImmediatePropagation() { this.sip = true; } };
        const escPtHandled = CI.handleKeydown(escPt);
        const focusAfterPtEsc = document.activeElement?.id;

        // Escape closes floating hover tooltip
        CI._internal.showTooltipForSymbol(cachedSym, 'cbl/ORDMAIN.cbl', { left: 20, top: 20, bottom: 40 });
        const escTip = { key: 'Escape', preventDefault() { this.pd = true; }, stopImmediatePropagation() { this.sip = true; } };
        const escTipHandled = CI.handleKeydown(escTip);
        const tipOpenAfterEsc = CI._internal.getState().tipOpen;

        // Escape when nothing is open returns false
        const escIdleHandled = CI.handleKeydown({ key: 'Escape', preventDefault() {}, stopImmediatePropagation() {} });

        console.log(JSON.stringify({
          fetchesAfterLoad,
          cachedSym,
          cacheBeforeRefresh,
          fetchesAfterRefresh,
          symCacheAfterRefresh,
          tabHandled,
          activeAfterTab,
          shiftTabHandled,
          escDfHandled,
          focusAfterDfEsc,
          escPtHandled,
          focusAfterPtEsc,
          escTipHandled,
          tipOpenAfterEsc,
          escIdleHandled,
        }));
        """,
        viewer_state={
            "open": True,
            "path": "cbl/ORDMAIN.cbl",
            "name": "ORDMAIN.cbl",
            "language": "COBOL",
            "lines": [],
            "startLine": 1,
        },
        server_cfg={
            "token": "tok-refresh",
            "sourceSymbols": True,
            "sourceDataflow": True,
            "graphSha": "sha-r1",
        },
        mock_fetch_js=mock_fetch,
    )

    assert res["fetchesAfterLoad"] == 1
    assert res["cachedSym"]["pic"] == "X(4)"
    assert res["cacheBeforeRefresh"]["symbolCacheSize"] == 1
    assert res["cacheBeforeRefresh"]["dataflowCacheSize"] == 1
    # zl-refresh invalidated caches and re-fetched dataflow for the open modal
    assert res["fetchesAfterRefresh"] == 3
    assert res["symCacheAfterRefresh"] == 0

    assert res["tabHandled"] is True
    assert res["activeAfterTab"] is not None
    assert res["shiftTabHandled"] is True
    assert res["escDfHandled"] is True
    assert res["focusAfterDfEsc"] == "fake-trigger"
    assert res["escPtHandled"] is True
    assert res["focusAfterPtEsc"] == "fake-trigger"
    assert res["escTipHandled"] is True
    assert res["tipOpenAfterEsc"] is False
    assert res["escIdleHandled"] is False


def test_b2_self_recursive_root_with_object_performed_by() -> None:
    """B2: Self-recursive root with {name, line} performedBy stays in roots alongside another root."""
    res = _run_intel_harness(
        r"""
        const tree = window.ZL_COBOL_INTEL._internal.buildParagraphCallTree([
          {
            name: '0000-SELF-REC',
            line: 10,
            complexity: 4,
            performedBy: [{ name: '0000-SELF-REC', line: 14 }],
            performs: [
              { target: '1000-CHILD', thru: null, line: 12, kind: 'perform' },
              { target: '0000-SELF-REC', thru: null, line: 14, kind: 'perform' },
            ],
            fallthrough: null,
          },
          {
            name: '1000-CHILD',
            line: 30,
            complexity: 2,
            performedBy: [{ name: '0000-SELF-REC', line: 12 }],
            performs: [],
            fallthrough: null,
          },
          {
            name: '9000-OTHER-ROOT',
            line: 50,
            complexity: 1,
            performedBy: [],
            performs: [],
            fallthrough: null,
          },
        ]);

        // Legacy string[] performedBy remains supported as well
        const legacyTree = window.ZL_COBOL_INTEL._internal.buildParagraphCallTree([
          { name: 'MAIN-STR', line: 1, complexity: 1, performedBy: ['MAIN-STR'], performs: [{ target: 'MAIN-STR', thru: null, line: 3, kind: 'perform' }] },
          { name: 'AUX-STR', line: 10, complexity: 1, performedBy: [], performs: [] },
        ]);

        console.log(JSON.stringify({
          rootNames: tree.roots.map((r) => r.name),
          selfRecChildren: tree.roots[0]?.children?.map((c) => ({ name: c.name, recursive: c.recursive })),
          legacyRoots: legacyTree.roots.map((r) => r.name),
        }));
        """,
    )

    assert res["rootNames"] == ["0000-SELF-REC", "9000-OTHER-ROOT"]
    assert res["selfRecChildren"] == [
        {"name": "1000-CHILD", "recursive": False},
        {"name": "0000-SELF-REC", "recursive": True},
    ]
    assert res["legacyRoots"] == ["MAIN-STR", "AUX-STR"]


def test_m2_modal_focus_trap_skips_collapsed_and_isolates_hotkeys() -> None:
    """M2: Tab skips collapsed tree children; modals stop bubble keydown & consume single-key hotkeys."""
    paragraphs = [
        {
            "name": "0000-MAIN",
            "line": 10,
            "complexity": 2,
            "performedBy": [],
            "performs": [
                {
                    "target": "1000-HIDDEN-CHILD",
                    "thru": None,
                    "line": 12,
                    "kind": "perform",
                },
            ],
            "fallthrough": None,
        },
        {
            "name": "1000-HIDDEN-CHILD",
            "line": 20,
            "complexity": 1,
            "performedBy": [{"name": "0000-MAIN", "line": 12}],
            "performs": [],
            "fallthrough": None,
        },
    ]
    lines = [
        "       DATA DIVISION.",
        "       WORKING-STORAGE SECTION.",
        "       01  WS-A PIC X(4).",
        "       01  WS-B PIC X(4).",
        "       PROCEDURE DIVISION.",
        "       0000-MAIN.",
        "           MOVE WS-A TO WS-B.",
    ]
    res = _run_intel_harness(
        r"""
        const CI = window.ZL_COBOL_INTEL;
        const bodyKeyEvents = [];
        document.body.addEventListener('keydown', (e) => {
          bodyKeyEvents.push(e.key);
        });

        // 1. Open Paragraph Tree, collapse all -> child button inside <ul hidden> must NOT enter Tab cycle
        CI.openParaTree({ paragraphs: VIEWER_STATE.analysis.paragraphs });
        const ptModal = document.getElementById('zl-para-tree-modal');
        ptModal.querySelector('button[data-act="pt-collapse-all"]').click();

        const visitedParas = [];
        const closeBtn = ptModal.querySelector('button[data-act="pt-close"]');
        closeBtn.focus();
        for (let i = 0; i < 12; i += 1) {
          const ev = { key: 'Tab', shiftKey: false, preventDefault() {}, stopImmediatePropagation() {} };
          CI.handleKeydown(ev);
          const p = document.activeElement?.dataset?.para;
          if (p) visitedParas.push(p);
        }

        // Single-key '/' while focused on a button inside Para Tree modal returns true without preventDefault
        closeBtn.focus();
        const slashPt = { key: '/', target: closeBtn, ctrlKey: false, metaKey: false, altKey: false, preventDefault() { this.pd = true; }, stopImmediatePropagation() {} };
        const slashPtHandled = CI.handleKeydown(slashPt);
        const ctrlKPt = { key: 'k', target: closeBtn, ctrlKey: true, metaKey: false, altKey: false, preventDefault() { this.pd = true; }, stopImmediatePropagation() {} };
        const ctrlKPtHandled = CI.handleKeydown(ctrlKPt);

        // Bubble-phase keydown on Para Tree filter stops at #zl-para-tree-modal (never reaches body)
        const ptFilter = ptModal.querySelector('[data-role="pt-filter"]');
        const ptBubbleEv = ptFilter.dispatch('keydown', { key: '/' });

        // 2. Open Data Flow -> Enter in input triggers trace AND stops before document.body
        await CI.openDataFlow('WS-A');
        const dfModal = document.getElementById('zl-dataflow-modal');
        const dfInput = dfModal.querySelector('[data-role="df-field-input"]');
        dfInput.value = 'WS-B';
        const dfEnterEv = dfInput.dispatch('keydown', { key: 'Enter' });
        await new Promise((r) => setTimeout(r, 20));
        const fieldAfterEnter = CI._internal.getState().dfField;

        // Single-key '/' on Data Flow close button returns true without preventDefault
        const dfClose = dfModal.querySelector('button[data-act="df-close"]');
        dfClose.focus();
        const slashDf = { key: '/', target: dfClose, ctrlKey: false, metaKey: false, altKey: false, preventDefault() { this.pd = true; }, stopImmediatePropagation() {} };
        const slashDfHandled = CI.handleKeydown(slashDf);
        const dfSlashBubble = dfClose.dispatch('keydown', { key: '/' });

        console.log(JSON.stringify({
          visitedParas,
          slashPtHandled,
          slashPtPrevented: Boolean(slashPt.pd),
          ctrlKPtHandled,
          ptBubbleStopped: Boolean(ptBubbleEv._stopped),
          dfEnterStopped: Boolean(dfEnterEv._stopped),
          fieldAfterEnter,
          slashDfHandled,
          slashDfPrevented: Boolean(slashDf.pd),
          dfSlashBubbleStopped: Boolean(dfSlashBubble._stopped),
          bodyKeyEvents,
        }));
        """,
        viewer_state={
            "open": True,
            "path": "cbl/ORDMAIN.cbl",
            "name": "ORDMAIN.cbl",
            "language": "COBOL",
            "lines": lines,
            "startLine": 1,
            "analysis": {"paragraphs": paragraphs},
        },
    )

    assert "0000-MAIN" in res["visitedParas"]
    assert "1000-HIDDEN-CHILD" not in res["visitedParas"]
    assert res["slashPtHandled"] is True
    assert res["slashPtPrevented"] is False
    assert res["ctrlKPtHandled"] is False
    assert res["ptBubbleStopped"] is True
    assert res["dfEnterStopped"] is True
    assert res["fieldAfterEnter"] == "WS-B"
    assert res["slashDfHandled"] is True
    assert res["slashDfPrevented"] is False
    assert res["dfSlashBubbleStopped"] is True
    assert res["bodyKeyEvents"] == []


def test_m3_cross_file_highlight_guard_file_switch_close_and_mobile_jump() -> None:
    """M3: Guard highlights on file mismatch, close Data Flow on file switch, close on mobile jump."""
    lines = [
        "       DATA DIVISION.",
        "       WORKING-STORAGE SECTION.",
        "       01  WS-AMT PIC 9(5).",
        "       PROCEDURE DIVISION.",
        "       1000-MAIN.",
        "           MOVE 1 TO WS-AMT.",
        "           DISPLAY WS-AMT.",
    ]
    res = _run_intel_harness(
        r"""
        const CI = window.ZL_COBOL_INTEL;
        await CI.openDataFlow('WS-AMT');
        const hlSameFile = flowHighlightCalls[flowHighlightCalls.length - 1];

        // 1. Simulate viewer now showing a different file -> clicking a role filter must NOT pollute highlights
        VIEWER_STATE = { ...VIEWER_STATE, path: 'cbl/OTHER.cbl', name: 'OTHER.cbl' };
        const dfModal = document.getElementById('zl-dataflow-modal');
        const scroll = dfModal.querySelector('[data-role="df-scroll"]');
        scroll.querySelector('button[data-act="df-filter"][data-role-filter="write"]').click();
        const hlMismatchedFile = flowHighlightCalls[flowHighlightCalls.length - 1];

        // 2. zl-code-loaded for a different file closes Data Flow cleanly
        window.dispatchEvent(new CustomEvent('zl-code-loaded', {
          detail: { path: 'cbl/OTHER.cbl', language: 'COBOL' },
        }));
        const openAfterFileSwitch = CI._internal.getState().dfOpen;

        // 3. Desktop (1280px): df-jump keeps Data Flow open
        VIEWER_STATE = { ...VIEWER_STATE, path: 'cbl/ORDMAIN.cbl', name: 'ORDMAIN.cbl' };
        window.innerWidth = 1280;
        await CI.openDataFlow('WS-AMT');
        scroll.querySelector('button[data-act="df-jump"]').click();
        const openAfterDesktopJump = CI._internal.getState().dfOpen;

        // 4. Mobile (<= 768px): df-jump and df-def-jump close Data Flow after jumping
        window.innerWidth = 640;
        scroll.querySelector('button[data-act="df-jump"]').click();
        const openAfterMobileJump = CI._internal.getState().dfOpen;

        await CI.openDataFlow('WS-AMT');
        scroll.querySelector('button[data-act="df-def-jump"]').click();
        const openAfterMobileDefJump = CI._internal.getState().dfOpen;

        console.log(JSON.stringify({
          hlSameFile,
          hlMismatchedFile,
          openAfterFileSwitch,
          openAfterDesktopJump,
          openAfterMobileJump,
          openAfterMobileDefJump,
          openCodeCalls,
        }));
        """,
        viewer_state={
            "open": True,
            "path": "cbl/ORDMAIN.cbl",
            "name": "ORDMAIN.cbl",
            "language": "COBOL",
            "lines": lines,
            "startLine": 1,
        },
    )

    assert len(res["hlSameFile"]) == 2
    assert res["hlMismatchedFile"] == []
    assert res["openAfterFileSwitch"] is False
    assert res["openAfterDesktopJump"] is True
    assert res["openAfterMobileJump"] is False
    assert res["openAfterMobileDefJump"] is False
    assert len(res["openCodeCalls"]) == 3


def test_m4_mousemove_uses_get_meta_without_get_state_cloning() -> None:
    """M4: Hover mousemove uses getMeta() and avoids calling getState() once symbols are cached."""
    cobol_lines = [
        "       DATA DIVISION.",
        "       WORKING-STORAGE SECTION.",
        "       01  WS-PRICE PIC 9(5)V99.",
        "       PROCEDURE DIVISION.",
        "       1000-MAIN.",
        "           DISPLAY WS-PRICE.",
    ]
    res = _run_intel_harness(
        r"""
        let getMetaCalls = 0;
        let getStateCalls = 0;
        window.ZL_CODE_VIEWER = {
          getMeta() {
            getMetaCalls += 1;
            const { lines, splitLines, analysis, ...meta } = VIEWER_STATE;
            return meta;
          },
          getState() {
            getStateCalls += 1;
            return VIEWER_STATE;
          },
          setFlowHighlights(events) { flowHighlightCalls.push(events); },
          openSplit(path, opts) { openSplitCalls.push({ path, opts }); },
        };

        // Prime symbol cache via zl-code-loaded
        window.dispatchEvent(new CustomEvent('zl-code-loaded', {
          detail: { path: 'cbl/ORDMAIN.cbl', language: 'COBOL' },
        }));
        getMetaCalls = 0;
        getStateCalls = 0;

        const codeSpan = makeEl('span', { class: 'zl-cv-code' });
        const tokSpan = makeEl('span', { class: 'zl-tok-var' });
        tokSpan.textContent = 'WS-PRICE';
        codeSpan.appendChild(tokSpan);
        mainViewport.appendChild(codeSpan);

        for (let i = 0; i < 8; i += 1) {
          tokSpan.dispatch('mousemove', { clientX: 120 + i, clientY: 160 });
        }
        await new Promise((r) => setTimeout(r, 220));
        const tipSym = window.ZL_COBOL_INTEL._internal.getState().tipSymbol;

        console.log(JSON.stringify({ getMetaCalls, getStateCalls, tipSym }));
        """,
        viewer_state={
            "open": True,
            "path": "cbl/ORDMAIN.cbl",
            "name": "ORDMAIN.cbl",
            "language": "COBOL",
            "lines": cobol_lines,
            "startLine": 1,
        },
    )

    assert res["getMetaCalls"] >= 8
    assert res["getStateCalls"] == 0
    assert res["tipSym"] == "WS-PRICE"


def test_m2_copybooks_loaded_array_and_m3_scroll_cancels_pending_hover_timer() -> None:
    """m2: copybooksLoaded parses string[] lengths; m3: scroll cancels queued hover timers."""
    mock_fetch = r"""
    (url) => {
      if (url.includes('/api/source/symbols') && url.includes('ARR')) {
        return Promise.resolve({
          ok: true,
          status: 200,
          json: async () => ({
            path: 'cbl/ARR.cbl',
            language: 'COBOL',
            symbols: {
              'WS-ARR': { name: 'WS-ARR', level: '05', pic: 'X(4)', section: 'WORKING-STORAGE', path: 'cbl/ARR.cbl', line: 5, conditions: [] },
            },
            copybooksLoaded: ['CUSTREC.cpy', 'ORDCOM.cpy'],
            count: 1,
          }),
        });
      }
      if (url.includes('/api/source/symbols') && url.includes('NUM')) {
        return Promise.resolve({
          ok: true,
          status: 200,
          json: async () => ({
            path: 'cbl/NUM.cbl',
            language: 'COBOL',
            symbols: {
              'WS-NUM': { name: 'WS-NUM', level: '05', pic: '9(4)', section: 'WORKING-STORAGE', path: 'cbl/NUM.cbl', line: 5, conditions: [] },
            },
            copybooksLoaded: 3,
            count: 1,
          }),
        });
      }
      return Promise.resolve({ ok: false, status: 404, json: async () => ({}) });
    }
    """
    res = _run_intel_harness(
        r"""
        const CI = window.ZL_COBOL_INTEL;
        const arrEntry = await CI._internal.loadSymbolsForPath('cbl/ARR.cbl');
        const numEntry = await CI._internal.loadSymbolsForPath('cbl/NUM.cbl');

        // m3: Queue a 180ms hover timer while tipOpen is false, then scroll before dwell elapses
        const codeSpan = makeEl('span', { class: 'zl-cv-code' });
        const tokSpan = makeEl('span', { class: 'zl-tok-var' });
        tokSpan.textContent = 'WS-ARR';
        codeSpan.appendChild(tokSpan);
        mainViewport.appendChild(codeSpan);

        tokSpan.dispatch('mousemove', { clientX: 120, clientY: 160 });
        const tipBeforeScroll = CI._internal.getState().tipOpen;
        // Fire scroll on viewport (bubbles up to #zl-code-drawer listener)
        mainViewport.dispatch('scroll');
        await new Promise((r) => setTimeout(r, 240));
        const tipAfterScrollAndDwell = CI._internal.getState().tipOpen;

        console.log(JSON.stringify({
          arrCopybooksLoaded: arrEntry?.copybooksLoaded,
          numCopybooksLoaded: numEntry?.copybooksLoaded,
          tipBeforeScroll,
          tipAfterScrollAndDwell,
        }));
        """,
        viewer_state={
            "open": True,
            "path": "cbl/ARR.cbl",
            "name": "ARR.cbl",
            "language": "COBOL",
            "lines": [],
            "startLine": 1,
        },
        server_cfg={
            "token": "tok-m2-m3",
            "sourceSymbols": True,
            "sourceDataflow": True,
            "graphSha": "sha-m2",
        },
        mock_fetch_js=mock_fetch,
    )

    assert res["arrCopybooksLoaded"] == 2
    assert res["numCopybooksLoaded"] == 3
    assert res["tipBeforeScroll"] is False
    assert res["tipAfterScrollAndDwell"] is False


def test_cobol_extended_hover_paragraphs_fd_files_calls_cics_sql_and_source_intel_alias() -> (
    None
):
    """COBOL hover cards cover paragraphs/sections, FD/SELECT files with JCL bindings, CALL/COPY/CICS/SQL, and ZL_SOURCE_INTEL."""
    cobol_lines = [
        "       IDENTIFICATION DIVISION.",
        "       PROGRAM-ID. ORDMAIN.",
        "       ENVIRONMENT DIVISION.",
        "       INPUT-OUTPUT SECTION.",
        "       FILE-CONTROL.",
        "           SELECT CUST-FILE ASSIGN TO UT-S-CUSTDD",
        "               ORGANIZATION IS SEQUENTIAL",
        "               FILE STATUS IS WS-STAT.",
        "       DATA DIVISION.",
        "       FILE SECTION.",
        "       FD  CUST-FILE.",
        "       01  CUST-REC          PIC X(80).",
        "       WORKING-STORAGE SECTION.",
        "       01  WS-STAT           PIC X(02).",
        "       COPY CUSTREC.",
        "       PROCEDURE DIVISION.",
        "       0000-MAIN.",
        "           PERFORM 2000-PROCESS",
        "           GOBACK.",
        "       2000-PROCESS.",
        "           IF WS-STAT = '00'",
        "              CALL 'ORDCALC' USING CUST-REC",
        "              EXEC CICS SEND MAP('ORDMAP1') MAPSET('ORDMAP') END-EXEC",
        "              EXEC SQL SELECT ID FROM ORDERS_TBL END-EXEC",
        "           END-IF.",
    ]
    graph = {
        "files": [
            {
                "p": "cbl/ORDMAIN.cbl",
                "name": "ORDMAIN",
                "l": "COBOL",
                "kind": "program",
                "loc": 50,
            },
            {
                "p": "cbl/ORDCALC.cbl",
                "name": "ORDCALC",
                "l": "COBOL",
                "kind": "program",
                "loc": 90,
                "d": "Calculates customer order discounts",
            },
            {
                "p": "cpy/CUSTREC.cpy",
                "name": "CUSTREC",
                "l": "COBOL",
                "kind": "copybook",
                "loc": 18,
                "d": "Shared customer record layout",
            },
            {
                "p": "bms/ORDMAP.bms",
                "name": "ORDMAP",
                "l": "BMS",
                "kind": "bms",
                "loc": 40,
            },
            {
                "p": "jcl/NIGHTLY.jcl",
                "name": "NIGHTLY",
                "l": "JCL",
                "kind": "job",
                "loc": 35,
            },
        ],
        "devres": [
            {
                "kind": "db2_table",
                "name": "ORDERS_TBL",
                "summary": "DB2 customer orders table",
                "file": "ddl/ORDERS.sql",
                "schema": {
                    "kind": "db2",
                    "source": "ddl/ORDERS.sql",
                    "pk": ["ORDER_ID"],
                    "columns": [{"n": "ORDER_ID", "type": "INTEGER", "pk": True}],
                },
            }
        ],
        "crud": {
            "members": [{"name": "NIGHTLY", "ref": "f:jcl/NIGHTLY.jcl"}],
            "stores": [{"name": "PROD.CUST.MASTER", "kind": "dataset"}],
            "disp": [[0, 0, [["STEP01", "CUSTDD", "SHR", "KEEP", 14]]]],
        },
    }
    res = _run_intel_harness(
        r"""
        const SI = window.ZL_SOURCE_INTEL;
        const CI = window.ZL_COBOL_INTEL;
        const aliasEqual = SI === CI;

        const paraSym = SI.lookupSymbol('2000-PROCESS');
        const paraHtml = SI._internal.renderTooltipHtml(paraSym, 'cbl/ORDMAIN.cbl');

        const fdSym = SI.lookupSymbol('CUST-FILE');
        const fdHtml = SI._internal.renderTooltipHtml(fdSym, 'cbl/ORDMAIN.cbl');

        const callSym = SI.lookupSymbol('ORDCALC');
        const callHtml = SI._internal.renderTooltipHtml(callSym, 'cbl/ORDMAIN.cbl');

        const copySym = SI.lookupSymbol('CUSTREC');
        const copyHtml = SI._internal.renderTooltipHtml(copySym, 'cbl/ORDMAIN.cbl');

        const cicsCmd = SI._internal.resolveHoverForLine(
          "EXEC CICS SEND MAP('ORDMAP1') MAPSET('ORDMAP') END-EXEC",
          'SEND',
          { path: 'cbl/ORDMAIN.cbl', language: 'COBOL', lines: VIEWER_STATE.lines }
        );
        const cicsMapset = SI._internal.resolveHoverForLine(
          "EXEC CICS SEND MAP('ORDMAP1') MAPSET('ORDMAP') END-EXEC",
          'ORDMAP',
          { path: 'cbl/ORDMAIN.cbl', language: 'COBOL', lines: VIEWER_STATE.lines }
        );
        const sqlTbl = SI._internal.resolveHoverForLine(
          'EXEC SQL SELECT ID FROM ORDERS_TBL END-EXEC',
          'ORDERS_TBL',
          { path: 'cbl/ORDMAIN.cbl', language: 'COBOL', lines: VIEWER_STATE.lines }
        );

        // Clicking "Open Call Tree" inside paragraph hover card opens #zl-para-tree-modal
        SI._internal.showTooltipForSymbol(paraSym, 'cbl/ORDMAIN.cbl', { left: 20, top: 20, bottom: 40 });
        const tipEl = document.getElementById('zl-intel-tip');
        tipEl.querySelector('button[data-act="tip-para-tree"]').click();
        const paraModalOpened = SI._internal.getState().paraOpen;

        console.log(JSON.stringify({
          aliasEqual,
          paraSym,
          paraHtml,
          fdSym,
          fdHtml,
          callHtml,
          copyHtml,
          cicsCmd,
          cicsMapset,
          sqlTbl,
          paraModalOpened,
        }));
        """,
        viewer_state={
            "open": True,
            "path": "cbl/ORDMAIN.cbl",
            "name": "ORDMAIN.cbl",
            "language": "COBOL",
            "lines": cobol_lines,
            "startLine": 1,
        },
        graph=graph,
    )

    assert res["aliasEqual"] is True
    assert res["paraSym"]["kind"] == "paragraph"
    assert "0000-MAIN" in str(res["paraHtml"])
    assert "Open Call Tree" in str(res["paraHtml"])
    assert "Find in Code" in str(res["paraHtml"])
    assert res["paraModalOpened"] is True

    assert res["fdSym"]["kind"] == "file"
    assert "CUSTDD" in str(res["fdHtml"])
    assert "PROD.CUST.MASTER" in str(res["fdHtml"])
    assert "Lineage" in str(res["fdHtml"])
    assert "CRUD" in str(res["fdHtml"])

    assert "Calculates customer order discounts" in str(res["callHtml"])
    assert "Open in Split" in str(res["callHtml"])
    assert "Shared customer record layout" in str(res["copyHtml"])
    assert res["cicsCmd"]["name"] == "EXEC CICS SEND"
    assert res["cicsMapset"]["path"] == "bms/ORDMAP.bms"
    assert res["sqlTbl"]["name"] == "ORDERS_TBL"
    assert res["sqlTbl"]["path"] == "ddl/ORDERS.sql"


def test_jcl_and_proc_hover_steps_dds_dotted_dsn_gdg_symbolics_disp_cond_utilities() -> (
    None
):
    """JCL & PROC hover cards decode steps, DDs, dotted/GDG DSNs, &SYMBOLICs, DISP risks, COND/IF, and z/OS utilities."""
    jcl_lines = [
        "//NIGHTLY  JOB (ACCT),'BATCH',CLASS=A",
        "//         SET HLQ=PROD",
        "//STEP01   EXEC PGM=ORDMAIN,COND=(4,LT)",
        "//CUSTDD   DD  DSN=&HLQ..CUST.MASTER(+1),DISP=(NEW,CATLG,DELETE)",
        "//OLDFILE  DD  DSN=PROD.TEMP.WORK,DISP=(OLD,DELETE,DELETE)",
        "//         IF (STEP01.RC = 0) THEN",
        "//STEP02   EXEC PGM=IDCAMS",
        "//SYSIN    DD  *",
        "//         ENDIF",
    ]
    graph = {
        "files": [
            {
                "p": "cbl/ORDMAIN.cbl",
                "name": "ORDMAIN",
                "l": "COBOL",
                "kind": "program",
                "loc": 120,
                "d": "Main nightly order processor",
            },
        ],
        "datasets": [
            {
                "name": "PROD.CUST.MASTER",
                "readers": ["BILLRUN"],
                "writers": ["ORDMAIN"],
                "layouts": [{"source": {"path": "cpy/CUSTREC.cpy", "line": 1}}],
                "gdg": {"limit": 7},
            }
        ],
    }
    res = _run_intel_harness(
        r"""
        const SI = window.ZL_SOURCE_INTEL;
        const opts = { path: 'jcl/NIGHTLY.jcl', language: 'JCL', lines: VIEWER_STATE.lines };

        const stepSym = SI._internal.resolveHoverForLine(VIEWER_STATE.lines[2], 'STEP01', { ...opts, line: 3 });
        const pgmSym = SI._internal.resolveHoverForLine(VIEWER_STATE.lines[2], 'ORDMAIN', { ...opts, line: 3 });
        const condSym = SI._internal.resolveHoverForLine(VIEWER_STATE.lines[2], 'COND', { ...opts, line: 3 });
        const ddSym = SI._internal.resolveHoverForLine(VIEWER_STATE.lines[3], 'CUSTDD', { ...opts, line: 4 });
        const symParam = SI._internal.resolveHoverForLine(VIEWER_STATE.lines[3], '&HLQ', { ...opts, line: 4 });
        const dsnGdg = SI._internal.resolveHoverForLine(VIEWER_STATE.lines[3], 'MASTER', { ...opts, line: 4 });
        const dispNew = SI._internal.resolveHoverForLine(VIEWER_STATE.lines[3], 'CATLG', { ...opts, line: 4 });
        const dispRisk = SI._internal.resolveHoverForLine(VIEWER_STATE.lines[4], 'DISP', { ...opts, line: 5 });
        const ifGuard = SI._internal.resolveHoverForLine(VIEWER_STATE.lines[5], 'IF', { ...opts, line: 6 });
        const utilIdcams = SI._internal.resolveHoverForLine(VIEWER_STATE.lines[6], 'IDCAMS', { ...opts, line: 7 });
        const utilDfsort = SI._internal.resolveHoverForLine('//S3 EXEC PGM=DFSORT', 'DFSORT', { ...opts, line: 8 });
        const utilIefbr14 = SI._internal.resolveHoverForLine('//S4 EXEC PGM=IEFBR14', 'IEFBR14', { ...opts, line: 9 });
        const utilIkjeft01 = SI._internal.resolveHoverForLine('//S5 EXEC PGM=IKJEFT01', 'IKJEFT01', { ...opts, line: 10 });
        const utilDfhcsdup = SI._internal.resolveHoverForLine('//S6 EXEC PGM=DFHCSDUP', 'DFHCSDUP', { ...opts, line: 11 });
        const utilDfsrrc00 = SI._internal.resolveHoverForLine('//S7 EXEC PGM=DFSRRC00', 'DFSRRC00', { ...opts, line: 12 });

        // Real DOM dwell hover on JCL line opens tooltip after 180ms!
        const rowEl = makeEl('div', { class: 'zl-cv-row', 'data-line': '3' });
        const codeSpan = makeEl('span', { class: 'zl-cv-code' });
        const stepSpan = makeEl('span', { class: 'zl-tok-label' });
        stepSpan.textContent = 'STEP01';
        codeSpan.textContent = '//STEP01   EXEC PGM=ORDMAIN,COND=(4,LT)';
        codeSpan.appendChild(stepSpan);
        rowEl.appendChild(codeSpan);
        mainViewport.appendChild(rowEl);

        stepSpan.dispatch('mousemove', { clientX: 110, clientY: 140 });
        await new Promise((r) => setTimeout(r, 220));
        const jclHoverOpen = SI._internal.getState().tipOpen;
        const jclHoverSym = SI._internal.getState().tipSymbol;
        const jclTipHtml = document.getElementById('zl-intel-tip').innerHTML;

        console.log(JSON.stringify({
          stepSym,
          pgmSym,
          condSym,
          ddSym,
          symParam,
          dsnGdg,
          dispNew,
          dispRisk,
          ifGuard,
          utilIdcams,
          utilNames: [utilDfsort?.name, utilIefbr14?.name, utilIkjeft01?.name, utilDfhcsdup?.name, utilDfsrrc00?.name],
          jclHoverOpen,
          jclHoverSym,
          jclTipHtml,
        }));
        """,
        viewer_state={
            "open": True,
            "path": "jcl/NIGHTLY.jcl",
            "name": "NIGHTLY.jcl",
            "language": "JCL",
            "lines": jcl_lines,
            "startLine": 1,
        },
        graph=graph,
    )

    assert res["stepSym"]["kind"] == "step"
    assert "PGM=ORDMAIN" in res["stepSym"]["sigBadge"]
    assert res["pgmSym"]["path"] == "cbl/ORDMAIN.cbl"
    assert "RUNS when any prior step RC <= 4" in res["condSym"]["summary"]
    assert res["ddSym"]["kind"] == "dd"
    assert "ORDMAIN" in json.dumps(res["ddSym"]["kvs"])
    assert res["symParam"]["kind"] == "symbolic"
    assert "= PROD" in res["symParam"]["sigBadge"]
    assert res["dsnGdg"]["name"] == "PROD.CUST.MASTER(+1)"
    assert "+1 new GDG generation" in json.dumps(res["dsnGdg"])
    assert "1W / 1R" in res["dsnGdg"]["sigBadge"]
    assert "CATLG" in res["dispNew"]["summary"]
    assert "Destructive disposition" in res["dispRisk"]["risk"]
    assert "STEP01.RC = 0" in res["ifGuard"]["summary"]
    assert "Access Method Services" in res["utilIdcams"]["summary"]
    assert res["utilNames"] == [
        "DFSORT",
        "IEFBR14",
        "IKJEFT01",
        "DFHCSDUP",
        "DFSRRC00",
    ]
    assert res["jclHoverOpen"] is True
    assert res["jclHoverSym"] == "STEP01"
    assert "JCL STEP" in str(res["jclTipHtml"])
    assert "Find in Code" in str(res["jclTipHtml"])


def test_pli_and_hlasm_hover_structures_procs_storage_decoders_registers_and_mnemonics() -> (
    None
):
    """PL/I DCL/PROC/%INCLUDE and HLASM CSECT/DSECT/DS/DC byte decoders, R0-R15 registers, and mnemonics."""
    pli_lines = [
        " %INCLUDE CUSTINC;",
        " ORDPLI: PROC(P_ACCT) OPTIONS(MAIN) RETURNS(FIXED BIN(31));",
        "   DCL INFILE FILE RECORD INPUT SEQUENTIAL;",
        "   DCL 1 CUST_REC,",
        "         2 CUST_ID   CHAR(10) INIT('VIP001'),",
        "         2 CUST_BAL  FIXED DEC(11,2) INIT(0);",
        "   CALL SUBCALC(CUST_ID);",
        " END ORDPLI;",
    ]
    hlasm_lines = [
        "ORDASM   CSECT",
        "R13      EQU   13",
        "R14      EQU   14",
        "         STM   R14,R12,12(R13)",
        "         BASR  R12,0",
        "         USING *,R12",
        "         MVC   CUSTKEY,INKEY",
        "         BCTR  R5,0",
        "         WTO   'DONE'",
        "         BR    R14",
        "SAVEAREA DS    18F                 OS 72-byte save area",
        "CUSTKEY  DS    CL8",
        "PACKAMT  DC    PL4'0'",
        "INDCB    DCB   DDNAME=INDD,DSORG=PS,MACRF=GM,RECFM=FB,LRECL=80",
        "CUSTDS   DSECT",
        "INKEY    DS    CL8",
        "         END",
    ]
    res = _run_intel_harness(
        r"""
        const SI = window.ZL_SOURCE_INTEL;

        // 1. PL/I symbols
        const pliOpts = { path: 'pli/ORDPLI.pli', language: 'PL/I', lines: PLI_LINES };
        const pliInc = SI._internal.resolveHoverForLine(PLI_LINES[0], 'CUSTINC', pliOpts);
        const pliProc = SI._internal.resolveHoverForLine(PLI_LINES[1], 'ORDPLI', pliOpts);
        const pliFile = SI._internal.resolveHoverForLine(PLI_LINES[2], 'INFILE', pliOpts);
        const pliStruct = SI._internal.resolveHoverForLine(PLI_LINES[3], 'CUST_REC', pliOpts);
        const pliField = SI._internal.resolveHoverForLine(PLI_LINES[4], 'CUST_ID', pliOpts);

        // 2. HLASM symbols, storage byte decoders, registers, and mnemonics
        const asmOpts = { path: 'asm/ORDASM.asm', language: 'HLASM', lines: HLASM_LINES };
        const csectSym = SI._internal.resolveHoverForLine(HLASM_LINES[0], 'ORDASM', asmOpts);
        const r13Sym = SI._internal.resolveHoverForLine(HLASM_LINES[3], 'R13', { ...asmOpts, line: 4 });
        const r15Sym = SI._internal.resolveHoverForLine('         LR    R15,R0', 'R15', { ...asmOpts, line: 9 });
        const stmSym = SI._internal.resolveHoverForLine(HLASM_LINES[3], 'STM', { ...asmOpts, line: 4 });
        const basrSym = SI._internal.resolveHoverForLine(HLASM_LINES[4], 'BASR', { ...asmOpts, line: 5 });
        const usingSym = SI._internal.resolveHoverForLine(HLASM_LINES[5], 'USING', { ...asmOpts, line: 6 });
        const mvcSym = SI._internal.resolveHoverForLine(HLASM_LINES[6], 'MVC', { ...asmOpts, line: 7 });
        const bctrSym = SI._internal.resolveHoverForLine(HLASM_LINES[7], 'BCTR', { ...asmOpts, line: 8 });
        const saveSym = SI._internal.resolveHoverForLine(HLASM_LINES[10], 'SAVEAREA', { ...asmOpts, line: 11 });
        const cl8Sym = SI._internal.resolveHoverForLine(HLASM_LINES[11], 'CUSTKEY', { ...asmOpts, line: 12 });
        const pl4Sym = SI._internal.resolveHoverForLine(HLASM_LINES[12], 'PACKAMT', { ...asmOpts, line: 13 });
        const dcbSym = SI._internal.resolveHoverForLine(HLASM_LINES[13], 'INDCB', { ...asmOpts, line: 14 });
        const dsectSym = SI._internal.resolveHoverForLine(HLASM_LINES[14], 'CUSTDS', { ...asmOpts, line: 15 });

        console.log(JSON.stringify({
          pliInc,
          pliProc,
          pliFile,
          pliStruct,
          pliField,
          csectSym,
          r13Sym,
          r15Sym,
          mnemonics: [stmSym?.kind, basrSym?.kind, usingSym?.kind, mvcSym?.kind, bctrSym?.kind],
          saveSym,
          cl8Sym,
          pl4Sym,
          dcbSym,
          dsectSym,
        }));
        """,
        graph={
            "files": [
                {
                    "p": "pli/CUSTINC.inc",
                    "name": "CUSTINC",
                    "l": "PL/I",
                    "kind": "copybook",
                    "loc": 12,
                }
            ]
        },
        mock_fetch_js=f"null; const PLI_LINES = {json.dumps(pli_lines)}; const HLASM_LINES = {json.dumps(hlasm_lines)}",
    )

    assert res["pliInc"]["path"] == "pli/CUSTINC.inc"
    assert res["pliProc"]["kind"] == "procedure"
    assert "MAIN" in json.dumps(res["pliProc"]["kvs"])
    assert "FIXED BIN(31)" in json.dumps(res["pliProc"]["kvs"])
    assert res["pliFile"]["kind"] == "file"
    assert res["pliStruct"]["kind"] == "structure"
    assert len(res["pliStruct"]["children"]) == 2
    assert res["pliField"]["sigBadge"] == "CHAR(10)"
    assert "'VIP001'" in json.dumps(res["pliField"]["kvs"])
    assert "1 CUST_REC" in json.dumps(res["pliField"]["kvs"])

    assert res["csectSym"]["kind"] == "csect"
    assert res["dsectSym"]["kind"] == "dsect"
    assert res["r13Sym"]["kind"] == "register"
    assert "Save Area" in res["r13Sym"]["summary"]
    assert res["r15Sym"]["kind"] == "register"
    assert "return code" in res["r15Sym"]["summary"].lower()
    assert res["mnemonics"] == [
        "mnemonic",
        "mnemonic",
        "mnemonic",
        "mnemonic",
        "mnemonic",
    ]
    assert res["saveSym"]["sigBadge"] == "18 Fullwords · 72 bytes"
    assert res["cl8Sym"]["sigBadge"] == "Character · 8 bytes"
    assert res["pl4Sym"]["sigBadge"] == "Packed Decimal · 4 bytes"
    assert res["dcbSym"]["kind"] == "dcb"
    assert "DDNAME=INDD" in res["dcbSym"]["sigBadge"]


def test_sql_bms_mfs_ims_dbd_psb_csd_and_rexx_hover_cards() -> None:
    """SQL DDL, BMS/MFS screens, IMS DBD/PSB, CICS CSD, and REXX hover extraction & decoding."""
    sql_lines = [
        "CREATE TABLE SHOP.ORDERS (",
        "  ORDER_ID   INTEGER NOT NULL PRIMARY KEY,",
        "  STATUS     CHAR(2) NOT NULL WITH DEFAULT 'NW',",
        "  TOTAL_AMT  DECIMAL(11,2)",
        ");",
        "CREATE UNIQUE INDEX IDX_ORD_ID ON SHOP.ORDERS (ORDER_ID);",
    ]
    bms_lines = [
        "ORDMAP   DFHMSD TYPE=&SYSPARM,MODE=INOUT,LANG=COBOL",
        "ORDMAP1  DFHMDI SIZE=(24,80),LINE=1,COLUMN=1",
        "CUSTFLD  DFHMDF POS=(4,12),LENGTH=10,ATTRB=(UNPROT,NUM,BRT,IC,FSET),INITIAL='0000000000'",
        "         DFHMSD TYPE=FINAL",
    ]
    mfs_lines = [
        "ORDFMT   FMT",
        "         DEV   TYPE=(3270,2)",
        "         DIV   TYPE=INOUT",
        "         DPAGE",
        "ORDDFLD  DFLD  POS=(3,15),LTH=12",
        "ORDMSG   MSG   TYPE=INPUT,SOR=ORDFMT",
        "         SEG",
        "         MFLD  ORDDFLD,LTH=12",
    ]
    dbd_lines = [
        "         DBD   NAME=CUSTDB,ACCESS=HDAM",
        "         SEGM  NAME=CUSTOMER,PARENT=0,BYTES=120",
        "         FIELD NAME=(CUSTNO,SEQ,U),BYTES=10,START=1,TYPE=C",
    ]
    psb_lines = [
        "         PCB   TYPE=DB,DBDNAME=CUSTDB,PROCOPT=GOT,KEYLEN=10",
        "         SENSEG NAME=CUSTOMER,PARENT=0,PROCOPT=GOT",
        "         PSBGEN LANG=COBOL,PSBNAME=ORDPSB",
    ]
    csd_lines = [
        "DEFINE TRANSACTION(ORD1) GROUP(SHOPGRP)",
        "       PROGRAM(ORDMAIN) TWASIZE(0)",
        "DEFINE FILE(CUSTFILE) GROUP(SHOPGRP) DSNAME(PROD.CUST.VSAM)",
    ]
    rexx_lines = [
        "/* Nightly automation exec */",
        "ADDRESS TSO",
        "PARSE UPPER ARG env_code run_date",
        "out_count = 0",
        "EXECIO '*' DISKR INDD (STEM rec. FINIS)",
        "CALL init_env",
        "EXIT 0",
        "init_env: PROCEDURE EXPOSE env_code rec.",
        "  PARSE VAR env_code prefix 3 suffix",
        "  RETURN",
    ]
    graph = {
        "files": [
            {
                "p": "cbl/ORDMAIN.cbl",
                "name": "ORDMAIN",
                "l": "COBOL",
                "kind": "program",
                "loc": 100,
            },
            {
                "p": "ims/CUSTDB.dbd",
                "name": "CUSTDB",
                "l": "DBD",
                "kind": "dbd",
                "loc": 25,
            },
        ],
        "routes": [
            {
                "f": "cbl/ORDMAIN.cbl",
                "l": 1,
                "m": "TRAN",
                "p": "ORD1",
                "name": "Order Entry",
            }
        ],
        "screens": [
            {
                "id": "screen:map:ORDMAP",
                "url": "MAPSET ORDMAP",
                "name": "Order Entry Screen",
                "file": "cbl/ORDMAIN.cbl",
            }
        ],
        "code": {
            "cbl/ORDMAIN.cbl": {
                "data": [["SHOP.ORDERS", "table", "write", [40]]],
            }
        },
    }
    extra_consts = (
        f"null; const SQL_L = {json.dumps(sql_lines)};"
        f"const BMS_L = {json.dumps(bms_lines)};"
        f"const MFS_L = {json.dumps(mfs_lines)};"
        f"const DBD_L = {json.dumps(dbd_lines)};"
        f"const PSB_L = {json.dumps(psb_lines)};"
        f"const CSD_L = {json.dumps(csd_lines)};"
        f"const REXX_L = {json.dumps(rexx_lines)};"
    )
    res = _run_intel_harness(
        r"""
        const SI = window.ZL_SOURCE_INTEL;

        // SQL
        const sqlOpts = { path: 'ddl/ORDERS.sql', language: 'SQL', lines: SQL_L };
        const tblSym = SI._internal.resolveHoverForLine(SQL_L[0], 'ORDERS', sqlOpts);
        const statusCol = SI._internal.resolveHoverForLine(SQL_L[2], 'STATUS', { ...sqlOpts, line: 3 });
        const idxSym = SI._internal.resolveHoverForLine(SQL_L[5], 'IDX_ORD_ID', { ...sqlOpts, line: 6 });

        // BMS & MFS
        const bmsOpts = { path: 'bms/ORDMAP.bms', language: 'BMS', lines: BMS_L };
        const mapsetSym = SI._internal.resolveHoverForLine(BMS_L[0], 'ORDMAP', bmsOpts);
        const bmsFld = SI._internal.resolveHoverForLine(BMS_L[2], 'CUSTFLD', { ...bmsOpts, line: 3 });
        const bmsAttrb = SI._internal.resolveHoverForLine(BMS_L[2], 'FSET', { ...bmsOpts, line: 3 });

        const mfsOpts = { path: 'mfs/ORDFMT.mfs', language: 'MFS', lines: MFS_L };
        const mfsDfl = SI._internal.resolveHoverForLine(MFS_L[4], 'ORDDFLD', { ...mfsOpts, line: 5 });
        const mfsMsg = SI._internal.resolveHoverForLine(MFS_L[5], 'ORDMSG', { ...mfsOpts, line: 6 });

        // IMS DBD / PSB & CICS CSD
        const dbdOpts = { path: 'ims/CUSTDB.dbd', language: 'DBD', lines: DBD_L };
        const dbdSeg = SI._internal.resolveHoverForLine(DBD_L[1], 'CUSTOMER', { ...dbdOpts, line: 2 });
        const dbdFld = SI._internal.resolveHoverForLine(DBD_L[2], 'CUSTNO', { ...dbdOpts, line: 3 });

        const psbOpts = { path: 'ims/ORDPSB.psb', language: 'PSB', lines: PSB_L };
        const pcbSym = SI._internal.resolveHoverForLine(PSB_L[0], 'PCB', { ...psbOpts, line: 1 });
        const procoptSym = SI._internal.resolveHoverForLine(PSB_L[0], 'GOT', { ...psbOpts, line: 1 });
        const sensegSym = SI._internal.resolveHoverForLine(PSB_L[1], 'CUSTOMER', { ...psbOpts, line: 2 });

        const csdOpts = { path: 'csd/SHOP.csd', language: 'CSD', lines: CSD_L };
        const csdTran = SI._internal.resolveHoverForLine(CSD_L[0], 'ORD1', { ...csdOpts, line: 1 });
        const csdFile = SI._internal.resolveHoverForLine(CSD_L[2], 'CUSTFILE', { ...csdOpts, line: 3 });

        // REXX
        const rxOpts = { path: 'rexx/NIGHTLY.rexx', language: 'REXX', lines: REXX_L };
        const rxAddr = SI._internal.resolveHoverForLine(REXX_L[1], 'TSO', { ...rxOpts, line: 2 });
        const rxParse = SI._internal.resolveHoverForLine(REXX_L[2], 'PARSE', { ...rxOpts, line: 3 });
        const rxVar = SI._internal.resolveHoverForLine(REXX_L[3], 'out_count', { ...rxOpts, line: 4 });
        const rxExecio = SI._internal.resolveHoverForLine(REXX_L[4], 'EXECIO', { ...rxOpts, line: 5 });
        const rxStem = SI._internal.resolveHoverForLine(REXX_L[7], 'rec.', { ...rxOpts, line: 8 });
        const rxProc = SI._internal.resolveHoverForLine(REXX_L[7], 'init_env', { ...rxOpts, line: 8 });

        console.log(JSON.stringify({
          tblSym,
          statusCol,
          idxSym,
          mapsetSym,
          bmsFld,
          bmsAttrb,
          mfsDfl,
          mfsMsg,
          dbdSeg,
          dbdFld,
          pcbSym,
          procoptSym,
          sensegSym,
          csdTran,
          csdFile,
          rxAddr,
          rxParse,
          rxVar,
          rxExecio,
          rxStem,
          rxProc,
        }));
        """,
        graph=graph,
        mock_fetch_js=extra_consts,
    )

    # SQL assertions (including STATUS column not blocked by COBOL_KEYWORDS!)
    assert res["tblSym"]["kind"] == "table"
    assert "ORDMAIN" in json.dumps(res["tblSym"]["kvs"])
    assert res["statusCol"]["kind"] == "column"
    assert "CHAR(2) NOT NULL" in res["statusCol"]["sigBadge"]
    assert "'NW'" in json.dumps(res["statusCol"]["kvs"])
    assert res["idxSym"]["kind"] == "index"

    # BMS & MFS assertions
    assert res["mapsetSym"]["kind"] == "mapset"
    assert "Order Entry Screen" in json.dumps(res["mapsetSym"]["kvs"])
    assert res["bmsFld"]["kind"] == "bms_field"
    assert "Row 4, Column 12" in json.dumps(res["bmsFld"]["kvs"])
    assert "MDT pre-set" in res["bmsAttrb"]["summary"]
    assert res["mfsDfl"]["kind"] == "mfs_dfld"
    assert res["mfsMsg"]["kind"] == "mfs_msg"

    # IMS DBD / PSB & CSD assertions
    assert res["dbdSeg"]["kind"] == "segment"
    assert "120 bytes" in res["dbdSeg"]["sigBadge"]
    assert res["dbdFld"]["kindBadge"] == "IMS KEY FIELD"
    assert "Character (C)" in json.dumps(res["dbdFld"]["kvs"])
    assert res["pcbSym"]["kind"] == "pcb"
    assert res["pcbSym"]["splitTargetPath"] == "ims/CUSTDB.dbd"
    assert "Without integrity lock" in res["procoptSym"]["summary"]
    assert "dirty read" in res["procoptSym"]["summary"]
    assert res["sensegSym"]["kind"] == "senseg"
    assert res["csdTran"]["kindBadge"] == "CSD TRANSACTION"
    assert res["csdTran"]["splitTargetPath"] == "cbl/ORDMAIN.cbl"
    assert res["csdFile"]["graphLink"]["store"] == "PROD.CUST.VSAM"

    # REXX assertions
    assert res["rxAddr"]["name"] == "ADDRESS TSO"
    assert res["rxParse"]["name"] == "PARSE"
    assert res["rxVar"]["kind"] == "variable"
    assert res["rxExecio"]["name"] == "EXECIO"
    assert "FINIS" in res["rxExecio"]["summary"]
    assert res["rxStem"]["kindBadge"] == "REXX STEM"
    assert res["rxProc"]["kind"] == "routine"
    assert "ENV_CODE" in json.dumps(res["rxProc"]["kvs"])


def test_universal_workspace_fallback_split_peek_server_merge_and_action_buttons() -> (
    None
):
    """Split pane, inline COPY/INCLUDE peek hover, live /api/source/symbols merge, workspace graph fallback, and all action buttons."""
    mock_fetch = r"""
    (url) => {
      if (url.includes('/api/source/symbols') && url.includes('ORDPLI')) {
        return Promise.resolve({
          ok: true,
          status: 200,
          json: async () => ({
            path: 'pli/ORDPLI.pli',
            language: 'PL/I',
            symbols: {
              'SERVER_ONLY_SYM': {
                name: 'SERVER_ONLY_SYM',
                kind: 'procedure',
                line: 25,
                endLine: 48,
                source: 'pli/ORDPLI.pli',
                signature: 'SERVER_ONLY_SYM: PROC(X) RETURNS(CHAR(8));',
                summary: 'Server-extracted PL/I helper procedure',
                attributes: { options: 'REENTRANT', returns: 'CHAR(8)' },
                children: ['LOCAL_BUF CHAR(8)'],
              },
            },
            count: 1,
          }),
        });
      }
      return Promise.resolve({ ok: false, status: 404, json: async () => ({}) });
    }
    """
    graph = {
        "files": [
            {
                "p": "cbl/ORDCALC.cbl",
                "name": "ORDCALC",
                "l": "COBOL",
                "kind": "program",
                "loc": 88,
                "d": "Order pricing engine",
                "runtime": {"tier": "hot", "executions": 15200},
            },
            {
                "p": "pli/ORDPLI.pli",
                "name": "ORDPLI",
                "l": "PL/I",
                "kind": "program",
                "loc": 60,
            },
        ],
        "routes": [
            {
                "f": "cbl/ORDCALC.cbl",
                "l": 12,
                "m": "TRAN",
                "p": "ORD1",
                "name": "Order Pricing",
            }
        ],
        "datasets": [
            {
                "name": "PROD.ORDERS",
                "readers": ["ORDPLI"],
                "writers": ["ORDCALC"],
                "layouts": [],
            }
        ],
    }
    res = _run_intel_harness(
        r"""
        const SI = window.ZL_SOURCE_INTEL;
        const searchCalls = [];
        const lineageCalls = [];
        const crudCalls = [];
        const impactCalls = [];
        const revealCalls = [];

        window.ZL_OPEN_CODE_SEARCH = (q) => searchCalls.push(q);
        window.ZL_OPEN_LINEAGE = (s, k) => lineageCalls.push({ s, k });
        window.ZL_OPEN_CRUD = (q) => crudCalls.push(q);
        window.ZL_OPEN_IMPACT = (t) => impactCalls.push(t);
        window.Floorplan.reveal = (id) => revealCalls.push(id);

        // 1. zl-code-loaded for non-COBOL PL/I file fetches /api/source/symbols AND merges with client symbols
        window.dispatchEvent(new CustomEvent('zl-code-loaded', {
          detail: { path: 'pli/ORDPLI.pli', language: 'PL/I' },
        }));
        await new Promise((r) => setTimeout(r, 25));
        const serverSym = SI.lookupSymbol('SERVER_ONLY_SYM', 'pli/ORDPLI.pli');
        const clientMergedSym = SI.lookupSymbol('CLIENT_VAR', 'pli/ORDPLI.pli');

        // 2. Hover inside non-COBOL Split Pane (.zl-cv-split-viewport)
        const splitRow = makeEl('div', { class: 'zl-cv-row', 'data-line': '2' });
        const splitCode = makeEl('span', { class: 'zl-cv-code' });
        const splitTok = makeEl('span', { class: 'zl-tok-label' });
        splitTok.textContent = 'SPLIT_STEP';
        splitCode.textContent = '//SPLIT_STEP EXEC PGM=ORDCALC';
        splitCode.appendChild(splitTok);
        splitRow.appendChild(splitCode);
        splitViewport.appendChild(splitRow);

        splitTok.dispatch('click', { altKey: true, clientX: 200, clientY: 180 });
        const splitTipSym = SI._internal.getState().tipSymbol;

        // 3. Hover inside inline COPY / %INCLUDE Peek Block (.zl-cv-peek)
        const peekCard = makeEl('div', {
          class: 'zl-cv-peek',
          'data-peek-for': '1',
          'data-peek-path': 'pli/PEEKINC.inc',
          'data-peek-lang': 'PL/I',
          'data-peek-start': '1',
        });
        const peekCode = makeEl('span', { class: 'zl-cv-code' });
        peekCode.textContent = 'DCL PEEK_RATE FIXED DEC(7,4) INIT(0.0525);';
        const peekTok = makeEl('span');
        peekTok.textContent = 'PEEK_RATE';
        peekCode.appendChild(peekTok);
        peekCard.appendChild(peekCode);
        mainViewport.appendChild(peekCard);

        peekTok.dispatch('click', { altKey: true, clientX: 210, clientY: 200 });
        const peekTipSym = SI._internal.getState().tipSymbol;
        const peekTipHtml = document.getElementById('zl-intel-tip').innerHTML;

        // 4. Universal Workspace Graph Fallback + Interactive Action Buttons
        const wsProg = SI._internal.resolveWorkspaceGraphEntity('ORDCALC', 'pli/ORDPLI.pli', 'PL/I');
        SI._internal.showTooltipForSymbol(wsProg, 'pli/ORDPLI.pli', { left: 20, top: 20, bottom: 40 });
        const tipEl = document.getElementById('zl-intel-tip');
        const wsProgHtml = tipEl.innerHTML;
        tipEl.querySelector('button[data-act="tip-split"]').click();

        SI._internal.showTooltipForSymbol(wsProg, 'pli/ORDPLI.pli', { left: 20, top: 20, bottom: 40 });
        tipEl.querySelector('button[data-act="tip-search"]').click();

        SI._internal.showTooltipForSymbol(wsProg, 'pli/ORDPLI.pli', { left: 20, top: 20, bottom: 40 });
        tipEl.querySelector('button[data-act="tip-graph-impact"]').click();

        SI._internal.showTooltipForSymbol(wsProg, 'pli/ORDPLI.pli', { left: 20, top: 20, bottom: 40 });
        tipEl.querySelector('button[data-act="tip-map"]').click();

        const wsDs = SI._internal.resolveWorkspaceGraphEntity('PROD.ORDERS', 'pli/ORDPLI.pli', 'PL/I');
        SI._internal.showTooltipForSymbol(wsDs, 'pli/ORDPLI.pli', { left: 20, top: 20, bottom: 40 });
        tipEl.querySelector('button[data-act="tip-lineage"]').click();

        SI._internal.showTooltipForSymbol(wsDs, 'pli/ORDPLI.pli', { left: 20, top: 20, bottom: 40 });
        tipEl.querySelector('button[data-act="tip-crud"]').click();

        const wsTran = SI._internal.resolveWorkspaceGraphEntity('ORD1', 'pli/ORDPLI.pli', 'PL/I');

        console.log(JSON.stringify({
          serverSym,
          clientMergedSym,
          splitTipSym,
          peekTipSym,
          peekTipHtml,
          wsProgHtml,
          wsTran,
          openSplitCalls,
          searchCalls,
          lineageCalls,
          crudCalls,
          impactCalls,
          revealCalls,
        }));
        """,
        viewer_state={
            "open": True,
            "path": "pli/ORDPLI.pli",
            "name": "ORDPLI.pli",
            "language": "PL/I",
            "lines": [" DCL CLIENT_VAR CHAR(16) INIT('LOCAL');"],
            "startLine": 1,
            "splitOpen": True,
            "splitPath": "jcl/SPLIT.jcl",
            "splitLanguage": "JCL",
            "splitLines": ["//SPLIT_STEP EXEC PGM=ORDCALC"],
            "splitStartLine": 1,
        },
        server_cfg={
            "token": "tok-uni",
            "sourceSymbols": True,
            "graphSha": "sha-uni",
        },
        graph=graph,
        mock_fetch_js=mock_fetch,
    )

    assert res["serverSym"]["summary"] == "Server-extracted PL/I helper procedure"
    assert res["clientMergedSym"]["sigBadge"] == "CHAR(16)"
    assert res["splitTipSym"] == "SPLIT_STEP"
    assert res["peekTipSym"] == "PEEK_RATE"
    assert "FIXED DEC(7,4)" in str(res["peekTipHtml"])
    assert "HOT · 15,200 runs" in str(res["wsProgHtml"])
    assert "Order pricing engine" in str(res["wsProgHtml"])
    assert res["wsTran"]["kind"] == "transaction"
    assert res["openSplitCalls"] == [{"path": "cbl/ORDCALC.cbl", "opts": {"line": 1}}]
    assert res["searchCalls"] == ["ORDCALC"]
    assert res["impactCalls"] == ["f:cbl/ORDCALC.cbl"]
    assert res["revealCalls"] == ["f:cbl/ORDCALC.cbl"]
    assert res["lineageCalls"] == [{"s": "PROD.ORDERS", "k": "dataset"}]
    assert res["crudCalls"] == ["PROD.ORDERS"]
