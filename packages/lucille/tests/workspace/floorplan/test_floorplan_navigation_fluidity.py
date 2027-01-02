"""Regression tests for floorplan navigation fluidity, transitions, state
persistence, pointer drag/inertia, compound hashes, and reduced-motion rules."""

from __future__ import annotations

import re

from lucille.workspace.floorplan import page
from tests.workspace.floorplan._ui_helpers import (
    load_ui_files,
    load_ui_text,
    run_node,
)

VIEWER_JS_DIR = page.ASSETS / "viewer" / "js"
VIEWER_CSS_DIR = page.ASSETS / "viewer" / "styles"

# Shared minimal DOM harness used by Node behavioral tests for 95-shell modules.
_SHELL_DOM_HARNESS = r"""
const assert = require('assert');

function makeClassList() {
  const set = new Set();
  return {
    add(...cs) { cs.forEach((c) => c && set.add(c)); },
    remove(...cs) { cs.forEach((c) => set.delete(c)); },
    contains(c) { return set.has(c); },
    toggle(c, force) {
      if (force === undefined) {
        if (set.has(c)) { set.delete(c); return false; }
        set.add(c);
        return true;
      }
      if (force) set.add(c);
      else set.delete(c);
      return Boolean(force);
    },
    toArray() { return [...set]; },
  };
}

function makeStyle() {
  const s = {};
  Object.defineProperties(s, {
    setProperty: { value(k, v) { this[k] = String(v); }, enumerable: false },
    removeProperty: { value(k) { delete this[k]; }, enumerable: false },
    getPropertyValue: { value(k) { return this[k] || ''; }, enumerable: false },
  });
  return s;
}

function makeEl(tag, id = '') {
  const attrs = new Map();
  const listeners = new Map();
  let innerHtmlValue = '';
  let textValue = '';
  const el = {
    tagName: String(tag || 'DIV').toUpperCase(),
    id,
    className: '',
    classList: makeClassList(),
    dataset: {},
    style: makeStyle(),
    hidden: false,
    disabled: false,
    tabIndex: 0,
    value: '',
    isConnected: true,
    offsetParent: {},
    offsetTop: 10,
    offsetHeight: 36,
    clientWidth: 1000,
    clientHeight: 700,
    scrollHeight: 1200,
    scrollTop: 0,
    scrollLeft: 0,
    children: [],
    parentNode: null,
    innerHTMLWrites: 0,
    scrollToCalls: [],
    focusCalls: 0,
    setAttribute(k, v) {
      attrs.set(k, String(v));
      if (k === 'id') this.id = String(v);
      if (k === 'class') {
        this.className = String(v);
        String(v).split(/\s+/).filter(Boolean).forEach((c) => this.classList.add(c));
      }
      if (k === 'tabindex') this.tabIndex = Number(v);
      if (k === 'hidden') this.hidden = true;
      if (k === 'disabled') this.disabled = true;
    },
    getAttribute(k) { return attrs.has(k) ? attrs.get(k) : null; },
    removeAttribute(k) {
      attrs.delete(k);
      if (k === 'hidden') this.hidden = false;
      if (k === 'disabled') this.disabled = false;
    },
    addEventListener(ev, fn) {
      if (!listeners.has(ev)) listeners.set(ev, []);
      listeners.get(ev).push(fn);
    },
    removeEventListener(ev, fn) {
      const list = listeners.get(ev) || [];
      listeners.set(ev, list.filter((f) => f !== fn));
    },
    dispatchEvent(ev) {
      const e = ev && typeof ev === 'object' ? ev : { type: String(ev) };
      e.target = e.target || this;
      e.currentTarget = this;
      e.defaultPrevented = Boolean(e.defaultPrevented);
      e.preventDefault = e.preventDefault || (() => { e.defaultPrevented = true; });
      e.stopPropagation = e.stopPropagation || (() => { e._stopped = true; });
      e.stopImmediatePropagation = e.stopImmediatePropagation || (() => { e._immStopped = true; });
      for (const fn of [...(listeners.get(e.type) || [])]) {
        if (e._immStopped) break;
        fn(e);
      }
      return !e.defaultPrevented;
    },
    click() { return this.dispatchEvent({ type: 'click', target: this }); },
    appendChild(child) {
      if (!child) return child;
      if (child.tagName === '#DOCUMENT-FRAGMENT') {
        for (const c of [...child.children]) this.appendChild(c);
        child.children = [];
        return child;
      }
      if (child.parentNode && child.parentNode !== this) {
        child.parentNode.removeChild?.(child);
      }
      child.parentNode = this;
      this.children.push(child);
      return child;
    },
    insertBefore(child, refNode) {
      if (!child) return child;
      if (child.parentNode) child.parentNode.removeChild?.(child);
      child.parentNode = this;
      const idx = refNode ? this.children.indexOf(refNode) : -1;
      if (idx >= 0) this.children.splice(idx, 0, child);
      else this.children.push(child);
      return child;
    },
    removeChild(child) {
      const idx = this.children.indexOf(child);
      if (idx >= 0) this.children.splice(idx, 1);
      if (child) child.parentNode = null;
      return child;
    },
    remove() {
      if (this.parentNode) this.parentNode.removeChild?.(this);
    },
    replaceWith(node) {
      if (!this.parentNode) return;
      const idx = this.parentNode.children.indexOf(this);
      if (idx >= 0) {
        node.parentNode = this.parentNode;
        this.parentNode.children.splice(idx, 1, node);
      }
    },
    insertAdjacentHTML(_pos, html) {
      const str = String(html ?? '');
      innerHtmlValue += str;
      parseSimpleMarkup(str, this);
    },
    contains(node) {
      if (!node) return false;
      if (node === this) return true;
      return this.children.some((c) => c === node || (c.contains && c.contains(node)));
    },
    closest(sel) {
      let cur = this;
      while (cur) {
        if (matchesSel(cur, sel)) return cur;
        cur = cur.parentNode;
      }
      return null;
    },
    querySelector(sel) { return this.querySelectorAll(sel)[0] || null; },
    querySelectorAll(sel) {
      const out = [];
      const walk = (n) => {
        for (const c of n.children || []) {
          if (matchesSel(c, sel)) out.push(c);
          walk(c);
        }
      };
      walk(this);
      return out;
    },
    focus() {
      this.focusCalls += 1;
      globalThis.document.activeElement = this;
    },
    blur() {
      if (globalThis.document.activeElement === this) {
        globalThis.document.activeElement = globalThis.document.body;
      }
    },
    select() {},
    setSelectionRange() {},
    scrollIntoView() {},
    scrollTo(arg) {
      this.scrollToCalls.push(arg);
      if (arg && typeof arg === 'object' && typeof arg.top === 'number') {
        this.scrollTop = arg.top;
      } else if (typeof arg === 'number') {
        this.scrollTop = arg;
      }
    },
    getBoundingClientRect() { return { width: 680, height: 600, top: 40, left: 0, bottom: 640, right: 680 }; },
    get childNodes() { return this.children; },
    get parentElement() { return this.parentNode; },
    get nextSibling() {
      if (!this.parentNode) return null;
      const idx = this.parentNode.children.indexOf(this);
      return idx >= 0 && idx + 1 < this.parentNode.children.length ? this.parentNode.children[idx + 1] : null;
    },
    get firstElementChild() { return this.children[0] || null; },
    get offsetWidth() { return 100; },
    get textContent() { return textValue; },
    set textContent(v) { textValue = String(v ?? ''); },
    get innerHTML() { return innerHtmlValue; },
    set innerHTML(v) {
      this.innerHTMLWrites += 1;
      innerHtmlValue = String(v ?? '');
      this.children = [];
      parseSimpleMarkup(innerHtmlValue, this);
    },
  };
  return el;
}

function matchesSel(el, sel) {
  return String(sel).split(',').map((s) => s.trim()).filter(Boolean).some((part) => {
    const segs = part.split(/\s+/).filter(Boolean);
    const matchesSimple = (node, simple) => {
      if (!node || !node.tagName) return false;
      const notMatches = [...simple.matchAll(/:not\(([^)]+)\)/g)].map((m) => m[1]);
      const cleaned = simple.replace(/:not\([^)]+\)/g, '');
      for (const neg of notMatches) {
        if (matchesSimple(node, neg)) return false;
      }
      const tokens = cleaned.match(/#[-\w]+|\.[-\w]+|\[[^\]]+\]|[a-zA-Z][-\w]*/g) || [];
      if (!tokens.length) return false;
      return tokens.every((tok) => {
        if (tok.startsWith('#')) return node.id === tok.slice(1);
        if (tok.startsWith('.')) {
          const cls = tok.slice(1);
          return node.classList.contains(cls) || String(node.className || '').split(/\s+/).includes(cls);
        }
        if (tok.startsWith('[')) {
          const inner = tok.slice(1, -1);
          const eq = inner.indexOf('=');
          if (eq < 0) {
            if (inner === 'disabled') return Boolean(node.disabled);
            if (inner === 'hidden') return Boolean(node.hidden);
            return node.getAttribute(inner) !== null || (inner.startsWith('data-') && inner.slice(5) in node.dataset);
          }
          const k = inner.slice(0, eq).trim();
          const want = inner.slice(eq + 1).trim().replace(/^["']|["']$/g, '');
          if (k.startsWith('data-')) {
            const camel = k.slice(5).replace(/-([a-z])/g, (_, ch) => ch.toUpperCase());
            return String(node.dataset[camel] ?? node.getAttribute(k) ?? '') === want;
          }
          return String(node.getAttribute(k) ?? '') === want;
        }
        return node.tagName === tok.toUpperCase();
      });
    };
    if (!matchesSimple(el, segs[segs.length - 1])) return false;
    let cur = el.parentNode;
    for (let i = segs.length - 2; i >= 0; i -= 1) {
      while (cur && !matchesSimple(cur, segs[i])) cur = cur.parentNode;
      if (!cur) return false;
      cur = cur.parentNode;
    }
    return true;
  });
}

const _VOID_TAGS = new Set([
  'INPUT', 'IMG', 'BR', 'HR', 'META', 'LINK', 'PATH', 'CIRCLE', 'RECT', 'LINE', 'POLYLINE', 'POLYGON',
]);

function parseSimpleMarkup(html, parent) {
  // Lightweight stack-based tag parser supporting nesting for shell views, tables, modals & drawers.
  const tokRe = /<(\/?)([a-zA-Z][a-zA-Z0-9]*)\b([^>]*)>|([^<]+)/g;
  const stack = [parent];
  let m;
  while ((m = tokRe.exec(html)) !== null) {
    if (m[4] !== undefined) {
      const top = stack[stack.length - 1];
      if (top && top !== parent) {
        top.textContent = (top.textContent || '') + m[4];
      }
      continue;
    }
    const isClose = m[1] === '/';
    const tag = m[2].toUpperCase();
    const rawAttrs = m[3] || '';
    if (isClose) {
      for (let i = stack.length - 1; i > 0; i -= 1) {
        if (stack[i].tagName === tag) {
          stack.length = i;
          break;
        }
      }
      continue;
    }
    const selfClose = rawAttrs.trim().endsWith('/') || _VOID_TAGS.has(tag);
    const child = makeEl(tag);
    const attrRe = /([a-zA-Z0-9_-]+)(?:="([^"]*)")?/g;
    let am;
    while ((am = attrRe.exec(rawAttrs)) !== null) {
      const k = am[1];
      if (k === '/') continue;
      const val = am[2] !== undefined ? am[2] : '';
      child.setAttribute(k, val);
      if (k === 'value') child.value = val;
      if (k === 'hidden') child.hidden = true;
      if (k === 'disabled') child.disabled = true;
      if (k.startsWith('data-')) {
        const camel = k.slice(5).replace(/-([a-z])/g, (_, ch) => ch.toUpperCase());
        child.dataset[camel] = val;
      }
    }
    stack[stack.length - 1].appendChild(child);
    if (!selfClose) stack.push(child);
  }
}

function createShellEnv(opts = {}) {
  const winListeners = new Map();
  const docListeners = new Map();
  const head = makeEl('head');
  const body = makeEl('body');
  const stage = makeEl('div', 'stage');
  stage.clientWidth = 1000;
  stage.clientHeight = 700;
  body.appendChild(stage);
  const byId = (root, id) => {
    if (root.id === id) return root;
    for (const c of root.children || []) {
      const hit = byId(c, id);
      if (hit) return hit;
    }
    return null;
  };
  let reducedMotion = Boolean(opts.reducedMotion);
  let mobileMatch = Boolean(opts.mobile);
  let narrowMatch = Boolean(opts.narrow ?? opts.mobile);
  let userViewport = Boolean(opts.userViewport);
  const baseUrl = opts.baseUrl || 'http://127.0.0.1:4378/';
  const historyStack = [{ state: null, hash: opts.initialHash || '' }];
  let histIdx = 0;

  const locationObj = {
    protocol: opts.protocol || 'http:',
    pathname: '/',
    search: '',
    get hash() { return historyStack[histIdx].hash; },
    set hash(v) {
      const next = String(v || '');
      historyStack.splice(histIdx + 1);
      historyStack.push({ state: null, hash: next.startsWith('#') ? next : (next ? '#' + next : '') });
      histIdx = historyStack.length - 1;
    },
    get href() { return baseUrl + (historyStack[histIdx].hash || ''); },
    set href(v) {
      const s = String(v || '');
      const idx = s.indexOf('#');
      if (idx >= 0) this.hash = s.slice(idx);
    },
    reload() {},
  };

  const historyObj = {
    get state() { return historyStack[histIdx].state; },
    pushState(st, _title, url) {
      historyStack.splice(histIdx + 1);
      historyStack.push({ state: st, hash: String(url || '') });
      histIdx = historyStack.length - 1;
    },
    replaceState(st, _title, url) {
      historyStack[histIdx] = { state: st, hash: String(url || '') };
    },
    back() {
      if (histIdx > 0) {
        histIdx -= 1;
        dispatchWin('popstate', { type: 'popstate', state: historyStack[histIdx].state });
      }
    },
    forward() {
      if (histIdx + 1 < historyStack.length) {
        histIdx += 1;
        dispatchWin('popstate', { type: 'popstate', state: historyStack[histIdx].state });
      }
    },
    stack: historyStack,
  };

  function dispatchWin(ev, payload) {
    const e = payload && typeof payload === 'object' ? payload : { type: ev };
    e.type = e.type || ev;
    e.defaultPrevented = Boolean(e.defaultPrevented);
    e.preventDefault = e.preventDefault || (() => { e.defaultPrevented = true; });
    e.stopPropagation = e.stopPropagation || (() => { e._stopped = true; });
    e.stopImmediatePropagation = e.stopImmediatePropagation || (() => { e._immStopped = true; });
    for (const fn of [...(winListeners.get(ev) || [])]) {
      if (e._immStopped) break;
      fn(e);
    }
    return e;
  }

  let fitCalls = 0;
  let rafSeq = 0;
  const rafQueue = [];
  const storageMap = opts.storage instanceof Map ? opts.storage : new Map(Object.entries(opts.storage || {}));
  const localStorageObj = {
    getItem: (k) => (storageMap.has(String(k)) ? storageMap.get(String(k)) : null),
    setItem: (k, v) => { storageMap.set(String(k), String(v)); },
    removeItem: (k) => { storageMap.delete(String(k)); },
    clear: () => { storageMap.clear(); },
  };
  const resizeObservers = [];
  class MockResizeObserver {
    constructor(cb) { this.cb = cb; this.targets = []; resizeObservers.push(this); }
    observe(target) { this.targets.push(target); }
    unobserve(target) { this.targets = this.targets.filter((t) => t !== target); }
    disconnect() { this.targets = []; }
  }
  const mutationObservers = [];
  class MockMutationObserver {
    constructor(cb) { this.cb = cb; this.target = null; mutationObservers.push(this); }
    observe(target, o) { this.target = target; this.opts = o; }
    disconnect() { this.target = null; }
  }

  const execCommandCalls = [];
  let execCommandReturn = true;

  globalThis.HTMLElement = Object;
  globalThis.ResizeObserver = MockResizeObserver;
  globalThis.MutationObserver = MockMutationObserver;
  globalThis.Event = class Event {
    constructor(type, o) { this.type = type; this.bubbles = Boolean(o?.bubbles); }
  };
  globalThis.requestAnimationFrame = (fn) => {
    const id = ++rafSeq;
    rafQueue.push({ id, fn });
    return id;
  };
  globalThis.cancelAnimationFrame = (id) => {
    const idx = rafQueue.findIndex((item) => item.id === id);
    if (idx >= 0) rafQueue.splice(idx, 1);
  };
  globalThis.location = locationObj;
  globalThis.history = historyObj;
  globalThis.localStorage = localStorageObj;
  globalThis.document = {
    head,
    body,
    documentElement: makeEl('html'),
    activeElement: body,
    createElement: (tag) => makeEl(tag),
    createDocumentFragment: () => makeEl('#document-fragment'),
    getElementById: (id) => byId(body, id) || byId(head, id),
    querySelector: (sel) => body.querySelector(sel),
    querySelectorAll: (sel) => body.querySelectorAll(sel),
    addEventListener(ev, fn) {
      if (!docListeners.has(ev)) docListeners.set(ev, []);
      docListeners.get(ev).push(fn);
    },
    removeEventListener(ev, fn) {
      const list = docListeners.get(ev) || [];
      docListeners.set(ev, list.filter((f) => f !== fn));
    },
    execCommand(cmd) {
      execCommandCalls.push(cmd);
      return execCommandReturn;
    },
  };
  const scListeners = new Map();
  globalThis.window = {
    location: locationObj,
    history: historyObj,
    localStorage: localStorageObj,
    innerWidth: opts.innerWidth || (mobileMatch ? 390 : 1280),
    innerHeight: opts.innerHeight || 800,
    FLOORPLAN_FEATURES: { codeViewer: Boolean(opts.codeViewer) },
    FLOORPLAN_SERVER: opts.server !== undefined ? opts.server : undefined,
    Floorplan: {
      graph: opts.graph || {
        project: { name: 'DemoApp' },
        files: [
          { p: 'cbl/PAYROLL.cbl', name: 'PAYROLL', l: 'cobol', d: 'Payroll main', loc: 120 },
          { p: 'cbl/CALCTAX.cbl', name: 'CALCTAX', l: 'cobol', d: 'Tax calc', loc: 80 },
        ],
        nodes: [{ id: 'area.billing', label: 'Billing', summary: 'Billing workflows' }],
        links: [],
        routes: [],
        flows: [],
        datasets: [],
        screens: [],
      },
      h: (s) => String(s ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;'),
      hk: (s) => String(s ?? '').replace(/"/g, '&quot;'),
      exists: () => true,
      children: () => [],
      fit: () => { fitCalls += 1; },
      go: () => {},
      reveal: () => {},
      startFlow: () => {},
      stopFlow: () => {},
      hasUserViewport: () => userViewport,
      getShareUrl: opts.getShareUrl || (() => `${baseUrl}#view=map`),
      toast: () => {},
      closeMenus: () => {},
      editorUrl: (p, ln) => `vscode://file/repo/${p}:${ln || 1}`,
      store: { get: (_k, d) => d, set: () => {} },
      on(ev, fn) {
        if (!scListeners.has(ev)) scListeners.set(ev, []);
        scListeners.get(ev).push(fn);
      },
      emit(ev, data) {
        for (const fn of scListeners.get(ev) || []) fn(data);
      },
      addPanelSection: () => {},
      state: { container: 'root', chipEls: new Map() },
    },
    matchMedia: (q) => ({
      matches: q.includes('prefers-reduced-motion')
        ? reducedMotion
        : q.includes('max-width: 640px')
          ? mobileMatch
          : q.includes('max-width: 1024px')
            ? narrowMatch
            : false,
      addEventListener: () => {},
    }),
    addEventListener(ev, fn) {
      if (!winListeners.has(ev)) winListeners.set(ev, []);
      winListeners.get(ev).push(fn);
    },
    removeEventListener(ev, fn) {
      const list = winListeners.get(ev) || [];
      winListeners.set(ev, list.filter((f) => f !== fn));
    },
  };

  return {
    head,
    body,
    historyObj,
    locationObj,
    storageMap,
    resizeObservers,
    mutationObservers,
    execCommandCalls,
    setExecCommandReturn: (v) => { execCommandReturn = Boolean(v); },
    dispatchWin,
    stepRaf() {
      const batch = rafQueue.splice(0, rafQueue.length);
      for (const item of batch) {
        if (typeof item.fn === 'function') item.fn(performance.now());
      }
      return batch.length;
    },
    flushRaf() {
      let guard = 0;
      while (rafQueue.length && guard < 100) {
        guard += 1;
        const item = rafQueue.shift();
        if (typeof item.fn === 'function') item.fn(performance.now());
      }
    },
    pendingRafCount: () => rafQueue.length,
    getFitCalls: () => fitCalls,
    setUserViewport: (v) => { userViewport = Boolean(v); },
    setReducedMotion: (v) => { reducedMotion = Boolean(v); },
    setMobile: (v) => { mobileMatch = Boolean(v); narrowMatch = Boolean(v); },
  };
}
"""


