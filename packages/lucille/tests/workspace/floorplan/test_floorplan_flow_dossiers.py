"""Tests for Batch Step-by-Step Pipeline (36-view-batch.js) and Online Transaction
End-to-End Chain (34-view-transactions.js) detail views in the Floorplan shell."""

from __future__ import annotations

import json
import re
import subprocess

from lucille.workspace.floorplan import page
from tests.workspace.floorplan._ui_helpers import (
    load_ui_files,
    require_node,
    run_node_json,
)

SHELL_DIR = page.LUCILLE_UI / "95-shell"
BATCH_JS = SHELL_DIR / "36-view-batch.js"
TX_JS = SHELL_DIR / "34-view-transactions.js"

_INLINE_HANDLER_RE = re.compile(
    r"\bon(?:click|change|input|submit|keydown|keyup|keypress|mouseover|mouseout|focus|blur|load|error)\s*=",
    re.IGNORECASE,
)

# Lightweight in-memory DOM harness for executing 95-shell views in Node.
_MINI_DOM_JS = r"""
function decodeEntities(s) {
  return String(s || '')
    .replace(/&quot;/g, '"')
    .replace(/&#39;/g, "'")
    .replace(/&lt;/g, '<')
    .replace(/&gt;/g, '>')
    .replace(/&amp;/g, '&');
}

function camelData(k) {
  return k.slice(5).replace(/-([a-z0-9])/gi, (_, c) => c.toUpperCase());
}

const VOID_TAGS = new Set(['area', 'base', 'br', 'col', 'embed', 'hr', 'img', 'input', 'link', 'meta', 'param', 'source', 'track', 'wbr']);

function escAttr(v) {
  return String(v ?? '').replace(/&/g, '&amp;').replace(/"/g, '&quot;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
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
    for (const [k, v] of Object.entries(attrs)) this.setAttribute(k, v);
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
    e.preventDefault = e.preventDefault || (() => { e.defaultPrevented = true; });
    e.stopPropagation = e.stopPropagation || (() => { e._stopped = true; });
    let cur = this;
    while (cur) {
      e.currentTarget = cur;
      for (const fn of (cur.listeners.get(e.type) || [])) fn(e);
      if (e._stopped) break;
      cur = cur.parentNode;
    }
  }
  click() { this.dispatchEvent({ type: 'click' }); }
  focus() { global.document.activeElement = this; }
  matches(selector) {
    return String(selector || '').split(',').map((s) => s.trim()).filter(Boolean).some((p) => matchSimple(this, p));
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
  querySelector(selector) { return this.querySelectorAll(selector)[0] || null; }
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
    if (!this.children.length) return this._rawHtml || escText(this._text);
    const serialize = (el) => {
      const tag = el.tagName.toLowerCase();
      const attrParts = Object.entries(el.attrs).map(([k, v]) => (v === '' ? k : `${k}="${escAttr(v)}"`));
      const open = attrParts.length ? `<${tag} ${attrParts.join(' ')}>` : `<${tag}>`;
      if (VOID_TAGS.has(tag)) return open;
      const body = el.children.length
        ? escText(el._text) + el.children.map(serialize).join('')
        : (el._rawHtml || escText(el._text));
      return `${open}${body}</${tag}>`;
    };
    return escText(this._text) + this.children.map(serialize).join('');
  }
  set innerHTML(htmlStr) {
    this._rawHtml = String(htmlStr ?? '');
    this.children = [];
    this._text = '';
    parseHtmlInto(this, this._rawHtml);
  }
}

function escText(v) {
  return String(v ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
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
    } else if (el.getAttribute(name) !== expected) {
      return false;
    }
  }
  s = s.replace(attrRe, '');
  const idMatch = s.match(/#([a-zA-Z0-9_-]+)/);
  if (idMatch) {
    if (el.id !== idMatch[1]) return false;
    s = s.replace(idMatch[0], '');
  }
  const classes = [];
  s = s.replace(/\.([a-zA-Z0-9_-]+)/g, (_, c) => { classes.push(c); return ''; });
  for (const c of classes) if (!el.classList.contains(c)) return false;
  const tag = s.trim();
  if (tag && tag !== '*' && el.tagName !== tag.toUpperCase()) return false;
  return true;
}

function matchComplex(el, sel, root) {
  const tokens = sel.trim().split(/\s+/);
  if (!matchSimple(el, tokens[tokens.length - 1])) return false;
  let cur = el.parentNode;
  for (let i = tokens.length - 2; i >= 0; i--) {
    const tok = tokens[i];
    if (tok === '>') {
      i -= 1;
      if (!cur || cur === root || !matchSimple(cur, tokens[i])) return false;
      cur = cur.parentNode;
      continue;
    }
    let found = false;
    while (cur && cur !== root) {
      if (matchSimple(cur, tok)) { found = true; cur = cur.parentNode; break; }
      cur = cur.parentNode;
    }
    if (!found) return false;
  }
  return true;
}

function parseHtmlInto(parent, html) {
  const stack = [parent];
  const tokenRe = /<!--[\s\S]*?-->|<\/([a-zA-Z0-9-]+)\s*>|<([a-zA-Z0-9-]+)([^>]*?)(\/?)>|([^<]+)/g;
  let m;
  while ((m = tokenRe.exec(html)) !== null) {
    const top = stack[stack.length - 1];
    if (m[1]) {
      const closing = m[1].toUpperCase();
      for (let i = stack.length - 1; i >= 1; i--) {
        if (stack[i].tagName === closing) { stack.length = i; break; }
      }
    } else if (m[2]) {
      const tag = m[2].toLowerCase();
      const rawAttrs = m[3] || '';
      const selfClose = Boolean(m[4]) || VOID_TAGS.has(tag);
      const attrs = {};
      const aRe = /([a-zA-Z0-9_:-]+)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'>/=`]+)))?/g;
      let am;
      while ((am = aRe.exec(rawAttrs)) !== null) {
        attrs[am[1]] = decodeEntities(am[2] ?? am[3] ?? am[4] ?? '');
      }
      const el = new MiniEl(tag, attrs);
      top.appendChild(el);
      if (!selfClose) stack.push(el);
    } else if (m[5]) {
      const txt = decodeEntities(m[5]);
      if (top.children.length === 0) top._text += txt;
      else top.children[top.children.length - 1]._text += txt;
    }
  }
}

function createHarness(graph, opts = {}) {
  const body = new MiniEl('body');
  const main = new MiniEl('main', { id: 'zl-main' });
  body.appendChild(main);
  const doc = {
    body,
    activeElement: null,
    getElementById(id) { return body.querySelector('#' + id); },
    querySelector(sel) { return body.querySelector(sel); },
    querySelectorAll(sel) { return body.querySelectorAll(sel); },
    createElement(tag) { return new MiniEl(tag); },
  };
  const calls = {
    playInMap: [],
    openInMap: [],
    openCode: [],
    openSeq: [],
    openImpact: [],
    openNeighborhood: [],
    openLineage: [],
    progDetail: [],
    resDetail: [],
    screenDetail: [],
    setView: [],
  };
  const escH = (v) => String(v ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
  const escHk = (v) => escH(v).replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  global.document = doc;
  global.window = {
    FLOORPLAN_FEATURES: { codeViewer: opts.codeViewer !== false },
    Floorplan: {
      graph,
      h: escH,
      hk: escHk,
      exists: () => true,
      startFlow: (id) => calls.playInMap.push(id),
      go: (id) => calls.openInMap.push(id),
      reveal: (id) => calls.openInMap.push(id),
      stopFlow: () => {},
    },
    ZL_OPEN_CODE: (p, o) => calls.openCode.push({ path: p, label: o?.label, context: o?.context }),
    ZL_OPEN_SEQUENCE: (o) => calls.openSeq.push({ job: o?.job, tran: o?.tran, path: o?.path, name: o?.name, kind: o?.kind }),
    ZL_OPEN_IMPACT: (id) => calls.openImpact.push(id),
    ZL_OPEN_NEIGHBORHOOD: (id) => calls.openNeighborhood.push(id),
    ZL_OPEN_LINEAGE: (name) => calls.openLineage.push(name),
  };
  return { main, doc, calls };
}
"""


