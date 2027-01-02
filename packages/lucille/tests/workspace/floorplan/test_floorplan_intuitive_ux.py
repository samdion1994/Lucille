"""Tests for intuitive Floorplan shell UX and always-on code search entry points:
- Context helpers: ``hasCodeSearch()``, ``openCodeSearch()``, and guide/topbar SVG icons
- Persistent Global Top Bar (``#zl-global-topbar``) mounted above ``#zl-shell-main``
- Dynamic orientation breadcrumb + plain-English view purpose pills via ``90-router.js``
- Interactive ``?`` Workspace & Shortcuts Guide popover (``#zl-help-btn`` / ``#zl-help-popover``)
- Unconditional sidebar ``#zl-side-code-search-btn`` (even when ``code_viewer=False``)
- Grouped sidebar IA (``.zl-nav-section`` headers hidden in collapsed rail mode)
- ``Ctrl+K`` Command Palette -> Code Search bridge (empty & non-empty queries, 0-hit queries)
- Full Map ``#topbar`` always-on ``#zl-map-code-search-btn`` with ``#search`` pre-fill
- Home view ``#zl-home-code-search-btn`` and 3-card "Start Exploring" workflow strip
- Strict CSP sha256 compliance and zero inline event handlers.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
from html.parser import HTMLParser
from typing import Any

import pytest

from lucille.workspace.floorplan import page
from tests.workspace.floorplan._ui_helpers import (
    load_ui_files,
    load_ui_text,
    run_node_json,
)

_SAMPLE_GRAPH: dict[str, Any] = {
    "project": {"name": "CardDemo"},
    "meta": {},
    "nodes": [
        {"id": "area.billing", "label": "Billing", "summary": "Account billing"},
    ],
    "files": [
        {
            "p": "cbl/CBACT01C.cbl",
            "name": "CBACT01C",
            "l": "COBOL",
            "kind": "program",
            "d": "Read account master",
            "loc": 420,
        },
        {
            "p": "jcl/ACCTJOB.jcl",
            "name": "ACCTJOB",
            "l": "JCL",
            "kind": "job",
            "d": "Nightly account batch",
            "loc": 65,
        },
    ],
    "routes": [{"p": "CC00", "f": "cbl/COSGN00C.cbl", "d": "Main sign-on"}],
    "datasets": [
        {
            "name": "PROD.ACCT.DATA",
            "kind": "VSAM KSDS",
            "readers": ["cbl/CBACT01C.cbl"],
            "writers": ["jcl/ACCTJOB.jcl"],
        }
    ],
    "screens": [{"name": "COSGN00", "file": "bms/COSGN00.bms", "tags": ["BMS"]}],
    "links": [],
    "flows": [
        {
            "id": "job.ACCTJOB",
            "title": "ACCTJOB",
            "steps": [{"ref": "f:jcl/ACCTJOB.jcl"}],
        }
    ],
}

_OWNED_SHELL_REL_PATHS: tuple[str, ...] = (
    "95-shell/00-context.js",
    "95-shell/10-map-chrome.js",
    "95-shell/20-chrome.js",
    "95-shell/30-view-home.js",
    "95-shell/90-router.js",
    "95-shell/styles/20-shell-chrome.css",
    "95-shell/styles/30-views-shared.css",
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


_MINI_DOM_HARNESS = r"""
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
    this.offsetHeight = 40;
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
  get nextSibling() {
    if (!this.parentNode) return null;
    const i = this.parentNode.children.indexOf(this);
    return i >= 0 && i + 1 < this.parentNode.children.length
      ? this.parentNode.children[i + 1]
      : null;
  }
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
      const oldIdx = child.parentNode.children.indexOf(child);
      if (oldIdx >= 0) child.parentNode.children.splice(oldIdx, 1);
    }
    child.parentNode = this;
    this.children.push(child);
    return child;
  }
  insertBefore(newNode, refNode) {
    if (!refNode) return this.appendChild(newNode);
    if (newNode.parentNode) {
      const oldIdx = newNode.parentNode.children.indexOf(newNode);
      if (oldIdx >= 0) newNode.parentNode.children.splice(oldIdx, 1);
    }
    const idx = this.children.indexOf(refNode);
    newNode.parentNode = this;
    if (idx < 0) this.children.push(newNode);
    else this.children.splice(idx, 0, newNode);
    return newNode;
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
  getBoundingClientRect() { return { top: 44, bottom: 76, left: 200, right: 320, width: 120, height: 32 }; }
  get textContent() {
    if (this.children.length === 0) return this._text;
    return this._text + this.children.map((c) => c.textContent).join('');
  }
  set textContent(v) {
    this.children = [];
    this._text = String(v ?? '');
  }
  get innerHTML() {
    return this._rawHtml || this.textContent;
  }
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
      for (const fn of (cur.listeners.get(e.type) || [])) {
        fn(e);
      }
      if (e._stopped) break;
      cur = cur.parentNode;
    }
    return !e.defaultPrevented;
  }
  click() {
    this.dispatchEvent({ type: 'click', target: this });
  }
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
  querySelector(selector) {
    return this.querySelectorAll(selector)[0] || null;
  }
}