def test_shell_router_fluidity_in_node() -> None:
    """Behavioral Node tests for 00-context.js, 20-chrome.js, and 90-router.js."""
    bundle = load_ui_files(
        "95-shell",
        ["00-context.js", "20-chrome.js", "90-router.js"],
        include_shared=True,
    )
    script = (
        _SHELL_DOM_HARNESS
        + """
const env = createShellEnv({ codeViewer: true });
"""
        + bundle
        + r"""
const S = window.ZL_SHELL;
assert(S && S.main && S.sidebar, 'Shell context and chrome must initialize');

// 1. aria-live route announcer exists with polite semantics
const announcer = document.getElementById('zl-route-announcer');
assert(announcer, '#zl-route-announcer must be mounted');
assert.strictEqual(announcer.getAttribute('role'), 'status');
assert.strictEqual(announcer.getAttribute('aria-live'), 'polite');
assert.strictEqual(S.main.tabIndex, -1);

// 2. renderBreadcrumb builds accessible CSP-safe nav
let crumbClicked = 0;
const nav = S.renderBreadcrumb([
  { label: 'Programs', onClick: () => { crumbClicked += 1; } },
  { label: 'PAYROLL', onClick: () => { crumbClicked += 10; } },
  { label: 'CALCTAX' },
]);
assert.strictEqual(nav.tagName, 'NAV');
assert.strictEqual(nav.className, 'zl-breadcrumb');
assert.strictEqual(nav.getAttribute('aria-label'), 'Breadcrumb');
const btns = nav.querySelectorAll('.zl-crumb-btn');
const seps = nav.querySelectorAll('.zl-crumb-sep');
const cur = nav.querySelector('.zl-crumb-cur');
assert.strictEqual(btns.length, 2);
assert.strictEqual(seps.length, 2);
assert(seps.every((s) => s.getAttribute('aria-hidden') === 'true'));
assert.strictEqual(cur.textContent, 'CALCTAX');
assert.strictEqual(cur.getAttribute('aria-current'), 'page');
btns[0].dispatchEvent({ type: 'click' });
btns[1].dispatchEvent({ type: 'click' });
assert.strictEqual(crumbClicked, 11);

// 3. bindListKeyNav: ArrowDown/Up, Home/End, Enter, [/], WeakMap dedupe, input guard
const listBox = makeEl('div');
const r0 = makeEl('div'); r0.classList.add('zl-row'); r0.dataset.id = '0';
const r1 = makeEl('div'); r1.classList.add('zl-row'); r1.dataset.id = '1';
const r2 = makeEl('div'); r2.classList.add('zl-row'); r2.dataset.id = '2';
const nestedBtn = makeEl('button');
r1.appendChild(nestedBtn);
listBox.appendChild(r0);
listBox.appendChild(r1);
listBox.appendChild(r2);
const activated = [];
let prevPages = 0;
let nextPages = 0;
const keyOpts = {
  rowSelector: '.zl-row',
  onActivate: (el) => activated.push(el.dataset.id),
  onPrevPage: () => { prevPages += 1; },
  onNextPage: () => { nextPages += 1; },
};
// Bind twice on same container — WeakMap must replace prior handler (no duplicate calls)
S.bindListKeyNav(listBox, keyOpts);
S.bindListKeyNav(listBox, keyOpts);
document.activeElement = listBox;
listBox.dispatchEvent({ type: 'keydown', key: 'ArrowDown' });
assert.strictEqual(document.activeElement, r0);
listBox.dispatchEvent({ type: 'keydown', key: 'ArrowDown' });
assert.strictEqual(document.activeElement, r1);
listBox.dispatchEvent({ type: 'keydown', key: 'End' });
assert.strictEqual(document.activeElement, r2);
listBox.dispatchEvent({ type: 'keydown', key: 'Home' });
assert.strictEqual(document.activeElement, r0);
listBox.dispatchEvent({ type: 'keydown', key: 'Enter', target: r0 });
assert.deepStrictEqual(activated, ['0']);
// Nested button Enter does not trigger row activation
document.activeElement = r1;
listBox.dispatchEvent({ type: 'keydown', key: 'Enter', target: nestedBtn });
assert.deepStrictEqual(activated, ['0']);
// Pagination shortcuts
listBox.dispatchEvent({ type: 'keydown', key: '[' });
listBox.dispatchEvent({ type: 'keydown', key: ']' });
assert.strictEqual(prevPages, 1);
assert.strictEqual(nextPages, 1);
// Ignored when focused inside INPUT/TEXTAREA/SELECT/contentEditable
const txt = makeEl('textarea');
document.activeElement = txt;
listBox.dispatchEvent({ type: 'keydown', key: ']' });
assert.strictEqual(nextPages, 1);

// 4. Same-view click scrolls smoothly to top without rebuilding the view DOM
let progRenders = 0;
let domainRenders = 0;
S.registerView('programs', () => { progRenders += 1; });
S.registerView('domains', () => { domainRenders += 1; });
S.setView('programs');
assert.strictEqual(progRenders, 1);
S.main.scrollTop = 260;
S.main.scrollToCalls.length = 0;
S.setView('programs');
assert.strictEqual(progRenders, 1, 'same-view click at list root must not re-render');
assert.strictEqual(S.main.scrollTop, 0);
assert.deepStrictEqual(S.main.scrollToCalls[0], { top: 0, behavior: 'smooth' });

// Under reduced motion, smooth scroll degrades to auto
env.setReducedMotion(true);
S.main.scrollTop = 180;
S.main.scrollToCalls.length = 0;
S.setView('programs');
assert.strictEqual(progRenders, 1);
assert.deepStrictEqual(S.main.scrollToCalls[0], { top: 0, behavior: 'auto' });
env.setReducedMotion(false);

// 5. Per-view scrollTop save and restore across view switches
S.main.scrollTop = 340;
S.setView('domains');
assert.strictEqual(domainRenders, 1);
assert.strictEqual(S.main.scrollTop, 0);
S.main.scrollTop = 125;
S.setView('programs');
assert.strictEqual(progRenders, 2);
assert.strictEqual(S.main.scrollTop, 340, 'returning to programs must restore scrollTop');
S.setView('domains', { resetScroll: true });
assert.strictEqual(S.main.scrollTop, 0, 'resetScroll must override saved scrollTop');

// 6. Detail sub-route history (setDetailRoute / clearDetailRoute / popstate)
const detailCalls = [];
S.registerDetailHandler('programs', (param, opts) => {
  detailCalls.push({ param, opts });
  S.setDetailRoute('programs', param, { skipPush: Boolean(opts?.skipPush), fromHash: Boolean(opts?.fromHash) });
  return true;
});
S.setView('programs');
S.main.scrollTop = 415;
S.setDetailRoute('programs', 'cbl/PAYROLL.cbl', {
  label: 'PAYROLL',
  kind: 'COBOL',
  run: () => {},
});
assert.strictEqual(S.main.scrollTop, 0, 'opening detail must reset scrollTop to 0');
assert.strictEqual(location.hash, '#view=programs&detail=cbl/PAYROLL.cbl');
assert.deepStrictEqual(S.getActiveDetail(), { view: 'programs', param: 'cbl/PAYROLL.cbl' });
assert.strictEqual(S.getRecentItems()[0].label, 'PAYROLL');

// Drill into a second detail on the same view
S.setDetailRoute('programs', 'cbl/CALCTAX.cbl', { label: 'CALCTAX', kind: 'COBOL', run: () => {} });
assert.strictEqual(location.hash, '#view=programs&detail=cbl/CALCTAX.cbl');
assert.deepStrictEqual(S.getActiveDetail(), { view: 'programs', param: 'cbl/CALCTAX.cbl' });

// Browser Back from detail B -> detail A triggers detail handler with skipPush
history.back();
assert.strictEqual(location.hash, '#view=programs&detail=cbl/PAYROLL.cbl');
assert.strictEqual(detailCalls.length, 1);
assert.strictEqual(detailCalls[0].param, 'cbl/PAYROLL.cbl');
assert.strictEqual(detailCalls[0].opts.skipPush, true);

// Escape key while on detail view steps back via history.back() to list & restores scrollTop
document.activeElement = document.body;
const escEv = env.dispatchWin('keydown', { key: 'Escape' });
assert.strictEqual(escEv.defaultPrevented, true);
assert.strictEqual(location.hash, '#view=programs');
assert.strictEqual(S.getActiveDetail(), null);
assert.strictEqual(S.main.scrollTop, 415, 'returning to list must restore saved list scrollTop');

// Browser Forward re-enters detail A
history.forward();
assert.strictEqual(location.hash, '#view=programs&detail=cbl/PAYROLL.cbl');
assert.deepStrictEqual(S.getActiveDetail(), { view: 'programs', param: 'cbl/PAYROLL.cbl' });

// Alt+ArrowLeft also steps back from active detail
const altBackEv = env.dispatchWin('keydown', { key: 'ArrowLeft', altKey: true });
assert.strictEqual(altBackEv.defaultPrevented, true);
assert.strictEqual(S.getActiveDetail(), null);
assert.strictEqual(S.main.scrollTop, 415);

// 6b. Cross-view skipRender jump must not overwrite saved list scrollTop with 0
S.setView('domains');
S.setView('programs', { skipRender: true, skipPush: true });
S.setDetailRoute('programs', 'cbl/PAYROLL.cbl', { label: 'PAYROLL', kind: 'COBOL', run: () => {} });
S.clearDetailRoute('programs');
assert.strictEqual(S.main.scrollTop, 415, 'skipRender cross-view detail jump must preserve saved programs scrollTop');

// Inline detail (with .zl-back-btn even if activeDetail is null) allows same-view click to re-render list root
const progBeforeBack = progRenders;
const backBtn = makeEl('button');
backBtn.classList.add('zl-back-btn');
S.main.appendChild(backBtn);
S.setView('programs');
assert.strictEqual(progRenders, progBeforeBack + 1, 'same-view click must escape inline .zl-back-btn detail');
S.main.children = [];

// Cold-boot extra view renders when ZL_EXTRA_VIEWS registers after initial setView
let lineageDraws = 0;
S.setView('lineage');
window.ZL_EXTRA_VIEWS = { lineage: () => { lineageDraws += 1; } };
window.ZL_SHOW_VIEW('lineage', { force: true, fromHash: true, preserveCode: true });
assert.strictEqual(lineageDraws, 1, 'cold-boot extra view must render once registered');

// 7. hasUserViewport() preservation on map return
env.setUserViewport(true);
const fitBefore = env.getFitCalls();
S.setView('map');
env.flushRaf();
assert.strictEqual(env.getFitCalls(), fitBefore, 'custom user viewport must not be overwritten by SC.fit()');

// forceFit overrides hasUserViewport()
S.setView('programs');
S.setView('map', { forceFit: true });
env.flushRaf();
assert.strictEqual(env.getFitCalls(), fitBefore + 1, 'forceFit must call SC.fit()');

// When hasUserViewport() is false, returning to map fits normally
env.setUserViewport(false);
S.setView('programs');
S.setView('map');
env.flushRaf();
assert.strictEqual(env.getFitCalls(), fitBefore + 2);

// Verify async route announcer updates text
(async () => {
  await new Promise((r) => setTimeout(r, 35));
  assert.strictEqual(announcer.textContent, 'Full Map');
})().catch((err) => { console.error(err); process.exit(1); });
"""
    )
    run_node(script)


def test_shell_chrome_cmd_palette_in_node() -> None:
    """Ctrl+K includes top-level Views & Recents and toggles active row in place."""
    bundle = load_ui_files(
        "95-shell",
        ["00-context.js", "20-chrome.js", "90-router.js"],
        include_shared=True,
    )
    script = (
        _SHELL_DOM_HARNESS
        + """
const env = createShellEnv({ codeViewer: true, mobile: true });
"""
        + bundle
        + r"""
const S = window.ZL_SHELL;

// Top-level Views and Search Code action are indexed
const idx = S.getCmdIndex();
const viewLabels = idx.filter((x) => x.kind === 'View').map((x) => x.label);
for (const want of ['Home', 'Metrics', 'Domains', 'Programs', 'Resources', 'Data Lineage', 'CRUD Matrix', 'Impact', 'Screens', 'Transactions', 'Batch', 'Status & Options', 'Explore Full Map']) {
  assert(viewLabels.includes(want), `Missing View entry in Ctrl+K: ${want}`);
}
assert(
  idx.some((x) => x.kind === 'Action' && x.label === 'Search Code'),
  'Search Code action must be present when codeViewer is enabled',
);

// Record a recent item and verify it appears first when query is empty
let recentRan = 0;
S.recordRecent({
  key: 'detail:programs:cbl/PAYROLL.cbl',
  kind: 'COBOL',
  label: 'PAYROLL',
  sub: 'cbl/PAYROLL.cbl',
  run: () => { recentRan += 1; },
});

const cmdResults = document.getElementById('zl-cmd-results');
const cmdInput = document.getElementById('zl-cmd-input');
S.openCmdPalette();
assert.strictEqual(S.cmdPal.hidden, false);
assert(cmdResults.innerHTML.includes('Recent · COBOL'), 'Recent item must appear on empty query');

// ArrowDown / ArrowUp must NOT rebuild cmdResults.innerHTML
const writesBeforeArrows = cmdResults.innerHTMLWrites;
const itemsBefore = cmdResults.querySelectorAll('.zl-cmd-item[data-cidx]');
assert(itemsBefore.length >= 3, 'Expected multiple palette items');
assert.strictEqual(itemsBefore[0].classList.contains('active'), true);
assert.strictEqual(cmdInput.getAttribute('aria-activedescendant'), 'zl-cmd-opt-0');

cmdInput.dispatchEvent({ type: 'keydown', key: 'ArrowDown' });
assert.strictEqual(cmdResults.innerHTMLWrites, writesBeforeArrows, 'ArrowDown must toggle active row in-place');
assert.strictEqual(itemsBefore[0].classList.contains('active'), false);
assert.strictEqual(itemsBefore[0].getAttribute('aria-selected'), 'false');
assert.strictEqual(itemsBefore[1].classList.contains('active'), true);
assert.strictEqual(itemsBefore[1].getAttribute('aria-selected'), 'true');
assert.strictEqual(cmdInput.getAttribute('aria-activedescendant'), 'zl-cmd-opt-1');

cmdInput.dispatchEvent({ type: 'keydown', key: 'ArrowUp' });
assert.strictEqual(cmdResults.innerHTMLWrites, writesBeforeArrows, 'ArrowUp must toggle active row in-place');
assert.strictEqual(itemsBefore[0].classList.contains('active'), true);

// Movement-guarded mousemove: first move selects target, same coords ignored
cmdResults.dispatchEvent({ type: 'mousemove', clientX: 120, clientY: 200, target: itemsBefore[2] });
assert.strictEqual(itemsBefore[2].classList.contains('active'), true);
cmdInput.dispatchEvent({ type: 'keydown', key: 'ArrowUp' });
assert.strictEqual(itemsBefore[1].classList.contains('active'), true);
// Identical coordinates (e.g. stationary pointer during scroll) must not steal selection back
cmdResults.dispatchEvent({ type: 'mousemove', clientX: 120, clientY: 200, target: itemsBefore[2] });
assert.strictEqual(itemsBefore[1].classList.contains('active'), true);

// Enter on Recent item runs its callback
cmdInput.dispatchEvent({ type: 'keydown', key: 'ArrowUp' });
cmdInput.dispatchEvent({ type: 'keydown', key: 'Enter' });
assert.strictEqual(recentRan, 1);
assert.strictEqual(S.cmdPal.hidden, true);
"""
    )
    run_node(script)


def test_shell_views_persistence_breadcrumbs_and_home_skip_render() -> None:
    """Persistent state across shell views, breadcrumbs, scroll-to-top, and Home skipRender."""
    home = load_ui_text("95-shell/30-view-home.js")
    domains = load_ui_text("95-shell/31-view-domains.js")
    programs = load_ui_text("95-shell/32-view-programs.js")
    resources = load_ui_text("95-shell/33-view-resources.js")
    testdata = load_ui_text("95-shell/33b-view-resource-testdata.js")
    tx = load_ui_text("95-shell/34-view-transactions.js")
    screens = load_ui_text("95-shell/35-view-screens.js")
    screen3270 = load_ui_text("95-shell/35b-screen-3270.js")
    batch = load_ui_text("95-shell/36-view-batch.js")
    metrics = load_ui_text("95-shell/37-view-metrics.js")
    mock = load_ui_text("95-shell/38-view-mock.js")

    # Home & cross-view detail jumps avoid double-render flash and phantom history entries
    assert "S.setView?.('resources', { skipRender: true, skipPush: true })" in home
    for name, src in (
        ("32-view-programs.js", programs),
        ("33-view-resources.js", resources),
        ("33b-view-resource-testdata.js", testdata),
        ("35b-screen-3270.js", screen3270),
    ):
        assert "{ skipRender: true, skipPush: true }" in src, (
            f"{name} cross-view jump must pass skipRender and skipPush"
        )

    # Persistent module-scoped filter/search/sort/accordion states
    assert "const domainState = {" in domains
    assert "const txState = {" in tx
    assert "const screensState = {" in screens
    assert "S.getScreenItems = buildScreenItems;" in screens
    assert "!t.includes('MQ') || t.includes('BMS') || t.includes('MFS')" in screens
    assert "const batchState = {" in batch
    assert "const metricsState = { openHealthKeys: new Set() };" in metrics
    assert "metricsState.openHealthKeys.has(issueKey)" in metrics
    assert "metricsState.openHealthKeys.add(key)" in metrics

    # Detail sub-route registration, breadcrumbs, scroll-to-top, and Back -> clearDetailRoute
    for name, src, view_key in (
        ("32-view-programs.js", programs, "programs"),
        ("33-view-resources.js", resources, "resources"),
        ("35b-screen-3270.js", screen3270, "screens"),
    ):
        assert f"S.registerDetailHandler?.('{view_key}'" in src, (
            f"{name} missing detail handler"
        )
        assert f"S.setDetailRoute?.('{view_key}'" in src, (
            f"{name} missing setDetailRoute"
        )
        assert f"S.clearDetailRoute('{view_key}')" in src, (
            f"{name} missing clearDetailRoute"
        )
        assert "S.renderBreadcrumb" in src, f"{name} missing renderBreadcrumb"
        # setDetailRoute must run before main.scrollTop = 0 so list scrollTop is captured first
        assert src.index("S.setDetailRoute") < src.index("main.scrollTop = 0"), (
            f"{name} must capture list scrollTop via setDetailRoute before resetting scrollTop"
        )

    assert "testdata:" in resources
    assert "S.setDetailRoute?.('resources', `testdata:" in testdata
    assert "S.clearDetailRoute('resources')" in testdata
    assert "S.renderBreadcrumb" in testdata
    assert testdata.index("S.setDetailRoute") < testdata.index("main.scrollTop = 0")

    # List keyboard navigation wired across all list views
    for name, src in (
        ("31-view-domains.js", domains),
        ("32-view-programs.js", programs),
        ("33-view-resources.js", resources),
        ("34-view-transactions.js", tx),
        ("35-view-screens.js", screens),
        ("36-view-batch.js", batch),
        ("38-view-mock.js", mock),
    ):
        assert "S.bindListKeyNav?." in src, f"{name} missing S.bindListKeyNav"

    # Behavioral Node check: Domains and Metrics persist state across re-render cycles
    bundle = load_ui_files(
        "95-shell",
        [
            "00-context.js",
            "20-chrome.js",
            "31-view-domains.js",
            "37-view-metrics.js",
            "90-router.js",
        ],
        include_shared=True,
    )
    script = (
        _SHELL_DOM_HARNESS
        + """
const env = createShellEnv({
  graph: {
    project: { name: 'BankApp' },
    files: [
      { p: 'cbl/BILL01.cbl', name: 'BILL01', l: 'cobol', d: 'Billing', loc: 100 },
      { p: 'cbl/ACCT01.cbl', name: 'ACCT01', l: 'cobol', d: 'Accounts', loc: 100 },
    ],
    nodes: [
      { id: 'area.billing', label: 'Billing', summary: 'Billing area', items: ['f:cbl/BILL01.cbl'] },
      { id: 'area.accounts', label: 'Accounts', summary: 'Account area', items: ['f:cbl/ACCT01.cbl'] },
    ],
    links: [],
    routes: [],
    flows: [],
    datasets: [],
    screens: [],
    health: {
      issues: [
        { id: 'scan:missing-copybook', severity: 'med', title: 'Missing copybooks', items: ['f:cbl/BILL01.cbl'] },
      ],
    },
  },
});
"""
        + bundle
        + r"""
const S = window.ZL_SHELL;
// Domains search query persists when switching away to metrics and back
S.setView('domains');
const domInput = document.getElementById('zl-domain-filter');
assert(domInput, 'domains search input must exist');
domInput.value = 'billing';
domInput.dispatchEvent({ type: 'input' });

S.setView('metrics');
// Open a health accordion item in Metrics
const toggle = S.main.querySelector('.zl-issue-toggle');
assert(toggle, 'health issue toggle must exist');
assert.strictEqual(toggle.getAttribute('aria-expanded'), 'false');
toggle.dispatchEvent({ type: 'click' });
assert.strictEqual(toggle.getAttribute('aria-expanded'), 'true');

// Switch back to Domains -> search query is restored
S.setView('domains');
const domInput2 = document.getElementById('zl-domain-filter');
assert.strictEqual(domInput2.value, 'billing', 'Domains search query must persist across view switch');

// Switch back to Metrics -> health accordion stays expanded
S.setView('metrics');
const toggle2 = S.main.querySelector('.zl-issue-toggle');
assert.strictEqual(toggle2.getAttribute('aria-expanded'), 'true', 'Metrics health accordion state must persist');
"""
    )
    run_node(script)


def test_code_viewer_and_code_search_transitions_and_popstate() -> None:
    """Code Viewer and Code Search use .is-open transitions, popstate sync, and reduced motion."""
    cv = load_ui_text("98-code-viewer.js")
    cs = load_ui_text("99-code-search.js")

    # Code Viewer: .is-open CSS transitions (not dead [hidden]-only transition)
    assert "#zl-code-drawer.is-open" in cv
    assert "#zl-code-backdrop.is-open" in cv
    assert "drawerOpenRaf1 = requestAnimationFrame" in cv
    assert "drawerOpenRaf2 = requestAnimationFrame" in cv
    assert "drawer.addEventListener('transitionend'" in cv
    assert "drawerCloseTimer = setTimeout(finishDrawerHide" in cv
    assert "drawer.classList.remove('is-open')" in cv

    # Code Viewer listens to popstate alongside hashchange
    assert "window.addEventListener('hashchange', () => applyHashDeepLink(true));" in cv
    assert "window.addEventListener('popstate', () => applyHashDeepLink(true));" in cv

    # Code Search: .is-open transitions on backdrop and dialog
    assert "#zl-code-search.is-open" in cs
    assert "#zl-code-search.is-open .zl-cs-dialog" in cs
    assert "openRaf1 = requestAnimationFrame" in cs
    assert "openRaf2 = requestAnimationFrame" in cs
    assert "modal.addEventListener('transitionend'" in cs
    assert "closeHideTimer = setTimeout(finishModalHide" in cs
    assert "modal.classList.remove('is-open')" in cs

    # Reduced motion rules in both files
    assert "@media (prefers-reduced-motion: reduce)" in cv
    assert "@media (prefers-reduced-motion: reduce)" in cs
    assert "function prefersReducedMotion()" in cv
    assert "function prefersReducedMotion()" in cs


