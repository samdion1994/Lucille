"""Tests for the Floorplan Relationship Engine, Connections & Path Finder view,
1-2 hop Neighborhood Explorer SVG, sidebar/router wiring, and @container topbar CSS."""

from __future__ import annotations

import base64
import hashlib
import json
import re
import subprocess
from html.parser import HTMLParser
from typing import Any

import pytest

from lucille.workspace.floorplan import page
from tests.workspace.floorplan._ui_helpers import (
    load_ui_files,
    load_ui_text,
    require_node,
    run_node_json,
)

_OWNED_JS_PATHS: tuple[str, ...] = (
    "95-shell/05-relationships.js",
    "95-shell/20-chrome.js",
    "95-shell/39-view-connections.js",
    "95-shell/90-router.js",
)

_OWNED_CSS_PATHS: tuple[str, ...] = (
    "95-shell/styles/20-shell-chrome.css",
    "95-shell/styles/40-views-specific.css",
)

_INLINE_HANDLER_RE = re.compile(
    r"\bon(?:click|change|input|submit|keydown|keyup|keypress|mouseover|mouseout|focus|blur|load|error)\s*=",
    re.IGNORECASE,
)
_CSP_RE = re.compile(
    r'<meta\s+http-equiv="Content-Security-Policy"[^>]+content="([^"]+)"'
)


