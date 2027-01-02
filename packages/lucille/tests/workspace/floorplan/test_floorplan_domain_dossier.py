"""Tests for the Floorplan Domain Dossier detail view (31-view-domains.js)."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from typing import Any

import pytest

from lucille.workspace.floorplan.page import LUCILLE_UI

SHELL_DIR = LUCILLE_UI / "95-shell"
DOMAINS_JS = SHELL_DIR / "31-view-domains.js"
CONTEXT_JS = SHELL_DIR / "00-context.js"
REL_JS = SHELL_DIR / "05-relationships.js"

_INLINE_HANDLER_RE = re.compile(
    r"\bon(?:click|change|input|submit|keydown|keyup|keypress|mouseover|mouseout|focus|blur|load|error)\s*=",
    re.IGNORECASE,
)


def _node_run(script: str) -> dict[str, Any]:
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
        timeout=25,
    )
    assert proc.returncode == 0, (
        f"node failed ({proc.returncode}):\n"
        f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    )
    return dict(json.loads(proc.stdout))


_MINI_DOM_JS = r"""
function decodeEntities(s) {
  return String(s || '')
    .replace(/&quot;/g, '"')
    .replace(/&#39;/g, "'")
    .replace(/&lt;/g, '<')
    .replace(/&gt;/g, '>')
    .replace(/&amp;/g, '&');
}

function escHtml(v) {
  return String(v ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

function escAttr(v) {
  return escHtml(v).replace(/'/g, '&#39;');
}

function camelData(k) {
  return k.slice(5).replace(/-([a-z0-9])/gi, (_, c) => c.toUpperCase());
}

class MiniEl {
  constructor(tag, attrs = {}) {
    this.tagName = String(tag || 'div').toUpperCase();
    this.attrs = {};
    this.dataset = {};
    this.children = [];
    this.parentNode = null;
    this.listeners = new Map();
    this.style = {};
    this._text = '';
    this._rawHtml = '';
    this.value = '';
    this.disabled = false;
    this.hidden = false;
    this.scrollTop = 0;
    this.isConnected = true;
    this._classes = new Set();
    for (const [k, v] of Object.entries(attrs)) {
      this.setAttribute(k, v);
    }
    const self = this;
    this.classList = {
      add(...cls) { for (const c of cls) if (c) self._classes.add(c); },
      remove(...cls) { for (const c of cls) self._classes.delete(c); },
      contains(c) { return self._classes.has(c); },
      toggle(c, force) {
        if (force === undefined) {
          if (self._classes.has(c)) { self._classes.delete(c); return false; }
          self._classes.add(c); return true;
        }
        if (force) self._classes.add(c); else self._classes.delete(c);
        return Boolean(force);
      },
    };
  }
  get id() { return this.attrs.id || ''; }
  set id(v) { this.setAttribute('id', v); }
  get className() { return [...this._classes].join(' '); }
  set className(v) {
    this._classes = new Set(String(v || '').split(/\s+/).filter(Boolean));
    this.attrs.class = this.className;
  }
  setAttribute(k, v) {
    const key = String(k).toLowerCase();
    const val = v === true ? '' : String(v ?? '');
    this.attrs[key] = val;
    if (key === 'class') this._classes = new Set(val.split(/\s+/).filter(Boolean));
    if (key === 'hidden') this.hidden = true;
    if (key === 'disabled') this.disabled = true;
    if (key === 'value') this.value = val;
    if (key.startsWith('data-')) this.dataset[camelData(key)] = val;
  }
  getAttribute(k) {
    const key = String(k).toLowerCase();
    if (key === 'hidden') return this.hidden ? '' : null;
    if (key === 'class') return this.className;
    return Object.prototype.hasOwnProperty.call(this.attrs, key) ? this.attrs[key] : null;
  }
  hasAttribute(k) {
    const key = String(k).toLowerCase();
    if (key === 'hidden') return Boolean(this.hidden);
    if (key === 'disabled') return Boolean(this.disabled);
    return Object.prototype.hasOwnProperty.call(this.attrs, key);
  }
  appendChild(child) {
    child.parentNode = this;
    this.children.push(child);
    return child;
  }
  addEventListener(type, fn) {
    if (!this.listeners.has(type)) this.listeners.set(type, []);
    this.listeners.get(type).push(fn);
  }
  dispatchEvent(ev) {
    const e = ev || {};
    if (!e.target) e.target = this;
    e.currentTarget = this;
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
  }
  click() { this.dispatchEvent({ type: 'click' }); }
  focus() { global.document.activeElement = this; }
  matches(selector) {
    const parts = String(selector || '').split(',').map((s) => s.trim()).filter(Boolean);
    return parts.some((part) => matchSimple(this, part));
  }
  closest(selector) {
    let cur = this;
    while (cur) {
      if (cur.matches(selector)) return cur;
      cur = cur.parentNode;
    }
    return null;
  }
  querySelectorAll(selector) {
    const out = [];
    const parts = String(selector || '').split(',').map((s) => s.trim()).filter(Boolean);
    const walk = (node) => {
      for (const ch of node.children) {
        if (parts.some((p) => matchComplex(ch, p, this))) out.push(ch);
        walk(ch);
      }
    };
    walk(this);
    return out;
  }
  querySelector(selector) {
    return this.querySelectorAll(selector)[0] || null;
  }
  get textContent() {
    if (!this.children.length) return this._text;
    return this._text + this.children.map((c) => c.textContent).join('');
  }
  set textContent(v) {
    this.children = [];
    this._text = String(v ?? '');
    this._rawHtml = this._text;
  }
  get innerHTML() {
    if (!this.children.length) return this._rawHtml || this._text;
    const serialize = (el) => {
      const tag = el.tagName.toLowerCase();
      const attrParts = Object.entries(el.attrs).map(([k, v]) => (
        v === '' ? k : `${k}="${escAttr(v)}"`
      ));
      const open = attrParts.length ? `<${tag} ${attrParts.join(' ')}>` : `<${tag}>`;
      if (VOID_TAGS.has(tag)) return open;
      const body = el.children.length
        ? escHtml(el._text) + el.children.map(serialize).join('')
        : (el._rawHtml || escHtml(el._text));
      return `${open}${body}</${tag}>`;
    };
    return escHtml(this._text) + this.children.map(serialize).join('');
  }
  set innerHTML(htmlStr) {
    this._rawHtml = String(htmlStr ?? '');
    this.children = [];
    this._text = '';
    parseHtmlInto(this, this._rawHtml);
  }
}

function matchSimple(el, sel) {
  let s = sel.trim();
  if (!s) return false;
  const attrRe = /\[([a-zA-Z0-9_-]+)(?:=(?:"([^"]*)"|'([^']*)'|([^\]]*)))?\]/g;
  let m;
  while ((m = attrRe.exec(s)) !== null) {
    const name = m[1].toLowerCase();
    const expected = m[2] ?? m[3] ?? m[4];
    if (expected === undefined) {
      if (!el.hasAttribute(name)) return false;
    } else {
      if (el.getAttribute(name) !== expected) return false;
    }
  }
  s = s.replace(attrRe, '');
  const idMatch = s.match(/#([a-zA-Z0-9_-]+)/);
  if (idMatch) {
    if (el.id !== idMatch[1]) return false;
    s = s.replace(/#[a-zA-Z0-9_-]+/g, '');
  }
  const clsMatches = [...s.matchAll(/\.([a-zA-Z0-9_-]+)/g)];
  for (const cm of clsMatches) {
    if (!el.classList.contains(cm[1])) return false;
  }
  s = s.replace(/\.[a-zA-Z0-9_-]+/g, '').trim();
  if (s && s !== '*' && el.tagName !== s.toUpperCase()) return false;
  return true;
}

function matchComplex(el, sel, root) {
  const tokens = sel.trim().split(/\s+/).filter(Boolean);
  if (!tokens.length) return false;
  if (!matchSimple(el, tokens[tokens.length - 1])) return false;
  let cur = el.parentNode;
  for (let i = tokens.length - 2; i >= 0; i -= 1) {
    let found = false;
    while (cur) {
      if (matchSimple(cur, tokens[i])) { found = true; cur = cur.parentNode; break; }
      if (cur === root) break;
      cur = cur.parentNode;
    }
    if (!found) return false;
  }
  return true;
}

const VOID_TAGS = new Set(['input', 'br', 'hr', 'img', 'meta', 'link', 'col', 'path', 'line', 'rect', 'circle', 'polyline', 'polygon', 'ellipse']);
function parseHtmlInto(root, html) {
  const stack = [root];
  const tokenRe = /<!--[\s\S]*?-->|<\/([a-zA-Z0-9-]+)\s*>|<([a-zA-Z0-9-]+)((?:\s+[^<>]*?)?)(\/?)\s*>|([^<]+)/g;
  let m;
  while ((m = tokenRe.exec(html)) !== null) {
    if (m[0].startsWith('<!--')) continue;
    if (m[1]) {
      const closeTag = m[1].toUpperCase();
      for (let i = stack.length - 1; i > 0; i -= 1) {
        if (stack[i].tagName === closeTag) {
          stack.length = i;
          break;
        }
      }
    } else if (m[2]) {
      const tag = m[2].toLowerCase();
      const rawAttrs = m[3] || '';
      const selfClose = Boolean(m[4]) || VOID_TAGS.has(tag);
      const attrs = {};
      const aRe = /([a-zA-Z0-9_:-]+)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'=<>`]+)))?/g;
      let am;
      while ((am = aRe.exec(rawAttrs)) !== null) {
        attrs[am[1]] = am[2] !== undefined ? decodeEntities(am[2])
          : (am[3] !== undefined ? decodeEntities(am[3])
            : (am[4] !== undefined ? decodeEntities(am[4]) : true));
      }
      const el = new MiniEl(tag, attrs);
      stack[stack.length - 1].appendChild(el);
      if (!selfClose) stack.push(el);
    } else if (m[5]) {
      const top = stack[stack.length - 1];
      top._text += decodeEntities(m[5]);
    }
  }
}

function createDomEnv() {
  const body = new MiniEl('body');
  const main = new MiniEl('main', { id: 'zl-main' });
  body.appendChild(main);
  const doc = {
    body,
    documentElement: new MiniEl('html'),
    activeElement: null,
    createElement(tag) { return new MiniEl(tag); },
    getElementById(id) {
      if (body.id === id) return body;
      return body.querySelector('#' + id);
    },
    querySelector(sel) { return body.querySelector(sel); },
    querySelectorAll(sel) { return body.querySelectorAll(sel); },
    addEventListener() {},
  };
  const win = {
    document: doc,
    innerWidth: 1280,
    innerHeight: 800,
    addEventListener() {},
    matchMedia() { return { matches: false }; },
    location: { href: '' },
  };
  global.window = win;
  global.document = doc;
  global.Event = class Event { constructor(type) { this.type = type; } };
  return { win, doc, body, main };
}

async function flushMicrotasks(n = 8) {
  for (let i = 0; i < n; i += 1) {
    await new Promise((r) => setImmediate(r));
  }
}
"""

_SAMPLE_GRAPH: dict[str, Any] = {
    "project": {"name": "CardDemo"},
    "nodes": [
        {
            "id": "area.orders",
            "label": "Orders",
            "summary": "Customer order intake and validation",
        },
        {
            "id": "area.billing",
            "label": "Billing",
            "summary": "Invoice generation and statement billing",
        },
        {
            "id": "area.ledger",
            "label": "Ledger",
            "summary": "General ledger posting and settlement",
        },
        {
            "id": "ext.datasets.BILL_INVOICE",
            "label": "BILL_INVOICE",
            "dataset": "BILL_INVOICE",
            "kind": "VSAM",
        },
        {
            "id": "ext.datasets.CUST_MASTER",
            "label": "CUST_MASTER",
            "dataset": "CUST_MASTER",
            "kind": "VSAM",
        },
        {
            "id": "ext.db2.GL_POSTINGS",
            "label": "GL_POSTINGS",
            "kind": "DB2",
        },
    ],
    "files": [
        {
            "p": "cbl/ORD01.cbl",
            "name": "ORD01",
            "l": "cobol",
            "kind": "program",
            "d": "Order intake controller",
            "loc": 200,
            "n": "area.orders",
        },
        {
            "p": "cbl/BILL01.cbl",
            "name": "BILL01",
            "l": "cobol",
            "kind": "program",
            "d": "Billing transaction entry",
            "loc": 350,
            "n": "area.billing",
        },
        {
            "p": "cbl/BILL02.cbl",
            "name": "BILL02",
            "l": "cobol",
            "kind": "program",
            "d": "Billing statement writer",
            "loc": 250,
            "n": "area.billing",
        },
        {
            "p": "cpy/BILLCOPY.cpy",
            "name": "BILLCOPY",
            "l": "copybook",
            "kind": "copybook",
            "d": "Invoice record layout",
            "loc": 90,
            "n": "area.billing",
        },
        {
            "p": "jcl/BILLNIGHT.jcl",
            "name": "BILLNIGHT",
            "l": "jcl",
            "kind": "job",
            "d": "Nightly billing batch run",
            "loc": 40,
            "n": "area.billing",
        },
        {
            "p": "cbl/LEDG01.cbl",
            "name": "LEDG01",
            "l": "cobol",
            "kind": "program",
            "d": "General ledger poster",
            "loc": 180,
            "n": "area.ledger",
        },
    ],
    "links": [
        {"a": "f:cbl/ORD01.cbl", "b": "f:cbl/BILL01.cbl", "k": "call"},
        {"a": "f:cbl/BILL02.cbl", "b": "f:cbl/LEDG01.cbl", "k": "call"},
        {"a": "f:cbl/BILL02.cbl", "b": "n:ext.db2.GL_POSTINGS", "k": "write"},
        {"a": "f:cbl/LEDG01.cbl", "b": "n:ext.db2.GL_POSTINGS", "k": "read"},
    ],
    "routes": [
        {"m": "TRAN", "p": "BL01", "f": "cbl/BILL01.cbl", "d": "Billing inquiry"},
    ],
    "screens": [
        {
            "id": "scr.BILLSCRN",
            "name": "BILLSCRN",
            "url": "BL01",
            "file": "cbl/BILL01.cbl",
            "description": "Billing main screen",
            "tags": ["CICS", "BMS"],
            "behind": [{"id": "f:cbl/BILL01.cbl", "kind": "screen"}],
        }
    ],
    "flows": [
        {
            "id": "job.BILLNIGHT",
            "title": "Nightly Billing Run",
            "about": "jcl/BILLNIGHT.jcl",
            "steps": [
                {"ref": "f:jcl/BILLNIGHT.jcl", "note": "Start nightly billing"},
                {"ref": "f:cbl/BILL02.cbl", "note": "Generate statements"},
            ],
        }
    ],
    "datasets": [
        {
            "name": "BILL_INVOICE",
            "kind": "VSAM",
            "readers": ["cbl/BILL01.cbl"],
            "writers": ["cbl/BILL02.cbl"],
        },
        {
            "name": "CUST_MASTER",
            "kind": "VSAM",
            "readers": ["cbl/ORD01.cbl", "cbl/BILL01.cbl"],
            "writers": ["cbl/ORD01.cbl"],
        },
    ],
    "code": {
        "cbl/ORD01.cbl": {
            "calls": [["BILL01", [42], "cbl/BILL01.cbl", "CALL"]],
            "copies": [],
            "data": [["CUST_MASTER", "VSAM", "read/write", [18]]],
        },
        "cbl/BILL01.cbl": {
            "calls": [],
            "copies": [["BILLCOPY", [12], "cpy/BILLCOPY.cpy"]],
            "data": [
                ["BILL_INVOICE", "VSAM", "read", [55]],
                ["CUST_MASTER", "VSAM", "read", [61]],
            ],
        },
        "cbl/BILL02.cbl": {
            "calls": [["LEDG01", [88], "cbl/LEDG01.cbl", "CALL"]],
            "copies": [],
            "data": [
                ["BILL_INVOICE", "VSAM", "write", [72]],
                ["GL_POSTINGS", "DB2", "write", [95]],
            ],
        },
    },
}


def test_domains_js_syntax_and_strict_csp() -> None:
    """31-view-domains.js parses with node --check and has zero inline event handlers."""
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    proc = subprocess.run(
        [node, "--check", str(DOMAINS_JS)],
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=15,
    )
    assert proc.returncode == 0, f"node --check failed:\n{proc.stderr}"
    src = DOMAINS_JS.read_text(encoding="utf-8")
    assert not _INLINE_HANDLER_RE.findall(src), "Inline event handlers found"
    assert "eval(" not in src
    assert "new Function" not in src


def test_domain_dossier_standalone_complete_workflow() -> None:
    """Domain Dossier renders Entry Points, Boundaries, Private/Shared Stores, and Members without 05-relationships.js."""
    ctx_src = CONTEXT_JS.read_text(encoding="utf-8")
    domains_src = DOMAINS_JS.read_text(encoding="utf-8")

    script = (
        _MINI_DOM_JS
        + "\n"
        + f"""
const CTX_SRC = {json.dumps(ctx_src)};
const DOMAINS_SRC = {json.dumps(domains_src)};
const GRAPH = {json.dumps(_SAMPLE_GRAPH)};

const {{ win, doc, main }} = createDomEnv();
const events = {{
  mapOpened: [],
  neighborhoodOpened: [],
  connectionsOpened: [],
  txOpened: [],
  batchOpened: [],
  progOpened: [],
  resOpened: [],
  lineageOpened: [],
  codeOpened: [],
}};

win.FLOORPLAN_FEATURES = {{ codeViewer: true }};
win.FLOORPLAN_SERVER = null;
win.ZL_OPEN_CODE = (path, opts) => events.codeOpened.push({{ path, label: opts?.label || '' }});
win.ZL_OPEN_NEIGHBORHOOD = (id) => events.neighborhoodOpened.push(id);
win.ZL_OPEN_CONNECTIONS = (id) => events.connectionsOpened.push(id);
win.ZL_OPEN_LINEAGE = (name, kind) => events.lineageOpened.push({{ name, kind }});
win.Floorplan = {{
  h: escHtml,
  hk: escAttr,
  exists: () => true,
  children: () => ['f:cbl/BILL01.cbl'],
  go: (id) => events.mapOpened.push(id),
  reveal: (id) => events.mapOpened.push(id),
  stopFlow: () => {{}},
  graph: GRAPH,
}};

eval(CTX_SRC);
win.ZL_SHELL.main = main;
win.ZL_SHELL.setView = () => {{}};
win.ZL_SHELL.renderTransactionDetail = (target, ret, backLbl) => {{
  events.txOpened.push({{ target, hasReturn: typeof ret === 'function', backLbl }});
}};
win.ZL_SHELL.renderBatchDetail = (target, ret, backLbl) => {{
  events.batchOpened.push({{ target, hasReturn: typeof ret === 'function', backLbl }});
}};
win.ZL_SHELL.renderProgramDetail = (prog, ret, backLbl) => {{
  events.progOpened.push({{ path: prog.path, name: prog.name, hasReturn: typeof ret === 'function', backLbl }});
}};
win.ZL_SHELL.renderResourceDetail = (item, ret, backLbl) => {{
  events.resOpened.push({{ name: item.name, hasReturn: typeof ret === 'function', backLbl }});
}};
eval(DOMAINS_SRC);

// 1. Render Domains grid & verify Map button stops propagation
win.ZL_SHELL.views.domains();
const billingMapBtn = main.querySelector('[data-domain-map="area.billing"]');
billingMapBtn.click();
const stillOnGridAfterMapBtn = Boolean(doc.getElementById('zl-domain-grid'));

// 2. Click Billing domain card -> opens Domain Dossier
const billingCard = main.querySelector('.zl-domain-card[data-id="area.billing"]');
billingCard.click();
const dossierPage = main.querySelector('.zl-dossier-page');
const dossierHtml = main.innerHTML;

// KPI values
const kpis = {{}};
for (const el of main.querySelectorAll('.zl-dossier-kpi')) {{
  kpis[el.dataset.kpi] = el.querySelector('.zl-dossier-kpi-val')?.textContent?.trim();
}}

// Top bar actions
doc.getElementById('zl-domain-neighborhood')?.click();
doc.getElementById('zl-domain-path')?.click();
doc.getElementById('zl-domain-map')?.click();

// Entry point clicks
main.querySelector('[data-entry-kind="tx"]')?.click();
main.querySelector('[data-entry-kind="screen"]')?.click();
main.querySelector('[data-entry-kind="batch"]')?.click();

// Inspect boundary HTML
const inboundHtml = doc.getElementById('zl-domain-inbound')?.innerHTML || '';
const outboundHtml = doc.getElementById('zl-domain-outbound')?.innerHTML || '';

// Inspect private vs shared stores HTML
const privateHtml = doc.getElementById('zl-domain-private-stores')?.innerHTML || '';
const sharedHtml = doc.getElementById('zl-domain-shared-stores')?.innerHTML || '';

// Click Lineage button on a private store (should not trigger resource detail)
const resCountBeforeLineage = events.resOpened.length;
doc.querySelector('#zl-domain-private-stores [data-domain-lineage]')?.click();
const resCountAfterLineage = events.resOpened.length;

// Click the private store row -> should open Resource Detail
doc.querySelector('#zl-domain-private-stores .zl-dossier-store-row')?.click();

// Member table search & language filter
const initialMemberPaths = main.querySelectorAll('.zl-domain-member-row').map((r) => r.dataset.memberPath);
const copyPill = main.querySelector('#zl-domain-member-langs [data-member-lang="COPYBOOK"]');
copyPill?.click();
const copybookOnlyPaths = main.querySelectorAll('.zl-domain-member-row').map((r) => r.dataset.memberPath);
main.querySelector('#zl-domain-member-langs [data-member-lang="ALL"]')?.click();

const memberSearch = doc.getElementById('zl-domain-member-search');
memberSearch.value = 'BILL02';
memberSearch.dispatchEvent(new Event('input'));
const searchedMemberPaths = main.querySelectorAll('.zl-domain-member-row').map((r) => r.dataset.memberPath);

// Click inline View Source on member (must not trigger renderProgramDetail)
const progCountBeforeCode = events.progOpened.length;
main.querySelector('.zl-domain-member-row [data-domain-member-code]')?.click();
const progCountAfterCode = events.progOpened.length;

// Click member row -> opens renderProgramDetail with back callback
main.querySelector('.zl-domain-member-row')?.click();

// Click neighbor domain card (Orders) -> navigates into Orders Domain Dossier
doc.querySelector('#zl-domain-inbound [data-domain-jump="area.orders"]')?.click();
const jumpedDomainId = main.querySelector('.zl-dossier-page')?.dataset?.domainId || '';
const jumpedBackLabel = doc.getElementById('zl-domain-back')?.textContent?.trim() || '';

// Click Back from Orders -> returns to Billing Dossier, then Back -> returns to Domains grid
doc.getElementById('zl-domain-back')?.click();
const returnedToBillingId = main.querySelector('.zl-dossier-page')?.dataset?.domainId || '';
doc.getElementById('zl-domain-back')?.click();
const backOnGrid = Boolean(doc.getElementById('zl-domain-grid'));

console.log(JSON.stringify({{
  exportedFn: typeof win.ZL_SHELL.renderDomainDetail === 'function',
  stillOnGridAfterMapBtn,
  dossierDomainId: dossierPage?.dataset?.domainId || '',
  hasSummary: dossierHtml.includes('Invoice generation and statement billing'),
  kpis,
  inboundHasOrders: inboundHtml.includes('Orders') && inboundHtml.includes('ORD01') && inboundHtml.includes('BILL01'),
  outboundHasLedger: outboundHtml.includes('Ledger') && outboundHtml.includes('BILL02') && outboundHtml.includes('LEDG01'),
  privateHasBillInvoice: privateHtml.includes('BILL_INVOICE') && privateHtml.includes('Private') && !privateHtml.includes('CUST_MASTER'),
  sharedHasCustAndGl: sharedHtml.includes('CUST_MASTER') && sharedHtml.includes('GL_POSTINGS') && sharedHtml.includes('Shared') && sharedHtml.includes('Orders') && sharedHtml.includes('Ledger') && !sharedHtml.includes('BILL_INVOICE'),
  lineageStoppedRowClick: resCountBeforeLineage === resCountAfterLineage,
  initialMemberPaths,
  copybookOnlyPaths,
  searchedMemberPaths,
  codeBtnStoppedRowClick: progCountBeforeCode === progCountAfterCode,
  jumpedDomainId,
  jumpedBackLabel,
  returnedToBillingId,
  backOnGrid,
  events,
}}));
"""
    )

    out = _node_run(script)
    assert out["exportedFn"] is True
    assert out["stillOnGridAfterMapBtn"] is True
    assert out["dossierDomainId"] == "area.billing"
    assert out["hasSummary"] is True
    assert out["kpis"] == {
        "members": "4",
        "loc": "730",
        "entries": "3",
        "private": "1",
        "shared": "2",
        "neighbors": "2",
    }
    assert out["inboundHasOrders"] is True
    assert out["outboundHasLedger"] is True
    assert out["privateHasBillInvoice"] is True
    assert out["sharedHasCustAndGl"] is True
    assert out["lineageStoppedRowClick"] is True
    assert sorted(out["initialMemberPaths"]) == [
        "cbl/BILL01.cbl",
        "cbl/BILL02.cbl",
        "cpy/BILLCOPY.cpy",
        "jcl/BILLNIGHT.jcl",
    ]
    assert out["copybookOnlyPaths"] == ["cpy/BILLCOPY.cpy"]
    assert out["searchedMemberPaths"] == ["cbl/BILL02.cbl"]
    assert out["codeBtnStoppedRowClick"] is True
    assert out["jumpedDomainId"] == "area.orders"
    assert "Back to Billing" in out["jumpedBackLabel"]
    assert out["returnedToBillingId"] == "area.billing"
    assert out["backOnGrid"] is True

    ev = out["events"]
    assert ev["mapOpened"][0] == "n:area.billing"
    assert ev["neighborhoodOpened"] == ["n:area.billing"]
    assert ev["connectionsOpened"] == ["n:area.billing"]
    assert ev["txOpened"][0]["target"] == "BL01"
    assert ev["txOpened"][0]["hasReturn"] is True
    assert ev["txOpened"][0]["backLbl"] == "Back to Billing"
    assert ev["batchOpened"][0]["target"] == "job.BILLNIGHT"
    assert ev["batchOpened"][0]["backLbl"] == "Back to Billing"
    assert ev["resOpened"][0]["name"] == "BILL_INVOICE"
    assert ev["resOpened"][0]["backLbl"] == "Back to Billing"
    assert ev["lineageOpened"][0]["name"] == "BILL_INVOICE"
    assert ev["codeOpened"][0]["path"] == "cbl/BILL02.cbl"
    assert ev["progOpened"][0]["path"] == "cbl/BILL02.cbl"
    assert ev["progOpened"][0]["backLbl"] == "Back to Billing"


def test_domain_dossier_with_rel_engine_and_xss_escaping() -> None:
    """Domain Dossier delegates to S.rel.domainDossier when present and escapes untrusted text."""
    ctx_src = CONTEXT_JS.read_text(encoding="utf-8")
    domains_src = DOMAINS_JS.read_text(encoding="utf-8")
    rel_src = REL_JS.read_text(encoding="utf-8") if REL_JS.is_file() else ""

    script = (
        _MINI_DOM_JS
        + "\n"
        + f"""
const CTX_SRC = {json.dumps(ctx_src)};
const REL_SRC = {json.dumps(rel_src)};
const DOMAINS_SRC = {json.dumps(domains_src)};
const GRAPH = {json.dumps(_SAMPLE_GRAPH)};

function runWithRealRel() {{
  if (!REL_SRC) return {{ skipped: true }};
  const {{ win, doc, main }} = createDomEnv();
  win.FLOORPLAN_FEATURES = {{ codeViewer: false }};
  win.Floorplan = {{ h: escHtml, hk: escAttr, exists: () => true, graph: GRAPH }};
  eval(CTX_SRC);
  win.ZL_SHELL.main = main;
  eval(REL_SRC);
  eval(DOMAINS_SRC);

  win.ZL_SHELL.renderDomainDetail('n:area.billing');
  const html = main.innerHTML;
  return {{
    skipped: false,
    hasRel: Boolean(win.ZL_SHELL.rel && typeof win.ZL_SHELL.rel.domainDossier === 'function'),
    hasInboundOrders: (doc.getElementById('zl-domain-inbound')?.innerHTML || '').includes('Orders'),
    hasOutboundLedger: (doc.getElementById('zl-domain-outbound')?.innerHTML || '').includes('Ledger'),
    hasPrivateBill: (doc.getElementById('zl-domain-private-stores')?.innerHTML || '').includes('BILL_INVOICE'),
    hasSharedCust: (doc.getElementById('zl-domain-shared-stores')?.innerHTML || '').includes('CUST_MASTER'),
    hasEntryTx: (doc.getElementById('zl-domain-entries')?.innerHTML || '').includes('BL01'),
    hasTitle: html.includes('Billing'),
  }};
}}

function runWithMockedRelXss() {{
  const {{ win, main }} = createDomEnv();
  let calledWith = '';
  win.FLOORPLAN_FEATURES = {{ codeViewer: false }};
  win.Floorplan = {{ h: escHtml, hk: escAttr, exists: () => true, graph: GRAPH }};
  eval(CTX_SRC);
  win.ZL_SHELL.main = main;
  win.ZL_SHELL.rel = {{
    domainDossier(id) {{
      calledWith = id;
      return {{
        id,
        label: 'Billing <script>alert(1)</script>',
        summary: 'Summary <img src=x onerror=alert(2)>',
        members: [],
        loc: 42,
        entryPoints: {{ transactions: [], screens: [], batch: [] }},
        inboundDomains: [],
        outboundDomains: [],
        privateStores: [{{ name: 'STORE_<bad>', kind: 'VSAM', readers: [], writers: [] }}],
        sharedStores: [],
      }};
    }},
  }};
  eval(DOMAINS_SRC);
  win.ZL_SHELL.renderDomainDetail('area.billing');
  const rawHtml = main._rawHtml;
  const html = main.innerHTML;
  return {{
    calledWith,
    noInjectedTags: main.querySelector('script') === null && main.querySelector('img') === null,
    rawScriptAbsent: !rawHtml.includes('<script>alert(1)</script>') && !rawHtml.includes('<img src=x'),
    escapedPresent: html.includes('&lt;script&gt;alert(1)&lt;/script&gt;') && html.includes('STORE_&lt;bad&gt;'),
  }};
}}

console.log(JSON.stringify({{
  realRel: runWithRealRel(),
  mockedXss: runWithMockedRelXss(),
}}));
"""
    )

    out = _node_run(script)
    real_rel = out["realRel"]
    if not real_rel["skipped"]:
        assert real_rel["hasRel"] is True
        assert real_rel["hasTitle"] is True
        assert real_rel["hasInboundOrders"] is True
        assert real_rel["hasOutboundLedger"] is True
        assert real_rel["hasPrivateBill"] is True
        assert real_rel["hasSharedCust"] is True
        assert real_rel["hasEntryTx"] is True

    xss = out["mockedXss"]
    assert xss["calledWith"] == "area.billing"
    assert xss["noInjectedTags"] is True
    assert xss["rawScriptAbsent"] is True
    assert xss["escapedPresent"] is True


def test_domain_dossier_extraction_planner_handoff_and_gating() -> None:
    """Extraction Planner button in Domain Dossier returns to Domains with planner open and loaded when live+cv."""
    ctx_src = CONTEXT_JS.read_text(encoding="utf-8")
    domains_src = DOMAINS_JS.read_text(encoding="utf-8")

    script = (
        _MINI_DOM_JS
        + "\n"
        + f"""
const CTX_SRC = {json.dumps(ctx_src)};
const DOMAINS_SRC = {json.dumps(domains_src)};
const GRAPH = {json.dumps(_SAMPLE_GRAPH)};

async function runCase(codeViewer, withServer) {{
  const {{ win, doc, main }} = createDomEnv();
  const requests = [];
  win.FLOORPLAN_FEATURES = {{ codeViewer }};
  win.FLOORPLAN_SERVER = withServer ? {{ token: 'tok-dd', source: true }} : null;
  win.Floorplan = {{ h: escHtml, hk: escAttr, exists: () => true, graph: GRAPH }};
  global.fetch = async (url, opts) => {{
    requests.push({{ url, token: opts?.headers?.['X-Floorplan-Token'] }});
    return {{
      ok: true,
      status: 200,
      text: async () => JSON.stringify({{
        groupBy: 'domain',
        summary: {{ totalSlices: 1, ready: 1, moderate: 0, coupled: 0 }},
        slices: [
          {{
            id: 'area.billing',
            name: 'billing',
            label: 'Billing',
            readinessScore: 88,
            tier: 'ready',
            programs: ['cbl/BILL01.cbl'],
            copybooks: ['cpy/BILLCOPY.cpy'],
            sharedMutableStores: [{{ name: 'CUST_MASTER', kind: 'VSAM' }}],
            deductions: [],
          }},
        ],
      }}),
    }};
  }};
  eval(CTX_SRC);
  win.ZL_SHELL.main = main;
  eval(DOMAINS_SRC);

  win.ZL_SHELL.renderDomainDetail('area.billing');
  const plannerBtn = doc.getElementById('zl-domain-planner');
  let panelVisible = false;
  let panelHtml = '';
  if (plannerBtn) {{
    plannerBtn.click();
    await flushMicrotasks();
    const panel = doc.getElementById('zl-slice-panel');
    panelVisible = Boolean(panel && !panel.hidden);
    panelHtml = panel ? panel.innerHTML : '';
  }}
  return {{
    hasPlannerBtn: Boolean(plannerBtn),
    panelVisible,
    hasScore: panelHtml.includes('88') && panelHtml.includes('CUST_MASTER'),
    requests,
  }};
}}

(async () => {{
  const enabled = await runCase(true, true);
  const offline = await runCase(true, false);
  const flagOff = await runCase(false, true);
  console.log(JSON.stringify({{ enabled, offline, flagOff }}));
}})().catch((e) => {{ console.error(e); process.exit(1); }});
"""
    )

    out = _node_run(script)
    assert out["enabled"]["hasPlannerBtn"] is True
    assert out["enabled"]["panelVisible"] is True
    assert out["enabled"]["hasScore"] is True
    assert out["enabled"]["requests"][0]["url"] == "/api/slice?by=domain&openapi=0"
    assert out["enabled"]["requests"][0]["token"] == "tok-dd"

    for disabled in (out["offline"], out["flagOff"]):
        assert disabled["hasPlannerBtn"] is False
        assert disabled["panelVisible"] is False
        assert disabled["requests"] == []