def test_map_viewer_camera_viewport_memory_hotkeys_and_composited_styles() -> None:
    """Core map viewer rAF camera tween, viewport memory, API, hotkeys, and composited CSS."""
    layout_js = (VIEWER_JS_DIR / "03-view-layout.js").read_text("utf-8")
    inter_js = (VIEWER_JS_DIR / "04-interactions.js").read_text("utf-8")
    insp_js = (VIEWER_JS_DIR / "05-inspector.js").read_text("utf-8")
    ask_js = (VIEWER_JS_DIR / "07-ask.js").read_text("utf-8")
    boot_js = (VIEWER_JS_DIR / "08-boot-api.js").read_text("utf-8")

    chrome_css = (VIEWER_CSS_DIR / "02-layout-chrome.css").read_text("utf-8")
    cards_css = (VIEWER_CSS_DIR / "03-cards-edges.css").read_text("utf-8")
    panel_css = (VIEWER_CSS_DIR / "04-panel-palette-ask.css").read_text("utf-8")
    resp_css = (VIEWER_CSS_DIR / "05-responsive.css").read_text("utf-8")

    # Cancelable rAF cubic-out camera tween & inertia
    assert "function cancelCamera()" in inter_js
    assert "function startInertia(vx, vy)" in inter_js
    assert "Math.pow(1 - p, 3)" in inter_js
    assert "camRaf = requestAnimationFrame(step)" in inter_js
    assert (
        "cancelCamera();"
        in inter_js.split("svg.addEventListener('pointerdown'", 1)[1][:160]
    )
    assert (
        "cancelCamera();" in inter_js.split("svg.addEventListener('wheel'", 1)[1][:260]
    )
    assert "prefersReducedMotion()" in inter_js

    # hasUserViewport(), setPanelOpen(), backToMap() API contracts & viewport memory
    assert "function hasUserViewport()" in inter_js
    assert "function saveViewport(container = state.container)" in inter_js
    assert "function backToMap()" in inter_js
    assert (
        "state.prevMap = { container: fromContainer, selected: state.selected };"
        in inter_js
    )
    assert (
        "go(prev.container, { select: prev.selected, restore: true, zoomOut: true })"
        in inter_js
    )
    assert "hasUserViewport, setPanelOpen: (on) => setPanel(!!on)" in boot_js
    assert "backToMap," in boot_js
    assert "if (!state.userViewport) fit(true);" in boot_js
    assert (
        "else if (on && typeof state.selected === 'string') bringIntoView(state.selected);"
        in boot_js
    )

    # TEXTAREA/SELECT/isContentEditable hotkey guard, shell/arch/modal guard & #ask-sheet Esc closing
    assert (
        "ev.defaultPrevented || document.body.classList.contains('zl-shell-active') "
        "|| document.documentElement.classList.contains('zl-arch-on') "
        "|| $('#modal')?.classList.contains('open')" in boot_js
    )
    assert (
        "/^(TEXTAREA|SELECT)$/.test(ev.target.tagName || '') || ev.target.isContentEditable"
        in boot_js
    )
    assert (
        "else if (!sheet.hidden && !sheet.classList.contains('closing')) "
        "{ sheet.querySelector('[data-act=\"close\"]')?.click(); }" in boot_js
    )
    assert "function closeAskSheet()" in ask_js
    assert "sheet.classList.add('closing')" in ask_js

    # Keyboard nav on SVG cards, focus traps on #modal and #palette, real-delta mousemove
    assert "tabindex: '0', role: 'button'" in layout_js
    assert "function navigateCards(dir)" in boot_js
    assert "$('#modal').addEventListener('keydown'" in boot_js
    assert "pal.addEventListener('keydown'" in insp_js
    assert "palMouseX" in insp_js and "palMouseY" in insp_js

    # Composited transform transitions (no layout-thrashing left/width transitions on #ask / #flowbar / #toast)
    assert "\n#ask {" in panel_css
    ask_rule = panel_css.split("\n#ask {", 1)[1].split("}", 1)[0]
    assert "transition: transform" in ask_rule
    assert "transition: left" not in ask_rule and "width ." not in ask_rule

    flowbar_rule = chrome_css.split("#flowbar {", 1)[1].split("}", 1)[0]
    assert "transition: transform" in flowbar_rule
    assert "transition: left" not in flowbar_rule
    assert "@keyframes flowbarIn" in chrome_css

    toast_rule = panel_css.split("\n#toast {", 1)[1].split("}", 1)[0]
    assert "transform: translateX(calc(-50% - var(--pw) / 2))" in toast_rule
    assert "#ask-sheet.closing" in panel_css
    assert ".node:focus-visible .card" in cards_css

    # Global prefers-reduced-motion outside mobile-only media query
    assert "@media (prefers-reduced-motion: reduce) {" in resp_css
    assert "@media (prefers-reduced-motion: reduce) and (max-width:" not in resp_css
    assert "html.wk #viewport.moving { will-change: auto; }" in resp_css


def test_shared_bind_drag_pan_pointer_events_and_inertia_in_node() -> None:
    """Behavioral Node test for 00-shared/01-utils.js Pointer Events bindDragPan + inertia."""
    utils_src = load_ui_text("00-shared/01-utils.js")
    script = (
        r"""
const assert = require('assert');
let reducedMotion = false;
const winListeners = {};
globalThis.PointerEvent = function PointerEvent() {};
globalThis.window = {
  matchMedia: (q) => ({ matches: q.includes('prefers-reduced-motion') && reducedMotion }),
  addEventListener: (ev, fn) => { (winListeners[ev] ||= []).push(fn); },
  removeEventListener: (ev, fn) => {
    winListeners[ev] = (winListeners[ev] || []).filter((f) => f !== fn);
  },
};
let nowT = 1000;
globalThis.performance = { now: () => nowT };
const rafQueue = [];
let rafIdSeq = 0;
globalThis.requestAnimationFrame = (fn) => {
  const id = ++rafIdSeq;
  rafQueue.push({ id, fn });
  return id;
};
globalThis.cancelAnimationFrame = (id) => {
  const idx = rafQueue.findIndex((x) => x.id === id);
  if (idx >= 0) rafQueue.splice(idx, 1);
};
"""
        + utils_src
        + r"""
const U = window.ZL_UTIL;
assert.strictEqual(U.prefersReducedMotion(), false);
reducedMotion = true;
assert.strictEqual(U.prefersReducedMotion(), true);
reducedMotion = false;

const listeners = {};
const classes = new Set();
const captured = [];
const released = [];
const scrollEl = {
  scrollLeft: 200,
  scrollTop: 150,
  isConnected: true,
  classList: { add: (c) => classes.add(c), remove: (c) => classes.delete(c) },
  setPointerCapture: (id) => captured.push(id),
  releasePointerCapture: (id) => released.push(id),
  addEventListener: (ev, fn) => { (listeners[ev] ||= []).push(fn); },
  removeEventListener: (ev, fn) => {
    listeners[ev] = (listeners[ev] || []).filter((f) => f !== fn);
  },
};
U.bindDragPan(scrollEl);
assert(listeners.pointerdown && listeners.pointerdown.length === 1, 'Pointer Events mode must attach pointerdown');

// Non-primary / right-button pointer ignored
listeners.pointerdown[0]({ pointerId: 9, isPrimary: false, pointerType: 'touch', button: 0, clientX: 0, clientY: 0 });
listeners.pointerdown[0]({ pointerId: 9, isPrimary: true, pointerType: 'mouse', button: 2, clientX: 0, clientY: 0 });
assert.strictEqual(captured.length, 0);

// Primary drag: <4px does NOT capture pointer (preserves child clicks)
listeners.pointerdown[0]({ pointerId: 7, isPrimary: true, pointerType: 'mouse', button: 0, clientX: 100, clientY: 100 });
nowT += 10;
listeners.pointermove[0]({ pointerId: 7, clientX: 101, clientY: 101, preventDefault() {} });
assert.strictEqual(captured.length, 0, 'capture must be deferred until past 4px threshold');
assert(!classes.has('panning'));

// Past 4px threshold: captures pointer, pans, and builds velocity
// Also fire the SAME event on window (simulating scroll -> window bubbling) to verify deduplication
nowT += 16;
const moveEv = { pointerId: 7, clientX: 132, clientY: 116, preventDefault() {} };
listeners.pointermove[0](moveEv);
(winListeners.pointermove || []).forEach((fn) => fn(moveEv));
assert.deepStrictEqual(captured, [7]);
assert(classes.has('panning'));
assert.strictEqual(scrollEl.scrollLeft, 168);
assert.strictEqual(scrollEl.scrollTop, 134);

// Release starts damped rAF inertia glide and releases pointer capture
nowT += 16;
listeners.pointerup[0]({ pointerId: 7 });
assert.deepStrictEqual(released, [7]);
assert(!classes.has('panning'));
assert.strictEqual(rafQueue.length, 1, 'fast flick release must schedule inertia rAF');

const leftBeforeGlide = scrollEl.scrollLeft;
nowT += 16;
const step1 = rafQueue.shift();
step1.fn();
// Deduped move gives vx = (32/26)*0.6 ≈ 0.738 -> ~11.8px glide (double-handling would halve it to ~4.7px)
assert(
  leftBeforeGlide - scrollEl.scrollLeft > 10,
  'deduplicated bubbled move must preserve full inertia velocity',
);
assert.strictEqual(rafQueue.length, 1, 'inertia should queue follow-up frame while moving');

// Wheel cancels active inertia immediately
listeners.wheel[0]();
assert.strictEqual(rafQueue.length, 0, 'wheel event must cancel active inertia');

// Reduced motion skips inertia altogether
reducedMotion = true;
listeners.pointerdown[0]({ pointerId: 8, isPrimary: true, pointerType: 'mouse', button: 0, clientX: 50, clientY: 50 });
nowT += 16;
listeners.pointermove[0]({ pointerId: 8, clientX: 90, clientY: 70, preventDefault() {} });
nowT += 16;
listeners.pointerup[0]({ pointerId: 8 });
assert.strictEqual(rafQueue.length, 0, 'prefers-reduced-motion must disable release inertia');
"""
    )
    run_node(script)


def test_overlays_compound_hash_inplace_updates_and_sequence_focus_trap() -> None:
    """Compound-hash parsing, in-place CRUD/Lineage updates, Sequence focus trap, and overlays."""
    arch_js = load_ui_text("15-architect.js")
    arch_ctrl = load_ui_text("16-architect-diagram/30-controller.js")
    screens_js = load_ui_text("30-screens.js")
    datasets_js = load_ui_text("70-datasets.js")
    ask_js = load_ui_text("80-ask.js")
    mock_js = load_ui_text("90-mock.js")
    crud_js = load_ui_text("96-crud-impact/40-crud-view.js")
    impact_js = load_ui_text("96-crud-impact/50-impact-view.js")
    lineage_js = load_ui_text("97-lineage/40-view.js")
    status_js = load_ui_text("97-status-refresh/20-view.js")
    seq_js = load_ui_text("99b-sequence-view.js")
    intel_js = load_ui_text("99c-cobol-intel.js")

    # 1. Compound-hash initial load regexes & cold-boot force/preserveCode flags
    assert "/(?:^#|[?&])view=lineage(?:&|$)/" in lineage_js
    assert (
        "window.ZL_SHOW_VIEW?.('lineage', { force: true, fromHash: true, preserveCode: true })"
        in lineage_js
    )
    assert "/(?:^#|[?&])view=(crud|impact)(?:&|$)/" in impact_js
    assert (
        "window.ZL_SHOW_VIEW?.(first[1], { force: true, fromHash: true, preserveCode: true })"
        in impact_js
    )
    assert "/(?:^#|[?&])view=status(?:&|$)/" in status_js
    assert (
        "window.ZL_SHOW_VIEW?.('status', { force: true, fromHash: true, preserveCode: true })"
        in status_js
    )

    # Behavioral Node verification executing the exact regexes extracted from the source modules
    lin_re_match = re.search(r"(/[^/\n]*view=lineage[^/\n]*/)", lineage_js)
    ci_re_match = re.search(r"(/[^/\n]*view=\(crud\|impact\)[^/\n]*/)", impact_js)
    st_re_match = re.search(r"(/[^/\n]*view=status[^/\n]*/)", status_js)
    assert lin_re_match and ci_re_match and st_re_match
    run_node(
        f"""
const assert = require('assert');
const linRe = {lin_re_match.group(1)};
const ciRe = {ci_re_match.group(1)};
const stRe = {st_re_match.group(1)};

assert(linRe.test('#view=lineage'));
assert(linRe.test('#view=lineage&code=cbl/A.cbl&line=12'));
assert(linRe.test('#code=cbl/A.cbl&view=lineage'));
assert(!linRe.test('#view=lineage2'));

assert.strictEqual('#view=crud&code=cbl/A.cbl'.match(ciRe)?.[1], 'crud');
assert.strictEqual('#view=impact&code=cbl/A.cbl'.match(ciRe)?.[1], 'impact');
assert.strictEqual('#code=x&view=impact'.match(ciRe)?.[1], 'impact');
assert.strictEqual('#view=crudity'.match(ciRe), null);

assert(stRe.test('#view=status'));
assert(stRe.test('#view=status&code=cbl/A.cbl'));
assert(!stRe.test('#view=statusx'));
"""
    )

    # 2. In-place CRUD filter toggle (no renderCrud teardown) & Pointer Events resize
    bind_seg_block = crud_js.split("const bindSeg = (group) => {", 1)[1].split(
        "['axis', 'kind', 'rows', 'risk', 'procs'].forEach(bindSeg);", 1
    )[0]
    assert "renderCrud(" not in bind_seg_block
    assert "btn.classList?.toggle?.('active', active);" in bind_seg_block
    assert (
        "btn.setAttribute?.('aria-pressed', active ? 'true' : 'false');"
        in bind_seg_block
    )
    assert "draw();" in bind_seg_block
    assert "gripEl.setPointerCapture(pid)" in crud_js

    # 3. In-place Lineage zoom & Ctrl/Cmd+wheel zoom
    apply_zoom_block = lineage_js.split("const applyZoom = (", 1)[1].split(
        "$('#zl-lin-full')", 1
    )[0]
    assert (
        "svgEl.setAttribute('width', String(Math.round(width * clamped)))"
        in apply_zoom_block
    )
    assert (
        "svgEl.setAttribute('height', String(Math.round(height * clamped)))"
        in apply_zoom_block
    )
    assert "if (!ev.ctrlKey && !ev.metaKey) return;" in apply_zoom_block

    # 4. Sequence View: hidden-ancestor focus trap + zoom controls
    focus_fn_src = seq_js[
        seq_js.index("function getFocusableControls()") : seq_js.index(
            "function handleKeydown"
        )
    ]
    assert "el.closest('[hidden]')" in focus_fn_src
    assert "while (cur && cur !== elDialog)" in focus_fn_src
    assert "if (cur.hidden) return false;" in focus_fn_src
    assert "zl-seq-zoom" in seq_js or "applySeqZoom" in seq_js

    # Behavioral Node check executing the real getFocusableControls() extracted from 99b-sequence-view.js
    run_node(
        """
const assert = require('assert');
const visibleBtn = { id: 'ok', hidden: false, disabled: false, parentNode: null };
const hiddenStrip = { hidden: true, parentNode: null };
const trappedBtn = { id: 'inside-hidden', hidden: false, disabled: false, parentNode: hiddenStrip };
const closestHiddenBtn = { id: 'closest-hidden', hidden: false, disabled: false, parentNode: null, closest: (sel) => (sel === '[hidden]' ? hiddenStrip : null) };
const disabledBtn = { id: 'disabled', hidden: false, disabled: true, parentNode: null };
const elDialog = {
  hidden: false,
  parentNode: null,
  querySelectorAll: () => [visibleBtn, trappedBtn, closestHiddenBtn, disabledBtn],
};
visibleBtn.parentNode = elDialog;
hiddenStrip.parentNode = elDialog;
closestHiddenBtn.parentNode = elDialog;
disabledBtn.parentNode = elDialog;
"""
        + focus_fn_src
        + """
const out = getFocusableControls();
assert.deepStrictEqual(out.map((n) => n.id), ['ok']);
"""
    )

    # 5. Architect, COBOL Intel, Screens, Datasets, Ask Starters, Mock Panel
    assert (
        "if (ev.key !== 'Escape' || !isShown || ev.defaultPrevented) return;" in arch_js
    )
    assert "hide(true);" in arch_js
    assert "is-open" in arch_js and "is-closing" in arch_js
    assert "ev.stopImmediatePropagation?.();" in arch_ctrl
    assert "U.bindDragPan?.(scrollBox);" in arch_ctrl
    assert "zoomAt(factor, ev.clientX, ev.clientY)" in arch_ctrl

    assert "animateShowEl" in intel_js and "animateHideEl" in intel_js
    assert "zl-intel-scroll-lock" in intel_js

    assert "menu.close(); btn?.focus?.();" in screens_js
    assert "closeMenu(); btn?.focus?.();" in datasets_js
    assert "function render(preserveScroll = false)" in datasets_js
    assert "panel.scrollTop = savedScrollTop;" in datasets_js

    assert "isInStarters(ev?.relatedTarget)" in ask_js
    assert "chips.addEventListener('focusout'" in ask_js
    assert "b.addEventListener('click'" in ask_js
    assert "window.Floorplan?.setPanelOpen === 'function'" in mock_js
    assert "window.Floorplan.setPanelOpen(true);" in mock_js


def test_reduced_motion_and_csp_across_all_floorplan_assets() -> None:
    """Every floorplan CSS/style sheet honors prefers-reduced-motion and stays CSP-safe."""
    css_targets = [
        VIEWER_CSS_DIR / "04-panel-palette-ask.css",
        VIEWER_CSS_DIR / "05-responsive.css",
        page.LUCILLE_UI / "95-shell" / "styles" / "10-theme-map.css",
        page.LUCILLE_UI / "95-shell" / "styles" / "20-shell-chrome.css",
        page.LUCILLE_UI / "95-shell" / "styles" / "30-views-shared.css",
        page.LUCILLE_UI / "95-shell" / "styles" / "40-views-specific.css",
        page.LUCILLE_UI / "96-crud-impact" / "00-styles.css",
        page.LUCILLE_UI / "97-lineage" / "00-styles.css",
        page.LUCILLE_UI / "97-status-refresh" / "00-styles.css",
        page.LUCILLE_UI / "99b-sequence-view.css",
        page.LUCILLE_UI / "99c-cobol-intel.css",
        # JS-injected style sheets
        page.LUCILLE_UI / "15-architect.js",
        page.LUCILLE_UI / "16-architect-diagram" / "00-styles.js",
        page.LUCILLE_UI / "95-shell" / "30-view-home.js",
        page.LUCILLE_UI / "98-code-viewer.js",
        page.LUCILLE_UI / "99-code-search.js",
    ]
    missing_rm = [
        str(p.relative_to(page.ASSETS.parent))
        for p in css_targets
        if "@media (prefers-reduced-motion: reduce)" not in p.read_text("utf-8")
    ]
    assert not missing_rm, f"Missing prefers-reduced-motion block in: {missing_rm}"

    # Verify new UAT polish animations & skeletons are explicitly covered by reduced-motion rules
    chrome_css = (
        page.LUCILLE_UI / "95-shell" / "styles" / "20-shell-chrome.css"
    ).read_text("utf-8")
    shared_css = (
        page.LUCILLE_UI / "95-shell" / "styles" / "30-views-shared.css"
    ).read_text("utf-8")
    home_js = load_ui_text("95-shell/30-view-home.js")
    cv_js = load_ui_text("98-code-viewer.js")
    cs_js = load_ui_text("99-code-search.js")

    chrome_rm = chrome_css.split("@media (prefers-reduced-motion: reduce)", 1)[1]
    assert "#zl-shell-toast" in chrome_rm
    assert "#zl-shortcuts-modal" in chrome_rm

    shared_rm = shared_css.split("@media (prefers-reduced-motion: reduce)", 1)[1]
    assert ".zl-skeleton-line" in shared_rm

    home_rm = home_js.split("@media (prefers-reduced-motion: reduce)", 1)[1]
    assert ".zl-role-card" in home_rm
    assert ".zl-ai-pill-dismiss" in home_rm

    cv_rm = cv_js.split("@media (prefers-reduced-motion: reduce)", 1)[1]
    assert ".zl-code-skeleton" in cv_rm

    cs_rm = cs_js.split("@media (prefers-reduced-motion: reduce)", 1)[1]
    assert ".zl-code-skeleton" in cs_rm

    # CSP check across all modular UI JS files: no inline HTML event handlers, eval, or new Function
    inline_handler_re = re.compile(
        r"""\son(?:click|keydown|keyup|change|input|submit)\s*=\s*['"]""", re.I
    )
    forbidden_eval_re = re.compile(r"""\b(?:eval\s*\(|new\s+Function\s*\()""")
    csp_issues: list[str] = []
    for js_file in sorted(page.LUCILLE_UI.rglob("*.js")):
        text = js_file.read_text("utf-8")
        if inline_handler_re.search(text):
            csp_issues.append(
                f"inline handler in {js_file.relative_to(page.LUCILLE_UI)}"
            )
        if forbidden_eval_re.search(text):
            csp_issues.append(
                f"eval/Function in {js_file.relative_to(page.LUCILLE_UI)}"
            )
    assert not csp_issues, "\n".join(csp_issues)