class _ScriptCollector(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self._in_script = False
        self._buf: list[str] = []
        self.scripts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() == "script":
            self._in_script = True
            self._buf = []

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() == "script" and self._in_script:
            self.scripts.append("".join(self._buf))
            self._buf = []
            self._in_script = False

    def handle_data(self, data: str) -> None:
        if self._in_script:
            self._buf.append(data)


_RICH_GRAPH: dict[str, Any] = {
    "project": {"name": "CardDemo"},
    "meta": {},
    "nodes": [
        {
            "id": "area.billing",
            "label": "Billing",
            "summary": "Online & batch account billing",
        },
        {
            "id": "area.billing.online",
            "label": "Billing Online",
            "parent": "area.billing",
        },
        {
            "id": "area.reporting",
            "label": "Reporting",
            "summary": "Nightly statements & extracts",
        },
        {
            "id": "ext.datasets.ACCTDATA",
            "label": "PROD.ACCT.DATA",
            "dataset": "PROD.ACCT.DATA",
        },
        {
            "id": "ext.datasets.BILLONLY",
            "label": "PROD.BILL.WORK",
            "dataset": "PROD.BILL.WORK",
        },
        {
            "id": "ext.db2.ORDERS",
            "label": "ORDERS",
        },
    ],
    "files": [
        {
            "p": "cbl/COSGN00C.cbl",
            "name": "COSGN00C",
            "l": "COBOL",
            "kind": "program",
            "d": "CICS sign-on & menu",
            "loc": 220,
            "n": "area.billing.online",
        },
        {
            "p": "cbl/ORDVAL.cbl",
            "name": "ORDVAL",
            "l": "COBOL",
            "kind": "program",
            "d": "Order validation subprogram",
            "loc": 180,
            "n": "area.billing",
        },
        {
            "p": "cpy/CUSTREC.cpy",
            "name": "CUSTREC",
            "l": "COPYBOOK",
            "kind": "copybook",
            "d": "Customer record layout",
            "loc": 45,
            "n": "area.billing",
        },
        {
            "p": "cbl/RPTGEN.cbl",
            "name": "RPTGEN",
            "l": "COBOL",
            "kind": "program",
            "d": "Nightly report generator",
            "loc": 310,
            "n": "area.reporting",
        },
        {
            "p": "jcl/ACCTJOB.jcl",
            "name": "ACCTJOB",
            "l": "JCL",
            "kind": "job",
            "d": "Nightly account batch job",
            "loc": 60,
            "n": "area.reporting",
        },
        {
            "p": "cbl/ORPHAN.cbl",
            "name": "ORPHAN",
            "l": "COBOL",
            "kind": "program",
            "d": "Standalone utility",
            "loc": 30,
            "n": "area.reporting",
        },
    ],
    "links": [
        {"a": "f:cbl/COSGN00C.cbl", "b": "f:cbl/ORDVAL.cbl", "k": "call"},
        {"a": "f:jcl/ACCTJOB.jcl", "b": "f:cbl/RPTGEN.cbl", "k": "call"},
        {"a": "f:cbl/RPTGEN.cbl", "b": "f:cbl/ORDVAL.cbl", "k": "call"},
        {"a": "f:cbl/ORDVAL.cbl", "b": "f:cpy/CUSTREC.cpy", "k": "include"},
        {"a": "f:cbl/ORDVAL.cbl", "b": "n:ext.db2.ORDERS", "k": "read"},
    ],
    "code": {
        "cbl/COSGN00C.cbl": {
            "calls": [["ORDVAL", [42, 88], "cbl/ORDVAL.cbl", "LINK"]],
            "copies": [["CUSTREC", [12], "cpy/CUSTREC.cpy"]],
            "data": [["PROD.BILL.WORK", "VSAM", "write", [65]]],
        },
        "cbl/ORDVAL.cbl": {
            "calls": [],
            "copies": [["CUSTREC", [15, 22], ""]],
            "data": [
                ["PROD.ACCT.DATA", "VSAM", "write", [70]],
                ["ORDERS", "DB2", "read", [91]],
            ],
        },
        "cbl/RPTGEN.cbl": {
            "calls": [["ORDVAL", [55], "", "CALL"]],
            "copies": [["CUSTREC", [18], "cpy/CUSTREC.cpy"]],
            "data": [["PROD.ACCT.DATA", "VSAM", "read", [102]]],
        },
    },
    "datasets": [
        {
            "name": "PROD.ACCT.DATA",
            "kind": "VSAM KSDS",
            "readers": ["cbl/RPTGEN.cbl"],
            "writers": ["cbl/ORDVAL.cbl"],
            "layouts": [
                {
                    "source": {
                        "path": "cpy/CUSTREC.cpy",
                        "line": 1,
                        "member": "CUSTREC",
                    },
                    "records": [{"name": "CUST-REC", "length": 120}],
                }
            ],
        },
        {
            "name": "PROD.BILL.WORK",
            "kind": "VSAM ESDS",
            "readers": ["cbl/COSGN00C.cbl"],
            "writers": ["cbl/COSGN00C.cbl"],
        },
    ],
    "devres": [
        {
            "kind": "db2_table",
            "name": "ORDERS",
            "file": "ddl/ORDERS.sql",
            "schema": {
                "kind": "db2",
                "source": "ddl/ORDERS.sql",
                "columns": [{"n": "ORD_ID"}],
            },
        }
    ],
    "routes": [
        {"p": "CC00", "f": "cbl/COSGN00C.cbl", "m": "TRAN", "d": "Main sign-on"},
    ],
    "screens": [
        {
            "name": "COSGN00",
            "url": "CC00",
            "file": "cbl/COSGN00C.cbl",
            "tags": ["CICS", "BMS"],
            "behind": [{"id": "f:cbl/COSGN00C.cbl", "kind": "screen"}],
        }
    ],
    "flows": [
        {
            "id": "job.ACCTJOB",
            "title": "Nightly account batch",
            "about": "jcl/ACCTJOB.jcl",
            "steps": [
                {"ref": "f:jcl/ACCTJOB.jcl", "note": "JCL entry"},
                {"ref": "f:cbl/RPTGEN.cbl", "note": "Generate statements"},
            ],
        }
    ],
}


_MINI_DOM_WITH_SVG_HARNESS = r"""
function decodeHtml(s) {
  return String(s || '')
    .replace(/&quot;/g, '"')
    .replace(/&#39;/g, "'")
    .replace(/&lt;/g, '<')
    .replace(/&gt;/g, '>')
    .replace(/&amp;/g, '&');
}

function camelDataKey(attrName) {
  return attrName.slice(5).replace(/-([a-z0-9])/gi, (_, ch) => ch.toUpperCase());
}

class DomEl {
  constructor(tag, doc) {
    this.tagName = String(tag || 'DIV').toUpperCase();
    this.ownerDocument = doc;
    this.attrs = {};
    this.dataset = {};
    this.children = [];
    this.parentNode = null;
    this.listeners = new Map();
    this.style = {};
    this.value = '';
    this.hidden = false;
    this.disabled = false;
    this.scrollTop = 0;
    this.scrollHeight = 100;
    this.clientHeight = 100;
    this.isConnected = true;
    this._text = '';
    this._classes = new Set();
    const self = this;
    this.classList = {
      add(...cs) { for (const c of cs) if (c) self._classes.add(c); },
      remove(...cs) { for (const c of cs) self._classes.delete(c); },
      contains(c) { return self._classes.has(c); },
      toggle(c, force) {
        const next = force === undefined ? !self._classes.has(c) : Boolean(force);
        if (next) self._classes.add(c);
        else self._classes.delete(c);
        return next;
      },
    };
  }
  get id() { return this.attrs.id || ''; }
  set id(v) { this.setAttribute('id', v); }
  get className() { return [...this._classes].join(' '); }
  set className(v) { this.setAttribute('class', v); }
  get offsetParent() {
    let cur = this;
    while (cur) {
      if (cur.hidden) return null;
      cur = cur.parentNode;
    }
    return this.ownerDocument?.body || {};
  }
  setAttribute(k, v) {
    const key = String(k).toLowerCase();
    const val = v === true ? '' : String(v ?? '');
    this.attrs[key] = val;
    if (key === 'class') {
      this._classes = new Set(val.split(/\s+/).filter(Boolean));
    } else if (key === 'hidden') {
      this.hidden = true;
    } else if (key === 'disabled') {
      this.disabled = true;
    } else if (key === 'value') {
      this.value = val;
    } else if (key.startsWith('data-')) {
      this.dataset[camelDataKey(key)] = val;
    }
  }
  getAttribute(k) {
    const key = String(k).toLowerCase();
    if (key === 'hidden') return this.hidden ? '' : null;
    if (key === 'class') return this.className;
    return Object.prototype.hasOwnProperty.call(this.attrs, key) ? this.attrs[key] : null;
  }
  removeAttribute(k) {
    const key = String(k).toLowerCase();
    delete this.attrs[key];
    if (key === 'hidden') this.hidden = false;
    if (key === 'disabled') this.disabled = false;
  }
  hasAttribute(k) {
    const key = String(k).toLowerCase();
    if (key === 'hidden') return Boolean(this.hidden);
    if (key === 'disabled') return Boolean(this.disabled);
    return Object.prototype.hasOwnProperty.call(this.attrs, key);
  }
  appendChild(child) {
    if (!child) return child;
    if (child.parentNode) {
      const idx = child.parentNode.children.indexOf(child);
      if (idx >= 0) child.parentNode.children.splice(idx, 1);
    }
    child.parentNode = this;
    this.children.push(child);
    return child;
  }
  contains(other) {
    let cur = other;
    while (cur) {
      if (cur === this) return true;
      cur = cur.parentNode;
    }
    return false;
  }
  focus() { if (this.ownerDocument) this.ownerDocument.activeElement = this; }
  blur() {
    if (this.ownerDocument && this.ownerDocument.activeElement === this) {
      this.ownerDocument.activeElement = this.ownerDocument.body;
    }
  }
  scrollIntoView() {}
  get textContent() {
    if (this.children.length === 0) return this._text;
    return this._text + this.children.map((c) => c.textContent).join('');
  }
  set textContent(v) {
    this.children = [];
    this._text = String(v ?? '');
  }
  get innerHTML() { return this._rawHtml || this.textContent; }
  set innerHTML(html) {
    const src = String(html ?? '');
    this._rawHtml = src;
    this._text = '';
    this.children = [];
    parseInto(this, src, this.ownerDocument);
  }
  addEventListener(type, fn) {
    if (!this.listeners.has(type)) this.listeners.set(type, []);
    this.listeners.get(type).push(fn);
  }
  dispatchEvent(ev) {
    const e = ev || {};
    if (!e.target) e.target = this;
    e.preventDefault = e.preventDefault || (() => { e.defaultPrevented = true; });
    e.stopPropagation = e.stopPropagation || (() => { e._stopped = true; });
    e.stopImmediatePropagation = e.stopImmediatePropagation || (() => { e._stopped = true; });
    let cur = this;
    while (cur) {
      e.currentTarget = cur;
      for (const fn of (cur.listeners.get(e.type) || [])) fn(e);
      if (e._stopped) break;
      cur = cur.parentNode;
    }
    return !e.defaultPrevented;
  }
  click() { this.dispatchEvent({ type: 'click', target: this }); }
  matches(selector) {
    return String(selector || '')
      .split(',')
      .map((s) => s.trim())
      .filter(Boolean)
      .some((sel) => matchChain(this, sel));
  }
  closest(selector) {
    let cur = this;
    while (cur) {
      if (cur.matches && cur.matches(selector)) return cur;
      cur = cur.parentNode;
    }
    return null;
  }
  querySelectorAll(selector) {
    const out = [];
    const sels = String(selector || '').split(',').map((s) => s.trim()).filter(Boolean);
    const walk = (node) => {
      for (const ch of node.children) {
        if (sels.some((s) => matchChain(ch, s, this))) out.push(ch);
        walk(ch);
      }
    };
    walk(this);
    return out;
  }
  querySelector(selector) { return this.querySelectorAll(selector)[0] || null; }
}

const VOID_TAGS = new Set(['IMG', 'INPUT', 'BR', 'HR', 'META', 'LINK', 'LINE', 'CIRCLE', 'RECT', 'POLYGON', 'POLYLINE', 'ELLIPSE']);

function parseAttrs(rawAttrs, el) {
  const re = /([a-zA-Z_:][\w:.-]*)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'>]+)))?/g;
  let m;
  while ((m = re.exec(rawAttrs)) !== null) {
    const name = m[1];
    const val = m[2] !== undefined ? m[2] : (m[3] !== undefined ? m[3] : (m[4] !== undefined ? m[4] : true));
    el.setAttribute(name, val === true ? true : decodeHtml(val));
  }
}

function parseInto(root, html, doc) {
  const stack = [root];
  const tokenRe = /<!--[\s\S]*?-->|<\/([a-zA-Z0-9-]+)\s*>|<([a-zA-Z0-9-]+)([^>]*?)(\/?)>|([^<]+)/g;
  let m;
  while ((m = tokenRe.exec(html)) !== null) {
    const top = stack[stack.length - 1];
    if (m[1]) {
      const closeTag = m[1].toUpperCase();
      for (let i = stack.length - 1; i > 0; i--) {
        if (stack[i].tagName === closeTag) {
          stack.length = i;
          break;
        }
      }
    } else if (m[2]) {
      const tag = m[2].toUpperCase();
      const el = new DomEl(tag, doc);
      if (m[3]) parseAttrs(m[3], el);
      top.appendChild(el);
      if (!m[4] && !VOID_TAGS.has(tag)) {
        stack.push(el);
      }
    } else if (m[5]) {
      const txt = decodeHtml(m[5]);
      if (top.children.length === 0) top._text += txt;
      else {
        const span = new DomEl('#TEXT', doc);
        span._text = txt;
        top.appendChild(span);
      }
    }
  }
}

function matchSingle(el, rawSel) {
  if (!el || el.tagName === '#TEXT') return false;
  let s = rawSel.trim();
  if (!s || s === '*') return true;
  const notRe = /:not\(([^)]+)\)/g;
  let nm;
  while ((nm = notRe.exec(s)) !== null) {
    if (matchSingle(el, nm[1])) return false;
  }
  s = s.replace(notRe, '').replace(/:disabled/g, '[disabled]');
  const attrRe = /\[([a-zA-Z0-9_-]+)(?:(\^=|=)"([^"]*)")?\]/g;
  let am;
  while ((am = attrRe.exec(s)) !== null) {
    const ak = am[1].toLowerCase();
    const op = am[2];
    const av = am[3];
    if (!op) {
      if (!el.hasAttribute(ak)) return false;
    } else {
      const cur = el.getAttribute(ak) ?? '';
      if (op === '=' && cur !== av) return false;
      if (op === '^=' && !cur.startsWith(av)) return false;
    }
  }
  s = s.replace(attrRe, '');
  const idMatch = s.match(/#([a-zA-Z0-9_-]+)/);
  if (idMatch && el.id !== idMatch[1]) return false;
  s = s.replace(/#[a-zA-Z0-9_-]+/g, '');
  const clsMatches = [...s.matchAll(/\.([a-zA-Z0-9_-]+)/g)];
  for (const cm of clsMatches) {
    if (!el.classList.contains(cm[1])) return false;
  }
  s = s.replace(/\.[a-zA-Z0-9_-]+/g, '').trim();
  if (s && el.tagName !== s.toUpperCase()) return false;
  return true;
}

function matchChain(el, sel, scopeRoot = null) {
  const normalized = sel.replace(/^:scope\s*>\s*/, '> ');
  if (normalized.startsWith('> ')) {
    return el.parentNode === scopeRoot && matchSingle(el, normalized.slice(2));
  }
  const tokens = normalized.replace(/\s*>\s*/g, ' > ').split(/\s+/).filter(Boolean);
  let cur = el;
  let i = tokens.length - 1;
  if (!matchSingle(cur, tokens[i])) return false;
  i--;
  while (i >= 0) {
    if (tokens[i] === '>') {
      i--;
      cur = cur.parentNode;
      if (!cur || !matchSingle(cur, tokens[i])) return false;
      i--;
    } else {
      const want = tokens[i];
      cur = cur.parentNode;
      while (cur && !matchSingle(cur, want)) cur = cur.parentNode;
      if (!cur) return false;
      i--;
    }
  }
  return true;
}

function makeEnv(graph, opts = {}) {
  const docListeners = new Map();
  const winListeners = new Map();
  const doc = {
    documentElement: null,
    head: null,
    body: null,
    activeElement: null,
    createElement(tag) { return new DomEl(tag, doc); },
    getElementById(id) { return doc.documentElement.querySelector('#' + id); },
    querySelector(sel) { return doc.documentElement.querySelector(sel); },
    querySelectorAll(sel) { return doc.documentElement.querySelectorAll(sel); },
    addEventListener(type, fn) {
      if (!docListeners.has(type)) docListeners.set(type, []);
      docListeners.get(type).push(fn);
    },
  };
  doc.documentElement = new DomEl('HTML', doc);
  doc.head = new DomEl('HEAD', doc);
  doc.body = new DomEl('BODY', doc);
  doc.documentElement.appendChild(doc.head);
  doc.documentElement.appendChild(doc.body);
  doc.activeElement = doc.body;
  doc.body.innerHTML = `
    <div id="stage"></div>
    <header><div class="hl"><div class="brand"><img class="mark" src="data:image/png;base64,AA==" alt="Lucille"></div></div></header>
    <aside id="panel"></aside>
    <div id="modal"></div>
  `;

  const escapeHtml = (s) => String(s ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');

  const win = {
    document: doc,
    location: { hash: opts.initialHash || '#view=home', href: '' },
    history: {
      pushState(_s, _t, url) { win.location.hash = url; },
      replaceState(_s, _t, url) { win.location.hash = url; },
    },
    FLOORPLAN_FEATURES: { codeViewer: Boolean(opts.codeViewer) },
    FLOORPLAN_SERVER: opts.server || null,
    Floorplan: {
      graph,
      exported: Boolean(opts.exported),
      h: escapeHtml,
      hk: escapeHtml,
      exists: () => true,
      children: () => [],
      go: () => {},
      reveal: () => {},
      fit: () => {},
      stopFlow: () => {},
      startFlow: () => {},
      toast: (msg) => { win._lastToast = msg; },
    },
    matchMedia: () => ({ matches: false, addEventListener() {} }),
    requestAnimationFrame: (fn) => fn(),
    addEventListener(type, fn) {
      if (!winListeners.has(type)) winListeners.set(type, []);
      winListeners.get(type).push(fn);
    },
  };

  globalThis.window = win;
  globalThis.document = doc;
  globalThis.HTMLElement = DomEl;
  globalThis.location = win.location;
  globalThis.history = win.history;
  globalThis.requestAnimationFrame = win.requestAnimationFrame;
  globalThis.matchMedia = win.matchMedia;
  globalThis.localStorage = {
    _m: new Map(),
    getItem(k) { return this._m.has(k) ? this._m.get(k) : null; },
    setItem(k, v) { this._m.set(k, String(v)); },
  };
  globalThis.Event = class { constructor(type, init = {}) { this.type = type; Object.assign(this, init); } };

  return { win, doc };
}
"""


def test_connections_and_relationship_js_files_pass_node_check() -> None:
    node = require_node()
    failures: list[str] = []
    for rel in _OWNED_JS_PATHS:
        path = page.LUCILLE_UI / rel
        done = subprocess.run(
            [node, "--check", str(path)],
            capture_output=True,
            text=True,
            check=False,
        )
        if done.returncode != 0:
            failures.append(f"{rel}: {done.stderr.strip()}")
    assert not failures, "\n".join(failures)


def test_connections_and_relationship_files_are_strict_csp_compliant() -> None:
    for rel in (*_OWNED_JS_PATHS, *_OWNED_CSS_PATHS):
        src = load_ui_text(rel)
        assert not _INLINE_HANDLER_RE.search(src), f"inline handler in {rel}"
        assert "javascript:" not in src, f"javascript: URI in {rel}"
        assert "eval(" not in src, f"eval() in {rel}"
        assert "new Function" not in src, f"new Function in {rel}"
        assert not re.search(r"https?://", src), f"external URL in {rel}"
        assert "</script" not in src.lower(), f"</script in {rel}"


@pytest.mark.parametrize("cv_enabled", [False, True])
def test_rendered_page_bundles_relationships_and_connections_with_valid_csp(
    cv_enabled: bool,
) -> None:
    html = page.render_page(_RICH_GRAPH, code_viewer=cv_enabled)
    markers = [
        "/* ui/95-shell/00-context.js */",
        "/* ui/95-shell/05-relationships.js */",
        "/* ui/95-shell/20-chrome.js */",
        "/* ui/95-shell/39-view-connections.js */",
        "/* ui/95-shell/90-router.js */",
    ]
    positions = [html.index(m) for m in markers]
    assert positions == sorted(positions), "shell script load order regressed"
    assert "container-name: zl-topbar;" in html
    assert "@container zl-topbar" in html

    csp_match = _CSP_RE.search(html)
    assert csp_match is not None
    csp = csp_match.group(1)

    collector = _ScriptCollector()
    collector.feed(html)
    collector.close()
    assert collector.scripts
    for body in collector.scripts:
        norm = body.replace("\r\n", "\n").replace("\r", "\n")
        digest = base64.b64encode(
            hashlib.sha256(norm.encode("utf-8")).digest()
        ).decode()
        assert f"'sha256-{digest}'" in csp


def test_relationship_engine_unit_behavior_in_node() -> None:
    bundle = load_ui_files("95-shell", ["00-context.js", "05-relationships.js"])
    out = run_node_json(
        _MINI_DOM_WITH_SVG_HARNESS
        + f"\nconst {{ win }} = makeEnv({json.dumps(_RICH_GRAPH)}, {{ codeViewer: true }});\n"
        + bundle
        + r"""
const S = win.ZL_SHELL;
const R = S.rel;

// 1. Exposure check
const exposedSame = Boolean(R && win.ZL_REL === R);

// 2. Reverse callersOf (merged from G.links + G.code.calls, deduplicated)
const ordvalCallers = R.callersOf('cbl/ORDVAL.cbl');

// 3. Reverse includersOf (merged from G.links + G.code.copies, deduplicated)
const copyIncluders = R.includersOf('cpy/CUSTREC.cpy');

// 4. Entry points reaching deeply-called subprogram & copybook
const ordvalEntries = R.entryPointsFor('cbl/ORDVAL.cbl');
const copyEntries = R.entryPointsFor('cpy/CUSTREC.cpy');

// 5. domainOf walking nested parent chain (area.billing.online -> area.billing)
const domOnline = R.domainOf('cbl/COSGN00C.cbl');
const domReport = R.domainOf('cbl/RPTGEN.cbl');

// 6. findResourceItem matching exact name, ext.db2 prefix, suffix, case-insensitive
const resExact = R.findResourceItem('prod.acct.data');
const resPrefix = R.findResourceItem('n:ext.db2.orders', 'DB2');
const resSuffix = R.findResourceItem('DATA', 'VSAM');
const resMiss = R.findResourceItem('NO_SUCH_STORE');

// 7. domainDossier (members, loc, entryPoints, inbound/outbound domains, private vs shared stores)
const billingDossier = R.domainDossier('area.billing');
const reportingDossier = R.domainDossier('area.reporting');

// 8. allEntities catalog
const entities = R.allEntities();
const entityKinds = [...new Set(entities.map((e) => e.kind))].sort();

// 9. findShortestPath: directed, undirected fallback, same node, disconnected
const directedPath = R.findShortestPath('tran:CC00', 'PROD.ACCT.DATA');
const undirectedPath = R.findShortestPath('cbl/COSGN00C.cbl', 'cbl/RPTGEN.cbl');
const samePath = R.findShortestPath('f:cbl/ORDVAL.cbl', 'ORDVAL');
const noPath = R.findShortestPath('f:cbl/ORPHAN.cbl', 'tran:CC00');

// 10. neighborhoodOf (1 hop vs 2 hops) + domain neighborhood
const nb1 = R.neighborhoodOf('f:cbl/ORDVAL.cbl', 1);
const nb2 = R.neighborhoodOf('f:cbl/ORDVAL.cbl', 2);
const nbDomain = R.neighborhoodOf('n:area.billing', 1);

// 11. renderNeighborhoodSvg (CSP-safe, accessible buttons, +N more pill when capped)
const svgFull = R.renderNeighborhoodSvg(nb2);
const syntheticNb = {
  center: nb1.center,
  upstream: Array.from({ length: 15 }, (_, i) => ({
    entity: { id: 'f:up/' + i, label: 'UP' + i, kind: 'program', lang: 'COBOL', sub: 'up/' + i },
    hop: 1,
    kind: 'call',
    label: 'CALL',
  })),
  downstream: [],
  edges: [],
};
const svgCapped = R.renderNeighborhoodSvg(syntheticNb, { maxPerCol: 5, idPrefix: 'cap' });

console.log(JSON.stringify({
  exposedSame,
  ordvalCallers,
  copyIncluders,
  ordvalEntries: ordvalEntries.map((e) => ({ kind: e.kind, label: e.label, hops: e.hops, chain: e.chain })),
  copyEntries: copyEntries.map((e) => ({ kind: e.kind, label: e.label, hops: e.hops })),
  domOnline,
  domReport,
  resExactName: resExact?.name || null,
  resPrefixName: resPrefix?.name || null,
  resSuffixName: resSuffix?.name || null,
  resMiss,
  billingDossier: {
    id: billingDossier.id,
    label: billingDossier.label,
    memberCount: billingDossier.members.length,
    loc: billingDossier.loc,
    txCodes: billingDossier.entryPoints.transactions.map((t) => t.code),
    screenNames: billingDossier.entryPoints.screens.map((s) => s.name),
    inbound: billingDossier.inboundDomains.map((d) => ({ id: d.id, count: d.count })),
    outbound: billingDossier.outboundDomains.map((d) => ({ id: d.id, count: d.count })),
    privateNames: billingDossier.privateStores.map((s) => s.name),
    shared: billingDossier.sharedStores.map((s) => ({ name: s.name, others: s.otherDomains.map((o) => o.id) })),
  },
  reportingOutbound: reportingDossier.outboundDomains.map((d) => ({ id: d.id, count: d.count })),
  entityKinds,
  directedPath: {
    found: directedPath.found,
    undirectedFallback: directedPath.undirectedFallback,
    nodeIds: directedPath.nodes.map((n) => n.id),
    hops: directedPath.hops,
  },
  undirectedPath: {
    found: undirectedPath.found,
    undirectedFallback: undirectedPath.undirectedFallback,
    nodeIds: undirectedPath.nodes.map((n) => n.id),
    directions: undirectedPath.hops.map((h) => h.direction),
  },
  samePath: { found: samePath.found, hopCount: samePath.hops.length, nodeCount: samePath.nodes.length },
  noPathFound: noPath.found,
  nb1UpCount: nb1.upstream.length,
  nb1DownCount: nb1.downstream.length,
  nb2UpHops: [...new Set(nb2.upstream.map((x) => x.hop))].sort(),
  nbDomainUp: nbDomain.upstream.map((x) => x.entity.id),
  nbDomainDown: nbDomain.downstream.map((x) => x.entity.id),
  svgHasClass: svgFull.includes('class="zl-nb-svg"'),
  svgHasRoleButton: svgFull.includes('role="button"') && svgFull.includes('tabindex="0"') && svgFull.includes('data-nb-id="'),
  svgHasEdgePath: svgFull.includes('class="zl-nb-edge'),
  svgHasInlineHandler: /\bonclick\s*=/i.test(svgFull),
  svgCappedHasMorePill: svgCapped.includes('+10 more'),
}));
"""
    )

    assert out["exposedSame"] is True

    # Callers of ORDVAL: COSGN00C (LINK, lines [42, 88]) & RPTGEN (CALL, lines [55])
    callers = {c["path"]: c for c in out["ordvalCallers"]}
    assert set(callers) == {"cbl/COSGN00C.cbl", "cbl/RPTGEN.cbl"}
    assert callers["cbl/COSGN00C.cbl"]["via"] == "LINK"
    assert callers["cbl/COSGN00C.cbl"]["lines"] == [42, 88]
    assert callers["cbl/RPTGEN.cbl"]["lines"] == [55]

    # Includers of CUSTREC.cpy: COSGN00C, ORDVAL (stem match), RPTGEN
    includers = {c["path"]: c for c in out["copyIncluders"]}
    assert set(includers) == {"cbl/COSGN00C.cbl", "cbl/ORDVAL.cbl", "cbl/RPTGEN.cbl"}
    assert includers["cbl/ORDVAL.cbl"]["lines"] == [15, 22]

    # Entry points reaching ORDVAL: CC00 (tran, 1 hop), COSGN00 (screen, 1 hop), ACCTJOB (batch, 2 hops)
    ep_by_key = {(e["kind"], e["label"]): e for e in out["ordvalEntries"]}
    assert ep_by_key[("transaction", "CC00")]["hops"] == 1
    assert ep_by_key[("screen", "COSGN00")]["hops"] == 1
    assert ep_by_key[("batch", "ACCTJOB")]["hops"] == 2
    assert ("transaction", "CC00") in {
        (e["kind"], e["label"]) for e in out["copyEntries"]
    }

    # Domain resolution
    assert out["domOnline"]["id"] == "area.billing"
    assert out["domReport"]["id"] == "area.reporting"

    # Resource lookup
    assert out["resExactName"] == "PROD.ACCT.DATA"
    assert out["resPrefixName"] == "ORDERS"
    assert out["resSuffixName"] == "PROD.ACCT.DATA"
    assert out["resMiss"] is None

    # Domain Dossier
    bd = out["billingDossier"]
    assert bd["id"] == "area.billing"
    assert bd["memberCount"] == 3
    assert bd["loc"] == 220 + 180 + 45
    assert bd["txCodes"] == ["CC00"]
    assert bd["screenNames"] == ["COSGN00"]
    assert bd["inbound"] == [{"id": "area.reporting", "count": 2}]
    assert bd["outbound"] == []
    assert "PROD.BILL.WORK" in bd["privateNames"]
    assert "ORDERS" in bd["privateNames"]
    assert bd["shared"] == [{"name": "PROD.ACCT.DATA", "others": ["area.reporting"]}]
    assert out["reportingOutbound"] == [{"id": "area.billing", "count": 2}]

    # Entity catalog kinds
    for expected_kind in (
        "batch",
        "copybook",
        "domain",
        "jcl",
        "program",
        "resource",
        "transaction",
    ):
        assert expected_kind in out["entityKinds"]

    # Shortest path: directed & undirected fallback
    assert out["directedPath"]["found"] is True
    assert out["directedPath"]["undirectedFallback"] is False
    assert out["directedPath"]["nodeIds"] == [
        "tran:CC00",
        "f:cbl/COSGN00C.cbl",
        "f:cbl/ORDVAL.cbl",
        "n:ext.datasets.ACCTDATA",
    ]
    assert all(h["direction"] == "out" for h in out["directedPath"]["hops"])

    assert out["undirectedPath"]["found"] is True
    assert out["undirectedPath"]["undirectedFallback"] is True
    assert out["undirectedPath"]["directions"] == ["out", "in"]

    assert out["samePath"] == {"found": True, "hopCount": 0, "nodeCount": 1}
    assert out["noPathFound"] is False

    # Neighborhood & SVG
    assert out["nb1UpCount"] >= 2
    assert out["nb1DownCount"] >= 2
    assert out["nb2UpHops"] == [1, 2]
    assert "n:area.reporting" in out["nbDomainUp"]
    assert "tran:CC00" in out["nbDomainUp"]
    assert "n:ext.datasets.ACCTDATA" in out["nbDomainDown"]
    assert out["svgHasClass"] is True
    assert out["svgHasRoleButton"] is True
    assert out["svgHasEdgePath"] is True
    assert out["svgHasInlineHandler"] is False
    assert out["svgCappedHasMorePill"] is True


def test_connections_view_dom_routing_path_finder_and_neighborhood_in_node() -> None:
    bundle = load_ui_files(
        "95-shell",
        [
            "00-context.js",
            "05-relationships.js",
            "20-chrome.js",
            "39-view-connections.js",
            "90-router.js",
        ],
    )
    out = run_node_json(
        _MINI_DOM_WITH_SVG_HARNESS
        + f"\nconst {{ win, doc }} = makeEnv({json.dumps(_RICH_GRAPH)}, {{ codeViewer: true }});\n"
        + """
const openedPrograms = [];
const openedResources = [];
const openedCode = [];
win.ZL_OPEN_CODE = (path, opts) => openedCode.push({ path, line: opts?.line || 1 });
"""
        + bundle
        + r"""
const S = win.ZL_SHELL;
S.renderProgramDetail = (prog) => openedPrograms.push(prog.path);
S.renderResourceDetail = (item) => openedResources.push(item.name);

// 1. Sidebar nav item & help popover tip
const navBtn = doc.querySelector('#zl-sidebar .zl-nav-item[data-view="connections"]');
const helpPop = doc.getElementById('zl-help-popover');
const hasHelpTip = Boolean(helpPop && helpPop.textContent.includes('Connections') && doc.getElementById('zl-help-try-connections'));

// Click sidebar nav item to open Connections view
navBtn.click();
const viewAfterNav = S.getCurrentView();
const topbarTitle = doc.getElementById('zl-topbar-view-title').textContent;
const topbarPurpose = doc.getElementById('zl-topbar-view-purpose').textContent;

// 2. Starter pairs rendered & clickable
const starters = doc.querySelectorAll('#zl-conn-starters .zl-conn-starter');
const starterCount = starters.length;
starters[0].click();
const chainNodesAfterStarter = doc.querySelectorAll('#zl-conn-chain .zl-conn-node').length;
const chainEdgesAfterStarter = doc.querySelectorAll('#zl-conn-chain .zl-conn-edge').length;

// 3. Explicit Path Finder submission + Swap button + Inspect / Source / Neighborhood actions
win.ZL_OPEN_CONNECTIONS('tran:CC00', 'PROD.ACCT.DATA');
const directBanner = doc.querySelector('.zl-conn-banner')?.textContent || '';
const directNodeLabels = doc.querySelectorAll('#zl-conn-chain .zl-conn-node-name').map((el) => el.textContent);

// Click Inspect and Source on the second node (COSGN00C)
doc.querySelector('[data-conn-inspect="f:cbl/COSGN00C.cbl"]').click();
doc.querySelector('[data-conn-source-path="cbl/COSGN00C.cbl"]').click();

// Swap A <-> B and verify values flipped
const beforeFrom = doc.getElementById('zl-conn-from').value;
const beforeTo = doc.getElementById('zl-conn-to').value;
doc.getElementById('zl-conn-swap').click();
const afterFrom = doc.getElementById('zl-conn-from').value;
const afterTo = doc.getElementById('zl-conn-to').value;
const swappedBanner = doc.querySelector('.zl-conn-banner')?.textContent || '';

// 4. Neighborhood Explorer via window.ZL_OPEN_NEIGHBORHOOD + hop toggle + SVG click recenter
win.ZL_OPEN_NEIGHBORHOOD('f:cbl/ORDVAL.cbl');
const nbHasSvg = Boolean(doc.querySelector('#zl-nb-canvas-wrap svg.zl-nb-svg'));
const upCount2Hop = doc.querySelectorAll('#zl-nb-upstream-list .zl-nb-row').length;
const downCount2Hop = doc.querySelectorAll('#zl-nb-downstream-list .zl-nb-row').length;

// Switch to 1 hop
doc.querySelector('[data-nb-hops="1"]').click();
const upCount1Hop = doc.querySelectorAll('#zl-nb-upstream-list .zl-nb-row').length;

// Click a neighbor SVG node (COSGN00C) to re-center on it
const neighborSvgNode = doc.querySelector('.zl-nb-node[data-nb-id="f:cbl/COSGN00C.cbl"]');
const hasNeighborSvgNode = Boolean(neighborSvgNode);
if (neighborSvgNode) neighborSvgNode.click();
const focusTargetAfterClick = doc.getElementById('zl-nb-target').value;

// Click Inspect on focused center
doc.getElementById('zl-nb-inspect').click();

// Click Help popover "Open Connections" button from another view
S.setView('home');
doc.getElementById('zl-help-btn').click();
doc.getElementById('zl-help-try-connections').click();
const viewAfterHelpTry = S.getCurrentView();

console.log(JSON.stringify({
  hasNavBtn: Boolean(navBtn),
  hasHelpTip,
  viewAfterNav,
  topbarTitle,
  topbarPurpose,
  starterCount,
  chainNodesAfterStarter,
  chainEdgesAfterStarter,
  directBanner,
  directNodeLabels,
  openedPrograms,
  openedResources,
  openedCode,
  swappedOk: beforeFrom === afterTo && beforeTo === afterFrom,
  swappedBanner,
  nbHasSvg,
  upCount2Hop,
  downCount2Hop,
  upCount1Hop,
  hasNeighborSvgNode,
  focusTargetAfterClick,
  viewAfterHelpTry,
}));
"""
    )

    assert out["hasNavBtn"] is True
    assert out["hasHelpTip"] is True
    assert out["viewAfterNav"] == "connections"
    assert out["topbarTitle"] == "Connections"
    assert "2-hop" in out["topbarPurpose"]
    assert out["starterCount"] >= 2
    assert out["chainNodesAfterStarter"] >= 2
    assert out["chainEdgesAfterStarter"] == out["chainNodesAfterStarter"] - 1
    assert "Direct path" in out["directBanner"]
    assert out["directNodeLabels"] == ["CC00", "COSGN00C", "ORDVAL", "PROD.ACCT.DATA"]
    assert "cbl/COSGN00C.cbl" in out["openedPrograms"]
    assert out["openedCode"] == [{"path": "cbl/COSGN00C.cbl", "line": 1}]
    assert out["swappedOk"] is True
    assert "Shared-resource / undirected" in out["swappedBanner"]
    assert out["nbHasSvg"] is True
    assert out["upCount2Hop"] >= out["upCount1Hop"]
    assert out["downCount2Hop"] >= 2
    assert out["hasNeighborSvgNode"] is True
    assert out["focusTargetAfterClick"] == "COSGN00C"
    assert out["viewAfterHelpTry"] == "connections"


def test_topbar_container_queries_and_shared_relationship_css_rules() -> None:
    chrome_css = load_ui_text("95-shell/styles/20-shell-chrome.css")
    assert "container-type: inline-size;" in chrome_css
    assert "container-name: zl-topbar;" in chrome_css
    for bp in ("960px", "740px", "560px", "420px"):
        assert f"@container zl-topbar (max-width: {bp})" in chrome_css
    # Ensure topbar responsive hiding moved off viewport-only @media (1180px/920px)
    assert "@media (max-width: 1180px)" not in chrome_css
    assert "@media (max-width: 920px)" not in chrome_css

    views_css = load_ui_text("95-shell/styles/40-views-specific.css")
    for selector in (
        ".zl-rel-domain-badge",
        ".zl-rel-entries",
        ".zl-rel-chip",
        ".zl-rel-mini-nb",
        ".zl-dossier-kpis",
        ".zl-dossier-grid",
        ".zl-pipeline-list",
        ".zl-pipeline-step",
        ".zl-conn-tabs",
        ".zl-conn-chain",
        ".zl-conn-node",
        ".zl-conn-edge",
        ".zl-nb-svg",
        ".zl-nb-node",
        ".zl-nb-edge",
        ".zl-nb-lists",
    ):
        assert selector in views_css, f"missing shared selector {selector}"


def test_neighborhood_svg_edge_and_arrow_alignment() -> None:
    """Neighborhood SVG uses distributed ports, straight vertical same-column links,
    obstacle-avoiding skip-column routing, and flush color-matched markers."""
    bundle = load_ui_files("95-shell", ["00-context.js", "05-relationships.js"])
    out = run_node_json(
        _MINI_DOM_WITH_SVG_HARNESS
        + f"\nconst {{ win }} = makeEnv({json.dumps(_RICH_GRAPH)}, {{ codeViewer: true }});\n"
        + bundle
        + r"""
const R = win.ZL_REL;
const nb = {
  center: { id: 'f:cbl/CENTER.cbl', label: 'CENTER', kind: 'program', lang: 'COBOL', sub: 'cbl/CENTER.cbl' },
  upstream: [
    { entity: { id: 'f:csd/UP1.csd', label: 'UP1', kind: 'definition', lang: 'CSD' }, hop: 1, kind: 'call', label: 'CALL' },
    { entity: { id: 'f:jcl/JOB1.jcl', label: 'JOB1', kind: 'job', lang: 'JCL' }, hop: 1, kind: 'call', label: 'JCL EXEC' },
    { entity: { id: 'flow:job.JOB1', label: 'JOB1', kind: 'batch', lang: 'Batch' }, hop: 1, kind: 'step', label: 'EXEC' },
  ],
  downstream: [
    { entity: { id: 'f:cbl/DOWN1.cbl', label: 'DOWN1', kind: 'program', lang: 'COBOL' }, hop: 1, kind: 'call', label: 'CALL' },
    { entity: { id: 'res:DS1', label: 'DS1', kind: 'resource', lang: 'VSAM' }, hop: 1, kind: 'data', label: 'DATA' },
    { entity: { id: 'res:DS2', label: 'DS2', kind: 'resource', lang: 'VSAM' }, hop: 1, kind: 'write', label: 'WRITES' },
  ],
  edges: [
    { from: 'f:csd/UP1.csd', to: 'f:cbl/CENTER.cbl', kind: 'call', label: 'CALL' },
    { from: 'f:jcl/JOB1.jcl', to: 'f:cbl/CENTER.cbl', kind: 'call', label: 'JCL EXEC' },
    { from: 'flow:job.JOB1', to: 'f:cbl/CENTER.cbl', kind: 'step', label: 'EXEC' },
    { from: 'flow:job.JOB1', to: 'f:jcl/JOB1.jcl', kind: 'job', label: 'RUNS' },
    { from: 'f:csd/UP1.csd', to: 'res:DS1', kind: 'data', label: 'DATA' },
    { from: 'f:cbl/CENTER.cbl', to: 'f:cbl/DOWN1.cbl', kind: 'call', label: 'CALL' },
    { from: 'f:cbl/CENTER.cbl', to: 'res:DS1', kind: 'data', label: 'DATA' },
    { from: 'f:cbl/CENTER.cbl', to: 'res:DS2', kind: 'write', label: 'WRITES' },
  ],
};
const svg = R.renderNeighborhoodSvg(nb, { idPrefix: 'align' });
const paths = [...svg.matchAll(/<path class="zl-nb-edge[^"]*" d="([^"]+)" stroke="([^"]+)" marker-end="url\(#([^)]+)\)"><title>([^<]+)<\/title>/g)]
  .map((m) => ({ d: m[1], stroke: m[2], marker: m[3], title: m[4] }));

const sameCol = paths.find((p) => p.title.includes('RUNS'));
const skipCol = paths.find((p) => p.title.includes('UP1') && p.title.includes('DS1'));
const intoCenter = paths.filter((p) => p.title.endsWith('CENTER'));
const endYs = intoCenter.map((p) => {
  const m = p.d.match(/L\s+([\d.]+)\s+([\d.]+)$/);
  return m ? Number(m[2]) : null;
});
const hasHorizontalStubs = intoCenter.every((p) => {
  const m = p.d.match(/,\s*([\d.]+)\s+([\d.]+)\s+L\s+([\d.]+)\s+([\d.]+)$/);
  return Boolean(m && Number(m[2]) === Number(m[4]) && Number(m[3]) > Number(m[1]));
});

console.log(JSON.stringify({
  hasUserSpaceOnUse: svg.includes('markerUnits="userSpaceOnUse"'),
  hasCallMarker: svg.includes('id="align-arrow-call"'),
  hasDataMarker: svg.includes('id="align-arrow-data"'),
  hasWriteMarker: svg.includes('id="align-arrow-write"'),
  hasIncludeMarker: svg.includes('id="align-arrow-include"'),
  sameColVertical: Boolean(sameCol && /^M\s+([\d.]+)\s+[\d.]+\s+L\s+\1\s+[\d.]+$/.test(sameCol.d)),
  skipColTwoCurves: Boolean(skipCol && (skipCol.d.match(/\bC\b/g) || []).length === 2),
  uniqueCenterPorts: new Set(endYs.filter((v) => v !== null)).size,
  hasHorizontalStubs,
  writeMarkerMatched: paths.some((p) => p.title.includes('WRITES') && p.marker === 'align-arrow-write'),
}));
"""
    )

    assert out["hasUserSpaceOnUse"] is True
    assert out["hasCallMarker"] is True
    assert out["hasDataMarker"] is True
    assert out["hasWriteMarker"] is True
    assert out["hasIncludeMarker"] is True
    assert out["sameColVertical"] is True
    assert out["skipColTwoCurves"] is True
    assert out["uniqueCenterPorts"] == 3
    assert out["hasHorizontalStubs"] is True
    assert out["writeMarkerMatched"] is True