def _sample_graph() -> dict[str, object]:
    return {
        "project": {"name": "CardDemo"},
        "meta": {},
        "files": [
            {
                "p": "jcl/NIGHTLY.jcl",
                "name": "NIGHTLY",
                "l": "JCL",
                "kind": "job",
                "d": "Nightly account posting job",
                "loc": 80,
            },
            {
                "p": "cobol/CBTRN01C.cbl",
                "name": "CBTRN01C",
                "l": "COBOL",
                "kind": "program",
                "d": "Validate daily transactions",
                "loc": 320,
            },
            {
                "p": "cobol/CBTRN02C.cbl",
                "name": "CBTRN02C",
                "l": "COBOL",
                "kind": "program",
                "d": "Post validated transactions to accounts",
                "loc": 450,
            },
            {
                "p": "cobol/COSGN00C.cbl",
                "name": "COSGN00C",
                "l": "COBOL",
                "kind": "program",
                "d": "CardDemo sign-on screen",
                "loc": 280,
            },
            {
                "p": "cobol/COMEN01C.cbl",
                "name": "COMEN01C",
                "l": "COBOL",
                "kind": "program",
                "d": "Main menu router",
                "loc": 210,
            },
            {
                "p": "cobol/COACTVWC.cbl",
                "name": "COACTVWC",
                "l": "COBOL",
                "kind": "program",
                "d": "Account view service",
                "loc": 310,
            },
            {
                "p": "cobol/IMSUPD01.cbl",
                "name": "IMSUPD01",
                "l": "COBOL",
                "kind": "program",
                "d": "IMS customer update entry",
                "loc": 190,
            },
            {
                "p": "bms/COSGN00.bms",
                "name": "COSGN00",
                "l": "BMS",
                "kind": "bms",
                "d": "Sign-on BMS mapset",
                "loc": 95,
            },
        ],
        "nodes": [
            {
                "id": "ext.datasets.AWS.M2.DAILY.TRAN",
                "label": "AWS.M2.DAILY.TRAN",
                "dataset": "AWS.M2.DAILY.TRAN",
            },
            {
                "id": "ext.datasets.AWS.M2.VALID.TRAN",
                "label": "AWS.M2.VALID.TRAN",
                "dataset": "AWS.M2.VALID.TRAN",
            },
            {
                "id": "ext.datasets.AWS.M2.ACCT.MASTER",
                "label": "AWS.M2.ACCT.MASTER",
                "dataset": "AWS.M2.ACCT.MASTER",
            },
            {
                "id": "ext.db2.CUST_ACCOUNTS",
                "label": "CUST_ACCOUNTS",
            },
            {
                "id": "ext.ims.CUSTSEG",
                "label": "CUSTSEG",
            },
        ],
        "datasets": [
            {
                "name": "AWS.M2.DAILY.TRAN",
                "kind": "PS",
                "readers": ["cobol/CBTRN01C.cbl", "jcl/NIGHTLY.jcl"],
                "writers": [],
            },
            {
                "name": "AWS.M2.VALID.TRAN",
                "kind": "PS",
                "readers": ["cobol/CBTRN02C.cbl"],
                "writers": ["cobol/CBTRN01C.cbl"],
            },
            {
                "name": "AWS.M2.ACCT.MASTER",
                "kind": "VSAM",
                "cics_files": ["ACCTDAT"],
                "readers": ["cobol/COSGN00C.cbl", "cobol/COACTVWC.cbl"],
                "writers": ["cobol/CBTRN02C.cbl"],
            },
        ],
        "devres": [
            {
                "kind": "db2_table",
                "name": "CUST_ACCOUNTS",
                "file": "ddl/CUST.sql",
                "schema": {
                    "kind": "db2",
                    "columns": [{"n": "ACCT_ID", "type": "CHAR(11)"}],
                },
            },
            {
                "kind": "ims_segment",
                "name": "CUSTSEG",
                "file": "ims/CUST.dbd",
                "schema": {
                    "kind": "ims",
                    "database": "CUSTDB",
                    "fields": [{"n": "CUSTKEY", "len": 10}],
                },
            },
        ],
        "links": [
            {"a": "f:jcl/NIGHTLY.jcl", "b": "f:cobol/CBTRN01C.cbl", "k": "call"},
            {"a": "f:jcl/NIGHTLY.jcl", "b": "f:cobol/CBTRN02C.cbl", "k": "call"},
            {
                "a": "f:cobol/CBTRN01C.cbl",
                "b": "n:ext.datasets.AWS.M2.DAILY.TRAN",
                "k": "data",
            },
            {
                "a": "f:cobol/CBTRN01C.cbl",
                "b": "n:ext.datasets.AWS.M2.VALID.TRAN",
                "k": "data",
            },
            {
                "a": "f:cobol/CBTRN02C.cbl",
                "b": "n:ext.datasets.AWS.M2.ACCT.MASTER",
                "k": "data",
            },
            {
                "a": "f:cobol/COSGN00C.cbl",
                "b": "f:cobol/COMEN01C.cbl",
                "k": "xctl",
                "via": "XCTL",
            },
            {
                "a": "f:cobol/COMEN01C.cbl",
                "b": "f:cobol/COACTVWC.cbl",
                "k": "call",
                "via": "LINK",
            },
            {
                "a": "f:cobol/COACTVWC.cbl",
                "b": "n:ext.db2.CUST_ACCOUNTS",
                "k": "data",
                "access": "read",
            },
            {
                "a": "f:cobol/IMSUPD01.cbl",
                "b": "n:ext.ims.CUSTSEG",
                "k": "data",
                "access": "write",
            },
        ],
        "code": {
            "cobol/CBTRN01C.cbl": {
                "data": [
                    ["AWS.M2.DAILY.TRAN", "dataset", "read", [40]],
                    ["AWS.M2.VALID.TRAN", "dataset", "write", [88]],
                ],
            },
            "cobol/CBTRN02C.cbl": {
                "data": [
                    ["AWS.M2.VALID.TRAN", "dataset", "read", [31]],
                    ["AWS.M2.ACCT.MASTER", "dataset", "write", [112]],
                ],
            },
            "cobol/COSGN00C.cbl": {
                "calls": [["COMEN01C", [120], "cobol/COMEN01C.cbl", "XCTL"]],
                "data": [["AWS.M2.ACCT.MASTER", "dataset", "read", [55]]],
            },
            "cobol/COMEN01C.cbl": {
                "calls": [["COACTVWC", [74], "cobol/COACTVWC.cbl", "LINK"]],
            },
            "cobol/COACTVWC.cbl": {
                "data": [["CUST_ACCOUNTS", "db2_table", "read, write", [90]]],
            },
            "cobol/IMSUPD01.cbl": {
                "data": [["CUSTSEG", "ims_segment", "write", [45]]],
            },
        },
        "routes": [
            {
                "p": "CC00",
                "f": "cobol/COSGN00C.cbl",
                "m": "TRAN",
                "d": "Sign-on entry",
                "h": "COSGN00C",
            },
            {
                "p": "IM01",
                "f": "cobol/IMSUPD01.cbl",
                "m": "IMS",
                "d": "IMS customer update",
                "h": "IMSUPD01",
            },
        ],
        "screens": [
            {
                "id": "scr.CC00",
                "name": "CardDemo Sign-On",
                "url": "CC00",
                "file": "cobol/COSGN00C.cbl",
                "tags": ["CICS", "BMS"],
                "description": "CICS transaction CC00 starts program COSGN00C: user authentication screen",
                "journey": "tran.CC00",
                "bms_maps": [
                    {
                        "mapset": "COSGN00",
                        "map": "COSGN0A",
                        "rows": 24,
                        "cols": 80,
                        "file": "bms/COSGN00.bms",
                        "fields": [
                            {"k": "input", "r": 5, "c": 10, "n": "USERID", "l": 8}
                        ],
                    }
                ],
                "behind": [
                    {
                        "id": "f:cobol/COSGN00C.cbl",
                        "kind": "screen",
                        "note": "Starts Sign-On",
                    },
                    {"id": "f:bms/COSGN00.bms", "kind": "part", "note": "BMS mapset"},
                    {
                        "id": "f:cobol/COMEN01C.cbl",
                        "kind": "server",
                        "note": "Menu router",
                    },
                    {
                        "id": "n:ext.datasets.AWS.M2.ACCT.MASTER",
                        "kind": "data",
                        "note": "Account master",
                    },
                ],
            }
        ],
        "flows": [
            {
                "id": "job.NIGHTLY",
                "title": "Job NIGHTLY",
                "about": "jcl/NIGHTLY.jcl",
                "description": "Every step of jcl/NIGHTLY.jcl, in order.",
                "data": ["n:ext.datasets.AWS.M2.ACCT.MASTER"],
                "steps": [
                    {
                        "ref": "f:jcl/NIGHTLY.jcl",
                        "note": "Job NIGHTLY reads DAILY.TRAN and writes ACCT.MASTER. Its 3 steps follow, in order.",
                    },
                    {
                        "ref": "f:cobol/CBTRN01C.cbl",
                        "note": "Step STEP010 runs CBTRN01C: reads DAILY.TRAN, creates VALID.TRAN.",
                    },
                    {
                        "ref": "f:jcl/NIGHTLY.jcl",
                        "note": "Step STEP020 runs SORT (utility): reads VALID.TRAN, writes VALID.TRAN.",
                    },
                    {
                        "ref": "f:cobol/CBTRN02C.cbl",
                        "note": "Step STEP030 runs CBTRN02C: reads VALID.TRAN, updates ACCT.MASTER.",
                    },
                ],
            },
            {
                "id": "chain.EOD",
                "title": "Jobs linked by datasets: NIGHTLY",
                "description": "Nightly batch chain",
                "steps": [
                    {
                        "ref": "f:jcl/NIGHTLY.jcl",
                        "note": "NIGHTLY runs daily posting.",
                    }
                ],
            },
            {
                "id": "tran.CC00",
                "title": "Sign-On to Account View",
                "description": "Online transaction journey",
                "steps": [
                    {"ref": "f:cobol/COSGN00C.cbl", "note": "Authenticate user"},
                    {"ref": "f:cobol/COMEN01C.cbl", "note": "Display main menu"},
                ],
            },
        ],
        "more_flows": [],
    }