def test_uat_task1_deep_link_cold_boot_code_drawer_and_back_forward() -> None:
    """UAT Task 1: Cold-boot #view=programs&detail=...&code=... preserves &code= and auto-opens drawer + Ctrl+K & Back/Forward."""
    shell_bundle = load_ui_files(
        "95-shell",
        ["00-context.js", "20-chrome.js", "90-router.js"],
        include_shared=True,
    )
    cv_src = load_ui_text("98-code-viewer.js")

    script = (
        _SHELL_DOM_HARNESS
        + r"""
const env = createShellEnv({
  codeViewer: true,
  initialHash: '#view=programs&detail=cbl/PAYROLL.cbl&code=cbl/PAYROLL.cbl&line=12&end=15',
  server: { token: 'tok-uat1', codeViewer: true, source: true },
});
window.Floorplan.info = (id) => {
  const f = window.Floorplan.graph.files.find((x) => 'f:' + x.p === id);
  return f ? { type: 'file', name: f.name, f, path: f.p } : { type: 'node', name: id };
};
const fetchUrls = [];
globalThis.fetch = async (url) => {
  fetchUrls.push(String(url));
  const lines = [];
  for (let i = 1; i <= 25; i += 1) {
    lines.push(i === 12 ? '       1000-MAIN.' : `       MOVE ${i} TO WS-VAL.`);
  }
  return {
    ok: true,
    status: 200,
    headers: { get: () => null },
    json: async () => ({
      path: 'cbl/PAYROLL.cbl',
      language: 'COBOL',
      totalLines: lines.length,
      startLine: 1,
      endLine: lines.length,
      lines,
    }),
    text: async () => '',
  };
};
"""
        + shell_bundle
        + r"""
const S = window.ZL_SHELL;
// Before 98-code-viewer.js even loads, 90-router.js MUST preserve &code=, &line=, &end= on cold boot
assert(
  location.hash.includes('view=programs'),
  `Expected view=programs in cold-boot hash, got: ${location.hash}`,
);
assert(
  location.hash.includes('code=cbl/PAYROLL.cbl'),
  `90-router.js must preserve &code= before 98-code-viewer.js loads, got: ${location.hash}`,
);
assert(location.hash.includes('line=12'), `Expected line=12 preserved, got: ${location.hash}`);
assert(location.hash.includes('end=15'), `Expected end=15 preserved, got: ${location.hash}`);

// Register programs view & detail handler after router boot (like 32-view-programs.js)
const detailCalls = [];
S.registerView('programs', () => {});
S.registerDetailHandler('programs', (param, opts) => {
  detailCalls.push({ param, opts });
  S.setDetailRoute('programs', param, {
    skipPush: Boolean(opts?.skipPush),
    fromHash: Boolean(opts?.fromHash),
    preserveCode: true,
  });
  return true;
});
// Pending initial detail handler runs immediately on registration
assert.strictEqual(detailCalls.length, 1);
assert.strictEqual(detailCalls[0].param, 'cbl/PAYROLL.cbl');
assert.deepStrictEqual(S.getActiveDetail(), { view: 'programs', param: 'cbl/PAYROLL.cbl' });
assert(
  location.hash.includes('code=cbl/PAYROLL.cbl'),
  `&code= must remain intact after detail handler runs, got: ${location.hash}`,
);

// Now load real 98-code-viewer.js WITHOUT firing SC.emit('ready') (reproducing multi-script race)
"""
        + cv_src
        + r"""
(async () => {
  // Drain microtasks so scheduleInitialHashSync() and router syncInitialCode() run
  await new Promise((r) => setTimeout(r, 25));
  env.flushRaf();
  assert(window.ZL_CODE_VIEWER, 'window.ZL_CODE_VIEWER must be exported');
  assert.strictEqual(typeof window.ZL_CODE_VIEWER.syncFromHash, 'function');
  assert.strictEqual(
    window.ZL_CODE_VIEWER.isOpen(),
    true,
    'Cold-boot #view=programs&detail=...&code=... must auto-open #zl-code-drawer without SC ready event',
  );
  const drawer = document.getElementById('zl-code-drawer');
  assert(drawer && drawer.hidden === false, '#zl-code-drawer must be unhidden on cold boot');
  assert(
    fetchUrls.some((u) => u.includes('/api/source') && u.includes('cbl%2FPAYROLL.cbl')),
    `Expected /api/source fetch for cbl/PAYROLL.cbl, got: ${JSON.stringify(fetchUrls)}`,
  );

  // Calling syncFromHash() again when already open on the same file/lines is idempotent
  const fetchesBefore = fetchUrls.length;
  window.ZL_CODE_VIEWER.syncFromHash(false);
  await new Promise((r) => setTimeout(r, 10));
  assert.strictEqual(fetchUrls.length, fetchesBefore, 'syncFromHash must be idempotent when already synced');

  // Close drawer, then test Ctrl+K jump to another program + Back/Forward history navigation
  window.ZL_CODE_VIEWER.close(false);
  S.renderProgramDetail = (p) => {
    S.setDetailRoute('programs', p.path, { label: p.name, kind: p.lang, run: () => {} });
  };
  S.openCmdPalette();
  S.cmdInput.value = 'CALCTAX';
  S.cmdInput.dispatchEvent({ type: 'input' });
  S.cmdInput.dispatchEvent({ type: 'keydown', key: 'Enter' });
  assert.strictEqual(S.cmdPal.hidden, true);
  assert.strictEqual(location.hash, '#view=programs&detail=cbl/CALCTAX.cbl');
  assert.deepStrictEqual(S.getActiveDetail(), { view: 'programs', param: 'cbl/CALCTAX.cbl' });

  // Browser Back returns to PAYROLL detail; Forward returns to CALCTAX detail
  history.back();
  assert.strictEqual(
    new URLSearchParams(location.hash.replace(/^#/, '')).get('detail'),
    'cbl/PAYROLL.cbl',
    `Back should return to PAYROLL, got: ${location.hash}`,
  );
  assert.deepStrictEqual(S.getActiveDetail(), { view: 'programs', param: 'cbl/PAYROLL.cbl' });

  history.forward();
  assert.strictEqual(location.hash, '#view=programs&detail=cbl/CALCTAX.cbl');
  assert.deepStrictEqual(S.getActiveDetail(), { view: 'programs', param: 'cbl/CALCTAX.cbl' });
})().catch((err) => { console.error(err); process.exit(1); });
"""
    )
    run_node(script)


def test_uat_task2_map_zoom_hud_share_url_and_camera_continuity() -> None:
    """UAT Task 2: Map #z-pct integer-percent dedupe, #z-fit.is-modified cue, getShareUrl(), and hasUserViewport()."""
    inter_js = (VIEWER_JS_DIR / "04-interactions.js").read_text("utf-8")
    boot_js = (VIEWER_JS_DIR / "08-boot-api.js").read_text("utf-8")
    chrome_css = (VIEWER_CSS_DIR / "02-layout-chrome.css").read_text("utf-8")

    # Extract exact zoom HUD + URL sharing functions directly from 04-interactions.js
    zoom_hud_slice = inter_js[
        inter_js.index("let lastZoomPct = null") : inter_js.index(
            "function scheduleTransform()"
        )
    ]
    share_slice = inter_js[
        inter_js.index("function getShareUrl()") : inter_js.index(
            "window.addEventListener('popstate'"
        )
    ]

    # Behavioral Node execution of real 04-interactions.js zoom HUD + getShareUrl + readHash
    node_script = (
        _SHELL_DOM_HARNESS
        + r"""
const zoomEl = makeEl('div', 'zoom');
const zFit = makeEl('button', 'z-fit');
zFit.title = 'Fit map to view (F)';
zoomEl.appendChild(zFit);
const vp = makeEl('g', 'viewport');
const svg = makeEl('svg');
const body = makeEl('body');
body.appendChild(zoomEl);
body.appendChild(svg);
globalThis.document = {
  body,
  createElement: (tag) => {
    const el = makeEl(tag);
    let _txt = '';
    el.textWrites = 0;
    Object.defineProperty(el, 'textContent', {
      get() { return _txt; },
      set(v) { el.textWrites += 1; _txt = String(v ?? ''); },
    });
    return el;
  },
};
const $ = (sel) => {
  if (sel === '#zoom') return zoomEl;
  if (sel === '#z-fit') return zFit;
  if (sel === '#z-pct') return zoomEl.querySelector('#z-pct');
  return null;
};
let fitCalls = 0;
function fit(animate) {
  fitCalls += 1;
  state.userViewport = false;
  state.t = { x: 0, y: 0, k: 1 };
  syncZoomHud();
}
const parentOf = new Map([
  ['area.billing', 'root'],
  ['f:cbl/PAYROLL.cbl', 'area.billing'],
]);
const state = {
  container: 'root',
  selected: null,
  prevMap: null,
  userViewport: false,
  layout: {},
  t: { x: 0, y: 0, k: 1 },
  viewports: new Map(),
};
globalThis.location = { href: 'http://127.0.0.1:4378/#view=map', hash: '#view=map' };
const copyCalls = [];
const toastCalls = [];
function copy(text) { copyCalls.push(text); return Promise.resolve(true); }
function toast(msg) { toastCalls.push(msg); }
globalThis.window = {};
"""
        + zoom_hud_slice
        + "\n"
        + share_slice
        + r"""
// 1. Initial sync creates #z-pct inside #zoom right after #z-fit
syncZoomHud();
const zPct = $('#z-pct');
assert(zPct, '#z-pct must be inserted into #zoom');
assert.strictEqual(zPct.parentNode, zoomEl);
assert.strictEqual(zFit.nextSibling, zPct);
assert.strictEqual(zPct.textContent, '100%');
assert.strictEqual(zFit.classList.contains('is-modified'), false);
assert.strictEqual(zFit.title, 'Fit map to view (F)');

// 2. Integer-percent deduplication: sub-percent scale changes produce ZERO textContent writes
const writesAt100 = zPct.textWrites;
state.t.k = 1.004;
applyTransform();
state.t.k = 0.996;
applyTransform();
state.t.k = 1.002;
applyTransform();
assert.strictEqual(
  zPct.textWrites,
  writesAt100,
  'Sub-percent animation frames rounding to same integer % must cause zero DOM churn',
);

// Crossing into a new integer percent updates once, then dedupes again
state.t.k = 1.25;
applyTransform();
assert.strictEqual(zPct.textContent, '125%');
assert.strictEqual(zPct.textWrites, writesAt100 + 1);
state.t.k = 1.253;
applyTransform();
assert.strictEqual(zPct.textWrites, writesAt100 + 1);

// 3. Modified viewport sets .is-modified + "Reset view (F)" cue on #z-fit and #z-pct
state.userViewport = true;
syncZoomHud();
assert.strictEqual(zFit.classList.contains('is-modified'), true);
assert.strictEqual(zFit.title, 'Reset view (F)');
assert.strictEqual(zFit.getAttribute('aria-label'), 'Reset view (F)');
assert.strictEqual(zPct.classList.contains('is-modified'), true);
assert.strictEqual(zPct.title, 'Reset view (F)');
assert.strictEqual(zPct.getAttribute('aria-label'), 'Zoom 125%, reset view');

// Clicking #z-pct resets camera via fit(true) and clears .is-modified
zPct.onclick();
assert.strictEqual(fitCalls, 1);
assert.strictEqual(state.userViewport, false);
assert.strictEqual(zFit.classList.contains('is-modified'), false);
assert.strictEqual(zFit.title, 'Fit map to view (F)');
assert.strictEqual(zPct.textContent, '100%');

// 4. getShareUrl() canonical URLs across overview, focused container/selection, transient q:answer, and preserved params
state.container = 'root';
state.selected = null;
location.hash = '';
assert.strictEqual(getShareUrl(), 'http://127.0.0.1:4378/#view=map');

state.container = 'area.billing';
state.selected = 'f:cbl/PAYROLL.cbl';
location.hash = '#tour=0&ask=host&code=cbl/PAYROLL.cbl&line=10&end=20';
const shared = getShareUrl();
const sp = new URLSearchParams(shared.split('#')[1]);
assert.strictEqual(sp.get('v'), 'area.billing');
assert.strictEqual(sp.get('s'), 'f:cbl/PAYROLL.cbl');
assert.strictEqual(sp.get('tour'), '0');
assert.strictEqual(sp.get('ask'), 'host');
assert.strictEqual(sp.get('code'), 'cbl/PAYROLL.cbl');
assert.strictEqual(sp.get('line'), '10');
assert.strictEqual(sp.get('end'), '20');

// Transient q:answer board falls back to state.prevMap
state.prevMap = { container: 'area.billing', selected: 'f:cbl/PAYROLL.cbl' };
state.container = 'q:answer';
state.selected = null;
location.hash = '';
const prevSp = new URLSearchParams(getShareUrl().split('#')[1]);
assert.strictEqual(prevSp.get('v'), 'area.billing');
assert.strictEqual(prevSp.get('s'), 'f:cbl/PAYROLL.cbl');

// readHash() accepts c= container alias alongside v=
location.hash = '#c=area.billing&s=f:cbl/PAYROLL.cbl';
assert.deepStrictEqual(readHash(), { v: 'area.billing', s: 'f:cbl/PAYROLL.cbl' });

// copyMapShareUrl() delegates to window.ZL_SHELL.copyShareLink() when present, else standalone copy()+toast()
let shellCopyCalls = 0;
window.ZL_SHELL = { copyShareLink: () => { shellCopyCalls += 1; } };
copyMapShareUrl();
assert.strictEqual(shellCopyCalls, 1);
assert.strictEqual(copyCalls.length, 0);

window.ZL_SHELL = null;
copyMapShareUrl();
(async () => {
  await Promise.resolve();
  assert.strictEqual(copyCalls.length, 1);
  assert.deepStrictEqual(toastCalls, ['Link copied to clipboard']);
})().catch((err) => { console.error(err); process.exit(1); });
"""
    )
    run_node(node_script)

    # Structural wiring checks on 08-boot-api.js, 04-interactions.js, and 02-layout-chrome.css
    assert "syncZoomHud();" in boot_js
    assert "shareBtn.id = 'btn-share';" in boot_js
    assert "copyMapShareUrl();" in boot_js
    assert (
        "$('#btn-panel').parentNode.insertBefore(shareBtn, $('#btn-panel'));" in boot_js
    )
    assert "getShareUrl," in boot_js
    assert (
        "{ label: 'Copy link to view', icon: 'copy', run: copyMapShareUrl }" in inter_js
    )
    assert "#zoom #z-pct {" in chrome_css
    assert "font-variant-numeric: tabular-nums;" in chrome_css
    assert "#zoom #z-fit.is-modified {" in chrome_css


def test_uat_task3_keyboard_shortcuts_modal_escape_hierarchy_and_list_nav() -> None:
    """UAT Task 3: ? Shortcuts modal open/close/focus-restore/input-guard, Escape hierarchy, and bindListKeyNav."""
    bundle = load_ui_files(
        "95-shell",
        ["00-context.js", "20-chrome.js", "90-router.js"],
        include_shared=True,
    )
    script = (
        _SHELL_DOM_HARNESS
        + """
const env = createShellEnv({ codeViewer: true, mobile: true });
"""
        + bundle
        + r"""
const S = window.ZL_SHELL;
S.registerView('programs', () => {
  S.main.innerHTML = '<input class="zl-search-input" id="zl-p-search" type="text"><div class="zl-list"><div class="zl-row" tabindex="0" data-id="A"></div><div class="zl-row" tabindex="0" data-id="B"></div></div>';
});
S.setView('programs');

// 1. Input guard: pressing '?' inside INPUT, TEXTAREA, SELECT, or contentEditable must NOT open modal
for (const tag of ['input', 'textarea', 'select']) {
  const fld = makeEl(tag);
  document.activeElement = fld;
  env.dispatchWin('keydown', { key: '?' });
  assert.strictEqual(S.isShortcutsModalOpen(), false, `? inside ${tag} must not open shortcuts modal`);
}
const editable = makeEl('div');
editable.isContentEditable = true;
document.activeElement = editable;
env.dispatchWin('keydown', { key: '?' });
assert.strictEqual(S.isShortcutsModalOpen(), false, '? inside contentEditable must not open shortcuts modal');

// 2. Opening '?' shortcuts modal from normal button stores focus, renders 4 groups, focuses close button
const triggerBtn = document.getElementById('zl-shortcuts-btn');
assert(triggerBtn, '#zl-shortcuts-btn must exist in sidebar footer');
triggerBtn.focus();
const openEv = env.dispatchWin('keydown', { key: '?' });
assert.strictEqual(openEv.defaultPrevented, true);
assert.strictEqual(S.isShortcutsModalOpen(), true);
assert.strictEqual(S.shortcutsModal.hidden, false);
env.flushRaf();
assert.strictEqual(S.shortcutsModal.classList.contains('is-open'), true);
const closeBtn = document.getElementById('zl-shortcuts-close');
assert.strictEqual(document.activeElement, closeBtn, 'Opening shortcuts modal must move focus to close button');
assert.strictEqual(S.shortcutsModal.querySelectorAll('.zl-shortcuts-group').length, 4);

// Tab focus trap inside modal stays within modal
const tabEv = env.dispatchWin('keydown', { key: 'Tab' });
assert.strictEqual(tabEv.defaultPrevented, true);
assert.strictEqual(document.activeElement, closeBtn);

// Pressing '?' again closes modal and restores focus to triggerBtn
env.setReducedMotion(true);
const toggleCloseEv = env.dispatchWin('keydown', { key: '?' });
assert.strictEqual(toggleCloseEv.defaultPrevented, true);
assert.strictEqual(S.isShortcutsModalOpen(), false);
assert.strictEqual(S.shortcutsModal.hidden, true);
assert.strictEqual(document.activeElement, triggerBtn, 'Closing shortcuts modal must restore focus');

// Clicking #zl-shortcuts-btn opens modal; Escape closes & restores focus; backdrop click closes & restores focus
triggerBtn.click();
assert.strictEqual(S.isShortcutsModalOpen(), true);
env.dispatchWin('keydown', { key: 'Escape' });
assert.strictEqual(S.isShortcutsModalOpen(), false);
assert.strictEqual(document.activeElement, triggerBtn);

triggerBtn.click();
assert.strictEqual(S.isShortcutsModalOpen(), true);
S.shortcutsModal.dispatchEvent({ type: 'click', target: S.shortcutsModal });
assert.strictEqual(S.isShortcutsModalOpen(), false);
assert.strictEqual(document.activeElement, triggerBtn);

// 3. Overlay guard: '?' ignored when cmd palette or code viewer is open
S.openCmdPalette();
env.dispatchWin('keydown', { key: '?' });
assert.strictEqual(S.isShortcutsModalOpen(), false, '? must be ignored while Ctrl+K palette is open');
S.closeCmdPalette(false);

window.ZL_CODE_VIEWER = { isOpen: () => true, handleKeydown: () => false };
document.activeElement = document.body;
env.dispatchWin('keydown', { key: '?' });
assert.strictEqual(S.isShortcutsModalOpen(), false, '? must be ignored while code viewer is open');
window.ZL_CODE_VIEWER = null;

// 4. Escape hierarchy: engine menu > shortcuts modal > cmd palette > mobile drawer > active detail
const engMenu = makeEl('div', 'zl-engine-menu');
engMenu.hidden = false;
let engClosed = 0;
S.engineMenu = engMenu;
S.closeEngineMenu = () => { engMenu.hidden = true; engClosed += 1; };

// Open mobile drawer + detail + shortcuts modal + engine menu simultaneously
S.setDetailRoute('programs', 'cbl/PAYROLL.cbl', { label: 'PAYROLL', kind: 'COBOL', run: () => {} });
document.documentElement.classList.remove('zl-side-collapsed'); // mobile drawer open
S.openShortcutsModal(triggerBtn);
engMenu.hidden = false;
engClosed = 0;

// Esc #1 -> closes engine menu only
env.dispatchWin('keydown', { key: 'Escape' });
assert.strictEqual(engClosed, 1);
assert.strictEqual(S.isShortcutsModalOpen(), true, 'Esc #1 must leave shortcuts modal open');

// Esc #2 -> closes shortcuts modal
env.dispatchWin('keydown', { key: 'Escape' });
assert.strictEqual(S.isShortcutsModalOpen(), false);

// Re-open mobile drawer -> Esc #3 closes mobile drawer before stepping back from detail
document.documentElement.classList.remove('zl-side-collapsed');
assert.strictEqual(S.isMobileDrawerOpen(), true);
env.dispatchWin('keydown', { key: 'Escape' });
assert.strictEqual(S.isMobileDrawerOpen(), false);
assert.deepStrictEqual(S.getActiveDetail(), { view: 'programs', param: 'cbl/PAYROLL.cbl' });

// Esc #4 -> steps back from active detail
document.activeElement = document.body;
env.dispatchWin('keydown', { key: 'Escape' });
assert.strictEqual(S.getActiveDetail(), null);

// 5. bindListKeyNav full keyboard traversal on list rows
const rows = S.main.querySelectorAll('.zl-row');
assert.strictEqual(rows.length, 2);
const opened = [];
S.bindListKeyNav(S.main, { rowSelector: '.zl-row', onActivate: (el) => opened.push(el.dataset.id) });
document.activeElement = S.main;
S.main.dispatchEvent({ type: 'keydown', key: 'ArrowDown' });
assert.strictEqual(document.activeElement, rows[0]);
S.main.dispatchEvent({ type: 'keydown', key: 'ArrowDown' });
assert.strictEqual(document.activeElement, rows[1]);
S.main.dispatchEvent({ type: 'keydown', key: 'Enter', target: rows[1] });
assert.deepStrictEqual(opened, ['B']);
"""
    )
    run_node(script)


