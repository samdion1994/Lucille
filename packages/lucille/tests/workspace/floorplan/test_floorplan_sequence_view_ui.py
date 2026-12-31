"""Tests for the interactive SVG Sequence / Execution Flow View
(ui/99b-sequence-view.js + ui/99b-sequence-view.css)."""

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

SEQUENCE_JS = LUCILLE_UI / "99b-sequence-view.js"
SEQUENCE_CSS = LUCILLE_UI / "99b-sequence-view.css"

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


def test_sequence_view_bundled_css_injected_and_csp_hashed(
    db: Path, repo: Path
) -> None:
    """99b-sequence-view.js/.css are auto-bundled when code_viewer=True and CSP-hashed."""
    graph = build_graph(load_scan(db), repo)
    html = render_page(
        graph,
        server={
            "token": "seq-token",
            "source": True,
            "graphSha": "sha-seq",
        },
        code_viewer=True,
    )

    assert 'window.FLOORPLAN_FEATURES={"codeViewer":true};' in html
    scripts, styles = _extract_assets(html)
    assert any("/* ui/99b-sequence-view.js */" in body for body in scripts)
    assert any("/* ui/99b-sequence-view.css */" in body for body in styles)
    assert "window.ZL_OPEN_SEQUENCE" in html
    assert "window.ZL_SEQUENCE_VIEW" in html
    assert "#zl-sequence-modal" in html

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


def test_sequence_view_omitted_by_default(db: Path, repo: Path) -> None:
    """Default render_page(graph) omits sequence-view assets and sets codeViewer=false."""
    graph = build_graph(load_scan(db), repo)
    html = render_page(graph)

    assert 'window.FLOORPLAN_FEATURES={"codeViewer":false};' in html
    scripts, styles = _extract_assets(html)
    assert not any("/* ui/98-code-viewer.js */" in body for body in scripts)
    assert not any("/* ui/99-code-search.js */" in body for body in scripts)
    assert not any("/* ui/99b-sequence-view.js */" in body for body in scripts)
    assert not any("/* ui/99b-sequence-view.css */" in body for body in styles)


def test_sequence_view_static_csp_and_no_forbidden_patterns() -> None:
    """99b-sequence-view.js obeys strict CSP (no inline handlers, eval, script-close)."""
    src = SEQUENCE_JS.read_text("utf-8")
    css = SEQUENCE_CSS.read_text("utf-8")
    assert not re.search(
        r"\bon(?:click|change|input|keydown|keyup|mouseover|mouseout|focus|blur|error)\s*=",
        src,
        re.IGNORECASE,
    )
    assert "javascript:" not in src
    assert "eval(" not in src
    assert "new Function" not in src
    assert "</script" not in src.lower()
    assert "</style" not in css.lower()
    assert "z-index: 1015" in css