def test_flow_dossier_js_syntax_and_strict_csp() -> None:
    node = require_node()
    for js_path in (BATCH_JS, TX_JS):
        done = subprocess.run(
            [node, "--check", str(js_path)],
            capture_output=True,
            text=True,
            check=False,
        )
        assert done.returncode == 0, f"{js_path}: {done.stderr}"
        text = js_path.read_text("utf-8")
        assert not _INLINE_HANDLER_RE.search(text), (
            f"Inline event handler found in {js_path}"
        )


def test_batch_step_by_step_pipeline_and_actions_in_node() -> None:
    bundle = load_ui_files(
        "95-shell",
        ["00-context.js", "36-view-batch.js"],
    )
    script = (
        _MINI_DOM_JS
        + f"\nconst GRAPH = {json.dumps(_sample_graph())};\n"
        + "const { main, calls } = createHarness(GRAPH, { codeViewer: true });\n"
        + bundle
        + r"""
const S = window.ZL_SHELL;
S.main = main;
S.renderProgramDetail = (prog, retFn, backLbl) => {
  calls.progDetail.push({ prog, backLbl, hasReturn: typeof retFn === 'function' });
  S._lastRet = retFn;
};
S.renderResourceDetail = (item, retFn, backLbl) => {
  calls.resDetail.push({ name: item?.name, backLbl, hasReturn: typeof retFn === 'function' });
  S._lastResRet = retFn;
};
S.setView = (v) => calls.setView.push(v);

// 1. Render Batch list and verify inspect opens Batch Step-by-Step Pipeline (not generic Program Detail)
S.views.batch();
const rowEl = main.querySelector('#zl-batch-body .zl-row');
rowEl.click(); // row click still plays flow in map
const inspectBtn = main.querySelector('[data-batch-inspect="0"]');
inspectBtn.click();

const pipelineSteps = main.querySelectorAll('.zl-pipeline-step');
const stepTexts = pipelineSteps.map((el) => el.textContent);
const storeRows = main.querySelectorAll('.zl-batch-store-row');
const storeNames = storeRows.map((el) => el.textContent);
const hasHandoff = main.textContent.includes('HANDOFF');
const hasUtilityBadge = main.textContent.includes('UTILITY');

// 2. Click top action bar buttons
main.querySelector('#zl-batch-play-map').click();
main.querySelector('#zl-batch-seq').click();
main.querySelector('#zl-batch-source').click();
main.querySelector('#zl-batch-impact').click();
main.querySelector('#zl-batch-neighborhood').click();
main.querySelector('#zl-batch-prog-detail').click();

// Return from Program Details back to Batch Detail
S._lastRet();
const returnedToPipeline = Boolean(main.querySelector('#zl-batch-pipeline'));

// 3. Click per-step Inspect Program, View Source, Open on Map, and Input/Output resource badge
main.querySelector('[data-step-inspect="0"]').click();
const stepProgBack = calls.progDetail[calls.progDetail.length - 1];
S._lastRet();

main.querySelector('[data-step-code="0"]').click();
main.querySelector('[data-step-map="0"]').click();
main.querySelector('[data-step-io-step="0"][data-step-io-dir="in"][data-step-io-idx="0"]').click();
const ioResCall = calls.resDetail[calls.resDetail.length - 1];
S._lastResRet();

// 4. Click store row + store lineage button
main.querySelector('.zl-batch-store-row').click();
main.querySelector('[data-batch-store-lineage="0"]').click();

// 5. Back to Batch list
main.querySelector('#zl-batch-back').click();
const backToBatchList = Boolean(main.querySelector('#zl-batch-body'));

// 6. Direct call by string ID & chain flow
S.renderBatchDetail('job.NIGHTLY');
const directByIdSteps = main.querySelectorAll('.zl-pipeline-step').length;
S.renderBatchDetail('chain.EOD');
const isChainHeader = main.textContent.includes('BATCH CHAIN');

// 7. Unknown ID renders graceful empty state
S.renderBatchDetail('job.DOES_NOT_EXIST');
const emptyMsg = main.textContent;

console.log(JSON.stringify({
  hasExport: typeof S.renderBatchDetail === 'function',
  stepCount: pipelineSteps.length,
  stepTexts,
  storeCount: storeRows.length,
  storeNames,
  hasHandoff,
  hasUtilityBadge,
  returnedToPipeline,
  stepProgBack,
  ioResCall,
  backToBatchList,
  directByIdSteps,
  isChainHeader,
  emptyMsg,
  calls,
}));
"""
    )
    out = run_node_json(script)
    assert out["hasExport"] is True
    # Intro overview step was skipped -> 3 real execution steps (STEP010, STEP020 utility, STEP030)
    assert out["stepCount"] == 3
    assert "STEP010" in out["stepTexts"][0] and "CBTRN01C" in out["stepTexts"][0]
    assert "STEP020" in out["stepTexts"][1] and "SORT" in out["stepTexts"][1]
    assert "STEP030" in out["stepTexts"][2] and "CBTRN02C" in out["stepTexts"][2]
    assert out["hasUtilityBadge"] is True
    assert out["hasHandoff"] is True
    assert out["storeCount"] == 3
    assert out["returnedToPipeline"] is True
    assert out["backToBatchList"] is True
    assert out["directByIdSteps"] == 3
    assert out["isChainHeader"] is True
    assert "not found" in out["emptyMsg"].lower()

    calls = out["calls"]
    assert "job.NIGHTLY" in calls["playInMap"]
    assert len(calls["openSeq"]) == 1
    assert calls["openSeq"][0]["job"] == "job.NIGHTLY"
    assert any(c["path"] == "jcl/NIGHTLY.jcl" for c in calls["openCode"])
    assert any(c["path"] == "cobol/CBTRN01C.cbl" for c in calls["openCode"])
    assert calls["openImpact"] == ["f:jcl/NIGHTLY.jcl"]
    assert calls["openNeighborhood"] == ["f:jcl/NIGHTLY.jcl"]
    assert calls["openInMap"] == ["f:cobol/CBTRN01C.cbl"]
    assert out["stepProgBack"]["prog"]["path"] == "cobol/CBTRN01C.cbl"
    assert out["stepProgBack"]["backLbl"] == "Back to NIGHTLY"
    assert out["ioResCall"]["name"] == "AWS.M2.DAILY.TRAN"
    assert out["ioResCall"]["backLbl"] == "Back to NIGHTLY"
    assert len(calls["openLineage"]) == 1