def test_uat_task4_mobile_390px_sidebar_indicator_and_drawer_scrim() -> None:
    """UAT Task 4: Mobile (390px) #zl-sidebar transitionend + ResizeObserver indicator resync & overlay scrim."""
    bundle = load_ui_files(
        "95-shell",
        ["00-context.js", "20-chrome.js", "90-router.js"],
        include_shared=True,
    )
    chrome_css = (
        page.LUCILLE_UI / "95-shell" / "styles" / "20-shell-chrome.css"
    ).read_text("utf-8")

    # Structural CSS rules for mobile 390px drawer & single-line nav titles
    assert "white-space: nowrap;" in chrome_css
    assert "text-overflow: ellipsis;" in chrome_css
    assert ".zl-side-backdrop" in chrome_css
    assert "@media (max-width: 640px)" in chrome_css

    script = (
        _SHELL_DOM_HARNESS
        + """
const env = createShellEnv({ codeViewer: true, mobile: true, innerWidth: 390 });
"""
        + bundle
        + r"""
const S = window.ZL_SHELL;
S.registerView('programs', () => {});
S.setView('programs');
env.flushRaf();

const toggleBtn = document.getElementById('zl-sidebar-toggle');
const backdrop = document.getElementById('zl-side-backdrop');
const indicator = document.getElementById('zl-nav-indicator');
const navEl = S.sidebar.querySelector('.zl-nav');
const progBtn = S.sidebar.querySelector('.zl-nav-item[data-view="programs"]');

assert(toggleBtn && backdrop && indicator && navEl && progBtn);

// 1. At 390px mobile boot, sidebar starts collapsed and scrim is hidden
assert.strictEqual(document.documentElement.classList.contains('zl-side-collapsed'), true);
assert.strictEqual(document.documentElement.classList.contains('zl-side-drawer-open'), false);
assert.strictEqual(backdrop.hidden, true);

// 2. Expanding sidebar on mobile opens overlay drawer scrim
toggleBtn.click();
assert.strictEqual(document.documentElement.classList.contains('zl-side-collapsed'), false);
assert.strictEqual(document.documentElement.classList.contains('zl-side-drawer-open'), true);
assert.strictEqual(backdrop.hidden, false);
env.flushRaf();
assert.strictEqual(backdrop.classList.contains('is-open'), true);

// 3. After mobile expand, active item geometry shifts (e.g. unwrapped labels) -> #zl-sidebar transitionend re-syncs indicator
progBtn.offsetTop = 148;
progBtn.offsetHeight = 44;
// Child element transitionend or unrelated property must NOT move indicator
const prevTransform = indicator.style.transform;
S.sidebar.dispatchEvent({ type: 'transitionend', target: progBtn, propertyName: 'width' });
env.flushRaf();
assert.strictEqual(indicator.style.transform, prevTransform, 'Child transitionend must be ignored');

S.sidebar.dispatchEvent({ type: 'transitionend', target: S.sidebar, propertyName: 'opacity' });
env.flushRaf();
assert.strictEqual(indicator.style.transform, prevTransform, 'Unrelated property transitionend must be ignored');

// Width transitionend on #zl-sidebar schedules rAF and realigns indicator to new geometry
S.sidebar.dispatchEvent({ type: 'transitionend', target: S.sidebar, propertyName: 'width' });
env.flushRaf();
assert.strictEqual(indicator.style.transform, 'translateY(154px)');
assert.strictEqual(indicator.style.height, '32px');
assert.strictEqual(indicator.classList.contains('is-visible'), true);

// 4. ResizeObserver attached to .zl-nav also re-syncs indicator when layout geometry updates
const navObs = env.resizeObservers.find((o) => o.targets.includes(navEl));
assert(navObs, 'ResizeObserver must observe .zl-nav');
progBtn.offsetTop = 204;
progBtn.offsetHeight = 40;
navObs.cb([{ target: navEl }]);
env.flushRaf();
assert.strictEqual(indicator.style.transform, 'translateY(210px)');
assert.strictEqual(indicator.style.height, '28px');

// 5. Clicking overlay drawer scrim closes drawer
env.setReducedMotion(true);
backdrop.click();
assert.strictEqual(document.documentElement.classList.contains('zl-side-collapsed'), true);
assert.strictEqual(document.documentElement.classList.contains('zl-side-drawer-open'), false);
assert.strictEqual(backdrop.hidden, true);

// Re-open and press Escape -> closes drawer and restores focus to #zl-sidebar-toggle
toggleBtn.click();
assert.strictEqual(S.isMobileDrawerOpen(), true);
env.dispatchWin('keydown', { key: 'Escape' });
assert.strictEqual(S.isMobileDrawerOpen(), false);
assert.strictEqual(document.activeElement, toggleBtn);
"""
    )
    run_node(script)


def test_uat_task5_reduced_motion_and_enterprise_chunked_rendering() -> None:
    """UAT Task 5: Cancelable rAF S.renderChunkedRows, S.renderSkeletonLines, and >80-row CRUD chunking & cancellation."""
    shell_bundle = load_ui_files(
        "95-shell",
        ["00-context.js", "20-chrome.js", "90-router.js"],
        include_shared=True,
    )
    crud_bundle = load_ui_files(
        "96-crud-impact",
        ["10-index.js", "20-panel.js", "30-crud-model.js", "40-crud-view.js"],
        include_shared=False,
    )

    # Programs & Resources page by PAGE_SIZE=10 (<=80) so dead chunking branches were removed;
    # S.renderChunkedRows lives in 00-context.js and is wired into 40-crud-view.js (>80-row pages).
    ctx_js = load_ui_text("95-shell/00-context.js")
    crud_view_js = load_ui_text("96-crud-impact/40-crud-view.js")
    programs_js = load_ui_text("95-shell/32-view-programs.js")
    resources_js = load_ui_text("95-shell/33-view-resources.js")
    assert "function renderChunkedRows(" in ctx_js
    assert "window.ZL_SHELL?.renderChunkedRows" in crud_view_js
    assert "S.renderChunkedRows(" not in programs_js
    assert "S.renderChunkedRows(" not in resources_js

    script = (
        _SHELL_DOM_HARNESS
        + r"""
// Build an enterprise-scale CRUD fixture: 33 jobs x 3 DDs = 99 rows (>80 CHUNK_THRESHOLD, fits 1 page cleanly)
const crudStores = [
  { name: 'PROD.CUST.MASTER', kind: 'dataset', dataset_type: 'VSAM' },
  { name: 'PROD.ACCT.LEDGER', kind: 'table', dataset_type: 'DB2' },
];
const crudMembers = [];
const crudCells = [];
const crudSteps = [];
const files = [];
for (let m = 0; m < 33; m += 1) {
  const jname = `JOB${String(m).padStart(3, '0')}`;
  const ref = `f:jcl/${jname}.jcl`;
  files.push({ p: `jcl/${jname}.jcl`, name: jname, l: 'jcl', kind: 'job', d: `Job ${m}`, loc: 30 });
  crudMembers.push({ ref, name: jname, kind: 'job' });
  const storeIdx = m % 2;
  crudCells.push([m, storeIdx, 'RU']);
  crudSteps.push({
    member: m,
    job: jname,
    step: 'STEP1',
    program: 'PGMA',
    cells: [{
      store: storeIdx,
      dds: [
        { dd: 'DD1', disp: 'SHR', letters: 'R', line: 10 },
        { dd: 'DD2', disp: 'SHR', letters: 'U', line: 11 },
        { dd: 'DD3', disp: 'OLD', letters: 'U', line: 12 },
      ],
    }],
  });
}
const env = createShellEnv({
  codeViewer: true,
  graph: {
    project: { name: 'EnterpriseBank' },
    files,
    nodes: [],
    links: [],
    routes: [],
    flows: [],
    datasets: [],
    screens: [],
    crud: { stores: crudStores, members: crudMembers, cells: crudCells, steps: crudSteps },
  },
});
"""
        + shell_bundle
        + "\n"
        + crud_bundle
        + r"""
const S = window.ZL_SHELL;

// 1. S.renderSkeletonLines builds accessible shimmer container
const skel = S.renderSkeletonLines(5);
assert.strictEqual(skel.classList.contains('zl-skeleton'), true);
assert.strictEqual(skel.getAttribute('role'), 'status');
assert.strictEqual(skel.getAttribute('aria-busy'), 'true');
assert.strictEqual(skel.querySelectorAll('.zl-skeleton-line').length, 5);

// 2. S.renderChunkedRows: first 80 rows sync, remainder streamed via rAF, cancelable
const box = makeEl('div');
const items200 = Array.from({ length: 200 }, (_, i) => i);
const chunksSeen = [];
let doneCount = 0;
S.renderChunkedRows(box, items200, (n) => `<div class="zl-item" data-n="${n}"></div>`, {
  onChunk: (cur, tot) => chunksSeen.push([cur, tot]),
  onDone: () => { doneCount += 1; },
});
assert.strictEqual(box.querySelectorAll('.zl-item').length, 80, 'First 80 rows must render synchronously');
assert.deepStrictEqual(chunksSeen, [[80, 200]]);
assert.strictEqual(doneCount, 0);

env.stepRaf();
assert.strictEqual(box.querySelectorAll('.zl-item').length, 160);
assert.deepStrictEqual(chunksSeen, [[80, 200], [160, 200]]);
assert.strictEqual(doneCount, 0);

env.stepRaf();
assert.strictEqual(box.querySelectorAll('.zl-item').length, 200);
assert.deepStrictEqual(chunksSeen, [[80, 200], [160, 200], [200, 200]]);
assert.strictEqual(doneCount, 1);

// Cancellation immediately stops pending rAF frames
const box2 = makeEl('div');
let cancelledDone = 0;
const handle = S.renderChunkedRows(box2, items200, (n) => `<div class="zl-item" data-n="${n}"></div>`, {
  onDone: () => { cancelledDone += 1; },
});
assert.strictEqual(box2.querySelectorAll('.zl-item').length, 80);
handle.cancel();
env.flushRaf();
assert.strictEqual(box2.querySelectorAll('.zl-item').length, 80, 'Cancelled chunk render must not append more rows');
assert.strictEqual(cancelledDone, 0);

// Disconnected container halts pending rAF frames
const box3 = makeEl('div');
S.renderChunkedRows(box3, items200, (n) => `<div class="zl-item" data-n="${n}"></div>`);
assert.strictEqual(box3.querySelectorAll('.zl-item').length, 80);
box3.isConnected = false;
env.flushRaf();
assert.strictEqual(box3.querySelectorAll('.zl-item').length, 80, 'Disconnected container must halt chunked streaming');

// 3. CRUD Matrix >80-row chunking preserves rowspan member groups & cancels on filter change
const api = {
  setView: S.setView,
  openInMap: S.openInMap,
  openCode: S.openCode,
  searchBoxHtml: S.searchBoxHtml,
  bindSearchBox: S.bindSearchBox,
  pageOf: S.pageOf,
  pagerHtml: S.pagerHtml,
  bindPager: S.bindPager,
};
// Check pure table model produces >1 chunk and keeps 3-row member groups intact (rowspan="3")
const model = window.ZL_CRUD.filteredModel();
const tbl = window.ZL_CRUD.renderJobFocusedTable(model.groups, model.stores, api);
assert(tbl.bodyChunks.length > 1, `Expected >1 CRUD body chunks for ${tbl.rowCount} rows`);
for (const chunkHtml of tbl.bodyChunks) {
  const trCount = (chunkHtml.match(/<tr\b/g) || []).length;
  assert.strictEqual(trCount % 3, 0, 'Chunk boundaries must never split a 3-row rowspan member group');
}

// Render CRUD view -> first chunk synchronous (81 rows), rest (18 rows) pending on rAF
env.flushRaf();
window.ZL_CRUD.renderCrud(S.main, api);
const tbody1 = S.main.querySelector('#zl-crud-wrap tbody');
assert(tbody1, 'CRUD table tbody must be mounted');
const syncRows = tbody1.querySelectorAll('tr').length;
assert.strictEqual(syncRows, 81, `Expected 81 sync rows (27 3-row groups), got ${syncRows}`);

// Mid-stream filter click (DB2 tables only) cancels the in-flight chunk render immediately!
const db2Btn = S.main.querySelector('button[data-kind="table"]');
assert(db2Btn, 'DB2 filter pill must exist');
db2Btn.click();
env.flushRaf();
const tbody2 = S.main.querySelector('#zl-crud-wrap tbody');
// 16 odd-indexed jobs x 3 rows = 48 rows (below chunk threshold, renders cleanly with zero stale VSAM rows)
assert.strictEqual(
  tbody2.querySelectorAll('tr').length,
  48,
  'Filter change mid-stream must cancel prior chunked render without appending stale rows',
);
"""
    )
    run_node(script)


def test_daily_workflow_pinned_watchlist_and_share_link_toast() -> None:
    """Daily workflow: Pinned Watchlist (persistence, sidebar, Ctrl+K), Copy-Link & Toast, and Detail action hooks."""
    bundle = load_ui_files(
        "95-shell",
        ["00-context.js", "20-chrome.js", "90-router.js"],
        include_shared=True,
    )

    # Structural check: Program Detail, Resource Detail, and 3270 Screen Detail mount Pin + Copy-Link
    for rel in (
        "95-shell/32-view-programs.js",
        "95-shell/33-view-resources.js",
        "95-shell/35b-screen-3270.js",
    ):
        src = load_ui_text(rel)
        assert "zl-detail-actions-right" in src, (
            f"{rel} missing .zl-detail-actions-right"
        )
        assert "S.renderPinButton?." in src, f"{rel} missing S.renderPinButton"
        assert "S.renderCopyLinkButton?." in src, (
            f"{rel} missing S.renderCopyLinkButton"
        )

    script = (
        _SHELL_DOM_HARNESS
        + """
const sharedStorage = new Map();
const env = createShellEnv({
  codeViewer: true,
  storage: sharedStorage,
  getShareUrl: () => 'http://127.0.0.1:4378/#v=area.billing&s=f%3Acbl%2FPAYROLL.cbl',
});
"""
        + bundle
        + r"""
const S = window.ZL_SHELL;

// 1. Pinned Watchlist starts empty and #zl-side-pinned is hidden
const pinnedSec = document.getElementById('zl-side-pinned');
const pinnedCount = document.getElementById('zl-side-pinned-count');
const pinnedToggle = document.getElementById('zl-side-pinned-toggle');
const pinnedList = document.getElementById('zl-side-pinned-list');
assert(pinnedSec && pinnedCount && pinnedToggle && pinnedList);
assert.deepStrictEqual(S.getPinnedItems(), []);
assert.strictEqual(pinnedSec.hidden, true, '#zl-side-pinned must be hidden when 0 items are pinned');

// 2. Pin an item -> persists under repo-scoped localStorage key, updates sidebar, notifies subscriber & toast
const subSnapshots = [];
const unsub = S.onPinnedChange((items) => subSnapshots.push(items.length));
const item = {
  key: 'file:cbl/PAYROLL.cbl',
  label: 'PAYROLL',
  sub: 'cbl/PAYROLL.cbl',
  kind: 'COBOL',
  view: 'programs',
  detail: 'cbl/PAYROLL.cbl',
  codePath: 'cbl/PAYROLL.cbl',
};
assert.strictEqual(S.togglePin(item), true);
assert.strictEqual(S.isPinned(item.key), true);
assert.strictEqual(S.getPinnedItems().length, 1);
assert.strictEqual(subSnapshots[0], 1);
assert.strictEqual(pinnedSec.hidden, false);
assert.strictEqual(pinnedCount.textContent, '1');
assert(sharedStorage.has('zl-pinned-items:v1:demoapp'), 'Pinned items must persist under repo-scoped key');
assert.strictEqual(JSON.parse(sharedStorage.get('zl-pinned-items:v1:demoapp'))[0].label, 'PAYROLL');

const toastEl = document.getElementById('zl-shell-toast');
assert(toastEl && toastEl.hidden === false);
assert.strictEqual(toastEl.getAttribute('role'), 'status');
assert.strictEqual(toastEl.getAttribute('aria-live'), 'polite');
assert.strictEqual(toastEl.textContent, 'Pinned PAYROLL');

// Collapse/expand sidebar pinned section
pinnedToggle.click();
assert.strictEqual(pinnedList.hidden, true);
assert.strictEqual(pinnedToggle.getAttribute('aria-expanded'), 'false');
pinnedToggle.click();
assert.strictEqual(pinnedList.hidden, false);
assert.strictEqual(pinnedToggle.getAttribute('aria-expanded'), 'true');

// 3. Ctrl+K surfaces Pinned section at top on empty query & matching query + [data-cmd-pin] toggle
S.openCmdPalette();
const cmdResults = document.getElementById('zl-cmd-results');
assert(cmdResults.innerHTML.includes('Pinned · COBOL'), 'Ctrl+K must surface Pinned section on empty query');
S.cmdInput.value = 'PAYROLL';
S.cmdInput.dispatchEvent({ type: 'input' });
assert(cmdResults.innerHTML.includes('Pinned · COBOL'), 'Ctrl+K must surface Pinned item on matching query');
const cmdPinBtn = cmdResults.querySelector('[data-cmd-pin]');
assert(cmdPinBtn && cmdPinBtn.getAttribute('aria-pressed') === 'true');
cmdPinBtn.click();
assert.strictEqual(S.isPinned(item.key), false, 'Clicking [data-cmd-pin] must unpin item');
assert.strictEqual(pinnedSec.hidden, true, '#zl-side-pinned must hide again when last item is unpinned');
S.closeCmdPalette(false);

// 4. renderPinButton toggles aria-pressed, .is-pinned, and label; sidebar [data-pin-go] opens item
const pinBtn = S.renderPinButton(item);
document.body.appendChild(pinBtn);
assert.strictEqual(pinBtn.getAttribute('aria-pressed'), 'false');
pinBtn.click();
assert.strictEqual(pinBtn.getAttribute('aria-pressed'), 'true');
assert.strictEqual(pinBtn.classList.contains('is-pinned'), true);
assert.strictEqual(pinBtn.querySelector('.zl-pin-label').textContent, 'Pinned');

let openedProg = null;
S.renderProgramDetail = (p) => { openedProg = p; };
const goBtn = pinnedList.querySelector('[data-pin-go="0"]');
assert(goBtn, 'Sidebar pinned item button must exist');
goBtn.click();
assert(openedProg && openedProg.path === 'cbl/PAYROLL.cbl', 'Clicking pinned sidebar item must open detail');

// Clicking sidebar × unpins and syncs mounted pin button automatically
const rmBtn = pinnedList.querySelector('[data-pin-rm="0"]');
assert(rmBtn);
rmBtn.click();
assert.strictEqual(S.isPinned(item.key), false);
assert.strictEqual(pinBtn.getAttribute('aria-pressed'), 'false');
assert.strictEqual(pinnedSec.hidden, true);
unsub();

// Re-pin so we can verify persistence across fresh shell boot below
S.togglePin(item);

// 5. S.copyShareLink & S.showToast & S.renderCopyLinkButton
const clipboardWrites = [];
Object.defineProperty(globalThis, 'navigator', {
  configurable: true,
  value: {
    clipboard: {
      writeText: async (txt) => { clipboardWrites.push(txt); },
    },
  },
});

(async () => {
  // On map view -> delegates to window.Floorplan.getShareUrl()
  S.setView('map');
  const okMap = await S.copyShareLink();
  assert.strictEqual(okMap, true);
  assert.strictEqual(
    clipboardWrites[0],
    'http://127.0.0.1:4378/#v=area.billing&s=f%3Acbl%2FPAYROLL.cbl',
  );
  assert.strictEqual(toastEl.textContent, 'Link copied to clipboard');

  // On shell view -> copies window.location.href
  S.registerView('programs', () => {});
  S.setView('programs');
  const okProg = await S.copyShareLink();
  assert.strictEqual(okProg, true);
  assert.strictEqual(clipboardWrites[1], 'http://127.0.0.1:4378/#view=programs');

  // Fallback to textarea + document.execCommand('copy') when navigator.clipboard fails
  navigator.clipboard.writeText = async () => { throw new Error('denied'); };
  const okFallback = await S.copyShareLink({ toastMessage: 'Copied fallback' });
  assert.strictEqual(okFallback, true);
  assert.deepStrictEqual(env.execCommandCalls, ['copy']);
  assert.strictEqual(toastEl.textContent, 'Copied fallback');
  assert.strictEqual(document.querySelectorAll('textarea').length, 0, 'Temporary textarea must be removed');

  // renderCopyLinkButton updates label to 'Copied' and adds .is-copied
  const copyBtn = S.renderCopyLinkButton({ label: 'Copy link' });
  copyBtn.click();
  await new Promise((r) => setTimeout(r, 10));
  assert.strictEqual(copyBtn.classList.contains('is-copied'), true);
  assert.strictEqual(copyBtn.querySelector('.zl-btn-label').textContent, 'Copied');
})().catch((err) => { console.error(err); process.exit(1); });
"""
    )
    run_node(script)

    # Verify fresh shell boot restores persisted pinned items from localStorage
    reload_script = (
        _SHELL_DOM_HARNESS
        + r"""
const preloaded = new Map([
  ['zl-pinned-items:v1:demoapp', JSON.stringify([
    { key: 'file:cbl/PAYROLL.cbl', label: 'PAYROLL', sub: 'cbl/PAYROLL.cbl', kind: 'COBOL', view: 'programs', detail: 'cbl/PAYROLL.cbl' },
  ])],
]);
createShellEnv({ codeViewer: true, storage: preloaded });
"""
        + bundle
        + r"""
const S = window.ZL_SHELL;
assert.strictEqual(S.getPinnedItems().length, 1);
assert.strictEqual(S.isPinned('file:cbl/PAYROLL.cbl'), true);
assert.strictEqual(document.getElementById('zl-side-pinned').hidden, false);
assert.strictEqual(document.getElementById('zl-side-pinned-count').textContent, '1');
"""
    )
    run_node(reload_script)