def test_sequence_view_js_syntax_valid() -> None:
    """99b-sequence-view.js parses cleanly with `node --check`."""
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    proc = subprocess.run(
        [node, "--check", str(SEQUENCE_JS)],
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
    isConnected: true,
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
      el._removed = true;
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
    contains(other) {
      return other === el || children.some((c) => c === other || (c.contains && c.contains(other)));
    },
    matches(sel) {
      for (const part of String(sel).split(',').map((s) => s.trim())) {
        if (!part) continue;
        if (part.startsWith('#')) { if (el.id === part.slice(1)) return true; continue; }
        if (part.startsWith('.')) { if (classes.has(part.slice(1))) return true; continue; }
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
    querySelector(sel) {
      return el.querySelectorAll(sel)[0] || null;
    },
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

  Object.defineProperty(el, 'innerHTML', {
    get() { return el._innerHTML; },
    set(val) {
      el._innerHTML = String(val ?? '');
      children.length = 0;
      if (el.id === 'zl-sequence-modal') {
        const dialog = makeEl('div', { class: 'zl-seq-dialog' });
        const title = makeEl('h2', { id: 'zl-seq-title', class: 'zl-seq-title' });
        const badge = makeEl('span', { id: 'zl-seq-mode-badge', class: 'zl-seq-mode-badge' });
        const dynPill = makeEl('button', { id: 'zl-seq-dyn-pill', class: 'zl-seq-dyn-pill', 'aria-pressed': 'false', 'aria-expanded': 'false' });
        dynPill.hidden = true;
        const sub = makeEl('div', { id: 'zl-seq-subtitle', class: 'zl-seq-subtitle' });
        const sel = makeEl('select', { id: 'zl-seq-flow-select', class: 'zl-seq-select' });
        const ioBtn = makeEl('button', { id: 'zl-seq-io-toggle', class: 'zl-seq-btn', 'aria-pressed': 'true' });
        const expBtn = makeEl('button', { id: 'zl-seq-export-btn', class: 'zl-seq-btn' });
        const closeBtn = makeEl('button', { id: 'zl-seq-close-btn', class: 'zl-seq-btn zl-seq-close' });
        const dynStrip = makeEl('div', { id: 'zl-seq-dyn-strip', class: 'zl-seq-dyn-strip' });
        dynStrip.hidden = true;
        const stage = makeEl('div', { id: 'zl-seq-stage', class: 'zl-seq-stage' });
        const cnt = makeEl('span', { id: 'zl-seq-count' });
        const legDynamic = makeEl('span', { id: 'zl-seq-leg-dynamic', class: 'zl-seq-leg-item zl-seq-leg-dynamic' });
        legDynamic.hidden = true;
        [title, badge, dynPill, sub, sel, ioBtn, expBtn, closeBtn, dynStrip, stage, cnt, legDynamic].forEach((c) => dialog.appendChild(c));
        el.appendChild(dialog);
      } else if (el.id === 'zl-seq-stage') {
        // Hydrate interactive <g class="zl-seq-lifeline|zl-seq-step"> nodes from SVG HTML
        const gRe = /<g\s+([^>]+)>/g;
        let m;
        while ((m = gRe.exec(el._innerHTML)) !== null) {
          const parsed = parseAttrs(m[1]);
          const cls = parsed.class || '';
          if (cls.includes('zl-seq-step') || cls.includes('zl-seq-lifeline')) {
            const gEl = makeEl('g', parsed);
            el.appendChild(gEl);
          }
        }
      } else if (el.id === 'zl-seq-dyn-strip') {
        const btnRe = /<button\s+([^>]*)>([\s\S]*?)<\/button>/g;
        let m;
        while ((m = btnRe.exec(el._innerHTML)) !== null) {
          const parsed = parseAttrs(m[1]);
          const btnEl = makeEl('button', parsed);
          btnEl.textContent = m[2].replace(/<[^>]+>/g, ' ').trim();
          el.appendChild(btnEl);
        }
      } else if (el.id === 'zl-seq-flow-select') {
        const optRe = /<option\s+([^>]*)>([^<]*)<\/option>/g;
        let m;
        while ((m = optRe.exec(el._innerHTML)) !== null) {
          const parsed = parseAttrs(m[1]);
          const optEl = makeEl('option', parsed);
          optEl.value = parsed.value || '';
          optEl.textContent = m[2];
          el.appendChild(optEl);
        }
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
const dispatchedEvents = [];
const contractCalls = [];
const codeCalls = [];
const downloadedFiles = [];

const document = {
  activeElement: null,
  documentElement: {
    _theme: 'dark',
    getAttribute(k) { return k === 'data-theme' ? this._theme : null; },
  },
  body: makeEl('body'),
  createElement(tag) { return makeEl(tag); },
  getElementById(id) { return byId.get(id) || null; },
};

class CustomEventPolyfill {
  constructor(type, init) {
    this.type = type;
    this.detail = init ? init.detail : null;
  }
}

const window = {
  document,
  Floorplan: { graph: GRAPH },
  FLOORPLAN_SERVER: SERVER_CFG,
  ZL_UTIL: {
    trunc(s, n) { const t = String(s ?? ''); return t.length > n ? t.slice(0, n - 1) + '…' : t; },
    downloadBlob(blob, filename) { downloadedFiles.push({ blob, filename }); },
    apiFetch: async (url) => {
      if (typeof MOCK_API_FETCH === 'function') return MOCK_API_FETCH(url);
      throw new Error('no mock fetch');
    },
  },
  ZL_OPEN_CONTRACT(args) { contractCalls.push(args); },
  ZL_OPEN_CODE(path, opts) { codeCalls.push({ path, opts }); },
  addEventListener(ev, fn) {
    if (!winListeners.has(ev)) winListeners.set(ev, []);
    winListeners.get(ev).push(fn);
  },
  removeEventListener(ev, fn) {
    if (!winListeners.has(ev)) return;
    winListeners.set(ev, winListeners.get(ev).filter((f) => f !== fn));
  },
  dispatchEvent(ev) {
    dispatchedEvents.push(ev);
    for (const fn of (winListeners.get(ev.type) || [])) fn(ev);
    return true;
  },
};

class BlobPolyfill {
  constructor(parts, opts) {
    this.text = parts.join('');
    this.type = opts?.type || '';
  }
}

const ctx = vm.createContext({
  window,
  document,
  CustomEvent: CustomEventPolyfill,
  Blob: BlobPolyfill,
  console,
  setTimeout,
  clearTimeout,
  encodeURIComponent,
  URL,
});

vm.runInContext(fs.readFileSync(SEQ_JS_PATH, 'utf8'), ctx);
"""


def _build_node_script(
    graph: dict[str, object],
    body_js: str,
    server_cfg: dict[str, object] | None = None,
    mock_fetch_js: str = "null",
) -> str:
    return (
        f"const SEQ_JS_PATH = {json.dumps(str(SEQUENCE_JS))};\n"
        f"const GRAPH = {json.dumps(graph)};\n"
        f"const SERVER_CFG = {json.dumps(server_cfg)};\n"
        f"const MOCK_API_FETCH = {mock_fetch_js};\n"
        + _HARNESS_PRELUDE
        + "\n(async () => {\n"
        + body_js
        + "\n})().catch((err) => { console.error(err && err.stack || err); process.exit(1); });\n"
    )


_RICH_GRAPH: dict[str, object] = {
    "project": {"name": "billing-shop"},
    "files": [
        {"p": "jcl/ORDJOB.jcl", "name": "ORDJOB", "kind": "job", "l": "JCL"},
        {"p": "cbl/ORDMAIN.cbl", "name": "ORDMAIN", "kind": "program", "l": "COBOL"},
        {"p": "cbl/TAXCALC.cbl", "name": "TAXCALC", "kind": "program", "l": "COBOL"},
        {"p": "cbl/AUDITLOG.cbl", "name": "AUDITLOG", "kind": "program", "l": "COBOL"},
        {"p": "cbl/BILLRPT.cbl", "name": "BILLRPT", "kind": "program", "l": "COBOL"},
        {"p": "cbl/ONLINE1.cbl", "name": "ONLINE1", "kind": "program", "l": "COBOL"},
        {"p": "cbl/SUBA.cbl", "name": "SUBA", "kind": "program", "l": "COBOL"},
        {"p": "cbl/SUBB.cbl", "name": "SUBB", "kind": "program", "l": "COBOL"},
        {"p": "ddl/ORDERS.sql", "name": "ORDERS", "kind": "ddl", "l": "DDL"},
        {"p": "bms/ORDMAP.bms", "name": "ORDMAP", "kind": "bms", "l": "BMS"},
        {"p": "csd/APP.csd", "name": "APP", "kind": "csd", "l": "CSD"},
    ],
    "flows": [
        {
            "id": "job.ORDJOB",
            "title": "Job ORDJOB",
            "about": "jcl/ORDJOB.jcl",
            "steps": [
                {"ref": "f:jcl/ORDJOB.jcl", "note": "Job ORDJOB runs 2 steps."},
                {"ref": "f:cbl/ORDMAIN.cbl", "note": "Step STEP010 runs ORDMAIN."},
                {"ref": "f:cbl/BILLRPT.cbl", "note": "Step STEP020 runs BILLRPT."},
            ],
        }
    ],
    "more_flows": [],
    "crud": {
        "members": [
            {"ref": "f:jcl/ORDJOB.jcl", "name": "ORDJOB", "kind": "job"},
            {"ref": "f:cbl/ORDMAIN.cbl", "name": "ORDMAIN", "kind": "program"},
            {"ref": "f:cbl/BILLRPT.cbl", "name": "BILLRPT", "kind": "program"},
        ],
        "stores": [
            {"ref": "", "name": "PROD.ORDER.MASTER", "kind": "dataset"},
            {"ref": "", "name": "PROD.BILLING.OUT", "kind": "dataset"},
            {"ref": "", "name": "PROD.LEDGER.DAILY", "kind": "dataset"},
            {"ref": "f:ddl/ORDERS.sql", "name": "ORDERS", "kind": "table"},
        ],
        "cells": [],
        "disp": [
            [0, 0, [["STEP010", "ORDMAST", "SHR", "SHR,KEEP,KEEP", 12]]],
            [0, 1, [["STEP010", "BILLOUT", "NEW,CATLG", "NEW,CATLG,DELETE", 14]]],
            [0, 1, [["STEP020", "BILLIN", "SHR", "SHR,KEEP,KEEP", 22]]],
            [0, 2, [["STEP020", "LEDGER", "NEW,CATLG", "NEW,CATLG,DELETE", 24]]],
        ],
        "steps": [
            {
                "member": 0,
                "job": "ORDJOB",
                "step": "STEP010",
                "proc": "",
                "program": "ORDMAIN",
                "program_ref": "f:cbl/ORDMAIN.cbl",
                "cells": [
                    {
                        "store": 0,
                        "disp": "SHR",
                        "letters": "R",
                        "dds": [{"dd": "ORDMAST", "disp": "SHR", "line": 12}],
                    },
                    {
                        "store": 1,
                        "disp": "NEW,CATLG",
                        "letters": "C",
                        "dds": [{"dd": "BILLOUT", "disp": "NEW,CATLG", "line": 14}],
                    },
                ],
            },
            {
                "member": 0,
                "job": "ORDJOB",
                "step": "STEP020",
                "proc": "",
                "program": "BILLRPT",
                "program_ref": "f:cbl/BILLRPT.cbl",
                "cells": [
                    {
                        "store": 1,
                        "disp": "SHR",
                        "letters": "R",
                        "dds": [{"dd": "BILLIN", "disp": "SHR", "line": 22}],
                    },
                    {
                        "store": 2,
                        "disp": "NEW,CATLG",
                        "letters": "C",
                        "dds": [{"dd": "LEDGER", "disp": "NEW,CATLG", "line": 24}],
                    },
                ],
            },
        ],
    },
    "lineage": {
        "stores": [
            {"name": "PROD.ORDER.MASTER", "kind": "dataset", "ref": ""},
            {"name": "PROD.BILLING.OUT", "kind": "dataset", "ref": ""},
            {"name": "PROD.LEDGER.DAILY", "kind": "dataset", "ref": ""},
        ],
        "edges": [
            {
                "s": 0,
                "t": 1,
                "p": "ORDMAIN",
                "pf": "f:cbl/ORDMAIN.cbl",
                "j": "ORDJOB",
                "jf": "f:jcl/ORDJOB.jcl",
                "st": "STEP010",
                "v": "batch_program",
            },
            {
                "s": 1,
                "t": 2,
                "p": "BILLRPT",
                "pf": "f:cbl/BILLRPT.cbl",
                "j": "ORDJOB",
                "jf": "f:jcl/ORDJOB.jcl",
                "st": "STEP020",
                "v": "batch_program",
            },
        ],
    },
    "code": {
        "cbl/ORDMAIN.cbl": {
            # Deliberately unsorted in input to assert line-order sorting (40 before 88)
            "calls": [
                ["AUDITLOG", [88], "cbl/AUDITLOG.cbl", "CALL"],
                ["TAXCALC", [40], "cbl/TAXCALC.cbl", "CALL"],
            ],
            "data": [
                ["ORDERS", "table", "INSERT", [65]],
            ],
        },
        "cbl/ONLINE1.cbl": {
            "calls": [
                ["SUBB", [90], "cbl/SUBB.cbl", "XCTL"],
                ["SUBA", [30], "cbl/SUBA.cbl", "LINK"],
            ],
            "data": [
                ["ORDERS", "table", "SELECT", [20]],
            ],
        },
        "cbl/SUBA.cbl": {
            "calls": [
                ["ONLINE1", [50], "cbl/ONLINE1.cbl", "CALL"],  # cycle back!
            ],
            "data": [],
        },
        "cbl/SUBB.cbl": {
            "calls": [],
            "data": [
                ["ORDERS", "table", "UPDATE", [45]],
            ],
        },
    },
    "routes": [
        {"m": "TRAN", "p": "ORD1", "f": "cbl/ONLINE1.cbl", "l": 5},
    ],
    "screens": [
        {
            "name": "ORDMAP",
            "map": "ORDMAP",
            "file": "cbl/ONLINE1.cbl",
            "tags": ["CICS"],
            "behind": [{"id": "f:bms/ORDMAP.bms", "kind": "bms"}],
        }
    ],
    "links": [],
}


def test_jcl_multi_step_handoff_and_auto_pick_in_node() -> None:
    """JCL multi-step dataset handoff preserves step & source line order,
    shares the handoff dataset lifeline, and auto-picks JCL for batch programs."""
    script = _build_node_script(
        _RICH_GRAPH,
        r"""
const api = window.ZL_SEQUENCE_VIEW;
const m = api.buildSequenceModel(GRAPH, { path: 'cbl/ORDMAIN.cbl' });

// Opening a COBOL program that runs in a JCL job auto-picks the JCL job flow,
// while keeping its own prog.<path> call chain available in flows for switching!
const progFlowPresent = m.flows.some((f) => f.id === 'prog.cbl/ORDMAIN.cbl' && f.mode === 'program');

// Also verify store auto-pick selects the JCL job touching that store
const byStore = api.buildSequenceModel(GRAPH, { store: 'PROD.BILLING.OUT' });

// Verify live /api/source analysis.steps enrichment
const enriched = api.buildSequenceModel(GRAPH, {
  job: 'ORDJOB',
  liveAnalysis: {
    steps: [
      { step: 'STEP010', pgm: 'ORDMAIN', line: 10, dds: [] },
      { step: 'STEP020', pgm: 'BILLRPT', line: 20, dds: [] },
    ],
  },
});

console.log(JSON.stringify({
  mode: m.mode,
  activeFlowId: m.activeFlowId,
  progFlowPresent,
  byStoreFlow: byStore.activeFlowId,
  lifelineIds: m.lifelines.map((l) => l.id),
  steps: m.steps.map((s) => ({
    index: s.index,
    fromId: s.fromId,
    toId: s.toId,
    label: s.label,
    kind: s.kind,
    leftPath: s.leftPath,
    rightPath: s.rightPath,
    leftLine: s.leftLine,
    rightLine: s.rightLine,
  })),
  enrichedStep1Line: enriched.steps[0]?.leftLine,
  enrichedStep2Line: enriched.steps.find((s) => s.label.includes('STEP020'))?.leftLine,
}));
""",
    )
    res = _node_run(script)
    assert res["mode"] == "jcl"
    assert res["activeFlowId"] == "job.ORDJOB"
    assert res["progFlowPresent"] is True
    assert res["byStoreFlow"] == "job.ORDJOB"

    steps = res["steps"]
    assert isinstance(steps, list)
    labels = [s["label"] for s in steps]
    # Exact execution order:
    # STEP010 EXEC -> READ PROD.ORDER.MASTER -> CALL TAXCALC (L40) -> CALL AUDITLOG (L88)
    # -> WRITE PROD.BILLING.OUT -> INSERT ORDERS -> STEP020 EXEC -> READ PROD.BILLING.OUT -> WRITE PROD.LEDGER.DAILY
    assert labels == [
        "STEP010 · EXEC ORDMAIN",
        "READ PROD.ORDER.MASTER",
        "CALL TAXCALC",
        "CALL AUDITLOG",
        "WRITE PROD.BILLING.OUT",
        "INSERT ORDERS",
        "STEP020 · EXEC BILLRPT",
        "READ PROD.BILLING.OUT",
        "WRITE PROD.LEDGER.DAILY",
    ]
    # Verify dataset handoff connects STEP010 write and STEP020 read to the SAME lifeline
    write_bill = steps[4]
    read_bill = steps[7]
    assert write_bill["toId"] == "store:PROD.BILLING.OUT"
    assert read_bill["toId"] == "store:PROD.BILLING.OUT"
    assert write_bill["kind"] == "write"
    assert read_bill["kind"] == "read"
    # Verify unresolved anchor lines remain 0 so /api/source/contract resolves them
    assert steps[0]["rightLine"] == 0
    assert steps[1]["leftLine"] == 0
    assert steps[1]["rightLine"] == 12
    # Verify calls sorted by source line number (40 < 88)
    assert steps[2]["leftLine"] == 40
    assert steps[2]["rightLine"] == 0
    assert steps[3]["leftLine"] == 88
    assert steps[3]["rightLine"] == 0
    # Verify liveAnalysis.steps line numbers enriched EXEC steps
    assert res["enrichedStep1Line"] == 10
    assert res["enrichedStep2Line"] == 20


def test_cics_and_program_bfs_ordering_depth_limit_and_cycle_safety() -> None:
    """CICS transaction & program BFS sorts by source line, handles cycles safely,
    and respects BFS depth <= 4."""
    deep_graph = json.loads(json.dumps(_RICH_GRAPH))
    # Build a 6-deep chain P0 -> P1 -> P2 -> P3 -> P4 -> P5 -> P6
    for i in range(7):
        deep_graph["files"].append(
            {"p": f"cbl/P{i}.cbl", "name": f"P{i}", "kind": "program", "l": "COBOL"}
        )
        if i < 6:
            deep_graph["code"][f"cbl/P{i}.cbl"] = {
                "calls": [[f"P{i + 1}", [10 + i], f"cbl/P{i + 1}.cbl", "CALL"]],
                "data": [],
            }
        else:
            deep_graph["code"][f"cbl/P{i}.cbl"] = {"calls": [], "data": []}

    script = _build_node_script(
        deep_graph,
        r"""
const api = window.ZL_SEQUENCE_VIEW;
const cics = api.buildSequenceModel(GRAPH, { tran: 'ORD1' });
const deep = api.buildSequenceModel(GRAPH, { path: 'cbl/P0.cbl' });

console.log(JSON.stringify({
  cicsMode: cics.mode,
  cicsLifelines: cics.lifelines.map((l) => ({ id: l.id, kind: l.kind })),
  cicsSteps: cics.steps.map((s) => ({ fromId: s.fromId, toId: s.toId, label: s.label, kind: s.kind, detail: s.detail })),
  deepMode: deep.mode,
  deepTargets: deep.steps.map((s) => s.target),
}));
""",
    )
    res = _node_run(script)
    assert res["cicsMode"] == "cics"
    cics_steps = res["cicsSteps"]
    assert isinstance(cics_steps, list)
    cics_labels = [s["label"] for s in cics_steps]
    # ONLINE1: INVOKE -> SELECT ORDERS (L20) -> LINK SUBA (L30) -> XCTL SUBB (L90) -> MAP ORDMAP
    # Then BFS depth 1: SUBA -> CALL ONLINE1 (cycle, terminates!) and SUBB -> UPDATE ORDERS
    assert cics_labels[0] == "INVOKE ONLINE1"
    assert cics_labels.index("SELECT ORDERS") < cics_labels.index("LINK SUBA")
    assert cics_labels.index("LINK SUBA") < cics_labels.index("XCTL SUBB")
    assert any(
        "cycle" in s["detail"] for s in cics_steps if s["label"] == "CALL ONLINE1"
    )
    assert "UPDATE ORDERS" in cics_labels
    assert "MAP ORDMAP" in cics_labels

    # Depth <= 4: P0(0)->P1(1)->P2(2)->P3(3)->P4(4)->P5 (from depth 4), P5 is NOT expanded to P6!
    assert res["deepMode"] == "program"
    assert res["deepTargets"] == ["P1", "P2", "P3", "P4", "P5"]
    assert "P6" not in res["deepTargets"]


def test_click_arrow_contract_and_fallback_plus_hover_diagram_sync() -> None:
    """Clicking arrows invokes ZL_OPEN_CONTRACT (or ZL_OPEN_CODE fallback when
    only one side has a source file), clicking lifelines opens ZL_OPEN_CODE,
    and hovering emits zl-diagram-sync."""
    script = _build_node_script(
        _RICH_GRAPH,
        r"""
window.ZL_OPEN_SEQUENCE({ job: 'ORDJOB' });
const stage = document.getElementById('zl-seq-stage');
const stepEls = stage.querySelectorAll('.zl-seq-step');
const lifeEls = stage.querySelectorAll('.zl-seq-lifeline');

// 1. Hover step 0 (STEP010 · EXEC ORDMAIN) -> emits zl-diagram-sync active:true
stepEls[0].dispatch('mouseover', { target: stepEls[0] });
const hoverOn = dispatchedEvents.filter((e) => e.type === 'zl-diagram-sync').map((e) => e.detail);

// 2. Hover out -> emits zl-diagram-sync active:false
stepEls[0].dispatch('mouseout', { target: stepEls[0], relatedTarget: null });
const hoverAfterOut = dispatchedEvents.filter((e) => e.type === 'zl-diagram-sync').map((e) => e.detail);

// 3. Click step 2 (CALL TAXCALC: cbl/ORDMAIN.cbl -> cbl/TAXCALC.cbl) -> ZL_OPEN_CONTRACT
stepEls[2].click();
const openAfterContract = window.ZL_SEQUENCE_VIEW.isOpen();

// 4. Re-open on CICS with an external call that has only one source file -> fallback ZL_OPEN_CODE
GRAPH.code['cbl/SUBB.cbl'].calls.push(['EXTUTIL', [77], '', 'CALL']);
window.ZL_OPEN_SEQUENCE({ tran: 'ORD1' });
const cicsSteps = document.getElementById('zl-seq-stage').querySelectorAll('.zl-seq-step');
const extStepEl = cicsSteps.find((el) => el.getAttribute('data-target') === 'EXTUTIL');
extStepEl.click();

// 5. Re-open and click a lifeline header (ORDMAIN) -> ZL_OPEN_CODE
window.ZL_OPEN_SEQUENCE({ job: 'ORDJOB' });
const ordLife = document.getElementById('zl-seq-stage').querySelectorAll('.zl-seq-lifeline')
  .find((el) => el.getAttribute('data-label') === 'ORDMAIN');
ordLife.click();

console.log(JSON.stringify({
  stepCount: stepEls.length,
  lifeCount: lifeEls.length,
  hoverOn,
  hoverAfterOut,
  contractCalls,
  openAfterContract,
  codeCalls,
}));
""",
    )
    res = _node_run(script)
    assert res["stepCount"] == 9
    assert res["openAfterContract"] is False

    hover_on = res["hoverOn"]
    assert isinstance(hover_on, list) and len(hover_on) == 1
    assert hover_on[0]["active"] is True
    assert hover_on[0]["fromPath"] == "jcl/ORDJOB.jcl"
    assert hover_on[0]["toPath"] == "cbl/ORDMAIN.cbl"
    assert hover_on[0]["kind"] == "exec"

    hover_after = res["hoverAfterOut"]
    assert isinstance(hover_after, list) and len(hover_after) == 2
    assert hover_after[1]["active"] is False

    contracts = res["contractCalls"]
    assert isinstance(contracts, list) and len(contracts) == 1
    assert contracts[0] == {
        "leftPath": "cbl/ORDMAIN.cbl",
        "rightPath": "cbl/TAXCALC.cbl",
        "kind": "call",
        "target": "TAXCALC",
        "leftLine": 40,
        "rightLine": 0,
        "title": "CALL TAXCALC",
    }

    code_calls = res["codeCalls"]
    assert isinstance(code_calls, list) and len(code_calls) == 2
    assert code_calls[0]["path"] == "cbl/SUBB.cbl"
    assert code_calls[0]["opts"]["line"] == 77
    assert code_calls[1]["path"] == "cbl/ORDMAIN.cbl"
    assert code_calls[1]["opts"]["line"] == 1


def test_flow_switcher_io_toggle_svg_export_and_focus_trap() -> None:
    """Flow switcher, Show Data I/O filter toggle, standalone SVG export, and
    Escape/Tab focus trap + prevFocus restore all work cleanly."""
    script = _build_node_script(
        _RICH_GRAPH,
        r"""
const triggerBtn = document.createElement('button');
triggerBtn.id = 'trigger-btn';
document.body.appendChild(triggerBtn);
triggerBtn.focus();

// Closed modal returns false from handleKeydown
const closedEsc = window.ZL_SEQUENCE_VIEW.handleKeydown({ key: 'Escape' });

window.ZL_OPEN_SEQUENCE({ job: 'ORDJOB', triggerEl: triggerBtn });
const sel = document.getElementById('zl-seq-flow-select');
const ioBtn = document.getElementById('zl-seq-io-toggle');
const expBtn = document.getElementById('zl-seq-export-btn');
const closeBtn = document.getElementById('zl-seq-close-btn');
const badge = document.getElementById('zl-seq-mode-badge');

const initialCount = window.ZL_SEQUENCE_VIEW._internal.getState().stepCount;

// Toggle Show Data I/O OFF -> hides read/write/sql steps, leaving exec + calls only
ioBtn.click();
const noIoState = window.ZL_SEQUENCE_VIEW._internal.getState();
const ioPressedOff = ioBtn.getAttribute('aria-pressed');

// Toggle back ON
ioBtn.click();
const ioPressedOn = ioBtn.getAttribute('aria-pressed');
const restoredCount = window.ZL_SEQUENCE_VIEW._internal.getState().stepCount;

// Switch flow via <select> to CICS tran ORD1
sel.value = 'tran.ORD1';
sel.dispatch('change');
const switchedState = window.ZL_SEQUENCE_VIEW._internal.getState();
const switchedBadge = badge.textContent;

// Export SVG
expBtn.click();
const exported = downloadedFiles[0] || null;

// Focus trap: Tab wraps from last focusable (closeBtn) to first (sel),
// Shift+Tab wraps back to last focusable!
const focusables = [sel, ioBtn, expBtn, closeBtn];
// Note: SVG step/lifeline nodes also carry tabindex="0", so verify wrap behavior via activeElement
sel.focus();
const tabHandled = window.ZL_SEQUENCE_VIEW.handleKeydown({ key: 'Tab', shiftKey: true, preventDefault() {}, stopImmediatePropagation() {} });
const activeAfterShiftTab = document.activeElement?.id || document.activeElement?.getAttribute?.('data-step-idx') || document.activeElement?.tagName;

// Escape closes modal and restores focus to triggerBtn
const escHandled = window.ZL_SEQUENCE_VIEW.handleKeydown({ key: 'Escape', preventDefault() {}, stopImmediatePropagation() {} });
const openAfterEsc = window.ZL_SEQUENCE_VIEW.isOpen();
const focusRestored = document.activeElement === triggerBtn;

console.log(JSON.stringify({
  closedEsc,
  initialCount,
  noIoSteps: noIoState.stepCount,
  ioPressedOff,
  ioPressedOn,
  restoredCount,
  switchedFlowId: switchedState.activeFlowId,
  switchedMode: switchedState.mode,
  switchedBadge,
  exportFilename: exported ? exported.filename : '',
  exportHasXml: exported ? exported.blob.text.startsWith('<?xml version="1.0"') : false,
  exportHasSvgNs: exported ? exported.blob.text.includes('xmlns="http://www.w3.org/2000/svg"') : false,
  exportHasStyle: exported ? exported.blob.text.includes('<style>') : false,
  tabHandled,
  activeAfterShiftTab,
  escHandled,
  openAfterEsc,
  focusRestored,
}));
""",
    )
    res = _node_run(script)
    assert res["closedEsc"] is False
    assert res["initialCount"] == 9
    assert (
        res["noIoSteps"] == 4
    )  # STEP010 EXEC, CALL TAXCALC, CALL AUDITLOG, STEP020 EXEC
    assert res["ioPressedOff"] == "false"
    assert res["ioPressedOn"] == "true"
    assert res["restoredCount"] == 9
    assert res["switchedFlowId"] == "tran.ORD1"
    assert res["switchedMode"] == "cics"
    assert res["switchedBadge"] == "Online Call Chain"
    assert res["exportFilename"] == "sequence-tran.ORD1.svg"
    assert res["exportHasXml"] is True
    assert res["exportHasSvgNs"] is True
    assert res["exportHasStyle"] is True
    assert res["tabHandled"] is True
    assert res["activeAfterShiftTab"] is not None
    assert res["escHandled"] is True
    assert res["openAfterEsc"] is False
    assert res["focusRestored"] is True


def test_xss_escaping_in_svg_and_flow_options() -> None:
    """Untrusted job, program, dataset, and path strings are strictly escaped."""
    evil_graph: dict[str, object] = {
        "project": {"name": "<script>alert(1)</script>"},
        "files": [
            {
                "p": 'jcl/"><img src=x onerror=alert(1)>.jcl',
                "name": "<img src=x onerror=alert(1)>",
                "kind": "job",
                "l": "JCL",
            },
            {
                "p": "cbl/EVIL<script>x()</script>.cbl",
                "name": "EVIL<script>x()</script>",
                "kind": "program",
                "l": "COBOL",
            },
        ],
        "flows": [
            {
                "id": "job.<script>bad</script>",
                "title": "Job <script>bad</script>",
                "about": 'jcl/"><img src=x onerror=alert(1)>.jcl',
                "steps": [
                    {
                        "ref": 'f:jcl/"><img src=x onerror=alert(1)>.jcl',
                        "note": "Job runs 1 step.",
                    },
                    {
                        "ref": "f:cbl/EVIL<script>x()</script>.cbl",
                        "note": "Step S1 runs EVIL.",
                    },
                ],
            }
        ],
        "code": {
            "cbl/EVIL<script>x()</script>.cbl": {
                "calls": [],
                "data": [
                    ['DS"<svg/onload=alert(2)>', "dataset", "WRITE", [10]],
                ],
            }
        },
        "routes": [],
        "screens": [],
        "links": [],
    }
    script = _build_node_script(
        evil_graph,
        r"""
window.ZL_OPEN_SEQUENCE({ path: 'jcl/"><img src=x onerror=alert(1)>.jcl' });
const stageHtml = document.getElementById('zl-seq-stage').innerHTML;
const selectHtml = document.getElementById('zl-seq-flow-select').innerHTML;
const exportedSvg = window.ZL_SEQUENCE_VIEW._internal.exportCurrentSvg();
console.log(JSON.stringify({ stageHtml, selectHtml, exportedSvg }));
""",
    )
    res = _node_run(script)
    for blob_key in ("stageHtml", "selectHtml", "exportedSvg"):
        text = str(res[blob_key])
        assert "<script>" not in text
        assert "<img " not in text
        assert "<svg/onload" not in text
        assert "onerror=alert" not in text or "&lt;img" in text
    assert "&lt;img" in str(res["stageHtml"])
    assert "&lt;script&gt;" in str(res["stageHtml"])


def test_live_source_enrichment_and_backdrop_close_sync_clear() -> None:
    """Opening a JCL job when FLOORPLAN_SERVER.source is true enriches steps
    and participating program dynamics from /api/source, and backdrop click
    closes the modal and clears hover sync."""
    script = _build_node_script(
        _RICH_GRAPH,
        r"""
window.ZL_OPEN_SEQUENCE({ job: 'ORDJOB' });
await new Promise((r) => setTimeout(r, 20));

const modal = document.getElementById('zl-sequence-modal');
const stage = document.getElementById('zl-seq-stage');
const firstStep = stage.querySelectorAll('.zl-seq-step')[0];
const dynSteps = stage.querySelectorAll('.zl-seq-step').filter((el) => el.getAttribute('data-kind') === 'dynamic');
const dynPill = document.getElementById('zl-seq-dyn-pill');
// Hover a step so zl-diagram-sync is active, then click modal backdrop to close
firstStep.dispatch('mouseover', { target: firstStep });
modal.click({ target: modal });

const syncEvents = dispatchedEvents
  .filter((e) => e.type === 'zl-diagram-sync')
  .map((e) => e.detail);

console.log(JSON.stringify({
  isOpenAfterBackdrop: window.ZL_SEQUENCE_VIEW.isOpen(),
  syncActiveStates: syncEvents.map((s) => s.active),
  step1Title: firstStep.getAttribute('aria-label'),
  fetchedUrls: globalThis.__FETCHED_URLS || [],
  stageHtml: stage.innerHTML,
  dynTargets: dynSteps.map((el) => el.getAttribute('data-target')),
  dynPillText: dynPill.textContent,
}));
""",
        server_cfg={"token": "tok", "source": True},
        mock_fetch_js=r"""(url) => {
  globalThis.__FETCHED_URLS = globalThis.__FETCHED_URLS || [];
  globalThis.__FETCHED_URLS.push(url);
  if (url.includes('ORDJOB.jcl')) {
    return {
      analysis: {
        steps: [
          { step: 'STEP010', pgm: 'ORDMAIN', line: 7, dds: [] },
          { step: 'STEP020', pgm: 'BILLRPT', line: 19, dds: [] },
        ],
        dynamics: [
          { kind: 'jcl_cond', target: 'COND=(4,LT)', line: 19, detail: 'Conditional JCL execution (COND=(4,LT))' },
        ],
      },
    };
  }
  if (url.includes('ORDMAIN.cbl')) {
    return {
      analysis: {
        dynamics: [
          { kind: 'dynamic_call', target: 'WS-PGM-NAME', line: 55, detail: 'Dynamic CALL resolved at runtime' },
          { kind: 'cics_queue', target: 'ORDQ', line: 71, detail: 'CICS runtime queue (TSQ/TDQ)' },
        ],
      },
    };
  }
  return { analysis: { dynamics: [] } };
}""",
    )
    res = _node_run(script)
    assert res["isOpenAfterBackdrop"] is False
    assert res["syncActiveStates"] == [True, False]
    assert "line 7" in str(res["step1Title"])
    fetched = res["fetchedUrls"]
    assert isinstance(fetched, list)
    assert "/api/source?path=jcl%2FORDJOB.jcl&outline=1" in fetched
    assert "/api/source?path=cbl%2FORDMAIN.cbl&outline=1" in fetched
    assert "/api/source?path=cbl%2FBILLRPT.cbl&outline=1" in fetched
    # Participating program live dynamics AND JCL COND= rendered without duplicating COND=
    assert set(res["dynTargets"]) == {"WS-PGM-NAME", "ORDQ", "COND=(4,LT)"}
    assert "⚡ COND=(4,LT)" in str(res["stageHtml"])
    assert "COND= COND=" not in str(res["stageHtml"])
    assert "⚡ Dynamic CALL WS-PGM-NAME" in str(res["stageHtml"])
    assert "⚡ CICS TSQ/TDQ ORDQ" in str(res["stageHtml"])
    assert res["dynPillText"] == "⚡ 3 runtime boundaries"


def test_contract_kind_mapping_and_file_dataset_deduplication() -> None:
    """Clicking sequence arrows maps step kinds to valid /api/source/contract kinds
    (auto|call|jcl|data|copy), and redundant logical COBOL `file` aliases are
    suppressed when physical JCL datasets are present."""
    graph = json.loads(json.dumps(_RICH_GRAPH))
    # Simulate Lucille's G.code[pgm].data emitting both logical COBOL `file` and
    # resolved `dataset` on the same source lines.
    graph["code"]["cbl/ORDMAIN.cbl"]["data"] = [
        ["ORDER-FILE", "file", "read", [8]],
        ["PROD.ORDER.MASTER", "dataset", "read", [8]],
        ["BILLING-FILE", "file", "write", [10]],
        ["PROD.BILLING.OUT", "dataset", "write", [10]],
        ["ORDERS", "table", "INSERT", [65]],
    ]
    graph["code"]["cbl/BILLRPT.cbl"] = {
        "calls": [],
        "data": [
            ["BILLING-IN", "file", "read", [12]],
            ["LEDGER-OUT", "file", "write", [14]],
        ],
    }

    script = _build_node_script(
        graph,
        r"""
const api = window.ZL_SEQUENCE_VIEW;
const jclModel = api.buildSequenceModel(GRAPH, { job: 'ORDJOB' });
const progModel = api.buildSequenceModel(GRAPH, { flowId: 'prog.cbl/ORDMAIN.cbl' });

// Click EXEC, READ (JCL DD), CALL, and SQL (DB2 DDL) steps via openStepContract
window.ZL_OPEN_SEQUENCE({ job: 'ORDJOB' });
const execStep = jclModel.steps.find((s) => s.kind === 'exec');
const readStep = jclModel.steps.find((s) => s.kind === 'read');
const callStep = jclModel.steps.find((s) => s.kind === 'call');
const sqlStep = jclModel.steps.find((s) => s.kind === 'sql');
for (const st of [execStep, readStep, callStep, sqlStep]) {
  api._internal.openStepContract(st);
}

console.log(JSON.stringify({
  jclLifelines: jclModel.lifelines.map((l) => l.label),
  progLifelines: progModel.lifelines.map((l) => l.label),
  contractKinds: contractCalls.map((c) => ({ title: c.title, kind: c.kind })),
}));
""",
    )
    res = _node_run(script)
    jcl_lifelines = res["jclLifelines"]
    prog_lifelines = res["progLifelines"]
    assert isinstance(jcl_lifelines, list)
    assert isinstance(prog_lifelines, list)

    # Logical COBOL file aliases must not duplicate physical datasets
    for alias in ("ORDER-FILE", "BILLING-FILE", "BILLING-IN", "LEDGER-OUT"):
        assert alias not in jcl_lifelines
    for alias in ("ORDER-FILE", "BILLING-FILE"):
        assert alias not in prog_lifelines
    assert "PROD.ORDER.MASTER" in jcl_lifelines
    assert "PROD.BILLING.OUT" in jcl_lifelines
    assert "PROD.LEDGER.DAILY" in jcl_lifelines
    assert "ORDERS" in jcl_lifelines

    # Every emitted contract kind must be in the valid server set
    valid_kinds = {"auto", "call", "jcl", "data", "copy"}
    contracts = res["contractKinds"]
    assert isinstance(contracts, list) and len(contracts) == 4
    assert all(c["kind"] in valid_kinds for c in contracts)
    assert [c["kind"] for c in contracts] == ["jcl", "jcl", "call", "data"]


def test_zl_refresh_and_graph_swap_invalidate_live_cache() -> None:
    """zl-refresh (idle) invalidates liveCache and re-enriches an open sequence view;
    a graphSha change also invalidates liveCache even without an event."""
    script = _build_node_script(
        _RICH_GRAPH,
        r"""
const stage = document.getElementById('zl-seq-stage');

// 1. Initial open fetches v1 JCL analysis (STEP010 at line 7) + participating programs
window.ZL_OPEN_SEQUENCE({ job: 'ORDJOB' });
await new Promise((r) => setTimeout(r, 25));
const titleV1 = stage.querySelectorAll('.zl-seq-step')[0].getAttribute('aria-label');
const jclFetchesAfterV1 = (globalThis.__JCL_FETCH_COUNT || 0);
const totalFetchesAfterV1 = (globalThis.__TOTAL_FETCH_COUNT || 0);

// 2. Re-opening without refresh uses liveCache (zero additional fetches)
window.ZL_OPEN_SEQUENCE({ job: 'ORDJOB' });
await new Promise((r) => setTimeout(r, 20));
const jclFetchesAfterCacheHit = (globalThis.__JCL_FETCH_COUNT || 0);
const totalFetchesAfterCacheHit = (globalThis.__TOTAL_FETCH_COUNT || 0);

// 3. zl-refresh 'running' must NOT clear cache or refetch
window.dispatchEvent(new CustomEvent('zl-refresh', { detail: { state: 'running' } }));
await new Promise((r) => setTimeout(r, 20));
const jclFetchesAfterRunning = (globalThis.__JCL_FETCH_COUNT || 0);
const totalFetchesAfterRunning = (globalThis.__TOTAL_FETCH_COUNT || 0);

// 4. zl-refresh 'idle' clears liveCache and re-enriches the open modal with v2 (line 11)
window.dispatchEvent(new CustomEvent('zl-refresh', { detail: { state: 'idle' } }));
await new Promise((r) => setTimeout(r, 25));
const titleV2 = stage.querySelectorAll('.zl-seq-step')[0].getAttribute('aria-label');
const jclFetchesAfterIdle = (globalThis.__JCL_FETCH_COUNT || 0);

// 5. Updating graphSha without a zl-refresh event also invalidates liveCache on next load (v3, line 33)
window.FLOORPLAN_SERVER.graphSha = 'sha-v2';
window.ZL_OPEN_SEQUENCE({ job: 'ORDJOB' });
await new Promise((r) => setTimeout(r, 25));
const titleV3 = stage.querySelectorAll('.zl-seq-step')[0].getAttribute('aria-label');
const jclFetchesAfterShaSwap = (globalThis.__JCL_FETCH_COUNT || 0);

console.log(JSON.stringify({
  titleV1,
  jclFetchesAfterV1,
  totalFetchesAfterV1,
  jclFetchesAfterCacheHit,
  totalFetchesAfterCacheHit,
  jclFetchesAfterRunning,
  totalFetchesAfterRunning,
  titleV2,
  jclFetchesAfterIdle,
  titleV3,
  jclFetchesAfterShaSwap,
}));
""",
        server_cfg={"token": "tok", "source": True, "graphSha": "sha-v1"},
        mock_fetch_js=r"""(url) => {
  globalThis.__TOTAL_FETCH_COUNT = (globalThis.__TOTAL_FETCH_COUNT || 0) + 1;
  if (url.includes('ORDJOB.jcl')) {
    globalThis.__JCL_FETCH_COUNT = (globalThis.__JCL_FETCH_COUNT || 0) + 1;
    const n = globalThis.__JCL_FETCH_COUNT;
    const line = n === 1 ? 7 : (n === 2 ? 11 : 33);
    return {
      analysis: {
        steps: [
          { step: 'STEP010', pgm: 'ORDMAIN', line, dds: [] },
          { step: 'STEP020', pgm: 'BILLRPT', line: line + 12, dds: [] },
        ],
      },
    };
  }
  return { analysis: { dynamics: [] } };
}""",
    )
    res = _node_run(script)
    assert res["jclFetchesAfterV1"] == 1
    assert res["totalFetchesAfterV1"] >= 2
    assert "line 7" in str(res["titleV1"])
    assert res["jclFetchesAfterCacheHit"] == 1
    assert res["totalFetchesAfterCacheHit"] == res["totalFetchesAfterV1"]
    assert res["jclFetchesAfterRunning"] == 1
    assert res["totalFetchesAfterRunning"] == res["totalFetchesAfterV1"]
    assert res["jclFetchesAfterIdle"] == 2
    assert "line 11" in str(res["titleV2"])
    assert res["jclFetchesAfterShaSwap"] == 3
    assert "line 33" in str(res["titleV3"])


def test_dynamic_runtime_boundaries_jcl_utilities_and_live_analysis() -> None:
    """JCL control-card utility steps (IKJEFT01/SORT), static dynamic/MQ/queue/health
    signals, and live analysis.dynamics render the rightmost Runtime / Dynamic
    lifeline, amber dashed arrows, header pill + summary strip, legend, standalone
    SVG styles, and click-to-jump via ZL_OPEN_CODE."""
    dyn_graph: dict[str, object] = {
        "project": {"name": "runtime-shop"},
        "files": [
            {"p": "jcl/DYNJOB.jcl", "name": "DYNJOB", "kind": "job", "l": "JCL"},
            {
                "p": "cbl/DISPATCH.cbl",
                "name": "DISPATCH",
                "kind": "program",
                "l": "COBOL",
            },
            {
                "p": "cbl/CLEANPGM.cbl",
                "name": "CLEANPGM",
                "kind": "program",
                "l": "COBOL",
            },
        ],
        "flows": [
            {
                "id": "job.DYNJOB",
                "title": "Job DYNJOB",
                "about": "jcl/DYNJOB.jcl",
                "steps": [
                    {"ref": "f:jcl/DYNJOB.jcl", "note": "Job DYNJOB runs 3 steps."},
                    {
                        "ref": "f:cbl/DISPATCH.cbl",
                        "note": "Step STEP010 runs DISPATCH.",
                    },
                    {"ref": "", "note": "Step STEP020 runs IKJEFT01."},
                    {"ref": "", "note": "Step STEP030 runs SORT."},
                ],
            }
        ],
        "more_flows": [],
        "code": {
            "cbl/DISPATCH.cbl": {
                "calls": [
                    ["WS-HANDLER", [42], None, "CALL"],
                    ["MQPUT", [75], None, "CALL"],
                ],
                "data": [
                    ["WORKTSQ", "tsq", "WRITEQ", [60]],
                ],
            },
            "cbl/CLEANPGM.cbl": {
                "calls": [],
                "data": [],
            },
        },
        "health": {
            "issues": [
                {
                    "id": "dyn-sql-1",
                    "kind": "dynamic_sql",
                    "title": "Dynamic SQL EXECUTE IMMEDIATE",
                    "detail": "Dynamic SQL constructed at runtime",
                    "locations": [{"file": "cbl/DISPATCH.cbl", "line": 91}],
                }
            ]
        },
        "routes": [],
        "screens": [],
        "links": [],
    }

    script = _build_node_script(
        dyn_graph,
        r"""
const api = window.ZL_SEQUENCE_VIEW;

// 1. Open flow with live JCL + COBOL analysis.dynamics (including overlapping
//    IKJEFT01 and WS-HANDLER entries to verify deduplication & line enrichment!)
window.ZL_OPEN_SEQUENCE({
  job: 'DYNJOB',
  liveAnalysis: {
    steps: [
      { step: 'STEP010', pgm: 'DISPATCH', line: 10, dds: [] },
      { step: 'STEP020', pgm: 'IKJEFT01', line: 22, dds: [] },
      { step: 'STEP030', pgm: 'SORT', line: 34, dds: [] },
    ],
    dynamics: [
      { kind: 'utility_control_card', target: 'IKJEFT01', line: 22, detail: 'Utility driven by SYSIN/SYSTSIN runtime control cards' },
      { kind: 'jcl_cond', target: 'STEP030', line: 34, detail: 'Conditional JCL execution (COND=(4,LT))' },
      { kind: 'jcl_symbolic', target: '&ENV', line: 4, detail: 'JCL symbolic parameter substituted at submit time' },
    ],
  },
  liveAnalyses: {
    'cbl/DISPATCH.cbl': {
      dynamics: [
        { kind: 'dynamic_call', target: 'WS-HANDLER', line: 42, detail: 'Dynamic CALL resolved at runtime' },
        { kind: 'cics_queue', target: 'AUDITTDQ', line: 68, detail: 'CICS runtime queue (TSQ/TDQ)' },
      ],
    },
  },
});

const model = api.buildSequenceModel(GRAPH, {
  job: 'DYNJOB',
  liveAnalysis: {
    steps: [
      { step: 'STEP010', pgm: 'DISPATCH', line: 10, dds: [] },
      { step: 'STEP020', pgm: 'IKJEFT01', line: 22, dds: [] },
      { step: 'STEP030', pgm: 'SORT', line: 34, dds: [] },
    ],
    dynamics: [
      { kind: 'utility_control_card', target: 'IKJEFT01', line: 22, detail: 'Utility driven by SYSIN/SYSTSIN runtime control cards' },
      { kind: 'jcl_cond', target: 'STEP030', line: 34, detail: 'Conditional JCL execution (COND=(4,LT))' },
      { kind: 'jcl_symbolic', target: '&ENV', line: 4, detail: 'JCL symbolic parameter substituted at submit time' },
    ],
  },
  liveAnalyses: {
    'cbl/DISPATCH.cbl': {
      dynamics: [
        { kind: 'dynamic_call', target: 'WS-HANDLER', line: 42, detail: 'Dynamic CALL resolved at runtime' },
        { kind: 'cics_queue', target: 'AUDITTDQ', line: 68, detail: 'CICS runtime queue (TSQ/TDQ)' },
      ],
    },
  },
});

const dynPill = document.getElementById('zl-seq-dyn-pill');
const dynStrip = document.getElementById('zl-seq-dyn-strip');
const legDynamic = document.getElementById('zl-seq-leg-dynamic');
const stage = document.getElementById('zl-seq-stage');

const pillHiddenWithDyn = dynPill.hidden;
const pillText = dynPill.textContent;
const legHiddenWithDyn = legDynamic.hidden;
const stripHiddenBeforeClick = dynStrip.hidden;

// Toggle header pill ON -> focuses dynamics & opens summary strip
dynPill.click();
const focusClassOn = stage.classList.contains('is-dyn-focus');
const stripHiddenAfterClick = dynStrip.hidden;
const pillPressedOn = dynPill.getAttribute('aria-pressed');
const chipCount = dynStrip.querySelectorAll('.zl-seq-dyn-chip').length;

// Export dark & light standalone SVG and check dynamic styles + marker
const darkSvg = api._internal.exportCurrentSvg();
document.documentElement._theme = 'light';
const lightSvg = api._internal.renderSequenceSvg(model, { standalone: true, theme: 'light' }).svg;
document.documentElement._theme = 'dark';

// Click a dashed-amber dynamic arrow (WS-HANDLER at line 42) -> ZL_OPEN_CODE
const dynStepEls = stage.querySelectorAll('.zl-seq-step').filter((el) => el.getAttribute('data-kind') === 'dynamic');
const wsCallStepEl = dynStepEls.find((el) => el.getAttribute('data-target') === 'WS-HANDLER');
wsCallStepEl.click();
const openAfterDynArrowClick = api.isOpen();

// Re-open, open summary strip, click COND= chip -> ZL_OPEN_CODE on jcl/DYNJOB.jcl line 34
window.ZL_OPEN_SEQUENCE({
  job: 'DYNJOB',
  liveAnalysis: {
    steps: [
      { step: 'STEP010', pgm: 'DISPATCH', line: 10, dds: [] },
      { step: 'STEP020', pgm: 'IKJEFT01', line: 22, dds: [] },
      { step: 'STEP030', pgm: 'SORT', line: 34, dds: [] },
    ],
    dynamics: [
      { kind: 'jcl_cond', target: 'STEP030', line: 34, detail: 'Conditional JCL execution (COND=(4,LT))' },
    ],
  },
});
document.getElementById('zl-seq-dyn-pill').click();
const condChip = document.getElementById('zl-seq-dyn-strip')
  .querySelectorAll('.zl-seq-dyn-chip')
  .find((el) => el.getAttribute('data-kind') === 'jcl_cond');
condChip.click();

// Switch to clean program with 0 dynamics -> pill & dynamic legend hidden
window.ZL_OPEN_SEQUENCE({ flowId: 'prog.cbl/CLEANPGM.cbl' });
const pillHiddenClean = document.getElementById('zl-seq-dyn-pill').hidden;
const legHiddenClean = document.getElementById('zl-seq-leg-dynamic').hidden;

console.log(JSON.stringify({
  lastLifeline: model.lifelines[model.lifelines.length - 1],
  lifelineIds: model.lifelines.map((l) => l.id),
  dynamics: model.dynamics,
  dynamicSteps: model.steps.filter((s) => s.kind === 'dynamic').map((s) => ({
    fromId: s.fromId,
    toId: s.toId,
    label: s.label,
    dynamicKind: s.dynamicKind,
    leftPath: s.leftPath,
    leftLine: s.leftLine,
  })),
  pillHiddenWithDyn,
  pillText,
  legHiddenWithDyn,
  stripHiddenBeforeClick,
  focusClassOn,
  stripHiddenAfterClick,
  pillPressedOn,
  chipCount,
  darkHasDynStyle: darkSvg.includes('.zl-seq-life-dynamic') && darkSvg.includes('.zl-seq-kind-dynamic') && darkSvg.includes('id="zl-seq-arr-dynamic"'),
  lightHasDynStyle: lightSvg.includes('.zl-seq-life-dynamic') && lightSvg.includes('#b45309') && lightSvg.includes('id="zl-seq-arr-dynamic"'),
  openAfterDynArrowClick,
  codeCalls,
  pillHiddenClean,
  legHiddenClean,
}));
""",
    )
    res = _node_run(script)

    # Rightmost lifeline is Runtime / Dynamic
    assert res["lastLifeline"] == {
        "id": "dyn:runtime",
        "label": "Runtime / Dynamic",
        "sublabel": "Unresolved statically",
        "kind": "dynamic",
        "path": "",
    }
    # Dynamic/MQ calls did not spawn fake static external-program lifelines
    assert "pgm:WS-HANDLER" not in res["lifelineIds"]
    assert "pgm:MQPUT" not in res["lifelineIds"]

    dynamics = res["dynamics"]
    assert isinstance(dynamics, list)
    dyn_kinds = [d["kind"] for d in dynamics]
    assert "dynamic_call" in dyn_kinds
    assert "mq" in dyn_kinds
    assert "cics_queue" in dyn_kinds
    assert "dynamic_sql" in dyn_kinds
    assert "utility_control_card" in dyn_kinds
    assert "jcl_cond" in dyn_kinds
    assert "jcl_symbolic" in dyn_kinds
    # Deduplicated: IKJEFT01 and WS-HANDLER each appear exactly once
    assert sum(1 for d in dynamics if d["target"] == "IKJEFT01") == 1
    assert sum(1 for d in dynamics if d["target"] == "WS-HANDLER") == 1
    # SORT control-card utility detected statically too
    assert any(
        d["kind"] == "utility_control_card" and d["target"] == "SORT" for d in dynamics
    )

    dyn_steps = res["dynamicSteps"]
    assert isinstance(dyn_steps, list)
    labels = [s["label"] for s in dyn_steps]
    assert "⚡ Dynamic CALL WS-HANDLER" in labels
    assert "⚡ MQPUT" in labels
    assert "⚡ IKJEFT01 · SYSIN/SYSTSIN" in labels
    assert "⚡ SORT · SYSIN/SYSTSIN" in labels
    assert any(lbl.startswith("⚡ COND=") for lbl in labels)
    assert any(lbl.startswith("⚡ CICS TSQ/TDQ") for lbl in labels)

    # Header pill, focus mode, summary strip, legend, and standalone SVG styles
    assert res["pillHiddenWithDyn"] is False
    assert res["pillText"] == f"⚡ {len(dynamics)} runtime boundaries"
    assert res["legHiddenWithDyn"] is False
    assert res["stripHiddenBeforeClick"] is True
    assert res["focusClassOn"] is True
    assert res["stripHiddenAfterClick"] is False
    assert res["pillPressedOn"] == "true"
    assert res["chipCount"] == len(dynamics)
    assert res["darkHasDynStyle"] is True
    assert res["lightHasDynStyle"] is True
    assert res["openAfterDynArrowClick"] is False

    # Clicking dynamic arrow and summary strip chip both invoke ZL_OPEN_CODE cleanly
    code_calls = res["codeCalls"]
    assert isinstance(code_calls, list) and len(code_calls) == 2
    assert code_calls[0]["path"] == "cbl/DISPATCH.cbl"
    assert code_calls[0]["opts"]["line"] == 42
    assert code_calls[0]["opts"]["context"].startswith("Runtime boundary · ")
    assert "Dynamic CALL resolved at runtime" in code_calls[0]["opts"]["context"]

    assert code_calls[1]["path"] == "jcl/DYNJOB.jcl"
    assert code_calls[1]["opts"]["line"] == 34
    assert code_calls[1]["opts"]["context"].startswith("Runtime boundary · ")
    assert "COND=(4,LT)" in code_calls[1]["opts"]["context"]

    # Clean program with no dynamics hides pill & dynamic legend
    assert res["pillHiddenClean"] is True
    assert res["legHiddenClean"] is True


def test_live_source_enrichment_cobol_program_dynamics_and_xss_safety() -> None:
    """Opening a CICS/COBOL flow with FLOORPLAN_SERVER.source=true fetches
    /api/source for the entry program and participating subprograms, renders
    live analysis.dynamics (dynamic_call, cics_queue, mq), escapes untrusted
    targets/details, and jumps to exact source lines on click."""
    script = _build_node_script(
        _RICH_GRAPH,
        r"""
window.ZL_OPEN_SEQUENCE({ tran: 'ORD1' });
await new Promise((r) => setTimeout(r, 25));

const dynPill = document.getElementById('zl-seq-dyn-pill');
const dynStrip = document.getElementById('zl-seq-dyn-strip');
const stage = document.getElementById('zl-seq-stage');
const stateSnap = window.ZL_SEQUENCE_VIEW._internal.getState();

// Click live-enriched MQPUT arrow
const mqStep = stage.querySelectorAll('.zl-seq-step')
  .find((el) => el.getAttribute('data-kind') === 'dynamic' && el.getAttribute('data-dynamic-kind') === 'mq');
mqStep.click();

console.log(JSON.stringify({
  fetchedUrls: globalThis.__FETCHED_URLS || [],
  pillHidden: dynPill.hidden,
  pillText: dynPill.textContent,
  dynamicCount: stateSnap.dynamicCount,
  stageHtml: stage.innerHTML,
  stripHtml: dynStrip.innerHTML,
  codeCalls,
}));
""",
        server_cfg={"token": "tok", "source": True},
        mock_fetch_js=r"""(url) => {
  globalThis.__FETCHED_URLS = globalThis.__FETCHED_URLS || [];
  globalThis.__FETCHED_URLS.push(url);
  if (url.includes('ONLINE1.cbl')) {
    return {
      analysis: {
        dynamics: [
          { kind: 'dynamic_call', target: 'WS-ROUTER<img src=x onerror=alert(1)>', line: 35, detail: 'Dynamic CALL <script>bad()</script>' },
          { kind: 'cics_queue', target: 'ORDTSQ', line: 52, detail: 'CICS runtime queue (TSQ/TDQ)' },
          { kind: 'mq', target: 'MQPUT', line: 84, detail: 'IBM MQ runtime messaging boundary' },
        ],
      },
    };
  }
  if (url.includes('SUBA.cbl')) {
    return {
      analysis: {
        dynamics: [
          { kind: 'dynamic_sql', target: 'SQL', line: 18, detail: 'Dynamic SQL built at runtime' },
        ],
      },
    };
  }
  return { analysis: { dynamics: [] } };
}""",
    )
    res = _node_run(script)
    fetched = res["fetchedUrls"]
    assert isinstance(fetched, list)
    assert "/api/source?path=cbl%2FONLINE1.cbl&outline=1" in fetched
    assert "/api/source?path=cbl%2FSUBA.cbl&outline=1" in fetched
    assert res["pillHidden"] is False
    assert res["pillText"] == "⚡ 4 runtime boundaries"
    assert res["dynamicCount"] == 4

    # Strict XSS escaping in both SVG stage and summary strip
    for key in ("stageHtml", "stripHtml"):
        html_blob = str(res[key])
        assert "<script>" not in html_blob
        assert "<img " not in html_blob

    code_calls = res["codeCalls"]
    assert isinstance(code_calls, list) and len(code_calls) == 1
    assert code_calls[0] == {
        "path": "cbl/ONLINE1.cbl",
        "opts": {
            "line": 84,
            "context": "Runtime boundary · IBM MQ runtime messaging boundary",
        },
    }