def test_transaction_end_to_end_chain_and_actions_in_node() -> None:
    bundle = load_ui_files(
        "95-shell",
        ["00-context.js", "34-view-transactions.js"],
    )
    script = (
        _MINI_DOM_JS
        + f"\nconst GRAPH = {json.dumps(_sample_graph())};\n"
        + "const { main, calls } = createHarness(GRAPH, { codeViewer: true });\n"
        + bundle
        + r"""
const S = window.ZL_SHELL;
S.main = main;
S.renderProgramDetail = (prog, retFn, backLbl) => {
  calls.progDetail.push({ prog, backLbl, hasReturn: typeof retFn === 'function' });
  S._lastRet = retFn;
};
S.renderResourceDetail = (item, retFn, backLbl) => {
  calls.resDetail.push({ name: item?.name, backLbl, hasReturn: typeof retFn === 'function' });
  S._lastResRet = retFn;
};
S.renderScreenDetail = (it, allItems, onBack) => {
  calls.screenDetail.push({ name: it?.name, entry: it?.entry, totalScreens: allItems?.length, hasBack: typeof onBack === 'function' });
  S._lastScreenBack = onBack;
};
S.setView = (v) => calls.setView.push(v);

// 1. Render Transactions table and inspect CC00
S.views.transaction();
main.querySelector('[data-tx-inspect="0"]').click();

const screenCards = main.querySelectorAll('.zl-tx-screen-card');
const progRows = main.querySelectorAll('.zl-tx-prog-row');
const progNames = progRows.map((el) => el.textContent);
const storeRows = main.querySelectorAll('.zl-tx-store-row');
const storeNames = storeRows.map((el) => el.textContent);

// 2. Top action bar & entry link
main.querySelector('#zl-tx-play-map').click();
main.querySelector('#zl-tx-seq').click();
main.querySelector('#zl-tx-source').click();
main.querySelector('#zl-tx-impact').click();
main.querySelector('#zl-tx-neighborhood').click();
main.querySelector('#zl-tx-entry-prog').click();
const entryProgDrill = calls.progDetail[calls.progDetail.length - 1];
S._lastRet();

// 3. Tier 1: Preview 3270 Screen + BMS Source jump
main.querySelector('[data-tx-screen-preview="0"]').click();
S._lastScreenBack();
const returnedFromScreen = Boolean(main.querySelector('#zl-tx-programs'));
main.querySelector('[data-tx-screen-code="0"]').click();

// 4. Tier 2: Inspect downstream subprogram (COACTVWC reached via XCTL -> LINK)
const subIdx = progNames.findIndex((t) => t.includes('COACTVWC'));
main.querySelector(`[data-tx-prog-inspect="${subIdx}"]`).click();
const subProgDrill = calls.progDetail[calls.progDetail.length - 1];
S._lastRet();
main.querySelector(`[data-tx-prog-code="${subIdx}"]`).click();
main.querySelector(`[data-tx-prog-map="${subIdx}"]`).click();

// 5. Tier 3: Click data store row (Resource Detail) + Lineage icon
main.querySelector('.zl-tx-store-row').click();
const txResCall = calls.resDetail[calls.resDetail.length - 1];
S._lastResRet();
main.querySelector('[data-tx-store-lineage="0"]').click();

// 6. Back to Transactions list
main.querySelector('#zl-tx-back').click();
const backToTxList = Boolean(main.querySelector('#zl-tx-body'));

// 7. Headless IMS transaction by code string
S.renderTransactionDetail('IM01');
const imsHeader = main.textContent;
const imsStoreText = main.querySelector('#zl-tx-stores')?.textContent || '';

console.log(JSON.stringify({
  hasExport: typeof S.renderTransactionDetail === 'function',
  screenCardCount: screenCards.length,
  screenText: screenCards[0]?.textContent || '',
  progCount: progRows.length,
  progNames,
  storeCount: storeRows.length,
  storeNames,
  entryProgDrill,
  returnedFromScreen,
  subProgDrill,
  txResCall,
  backToTxList,
  imsHeader,
  imsStoreText,
  calls,
}));
"""
    )
    out = run_node_json(script)
    assert out["hasExport"] is True
    assert out["screenCardCount"] == 1
    assert "COSGN00.COSGN0A" in out["screenText"]
    # Entry COSGN00C -> COMEN01C (XCTL) -> COACTVWC (LINK)
    assert out["progCount"] == 3
    joined_progs = "\n".join(out["progNames"])
    assert (
        "COSGN00C" in joined_progs
        and "COMEN01C" in joined_progs
        and "COACTVWC" in joined_progs
    )
    # Data stores: ACCT.MASTER + CUST_ACCOUNTS
    assert out["storeCount"] == 2
    joined_stores = "\n".join(out["storeNames"])
    assert "AWS.M2.ACCT.MASTER" in joined_stores
    assert "CUST_ACCOUNTS" in joined_stores

    assert out["entryProgDrill"]["prog"]["path"] == "cobol/COSGN00C.cbl"
    assert out["entryProgDrill"]["backLbl"] == "Back to CC00"
    assert out["returnedFromScreen"] is True
    assert out["subProgDrill"]["prog"]["path"] == "cobol/COACTVWC.cbl"
    assert out["subProgDrill"]["backLbl"] == "Back to CC00"
    assert out["txResCall"]["backLbl"] == "Back to CC00"
    assert out["backToTxList"] is True

    calls = out["calls"]
    assert calls["playInMap"] == ["tran.CC00"]
    assert calls["openSeq"][0]["tran"] == "CC00"
    assert calls["openImpact"] == ["f:cobol/COSGN00C.cbl"]
    assert calls["openNeighborhood"] == ["f:cobol/COSGN00C.cbl"]
    assert calls["screenDetail"][0]["entry"] == "CC00"
    assert any(c["path"] == "bms/COSGN00.bms" for c in calls["openCode"])
    assert any(c["path"] == "cobol/COACTVWC.cbl" for c in calls["openCode"])
    assert calls["openInMap"] == ["f:cobol/COACTVWC.cbl"]
    assert len(calls["openLineage"]) == 1

    # Headless IMS transaction
    assert "IMS ENTRY" in out["imsHeader"]
    assert "Headless online entry point" in out["imsHeader"]
    assert "CUSTSEG" in out["imsStoreText"]