def test_daily_workflow_home_role_cards_and_dismissible_ai_pills() -> None:
    """Daily workflow: Home role quick-start cards + dismissible AI-CLI pills on Home and Map."""
    home_bundle = load_ui_files(
        "95-shell",
        ["00-context.js", "20-chrome.js", "30-view-home.js", "90-router.js"],
        include_shared=True,
    )

    # 1. Behavioral Node test for Home role cards + Home dismissible AI-CLI notice pill (zl-hide-ai-hint:v1)
    home_script = (
        _SHELL_DOM_HARNESS
        + r"""
const storage = new Map();
const env = createShellEnv({
  codeViewer: true,
  storage,
  server: { token: 'tok-home', cli: false, engine: null },
  graph: {
    project: { name: 'CardDemo' },
    files: [
      { p: 'cbl/CBACT01C.cbl', name: 'CBACT01C', l: 'cobol', d: 'Account inquiry', loc: 420 },
      { p: 'cbl/CBTRN02C.cbl', name: 'CBTRN02C', l: 'cobol', d: 'Transaction posting', loc: 980 },
    ],
    nodes: [{ id: 'area.accounts', label: 'Accounts', summary: 'Account management' }],
    links: [{ a: 'f:cbl/CBTRN02C.cbl', b: 'n:ext.datasets.TRANSACT', k: 'data', w: 5 }],
    routes: [{ p: 'CC00', f: 'cbl/CBACT01C.cbl', d: 'Sign-on screen' }],
    flows: [],
    datasets: [{ name: 'PROD.TRANSACT', kind: 'VSAM', readers: ['CBACT01C'], writers: ['CBTRN02C'] }],
    screens: [],
    architect: { hot: [{ ref: 'f:cbl/CBTRN02C.cbl', cc: 42 }] },
    lineage: {
      stores: [{ name: 'PROD.TRANSACT', kind: 'dataset' }],
      edges: [{ s: 0, m: 0 }],
    },
    crud: {
      stores: [{ name: 'PROD.TRANSACT', kind: 'dataset' }],
      members: [{ ref: 'f:cbl/CBTRN02C.cbl', name: 'CBTRN02C', kind: 'program' }],
      cells: [[0, 0, 'RU']],
    },
  },
});
const lineageOpens = [];
const impactOpens = [];
const progOpens = [];
window.ZL_OPEN_LINEAGE = (name, kind) => lineageOpens.push({ name, kind });
window.ZL_OPEN_IMPACT = (target) => impactOpens.push(target);
"""
        + home_bundle
        + r"""
const S = window.ZL_SHELL;
S.renderProgramDetail = (p) => progOpens.push(p);
S.setView('home', { force: true });

// Role quick-start cards: 3 cards (analyst, developer, architect) targeting real graph entities
const cards = S.main.querySelectorAll('.zl-role-card');
assert.strictEqual(cards.length, 3, 'Expected 3 data-driven role quick-start cards');
assert.deepStrictEqual(
  cards.map((c) => c.dataset.roleKind),
  ['analyst', 'developer', 'architect'],
);

// Clicking each role card navigates to its real target
cards[0].click();
assert.deepStrictEqual(lineageOpens, [{ name: 'PROD.TRANSACT', kind: 'dataset' }]);

cards[2].click();
assert.deepStrictEqual(impactOpens, [0]);

cards[1].click();
assert.strictEqual(progOpens.length, 1);
assert.strictEqual(progOpens[0].name, 'CBTRN02C');
assert.strictEqual(S.getCurrentView(), 'programs');

// Re-render Home to test dismissible AI-CLI offline pill (zl-hide-ai-hint:v1)
S.setView('home', { force: true });
const aiWrap = document.getElementById('zl-ai-offline-wrap');
const aiToggle = document.getElementById('zl-ai-hint-toggle');
const aiPop = document.getElementById('zl-ai-hint-pop');
const aiDismiss = document.getElementById('zl-ai-hint-dismiss');
assert(aiWrap && aiToggle && aiPop && aiDismiss, 'Offline AI-CLI pill must render when cli is absent');
assert.strictEqual(aiPop.hidden, true);
assert.strictEqual(aiToggle.getAttribute('aria-expanded'), 'false');

aiToggle.click();
assert.strictEqual(aiPop.hidden, false);
assert.strictEqual(aiToggle.getAttribute('aria-expanded'), 'true');

aiDismiss.click();
assert.strictEqual(aiWrap.hidden, true);
assert.strictEqual(storage.get('zl-hide-ai-hint:v1'), '1');

// Re-rendering Home respects zl-hide-ai-hint:v1 persistence
S.setView('home', { force: true });
assert.strictEqual(document.getElementById('zl-ai-offline-wrap'), null, 'Dismissed AI pill must stay hidden on re-render');
"""
    )
    run_node(home_script)

    # 2. Behavioral Node test for Map compact dismissible AI-CLI notice pill in 07-ask.js (zl-hide-map-ai-hint:v1)
    ask_js = (VIEWER_JS_DIR / "07-ask.js").read_text("utf-8")
    pill_slice = ask_js[
        ask_js.index("const AI_HINT_HIDE_KEY =") : ask_js.index("function setEngine(")
    ]
    map_pill_script = (
        _SHELL_DOM_HARNESS
        + r"""
const env = createShellEnv();
const warn = makeEl('div', 'ask-warn');
env.body.appendChild(warn);
const AGENT = { id: 'claude', cli: 'Claude Code CLI', docs: 'https://example.test' };
const WARNINGS = {
  no_engine: 'Run <code>lu floorplan serve</code>.',
  cli_missing: 'Requires <b>Claude Code CLI</b>.',
  cli_tip: 'Tip',
};
const h = (s) => String(s ?? '');
const copy = () => Promise.resolve(true);
"""
        + pill_slice
        + r"""
// Initial cli_missing renders compact pill (not expanded, not dismissed)
setWarning('cli_missing');
assert.strictEqual(warn.hidden, false);
assert.strictEqual(warn.classList.contains('compact'), true);
assert.strictEqual(warn.classList.contains('expanded'), false);
assert.strictEqual(warn.classList.contains('is-dismissed'), false);

const toggle = warn.querySelector('.aw-toggle');
const detail = warn.querySelector('.aw-detail');
const closeBtn = warn.querySelector('[data-dismiss-hint]');
assert(toggle && detail && closeBtn);
assert.strictEqual(detail.hidden, true);
assert.strictEqual(toggle.getAttribute('aria-expanded'), 'false');

// Click expands setup instructions
toggle.click();
assert.strictEqual(detail.hidden, false);
assert.strictEqual(warn.classList.contains('expanded'), true);
assert.strictEqual(toggle.getAttribute('aria-expanded'), 'true');

// Escape collapses setup instructions and restores focus to .aw-toggle
const escEv = { type: 'keydown', key: 'Escape' };
warn.dispatchEvent(escEv);
assert.strictEqual(escEv.defaultPrevented, true);
assert.strictEqual(detail.hidden, true);
assert.strictEqual(warn.classList.contains('expanded'), false);
assert.strictEqual(toggle.getAttribute('aria-expanded'), 'false');
assert.strictEqual(document.activeElement, toggle);

// Dismissing sets zl-hide-map-ai-hint:v1 and hides pill
closeBtn.click();
assert.strictEqual(env.storageMap.get('zl-hide-map-ai-hint:v1'), '1');
assert.strictEqual(warn.classList.contains('is-dismissed'), true);
assert.strictEqual(warn.hidden, true);

// MutationObserver guard prevents 10-map-chrome.js (askWarn.hidden = ok) from resurfacing dismissed offline notice
const obs = env.mutationObservers.find((o) => o.target === warn);
assert(obs, 'MutationObserver must observe #ask-warn hidden attribute');
warn.hidden = false;
obs.cb([{ type: 'attributes', attributeName: 'hidden', target: warn }]);
assert.strictEqual(warn.hidden, true, 'MutationObserver must keep dismissed offline pill hidden');

// Re-calling setWarning('cli_missing') honors persisted dismissal
setWarning('cli_missing');
assert.strictEqual(warn.hidden, true);
assert.strictEqual(warn.classList.contains('is-dismissed'), true);
"""
    )
    run_node(map_pill_script)

    # Structural check on ui/80-ask.js offline guard & toast
    ui_ask_js = load_ui_text("80-ask.js")
    assert "const AI_HINT_HIDE_KEY = 'zl-hide-map-ai-hint:v1';" in ui_ask_js
    assert "!input.disabled &&" in ui_ask_js
    assert "AI Ask is offline" in ui_ask_js


def test_daily_workflow_source_errors_and_code_loading_skeletons() -> None:
    """Daily workflow: Actionable /api/source HTTP 403 & 404 copy and .zl-code-skeleton in 98-code-viewer.js & 99-code-search.js."""
    cv_src = load_ui_text("98-code-viewer.js")
    cs_src = load_ui_text("99-code-search.js")

    # 1. Behavioral Node test for 98-code-viewer.js loading skeleton + actionable 403 / 404 / disabled error copy
    cv_script = (
        _SHELL_DOM_HARNESS
        + r"""
const env = createShellEnv({
  codeViewer: true,
  server: { token: 'tok-cv', codeViewer: true, source: true },
});
window.Floorplan.info = (id) => {
  const f = window.Floorplan.graph.files.find((x) => 'f:' + x.p === id);
  return f ? { type: 'file', name: f.name, f, path: f.p } : { type: 'node', name: id };
};

let pendingResolve = null;
let nextResponder = null;
globalThis.fetch = () => new Promise((resolve) => {
  if (nextResponder) {
    const fn = nextResponder;
    nextResponder = null;
    pendingResolve = () => resolve(fn());
  } else {
    pendingResolve = () => resolve({ ok: false, status: 500, headers: { get: () => null }, text: async () => '' });
  }
});
"""
        + cv_src
        + r"""
(async () => {
  const CV = window.ZL_CODE_VIEWER;
  assert(CV, 'ZL_CODE_VIEWER must initialize');
  const drawer = document.getElementById('zl-code-drawer');
  const viewport = drawer.querySelector('[data-role="viewport"]');
  assert(viewport, 'Code viewer viewport must exist');

  // Case A: While /api/source fetch is pending, .zl-code-skeleton loading skeleton renders
  nextResponder = () => ({
    ok: false,
    status: 403,
    headers: { get: () => null },
    json: async () => { throw new Error('empty body'); },
    text: async () => '',
  });
  CV.open('cbl/PAYROLL.cbl', { line: 1 });
  assert(
    viewport.innerHTML.includes('class="zl-code-skeleton"'),
    'Pending /api/source fetch must render .zl-code-skeleton',
  );
  assert(viewport.innerHTML.includes('aria-busy="true"'));
  assert(viewport.innerHTML.includes('zl-code-skeleton-row'));

  // Resolve with non-JSON HTTP 403 (e.g. stale token / Host-Origin mismatch) -> actionable copy + Reload + Retry
  pendingResolve();
  await new Promise((r) => setTimeout(r, 20));
  assert(viewport.innerHTML.includes('Source access blocked (HTTP 403)'));
  assert(viewport.innerHTML.includes('lu floorplan serve &lt;repo&gt; --code-viewer'));
  assert(viewport.innerHTML.includes('data-act="reload-page"'));
  assert(viewport.innerHTML.includes('data-act="retry"'));

  // Case B: HTTP 403 policy forbidden JSON -> explains --out / security policy, no Reload/Retry
  CV.clearCache();
  nextResponder = () => ({
    ok: false,
    status: 403,
    headers: { get: () => 'application/json' },
    json: async () => ({ code: 'forbidden', error: 'Path excluded' }),
    text: async () => JSON.stringify({ code: 'forbidden', error: 'Path excluded' }),
  });
  CV.open('cbl/CALCTAX.cbl', { line: 1 });
  pendingResolve();
  await new Promise((r) => setTimeout(r, 20));
  assert(viewport.innerHTML.includes('Source access blocked (HTTP 403)'));
  assert(viewport.innerHTML.includes('--out'));
  assert(viewport.innerHTML.includes('lu floorplan serve &lt;repo&gt; --code-viewer'));
  assert(!viewport.innerHTML.includes('data-act="reload-page"'));

  // Case C: HTTP 404 not_found -> preserves 'File not found on disk' + actionable serve command
  CV.clearCache();
  nextResponder = () => ({
    ok: false,
    status: 404,
    headers: { get: () => 'application/json' },
    json: async () => ({ code: 'not_found', error: 'Missing' }),
    text: async () => JSON.stringify({ code: 'not_found', error: 'Missing' }),
  });
  CV.open('cbl/PAYROLL.cbl', { line: 1 });
  pendingResolve();
  await new Promise((r) => setTimeout(r, 20));
  assert(viewport.innerHTML.includes('File not found on disk'));
  assert(viewport.innerHTML.includes('lu floorplan serve --code-viewer'));

  // Case D: HTTP 404 disabled -> explains live code viewer disabled + --code-viewer command
  CV.clearCache();
  nextResponder = () => ({
    ok: false,
    status: 404,
    headers: { get: () => 'application/json' },
    json: async () => ({ code: 'disabled', error: 'Disabled' }),
    text: async () => JSON.stringify({ code: 'disabled', error: 'Disabled' }),
  });
  CV.open('cbl/CALCTAX.cbl', { line: 1 });
  pendingResolve();
  await new Promise((r) => setTimeout(r, 20));
  assert(viewport.innerHTML.includes('Live code viewer disabled'));
  assert(viewport.innerHTML.includes('lu floorplan serve --code-viewer'));
})().catch((err) => { console.error(err); process.exit(1); });
"""
    )
    run_node(cv_script)

    # 2. Behavioral Node test for 99-code-search.js loading skeleton during live /api/source/grep fetch
    cs_script = (
        _SHELL_DOM_HARNESS
        + r"""
const env = createShellEnv({
  codeViewer: true,
  server: { token: 'tok-cs', codeViewer: true, sourceGrep: true },
});
let resolveGrep = null;
globalThis.fetch = () => new Promise((resolve) => {
  resolveGrep = () => resolve({
    ok: true,
    status: 200,
    json: async () => ({
      query: 'PAYROLL',
      results: [{
        path: 'cbl/PAYROLL.cbl',
        name: 'PAYROLL',
        language: 'COBOL',
        totalInFile: 1,
        matches: [{ line: 12, text: '       PROGRAM-ID. PAYROLL.', start: 19, end: 26 }],
      }],
      totalMatches: 1,
      filesMatched: 1,
    }),
  });
});
"""
        + cs_src
        + r"""
(async () => {
  assert(window.ZL_CODE_SEARCH, 'ZL_CODE_SEARCH must initialize');
  window.ZL_CODE_SEARCH.open('PAYROLL');
  const modal = document.getElementById('zl-code-search');
  const results = modal.querySelector('[data-role="results"]');
  assert(results, 'Code search results container must exist');
  assert(
    results.innerHTML.includes('class="zl-code-skeleton"'),
    'Pending /api/source/grep fetch must paint .zl-code-skeleton immediately',
  );
  assert(results.innerHTML.includes('role="status"'));
  assert(results.innerHTML.includes('aria-busy="true"'));
  assert(results.innerHTML.includes('Searching workspace…'));

  // Resolving grep replaces skeleton with match rows
  assert(typeof resolveGrep === 'function', 'Live grep fetch must be in flight');
  resolveGrep();
  await new Promise((r) => setTimeout(r, 20));
  assert(!results.innerHTML.includes('class="zl-code-skeleton"'), 'Skeleton must be cleared once matches arrive');
  assert(results.innerHTML.includes('PAYROLL'));
})().catch((err) => { console.error(err); process.exit(1); });
"""
    )
    run_node(cs_script)


def _strip_var_fallbacks(css_body: str) -> str:
    """Remove fallback arguments inside CSS var(--name, <fallback>) expressions."""
    out: list[str] = []
    i = 0
    n = len(css_body)
    while i < n:
        if css_body[i : i + 4].lower() == "var(":
            depth = 1
            j = i + 4
            comma_pos = -1
            while j < n and depth > 0:
                ch = css_body[j]
                if ch == "(":
                    depth += 1
                elif ch == ")":
                    depth -= 1
                elif ch == "," and depth == 1 and comma_pos == -1:
                    comma_pos = j
                j += 1
            if comma_pos != -1:
                out.append(css_body[i:comma_pos] + ")")
            else:
                out.append(css_body[i:j])
            i = j
        else:
            out.append(css_body[i])
            i += 1
    return "".join(out)


def _iter_css_rule_blocks(css_text: str) -> list[tuple[str, str]]:
    """Return (selector, declaration_body) pairs, recursing into @media/@supports."""
    cleaned = re.sub(r"/\*.*?\*/", "", css_text, flags=re.S)
    results: list[tuple[str, str]] = []
    i = 0
    n = len(cleaned)
    while i < n:
        brace = cleaned.find("{", i)
        if brace == -1:
            break
        selector = cleaned[i:brace].strip()
        depth = 1
        j = brace + 1
        while j < n and depth > 0:
            if cleaned[j] == "{":
                depth += 1
            elif cleaned[j] == "}":
                depth -= 1
            j += 1
        body = cleaned[brace + 1 : j - 1]
        if selector.startswith("@media") or selector.startswith("@supports"):
            results.extend(_iter_css_rule_blocks(body))
        else:
            results.append((selector, body))
        i = j
    return results


def test_light_theme_css_tokens_no_hardcoded_dark_rgba() -> None:
    """Light Theme regression guard: zero hardcoded dark-only rgba/hex outside dark-only blocks or var() fallbacks."""
    theme_css = (
        page.LUCILLE_UI / "95-shell" / "styles" / "10-theme-map.css"
    ).read_text("utf-8")
    # Collect custom properties explicitly overridden in :root[data-theme="light"]
    light_overrides: set[str] = set()
    for selector, body in _iter_css_rule_blocks(theme_css):
        if ':root[data-theme="light"]' in selector:
            light_overrides.update(re.findall(r"(--[a-z0-9_-]+)\s*:", body, re.I))
    assert "--frappe-yellow" in light_overrides
    assert "--frappe-crust" in light_overrides

    forbidden_re = re.compile(
        r"rgba\(\s*(?:41\s*,\s*44\s*,\s*60|35\s*,\s*38\s*,\s*52|65\s*,\s*69\s*,\s*89|198\s*,\s*208\s*,\s*245)\b|#e5c890\b",
        re.I,
    )
    css_targets = [
        page.LUCILLE_UI / "95-shell" / "styles" / "10-theme-map.css",
        page.LUCILLE_UI / "95-shell" / "styles" / "20-shell-chrome.css",
        page.LUCILLE_UI / "95-shell" / "styles" / "30-views-shared.css",
        page.LUCILLE_UI / "95-shell" / "styles" / "40-views-specific.css",
        page.LUCILLE_UI / "97-lineage" / "00-styles.css",
    ]
    violations: list[str] = []
    for css_path in css_targets:
        rel = css_path.relative_to(page.LUCILLE_UI)
        for selector, body in _iter_css_rule_blocks(css_path.read_text("utf-8")):
            sel_norm = re.sub(r"\s+", " ", selector)
            # Dark-only selector blocks are allowed to use Frappe dark palette literals
            if (
                ':root:not([data-theme="light"])' in sel_norm
                or ':root[data-theme="dark"]' in sel_norm
            ):
                continue
            for decl in body.split(";"):
                decl_s = decl.strip()
                if not decl_s or ":" not in decl_s:
                    continue
                prop, val = decl_s.split(":", 1)
                prop = prop.strip()
                # Skip :root base custom-property defaults that have an explicit light-theme override
                if sel_norm == ":root" and prop in light_overrides:
                    continue
                stripped_val = _strip_var_fallbacks(val)
                if forbidden_re.search(stripped_val):
                    violations.append(f"{rel} [{sel_norm}] -> {decl_s}")
    assert not violations, (
        "Hardcoded dark-only colors break Light Theme:\n" + "\n".join(violations)
    )