const VOID_TAGS = new Set(['IMG', 'INPUT', 'BR', 'HR', 'META', 'LINK', 'PATH', 'LINE', 'CIRCLE', 'RECT', 'POLYGON', 'POLYLINE', 'ELLIPSE']);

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
      if (tag === 'SVG') {
        // Skip internal SVG paths concisely
        const endSvg = html.indexOf('</svg>', tokenRe.lastIndex);
        if (endSvg >= 0) tokenRe.lastIndex = endSvg + 6;
      } else if (!m[4] && !VOID_TAGS.has(tag)) {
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
  // Handle :not(#id)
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
    dispatchClickOutside(target) {
      for (const fn of (docListeners.get('click') || [])) {
        fn({ type: 'click', target, preventDefault() {}, stopPropagation() {} });
      }
    },
  };
  doc.documentElement = new DomEl('HTML', doc);
  doc.head = new DomEl('HEAD', doc);
  doc.body = new DomEl('BODY', doc);
  doc.documentElement.appendChild(doc.head);
  doc.documentElement.appendChild(doc.body);
  doc.activeElement = doc.body;

  // Seed vendored map chrome matching assets/viewer.html
  doc.body.innerHTML = opts.initialBodyHtml || `
    <div id="stage">
      <div id="zoom"><button id="z-out"></button><button id="z-fit"></button><button id="z-in"></button></div>
      <div id="flowbar" hidden></div>
      <div id="ask"><form id="ask-form"><input id="ask-input"><span id="ask-engine"></span><button id="ask-send"></button></form></div>
      <div id="tooltip" hidden></div>
    </div>
    <header>
      <div class="hl"><div class="brand"><img class="mark" src="data:image/png;base64,AA==" alt="Lucille"></div></div>
      <div class="hc"><button class="btn" id="search-btn"><span class="st">Search</span></button></div>
      <div class="hr"><button class="btn icon" id="btn-panel"></button></div>
    </header>
    <aside id="panel"></aside>
    <div id="modal"></div>
    <div id="palette"><input id="search" value=""></div>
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
      info: (id) => ({ name: id }),
    },
    matchMedia: (q) => ({
      matches: Boolean(opts.narrow && q.includes('1024px')),
      addEventListener() {},
    }),
    requestAnimationFrame: (fn) => fn(),
    addEventListener(type, fn) {
      if (!winListeners.has(type)) winListeners.set(type, []);
      winListeners.get(type).push(fn);
    },
    fireKeydown(ev) {
      const e = {
        key: '',
        ctrlKey: false,
        metaKey: false,
        altKey: false,
        shiftKey: false,
        ...ev,
        preventDefault() { this.defaultPrevented = true; },
        stopPropagation() { this._stopped = true; },
        stopImmediatePropagation() { this._immStopped = true; },
      };
      for (const fn of (winListeners.get('keydown') || [])) {
        fn(e);
        if (e._immStopped) break;
      }
      return e;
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
  globalThis.MutationObserver = class { observe() {} disconnect() {} };
  globalThis.Event = class { constructor(type, init = {}) { this.type = type; Object.assign(this, init); } };

  return { win, doc };
}
"""


def test_shell_owned_files_have_strict_csp_compliance() -> None:
    """None of the modified shell JS/CSS files contain inline handlers, eval, or external URLs."""
    for rel in _OWNED_SHELL_REL_PATHS:
        src = load_ui_text(rel)
        assert not _INLINE_HANDLER_RE.search(src), f"inline handler in {rel}"
        assert "javascript:" not in src, f"javascript: URI in {rel}"
        assert "eval(" not in src, f"eval() in {rel}"
        assert "new Function" not in src, f"new Function in {rel}"
        assert not re.search(r"https?://", src), f"external URL in {rel}"
        assert "</script" not in src.lower(), f"</script in {rel}"


@pytest.mark.parametrize("cv_enabled", [False, True])
def test_rendered_page_bundles_always_on_search_chrome_with_valid_csp_hashes(
    cv_enabled: bool,
) -> None:
    """Both code_viewer=False and code_viewer=True render all persistent search triggers with valid CSP hashes."""
    html = page.render_page(_SAMPLE_GRAPH, code_viewer=cv_enabled)

    for marker in (
        "zl-global-topbar",
        "zl-topbar-code-search-form",
        "zl-topbar-code-search-input",
        "zl-side-code-search-btn",
        "zl-map-code-search-btn",
        "zl-help-btn",
        "zl-help-popover",
        "zl-home-code-search-btn",
        "zl-home-workflows",
        "zl-nav-section",
        "body.zl-shell-active > header:not(#zl-global-topbar)",
        "html.zl-side-collapsed .zl-nav-section",
    ):
        assert marker in html, f"missing {marker} when code_viewer={cv_enabled}"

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


def test_context_code_search_helpers_and_icons() -> None:
    """00-context.js exposes hasCodeSearch(), openCodeSearch(), and topbar/help SVG icons."""
    shell_ctx = load_ui_files("95-shell", ["00-context.js"])
    out = run_node_json(
        _MINI_DOM_HARNESS
        + f"\nmakeEnv({json.dumps(_SAMPLE_GRAPH)}, {{ codeViewer: false }});\n"
        + shell_ctx
        + r"""
const S = window.ZL_SHELL;
const calls = [];
const hasBefore = S.hasCodeSearch();
const fallbackOk = S.openCodeSearch('INIT');
const toastWhenMissing = window._lastToast;

window.ZL_OPEN_CODE_SEARCH = (q, opts) => calls.push({ q, opts });
const hasAfter = S.hasCodeSearch();
const openOk = S.openCodeSearch('CUST-ID', { lang: 'COBOL' });

console.log(JSON.stringify({
  hasBefore,
  fallbackOk,
  toastWhenMissing,
  hasAfter,
  openOk,
  calls,
  iconsPresent: ['help', 'keyboard', 'sparkles', 'home', 'sidebar'].every(
    (k) => typeof S.ICONS[k] === 'string' && S.ICONS[k].startsWith('<svg')
  ),
}));
"""
    )
    assert out["hasBefore"] is False
    assert out["fallbackOk"] is False
    assert "not available" in str(out["toastWhenMissing"])
    assert out["hasAfter"] is True
    assert out["openOk"] is True
    assert out["calls"] == [{"q": "CUST-ID", "opts": {"lang": "COBOL"}}]
    assert out["iconsPresent"] is True


def test_persistent_global_topbar_orientation_search_and_help_popover() -> None:
    """#zl-global-topbar sits above #zl-shell-main, updates view purpose pills, launches code search, and handles Esc on #zl-help-popover."""
    bundle = load_ui_files(
        "95-shell",
        [
            "00-context.js",
            "10-map-chrome.js",
            "20-chrome.js",
            "30-view-home.js",
            "90-router.js",
        ],
    )
    out = run_node_json(
        _MINI_DOM_HARNESS
        + f"\nconst {{ win, doc }} = makeEnv({json.dumps(_SAMPLE_GRAPH)}, {{ codeViewer: false, narrow: true }});\n"
        + """
const searchCalls = [];
win.ZL_OPEN_CODE_SEARCH = (q, opts) => searchCalls.push({ q, hasTrigger: Boolean(opts && opts.triggerEl) });
"""
        + bundle
        + r"""
const S = win.ZL_SHELL;
S.registerView('programs', () => { S.main.innerHTML = '<div class="zl-page">Programs Content</div>'; });
S.registerView('lineage', () => { S.main.innerHTML = '<div class="zl-page">Lineage Content</div>'; });
S.registerView('impact', () => { S.main.innerHTML = '<div class="zl-page">Impact Content</div>'; });

const topbar = doc.getElementById('zl-global-topbar');
const main = doc.getElementById('zl-shell-main');
const bodyKids = doc.body.children;
const topbarBeforeMain = bodyKids.indexOf(topbar) >= 0
  && bodyKids.indexOf(topbar) < bodyKids.indexOf(main)
  && !main.contains(topbar);

// Switching views updates breadcrumb title + plain-English purpose without losing topbar
S.setView('programs');
const progTitle = doc.getElementById('zl-topbar-view-title').textContent;
const progPurpose = doc.getElementById('zl-topbar-view-purpose').textContent;
const topbarVisibleOnPrograms = !topbar.hidden && doc.body.classList.contains('zl-shell-active');

S.setView('lineage');
const linTitle = doc.getElementById('zl-topbar-view-title').textContent;
const linPurpose = doc.getElementById('zl-topbar-view-purpose').textContent;

S.setView('impact');
const impTitle = doc.getElementById('zl-topbar-view-title').textContent;
const impPurpose = doc.getElementById('zl-topbar-view-purpose').textContent;

// Map view hides #zl-global-topbar; returning to shell view shows it again
S.setView('map');
const topbarHiddenOnMap = Boolean(topbar.hidden) && !doc.body.classList.contains('zl-shell-active');
S.setView('programs');
const topbarRestored = !topbar.hidden;

// Topbar code search submission with query and with empty input
const topInput = doc.getElementById('zl-topbar-code-search-input');
const topForm = doc.getElementById('zl-topbar-code-search-form');
topInput.value = '  EXEC CICS  ';
topForm.dispatchEvent({ type: 'submit' });
const clearedAfterSubmit = topInput.value === '';
topForm.dispatchEvent({ type: 'submit' });

// Collapsed sidebar expand button inside topbar
const wasCollapsed = doc.documentElement.classList.contains('zl-side-collapsed');
doc.getElementById('zl-topbar-sidebar-btn').click();
const expandedAfterTopbarBtn = !doc.documentElement.classList.contains('zl-side-collapsed');

// Help & Shortcuts popover toggle + Escape dismiss + focus restore
const helpBtn = doc.getElementById('zl-help-btn');
const helpPop = doc.getElementById('zl-help-popover');
const initiallyHidden = helpPop.hidden && helpBtn.getAttribute('aria-expanded') === 'false';
helpBtn.click();
const openedExpanded = !helpPop.hidden && helpBtn.getAttribute('aria-expanded') === 'true';
const guideText = helpPop.textContent;
win.fireKeydown({ key: 'Escape' });
const closedByEsc = helpPop.hidden
  && helpBtn.getAttribute('aria-expanded') === 'false'
  && doc.activeElement === helpBtn;

// '?' hotkey toggles guide when not in an input
doc.activeElement = doc.body;
win.fireKeydown({ key: '?' });
const openedByQuestionKey = !helpPop.hidden;
doc.getElementById('zl-help-try-code-search').click();
const closedAfterTryBtn = helpPop.hidden;

// Topbar Quick Jump and Full Map buttons
doc.getElementById('zl-topbar-jump-btn').click();
const cmdOpenedFromTopbar = !doc.getElementById('zl-cmd-palette').hidden;
S.closeCmdPalette(false);
doc.getElementById('zl-topbar-home-btn').click();
const wentHome = S.getCurrentView() === 'home';
doc.getElementById('zl-topbar-map-btn').click();
const wentMap = S.getCurrentView() === 'map';

console.log(JSON.stringify({
  topbarBeforeMain,
  progTitle,
  progPurpose,
  topbarVisibleOnPrograms,
  linTitle,
  linPurpose,
  impTitle,
  impPurpose,
  topbarHiddenOnMap,
  topbarRestored,
  clearedAfterSubmit,
  searchCalls,
  wasCollapsed,
  expandedAfterTopbarBtn,
  initiallyHidden,
  openedExpanded,
  guideText,
  closedByEsc,
  openedByQuestionKey,
  closedAfterTryBtn,
  cmdOpenedFromTopbar,
  wentHome,
  wentMap,
}));
"""
    )
    assert out["topbarBeforeMain"] is True
    assert out["topbarVisibleOnPrograms"] is True
    assert out["progTitle"] == "Programs"
    assert "COBOL" in out["progPurpose"]
    assert out["linTitle"] == "Data Lineage"
    assert "flow" in out["linPurpose"].lower()
    assert out["impTitle"] == "Impact"
    assert "blast radius" in out["impPurpose"].lower()
    assert out["topbarHiddenOnMap"] is True
    assert out["topbarRestored"] is True
    assert out["clearedAfterSubmit"] is True
    assert out["searchCalls"][0] == {"q": "EXEC CICS", "hasTrigger": True}
    assert out["searchCalls"][1] == {"q": "", "hasTrigger": True}
    assert out["wasCollapsed"] is True
    assert out["expandedAfterTopbarBtn"] is True
    assert out["initiallyHidden"] is True
    assert out["openedExpanded"] is True
    for expected_phrase in ("Ctrl+Shift+F", "Ctrl+K", "HLASM", "Data Lineage"):
        assert expected_phrase in out["guideText"]
    assert out["closedByEsc"] is True
    assert out["openedByQuestionKey"] is True
    assert out["closedAfterTryBtn"] is True
    assert out["searchCalls"][2] == {"q": "", "hasTrigger": True}
    assert out["cmdOpenedFromTopbar"] is True
    assert out["wentHome"] is True
    assert out["wentMap"] is True


def test_sidebar_always_on_code_search_grouped_ia_and_ctrl_k_bridge_when_code_viewer_off() -> (
    None
):
    """Even with codeViewer=false, sidebar #zl-side-code-search-btn works, nav is grouped, and Ctrl+K bridges to code search."""
    bundle = load_ui_files(
        "95-shell",
        [
            "00-context.js",
            "10-map-chrome.js",
            "20-chrome.js",
            "30-view-home.js",
            "90-router.js",
        ],
    )
    out = run_node_json(
        _MINI_DOM_HARNESS
        + f"\nconst {{ win, doc }} = makeEnv({json.dumps(_SAMPLE_GRAPH)}, {{ codeViewer: false }});\n"
        + """
const searchCalls = [];
let csModalOpen = false;
const csKeyEvents = [];
win.ZL_OPEN_CODE_SEARCH = (q) => { searchCalls.push(q); csModalOpen = true; };
win.ZL_CODE_SEARCH = {
  isOpen: () => csModalOpen,
  close: () => { csModalOpen = false; },
  handleKeydown: (e) => {
    csKeyEvents.push(e.key);
    if (csModalOpen && e.key === 'Escape') {
      csModalOpen = false;
      return true;
    }
    if ((e.ctrlKey || e.metaKey) && e.shiftKey && String(e.key).toLowerCase() === 'f') {
      csModalOpen = true;
      return true;
    }
    return false;
  },
};
"""
        + bundle
        + r"""
const S = win.ZL_SHELL;

// 1. Sidebar code search button present and active when codeViewer=false
const sideCodeBtn = doc.getElementById('zl-side-code-search-btn');
const hasSideBtn = Boolean(sideCodeBtn);
sideCodeBtn.click();
const afterSideClick = searchCalls.slice();
csModalOpen = false;

// 2. Grouped sidebar sections & preserved nav views
const sections = doc.querySelectorAll('#zl-sidebar .zl-nav-section').map((el) => el.textContent.trim());
const navViews = doc.querySelectorAll('#zl-sidebar .zl-nav-item').map((el) => el.dataset.view);

// 3. Ctrl+K empty query shows "Search across all source code…" bridge item
S.openCmdPalette();
const cmdInput = doc.getElementById('zl-cmd-input');
const cmdResults = doc.getElementById('zl-cmd-results');
const emptyBridgeEl = cmdResults.querySelector('[data-cmd-code-bridge]');
const emptyBridgeText = emptyBridgeEl ? emptyBridgeEl.textContent : '';
emptyBridgeEl.click();
const palClosedOnEmptyBridge = doc.getElementById('zl-cmd-palette').hidden;

// 4. Ctrl+K non-empty query with 0 entity matches auto-selects code search bridge & Enter launches it
csModalOpen = false;
S.openCmdPalette();
cmdInput.value = 'WS-UNMATCHED-SQLCODE-99';
cmdInput.dispatchEvent({ type: 'input' });
const zeroHitBridgeText = cmdResults.textContent;
cmdInput.dispatchEvent({ type: 'keydown', key: 'Enter' });
const palClosedOnZeroHitEnter = doc.getElementById('zl-cmd-palette').hidden;

// 5. Ctrl+K non-empty query WITH entity matches appends bridge item at bottom
csModalOpen = false;
S.openCmdPalette();
cmdInput.value = 'CBACT01C';
cmdInput.dispatchEvent({ type: 'input' });
const itemsWithHit = cmdResults.querySelectorAll('.zl-cmd-item');
const firstIsEntity = itemsWithHit[0].textContent.includes('CBACT01C')
  && !itemsWithHit[0].hasAttribute('data-cmd-code-bridge');
const lastIsBridge = itemsWithHit[itemsWithHit.length - 1].hasAttribute('data-cmd-code-bridge')
  && itemsWithHit[itemsWithHit.length - 1].textContent.includes('Search all source code for “CBACT01C”');
itemsWithHit[itemsWithHit.length - 1].click();

// 6. Escape when ZL_CODE_SEARCH is open is routed to ZL_CODE_SEARCH even when codeViewer=false
csModalOpen = true;
win.fireKeydown({ key: 'Escape' });
const escClosedSearchModal = !csModalOpen;

console.log(JSON.stringify({
  hasSideBtn,
  afterSideClick,
  sections,
  navViews,
  emptyBridgeText,
  palClosedOnEmptyBridge,
  zeroHitBridgeText,
  palClosedOnZeroHitEnter,
  firstIsEntity,
  lastIsBridge,
  searchCalls,
  escClosedSearchModal,
  csKeyEvents,
}));
"""
    )
    assert out["hasSideBtn"] is True
    assert out["afterSideClick"] == [""]
    assert out["sections"] == [
        "Overview",
        "Code & Data",
        "Flows & Runtime",
        "Workspace",
    ]
    assert out["navViews"] == [
        "metrics",
        "domains",
        "programs",
        "resources",
        "lineage",
        "crud",
        "impact",
        "connections",
        "screens",
        "transaction",
        "batch",
        "status",
    ]
    assert "Search across all source code" in out["emptyBridgeText"]
    assert "Code Search · Ctrl+Shift+F" in out["emptyBridgeText"]
    assert out["palClosedOnEmptyBridge"] is True
    assert (
        "Search all source code for “WS-UNMATCHED-SQLCODE-99”"
        in out["zeroHitBridgeText"]
    )
    assert out["palClosedOnZeroHitEnter"] is True
    assert out["firstIsEntity"] is True
    assert out["lastIsBridge"] is True
    assert out["searchCalls"] == ["", "", "WS-UNMATCHED-SQLCODE-99", "CBACT01C"]
    assert out["escClosedSearchModal"] is True
    assert "Escape" in out["csKeyEvents"]


def test_full_map_topbar_search_code_button_and_prefill() -> None:
    """Full Map #topbar gets #zl-map-code-search-btn next to search and pre-fills from #search."""
    map_bundle = load_ui_files("95-shell", ["00-context.js", "10-map-chrome.js"])
    out = run_node_json(
        _MINI_DOM_HARNESS
        + f"\nconst {{ win, doc }} = makeEnv({json.dumps(_SAMPLE_GRAPH)}, {{ codeViewer: false }});\n"
        + """
const mapCalls = [];
win.ZL_OPEN_CODE_SEARCH = (q) => mapCalls.push(q);
"""
        + map_bundle
        + r"""
const topbar = doc.getElementById('topbar');
const mapBtn = doc.getElementById('zl-map-code-search-btn');
const insideTopbar = Boolean(topbar && mapBtn && topbar.contains(mapBtn));
const btnTitle = mapBtn ? mapBtn.getAttribute('title') : '';
const btnLabel = mapBtn ? mapBtn.textContent : '';

// Click with empty #search
mapBtn.click();

// Click with non-empty #search pre-fills query and closes #palette
const searchEl = doc.getElementById('search');
const paletteEl = doc.getElementById('palette');
paletteEl.classList.add('open');
searchEl.value = '  PROD.ACCT.DATA  ';
mapBtn.click();
const paletteClosed = !paletteEl.classList.contains('open');

console.log(JSON.stringify({
  insideTopbar,
  btnTitle,
  btnLabel,
  mapCalls,
  paletteClosed,
}));
"""
    )
    assert out["insideTopbar"] is True
    assert "Ctrl+Shift+F" in out["btnTitle"]
    assert "Search code" in out["btnLabel"]
    assert out["mapCalls"] == ["", "PROD.ACCT.DATA"]
    assert out["paletteClosed"] is True


@pytest.mark.parametrize("live_server", [False, True])
def test_home_view_code_search_cta_and_start_exploring_workflow_cards(
    live_server: bool,
) -> None:
    """Home view renders Search Source Code CTA + 3-card Start Exploring strip in both static and live modes."""
    bundle = load_ui_files(
        "95-shell",
        [
            "00-context.js",
            "10-map-chrome.js",
            "20-chrome.js",
            "30-view-home.js",
            "90-router.js",
        ],
    )
    srv_json = json.dumps(
        {"token": "tok-1", "cli": True, "engine": "claude"} if live_server else None
    )
    out = run_node_json(
        _MINI_DOM_HARNESS
        + f"\nconst {{ win, doc }} = makeEnv({json.dumps(_SAMPLE_GRAPH)}, {{ codeViewer: false, server: {srv_json}, exported: {json.dumps(not live_server)} }});\n"
        + """
const homeSearchCalls = [];
win.ZL_OPEN_CODE_SEARCH = (q) => homeSearchCalls.push(q);
"""
        + bundle
        + r"""
const S = win.ZL_SHELL;
const visitedViews = [];
S.registerView('programs', () => visitedViews.push('programs'));
S.registerView('lineage', () => visitedViews.push('lineage'));

S.setView('home');
const codeBtn = doc.getElementById('zl-home-code-search-btn');
const jumpBtn = doc.getElementById('zl-home-quick-jump-btn');
const wfCards = doc.querySelectorAll('#zl-home-workflows .zl-home-wf-card');
const wfTargets = wfCards.map((c) => c.dataset.homeView);
const wfTitles = wfCards.map((c) => c.querySelector('.zl-home-wf-title')?.textContent || '');

const homeInput = doc.getElementById('zl-home-ask-input');
homeInput.value = 'CBACT01C';
codeBtn.click();

jumpBtn.click();
const jumpOpenedPalette = !doc.getElementById('zl-cmd-palette').hidden;
S.closeCmdPalette(false);

// Click each workflow card (re-entering home between clicks)
for (const viewTarget of ['programs', 'lineage', 'map']) {
  S.setView('home');
  const card = doc.querySelector(`#zl-home-workflows .zl-home-wf-card[data-home-view="${viewTarget}"]`);
  card.click();
  if (viewTarget === 'map' && S.getCurrentView() === 'map') visitedViews.push('map');
}

console.log(JSON.stringify({
  hasCodeBtn: Boolean(codeBtn),
  wfTargets,
  wfTitles,
  homeSearchCalls,
  jumpOpenedPalette,
  visitedViews,
}));
"""
    )
    assert out["hasCodeBtn"] is True
    assert out["wfTargets"] == ["programs", "lineage", "map"]
    assert out["wfTitles"] == [
        "Explore Programs & Source",
        "Trace Data Lineage & Impact",
        "Walk Interactive Flows & Map",
    ]
    assert out["homeSearchCalls"] == ["" if live_server else "CBACT01C"]
    assert out["jumpOpenedPalette"] is True
    assert out["visitedViews"] == ["programs", "lineage", "map"]