def test_code_viewer_off_and_xss_escaping_in_flow_dossiers() -> None:
    graph = _sample_graph()
    # Inject XSS payload into descriptions and step notes
    xss = '<img src=x onerror="alert(1)">'
    graph["files"][0]["d"] = f"Nightly {xss}"  # type: ignore[index]
    graph["flows"][0]["steps"][1]["note"] = f"Step STEP010 runs CBTRN01C: {xss}"  # type: ignore[index]
    graph["routes"][0]["d"] = f"Sign-on {xss}"  # type: ignore[index]
    graph["screens"][0]["description"] = f"Sign-on screen {xss}"  # type: ignore[index]

    bundle = load_ui_files(
        "95-shell",
        ["00-context.js", "34-view-transactions.js", "36-view-batch.js"],
    )
    script = (
        _MINI_DOM_JS
        + f"\nconst GRAPH = {json.dumps(graph)};\n"
        + "const { main } = createHarness(GRAPH, { codeViewer: false });\n"
        + bundle
        + r"""
const S = window.ZL_SHELL;
S.main = main;
const findInlineAttrs = (root) => {
  const hits = [];
  const walk = (el) => {
    for (const k of Object.keys(el.attrs || {})) {
      if (/^on[a-z]+$/i.test(k)) hits.push(`${el.tagName}:${k}`);
    }
    for (const ch of el.children || []) walk(ch);
  };
  walk(root);
  return hits;
};

S.renderBatchDetail('job.NIGHTLY');
const batchHtml = main._rawHtml;
const batchImgCount = main.querySelectorAll('img').length;
const batchInlineAttrs = findInlineAttrs(main);
const batchHasSeq = Boolean(main.querySelector('#zl-batch-seq'));
const batchHasSrc = Boolean(main.querySelector('#zl-batch-source'));
const batchHasStepCode = Boolean(main.querySelector('[data-step-code]'));

S.renderTransactionDetail('CC00');
const txHtml = main._rawHtml;
const txImgCount = main.querySelectorAll('img').length;
const txInlineAttrs = findInlineAttrs(main);
const txHasSeq = Boolean(main.querySelector('#zl-tx-seq'));
const txHasSrc = Boolean(main.querySelector('#zl-tx-source'));
const txHasProgCode = Boolean(main.querySelector('[data-tx-prog-code]'));

console.log(JSON.stringify({
  batchHasSeq,
  batchHasSrc,
  batchHasStepCode,
  txHasSeq,
  txHasSrc,
  txHasProgCode,
  batchImgCount,
  txImgCount,
  batchInlineAttrs,
  txInlineAttrs,
  batchHtml,
  txHtml,
}));
"""
    )
    out = run_node_json(script)
    assert out["batchHasSeq"] is False
    assert out["batchHasSrc"] is False
    assert out["batchHasStepCode"] is False
    assert out["txHasSeq"] is False
    assert out["txHasSrc"] is False
    assert out["txHasProgCode"] is False
    assert out["batchImgCount"] == 0
    assert out["txImgCount"] == 0
    assert out["batchInlineAttrs"] == []
    assert out["txInlineAttrs"] == []
    assert "<img" not in out["batchHtml"]
    assert "<img" not in out["txHtml"]
    assert "&lt;img" in out["batchHtml"]
    assert "&lt;img" in out["txHtml"]