def test_pr_review_regressions_shell_map_and_views() -> None:
    """Regression assertions for PR review fixes landed in #56, #57, and #58."""
    shell_bundle = load_ui_files(
        "95-shell",
        ["00-context.js", "20-chrome.js", "90-router.js"],
        include_shared=True,
    )
    home_bundle = load_ui_files(
        "95-shell",
        ["00-context.js", "20-chrome.js", "30-view-home.js", "90-router.js"],
        include_shared=True,
    )
    utils_src = load_ui_text("00-shared/01-utils.js")

    # 1. Behavioral Node check: openPinnedItem() single-call delegation, stale-pin toast, & G.meta root hash scoping
    pinned_script = (
        _SHELL_DOM_HARNESS
        + r"""
const storageA = new Map();
const env = createShellEnv({
  codeViewer: true,
  storage: storageA,
  graph: {
    project: { name: 'SharedName' },
    meta: { root: '/repos/bank-alpha' },
    files: [
      { p: 'cbl/PAYROLL.cbl', name: 'PAYROLL', l: 'cobol', d: 'Payroll', loc: 120 },
    ],
    nodes: [],
    links: [],
    routes: [],
    flows: [],
    datasets: [],
    screens: [],
  },
});
"""
        + shell_bundle
        + r"""
const S = window.ZL_SHELL;
const handlerCalls = [];
S.registerView('programs', () => {});
S.registerDetailHandler('programs', (param, opts) => {
  handlerCalls.push({ param, opts });
  if (param === 'cbl/PAYROLL.cbl') {
    S.setDetailRoute('programs', param, { skipPush: Boolean(opts?.skipPush), fromHash: Boolean(opts?.fromHash) });
    return true;
  }
  return false;
});

// Single-call delegation: openPinnedItem delegates once to detailHandlers['programs'] and pushes exactly 1 history entry
const histBefore = env.historyObj.stack.length;
const ok = S.openPinnedItem({
  key: 'file:cbl/PAYROLL.cbl',
  label: 'PAYROLL',
  kind: 'COBOL',
  view: 'programs',
  detail: 'cbl/PAYROLL.cbl',
});
assert.strictEqual(ok, true);
assert.strictEqual(handlerCalls.length, 1);
assert.strictEqual(handlerCalls[0].param, 'cbl/PAYROLL.cbl');
assert.strictEqual(handlerCalls[0].opts.skipPush, false);
assert.strictEqual(env.historyObj.stack.length, histBefore + 1, 'openPinnedItem must not double-call setDetailRoute');

// Stale pin shows user-facing toast with "is no longer in this scan"
const staleOk = S.openPinnedItem({
  key: 'file:cbl/DELETED.cbl',
  label: 'DELETED',
  kind: 'COBOL',
  view: 'programs',
  detail: 'cbl/DELETED.cbl',
});
assert.strictEqual(staleOk, false);
const toastEl = document.getElementById('zl-shell-toast');
assert(toastEl && toastEl.hidden === false);
assert(
  toastEl.textContent.includes('is no longer in this scan'),
  `Expected stale-pin toast, got: ${toastEl.textContent}`,
);

// G.meta.root hash scoping: same project name with root produces hashed key distinct from unhashed key
S.togglePin({ key: 'file:cbl/PAYROLL.cbl', label: 'PAYROLL', view: 'programs', detail: 'cbl/PAYROLL.cbl' });
const keysA = [...storageA.keys()].filter((k) => k.startsWith('zl-pinned-items:v1:sharedname:'));
assert.strictEqual(keysA.length, 1, `Expected root-hashed PINNED_KEY, got: ${JSON.stringify([...storageA.keys()])}`);
"""
    )
    run_node(pinned_script)

    # Verify two distinct G.meta.root values with identical project.name produce different PINNED_KEYs
    root_hash_script = (
        _SHELL_DOM_HARNESS
        + r"""
const keys = [];
for (const rootPath of ['/repos/bank-alpha', '/repos/bank-beta']) {
  const st = new Map();
  createShellEnv({
    storage: st,
    graph: {
      project: { name: 'SharedName' },
      meta: { root: rootPath },
      files: [], nodes: [], links: [], routes: [], flows: [], datasets: [], screens: [],
    },
  });
"""
        + shell_bundle
        + r"""
  window.ZL_SHELL.togglePin({ key: 'file:A.cbl', label: 'A', view: 'programs', detail: 'A.cbl' });
  keys.push([...st.keys()].find((k) => k.startsWith('zl-pinned-items:v1:')));
}
assert.strictEqual(keys.length, 2);
assert.notStrictEqual(keys[0], keys[1], 'Distinct G.meta.root paths must produce distinct PINNED_KEY scopes');
"""
    )
    run_node(root_hash_script)

    # 2. Behavioral Node check: bindDragPan ignores touch pointers & resets velocity after dt >= 120 pauses
    drag_script = (
        r"""
const assert = require('assert');
let now = 1000;
let rafCount = 0;
const winL = {};
globalThis.PointerEvent = function PointerEvent() {};
globalThis.window = {
  addEventListener: (t, fn) => { (winL[t] ||= []).push(fn); },
  removeEventListener: (t, fn) => { winL[t] = (winL[t] || []).filter((f) => f !== fn); },
  matchMedia: () => ({ matches: false }),
  PointerEvent: globalThis.PointerEvent,
};
globalThis.performance = { now: () => now };
globalThis.requestAnimationFrame = () => { rafCount += 1; return rafCount; };
globalThis.cancelAnimationFrame = () => {};
"""
        + utils_src
        + r"""
const scrollL = {};
const scroll = {
  scrollLeft: 100,
  scrollTop: 50,
  classList: {
    _s: new Set(),
    add(c) { this._s.add(c); },
    remove(c) { this._s.delete(c); },
    contains(c) { return this._s.has(c); },
  },
  setPointerCapture() {},
  releasePointerCapture() {},
  addEventListener(t, fn) { (scrollL[t] ||= []).push(fn); },
  removeEventListener(t, fn) { scrollL[t] = (scrollL[t] || []).filter((f) => f !== fn); },
};
window.ZL_UTIL.bindDragPan(scroll);
const fire = (map, type, ev) => { for (const fn of [...(map[type] || [])]) fn(ev); };

// Touch pointerdown is ignored (no panning, no scroll mutation)
fire(scrollL, 'pointerdown', { isPrimary: true, pointerType: 'touch', pointerId: 1, button: 0, clientX: 50, clientY: 50 });
fire(winL, 'pointermove', { pointerId: 1, clientX: 10, clientY: 10, preventDefault() {} });
assert.strictEqual(scroll.scrollLeft, 100, 'Touch drag must be ignored by bindDragPan');
assert.strictEqual(scroll.classList.contains('panning'), false);

// Fast mouse flick schedules inertia rAF
rafCount = 0;
now = 1500;
fire(scrollL, 'pointerdown', { isPrimary: true, pointerType: 'mouse', pointerId: 2, button: 0, clientX: 100, clientY: 100 });
now = 1516;
fire(winL, 'pointermove', { pointerId: 2, clientX: 60, clientY: 100, preventDefault() {} });
assert.strictEqual(scroll.scrollLeft, 140);
fire(winL, 'pointerup', { pointerId: 2 });
assert.strictEqual(rafCount, 1, 'Fast mouse flick should schedule inertia rAF');

// Mouse drag followed by >= 120ms pause resets velocity so release does NOT trigger inertia rAF
rafCount = 0;
now = 2000;
fire(scrollL, 'pointerdown', { isPrimary: true, pointerType: 'mouse', pointerId: 3, button: 0, clientX: 100, clientY: 100 });
now = 2016;
fire(winL, 'pointermove', { pointerId: 3, clientX: 60, clientY: 100, preventDefault() {} });
assert.strictEqual(scroll.scrollLeft, 180);
now = 2200; // dt = 184 >= 120ms pause before release
fire(winL, 'pointermove', { pointerId: 3, clientX: 58, clientY: 100, preventDefault() {} });
fire(winL, 'pointerup', { pointerId: 3 });
assert.strictEqual(rafCount, 0, 'Pause >= 120ms must reset drag velocity and suppress inertia');
"""
    )
    run_node(drag_script)

    # 3. Behavioral Node check: 30-view-home.js disconnectHomeEngObs() & offline-pill hide on working provider
    home_obs_script = (
        _SHELL_DOM_HARNESS
        + r"""
const env = createShellEnv({
  codeViewer: true,
  server: { token: 'tok-home-obs', cli: false, engine: null },
});
"""
        + home_bundle
        + r"""
const S = window.ZL_SHELL;
S.setView('home', { force: true });
const homeEng = document.getElementById('zl-home-engine');
const aiWrap = document.getElementById('zl-ai-offline-wrap');
const prompts = document.getElementById('zl-home-prompts');
const firstObs = env.mutationObservers.find((o) => o.target === homeEng);
assert(firstObs, 'Home must attach MutationObserver to #zl-home-engine');

// Switching provider to online hides #zl-ai-offline-wrap and unhides #zl-home-prompts
assert(homeEng && aiWrap && prompts);
assert.strictEqual(aiWrap.hidden, false);
window.FLOORPLAN_SERVER.cli = true;
window.FLOORPLAN_SERVER.engine = 'claude';
homeEng.classList.remove('off');
firstObs.cb([{ type: 'attributes', attributeName: 'class', target: homeEng }]);
assert.strictEqual(prompts.hidden, false, 'Working provider must unhide #zl-home-prompts');
assert.strictEqual(aiWrap.hidden, true, 'Working provider must hide #zl-ai-offline-wrap');

// Re-rendering Home disconnects prior homeEngObs (no observer leak)
S.setView('home', { force: true });
assert.strictEqual(firstObs.target, null, 'Re-rendering Home must disconnect previous homeEngObs');
"""
    )
    run_node(home_obs_script)

    # 4. Structural regressions across CSS, Map interactions, Boot API, Intel, Architect Diagram, Test Data, and 3270 Screen
    theme_css = (
        page.LUCILLE_UI / "95-shell" / "styles" / "10-theme-map.css"
    ).read_text("utf-8")
    inter_js = (VIEWER_JS_DIR / "04-interactions.js").read_text("utf-8")
    boot_js = (VIEWER_JS_DIR / "08-boot-api.js").read_text("utf-8")
    intel_js = load_ui_text("99c-cobol-intel.js")
    arch_ctrl = load_ui_text("16-architect-diagram/30-controller.js")
    home_js = load_ui_text("95-shell/30-view-home.js")
    testdata_js = load_ui_text("95-shell/33b-view-resource-testdata.js")
    screen_js = load_ui_text("95-shell/35b-screen-3270.js")

    # #toast sidebar alignment (no double --pw / 2 subtraction)
    assert "translateX(calc(-50% + (var(--zl-side-w)" in theme_css
    assert "body.zl-has-sidebar #toast {" in theme_css
    assert "body.zl-has-sidebar #toast.on {" in theme_css

    # 04-interactions.js: goSeq, save = true tween guard, reveal() computeFitTransform(), freeArea() closing exclusion, clamped p/k
    assert "let goSeq = 0;" in inter_js
    assert "const seq = ++goSeq;" in inter_js
    assert "if (seq !== goSeq) return;" in inter_js
    assert "function setT(t, animate, duration = 300, save = true)" in inter_js
    assert "true, 220, false);" in inter_js
    reveal_block = inter_js.split("function reveal(item)", 1)[1].split(
        "function bringIntoView", 1
    )[0]
    assert "const ft = computeFitTransform();" in reveal_block
    assert "else if (!same) fit(false);" in reveal_block
    free_block = inter_js.split("function freeArea()", 1)[1].split(
        "function computeFitTransform()", 1
    )[0]
    assert "askSheetEl.classList.contains('closing')" in free_block
    assert "Math.min(1, Math.max(0, (now - start) / dur))" in inter_js
    assert "clamp(t.k, 0.08, 2.5)" in inter_js

    # 99c-cobol-intel.js, 16-architect-diagram/30-controller.js, 08-boot-api.js
    assert "const animRafs = { tip: 0, para: 0, df: 0, fi: 0 };" in intel_js
    assert "function cancelIntelAnim(key)" in intel_js
    assert "document.body?.classList?.contains('zl-shell-active')" in arch_ctrl
    assert "#zl-shortcuts-modal:not([hidden])" in arch_ctrl
    assert "!ev.target?.closest?.('button, a, [role=\"button\"]')" in boot_js

    # 30-view-home.js, 33b-view-resource-testdata.js, 35b-screen-3270.js
    assert "function disconnectHomeEngObs()" in home_js
    assert "S.renderCopyLinkButton?.(" in testdata_js
    assert "function stopBmsRo()" in screen_js
    assert "stopBmsRo();" in screen_js


def test_pr250_views_keynav_pagination_pins_cross_view_and_cleanup_in_node() -> None:
    """Behavioral Node tests across views 31-38 with 90-router.js:
    - bindListKeyNav on #zl-shell-main + pagination focus restore (#3)
    - Ctrl+K Recents -> Pin -> Open with canonical keys & view/detail (#4)
    - Transactions & Batch -> Program Detail setDetailRoute + Escape/Back (#7)
    - Cold-boot invalid #view=...&detail=BAD hash stripping (#12.2)
    - copyShareLink execCommand fallback focus restore (#12.3)
    - Home AI offline pill re-show on online -> offline (#12.4)
    - Self-referential Program/Screen breadcrumb guard (#12.6)
    - bmsRo ResizeObserver disconnect on view leave/map jump (#12.8)
    """
    full_shell_bundle = load_ui_files(
        "95-shell",
        [
            "00-context.js",
            "20-chrome.js",
            "30-view-home.js",
            "31-view-domains.js",
            "32-view-programs.js",
            "33-view-resources.js",
            "33b-view-resource-testdata.js",
            "34-view-transactions.js",
            "35-view-screens.js",
            "35b-screen-3270.js",
            "36-view-batch.js",
            "38-view-mock.js",
            "90-router.js",
        ],
        include_shared=True,
    )

    script = (
        _SHELL_DOM_HARNESS
        + r"""
const manyFiles = [];
for (let i = 1; i <= 15; i += 1) {
  const nm = `PROG${String(i).padStart(2, '0')}`;
  manyFiles.push({
    p: `cbl/${nm}.cbl`,
    name: nm,
    l: 'cobol',
    d: `Program ${nm}`,
    loc: 100 + i,
  });
}
const env = createShellEnv({
  codeViewer: true,
  server: { token: 'tok-pr250', cli: true, engine: 'claude' },
  graph: {
    project: { name: 'BankDemo' },
    files: manyFiles,
    nodes: [
      { id: 'area.billing', label: 'Billing', summary: 'Billing workflows' },
      { id: 'area.accounts', label: 'Accounts', summary: 'Account workflows' },
      { id: 'ext.datasets.CUSTFILE', label: 'CUSTFILE', kind: 'external', dataset: 'CUSTFILE' },
    ],
    links: [
      { a: 'f:cbl/PROG01.cbl', b: 'f:cbl/PROG01.cbl', k: 'call', names: ['PROG01'] },
      { a: 'f:cbl/PROG01.cbl', b: 'f:cbl/PROG02.cbl', k: 'call', names: ['PROG02'] },
    ],
    code: {
      'cbl/PROG01.cbl': {
        calls: [
          ['PROG01', [10], 'cbl/PROG01.cbl', 'CALL'],
          ['PROG02', [20], 'cbl/PROG02.cbl', 'CALL'],
        ],
        copies: [],
        data: [],
      },
    },
    routes: [
      { p: 'TRN1', f: 'cbl/PROG01.cbl', d: 'Billing inquiry', kind: 'cics' },
      { p: 'TRN2', f: 'cbl/PROG02.cbl', d: 'Account update', kind: 'cics' },
    ],
    flows: [
      { id: 'job.NIGHT01', title: 'Nightly Billing', description: 'Runs PROG01', about: 'cbl/PROG01.cbl', steps: [{ ref: 'f:cbl/PROG01.cbl', note: 'Step 1' }] },
      { id: 'job.NIGHT02', title: 'Nightly Posting', description: 'Runs PROG02', about: 'cbl/PROG02.cbl', steps: [{ ref: 'f:cbl/PROG02.cbl', note: 'Step 1' }] },
    ],
    datasets: [
      {
        name: 'CUSTFILE',
        kind: 'vsam',
        readers: ['f:cbl/PROG01.cbl'],
        writers: ['f:cbl/PROG02.cbl'],
        layouts: [
          {
            source: { path: 'cpy/CUST.cpy' },
            records: [{ name: 'CUST-REC', length: 80, views: [{ fields: [{ n: 'CUST-ID', pic: 'X(10)' }] }] }],
          },
        ],
      },
    ],
    screens: [
      {
        id: 'scr.MENU',
        name: 'Main Menu',
        entry: 'TRN1',
        prog: 'PROG01',
        file: 'cbl/PROG01.cbl',
        url: 'TRN1',
        tags: ['BMS'],
        bms_maps: [{ mapset: 'MENUMAP', map: 'MENU01', file: 'bms/MENU.bms', rows: 24, cols: 80, fields: [] }],
        next: [{ name: 'Main Menu', how: 'XCTL', file: 'cbl/PROG01.cbl' }],
      },
    ],
  },
});
globalThis.getComputedStyle = () => ({ paddingLeft: '8px', paddingRight: '8px' });
globalThis.fetch = async (url) => {
  if (String(url).includes('/api/mock/suites')) {
    return {
      ok: true,
      status: 200,
      text: async () => JSON.stringify({
        toolchainReady: true,
        suites: [{ cutFile: 'tests/PROG01.cut', suiteName: 'PROG01', program: 'cbl/PROG01.cbl', testCases: 2, boundaries: ['CALL'] }],
      }),
    };
  }
  return { ok: true, status: 200, text: async () => '{}' };
};
"""
        + full_shell_bundle
        + r"""
const S = window.ZL_SHELL;

// --- Finding #3: bindListKeyNav on #zl-shell-main + pagination focus restore ---
S.setView('programs');
assert.strictEqual(document.activeElement, S.main, 'setView must focus #zl-shell-main');
const page1Rows = S.main.querySelectorAll('.zl-row');
assert.strictEqual(page1Rows.length, 10, 'Page 1 must render 10 rows');

// Pressing ArrowDown while #zl-shell-main has focus must focus row 0 directly!
S.main.dispatchEvent({ type: 'keydown', key: 'ArrowDown', target: S.main });
assert.strictEqual(document.activeElement, page1Rows[0], 'ArrowDown on main must focus first row');

// Pressing ] advances to page 2 AND restores focus to the first row of page 2
S.main.dispatchEvent({ type: 'keydown', key: ']', target: document.activeElement });
const page2Rows = S.main.querySelectorAll('.zl-row');
assert.strictEqual(page2Rows.length, 5, 'Page 2 must render remaining 5 rows');
assert.strictEqual(document.activeElement, page2Rows[0], '] pagination must restore focus to page 2 first row');
assert.strictEqual(document.getElementById('zl-prog-page').textContent, 'Page 2 of 2');

// Subsequent ArrowDown & [ must keep working without focus loss
S.main.dispatchEvent({ type: 'keydown', key: 'ArrowDown', target: document.activeElement });
assert.strictEqual(document.activeElement, page2Rows[1], 'ArrowDown after ] must focus page 2 row 1');
S.main.dispatchEvent({ type: 'keydown', key: '[', target: document.activeElement });
assert.strictEqual(document.getElementById('zl-prog-page').textContent, 'Page 1 of 2');
assert.strictEqual(document.activeElement, S.main.querySelectorAll('.zl-row')[0], '[ must restore focus to page 1 row 0');

// Verify ArrowDown on #zl-shell-main works on Domains, Resources, Transactions, Screens, Batch
for (const [viewName, rowSel] of [
  ['domains', '.zl-domain-card'],
  ['resources', '.zl-row'],
  ['transaction', '.zl-row'],
  ['screens', '.zl-row'],
  ['batch', '.zl-row'],
]) {
  S.setView(viewName);
  assert.strictEqual(document.activeElement, S.main, `${viewName} setView must focus main`);
  S.main.dispatchEvent({ type: 'keydown', key: 'ArrowDown', target: S.main });
  const firstRow = S.main.querySelector(rowSel);
  assert.strictEqual(document.activeElement, firstRow, `${viewName}: ArrowDown on main must focus first ${rowSel}`);
}

// --- Finding #7: Transactions & Batch -> Program Detail register detail route & Escape back ---
S.setView('transaction');
const txInspect = S.main.querySelector('[data-tx-inspect]');
assert(txInspect, 'Transactions row must have [data-tx-inspect]');
txInspect.click();
assert.deepStrictEqual(S.getActiveDetail(), { view: 'programs', param: 'cbl/PROG01.cbl' }, 'Transactions inspect must set activeDetail');
assert.strictEqual(S.getCurrentView(), 'programs');
// Escape returns cleanly to Transactions
const escTx = env.dispatchWin('keydown', { key: 'Escape' });
assert.strictEqual(escTx.defaultPrevented, true, 'Escape must leave Program Detail opened from Transactions');
assert.strictEqual(S.getCurrentView(), 'transaction', 'Escape from tx->prog detail must return to transaction view');

S.setView('batch');
const batchInspect = S.main.querySelector('[data-batch-inspect]');
assert(batchInspect, 'Batch row must have [data-batch-inspect]');
batchInspect.click();
assert.deepStrictEqual(S.getActiveDetail(), { view: 'programs', param: 'cbl/PROG01.cbl' }, 'Batch inspect must set activeDetail');
const backBatchBtn = document.getElementById('zl-prog-back');
assert(backBatchBtn, 'Program detail must have back button');
backBatchBtn.click();
assert.strictEqual(S.getCurrentView(), 'batch', 'Back button from batch->prog detail must return to batch view');

// --- Finding #12.6: Self-referential Program drill-down must NOT duplicate breadcrumb ---
S.setView('programs');
S.detailHandlers.programs('cbl/PROG01.cbl');
const selfCallRow = [...S.main.querySelectorAll('.zl-prog-call')].find((el) => el.dataset.target === 'cbl/PROG01.cbl');
assert(selfCallRow, 'Self-call row must exist');
selfCallRow.click();
const progCrumbs = [...S.main.querySelectorAll('.zl-breadcrumb .zl-crumb-btn, .zl-breadcrumb .zl-crumb-cur')].map((el) => el.textContent);
assert.deepStrictEqual(progCrumbs, ['Programs', 'PROG01'], 'Self-call must not produce duplicate PROG01 / PROG01 breadcrumb');

// --- Finding #4: Ctrl+K Recents -> Pin -> Open uses canonical keys + retains view/detail ---
S.setView('resources');
S.detailHandlers.resources('n:ext.datasets.CUSTFILE');
S.detailHandlers.resources('testdata:n:ext.datasets.CUSTFILE');
S.setView('screens');
S.detailHandlers.screens('scr.MENU');

const recents = S.getRecentItems();
const progRec = recents.find((r) => r.key === 'file:cbl/PROG01.cbl');
const resRec = recents.find((r) => r.key === 'res:n:ext.datasets.CUSTFILE');
const tdRec = recents.find((r) => r.key === 'testdata:n:ext.datasets.CUSTFILE');
const scrRec = recents.find((r) => r.key === 'scr:scr.MENU');
assert(progRec && progRec.view === 'programs' && progRec.detail === 'cbl/PROG01.cbl', 'Program recent must use file: key + view/detail');
assert(resRec && resRec.view === 'resources' && resRec.detail === 'n:ext.datasets.CUSTFILE', 'Resource recent must use res: key + view/detail');
assert(tdRec && tdRec.view === 'resources' && tdRec.detail === 'testdata:n:ext.datasets.CUSTFILE', 'Testdata recent must use testdata: key + view/detail');
assert(scrRec && scrRec.view === 'screens' && scrRec.detail === 'scr.MENU', 'Screen recent must use scr: key + view/detail');

// Pin the Resource recent directly from Ctrl+K and verify no duplication + working openPinnedItem()
S.openCmdPalette();
const cmdPinBtns = [...document.getElementById('zl-cmd-results').querySelectorAll('[data-cmd-pin]')];
assert(cmdPinBtns.length > 0, 'Ctrl+K must render pin buttons for Recents');
const resPinBtn = cmdPinBtns.find((b) => b.getAttribute('aria-label') === 'Pin CUSTFILE');
assert(resPinBtn, 'CUSTFILE recent pin button must appear in Ctrl+K');
resPinBtn.click();
const pinnedAfter = S.getPinnedItems();
const pinnedRes = pinnedAfter.find((p) => p.key === 'res:n:ext.datasets.CUSTFILE');
assert(pinnedRes && pinnedRes.view === 'resources' && pinnedRes.detail === 'n:ext.datasets.CUSTFILE', 'Pinning Ctrl+K recent must preserve canonical key, view, and detail');
const custPinBtnsAfter = [...document.getElementById('zl-cmd-results').querySelectorAll('[data-cmd-pin]')].filter((b) => {
  const lbl = b.getAttribute('aria-label') || '';
  return lbl === 'Pin CUSTFILE' || lbl === 'Unpin CUSTFILE';
});
assert.strictEqual(custPinBtnsAfter.length, 1, 'Pinned item must not appear twice across Pinned and Recents');
S.closeCmdPalette(false);

S.setView('domains');
assert.strictEqual(S.openPinnedItem(pinnedRes), true, 'openPinnedItem must open pinned resource detail');
assert.deepStrictEqual(S.getActiveDetail(), { view: 'resources', param: 'n:ext.datasets.CUSTFILE' });

// --- Finding #12.6 & #12.8: Self-looping 3270 screen + bmsRo ResizeObserver disconnect ---
S.setView('screens');
S.detailHandlers.screens('scr.MENU');
const selfNextRow = S.main.querySelector('.zl-scr-next-row');
assert(selfNextRow, 'Next screen row must exist');
selfNextRow.click();
const scrCrumbs = [...S.main.querySelectorAll('.zl-breadcrumb .zl-crumb-btn, .zl-breadcrumb .zl-crumb-cur')].map((el) => el.textContent);
assert.deepStrictEqual(scrCrumbs, ['Screens', 'Main Menu'], 'Self-looping screen must not duplicate breadcrumb');

// Turn on Fit width so ResizeObserver is attached, then leave via sidebar setView -> must disconnect
const roCountBefore = env.resizeObservers.length;
const fitBtn = document.getElementById('zl-bms-fit-btn');
const bmsGrid = document.getElementById('zl-bms-grid');
if (bmsGrid) { bmsGrid.offsetWidth = 1200; bmsGrid.offsetHeight = 400; }
fitBtn.click();
assert(env.resizeObservers.length > roCountBefore, 'Fit width must attach ResizeObserver');
const activeRo = env.resizeObservers[env.resizeObservers.length - 1];
assert.strictEqual(activeRo.targets.length, 1, 'ResizeObserver must be observing viewport');
S.setView('domains');
assert.strictEqual(activeRo.targets.length, 0, 'Leaving Screen Detail via sidebar must disconnect bmsRo');

// --- Finding #1b & #3: Live Mock Runner keyboard nav on #zl-shell-main ---
(async () => {
  S.setView('mock');
  await new Promise((ok) => setTimeout(ok, 15));
  const suiteCard = S.main.querySelector('.zl-mock-suite-card');
  assert(suiteCard, 'Live Mock Runner must render suite card');
  S.main.focus();
  S.main.dispatchEvent({ type: 'keydown', key: 'ArrowDown', target: S.main });
  assert.strictEqual(document.activeElement, suiteCard, 'ArrowDown on main in Live Mock Runner must focus first suite card');

  // --- Finding #12.3: copyShareLink fallback restores activeElement ---
  const focusBtn = document.createElement('button');
  focusBtn.id = 'zl-focus-sentinel';
  document.body.appendChild(focusBtn);
  focusBtn.focus();
  assert.strictEqual(document.activeElement, focusBtn);
  globalThis.navigator = {};
  env.setExecCommandReturn(true);
  await S.copyShareLink({ url: 'http://127.0.0.1:4378/#view=domains' });
  assert.strictEqual(document.activeElement, focusBtn, 'copyShareLink fallback must restore prior activeElement');

  // --- Finding #12.4: Home AI offline pill re-shows when switching online -> offline ---
  S.setView('home', { force: true });
  const homeEng = document.getElementById('zl-home-engine');
  const aiWrap = document.getElementById('zl-ai-offline-wrap');
  assert(homeEng && aiWrap, 'Home must render #zl-ai-offline-wrap (hidden) when online');
  assert.strictEqual(aiWrap.hidden, true, 'AI offline pill must start hidden while online');
  const obs = env.mutationObservers.find((o) => o.target === homeEng);
  assert(obs, 'MutationObserver must watch #zl-home-engine');
  window.FLOORPLAN_SERVER.cli = false;
  window.FLOORPLAN_SERVER.engine = null;
  homeEng.classList.add('off');
  obs.cb([{ type: 'attributes', attributeName: 'class', target: homeEng }]);
  assert.strictEqual(aiWrap.hidden, false, 'Switching online -> offline must re-show #zl-ai-offline-wrap');
})().catch((e) => { console.error(e); process.exit(1); });
"""
    )
    run_node(script)

    # --- Finding #12.2: Cold-boot invalid #view=programs&detail=BAD strips detail= via replaceState ---
    cold_boot_bundle = load_ui_files(
        "95-shell",
        ["00-context.js", "20-chrome.js", "32-view-programs.js", "90-router.js"],
        include_shared=True,
    )
    cold_boot_script = (
        _SHELL_DOM_HARNESS
        + r"""
const env = createShellEnv({
  initialHash: '#view=programs&detail=DOES_NOT_EXIST',
  graph: {
    project: { name: 'BankDemo' },
    files: [{ p: 'cbl/PROG01.cbl', name: 'PROG01', l: 'cobol', d: 'Prog 1', loc: 50 }],
    nodes: [], links: [], routes: [], flows: [], datasets: [], screens: [],
  },
});
"""
        + cold_boot_bundle
        + r"""
assert.strictEqual(location.hash, '#view=programs', `Cold-boot invalid detail must strip detail= from hash, got: ${location.hash}`);
assert.strictEqual(window.ZL_SHELL.getActiveDetail(), null);
"""
    )
    run_node(cold_boot_script)


def test_pr250_viewer_go_race_arrow_guards_and_double_escape_in_node() -> None:
    """Behavioral Node tests for viewer JS fixes (#2, #5, #9, #12.1)."""
    inter_js = (VIEWER_JS_DIR / "04-interactions.js").read_text("utf-8")
    boot_js = (VIEWER_JS_DIR / "08-boot-api.js").read_text("utf-8")
    ask_js = (VIEWER_JS_DIR / "07-ask.js").read_text("utf-8")
    insp_js = (VIEWER_JS_DIR / "05-inspector.js").read_text("utf-8")

    # Finding #9: Back to map buttons in Ask sheet & Inspector call backToMap()
    assert (
        "sheet.querySelector('[data-act=\"map\"]')?.addEventListener('click', () => backToMap());"
        in ask_js
    )
    assert (
        "panel.querySelector('[data-goroot]')?.addEventListener('click', () => backToMap());"
        in insp_js
    )

    # Extract go() from 04-interactions.js and verify concurrent same-container call never leaves vp opacity at 0 (#2)
    go_start = inter_js.index("let goSeq = 0;")
    go_end = inter_js.index("function open(item)")
    go_fn_src = inter_js[go_start:go_end]

    go_race_script = (
        r"""
const assert = require('assert');
const vp = {
  style: { opacity: '1' },
  classList: {
    _s: new Set(),
    add(c) { this._s.add(c); },
    remove(c) { this._s.delete(c); },
    contains(c) { return this._s.has(c); },
  },
};
let fadeTimer = 0;
let renderCalls = 0;
const state = {
  container: 'root',
  selected: null,
  layout: { children: [{ id: 'n:area.orders', x: 0, y: 0, width: 200, height: 100 }] },
  view: { container: 'root', visible: ['n:area.orders'] },
  t: { x: 0, y: 0, k: 1 },
  viewports: new Map(),
  userViewport: false,
  prevMap: null,
};
const custom = { panel: null };
const parentOf = new Map([['n:area.orders', 'root']]);
const hideTip = () => {};
const saveViewport = () => {};
const setHash = () => {};
const applySelection = () => {};
const renderPanel = () => {};
const prefersReducedMotion = () => false;
const stageRect = () => ({ width: 1000, height: 700 });
const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));
const setT = () => {};
const cancelCamera = () => {};
const syncZoomHud = () => {};
globalThis.requestAnimationFrame = (cb) => { cb(); return 1; };
async function render(opts = {}) {
  renderCalls += 1;
  await new Promise((ok) => setTimeout(ok, 15));
  state.view = { container: state.container, visible: [] };
  state.layout = { children: [] };
  if (opts.after) opts.after();
}
"""
        + go_fn_src
        + r"""
(async () => {
  // Call #1 starts animated zoom-in fade (sets state.container = 'n:area.orders' & vp.style.opacity = '0')
  const p1 = go('n:area.orders', { zoomFrom: 'n:area.orders' });
  await new Promise((ok) => setTimeout(ok, 30));
  assert.strictEqual(vp.style.opacity, '0', 'First go() should be mid-fade at opacity 0');

  // Call #2 targets the same container mid-fade: must NOT take early return with opacity stuck at 0!
  const p2 = go('n:area.orders');
  await Promise.all([p1, p2]);
  assert.strictEqual(renderCalls, 1, 'Second go() must render destination container instead of returning early');
  assert.strictEqual(state.view.container, 'n:area.orders');
  assert.strictEqual(vp.style.opacity, '1', 'vp.style.opacity must be restored to 1 after concurrent go() race');

  // Fast-path call when state.view.container === container also restores opacity if still fading
  vp.style.opacity = '0';
  await go('n:area.orders', { select: 'f:a.cbl' });
  assert.strictEqual(vp.style.opacity, '1', 'Fast-path go() must restore vp.style.opacity to 1');
})().catch((e) => { console.error(e); process.exit(1); });
"""
    )
    run_node(go_race_script)

    # Extract canNavigateMapCards + keydown listener from 08-boot-api.js and test #5 & #12.1
    nav_start = boot_js.index("function canNavigateMapCards(ev)")
    nav_end = boot_js.index("// ======================= extension API")
    keydown_src = boot_js[nav_start:nav_end]

    arrow_guard_script = (
        r"""
const assert = require('assert');
function mkEl(id, tag = 'DIV') {
  const s = new Set();
  const el = {
    id, tagName: tag, hidden: true, parentNode: null, isContentEditable: false,
    classList: {
      add(...cs) { cs.forEach((c) => s.add(c)); },
      remove(...cs) { cs.forEach((c) => s.delete(c)); },
      contains(c) { return s.has(c); },
    },
    closest(sel) {
      let cur = this;
      const parts = sel.split(',').map((x) => x.trim());
      while (cur) {
        for (const p of parts) {
          if (p.startsWith('#') && cur.id === p.slice(1)) return cur;
          if (p.startsWith('.') && cur.classList.contains(p.slice(1))) return cur;
          if (/^[a-z]+$/i.test(p) && cur.tagName === p.toUpperCase()) return cur;
        }
        cur = cur.parentNode;
      }
      return null;
    },
    querySelector(sel) {
      if (sel === '[data-act="close"]') return { click() { closeClicks += 1; } };
      return null;
    },
  };
  return el;
}
let closeClicks = 0;
let navDirs = [];
const pal = mkEl('palette');
const ctxEl = mkEl('ctxmenu');
const fm = mkEl('flowmenu');
const legendEl = mkEl('legend');
const sheet = mkEl('ask-sheet');
const panelEl = mkEl('panel');
const panelChild = mkEl('panel-row', 'DIV');
panelChild.parentNode = panelEl;
const drawerEl = mkEl('zl-code-drawer');
const modalEl = mkEl('modal');
const body = mkEl('body', 'BODY');
const docEl = mkEl('html', 'HTML');
const stage = mkEl('stage');
const byId = {
  palette: pal, ctxmenu: ctxEl, flowmenu: fm, legend: legendEl, 'ask-sheet': sheet,
  panel: panelEl, 'zl-code-drawer': drawerEl, modal: modalEl, stage,
};
globalThis.document = {
  body,
  documentElement: docEl,
  activeElement: body,
  getElementById: (id) => byId[id] || null,
  querySelector: (sel) => {
    if (sel.includes('#zl-code-drawer:not([hidden])') && !drawerEl.hidden) return drawerEl;
    return null;
  },
};
const $ = (sel) => (sel.startsWith('#') ? byId[sel.slice(1)] || null : null);
const state = { flow: null, selected: null };
const winListeners = [];
globalThis.window = { addEventListener: (t, fn) => { if (t === 'keydown') winListeners.push(fn); } };
const navigateCards = (d) => navDirs.push(d);
const openPalette = () => {};
const up = () => {};
const closeMenu = () => {};
const isPhone = () => false;
const closeSheet = () => {};
const stopFlow = () => {};
const select = () => {};
const fit = () => {};
const open = () => {};
const zoomBy = () => {};
"""
        + keydown_src
        + r"""
const fireKey = (key, target = body) => {
  const ev = {
    key, target, altKey: false, ctrlKey: false, metaKey: false, defaultPrevented: false,
    preventDefault() { this.defaultPrevented = true; },
  };
  for (const fn of winListeners) fn(ev);
  return ev;
};

// 1. Clean map stage -> ArrowDown navigates cards
fireKey('ArrowDown', body);
assert.deepStrictEqual(navDirs, ['Down']);

// 2. Open #zl-code-drawer -> ArrowDown must NOT hijack card navigation
navDirs = [];
drawerEl.hidden = false;
const evDrawer = fireKey('ArrowDown', body);
assert.deepStrictEqual(navDirs, [], 'Open #zl-code-drawer must block map ArrowDown');
assert.strictEqual(evDrawer.defaultPrevented, false);
drawerEl.hidden = true;

// 3. Focus inside #panel -> ArrowDown must NOT hijack panel scrolling
document.activeElement = panelChild;
const evPanel = fireKey('ArrowDown', panelChild);
assert.deepStrictEqual(navDirs, [], 'Focus inside #panel must block map ArrowDown');
assert.strictEqual(evPanel.defaultPrevented, false);
document.activeElement = body;

// 4. Open #flowmenu -> ArrowDown blocked
fm.classList.add('open');
fireKey('ArrowDown', body);
assert.deepStrictEqual(navDirs, [], 'Open #flowmenu must block map ArrowDown');
fm.classList.remove('open');

// 5. Double-Escape during #ask-sheet.closing does NOT re-trigger close (#12.1)
sheet.hidden = false;
fireKey('Escape', body);
assert.strictEqual(closeClicks, 1);
sheet.classList.add('closing');
fireKey('Escape', body);
assert.strictEqual(closeClicks, 1, 'Second Escape while #ask-sheet.closing must not re-click close');
"""
    )
    run_node(arrow_guard_script)


def test_pr250_non_cv_sequence_field_impact_architect_and_css_regressions() -> None:
    """Verify #1a (Field Impact scroll-lock/anim), #6 (non-CV Sequence View Escape/?), #8 (Architect Escape guards), #10 (CSS cascade), #12.5, #12.7, #12.9."""
    # #6: Sequence View Escape & ? guards work even when codeViewer === false, and zl-arch-on blocks detail Escape
    router_bundle = load_ui_files(
        "95-shell",
        ["00-context.js", "20-chrome.js", "32-view-programs.js", "90-router.js"],
        include_shared=True,
    )
    seq_guard_script = (
        _SHELL_DOM_HARNESS
        + r"""
const env = createShellEnv({
  codeViewer: false,
  graph: {
    project: { name: 'BankDemo' },
    files: [{ p: 'cbl/PROG01.cbl', name: 'PROG01', l: 'cobol', d: 'Prog 1', loc: 50 }],
    nodes: [], links: [], routes: [], flows: [], datasets: [], screens: [],
  },
});
let seqOpen = true;
let seqEscHandled = 0;
window.ZL_SEQUENCE_VIEW = {
  isOpen: () => seqOpen,
  handleKeydown: (e) => {
    if (seqOpen && e.key === 'Escape') {
      seqEscHandled += 1;
      seqOpen = false;
      e.preventDefault();
      e.stopImmediatePropagation();
      return true;
    }
    return false;
  },
};
"""
        + router_bundle
        + r"""
const S = window.ZL_SHELL;
S.setView('programs');
S.detailHandlers.programs('cbl/PROG01.cbl');
assert.deepStrictEqual(S.getActiveDetail(), { view: 'programs', param: 'cbl/PROG01.cbl' });

// With codeViewer:false and ZL_SEQUENCE_VIEW open, ? must NOT open shortcuts modal
env.dispatchWin('keydown', { key: '?' });
assert.strictEqual(S.isShortcutsModalOpen(), false, '? must be blocked by open ZL_SEQUENCE_VIEW even when codeViewer is false');

// Escape must close Sequence View instead of leaving Program Detail
env.dispatchWin('keydown', { key: 'Escape' });
assert.strictEqual(seqEscHandled, 1, 'Escape must delegate to ZL_SEQUENCE_VIEW even when codeViewer is false');
assert.deepStrictEqual(S.getActiveDetail(), { view: 'programs', param: 'cbl/PROG01.cbl' }, 'Program Detail must stay open when Escape closes Sequence View');

// With zl-arch-on active, Escape must NOT leave Program Detail
document.documentElement.classList.add('zl-arch-on');
env.dispatchWin('keydown', { key: 'Escape' });
assert.deepStrictEqual(S.getActiveDetail(), { view: 'programs', param: 'cbl/PROG01.cbl' }, 'zl-arch-on must guard activeDetail Escape');
document.documentElement.classList.remove('zl-arch-on');
"""
    )
    run_node(seq_guard_script)

    # #1a: Opening Field Impact from Data Flow keeps zl-intel-scroll-lock set; closing clears it
    intel_src = load_ui_text("99c-cobol-intel.js")
    intel_lock_script = (
        _SHELL_DOM_HARNESS
        + r"""
const env = createShellEnv({
  codeViewer: true,
  server: { token: 'tok-fi', source: true },
  graph: { project: { name: 'BankDemo' }, files: [], nodes: [], links: [], routes: [], flows: [], datasets: [], screens: [] },
});
globalThis.fetch = async () => ({
  ok: true,
  status: 200,
  text: async () => JSON.stringify({
    field: 'CUST-ID', oldBytes: 10, newBytes: 20, deltaBytes: 10,
    offsetShifts: [], redefinesRisks: [], truncationRisks: [],
    jclRisks: [], ddlRisks: [], bmsRisks: [], programs: [],
    summary: { programsAffected: 0, copybooksAffected: 0, totalRisks: 0, severity: 'none' },
  }),
});
"""
        + intel_src
        + r"""
(async () => {
  await window.ZL_COBOL_INTEL.openDataFlow('CUST-ID', { path: 'cbl/A.cbl' });
  assert.strictEqual(document.body.classList.contains('zl-intel-scroll-lock'), true, 'DataFlow must lock scroll');
  await window.ZL_COBOL_INTEL.openFieldImpact('CUST-ID', { newPic: 'X(20)' });
  assert.strictEqual(document.body.classList.contains('zl-intel-scroll-lock'), true, 'Opening Field Impact from DataFlow must keep zl-intel-scroll-lock active');
  window.ZL_COBOL_INTEL.close(false);
  assert.strictEqual(document.body.classList.contains('zl-intel-scroll-lock'), false, 'Closing Field Impact must remove zl-intel-scroll-lock');
})().catch((e) => { console.error(e); process.exit(1); });
"""
    )
    run_node(intel_lock_script)

    # #8: Architect & Architect Diagram Escape guards include Field Impact modal, Spec modal, and map dropdowns/popovers
    for rel in ("15-architect.js", "16-architect-diagram/30-controller.js"):
        src = load_ui_text(rel)
        for sel in (
            "#ctxmenu:not([hidden])",
            "#flowmenu.open",
            "#legend.open",
            "#ask-sheet:not([hidden])",
            "#ask-warn.compact.expanded",
            "#zl-field-impact-modal:not([hidden])",
            "#zl-spec-modal:not([hidden])",
        ):
            assert sel in src, f"{rel} Escape guard missing {sel}"

    # #10 & #12.7: CSS cascade order for @media (max-width: 640px) and .zl-row-arrow grid exclusion
    shared_css = (
        page.LUCILLE_UI / "95-shell" / "styles" / "30-views-shared.css"
    ).read_text("utf-8")
    media640_idx = shared_css.rfind("@media (max-width: 640px)")
    assert media640_idx > shared_css.index(
        ".zl-detail-topbar .zl-detail-actions-right {"
    ), "@media (max-width: 640px) must appear after .zl-detail-topbar base rules"
    assert media640_idx > shared_css.index(".zl-detail-actions {"), (
        "@media (max-width: 640px) must appear after .zl-detail-actions base rules"
    )
    assert (
        ".zl-detail-topbar .zl-detail-actions-right { flex-wrap: wrap; }"
        in shared_css[media640_idx:]
    )
    assert ":not(:has(> .zl-row-arrow))" in shared_css

    # #12.5: removeLinOverlay syncs code-viewer overlay layer
    lin_view = load_ui_text("97-lineage/40-view.js")
    remove_fn = lin_view.split("function removeLinOverlay", 1)[1].split(
        "function renderLineage", 1
    )[0]
    assert remove_fn.count("window.ZL_CODE_VIEWER?.syncOverlayLayer?.()") >= 2

    # #12.9: transitionend waits for transform before setting hidden = true
    cv_src = load_ui_text("98-code-viewer.js")
    cs_src = load_ui_text("99-code-search.js")
    assert (
        "if (ev && ev.propertyName && ev.propertyName !== 'transform') return;"
        in cv_src
    )
    assert (
        "if (ev && ev.propertyName && ev.propertyName !== 'transform') return;"
        in cs_src
    )
